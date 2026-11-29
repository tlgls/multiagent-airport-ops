"""Shared graph state (the Disruption State Store).

`log` is append-only: every node adds entries and none are overwritten, which gives
the decision trail the write-up describes.
"""
import operator
from typing import Annotated, Any, Optional, TypedDict


class RecoveryState(TypedDict, total=False):
    # input
    message: str                    # the passenger's free-text report
    passenger_info: dict            # {"name": ..., "email": ...} typed by the passenger
    connecting_ident: Optional[str] # optional connecting flight number

    # central agent
    request: dict                   # parsed: ident, date, claimed time, claimed cities
    passenger: Optional[dict]       # reservation built from the live flight data
    status: dict                    # normalized FlightStatus from the tool
    discrepancies: list[str]        # report vs verified data mismatches
    route: str                      # central agent's routing decision

    # passenger connections
    connection_check: dict          # slack vs MCT -> "retain" | "rebook"

    # policy agent (policy RAG, runs in parallel with Rebooking)
    policy: dict                    # facts, retrieved clauses and whether each applies

    # rebooking + approval (human in the loop)
    search: dict                    # what we searched: legs kept, origin, destination, earliest departure
    rebooking_options: list[dict]   # ranked options shown to the passenger
    excluded_options: list[dict]    # flights we rejected and why (full, too early)
    rebook_error: Optional[str]     # inventory tool failure, if any
    rebook_note: Optional[str]      # message shown above the next option list
    preferences: list[str]          # e.g. ["earliest_departure", "avoid_overnight"]
    approval: dict                  # passenger's decision: select / preference / declined / unclear
    rebook_attempts: int            # failed confirmations so far (seat gone, booking failed)

    # validation + booking
    feasibility: dict               # Feasibility Checker result: passed, violations, layovers
    booking: dict                   # booking tool result (confirmed=True only if the tool said so)

    # output
    outcome: str
    passenger_message: str

    log: Annotated[list[dict[str, Any]], operator.add]