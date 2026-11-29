"""The evaluation suites double as regression tests (offline, a few seconds)."""
from eval import run_rag, run_scenarios


def test_all_scenarios_pass_with_zero_safety_violations():
    summary, results = run_scenarios.run_all()
    failed = [(r["id"], [k for k, v in {**r["checks"], **r["safety"]}.items() if not v]) for r in results if not r["passed"]]
    assert not failed, failed
    assert sum(summary["safety_violations"].values()) == 0
    assert summary["policy_vs_oracle_recall"] == 1.0


def test_bm25_retrieval_quality_floor():
    s = run_rag.run()[0]["summary"]
    assert s["hit@3"] >= 0.9 and s["MRR"] >= 0.85
