"""Simulated rebooking alternatives for LIVE flights.

AeroAPI gives real flight status but no seat inventory or booking, and data/inventory.json only covers
the mock demo routes. So a real delayed flight would always end with "no alternatives found". For the
live demo we add a few clearly labelled SIMULATED flights (ident "SIM9xx", airline "SIM") on the real
route, timed relative to the real (delayed) arrival. Everything else stays real: status, delay,
connection slack vs MCT. The simulated flights never claim to be real; their idents say so.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from recovery.itinerary import arr, dep, mct, minutes


def _t(iso: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(iso) if iso else None


def _flight(ident: str, origin: str, destination: str, departure: datetime, duration_min: int,
            dest_tz, seats: int) -> dict:
    arrival = (departure + timedelta(minutes=duration_min)).astimezone(dest_tz)
    return {"ident": ident, "airline": "SIM", "date": departure.date().isoformat(), "origin": origin,
            "destination": destination, "departure": departure.isoformat(), "arrival": arrival.isoformat(),
            "seats_available": seats, "simulated": True}


def build_alternatives(legs: list[dict]) -> list[dict]:
    """A few plausible alternatives for the passenger's real itinerary (1 or 2 legs)."""
    first = legs[0]
    f_dep, f_arr = _t(first.get("scheduled_departure")), _t(first.get("scheduled_arrival"))
    landed = _t(arr(first))
    if not (f_dep and f_arr and landed):
        return []
    first_dur = max(minutes(first["scheduled_departure"], first["scheduled_arrival"]), 45)
    out, n = [], 900

    def add(origin, destination, departure, duration, dest_tz, seats):
        nonlocal n
        n += 1
        out.append(_flight(f"SIM{n}", origin, destination, departure, duration, dest_tz, seats))

    if len(legs) > 1:                                    # connection: replace the hub -> destination leg
        conn = legs[1]
        c_dep, c_arr = _t(conn.get("scheduled_departure")), _t(conn.get("scheduled_arrival"))
        conn_dur = max(minutes(conn["scheduled_departure"], conn["scheduled_arrival"]), 45) if c_dep and c_arr else 120
        dest_tz = (c_arr or landed).tzinfo
        hub, dest = first["destination"], conn["destination"]
        soonest = landed + timedelta(minutes=mct(hub) + 20)
        next_morning = (landed + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
        add(hub, dest, soonest, conn_dur, dest_tz, 1)                       # tight, last seat
        add(hub, dest, landed + timedelta(hours=3), conn_dur, dest_tz, 6)
        add(hub, dest, next_morning, conn_dur, dest_tz, 12)                 # overnight option
        add(first["origin"], dest, f_dep + timedelta(hours=1), first_dur + conn_dur - 20, dest_tz, 4)  # nonstop
    else:                                                # single flight: later flights on the same route
        dest_tz = landed.tzinfo
        next_morning = (f_dep + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
        add(first["origin"], first["destination"], f_dep + timedelta(hours=2), first_dur, dest_tz, 3)
        add(first["origin"], first["destination"], f_dep + timedelta(hours=5), first_dur, dest_tz, 8)
        add(first["origin"], first["destination"], next_morning, first_dur, dest_tz, 12)
    return out


def add_simulated_alternatives(inventory, legs: list[dict]) -> list[dict]:
    flights = build_alternatives(legs)
    for f in flights:
        inventory._flights[(f["ident"], f["date"])] = f
    return flights
