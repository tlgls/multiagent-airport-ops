"""Tests for the mock provider, the connection check and the basic (retain) path. No network."""
from datetime import date

import pytest

from recovery.agents.connections import evaluate_connection
from recovery.graph import build_graph
from recovery.tools.mock_status import MockStatusProvider

AIRPORTS = {"ORD": {"mct_minutes": 60}}


def leg(ident, origin, dest, dep=None, arr=None, status="on_time"):
    return {"ident": ident, "origin": origin, "destination": dest, "status": status,
            "estimated_departure": dep, "estimated_arrival": arr}


def run(message, connect=None, provider=None):
    graph = build_graph(provider=provider or MockStatusProvider(), today=date(2026, 11, 27))
    state = {"message": message, "passenger_info": {"name": "Test", "email": None}, "connecting_ident": connect}
    return graph.invoke(state, {"configurable": {"thread_id": "t"}})


# ---------------------------------------------------------------- pure rule
@pytest.mark.parametrize("arrive,depart,decision,slack", [
    ("2026-11-30T19:20:00-06:00", "2026-11-30T20:05:00-06:00", "rebook", 45),   # below MCT
    ("2026-11-30T19:20:00-06:00", "2026-11-30T20:20:00-06:00", "retain", 60),   # exactly MCT is enough
    ("2026-11-30T19:20:00-06:00", "2026-11-30T19:10:00-06:00", "rebook", -10),  # departs before we land
])
def test_slack_vs_mct(arrive, depart, decision, slack):
    r = evaluate_connection(leg("A1", "DFW", "ORD", arr=arrive), leg("B2", "ORD", "YUL", dep=depart), AIRPORTS)
    assert (r["decision"], r["slack_minutes"], r["mct_minutes"]) == (decision, slack, 60)


def test_timezones_are_compared_correctly():
    # Lands 19:20 at -06:00; next flight leaves 20:30 at -05:00 (= 19:30 at -06:00), so slack is 10 min.
    # Ignoring the offsets would wrongly give 70 min.
    r = evaluate_connection(leg("A1", "DFW", "ORD", arr="2026-11-30T19:20:00-06:00"),
                            leg("B2", "ORD", "BOS", dep="2026-11-30T20:30:00-05:00"), AIRPORTS)
    assert r["slack_minutes"] == 10 and r["decision"] == "rebook"


def test_no_connection_is_retained():
    r = evaluate_connection(leg("A1", "DFW", "ORD", arr="2026-11-30T19:20:00-06:00"), None, AIRPORTS)
    assert (r["decision"], r["reason"]) == ("retain", "no_connection")


def test_cancelled_flights_and_missing_times_rebook():
    ok = leg("B2", "ORD", "BOS", dep="2026-11-30T21:00:00-06:00")
    assert evaluate_connection(leg("A1", "DFW", "ORD", status="cancelled"), ok, AIRPORTS)["reason"] == "first_leg_cancelled"
    assert evaluate_connection(leg("A1", "DFW", "ORD", arr="2026-11-30T19:20:00-06:00"),
                               leg("B2", "ORD", "BOS", status="cancelled"), AIRPORTS)["reason"] == "connecting_leg_cancelled"
    assert evaluate_connection(leg("A1", "DFW", "ORD"), ok, AIRPORTS)["reason"] == "missing_times"


def test_unknown_airport_uses_flagged_default():
    r = evaluate_connection(leg("A1", "DFW", "SEA", arr="2026-11-30T19:00:00-06:00"),
                            leg("B2", "SEA", "YVR", dep="2026-11-30T20:00:00-06:00"), AIRPORTS)
    assert (r["mct_source"], r["mct_minutes"]) == ("default", 45)


# ---------------------------------------------------------------- mock provider
def test_mock_provider_found_missing_and_failing():
    p = MockStatusProvider(fail_idents=["XYZ400"])
    s = p.get_status("xyz123", "2026-11-30")
    assert (s.status, s.delay_minutes, s.source) == ("delayed", 120, "mock")
    assert p.get_status("XYZ999", "2026-11-30").status == "not_found"
    assert p.get_status("XYZ400", "2026-11-12").status == "error"


# ---------------------------------------------------------------- end to end
def test_midterm_scenario_misses_connection():
    r = run("Flight XYZ123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed.", connect="XYZ876")
    assert r["route"] == "Passenger_Connections"
    check = r["connection_check"]
    assert (check["decision"], check["slack_minutes"], check["mct_minutes"]) == ("rebook", 45, 60)
    assert r["passenger"]["final_destination"] == "YUL"
    assert not any(e.get("skeleton") for e in r["log"] if e["agent"] == "Passenger_Connections")


def test_short_delay_keeps_connection_with_grounded_message():
    r = run("Flight XYZ140 from Dallas to Chicago at 12 PM on 11/12/2026 looks delayed.", connect="XYZ230")
    assert r["connection_check"]["decision"] == "retain" and r["connection_check"]["slack_minutes"] == 65
    msg = r["passenger_message"]
    assert "65 min" in msg and "60 min" in msg and "still works" in msg and "skeleton" not in msg
    assert "booked" not in msg.lower() and "confirmed" not in msg.lower()


def test_delayed_flight_without_connection():
    r = run("Flight XYZ140 from Dallas to Chicago at 12 PM on 11/12/2026 looks delayed.")
    assert r["connection_check"]["reason"] == "no_connection"
    assert "no connecting flight" in r["passenger_message"]


def test_on_time_flight_never_reaches_connection_check():
    r = run("Flight XYZ400 on 11/12/2026 at 9 AM, is it delayed?")
    assert r["route"] == "no_status_update" and "connection_check" not in r


def test_tool_failure_is_reported_not_invented():
    r = run("Flight XYZ123 on 11/30/2026 is delayed", provider=MockStatusProvider(fail_idents=["XYZ123"]))
    assert r["route"] == "no_status_update"
    assert "couldn't reach the flight status service" in r["passenger_message"]
    assert "connection_check" not in r
