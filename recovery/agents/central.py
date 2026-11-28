"""Central (Orchestrator) Agent.

Step 1 of the write-up: it never acts on the passenger's report directly. It
  1. parses the report (flight number, date, claimed time and cities),
  2. calls the Flight Status tool (live AeroAPI) to verify,
  3. builds the passenger's reservation from the verified flight data
     (plus an optional connecting flight, also verified live),
  4. records any mismatch between the report and the verified data,
  5. routes: disrupted -> Passenger_Connections, otherwise -> no_status_update.

Parsing is rule-based so it is predictable and testable. `parse_report` is the one
function to swap if you later want an LLM to extract these fields instead.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Optional

from recovery import config
from recovery.state import RecoveryState
from recovery.tools.flight_status import (DISRUPTED, ERROR, NOT_FOUND, FlightStatusProvider,
                                          get_provider)
from recovery.tools.reservation import build_reservation, leg_from_status

CITY_TO_AIRPORT = {
    "dallas": "DFW", "fort worth": "DFW", "dfw": "DFW",
    "chicago": "ORD", "o'hare": "ORD", "ohare": "ORD", "ord": "ORD",
    "boston": "BOS", "bos": "BOS",
}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

# "Flight XYZ100", "flight AA 1793", "flight B6 512"
_FLIGHT_WORD = re.compile(r"\bflight\s+([A-Z0-9]{2}[A-Z]?)\s?(\d{1,4})\b", re.IGNORECASE)
# Bare designator in capitals: "XYZ100", "AA1793"
_BARE_IDENT = re.compile(r"\b([A-Z]{2,3}|[A-Z]\d|\d[A-Z])(\d{1,4})\b")
_DATE_NUMERIC = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_WORDS = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?",
                         re.IGNORECASE)
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)", re.IGNORECASE)
_TIME_24H = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")


def _parse_date(text: str, today: date) -> Optional[str]:
    if m := _DATE_ISO.search(text):
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    if m := _DATE_NUMERIC.search(text):
        year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        return date(year, int(m[1]), int(m[2])).isoformat()
    if m := _DATE_WORDS.search(text):
        year = int(m[3]) if m[3] else today.year
        return date(year, MONTHS[m[1][:3].lower()], int(m[2])).isoformat()
    lowered = text.lower()
    if "tomorrow" in lowered:
        return (today + timedelta(days=1)).isoformat()
    if "today" in lowered or "tonight" in lowered:
        return today.isoformat()
    return None


def _parse_time(text: str) -> Optional[str]:
    if m := _TIME.search(text):
        hour, minute = int(m[1]) % 12, int(m[2] or 0)
        if m[3].lower().startswith("p"):
            hour += 12
        return f"{hour:02d}:{minute:02d}"
    if m := _TIME_24H.search(text):
        return f"{int(m[1]):02d}:{m[2]}"
    return None


def _parse_cities(text: str) -> tuple[Optional[str], Optional[str]]:
    lowered = text.lower()
    found = []
    for name, code in CITY_TO_AIRPORT.items():
        idx = lowered.find(name)
        if idx >= 0 and code not in [c for _, c in found]:
            found.append((idx, code))
    found.sort()
    codes = [c for _, c in found]
    origin = destination = None
    # "from/out of X ... to/in/arrive Y" ordering; fall back to order of mention.
    for name, code in CITY_TO_AIRPORT.items():
        if re.search(rf"\b(from|out of|leaving|departing)\s+{re.escape(name)}", lowered):
            origin = code
        if re.search(rf"\b(to|into|arriv\w*\s+(in|at)?)\s*{re.escape(name)}", lowered):
            destination = code
    if origin is None and codes:
        origin = codes[0]
    if destination is None:
        rest = [c for c in codes if c != origin]
        destination = rest[0] if rest else None
    return origin, destination


def parse_report(message: str, today: Optional[date] = None) -> dict:
    today = today or date.today()
    ident = None
    if m := _FLIGHT_WORD.search(message):
        ident = (m[1] + m[2]).upper()
    elif m := _BARE_IDENT.search(message):
        ident = m[1] + m[2]
    origin, destination = _parse_cities(message)
    return {
        "ident": ident,
        "date": _parse_date(message, today),
        "claimed_time": _parse_time(message),
        "claimed_origin": origin,
        "claimed_destination": destination,
    }


def find_discrepancies(request: dict, status: dict) -> list[str]:
    """Compare what the passenger reported with what the status source says."""
    issues = []
    sched = status.get("scheduled_departure")
    if request.get("claimed_time") and sched:
        actual = datetime.fromisoformat(sched).strftime("%H:%M")
        if actual != request["claimed_time"]:
            issues.append(f"Reported departure {request['claimed_time']} but scheduled departure is {actual}.")
    for field, label in (("origin", "origin"), ("destination", "destination")):
        claimed = request.get(f"claimed_{field}")
        verified = status.get(field)
        if claimed and verified and claimed != verified:
            issues.append(f"Reported {label} {claimed} but the flight's {label} is {verified}.")
    return issues


def _lookup_connection(tool: FlightStatusProvider, ident: str, first_leg: dict) -> dict:
    """Find the connecting flight on the day the first leg lands (or the day after)."""
    arrival = first_leg.get("estimated_arrival") or first_leg.get("scheduled_arrival")
    day = datetime.fromisoformat(arrival).date() if arrival else date.today()
    status = tool.get_status(ident, day.isoformat()).to_dict()
    if status["status"] == NOT_FOUND:
        status = tool.get_status(ident, (day + timedelta(days=1)).isoformat()).to_dict()
    return status


def make_central_agent(provider: Optional[FlightStatusProvider] = None, today: Optional[date] = None,
                       parser=None):
    """Build the node. Tests can pass in a stand-in provider; otherwise it calls AeroAPI.
    `parser(message, today=...)` extracts the request; default is the rule-based `parse_report`."""

    def central_agent(state: RecoveryState) -> dict:
        log = []
        request = (parser or parse_report)(state.get("message", ""), today=today)
        if state.get("connecting_ident"):
            request["connecting_ident"] = state["connecting_ident"].upper().replace(" ", "")
        log.append({"agent": "central_agent", "event": "parsed_report", "detail": request})

        missing = [k for k in ("ident", "date") if not request.get(k)]
        if missing:
            log.append({"agent": "central_agent", "event": "route",
                        "detail": {"to": "no_status_update", "reason": f"missing {', '.join(missing)}"}})
            return {"request": request, "passenger": None, "route": "no_status_update",
                    "status": {"status": "needs_info", "missing": missing}, "discrepancies": [], "log": log}

        tool = provider or get_provider()
        status = tool.get_status(request["ident"], request["date"]).to_dict()
        log.append({"agent": "central_agent", "event": "flight_status_tool",
                    "detail": {k: status[k] for k in ("ident", "date", "status", "delay_minutes", "source", "error")}})

        if status["status"] in (NOT_FOUND, ERROR):
            log.append({"agent": "central_agent", "event": "route",
                        "detail": {"to": "no_status_update", "status": status["status"]}})
            return {"request": request, "passenger": None, "status": status, "discrepancies": [],
                    "route": "no_status_update", "log": log}

        discrepancies = find_discrepancies(request, status)

        # Build the reservation from the verified data.
        legs = [leg_from_status(status)]
        if request.get("connecting_ident"):
            conn = _lookup_connection(tool, request["connecting_ident"], legs[0])
            log.append({"agent": "central_agent", "event": "connecting_flight_lookup",
                        "detail": {k: conn.get(k) for k in ("ident", "date", "status", "origin", "destination", "error")}})
            if conn["status"] in (NOT_FOUND, ERROR):
                discrepancies.append(f"Couldn't verify connecting flight {request['connecting_ident']}: {conn.get('error')}")
            elif conn.get("origin") != legs[0]["destination"]:
                discrepancies.append(f"Connecting flight {conn['ident']} departs {conn.get('origin')}, "
                                     f"but {legs[0]['ident']} lands at {legs[0]['destination']}; not added.")
            else:
                legs.append(leg_from_status(conn))
        info = state.get("passenger_info") or {}
        passenger = build_reservation(info.get("name"), info.get("email"), legs)
        log.append({"agent": "central_agent", "event": "reservation_created",
                    "detail": {"pnr": passenger["pnr"], "itinerary": passenger["itinerary"]}})

        if discrepancies:
            log.append({"agent": "central_agent", "event": "discrepancies", "detail": discrepancies})

        claimed_final = request.get("claimed_final_destination")
        if claimed_final and claimed_final != passenger["final_destination"]:
            discrepancies.append(f"You said your final destination is {claimed_final}, but the verified "
                                 f"itinerary ends at {passenger['final_destination']}.")

        # Any disrupted leg (the reported flight OR the connecting flight) starts recovery.
        disrupted = [l["ident"] for l in legs if l["status"] in DISRUPTED]
        route = "Passenger_Connections" if disrupted else "no_status_update"
        log.append({"agent": "central_agent", "event": "route",
                    "detail": {"to": route, "status": status["status"], "disrupted_legs": disrupted}})
        return {"request": request, "passenger": passenger, "status": status,
                "discrepancies": discrepancies, "route": route, "log": log}

    return central_agent


def route_from_central(state: RecoveryState) -> str:
    return state["route"]


def no_status_update(state: RecoveryState) -> dict:
    """Passenger-facing reply when there is nothing to recover (or nothing verifiable yet)."""
    status = state.get("status", {})
    kind = status.get("status")
    ident = state.get("request", {}).get("ident") or "your flight"

    if kind == "needs_info":
        labels = {"ident": "the flight number", "date": "the departure date"}
        missing = " and ".join(labels[m] for m in status["missing"])
        msg = (f"I couldn't verify {ident} yet because the report is missing {missing}. "
               "Please send the flight number (for example XYZ100) and the departure date.")
    elif kind == NOT_FOUND:
        msg = f"I couldn't find {ident} on {status.get('date')}. Please double-check the flight number and date."
    elif kind == ERROR:
        msg = (f"I couldn't reach the flight status service just now ({status.get('error')}). "
               "I can't verify your flight without it, so nothing has been changed on your reservation. "
               "Please try again in a few minutes.")
    else:
        dep = status.get("estimated_departure") or status.get("scheduled_departure")
        dep_txt = datetime.fromisoformat(dep).strftime("%I:%M %p").lstrip("0") if dep else "its scheduled time"
        msg = (f"{ident} currently shows on time, departing {dep_txt}, and your itinerary is not affected. "
               "I don't monitor flights automatically, so message me again if anything changes.")
    if state.get("discrepancies"):
        msg += "\n\nNote: " + " ".join(state["discrepancies"])
    return {"outcome": "no_status_update", "passenger_message": msg,
            "log": [{"agent": "no_status_update", "event": "notified_passenger", "detail": kind}]}