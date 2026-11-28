"""Flight Status tool: verifies a reported disruption against a status source.

Live data only: FlightAware AeroAPI v4, GET /flights/{ident}.
Returns a normalized FlightStatus, so the Central Agent never sees raw API output.
FlightStatusProvider is the interface, so tests can pass in a stand-in provider.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Protocol
from zoneinfo import ZoneInfo

import requests

from recovery import config

# Normalized status values the Central Agent routes on.
ON_TIME = "on_time"
DELAYED = "delayed"
CANCELLED = "cancelled"
NOT_FOUND = "not_found"
ERROR = "error"
DISRUPTED = {DELAYED, CANCELLED}


@dataclass
class FlightStatus:
    ident: str
    date: str                       # local departure date, YYYY-MM-DD
    status: str                     # one of the normalized values above
    source: str                     # "aeroapi"
    raw_status: Optional[str] = None
    origin: Optional[str] = None
    destination: Optional[str] = None
    aircraft_type: Optional[str] = None
    scheduled_departure: Optional[str] = None   # ISO 8601 with offset
    estimated_departure: Optional[str] = None
    scheduled_arrival: Optional[str] = None
    estimated_arrival: Optional[str] = None
    delay_minutes: int = 0
    delay_reason: Optional[str] = None
    error: Optional[str] = None
    fa_flight_id: Optional[str] = None
    checked_at: str = field(default_factory=lambda: datetime.now().astimezone().isoformat(timespec="seconds"))

    def to_dict(self) -> dict:
        return asdict(self)


class FlightStatusProvider(Protocol):
    def get_status(self, ident: str, flight_date: str) -> FlightStatus: ...


def _minutes_between(start_iso: Optional[str], end_iso: Optional[str]) -> int:
    if not start_iso or not end_iso:
        return 0
    start = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
    end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    return round((end - start).total_seconds() / 60)


def classify(cancelled: bool, scheduled_dep: Optional[str], estimated_dep: Optional[str],
             threshold: int = config.DELAY_THRESHOLD_MIN) -> tuple[str, int]:
    """Deterministic rule: cancelled > delayed (>= threshold min) > on time."""
    delay = max(0, _minutes_between(scheduled_dep, estimated_dep))
    if cancelled:
        return CANCELLED, delay
    if delay >= threshold:
        return DELAYED, delay
    return ON_TIME, delay


# ------------------------------------------------------------------------ aeroapi

class AeroAPIError(RuntimeError):
    pass


class AeroAPIStatusProvider:
    """FlightAware AeroAPI v4. The key goes in the x-apikey header."""

    def __init__(self, api_key: str = config.AEROAPI_KEY, base_url: str = config.AEROAPI_BASE_URL,
                 cache_seconds: int = config.STATUS_CACHE_SECONDS, session: Optional[requests.Session] = None):
        if not api_key:
            raise AeroAPIError("AEROAPI_KEY is not set. Add it to your .env file.")
        self.base_url = base_url.rstrip("/")
        self.cache_seconds = cache_seconds
        self.session = session or requests.Session()
        self.session.headers.update({"x-apikey": api_key, "Accept": "application/json"})
        self._cache: dict[str, tuple[float, FlightStatus]] = {}

    # AeroAPI's /flights/{ident} only covers this window around "now".
    PAST_LIMIT = timedelta(days=10)
    FUTURE_LIMIT = timedelta(days=2)

    @classmethod
    def in_window(cls, flight_date: str, now: Optional[datetime] = None) -> bool:
        now = now or datetime.now(timezone.utc)
        day = date.fromisoformat(flight_date)
        return (now - cls.PAST_LIMIT).date() <= day <= (now + cls.FUTURE_LIMIT).date()

    def _fetch(self, ident: str, flight_date: str) -> list[dict]:
        # Query a window around the date (UTC), clamped to AeroAPI's limits,
        # then match on the local departure date.
        now = datetime.now(timezone.utc)
        if not self.in_window(flight_date, now):
            raise AeroAPIError(f"{flight_date} is outside AeroAPI's live window "
                               "(about 10 days back to 2 days ahead).")
        day = datetime.combine(date.fromisoformat(flight_date), datetime.min.time(), timezone.utc)
        start = max(day - timedelta(days=1), now - self.PAST_LIMIT + timedelta(minutes=5))
        end = min(day + timedelta(days=2), now + self.FUTURE_LIMIT - timedelta(minutes=5))
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        params = {"start": start.strftime(fmt), "end": end.strftime(fmt)}
        resp = self.session.get(f"{self.base_url}/flights/{ident}", params=params, timeout=15)
        if resp.status_code == 401:
            raise AeroAPIError("401 Unauthorized: the API key was rejected. Re-copy it from the AeroAPI portal.")
        if resp.status_code == 403:
            raise AeroAPIError("403 Forbidden: your AeroAPI tier does not allow this request.")
        if resp.status_code == 429:
            raise AeroAPIError("429 Too Many Requests: rate limit hit; wait a minute and retry.")
        if resp.status_code == 400:
            # Usually a date outside AeroAPI's window (roughly 10 days back to 2 days ahead).
            raise AeroAPIError(f"400 Bad Request: {resp.text[:200]}")
        resp.raise_for_status()
        return resp.json().get("flights", [])

    @staticmethod
    def _local_date(utc_iso: Optional[str], tz_name: Optional[str]) -> Optional[str]:
        if not utc_iso:
            return None
        dt = datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
        return dt.astimezone(ZoneInfo(tz_name)).date().isoformat() if tz_name else dt.date().isoformat()

    @staticmethod
    def _to_local(utc_iso: Optional[str], tz_name: Optional[str]) -> Optional[str]:
        if not utc_iso:
            return None
        dt = datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
        if tz_name:
            dt = dt.astimezone(ZoneInfo(tz_name))
        return dt.isoformat()

    def get_status(self, ident: str, flight_date: str) -> FlightStatus:
        ident = ident.upper().replace(" ", "")
        key = f"{ident}|{flight_date}"
        cached = self._cache.get(key)
        if cached and time.time() - cached[0] < self.cache_seconds:
            return cached[1]

        try:
            flights = self._fetch(ident, flight_date)
        except (AeroAPIError, requests.RequestException) as exc:
            return FlightStatus(ident=ident, date=flight_date, status=ERROR, source="aeroapi", error=str(exc))

        match = None
        for f in flights:
            origin_tz = (f.get("origin") or {}).get("timezone")
            if self._local_date(f.get("scheduled_out"), origin_tz) == flight_date:
                match = f
                break
        if match is None:
            result = FlightStatus(ident=ident, date=flight_date, status=NOT_FOUND, source="aeroapi",
                                  error=f"AeroAPI returned no {ident} departing on {flight_date}")
        else:
            o, d = match.get("origin") or {}, match.get("destination") or {}
            o_tz, d_tz = o.get("timezone"), d.get("timezone")
            sched_out = self._to_local(match.get("scheduled_out"), o_tz)
            est_out = self._to_local(match.get("estimated_out") or match.get("actual_out"), o_tz)
            status, delay = classify(bool(match.get("cancelled")), sched_out, est_out)
            result = FlightStatus(
                ident=ident, date=flight_date, status=status, source="aeroapi",
                raw_status=match.get("status"),
                origin=o.get("code_iata") or o.get("code"), destination=d.get("code_iata") or d.get("code"),
                aircraft_type=match.get("aircraft_type"),
                scheduled_departure=sched_out, estimated_departure=est_out,
                scheduled_arrival=self._to_local(match.get("scheduled_in"), d_tz),
                estimated_arrival=self._to_local(match.get("estimated_in"), d_tz),
                delay_minutes=delay, fa_flight_id=match.get("fa_flight_id"),
            )
        self._cache[key] = (time.time(), result)
        return result


def get_provider() -> FlightStatusProvider:
    if config.FLIGHT_STATUS_MODE == "mock":
        from recovery.tools.mock_status import MockStatusProvider
        return MockStatusProvider()
    return AeroAPIStatusProvider()
