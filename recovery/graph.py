"""LangGraph wiring (passenger side).

Policy_Agent (policy RAG) fans out from Passenger_Connections in parallel with Rebooking.
On the rebook path its branch ends after writing `policy` to state (the final message reads it);
on the retain path final_confirmation waits for it. Gate Management removed; diagram nodes that only
passed data through (Connecting_Flights, Accommodation, passenger_plan_ready) are now
deterministic helpers inside Rebooking / Feasibility_Checker (recovery/itinerary.py).
"""
from typing import Optional

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from recovery.agents import connections, policy, rebooking, status_update
from recovery.agents.central import make_central_agent, no_status_update, route_from_central
from recovery.agents.feasibility import (make_confirm_booking, make_feasibility_checker, route_booking,
                                         route_feasibility)
from recovery.state import RecoveryState
from recovery.tools.flight_status import FlightStatusProvider
from recovery.tools.inventory import InventoryProvider


def route_connections(state: RecoveryState) -> list[str]:
    """Fan-out: rebook -> Rebooking AND Policy_Agent run in the same step; retain -> Policy_Agent only."""
    if state["connection_check"]["decision"] == "rebook":
        return ["Rebooking", "Policy_Agent"]
    return ["Policy_Agent"]


def build_graph(provider: Optional[FlightStatusProvider] = None, inventory: Optional[InventoryProvider] = None,
                checkpointer=None, today=None, parser=None, reply_interpreter=None, retriever=None):
    inventory = inventory or InventoryProvider()
    g = StateGraph(RecoveryState)

    g.add_node("central_agent", make_central_agent(provider, today=today, parser=parser))
    g.add_node("no_status_update", no_status_update)
    g.add_node("Passenger_Connections", connections.passenger_connections)
    g.add_node("Policy_Agent", policy.make_policy_agent(retriever))
    g.add_node("Rebooking", rebooking.make_rebooking(inventory))
    g.add_node("passenger_approval", rebooking.make_passenger_approval(reply_interpreter, retriever))
    g.add_node("Feasibility_Checker", make_feasibility_checker(inventory))
    g.add_node("confirm_booking", make_confirm_booking(inventory))
    g.add_node("final_confirmation", status_update.final_confirmation)
    g.add_node("refund_cancel", rebooking.refund_cancel)
    g.add_node("human_review", rebooking.human_review)

    g.add_edge(START, "central_agent")
    g.add_conditional_edges("central_agent", route_from_central,
                            {"Passenger_Connections": "Passenger_Connections", "no_status_update": "no_status_update"})
    g.add_conditional_edges("Passenger_Connections", route_connections, ["Rebooking", "Policy_Agent"])
    g.add_conditional_edges("Policy_Agent", policy.route_policy,
                            {"final_confirmation": "final_confirmation", "end": END})
    g.add_conditional_edges("Rebooking", rebooking.route_rebooking,
                            {"options": "passenger_approval", "empty": "refund_cancel", "error": "human_review"})
    g.add_conditional_edges("passenger_approval", rebooking.route_approval,
                            {"selected": "Feasibility_Checker", "again": "Rebooking", "declined": "refund_cancel"})
    g.add_conditional_edges("Feasibility_Checker", route_feasibility,
                            {"passed": "confirm_booking", "rebook": "Rebooking", "review": "human_review"})
    g.add_conditional_edges("confirm_booking", route_booking,
                            {"booked": "final_confirmation", "rebook": "Rebooking", "review": "human_review"})
    for terminal in ("final_confirmation", "human_review", "refund_cancel", "no_status_update"):
        g.add_edge(terminal, END)

    # The checkpointer saves state after every node; interrupt() in passenger_approval needs it.
    return g.compile(checkpointer=checkpointer or InMemorySaver())
