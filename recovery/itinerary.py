"""Deterministic itinerary rules shared by Rebooking (to build options) and the
Feasibility Checker (to validate the chosen one). Same rules in both places, no LLM.

Two leg shapes exist:
  - legs from the status tool:  estimated_/scheduled_departure, estimated_/scheduled_arrival
  - legs from inventory:        departure, arrival
`dep()` / `arr()` hide that difference.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from recovery import config
from recovery.agents.connections import load_airports


def dep(leg: dict) -> Optional[str]:
    return leg.get("departure") or leg.get("estimated_departure") or leg.get("scheduled_departure")


def arr(leg: dict) -> Optional[str]:
    return leg.get("arrival") or leg.get("estimated_arrival") or leg.get("scheduled_arrival")


def mct(airport: str) -> int:
    info = load_airports().get(airport)
    return info["mct_minutes"] if info else config.DEFAULT_MCT_MINUTES


def minutes(start_iso: str, end_iso: str) -> int:
    return round((datetime.fromisoformat(end_iso) - datetime.fromisoformat(start_iso)).total_seconds() / 60)


def earliest_onward(leg: dict) -> str:
    """Earliest departure the passenger can make after landing on `leg` (arrival + hub MCT)."""
    return (datetime.fromisoformat(arr(leg)) + timedelta(minutes=mct(leg["destination"]))).isoformat()


def layovers(legs: list[dict]) -> list[dict]:
    """One entry per connection: slack vs MCT and whether the passenger waits overnight.
    Overnight = the next flight leaves on a later local calendar day than the arrival."""
    out = []
    for a, b in zip(legs, legs[1:]):
        landed, leaves = arr(a), dep(b)
        out.append({
            "hub": a["destination"], "from_flight": a["ident"], "to_flight": b["ident"],
            "slack_minutes": minutes(landed, leaves), "mct_minutes": mct(a["destination"]),
            "overnight": datetime.fromisoformat(leaves).date() > datetime.fromisoformat(landed).date(),
        })
    return out
