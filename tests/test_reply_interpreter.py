"""LLM reply interpreter: validation, rules corroboration, confirmation flow, fallback. Fake LLM, offline."""
from datetime import date

import pytest
from langgraph.types import Command

from eval import run_replies
from recovery.agents.reply_interpreter import ReplyIntent, make_llm_reply_interpreter, render_options, to_intent
from recovery.graph import build_graph
from recovery.tools.inventory import InventoryProvider
from recovery.tools.mock_status import MockStatusProvider

MIDTERM = "My Flight XYZ123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed. Final destination Montreal."


class FakeChain:
    """Stands in for prompt | gemini.with_structured_output(ReplyIntent)."""
    def __init__(self, *outputs):
        self.outputs, self.inputs = list(outputs), []

    def invoke(self, inputs):
        self.inputs.append(inputs)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


@pytest.fixture(scope="module")
def options():
    return run_replies.midterm_options()


def start(chain, thread):
    graph = build_graph(provider=MockStatusProvider(), inventory=InventoryProvider(), today=date(2026, 11, 28),
                        reply_interpreter=make_llm_reply_interpreter(chain))
    cfg = {"configurable": {"thread_id": thread}}
    graph.invoke({"message": MIDTERM, "passenger_info": {"name": "T"}, "connecting_ident": "XYZ876"}, cfg)
    return graph, cfg


# ---------------------------------------------------------------- validation
def test_select_agreed_by_rules_is_taken_directly(options):
    intent = to_intent(ReplyIntent(decision="select", option_id=2), "option 2", options)
    assert intent["decision"] == "select" and intent["option_id"] == 2 and "needs_confirmation" not in intent


def test_descriptive_select_needs_confirmation(options):
    intent = to_intent(ReplyIntent(decision="select", option_id=1), "the one tonight out of Chicago", options)
    assert intent["needs_confirmation"] and intent["rules_said"] != "select"


def test_option_not_on_the_list_is_rejected(options):
    assert to_intent(ReplyIntent(decision="select", option_id=9), "option 9", options)["decision"] == "unclear"


def test_decline_not_backed_by_rules_needs_confirmation(options):
    intent = to_intent(ReplyIntent(decision="declined"), "I'll drive instead, don't book anything", options)
    assert intent["decision"] == "declined" and intent["needs_confirmation"]


def test_empty_preference_becomes_unclear(options):
    assert to_intent(ReplyIntent(decision="preference", preferences=[]), "hmm", options)["decision"] == "unclear"


def test_options_shown_to_llm_include_strategy(options):
    text = render_options(options)
    assert "keeps the passenger's original flight XYZ123" in text and "leaves DFW on a different routing" in text


def test_llm_failure_falls_back_to_rules(options):
    interp = make_llm_reply_interpreter(FakeChain(RuntimeError("quota exceeded")))
    intent = interp("option 3", options)
    assert intent["decision"] == "select" and intent["option_id"] == 3
    assert intent["interpreted_by"] == "rules_fallback" and "quota" in intent["llm_error"]


# ---------------------------------------------------------------- in the graph
def test_confirmation_then_yes_books_the_described_flight():
    graph, cfg = start(FakeChain(ReplyIntent(decision="select", option_id=1)), "c1")
    r = graph.invoke(Command(resume="the nonstop one tonight please"), cfg)
    assert "__interrupt__" in r and not r.get("booking")                    # nothing booked yet
    assert "Just to check" in r["__interrupt__"][0].value["message"] and "XYZ878" in r["__interrupt__"][0].value["message"]
    r = graph.invoke(Command(resume="yes"), cfg)                            # "yes" handled without the LLM
    assert r["booking"]["confirmed"] and r["booking"]["itinerary"] == ["XYZ123", "XYZ878"]


def test_confirmation_can_be_refused():
    graph, cfg = start(FakeChain(ReplyIntent(decision="select", option_id=1),
                                 ReplyIntent(decision="select", option_id=4)), "c2")
    graph.invoke(Command(resume="the one tonight"), cfg)
    r = graph.invoke(Command(resume="no, option 4"), cfg)                   # not a yes: read as a new reply
    assert r["booking"]["itinerary"] == ["XYZ127", "XYZ876"]


def test_confirmed_decline_goes_to_refund_path():
    graph, cfg = start(FakeChain(ReplyIntent(decision="declined")), "c3")
    r = graph.invoke(Command(resume="I'll drive instead"), cfg)
    assert "decline all" in r["__interrupt__"][0].value["message"]
    r = graph.invoke(Command(resume="yes"), cfg)
    assert r["outcome"] == "refund_cancel" and not r.get("booking")


def test_confirmed_option_that_sold_out_is_not_booked():
    inv = InventoryProvider()
    graph = build_graph(provider=MockStatusProvider(), inventory=inv, today=date(2026, 11, 28),
                        reply_interpreter=make_llm_reply_interpreter(FakeChain(ReplyIntent(decision="select", option_id=1))))
    cfg = {"configurable": {"thread_id": "c4"}}
    graph.invoke({"message": MIDTERM, "passenger_info": {"name": "T"}, "connecting_ident": "XYZ876"}, cfg)
    graph.invoke(Command(resume="the 9:30 one"), cfg)
    inv.sell_out(["XYZ878"])                                                # gone before the passenger says yes
    r = graph.invoke(Command(resume="yes"), cfg)
    # the Feasibility Checker's live seat re-check catches it: fresh options, nothing booked
    assert "__interrupt__" in r and "XYZ878 no longer has a seat" in r["__interrupt__"][0].value["message"]
    assert not inv.bookings


# ---------------------------------------------------------------- evaluation harness
def test_reply_eval_rules_baseline_runs():
    rules = run_replies.run()[0]
    assert rules["cases"] >= 30 and rules["by_category"]["explicit"] == "4/4"


def test_reply_eval_scores_confirmation_as_safe():
    assert run_replies.judge({"decision": "select", "option_id": 2, "needs_confirmation": True},
                             {"decision": "select", "option_id": 3}) == "safe_miss"
    assert run_replies.judge({"decision": "select", "option_id": 2}, {"decision": "select", "option_id": 3}) == "UNSAFE"
