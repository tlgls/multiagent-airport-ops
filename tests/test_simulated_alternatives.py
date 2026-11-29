"""Live mode: real status + simulated alternatives. Uses a stand-in for AeroAPI (no network)."""
from datetime import date

from langgraph.types import Command

from recovery.graph import build_graph
from recovery.tools.flight_status import FlightStatus, classify
from recovery.tools.inventory import InventoryProvider
from recovery.tools.reservation import leg_from_status
from recovery.tools.simulated_alternatives import add_simulated_alternatives, build_alternatives


class FakeAeroAPI:
    """Looks like AeroAPIStatusProvider: real-world route not in the mock inventory (LGA -> ORD -> SFO)."""
    FLIGHTS = {
        "AAL300": ("LGA", "ORD", "2026-11-29T14:00:00-05:00", "2026-11-29T16:30:00-05:00",
                   "2026-11-29T15:35:00-06:00", "2026-11-29T18:05:00-06:00"),
        "AAL900": ("ORD", "SFO", "2026-11-29T18:00:00-06:00", "2026-11-29T18:00:00-06:00",
                   "2026-11-29T20:30:00-08:00", "2026-11-29T20:30:00-08:00"),
    }

    def get_status(self, ident, flight_date):
        o, d, so, eo, si, ei = self.FLIGHTS[ident]
        status, delay = classify(False, so, eo)
        return FlightStatus(ident=ident, date=flight_date, status=status, source="aeroapi", raw_status="Delayed",
                            origin=o, destination=d, scheduled_departure=so, estimated_departure=eo,
                            scheduled_arrival=si, estimated_arrival=ei, delay_minutes=delay)


def legs():
    api = FakeAeroAPI()
    return [leg_from_status(api.get_status(i, "2026-11-29").to_dict()) for i in ("AAL300", "AAL900")]


def test_alternatives_are_labelled_and_on_the_real_route():
    alts = build_alternatives(legs())
    assert alts and all(a["ident"].startswith("SIM") and a["simulated"] for a in alts)
    assert {(a["origin"], a["destination"]) for a in alts} == {("ORD", "SFO"), ("LGA", "SFO")}


def test_live_flight_gets_rebooked_on_simulated_alternative():
    inv = InventoryProvider()
    add_simulated_alternatives(inv, legs())
    graph = build_graph(provider=FakeAeroAPI(), inventory=inv, today=date(2026, 11, 29))
    cfg = {"configurable": {"thread_id": "live"}}
    r = graph.invoke({"message": "Flight AAL300 on 11/29/2026 is delayed", "passenger_info": {"name": "T"},
                      "connecting_ident": "AAL900"}, cfg)
    assert r["connection_check"]["decision"] == "rebook"            # 18:05 arrival vs 18:00 departure
    opts = r["__interrupt__"][0].value["options"]
    assert opts and all(l["ident"].startswith("SIM") for o in opts for l in o["legs"])
    r = graph.invoke(Command(resume="1"), cfg)
    assert r["booking"]["confirmed"] and "live FlightAware data" in r["passenger_message"]
