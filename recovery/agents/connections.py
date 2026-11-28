"""Passenger_Connections: can the passenger still make the connecting flight?

Pure arithmetic, no LLM: slack = connecting departure - first flight's (updated) arrival,
compared with the minimum connection time (MCT) of the connection airport.

`evaluate_connection` is a plain function so the Feasibility Checker and Rebooking can reuse
it later to validate alternative itineraries with exactly the same rule.
"""
from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from typing import Optional

from recovery import config
from recovery.state import RecoveryState
from recovery.tools.flight_status import CANCELLED


@lru_cache(maxsize=1)
def load_airports() -> dict:
    return json.loads((config.DATA_DIR / "airports.json").read_text())


def _arrival(leg: dict) -> Optional[str]:
    return leg.get("estimated_arrival") or leg.get("scheduled_arrival")


def _departure(leg: dict) -> Optional[str]:
    return leg.get("estimated_departure") or leg.get("scheduled_departure")


def evaluate_connection(first_leg: dict, next_leg: Optional[dict], airports: Optional[dict] = None) -> dict:
    """Return {"decision": "retain" | "rebook", "reason": ..., "slack_minutes": ..., "mct_minutes": ...}."""
    airports = load_airports() if airports is None else airports
    hub = first_leg.get("destination")
    info = airports.get(hub)
    mct = info["mct_minutes"] if info else config.DEFAULT_MCT_MINUTES
    result = {
        "hub": hub, "mct_minutes": mct, "mct_source": "airports.json" if info else "default",
        "first_flight": first_leg.get("ident"), "next_flight": (next_leg or {}).get("ident"),
        "arrival": _arrival(first_leg), "next_departure": _departure(next_leg) if next_leg else None,
        "slack_minutes": None,
    }

    if first_leg.get("status") == CANCELLED:
        return {**result, "decision": "rebook", "reason": "first_leg_cancelled"}
    if next_leg is None:
        return {**result, "decision": "retain", "reason": "no_connection"}
    if next_leg.get("status") == CANCELLED:
        return {**result, "decision": "rebook", "reason": "connecting_leg_cancelled"}
    if not result["arrival"] or not result["next_departure"]:
        # We can't prove the connection works, so be conservative and look for alternatives.
        return {**result, "decision": "rebook", "reason": "missing_times"}

    slack = round((datetime.fromisoformat(result["next_departure"])
                   - datetime.fromisoformat(result["arrival"])).total_seconds() / 60)
    result["slack_minutes"] = slack
    if slack < mct:
        return {**result, "decision": "rebook", "reason": "below_mct"}
    return {**result, "decision": "retain", "reason": "meets_mct"}


def passenger_connections(state: RecoveryState) -> dict:
    legs = state["passenger"]["legs"]
    result = evaluate_connection(legs[0], legs[1] if len(legs) > 1 else None)
    return {"connection_check": result,
            "log": [{"agent": "Passenger_Connections", "event": result["decision"], "detail": result}]}
