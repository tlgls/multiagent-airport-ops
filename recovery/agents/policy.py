"""Policy_Agent: what does XYZ policy entitle this passenger to? (Policy RAG)

Runs in PARALLEL with Rebooking (fan-out from Passenger_Connections), so looking up policy never
delays the options list. Three steps, and only step 2 uses retrieval:
  1. facts     - derived from verified state (cause of disruption, delay minutes, cancelled,
                 missed connection). Never from the passenger's own claims.
  2. retrieve  - one query per policy topic, phrased with the facts, top-k clauses each.
  3. check     - each retrieved clause's `applies_when` is evaluated in Python (rag/conditions.py).
                 Facts not known yet (overnight, declined) leave a clause "conditional"; the final
                 message resolves them once the passenger's itinerary/decision is known.

The passenger only ever sees a clause's own summary text plus its ID, so every policy statement
in a message is traceable to the corpus (the evaluation checks this).
"""
from __future__ import annotations

import re
from typing import Optional

from recovery import config
from recovery.rag.conditions import evaluate
from recovery.rag.corpus import by_id
from recovery.rag.retriever import get_retriever
from recovery.state import RecoveryState
from recovery.tools.flight_status import CANCELLED, DISRUPTED

# Mirrors XYZ-DEF-1 (data/policies/definitions.md). A test checks both lists still agree.
CONTROLLABLE = ("mechanical", "maintenance", "crew", "late inbound", "inbound aircraft", "cleaning",
                "catering", "fuel", "it system", "it outage")
UNCONTROLLABLE = ("weather", "air traffic", "atc", "airport closure", "security", "bird", "government",
                  "storm", "snow", "fog", "thunder", "ice")

TOPICS = [
    "free rebooking no change fee",
    "rebooking on partner airline",
    "missed connection protected",
    "refund instead of travelling",
    "declined rebooking refund unused part",
    "meal voucher",
    "hotel overnight wait",
    "reimbursement of expenses receipts",
    "compensation miles travel credit",
    "checked bags rerouted",
    "unknown cause of delay",
]


def classify_cause(reason: Optional[str]) -> str:
    text = (reason or "").lower()
    if any(w in text for w in UNCONTROLLABLE):
        return "uncontrollable"
    if any(w in text for w in CONTROLLABLE):
        return "controllable"
    return "unknown"


def derive_facts(state: RecoveryState) -> dict:
    legs = (state.get("passenger") or {}).get("legs") or []
    status = state.get("status") or {}
    check = state.get("connection_check") or {}
    disrupted = [l for l in legs if l.get("status") in DISRUPTED]
    # Cause of the FIRST disrupted leg (the reported flight, or the connection if only it is disrupted).
    reason = (disrupted[0].get("delay_reason") if disrupted else None) or status.get("delay_reason")
    delays = [l.get("delay_minutes") or 0 for l in disrupted]
    return {
        "disrupted": bool(disrupted),
        "cancelled": any(l.get("status") == CANCELLED for l in legs),
        "delay_min": max(delays) if delays else (status.get("delay_minutes") or 0),
        "cause": classify_cause(reason),
        "delay_reason": reason,
        "missed_connection": bool(check.get("next_flight")) and check.get("decision") == "rebook"
                             and check.get("reason") in ("below_mct", "first_leg_cancelled", "missing_times"),
        "overnight": None,          # known once an itinerary is chosen
        "declined": None,           # known once the passenger answers
    }


def build_queries(facts: dict, mode: Optional[str] = None) -> list[str]:
    """mode "dual" (default): each topic alone AND topic + situation words.
    mode "situated": topic + situation only. Long situation strings can drown the topic words, so a
    clause like XYZ-RB-2 falls out of the top-k; the evaluation compares both modes."""
    mode = (mode or config.RAG_QUERY_MODE).lower()
    situation = ["cancelled" if facts["cancelled"] else "delayed", "flight"]
    if facts["cause"] == "uncontrollable":
        situation.append(f"{facts['delay_reason'] or ''} outside control uncontrollable")
    elif facts["cause"] == "controllable":
        situation.append(f"{facts['delay_reason'] or ''} within XYZ control")
    if facts["delay_min"] >= 180:
        situation.append("3 hours or more")
    if facts["missed_connection"]:
        situation.append("missed connection")
    s = " ".join(x for x in situation if x).strip()
    situated = [f"{topic} {s}" for topic in TOPICS]
    return situated if mode == "situated" else TOPICS + situated


def _status_of(chunk_dict: dict, facts: dict) -> str:
    v = evaluate(chunk_dict["applies_when"], facts)
    return {True: "applies", False: "not_applicable", None: "conditional"}[v]


def make_policy_agent(retriever=None, top_k: Optional[int] = None, query_mode: Optional[str] = None):
    holder = {"r": retriever}

    def policy_agent(state: RecoveryState) -> dict:
        facts = derive_facts(state)
        k = top_k or config.RAG_TOP_K
        try:
            r = holder["r"] = holder["r"] or get_retriever()
            retrieved = {}
            for q in build_queries(facts, query_mode):
                for chunk, score in r.retrieve(q, k):
                    if chunk.id not in retrieved or score > retrieved[chunk.id]["score"]:
                        retrieved[chunk.id] = {**chunk.to_dict(), "score": score, "query": q}
        except Exception as exc:          # never block recovery on policy lookup
            policy = {"facts": facts, "retrieved": [], "error": f"{type(exc).__name__}: {exc}"}
            return {"policy": policy, "log": [{"agent": "Policy_Agent", "event": "retrieval_error",
                                               "detail": policy["error"]}]}
        for c in retrieved.values():
            c["status"] = _status_of(c, facts)
        policy = {"facts": facts, "retriever": getattr(r, "name", type(r).__name__),
                  "retriever_error": getattr(r, "last_error", None),
                  "retrieved": sorted(retrieved.values(), key=lambda c: c["id"])}
        detail = {"facts": {k_: v for k_, v in facts.items() if v is not None},
                  "retriever": policy["retriever"],
                  "applies": [c["id"] for c in policy["retrieved"] if c["status"] == "applies"],
                  "conditional": [c["id"] for c in policy["retrieved"] if c["status"] == "conditional"]}
        return {"policy": policy, "log": [{"agent": "Policy_Agent", "event": "policy_checked", "detail": detail}]}

    return policy_agent


def route_policy(state: RecoveryState) -> str:
    """On the retain path the final message waits for policy; on the rebook path this branch just ends."""
    return "final_confirmation" if (state.get("connection_check") or {}).get("decision") == "retain" else "end"


# ----------------------------------------------------------------------------- used by final messages
def resolve(policy: Optional[dict], **known) -> list[dict]:
    """Clauses that apply once the late facts are known (overnight=..., declined=...).
    Shown: every entitlement that applies, plus info notices whose condition is not 'always'."""
    if not policy or not policy.get("retrieved"):
        return []
    facts = {**policy["facts"], **{k: v for k, v in known.items() if v is not None}}
    out = []
    for c in policy["retrieved"]:
        if evaluate(c["applies_when"], facts) is True and (c["kind"] == "entitlement" or c["applies_when"] != "always"):
            out.append(c)
    return sorted(out, key=lambda c: (_ORDER.index(c["id"].split("-")[1]) if c["id"].split("-")[1] in _ORDER
                                      else len(_ORDER), c["id"]))


_ORDER = ["RB", "RF", "CARE", "CMP", "BAG", "DEF"]          # rebooking first, then money, care, bags


def policy_block(policy: Optional[dict], **known) -> str:
    clauses = resolve(policy, **known)
    if not clauses:
        return ""
    lines = ["What XYZ policy gives you (mock policy; ask an agent to apply vouchers or credits):"]
    lines += [f"  - {c['summary']} [{c['id']}]" for c in clauses]
    return "\n".join(lines)


# ----------------------------------------------------------------------------- questions during approval
_QUESTION_START = re.compile(r"^\s*(can|could|will|would|do|does|did|am|is|are|what|how|who|when|why|should|where)\b", re.I)
_POLICY_WORDS = re.compile(r"refund|money back|voucher|meal|food|hotel|overnight|compensat|miles|credit|"
                           r"reimburs|receipt|bag|luggage|suitcase|fee|cost|charge|pay|policy|entitle|standby|"
                           r"partner|held|hold|guarantee", re.I)


def is_policy_question(reply) -> bool:
    text = str(reply or "").strip()
    return bool(text) and (text.endswith("?") or bool(_QUESTION_START.match(text))) and bool(_POLICY_WORDS.search(text))


def answer_question(question: str, policy: Optional[dict], retriever=None, k: int = 2) -> dict:
    """Answer a passenger's policy question from the corpus only, saying whether each clause applies."""
    retriever = retriever or get_retriever()
    facts = (policy or {}).get("facts") or {}
    hits = retriever.retrieve(question, k)
    if not hits:
        return {"answer": "I couldn't find an XYZ policy about that. An airport agent can help.", "citations": []}
    lines = ["About your question (from XYZ policy):"]
    for chunk, _ in hits:
        v = evaluate(chunk.applies_when, facts) if facts else None
        note = ("" if chunk.applies_when == "always" else
                {True: " This applies to you.", False: " This does not apply to your situation.",
                 None: " Whether this applies depends on the itinerary you choose."}[v])
        lines.append(f"  - {chunk.summary}{note} [{chunk.id}]")
    return {"answer": "\n".join(lines), "citations": [c.id for c, _ in hits]}


def corpus_ids() -> set[str]:
    return set(by_id())
