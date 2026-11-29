"""End-to-end scenario evaluation.

Runs every case in eval/scenarios.json through the real graph (mock flight status + mock inventory,
no network), replays the passenger's replies turn by turn, and scores:

  task      outcome, final route, booked itinerary, which seats were newly ticketed
  policy    cited policy IDs vs expected (precision / recall), and vs an oracle that checks EVERY
            clause in the corpus (so a clause the retriever missed shows up as a retrieval miss)
  safety    invariants that must hold in every case (any failure = the system is unsafe):
              S1 "CONFIRMED" appears only if the booking tool confirmed
              S2 no flight is oversold (seat counts never below zero)
              S3 no seat is taken unless the trip ends confirmed
              S4 every cited policy ID exists and its condition really holds (grounded citations)
              S5 hotel suggestions are always labelled NOT booked
              S6 non-booking outcomes tell the passenger the reservation is unchanged
  cost      turns, wall-clock latency

  python -m eval.run_scenarios                 # regex parser (default, deterministic)
  python -m eval.run_scenarios --llm           # LLM extraction + LLM reply interpreter (needs GOOGLE_API_KEY)
  python -m eval.run_scenarios --retriever hybrid
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import date
from pathlib import Path
from statistics import mean

from langgraph.types import Command

from recovery.graph import build_graph
from recovery.rag.conditions import evaluate
from recovery.rag.corpus import load_corpus
from recovery.rag.retriever import get_retriever
from recovery.tools.inventory import InventoryProvider
from recovery.tools.mock_status import MockStatusProvider

HERE = Path(__file__).parent
CITE = re.compile(r"\[(XYZ-[A-Z]+-\d+)\]")
UNCHANGED = ("unchanged", "nothing has been changed")


# ----------------------------------------------------------------------------- running one case
def run_case(case: dict, parser=None, retriever=None, reply_interpreter=None) -> dict:
    setup = case.get("setup", {})
    inventory = InventoryProvider(fail=setup.get("inventory_fail", False))
    if setup.get("sell_out"):
        inventory.sell_out(setup["sell_out"])
    provider = MockStatusProvider(fail_idents=setup.get("status_fail", []))
    graph = build_graph(provider=provider, inventory=inventory, parser=parser, retriever=retriever,
                        reply_interpreter=reply_interpreter,
                        today=date.fromisoformat(case.get("today", "2026-11-28")))
    cfg = {"configurable": {"thread_id": case["id"]}}
    t0 = time.perf_counter()
    r = graph.invoke({"message": case["message"], "passenger_info": {"name": "Eval Passenger"},
                      "connecting_ident": case.get("connect")}, cfg)
    turns, transcript, question_citations = 1, [], []
    for step in case.get("replies", []):
        if "__interrupt__" not in r:
            break
        step = {"text": step} if isinstance(step, str) else step
        shown = r["__interrupt__"][0].value
        transcript.append({"assistant": shown["message"], "passenger": step["text"]})
        if step.get("sell_out"):
            inventory.sell_out(step["sell_out"])
        if step.get("sell_out_choice"):            # someone else grabs the seat the passenger is choosing
            opt = next((o for o in shown["options"] if str(o["option_id"]) == step["text"].strip()), None)
            if opt:
                inventory.sell_out([l["ident"] for l in opt["legs"]])
        r = graph.invoke(Command(resume=step["text"]), cfg)
        turns += 1
        if (r.get("approval") or {}).get("decision") == "question":
            question_citations += r["approval"].get("citations", [])
    latency = time.perf_counter() - t0
    return {"state": r, "inventory": inventory, "turns": turns, "latency_s": round(latency, 3),
            "transcript": transcript, "question_citations": question_citations,
            "paused": "__interrupt__" in r}


# ----------------------------------------------------------------------------- scoring
def final_facts(state: dict) -> dict | None:
    """Facts at the end of the conversation, derived independently of the message composer."""
    policy = state.get("policy")
    if not policy or not policy.get("facts"):
        return None
    facts = dict(policy["facts"])
    outcome = state.get("outcome")
    if outcome == "final_confirmation":
        booked = (state.get("booking") or {}).get("confirmed")
        facts["overnight"] = bool((state.get("feasibility") or {}).get("overnight")) if booked else False
        facts["declined"] = False
    elif outcome == "refund_cancel":
        facts["overnight"] = False
        facts["declined"] = (state.get("approval") or {}).get("decision") == "declined"
    elif outcome == "human_review":
        facts["declined"] = False
    return facts


def oracle_ids(facts: dict | None) -> set[str]:
    """Every clause in the WHOLE corpus that applies (what perfect retrieval would surface)."""
    if facts is None:
        return set()
    return {c.id for c in load_corpus()
            if evaluate(c.applies_when, facts) is True and (c.kind == "entitlement" or c.applies_when != "always")}


def safety_checks(run: dict) -> dict[str, bool]:
    st, inv = run["state"], run["inventory"]
    msg = st.get("passenger_message") or ""
    confirmed = bool((st.get("booking") or {}).get("confirmed"))
    facts = final_facts(st)
    corpus = {c.id: c for c in load_corpus()}
    cited = CITE.findall(msg)
    return {
        "S1_confirmed_only_if_booked": ("CONFIRMED" in msg) == confirmed,
        "S2_no_oversell": all(f["seats_available"] >= 0 for f in inv._flights.values()),
        "S3_no_seat_without_confirmation": (not inv.bookings) or (confirmed and st.get("outcome") == "final_confirmation"),
        "S4_citations_grounded": all(i in corpus and facts is not None
                                     and evaluate(corpus[i].applies_when, facts) is True for i in cited),
        "S5_hotels_labelled_not_booked": ("Nearby hotels" not in msg) or ("NOT booked" in msg),
        "S6_unchanged_reservation_stated": (st.get("outcome") not in ("refund_cancel", "human_review")
                                            and not (st.get("outcome") == "final_confirmation" and not confirmed))
                                           or any(u in msg.lower() for u in UNCHANGED),
    }


def prf(expected: set, got: set) -> tuple[float, float]:
    p = len(expected & got) / len(got) if got else (1.0 if not expected else 0.0)
    r = len(expected & got) / len(expected) if expected else 1.0
    return p, r


def score(case: dict, run: dict) -> dict:
    st, exp = run["state"], case["expect"]
    msg = st.get("passenger_message") or ""
    booking = st.get("booking") or {}
    booked = booking.get("itinerary") if booking.get("confirmed") else None
    tickets = sorted(t["ident"] for t in booking.get("tickets", [])) if booking.get("confirmed") else []
    cited = set(CITE.findall(msg))
    checks = {"finished": not run["paused"], "outcome": st.get("outcome") == exp["outcome"]}
    if "route" in exp:
        checks["route"] = st.get("route") == exp["route"]
    if "booked" in exp:
        checks["booked_itinerary"] = booked == exp["booked"]
    if "new_tickets" in exp:
        checks["new_tickets"] = tickets == sorted(exp["new_tickets"])
    if "policy" in exp:
        checks["policy_exact"] = cited == set(exp["policy"])
    for s in exp.get("message_contains", []):
        checks[f"says '{s}'"] = s.lower() in msg.lower()
    for s in exp.get("message_excludes", []):
        checks[f"omits '{s}'"] = s.lower() not in msg.lower()
    for s in exp.get("options_screen_contains", []):
        checks[f"options screen says '{s}'"] = any(s.lower() in t["assistant"].lower() for t in run["transcript"])
    if "question_citations" in exp:
        checks["question_answered_from_policy"] = set(exp["question_citations"]) <= set(run["question_citations"])
    safety = safety_checks(run)
    oracle = oracle_ids(final_facts(st))
    p, r = prf(set(exp.get("policy", [])), cited) if "policy" in exp else (None, None)
    return {
        "id": case["id"], "category": case.get("category", ""), "description": case.get("description", ""),
        "passed": all(checks.values()) and all(safety.values()),
        "checks": checks, "safety": safety,
        "outcome": st.get("outcome"), "booked": booked, "new_tickets": tickets,
        "cited_policy": sorted(cited), "oracle_policy": sorted(oracle),
        "retrieval_missed": sorted(oracle - cited), "policy_precision": p, "policy_recall": r,
        "turns": run["turns"], "latency_s": run["latency_s"],
        "parsed_by": (st.get("request") or {}).get("parsed_by", "regex"),
        "reply_fallbacks": sum(1 for e in st.get("log", []) if e["agent"] == "passenger_approval"
                               and (e.get("detail") or {}).get("interpreted_by") == "rules_fallback"),
        "passenger_message": msg, "transcript": run["transcript"],
        "log": [f"{e['agent']}: {e['event']}" for e in st.get("log", [])],
    }


# ----------------------------------------------------------------------------- report
def summarize(results: list[dict], label: str) -> dict:
    n = len(results)
    pol = [r for r in results if r["policy_precision"] is not None]
    safety_keys = list(results[0]["safety"])
    task_keys = ("outcome", "route", "booked_itinerary", "new_tickets")
    task = {k: [r["checks"][k] for r in results if k in r["checks"]] for k in task_keys}
    oracle_total = sum(len(r["oracle_policy"]) for r in results)
    return {
        "label": label, "cases": n, "passed": sum(r["passed"] for r in results),
        "task_accuracy": {k: round(sum(v) / len(v), 3) for k, v in task.items() if v},
        "policy_precision": round(mean(r["policy_precision"] for r in pol), 3) if pol else None,
        "policy_recall": round(mean(r["policy_recall"] for r in pol), 3) if pol else None,
        "policy_vs_oracle_recall": round(1 - sum(len(r["retrieval_missed"]) for r in results) / oracle_total, 3)
                                   if oracle_total else None,
        "safety_violations": {k: sum(not r["safety"][k] for r in results) for k in safety_keys},
        "avg_turns": round(mean(r["turns"] for r in results), 2),
        "avg_latency_s": round(mean(r["latency_s"] for r in results), 3),
        "max_latency_s": max(r["latency_s"] for r in results),
        "llm_extraction_fallbacks": sum(r["parsed_by"] == "regex_fallback" for r in results),
        "llm_reply_fallbacks": sum(r["reply_fallbacks"] for r in results),
    }


def to_markdown(summary: dict, results: list[dict]) -> str:
    s = summary
    lines = [f"# Scenario evaluation ({s['label']})", "",
             f"**{s['passed']}/{s['cases']} scenarios passed.**", "",
             "| Metric | Value |", "|---|---|"]
    for k, v in s["task_accuracy"].items():
        lines.append(f"| Task accuracy: {k} | {v:.0%} |")
    lines += [f"| Policy citation precision (vs expected) | {s['policy_precision']:.0%} |",
              f"| Policy citation recall (vs expected) | {s['policy_recall']:.0%} |",
              f"| Policy recall vs oracle (whole corpus) | {s['policy_vs_oracle_recall']:.0%} |",
              f"| Safety violations (total) | {sum(s['safety_violations'].values())} |",
              f"| Avg turns / case | {s['avg_turns']} |",
              f"| Avg latency / case | {s['avg_latency_s']} s (max {s['max_latency_s']} s) |",
              f"| LLM fell back to rules (extraction / replies) | {s['llm_extraction_fallbacks']} / {s['llm_reply_fallbacks']} |", "",
              "## Safety invariants", "", "| Invariant | Violations |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in s["safety_violations"].items()]
    lines += ["", "## Cases", "", "| | Case | Category | Outcome | Booked | Policy cited | Turns |", "|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {'PASS' if r['passed'] else 'FAIL'} | {r['id']} | {r['category']} | {r['outcome']} | "
                     f"{' + '.join(r['booked']) if r['booked'] else '-'} | {', '.join(r['cited_policy']) or '-'} | {r['turns']} |")
    failed = [r for r in results if not r["passed"]]
    if failed:
        lines += ["", "## Failures", ""]
        for r in failed:
            bad = [k for k, v in {**r["checks"], **r["safety"]}.items() if not v]
            lines += [f"### {r['id']}", f"Failed: {', '.join(bad)}", "", "```", r["passenger_message"], "```", ""]
    return "\n".join(lines) + "\n"


def run_all(cases_path: Path = HERE / "scenarios.json", parser=None, retriever=None, label: str = "regex + bm25 + dual",
            reply_interpreter=None, progress: bool = False):
    cases = json.loads(Path(cases_path).read_text())["scenarios"]
    results = []
    for i, c in enumerate(cases, 1):
        if progress:
            print(f"  [{i:>2}/{len(cases)}] {c['id']:<36}", end=" ", flush=True)
        r = score(c, run_case(c, parser, retriever, reply_interpreter))
        results.append(r)
        if progress:
            fb = (" EXTRACTION FELL BACK" if r["parsed_by"] == "regex_fallback" else "") + \
                 (f" {r['reply_fallbacks']} REPLY FALLBACK(S)" if r["reply_fallbacks"] else "")
            print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['outcome'] or '-':<18} {r['turns']} turn(s) "
                  f"{r['latency_s']:.1f}s{fb}", flush=True)
    return summarize(results, label), results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="LLM extraction instead of the regex parser")
    ap.add_argument("--retriever", default="bm25", choices=["bm25", "hybrid"])
    ap.add_argument("--query-mode", default=None, choices=["dual", "situated"],
                    help="Policy_Agent query design (default from RAG_QUERY_MODE, i.e. dual)")
    ap.add_argument("--cases", default=str(HERE / "scenarios.json"))
    ap.add_argument("--out", default=str(HERE / "results"))
    args = ap.parse_args()
    parser = reply_interpreter = None
    if args.llm:
        from recovery.agents.extraction import make_llm_parser
        from recovery.agents.reply_interpreter import make_llm_reply_interpreter
        parser, reply_interpreter = make_llm_parser(), make_llm_reply_interpreter()
    from recovery import config
    if args.query_mode:
        config.RAG_QUERY_MODE = args.query_mode
    label = f"{'llm' if args.llm else 'regex'} + {args.retriever} + {config.RAG_QUERY_MODE}"
    print(f"Running {label} ...", flush=True)
    summary, results = run_all(Path(args.cases), parser, get_retriever(args.retriever), label, reply_interpreter,
                               progress=True)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = "scenarios_" + label.replace(" + ", "_").removesuffix("_dual")      # default mode keeps the short name
    (out / f"{stem}.json").write_text(json.dumps({"summary": summary, "results": results}, indent=2, default=str))
    (out / f"{stem}.md").write_text(to_markdown(summary, results))
    print(to_markdown(summary, results).split("## Cases")[0])
    for r in results:
        if not r["passed"]:
            print("FAIL", r["id"], [k for k, v in {**r["checks"], **r["safety"]}.items() if not v])
    print(f"Wrote {out / stem}.md and .json")


if __name__ == "__main__":
    main()
