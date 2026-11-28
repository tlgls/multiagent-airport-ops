"""Rebooking, passenger approval, feasibility and booking. Mock data only, no network or LLM."""
from datetime import date

import pytest
from langgraph.types import Command

from recovery.agents.feasibility import check_itinerary
from recovery.agents.rebooking import interpret_reply, plan_search, rank, search_itineraries
from recovery.graph import build_graph
from recovery.tools.inventory import InventoryProvider
from recovery.tools.mock_status import MockStatusProvider

MIDTERM = "My Flight XYZ123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed. Final destination Montreal."


def start(message=MIDTERM, connect="XYZ876", inventory=None, thread="t"):
    inventory = inventory or InventoryProvider()
    graph = build_graph(provider=MockStatusProvider(), inventory=inventory, today=date(2026, 11, 28))
    cfg = {"configurable": {"thread_id": thread}}
    r = graph.invoke({"message": message, "passenger_info": {"name": "Test"}, "connecting_ident": connect}, cfg)
    return graph, cfg, inventory, r


def reply(graph, cfg, text):
    return graph.invoke(Command(resume=text), cfg)


def option_idents(r):
    return [" + ".join(l["ident"] for l in o["legs"]) for o in r["__interrupt__"][0].value["options"]]


# ---------------------------------------------------------------- search rules
def strategies(r):
    return {p["strategy"]: p for p in r["search"]["strategies"]}


def test_delayed_first_leg_offers_both_strategies():
    _, _, _, r = start()
    s = strategies(r)
    hub, origin = s["change_connection"], s["reroute_from_origin"]
    assert (hub["origin"], [l["ident"] for l in hub["keep"]]) == ("ORD", ["XYZ123"])
    assert hub["earliest_departure"].startswith("2026-11-30T20:20")         # 19:20 arrival + 60 min MCT
    assert (origin["origin"], origin["keep"]) == ("DFW", [])
    excluded = {e["flights"]: e["reason"] for e in r["excluded_options"]}
    assert excluded["XYZ876"] == excluded["XYZ870"] == "departs before you can make it"
    assert excluded["XYZ874"] == "no seats available"


def test_options_are_grouped_and_ranked_nonstop_then_arrival():
    _, _, _, r = start()
    opts = r["__interrupt__"][0].value["options"]
    assert option_idents(r) == ["XYZ878", "XYZ882", "XYZ990", "XYZ127 + XYZ876"]
    assert [o["strategy"] for o in opts] == ["change_connection"] * 2 + ["reroute_from_origin"] * 2
    assert opts[1]["overnight"] is True and opts[3]["reuses"] == ["XYZ876"]
    msg = r["__interrupt__"][0].value["message"]
    assert "Keep your flight XYZ123" in msg and "Leave DFW on a different routing" in msg


def test_every_offered_option_passes_the_feasibility_rules():
    _, _, inv, r = start()
    for o in r["rebooking_options"]:
        res = check_itinerary(o["keep"], o["legs"], o["origin"], "YUL", inv, held=frozenset(["XYZ123", "XYZ876"]))
        assert res["passed"], (o, res)


def test_first_leg_cancelled_searches_from_origin_only():
    _, _, _, r = start("Flight XYZ125 from Dallas on 11/30/2026 was cancelled", connect="XYZ876")
    assert list(strategies(r)) == ["reroute_from_origin"]
    assert "XYZ990" in option_idents(r)                               # direct DFW -> YUL


def test_departed_first_flight_only_changes_connection():
    _, _, _, r = start("Flight XYZ129 from Dallas on 11/30/2026 is delayed", connect="XYZ876")
    assert r["connection_check"]["slack_minutes"] == 35
    assert list(strategies(r)) == ["change_connection"]
    assert "already departed" in r["__interrupt__"][0].value["message"]


def test_cancelled_second_leg_keeps_first_leg_or_reroutes():
    # First flight is on time; the connecting flight is cancelled.
    _, _, _, r = start("Flight XYZ121 from Dallas on 11/30/2026, is my connection ok?", connect="XYZ877")
    assert r["route"] == "Passenger_Connections"
    assert r["connection_check"]["reason"] == "connecting_leg_cancelled"
    hub = strategies(r)["change_connection"]
    assert [l["ident"] for l in hub["keep"]] == ["XYZ121"] and hub["origin"] == "ORD"


# ---------------------------------------------------------------- reply interpretation
@pytest.mark.parametrize("text,expected", [
    ("1", {"decision": "select", "option_id": 1}),
    ("option 3 please", {"decision": "select", "option_id": 3}),
    ("I'll take XYZ882", {"decision": "select", "option_id": 2}),
    ("I would prefer the earliest available flight", {"decision": "preference", "preferences": ["earliest_departure"]}),
    ("no overnight please", {"decision": "preference", "preferences": ["avoid_overnight"]}),
    ("none of these, I want a refund", {"decision": "declined"}),
    ("what's the weather like?", {"decision": "unclear"}),
    ("7", {"decision": "unclear"}),                                   # not a listed option
])
def test_interpret_reply(text, expected):
    options = [{"option_id": i, "legs": [{"ident": f}]} for i, f in enumerate(["XYZ878", "XYZ882", "XYZ302"], 1)]
    assert interpret_reply(text, options) == expected


def test_avoid_overnight_preference_removes_overnight_option():
    _, _, _, r = start()
    ranked = rank([{k: v for k, v in o.items() if k != "option_id"} for o in r["rebooking_options"]],
                  ["avoid_overnight"])
    assert all(not o["overnight"] for o in ranked) and "XYZ882" not in [o["legs"][0]["ident"] for o in ranked]


# ---------------------------------------------------------------- full flows
def test_happy_path_books_only_after_approval():
    g, cfg, inv, r = start()
    assert "__interrupt__" in r and inv.bookings == []                # paused, nothing booked
    r = reply(g, cfg, "1")
    assert r["outcome"] == "final_confirmation" and r["booking"]["confirmed"]
    assert [b["ident"] for b in inv.bookings] == ["XYZ878"]
    assert inv.check_availability("XYZ878", "2026-11-30")["seats_available"] == 0
    assert "CONFIRMED" in r["passenger_message"] and "XYZ123" in r["passenger_message"]


def test_preference_is_remembered_without_repeating_itinerary():
    g, cfg, _, r = start()
    r = reply(g, cfg, "I'd prefer the earliest available flight")
    assert r["preferences"] == ["earliest_departure"]
    assert option_idents(r)[0] == "XYZ302 + PRT921"                    # earliest departure first now
    assert option_idents(r)[2] == "XYZ127 + XYZ876"
    assert r["search"]["destination"] == "YUL"                         # itinerary came from saved state


def test_seat_taken_while_deciding_is_caught_and_reoffered():
    g, cfg, inv, r = start()
    inv.sell_out(["XYZ878"])                                           # someone else books the last seat
    r = reply(g, cfg, "1")
    assert "__interrupt__" in r and inv.bookings == []
    assert r["feasibility"]["seat_issues"] == ["XYZ878 no longer has a seat available"]
    assert "XYZ878" not in option_idents(r)
    assert "someone else booked it" in r["__interrupt__"][0].value["message"]


def test_overnight_option_mentions_hotels_as_suggestions_only():
    g, cfg, _, r = start()
    r = reply(g, cfg, "XYZ882")
    msg = r["passenger_message"]
    assert "overnight connection at ORD" in msg and "NOT booked" in msg


def test_decline_books_nothing():
    g, cfg, inv, r = start()
    r = reply(g, cfg, "decline")
    assert r["outcome"] == "refund_cancel" and inv.bookings == []
    assert "Nothing has been booked" in r["passenger_message"]


def test_no_seats_anywhere_goes_to_refund_path():
    inv = InventoryProvider()
    inv.sell_out(["XYZ878", "XYZ882", "XYZ302", "PRT921", "XYZ990", "XYZ127"])
    _, _, _, r = start(inventory=inv)
    assert r["outcome"] == "refund_cancel" and "couldn't find any flight" in r["passenger_message"]


def test_inventory_tool_failure_is_reported_not_invented():
    _, _, inv, r = start(inventory=InventoryProvider(fail=True))
    assert r["outcome"] == "human_review" and r["rebooking_options"] == []
    assert "inventory system failure" in r["passenger_message"] and inv.bookings == []


def test_repeated_seat_losses_escalate_to_human_review():
    g, cfg, inv, r = start()
    for _ in range(3):
        first = r["__interrupt__"][0].value["options"][0]
        inv.sell_out([l["ident"] for l in first["legs"]])
        r = reply(g, cfg, "1")
    assert r["outcome"] == "human_review" and inv.bookings == []


def test_booking_is_all_or_nothing():
    inv = InventoryProvider()
    inv.sell_out(["PRT921"])
    assert inv.book_seat("PRT921", "2026-11-30", "ABC123")["ok"] is False
    before = inv.check_availability("XYZ302", "2026-11-30")["seats_available"]
    inv.book_seat("XYZ302", "2026-11-30", "ABC123")
    inv.release_seat("XYZ302", "2026-11-30")
    assert inv.check_availability("XYZ302", "2026-11-30")["seats_available"] == before and inv.bookings == []


def test_reroute_keeps_original_seat_instead_of_rebooking_it():
    g, cfg, inv, r = start()
    r = reply(g, cfg, "XYZ127")
    assert r["booking"]["confirmed"] and [b["ident"] for b in inv.bookings] == ["XYZ127"]
    assert r["booking"]["itinerary"] == ["XYZ127", "XYZ876"]
    assert "Not in your new itinerary: XYZ123" in r["passenger_message"]


def test_retained_connection_never_reaches_rebooking():
    _, _, inv, r = start("Flight XYZ140 from Dallas to Chicago at 12 PM on 11/12/2026 looks delayed.", connect="XYZ230")
    assert r["outcome"] == "final_confirmation" and "rebooking_options" not in r and inv.bookings == []
