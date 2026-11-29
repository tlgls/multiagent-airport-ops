"""Builds a passenger reservation from verified live flight data.

There is no stored passenger database: the reservation is created from what the
Flight Status tool returns, so every leg's airports and times are real AeroAPI data.
"""
from __future__ import annotations

import secrets
import string
from datetime import datetime
from typing import Optional

LEG_FIELDS = ("ident", "origin", "destination", "aircraft_type", "status", "raw_status",
              "scheduled_departure", "estimated_departure", "scheduled_arrival", "estimated_arrival",
              "delay_minutes", "delay_reason", "fa_flight_id")


def new_pnr() -> str:
    """Six-character confirmation code, no easily confused characters."""
    alphabet = "".join(c for c in string.ascii_uppercase + string.digits if c not in "O0I1")
    return "".join(secrets.choice(alphabet) for _ in range(6))


def leg_from_status(status: dict) -> dict:
    return {k: status.get(k) for k in LEG_FIELDS}


def build_reservation(name: Optional[str], email: Optional[str], legs: list[dict], party_size: int = 1) -> dict:
    return {
        "pnr": new_pnr(),
        "name": name or "Passenger",
        "email": email,
        "party_size": party_size,
        "legs": legs,
        "itinerary": [leg["ident"] for leg in legs],
        "origin": legs[0]["origin"],
        "final_destination": legs[-1]["destination"],
        "source": "aeroapi",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }