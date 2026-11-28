"""Mock Flight Status provider: reads data/mock_status.json instead of calling AeroAPI.

It has the same interface as AeroAPIStatusProvider (`get_status(ident, flight_date)` returning
a FlightStatus), so the rest of the graph cannot tell the difference. We use it for the demo
and the evaluation because mock data lets us control exactly what happens (delays, missing
flights, tool failures), which live data cannot.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

from recovery import config
from recovery.tools.flight_status import ERROR, NOT_FOUND, FlightStatus, classify


class MockStatusProvider:
    def __init__(self, path: Optional[Path] = None, fail_idents: Iterable[str] = ()):
        raw = json.loads(Path(path or config.DATA_DIR / "mock_status.json").read_text())
        self._flights = {k: v for k, v in raw.items() if not k.startswith("_")}
        self.fail_idents = {i.upper() for i in fail_idents}   # idents that simulate a tool failure
        self.calls: list[tuple[str, str]] = []                # (ident, date) log, handy in tests

    def get_status(self, ident: str, flight_date: str) -> FlightStatus:
        ident = ident.upper().replace(" ", "")
        self.calls.append((ident, flight_date))

        if ident in self.fail_idents:
            return FlightStatus(ident=ident, date=flight_date, status=ERROR, source="mock",
                                error="simulated flight-status tool failure")

        f = self._flights.get(f"{ident}|{flight_date}")
        if f is None:
            return FlightStatus(ident=ident, date=flight_date, status=NOT_FOUND, source="mock",
                                error=f"mock data has no {ident} departing on {flight_date}")

        status, delay = classify(bool(f.get("cancelled")), f.get("scheduled_out"), f.get("estimated_out"))
        return FlightStatus(
            ident=ident, date=flight_date, status=status, source="mock",
            raw_status=f.get("status"), origin=f.get("origin"), destination=f.get("destination"),
            aircraft_type=f.get("aircraft_type"),
            scheduled_departure=f.get("scheduled_out"), estimated_departure=f.get("estimated_out"),
            scheduled_arrival=f.get("scheduled_in"), estimated_arrival=f.get("estimated_in"),
            delay_minutes=delay, delay_reason=f.get("delay_reason"),
        )
