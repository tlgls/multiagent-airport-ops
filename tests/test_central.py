"""Tests for the central agent and the AeroAPI Flight Status tool.

no network: AeroAPI responses are faked at the HTTP-session level, and graph tests use a
tiny stand-in provider that returns FlightStatus objects built from the same AeroAPI shapes.
"""
from datetime import date

import pytest

from recovery.agents.central import make_central_agent, parse_report
from recovery.graph import build_graph
from recovery.tools.flight_status import AeroAPIStatusProvider, FlightStatus, classify

TODAY = date(2026, 10, 29)


# ---------------------------------------------------------------- parsing
@pytest.mark.parametrize("msg,expected", [
    ("Flight AA1793 out of Dallas seems to be delayed, it was supposed to fly out at 3:00 PM on 10/29/2026 and arrive in Chicago.",
     {"ident": "AA1793", "date": "2026-10-29", "claimed_time": "15:00", "claimed_origin": "DFW", "claimed_destination": "ORD"}),
    ("my flight aa 1793 to Chicago from Dallas on Oct 30 at 9am",
     {"ident": "AA1793", "date": "2026-10-30", "claimed_time": "09:00", "claimed_origin": "DFW", "claimed_destination": "ORD"}),
    ("Is UA512 on 2026-10-29 at 18:45 delayed?", {"ident": "UA512", "date": "2026-10-29", "claimed_time": "18:45"}),
    ("flight B6 22 tomorrow", {"ident": "B622", "date": "2026-10-30"}),
])
def test_parse_report(msg, expected):
    parsed = parse_report(msg, today=TODAY)
    for k, v in expected.items():
        assert parsed[k] == v, (k, parsed)


def test_parse_does_not_mistake_words_for_flight_numbers():
    assert parse_report("it left at 3 pm today", today=TODAY)["ident"] is None


def test_classify_rules():
    assert classify(False, "2026-10-29T15:00:00-05:00", "2026-10-29T15:10:00-05:00") == ("on_time", 10)
    assert classify(False, "2026-10-29T15:00:00-05:00", "2026-10-29T18:00:00-05:00") == ("delayed", 180)
    assert classify(True, "2026-10-29T15:00:00-05:00", None)[0] == "cancelled"


# ---------------------------------------------------------------- stand-in provider
def status(ident, day, origin, dest, sched_out, est_out, sched_in, est_in, cancelled=False):
    st, delay = classify(cancelled, sched_out, est_out)
    return FlightStatus(ident=ident, date=day, status=st, source="aeroapi", raw_status="Scheduled",
                        origin=origin, destination=dest, scheduled_departure=sched_out,
                        estimated_departure=est_out, scheduled_arrival=sched_in,
                        estimated_arrival=est_in, delay_minutes=delay)


FLIGHTS = {
    ("AA1793", "2026-10-29"): status("AA1793", "2026-10-29", "DFW", "ORD",
                                    "2026-10-29T15:00:00-05:00", "2026-10-29T18:00:00-05:00",
                                    "2026-10-29T17:20:00-05:00", "2026-10-29T20:20:00-05:00"),
    ("AA2001", "2026-10-29"): status("AA2001", "2026-10-29", "ORD", "BOS",
                                    "2026-10-29T18:30:00-05:00", "2026-10-29T18:30:00-05:00",
                                    "2026-10-29T21:45:00-04:00", "2026-10-29T21:45:00-04:00"),
    ("AA2400", "2026-10-29"): status("AA2400", "2026-10-29", "DFW", "ORD",
                                    "2026-10-29T09:00:00-05:00", "2026-10-29T09:05:00-05:00",
                                    "2026-10-29T11:20:00-05:00", "2026-10-29T11:25:00-05:00"),
    ("UA9", "2026-10-29"): status("UA9", "2026-10-29", "LAX", "SFO",
                                 "2026-10-29T19:00:00-07:00", "2026-10-29T19:00:00-07:00",
                                 "2026-10-29T20:30:00-07:00", "2026-10-29T20:30:00-07:00"),
}


class StandInProvider:
    def __init__(self):
        self.calls = []

    def get_status(self, ident, flight_date):
        self.calls.append((ident, flight_date))
        return FLIGHTS.get((ident, flight_date)) or FlightStatus(
            ident=ident, date=flight_date, status="not_found", source="aeroapi", error="no such flight")


def run(message, name=None, connect=None):
    graph = build_graph(provider=StandInProvider(), today=TODAY)
    state = {"message": message, "passenger_info": {"name": name, "email": None}, "connecting_ident": connect}
    return graph.invoke(state, {"configurable": {"thread_id": message + str(connect)}})


# ---------------------------------------------------------------- central agent
def test_delayed_flight_builds_reservation_and_routes_on():
    r = run("Flight AA1793 out of Dallas, 3:00 PM today, to Chicago", name="Jordan Lee", connect="AA2001")
    assert r["route"] == "Passenger_Connections"
    res = r["passenger"]
    assert res["name"] == "Jordan Lee" and len(res["pnr"]) == 6
    assert res["itinerary"] == ["AA1793", "AA2001"]
    assert res["origin"] == "DFW" and res["final_destination"] == "BOS"
    assert res["legs"][0]["estimated_arrival"] == "2026-10-29T20:20:00-05:00"
    assert r["discrepancies"] == []


def test_on_time_routes_to_no_status_update():
    r = run("Is flight AA2400 today on time?")
    assert r["route"] == "no_status_update" and "on time" in r["passenger_message"]
    assert r["passenger"]["itinerary"] == ["AA2400"]


def test_unknown_flight_makes_no_reservation():
    r = run("Flight AA9999 today is delayed")
    assert r["status"]["status"] == "not_found" and r["passenger"] is None


def test_missing_info_asks_passenger():
    r = run("my flight out of Dallas seems delayed")
    assert r["status"]["status"] == "needs_info" and "flight number" in r["passenger_message"]


def test_connection_that_does_not_line_up_is_flagged_and_skipped():
    r = run("Flight AA1793 today", connect="UA9")
    assert r["passenger"]["itinerary"] == ["AA1793"]
    assert any("departs LAX" in d for d in r["discrepancies"])


def test_unverifiable_connection_is_flagged():
    r = run("Flight AA1793 today", connect="AA7777")
    assert r["passenger"]["itinerary"] == ["AA1793"]
    assert any("Couldn't verify connecting flight AA7777" in d for d in r["discrepancies"])


def test_report_mismatches_are_flagged_not_acted_on():
    r = run("Flight AA1793 from Dallas to Boston at 2:00 PM today")
    assert r["route"] == "Passenger_Connections"
    assert any("14:00" in d for d in r["discrepancies"])
    assert any("destination BOS" in d for d in r["discrepancies"])


# ---------------------------------------------------------------- AeroAPI provider (faked HTTP)
class FakeResp:
    def __init__(self, code, payload=None):
        self.status_code, self._payload, self.text = code, payload or {}, ""

    def json(self):
        return self._payload

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self, resp):
        self.resp, self.headers, self.calls = resp, {}, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return self.resp


AERO_PAYLOAD = {"flights": [{
    "ident": "AAL1793", "fa_flight_id": "AAL1793-1762000000-airline-0001", "status": "Delayed",
    "cancelled": False, "aircraft_type": "A321",
    "origin": {"code_iata": "DFW", "timezone": "America/Chicago"},
    "destination": {"code_iata": "ORD", "timezone": "America/Chicago"},
    "scheduled_out": "2026-10-29T20:00:00Z", "estimated_out": "2026-10-29T21:05:00Z",
    "scheduled_in": "2026-10-29T22:25:00Z", "estimated_in": "2026-10-29T23:30:00Z",
}]}


@pytest.fixture
def in_window(monkeypatch):
    monkeypatch.setattr(AeroAPIStatusProvider, "in_window", classmethod(lambda cls, d, now=None: True))


def test_aeroapi_sends_key_header_and_normalizes(in_window):
    session = FakeSession(FakeResp(200, AERO_PAYLOAD))
    p = AeroAPIStatusProvider(api_key="test-key", session=session)
    st = p.get_status("AAL1793", "2026-10-29")
    assert session.headers["x-apikey"] == "test-key"
    assert session.calls[0][0].endswith("/flights/AAL1793")
    assert st.status == "delayed" and st.delay_minutes == 65
    assert st.origin == "DFW" and st.scheduled_departure.startswith("2026-10-29T15:00")  # converted to local
    p.get_status("AAL1793", "2026-10-29")            # served from cache
    assert len(session.calls) == 1


def test_aeroapi_bad_key_becomes_error_status(in_window):
    p = AeroAPIStatusProvider(api_key="bad", session=FakeSession(FakeResp(401)))
    st = p.get_status("AAL1793", "2026-10-29")
    assert st.status == "error" and "401" in st.error


def test_aeroapi_error_routes_to_no_status_update(in_window):
    agent = make_central_agent(AeroAPIStatusProvider(api_key="bad", session=FakeSession(FakeResp(401))), today=TODAY)
    out = agent({"message": "Flight AA1793 today from Dallas"})
    assert out["route"] == "no_status_update" and out["status"]["status"] == "error"
    assert out["passenger"] is None


def test_aeroapi_out_of_window_never_calls_api():
    session = FakeSession(FakeResp(200, AERO_PAYLOAD))
    st = AeroAPIStatusProvider(api_key="k", session=session).get_status("AA1793", "2030-01-01")
    assert st.status == "error" and "outside AeroAPI's live window" in st.error
    assert session.calls == []


def test_missing_key_fails_clearly():
    from recovery.tools.flight_status import AeroAPIError
    with pytest.raises(AeroAPIError, match="AEROAPI_KEY"):
        AeroAPIStatusProvider(api_key="")