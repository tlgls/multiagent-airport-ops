"""Inventory tool: search alternative flights, re-check seats, book a seat (all mock).

AeroAPI gives flight *status* but has no seat inventory or booking, so this part is mock
in any setup. Same idea as the status tool: one small class with a clear interface, so a
real booking system could replace it later without touching the agents.

Seat counts live in memory, so booking really changes them during a run. `sell_out()`
simulates another customer taking the last seat (the midterm "breaking scenario").
"""
from __future__ import annotations

import copy
import json
import secrets
import string
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from recovery import config


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


class InventoryProvider:
    def __init__(self, path: Optional[Path] = None, fail: bool = False):
        raw = json.loads(Path(path or config.DATA_DIR / "inventory.json").read_text())
        self._flights = {(f["ident"], f["date"]): copy.deepcopy(f) for f in raw["flights"]}
        self.fail = fail                          # simulate the inventory system being down
        self.bookings: list[dict] = []

    def _check_up(self):
        if self.fail:
            raise ConnectionError("simulated inventory system failure")

    def flights_between(self, origin: str, destination: str) -> list[dict]:
        """All scheduled flights on one route, including full ones (the caller decides)."""
        self._check_up()
        return [dict(f) for f in self._flights.values()
                if f["origin"] == origin and f["destination"] == destination]

    def flights_from(self, origin: str) -> list[dict]:
        self._check_up()
        return [dict(f) for f in self._flights.values() if f["origin"] == origin]

    def check_availability(self, ident: str, date: str) -> dict:
        """Live re-check right before confirming. Never trust the seat count shown earlier."""
        self._check_up()
        f = self._flights.get((ident, date))
        if f is None:
            return {"ident": ident, "date": date, "exists": False, "seats_available": 0}
        return {"ident": ident, "date": date, "exists": True, "seats_available": f["seats_available"]}

    def book_seat(self, ident: str, date: str, pnr: str) -> dict:
        """Takes one seat. Returns ok=False (no exception) if the seat is gone."""
        self._check_up()
        f = self._flights.get((ident, date))
        if f is None or f["seats_available"] < 1:
            return {"ok": False, "ident": ident, "date": date, "reason": "no seats available"}
        f["seats_available"] -= 1
        alphabet = "".join(c for c in string.ascii_uppercase + string.digits if c not in "O0I1")
        record = {"ok": True, "ident": ident, "date": date, "pnr": pnr,
                  "ticket": "TK" + "".join(secrets.choice(alphabet) for _ in range(8))}
        self.bookings.append(record)
        return record

    def release_seat(self, ident: str, date: str):
        """Undo a booking (used if a multi-leg booking fails halfway)."""
        f = self._flights.get((ident, date))
        if f is not None:
            f["seats_available"] += 1
        self.bookings = [b for b in self.bookings if not (b["ident"] == ident and b["date"] == date)]

    def sell_out(self, idents: Iterable[str]):
        """Demo/test helper: someone else books the remaining seats on these flights."""
        for (ident, _), f in self._flights.items():
            if ident in set(idents):
                f["seats_available"] = 0
