"""Feasibility Checker + booking. Deterministic Python only, no LLM.

Checks on the passenger's chosen itinerary (kept legs + new legs):
  1. complete    - every leg has flight number, airports and times
  2. continuous  - each leg departs from where the previous one landed
  3. chronology  - each leg lands after it departs; no connection goes back in time
  4. MCT         - every connection meets the hub's minimum connection time
  5. destination - the trip still ends at the passenger's final destination
  6. seats       - LIVE re-check of seats right now (fixes the midterm breaking scenario)

If only seats fail, we go back to Rebooking with fresh options (max MAX_ATTEMPTS times).
Any other failure means our own search produced a bad option -> human_review.
"""
from __future__ import annotations

from recovery.itinerary import arr, dep, layovers, minutes
from recovery.state import RecoveryState

MAX_ATTEMPTS = 2


def check_itinerary(keep: list[dict], new_legs: list[dict], origin: str, final_destination: str,
                    inventory, party_size: int = 1, held: frozenset = frozenset()) -> dict:
    """`held` = flights the passenger already has a seat on (no new seat needed)."""
    violations, seat_issues = [], []
    legs = keep + new_legs

    for l in legs:
        if not (l.get("ident") and l.get("origin") and l.get("destination") and dep(l) and arr(l)):
            violations.append(f"{l.get('ident', '?')}: missing flight details")
    if violations:
        return {"passed": False, "violations": violations, "seat_issues": [], "layovers": []}

    if new_legs and new_legs[0]["origin"] != origin:
        violations.append(f"{new_legs[0]['ident']} departs {new_legs[0]['origin']}, expected {origin}")
    for a, b in zip(legs, legs[1:]):
        if a["destination"] != b["origin"]:
            violations.append(f"{a['ident']} lands at {a['destination']} but {b['ident']} departs {b['origin']}")
    for l in legs:
        if minutes(dep(l), arr(l)) <= 0:
            violations.append(f"{l['ident']} arrives before it departs")

    stops = layovers(legs)
    for s in stops:
        if s["slack_minutes"] < 0:
            violations.append(f"{s['to_flight']} leaves {s['hub']} before {s['from_flight']} lands")
        elif s["slack_minutes"] < s["mct_minutes"]:
            violations.append(f"{s['hub']} connection is {s['slack_minutes']} min, minimum is {s['mct_minutes']} min")

    if legs[-1]["destination"] != final_destination:
        violations.append(f"itinerary ends at {legs[-1]['destination']}, not {final_destination}")

    for l in (l for l in new_legs if l["ident"] not in held):
        live = inventory.check_availability(l["ident"], l["date"])
        if live["seats_available"] < party_size:
            seat_issues.append(f"{l['ident']} no longer has a seat available")

    return {"passed": not violations and not seat_issues, "violations": violations + seat_issues,
            "seat_issues": seat_issues, "layovers": stops,
            "overnight": any(s["overnight"] for s in stops)}


def make_feasibility_checker(inventory):
    def feasibility_checker(state: RecoveryState) -> dict:
        choice, passenger = state["approval"]["choice"], state["passenger"]
        attempts = state.get("rebook_attempts", 0)
        try:
            result = check_itinerary(choice["keep"], choice["legs"], choice["origin"], passenger["final_destination"],
                                     inventory, passenger.get("party_size", 1), frozenset(passenger["itinerary"]))
        except Exception as exc:
            result = {"passed": False, "violations": [f"could not re-check seats: {exc}"],
                      "seat_issues": [], "tool_error": True}
        out = {"feasibility": result,
               "log": [{"agent": "Feasibility_Checker", "event": "passed" if result["passed"] else "failed",
                        "detail": result["violations"]}]}
        if not result["passed"] and result["seat_issues"] and len(result["seat_issues"]) == len(result["violations"]):
            out["rebook_attempts"] = attempts + 1
            out["rebook_note"] = ("Sorry, " + "; ".join(result["seat_issues"]) +
                                  " (someone else booked it while you were deciding). Here are updated options.")
        return out
    return feasibility_checker


def route_feasibility(state: RecoveryState) -> str:
    f = state["feasibility"]
    if f["passed"]:
        return "passed"
    only_seats = f["seat_issues"] and len(f["seat_issues"]) == len(f["violations"])
    return "rebook" if only_seats and state.get("rebook_attempts", 0) <= MAX_ATTEMPTS else "review"


def make_confirm_booking(inventory):
    def confirm_booking(state: RecoveryState) -> dict:
        """Calls the booking tool for every new leg. All-or-nothing: if one leg fails,
        the seats already taken are released, and we go back to Rebooking."""
        choice, pnr = state["approval"]["choice"], state["passenger"]["pnr"]
        held = set(state["passenger"]["itinerary"])
        done = []
        for l in (l for l in choice["legs"] if l["ident"] not in held):     # never re-book a seat they hold
            r = inventory.book_seat(l["ident"], l["date"], pnr)
            if not r["ok"]:
                for d in done:
                    inventory.release_seat(d["ident"], d["date"])
                booking = {"confirmed": False, "reason": f"{l['ident']}: {r['reason']}"}
                return {"booking": booking, "rebook_attempts": state.get("rebook_attempts", 0) + 1,
                        "rebook_note": f"Booking failed ({booking['reason']}). Here are updated options.",
                        "log": [{"agent": "confirm_booking", "event": "failed", "detail": booking}]}
            done.append(r)
        booking = {"confirmed": True, "pnr": pnr, "tickets": done,
                   "itinerary": [l["ident"] for l in choice["keep"] + choice["legs"]]}
        return {"booking": booking, "log": [{"agent": "confirm_booking", "event": "booked", "detail": booking}]}
    return confirm_booking


def route_booking(state: RecoveryState) -> str:
    if state["booking"]["confirmed"]:
        return "booked"
    return "rebook" if state.get("rebook_attempts", 0) <= MAX_ATTEMPTS else "review"
