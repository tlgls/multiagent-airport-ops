"""Policy RAG: corpus, conditions, retrievers, and the Policy_Agent inside the graph. Offline."""
from datetime import date

import pytest
from langgraph.types import Command

from recovery.agents.policy import (build_queries, classify_cause, is_policy_question, make_policy_agent,
                                    policy_block, resolve)
from recovery.graph import build_graph
from recovery.rag.conditions import evaluate
from recovery.rag.corpus import load_corpus
from recovery.rag.retriever import BM25Retriever, HybridRetriever, tokenize
from recovery.tools.inventory import InventoryProvider
from recovery.tools.mock_status import MockStatusProvider

MIDTERM = "My Flight XYZ123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed. Final destination Montreal."


def start(message=MIDTERM, connect="XYZ876", retriever=None, inventory=None, thread="p"):
    graph = build_graph(provider=MockStatusProvider(), inventory=inventory or InventoryProvider(),
                        today=date(2026, 11, 28), retriever=retriever)
    cfg = {"configurable": {"thread_id": thread}}
    return graph, cfg, graph.invoke({"message": message, "passenger_info": {"name": "T"},
                                     "connecting_ident": connect}, cfg)


# ---------------------------------------------------------------- corpus
def test_corpus_is_well_formed():
    chunks = load_corpus()
    assert len(chunks) >= 20 and len({c.id for c in chunks}) == len(chunks)
    facts = {"disrupted": True, "cancelled": False, "delay_min": 0, "cause": "unknown",
             "missed_connection": False, "overnight": False, "declined": False}
    for c in chunks:
        assert c.kind in ("entitlement", "info") and c.summary and c.body, c.id
        assert evaluate(c.applies_when, facts) in (True, False), c.id      # every condition parses
        assert "booked" not in c.summary.lower(), c.id     # "booked" is reserved for real confirmations


# ---------------------------------------------------------------- conditions
@pytest.mark.parametrize("cond,facts,expected", [
    ("always", {}, True),
    ("disrupted", {"disrupted": True}, True),
    ("!overnight", {"overnight": False}, True),
    ("cause=controllable, delay_min>=180", {"cause": "controllable", "delay_min": 179}, False),
    ("cause=controllable, delay_min>=180", {"cause": "controllable", "delay_min": 180}, True),
    ("cancelled | delay_min>=180", {"cancelled": True, "delay_min": 0}, True),
    ("cause=controllable, overnight", {"cause": "controllable"}, None),            # overnight not known yet
    ("cause=controllable, overnight", {"cause": "uncontrollable"}, False),         # known False beats unknown
])
def test_conditions(cond, facts, expected):
    assert evaluate(cond, facts) is expected


@pytest.mark.parametrize("reason,cause", [("Mechanical", "controllable"), ("Crew availability", "controllable"),
                                          ("Late inbound aircraft", "controllable"), ("Weather", "uncontrollable"),
                                          ("ATC ground stop", "uncontrollable"), (None, "unknown")])
def test_cause_classification_matches_definitions(reason, cause):
    assert classify_cause(reason) == cause


# ---------------------------------------------------------------- retrieval
@pytest.mark.parametrize("question,best", [
    ("Will you pay for my hotel tonight?", "XYZ-CARE-2"),
    ("Is there a change fee to switch to another flight?", "XYZ-RB-1"),
    ("What happens to my checked luggage?", "XYZ-BAG-1"),
    ("Is the seat held for me while I decide?", "XYZ-RB-4"),
])
def test_bm25_finds_the_right_clause(question, best):
    assert BM25Retriever().retrieve(question, 3)[0][0].id == best


def test_tokenizer_stems_and_drops_stopwords():
    assert tokenize("The vouchers were cancelled") == tokenize("voucher cancel")


class FakeEmbeddings:
    """Bag-of-words vectors, so hybrid ranking can be tested without an API."""
    def __init__(self):
        self.vocab = {}

    def _vec(self, text):
        toks = tokenize(text)
        for t in toks:
            self.vocab.setdefault(t, len(self.vocab))
        v = [0.0] * 2000
        for t in toks:
            v[self.vocab[t]] += 1
        return v

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


class BrokenEmbeddings:
    def embed_documents(self, texts):
        raise RuntimeError("no api key")

    embed_query = embed_documents


def test_hybrid_fuses_rankings():
    hits = HybridRetriever(embeddings=FakeEmbeddings()).retrieve("Will you pay for my hotel tonight?", 3)
    assert "XYZ-CARE-2" in [c.id for c, _ in hits]


def test_hybrid_falls_back_to_bm25_when_embeddings_fail():
    r = HybridRetriever(embeddings=BrokenEmbeddings())
    hits = r.retrieve("refund for a cancelled flight", 3)
    assert hits and "no api key" in r.last_error


def test_dual_queries_include_bare_topics():
    facts = {"cancelled": False, "cause": "controllable", "delay_reason": "Mechanical", "delay_min": 200,
             "missed_connection": True}
    dual, situated = build_queries(facts, "dual"), build_queries(facts, "situated")
    assert "rebooking on partner airline" in dual and "rebooking on partner airline" not in situated


# ---------------------------------------------------------------- Policy_Agent in the graph
def test_policy_agent_runs_in_parallel_before_the_passenger_answers():
    _, _, r = start()
    assert "__interrupt__" in r                                   # paused for approval...
    agents = [e["agent"] for e in r["log"]]
    assert "Policy_Agent" in agents and "Rebooking" in agents     # ...and policy is already done
    f = r["policy"]["facts"]
    assert (f["cause"], f["delay_min"], f["missed_connection"]) == ("controllable", 120, True)
    status = {c["id"]: c["status"] for c in r["policy"]["retrieved"]}
    assert status["XYZ-CARE-2"] == "conditional" and status["XYZ-RB-3"] == "applies"
    assert status.get("XYZ-CMP-1", "not_applicable") == "not_applicable"     # 120 min < 180


def test_policy_question_is_answered_not_treated_as_decline():
    graph, cfg, _ = start(thread="q")
    r = graph.invoke(Command(resume="Can I get a refund?"), cfg)
    assert "__interrupt__" in r and r["approval"]["decision"] == "question"
    msg = r["__interrupt__"][0].value["message"]
    assert "XYZ-RF-1" in msg and "does not apply to your situation" in msg   # 120-min delay: no refund right
    assert not r.get("booking")


@pytest.mark.parametrize("text,expected", [("Can I get a refund?", True), ("will you pay for my hotel", True),
                                           ("what's the weather like?", False), ("none of these, I want a refund", False),
                                           ("option 2", False)])
def test_is_policy_question(text, expected):
    assert is_policy_question(text) is expected


def test_overnight_entitlement_resolved_by_chosen_itinerary():
    graph, cfg, _ = start(thread="o")
    r = graph.invoke(Command(resume="2"), cfg)                    # XYZ882, overnight in ORD
    assert "[XYZ-CARE-2]" in r["passenger_message"] and "NOT booked" in r["passenger_message"]
    graph, cfg, _ = start(thread="n")
    r = graph.invoke(Command(resume="1"), cfg)                    # XYZ878, same night
    assert "XYZ-CARE-2" not in r["passenger_message"]


def test_weather_overnight_gets_no_paid_hotel():
    graph, cfg, _ = start("Flight XYZ160 from Dallas to Chicago on 11/12/2026 is delayed", "XYZ250", thread="w")
    r = graph.invoke(Command(resume="1"), cfg)
    msg = r["passenger_message"]
    assert "[XYZ-CARE-3]" in msg and "[XYZ-CMP-2]" in msg and "XYZ-CARE-2" not in msg and "XYZ-CMP-1" not in msg


def test_retain_path_waits_for_policy():
    _, _, r = start("Flight XYZ100 from Dallas on 11/12/2026 is delayed 3 hours", None, thread="r")
    msg = r["passenger_message"]
    assert r["outcome"] == "final_confirmation" and "[XYZ-CARE-1]" in msg and "[XYZ-CMP-1]" in msg


class ExplodingRetriever:
    name = "broken"

    def retrieve(self, q, k=3):
        raise ConnectionError("index unavailable")


def test_policy_failure_never_blocks_recovery():
    graph, cfg, r = start(retriever=ExplodingRetriever(), thread="x")
    assert "error" in r["policy"]
    r = graph.invoke(Command(resume="1"), cfg)
    assert r["booking"]["confirmed"] and "What XYZ policy gives you" not in r["passenger_message"]


def test_resolve_only_shows_clauses_that_hold():
    policy = {"facts": {"disrupted": True, "cause": "controllable", "delay_min": 0, "cancelled": False,
                        "missed_connection": False},
              "retrieved": [c.to_dict() for c in load_corpus()]}
    ids = {c["id"] for c in resolve(policy, overnight=True, declined=False)}
    assert {"XYZ-RB-1", "XYZ-CARE-2"} <= ids and "XYZ-CARE-3" not in ids and "XYZ-RB-4" not in ids
    assert policy_block({"facts": {}, "retrieved": []}) == ""
