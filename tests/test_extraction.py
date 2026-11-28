"""LLM extraction tests. A fake chain stands in for Gemini, so no key or network is needed.

These test OUR code around the LLM (validation, guardrails, fallback), not the LLM's skill;
the LLM's real accuracy is measured later in the evaluation.
"""
from datetime import date

from langchain_core.runnables import RunnableLambda

from recovery import config
from recovery.agents.extraction import ExtractedRequest, make_llm_parser
from recovery.graph import build_graph
from recovery.tools.mock_status import MockStatusProvider

TODAY = date(2026, 11, 27)
MIDTERM = ("My Flight 123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed. My final destination is "
           "Montreal and I have a connecting flight, Flight 876. Can you check whether I will miss it?")


def fake_chain(**fields):
    base = dict(flight_number="123", date="2026-11-30", claimed_time="15:00", claimed_origin="DFW",
                claimed_destination="ORD", connecting_flight_number="876", final_destination="YUL")
    base.update(fields)
    return RunnableLambda(lambda _inputs: ExtractedRequest(**base))


def test_midterm_message_with_assumed_airline(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "XYZ")
    req = make_llm_parser(fake_chain())(MIDTERM, today=TODAY)
    assert (req["ident"], req["connecting_ident"], req["date"]) == ("XYZ123", "XYZ876", "2026-11-30")
    assert req["claimed_final_destination"] == "YUL" and req["parsed_by"] == "llm"
    assert req["assumptions"]                                  # the assumption is recorded, not hidden


def test_stated_airline_is_used_and_not_flagged(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "")
    req = make_llm_parser(fake_chain(airline_code="aa"))(MIDTERM.replace("Flight 123", "AA flight 123"), today=TODAY)
    assert req["ident"] == "AA123" and req["connecting_ident"] == "AA876"   # same airline assumed for the connection
    assert req["assumptions"] == ["assumed airline AA for AA876"]


def test_no_airline_known_means_ask(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "")
    assert make_llm_parser(fake_chain())(MIDTERM, today=TODAY)["ident"] is None


def test_invented_flight_number_is_rejected(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "XYZ")
    req = make_llm_parser(fake_chain(flight_number="999"))(MIDTERM, today=TODAY)
    assert req["ident"] is None


def test_bad_fields_become_missing(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "XYZ")
    req = make_llm_parser(fake_chain(date="next Tuesday", claimed_time="3pm", claimed_origin="Dallas"))(MIDTERM, today=TODAY)
    assert (req["date"], req["claimed_time"], req["claimed_origin"]) == (None, None, None)


def test_llm_failure_falls_back_to_regex_and_says_so():
    def boom(_):
        raise RuntimeError("quota exceeded")
    req = make_llm_parser(RunnableLambda(boom))("Flight AA1793 on 10/29/2026", today=TODAY)
    assert req["parsed_by"] == "regex_fallback" and "quota exceeded" in req["llm_error"]
    assert req["ident"] == "AA1793"


def test_missing_key_falls_back_instead_of_crashing(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(config, "LLM_PROVIDER", "gemini")
    req = make_llm_parser()("Flight XYZ123 on 11/30/2026", today=TODAY)   # builds the real chain, which has no key
    assert req["parsed_by"] == "regex_fallback" and req["ident"] == "XYZ123"


def test_graph_end_to_end_with_llm_parser(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "XYZ")
    graph = build_graph(provider=MockStatusProvider(), today=TODAY, parser=make_llm_parser(fake_chain()))
    r = graph.invoke({"message": MIDTERM, "passenger_info": {}}, {"configurable": {"thread_id": "t"}})
    assert r["request"]["parsed_by"] == "llm"
    assert r["connection_check"]["decision"] == "rebook" and r["connection_check"]["slack_minutes"] == 45
    assert r["passenger"]["final_destination"] == "YUL"


def test_graph_asks_for_airline_when_unknown(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "")
    graph = build_graph(provider=MockStatusProvider(), today=TODAY, parser=make_llm_parser(fake_chain()))
    r = graph.invoke({"message": MIDTERM, "passenger_info": {}}, {"configurable": {"thread_id": "t"}})
    assert r["route"] == "no_status_update" and "flight number" in r["passenger_message"]


# ---------------------------------------------------------------- retries on temporary provider errors
def test_transient_error_is_retried_then_succeeds(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_AIRLINE_CODE", "XYZ")
    monkeypatch.setattr("recovery.agents.extraction.time.sleep", lambda s: None)
    calls = {"n": 0}

    def flaky(_):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand")
        return ExtractedRequest(flight_number="123", date="2026-11-30")
    req = make_llm_parser(RunnableLambda(flaky))(MIDTERM, today=TODAY)
    assert calls["n"] == 3 and req["parsed_by"] == "llm" and req["ident"] == "XYZ123"


def test_permanent_error_is_not_retried(monkeypatch):
    monkeypatch.setattr("recovery.agents.extraction.time.sleep", lambda s: None)
    calls = {"n": 0}

    def bad_key(_):
        calls["n"] += 1
        raise RuntimeError("API key not valid")
    req = make_llm_parser(RunnableLambda(bad_key))(MIDTERM, today=TODAY)
    assert calls["n"] == 1 and req["parsed_by"] == "regex_fallback"


def test_persistent_overload_gives_up_and_falls_back(monkeypatch):
    monkeypatch.setattr("recovery.agents.extraction.time.sleep", lambda s: None)
    calls = {"n": 0}

    def down(_):
        calls["n"] += 1
        raise RuntimeError("503 UNAVAILABLE")
    req = make_llm_parser(RunnableLambda(down))(MIDTERM, today=TODAY)
    assert calls["n"] == config.LLM_ATTEMPTS and req["parsed_by"] == "regex_fallback"
