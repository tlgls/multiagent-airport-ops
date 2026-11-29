"""Rebooking agent + passenger approval (human in the loop).

When a connection breaks, there are two strategies, and the passenger chooses between them
from ONE labelled list of real flights:
  A. change_connection    - keep the (delayed) first flight, replace the connection from the hub,
                            departing no earlier than new arrival + hub MCT
  B. reroute_from_origin  - skip the first flight and leave the origin on a different routing.
                            Only offered while the passenger is still at the origin
                            (first flight not departed). The only strategy if leg 1 is cancelled.

passenger_approval pauses the graph with interrupt(). The checkpointer saves the state and
it resumes when the passenger replies (Command(resume=reply)). Nothing is booked here.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Callable, Optional

from langgraph.types import interrupt

from recovery.agents.policy import answer_question, is_policy_question, policy_block
from recovery.itinerary import arr, dep, earliest_onward, layovers, mct, minutes
from recovery.state import RecoveryState

PER_STRATEGY = 2                    # options shown per strategy (keeps the list short)
PREFERENCES = {"earliest_departure", "earliest_arrival", "avoid_overnight", "fewest_stops"}
STRATEGY_ORDER = ["change_connection", "reroute_from_origin"]
_AIRBORNE = ("en route", "departed", "airborne", "landed", "arrived")


# ----------------------------------------------------------------------------- search
def has_departed(leg: dict) -> bool:
    return any(w in (leg.get("raw_status") or "").lower() for w in _AIRBORNE)


def plan_search(passenger: dict, check: dict) -> dict:
    """Decide which strategies apply. Returns {"destination", "reason", "strategies": [...], "note"}."""
    legs, first = passenger["legs"], passenger["legs"][0]
    strategies, note = [], None
    if check["reason"] != "first_leg_cancelled":
        strategies.append({"strategy": "change_connection", "keep": [first], "origin": first["destination"],
                           "earliest_departure": earliest_onward(first)})
    if not has_departed(first):
        strategies.append({"strategy": "reroute_from_origin", "keep": [], "origin": first["origin"],
                           "earliest_departure": first["scheduled_departure"]})
    else:
        note = f"{first['ident']} has already departed, so options start from {first['destination']}."
    return {"destination": passenger["final_destination"], "reason": check["reason"],
            "strategies": strategies, "note": note,
            "held": [l["ident"] for l in legs]}            # flights the passenger already has a seat on


def _option(plan: dict, new_legs: list[dict], held: set) -> dict:
    full = plan["keep"] + new_legs
    new_seats = [l["seats_available"] for l in new_legs if l["ident"] not in held]
    return {"strategy": plan["strategy"], "keep": plan["keep"], "origin": plan["origin"],
            "legs": new_legs, "stops": len(full) - 1,
            "departure": dep(new_legs[0]), "arrival": arr(new_legs[-1]),
            "overnight": any(l["overnight"] for l in layovers(full)),
            "min_seats": min(new_seats) if new_seats else None,
            "reuses": [l["ident"] for l in new_legs if l["ident"] in held]}


def search_itineraries(inventory, plan: dict, destination: str, held: set = frozenset()) -> tuple[list, list]:
    """Direct and one-stop itineraries for ONE strategy. Returns (options, excluded)."""
    origin, earliest = plan["origin"], plan["earliest_departure"]
    candidates = [[f] for f in inventory.flights_between(origin, destination)]
    for f1 in inventory.flights_from(origin):
        if f1["destination"] == destination:
            continue
        for f2 in inventory.flights_between(f1["destination"], destination):
            if minutes(arr(f1), dep(f2)) >= mct(f1["destination"]):
                candidates.append([f1, f2])

    options, excluded = [], []
    for legs in candidates:
        label = " + ".join(l["ident"] for l in legs)
        if minutes(earliest, dep(legs[0])) < 0:
            if len(legs) == 1:      # only report direct ones, so the list stays readable
                excluded.append({"flights": label, "from": origin, "reason": "departs before you can make it"})
            continue
        if any(l["seats_available"] < 1 and l["ident"] not in held for l in legs):
            excluded.append({"flights": label, "from": origin, "reason": "no seats available"})
            continue
        options.append(_option(plan, legs, held))
    return options, excluded


def rank(options: list[dict], preferences: list[str], per_strategy: int = PER_STRATEGY) -> list[dict]:
    """Default airline ranking: fewest stops, then earliest arrival. Preferences change it.
    Keeps the best `per_strategy` of each strategy, shown grouped, numbered in display order."""
    if "avoid_overnight" in preferences and any(not o["overnight"] for o in options):
        options = [o for o in options if not o["overnight"]]
    if "earliest_departure" in preferences:
        key = lambda o: datetime.fromisoformat(o["departure"])
    elif "earliest_arrival" in preferences:
        key = lambda o: datetime.fromisoformat(o["arrival"])
    else:
        key = lambda o: (o["stops"], datetime.fromisoformat(o["arrival"]))
    shown = []
    for strategy in STRATEGY_ORDER:
        shown += sorted((o for o in options if o["strategy"] == strategy), key=key)[:per_strategy]
    return [{**o, "option_id": i} for i, o in enumerate(shown, start=1)]


def make_rebooking(inventory):
    def rebooking(state: RecoveryState) -> dict:
        search = plan_search(state["passenger"], state["connection_check"])
        prefs = state.get("preferences") or []
        options, excluded = [], []
        try:
            for plan in search["strategies"]:
                found, skipped = search_itineraries(inventory, plan, search["destination"], set(search["held"]))
                options += found
                excluded += skipped
        except Exception as exc:                      # tool failure: report it, never invent flights
            return {"search": search, "rebooking_options": [], "rebook_error": str(exc),
                    "log": [{"agent": "Rebooking", "event": "inventory_tool_error", "detail": str(exc)}]}
        ranked = rank(options, prefs)
        return {"search": search, "rebooking_options": ranked, "excluded_options": excluded,
                "rebook_error": None,
                "log": [{"agent": "Rebooking", "event": "options_found",
                         "detail": {"strategies": [p["strategy"] for p in search["strategies"]],
                                    "to": search["destination"], "preferences": prefs,
                                    "options": [f"{o['strategy']}: " + " + ".join(l["ident"] for l in o["legs"])
                                                for o in ranked],
                                    "excluded": excluded}}]}
    return rebooking


def route_rebooking(state: RecoveryState) -> str:
    if state.get("rebook_error"):
        return "error"
    return "options" if state.get("rebooking_options") else "empty"


# ----------------------------------------------------------------------------- approval
def _clock(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%a %b %d %I:%M %p").replace(" 0", " ")


def describe_option(o: dict) -> str:
    route = "->".join([o["legs"][0]["origin"]] + [l["destination"] for l in o["legs"]])
    flights = " + ".join(l["ident"] for l in o["legs"])
    tags = ["nonstop" if len(o["legs"]) == 1 else "1 stop"]
    if o["overnight"]:
        tags.append(f"overnight in {o['keep'][-1]['destination'] if o['keep'] else o['legs'][0]['destination']}")
    if o.get("reuses"):
        tags.append(f"keeps your original {', '.join(o['reuses'])}")
    if o["min_seats"] is not None and o["min_seats"] <= 2:
        tags.append(f"only {o['min_seats']} seat{'s' if o['min_seats'] > 1 else ''} left")
    return f"  {o['option_id']}. {flights}  {route}  {_clock(o['departure'])} -> {_clock(o['arrival'])}  ({', '.join(tags)})"


def _heading(o: dict, search: dict) -> str:
    if o["strategy"] == "change_connection":
        first = o["keep"][0]
        return (f"Keep your flight {first['ident']} and change the connection in {first['destination']}:")
    return f"Leave {o['origin']} on a different routing instead:"


def options_message(state: RecoveryState) -> str:
    search, opts = state["search"], state["rebooking_options"]
    lines = [n for n in (state.get("rebook_note"), search.get("note")) if n]
    lines.append(f"Available flights to {search['destination']} (seats as of now, not held):")
    current = None
    for o in opts:
        if o["strategy"] != current:
            current = o["strategy"]
            lines += ["", _heading(o, search)]
        lines.append(describe_option(o))
    lines += ["", "Reply with an option number, a preference (e.g. 'earliest flight', 'no overnight'), "
                  "or 'decline'. Nothing is booked until you choose and I re-check the seat."]
    return "\n".join(lines)


_DECLINE = re.compile(r"\b(decline|none of (them|these)|no thanks|refund|cancel)\b", re.I)
_EXPLICIT = re.compile(r"\boption\s*#?([1-9])\b", re.I)
_NUMBER = re.compile(r"\b(?:option\s*)?#?([1-9])\b", re.I)


def interpret_reply(reply, options: list[dict]) -> dict:
    """Rule-based reading of the passenger's reply. Returns a structured intent.
    (Phase 6 can put an LLM in front of this, with this function as the fallback.)"""
    text = str(reply or "").strip()
    low = text.lower()
    if _DECLINE.search(low):
        return {"decision": "declined"}
    if m := _EXPLICIT.search(low):                              # "option 2"
        if any(o["option_id"] == int(m[1]) for o in options):
            return {"decision": "select", "option_id": int(m[1])}
    for o in options:                                           # flight number mentioned
        if any(l["ident"].lower() in low for l in o["legs"]):
            return {"decision": "select", "option_id": o["option_id"]}
    prefs = []
    if re.search(r"earliest|soonest|first available|asap|leave first", low):
        prefs.append("earliest_arrival" if "arriv" in low else "earliest_departure")
    if re.search(r"overnight|no hotel|tonight|same day", low):
        prefs.append("avoid_overnight")
    if re.search(r"nonstop|non-stop|direct|fewest stops", low):
        prefs.append("fewest_stops")
    if prefs:
        return {"decision": "preference", "preferences": prefs}
    if m := _NUMBER.search(low):
        if any(o["option_id"] == int(m[1]) for o in options):
            return {"decision": "select", "option_id": int(m[1])}
    return {"decision": "unclear"}


def make_passenger_approval(interpreter: Optional[Callable] = None, retriever=None):
    def passenger_approval(state: RecoveryState) -> dict:
        options = state["rebooking_options"]
        # Pauses here. On resume, interrupt() returns what the passenger typed.
        reply = interrupt({"message": options_message(state), "options": options})
        if is_policy_question(reply):
            # "Can I get a refund?" is a question, not a decline: answer it from policy, re-show options.
            ans = answer_question(str(reply), state.get("policy"), retriever)
            return {"approval": {"decision": "question", "reply": reply, "citations": ans["citations"]},
                    "rebook_note": ans["answer"],
                    "log": [{"agent": "passenger_approval", "event": "policy_question",
                             "detail": {"reply": reply, "citations": ans["citations"]}}]}
        previous = state.get("approval") or {}
        if previous.get("decision") == "confirm" and _AFFIRM.match(str(reply or "")):
            intent = _confirmed(previous["pending"], options)
        else:
            intent = (interpreter or interpret_reply)(reply, options)
        if intent.get("needs_confirmation"):
            return _ask_to_confirm(intent, options, reply)
        out = {"approval": {**intent, "reply": reply}, "rebook_note": None,
               "log": [{"agent": "passenger_approval", "event": intent["decision"],
                        "detail": {"reply": reply, **intent}}]}
        if intent["decision"] == "select":
            out["approval"]["choice"] = next(o for o in options if o["option_id"] == intent["option_id"])
        elif intent["decision"] == "preference":
            out["preferences"] = sorted(set(state.get("preferences") or []) | set(intent["preferences"]))
            out["rebook_note"] = f"Updated your preferences: {', '.join(out['preferences'])}."
        elif intent["decision"] == "unclear":
            out["rebook_note"] = (f"Sorry, {intent['reason']}." if intent.get("reason")
                                  else "Sorry, I didn't understand that reply.")
        return out
    return passenger_approval


_AFFIRM = re.compile(r"^\s*(yes|yep|yeah|y|correct|confirm(ed)?|sure|ok(ay)?|book it|do it|that'?s right|please do)\b", re.I)


def _ask_to_confirm(intent: dict, options: list[dict], reply) -> dict:
    """The LLM's reading of a consequential reply was not corroborated by the rules: ask before acting."""
    if intent["decision"] == "select":
        o = next(o for o in options if o["option_id"] == intent["option_id"])
        pending = {"decision": "select", "flights": [l["ident"] for l in o["legs"]]}
        note = (f"Just to check, did you mean this one?\n{describe_option(o)}\n"
                "Reply 'yes' to choose it (I'll re-check the seat before booking), or tell me something else.")
    else:
        pending = {"decision": "declined"}
        note = "Just to check: do you want to decline all of these options? Reply 'yes' to decline, or choose an option."
    return {"approval": {"decision": "confirm", "pending": pending, "reply": reply, "proposed": intent},
            "rebook_note": note,
            "log": [{"agent": "passenger_approval", "event": "confirm_requested",
                     "detail": {"reply": reply, **intent}}]}


def _confirmed(pending: dict, options: list[dict]) -> dict:
    """Passenger said yes to the pending reading. Options are matched by flights, since numbering can change."""
    if pending["decision"] == "declined":
        return {"decision": "declined", "confirmed": True}
    match = next((o for o in options if [l["ident"] for l in o["legs"]] == pending["flights"]), None)
    if match is None:
        return {"decision": "unclear", "reason": "that option is no longer available"}
    return {"decision": "select", "option_id": match["option_id"], "confirmed": True}


def route_approval(state: RecoveryState) -> str:
    return {"select": "selected", "declined": "declined"}.get(state["approval"]["decision"], "again")


# ----------------------------------------------------------------------------- end states
def refund_cancel(state: RecoveryState) -> dict:
    if (state.get("approval") or {}).get("decision") == "declined":
        why = "You declined the rebooking options."
    else:
        search = state.get("search") or {}
        origins = " or ".join(p["origin"] for p in search.get("strategies", [])) or "your airport"
        why = (f"I couldn't find any flight with open seats from {origins} to "
               f"{search.get('destination')} that you can still make.")
    msg = (f"{why} Nothing has been booked or cancelled; your original reservation is unchanged.\n"
           "You can ask the airline for a refund of the unused part of your trip, or contact me again "
           "to search for new options.")
    declined = (state.get("approval") or {}).get("decision") == "declined"
    if block := policy_block(state.get("policy"), overnight=False, declined=declined):
        msg += "\n\n" + block
    return {"outcome": "refund_cancel", "passenger_message": msg,
            "log": [{"agent": "refund_cancel", "event": "ended", "detail": why}]}


def human_review(state: RecoveryState) -> dict:
    reason = (state.get("rebook_error")
              or "; ".join((state.get("feasibility") or {}).get("violations", []))
              or (state.get("booking") or {}).get("reason") or "unknown")
    msg = ("I couldn't safely complete your rebooking, so I stopped before booking anything.\n"
           f"Reason: {reason}\n"
           "This case is flagged for an airline agent to review. Your original reservation is unchanged.")
    if block := policy_block(state.get("policy"), declined=False):
        msg += "\n\n" + block
    return {"outcome": "human_review", "passenger_message": msg,
            "log": [{"agent": "human_review", "event": "escalated", "detail": reason}]}
