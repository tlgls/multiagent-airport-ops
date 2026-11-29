"""Passenger-facing final messages (retained connection, or confirmed rebooking).

Every number comes from state (verified status, connection check, booking tool result);
nothing is generated freely. The word "booked" only appears when the booking tool
returned confirmed=True, and hotel information is labelled as a suggestion.
"""
from __future__ import annotations

from datetime import datetime

from recovery.agents.connections import load_airports
from recovery.agents.policy import policy_block
from recovery.itinerary import arr, dep
from recovery.state import RecoveryState

SOURCE_LABEL = {"aeroapi": "live FlightAware data", "mock": "mock demo data"}


def _clock(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%I:%M %p").lstrip("0")


def compose_retain_message(state: RecoveryState) -> str:
    status, check = state["status"], state["connection_check"]
    source = SOURCE_LABEL.get(status.get("source"), status.get("source"))
    what = {"cancelled": "cancelled", "on_time": "on time"}.get(status["status"],
                                                               f"delayed {status['delay_minutes']} min")
    line1 = (f"Verified with {source}: {status['ident']} is {what}"
             f" and is now expected to arrive at {status['destination']} at {_clock(check['arrival'])}.")

    if check["reason"] == "no_connection":
        line2 = "There is no connecting flight on your reservation, so no connection is affected."
    else:
        line2 = (f"Your connecting flight {check['next_flight']} departs at {_clock(check['next_departure'])}, "
                 f"which leaves {check['slack_minutes']} min. The minimum connection time at {check['hub']} is "
                 f"{check['mct_minutes']} min ({check['mct_source']}), so your original itinerary still works.")
    msg = f"{line1}\n{line2}\nNothing has been changed on your reservation."
    if block := policy_block(state.get("policy"), overnight=False, declined=False):
        msg += "\n\n" + block
    if state.get("discrepancies"):
        msg += "\n\nNote: " + " ".join(state["discrepancies"])
    return msg


def _when(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%a %b %d %I:%M %p").replace(" 0", " ")


def _status_line(status: dict) -> str:
    source = SOURCE_LABEL.get(status.get("source"), status.get("source"))
    what = "cancelled" if status["status"] == "cancelled" else f"delayed {status['delay_minutes']} min"
    return f"Verified with {source}: {status['ident']} is {what}."


def _why_rebooked(check: dict) -> str:
    if check["reason"] == "below_mct" and check["slack_minutes"] < 0:
        return (f"Your flight now lands at {check['hub']} {-check['slack_minutes']} min after your connection "
                f"{check['next_flight']} departs, so that connection no longer works.")
    if check["reason"] == "below_mct":
        return (f"Your connection to {check['next_flight']} would leave only {check['slack_minutes']} min at "
                f"{check['hub']}; the minimum is {check['mct_minutes']} min, so that connection no longer works.")
    return {"first_leg_cancelled": "Your first flight is cancelled.",
            "connecting_leg_cancelled": f"Your connecting flight {check['next_flight']} is cancelled.",
            "missing_times": "I couldn't confirm your connection times, so I looked for alternatives.",
            }.get(check["reason"], "Your original itinerary no longer works.")


def compose_rebooked_message(state: RecoveryState) -> str:
    booking, feas, choice = state["booking"], state["feasibility"], state["approval"]["choice"]
    legs = choice["keep"] + choice["legs"]
    tickets = {t["ident"]: t["ticket"] for t in booking["tickets"]}
    lines = [_status_line(state["status"]), _why_rebooked(state["connection_check"]), "",
             f"CONFIRMED - new itinerary (reservation {booking['pnr']}):"]
    for l in legs:
        tag = f"ticket {tickets[l['ident']]}" if l["ident"] in tickets else "kept from your original booking"
        lines.append(f"  {l['ident']} {l['origin']} -> {l['destination']}  dep {_when(dep(l))}  "
                     f"arr {_when(arr(l))}  ({tag})")
    dropped = [i for i in state["passenger"]["itinerary"] if i not in booking["itinerary"]]
    if dropped:
        lines.append(f"  Not in your new itinerary: {', '.join(dropped)}. Nothing on the original "
                     "booking was cancelled by this system.")
    for s in feas.get("layovers", []):
        if s["overnight"]:
            hotels = load_airports().get(s["hub"], {}).get("hotels", [])
            lines += ["", f"You have an overnight connection at {s['hub']}."]
            if hotels:
                lines.append("Nearby hotels (suggestions only, NOT booked): " +
                             "; ".join(f"{h['name']} ({h['distance']})" for h in hotels))
    if block := policy_block(state.get("policy"), overnight=bool(feas.get("overnight")), declined=False):
        lines += ["", block]
    if state.get("discrepancies"):
        lines += ["", "Note: " + " ".join(state["discrepancies"])]
    return "\n".join(lines)


def final_confirmation(state: RecoveryState) -> dict:
    if (state.get("booking") or {}).get("confirmed"):
        return {"outcome": "final_confirmation", "passenger_message": compose_rebooked_message(state),
                "log": [{"agent": "final_confirmation", "event": "status_update_sent", "detail": "rebooked"}]}
    return {"outcome": "final_confirmation", "passenger_message": compose_retain_message(state),
            "log": [{"agent": "final_confirmation", "event": "status_update_sent", "detail": "retain"}]}
