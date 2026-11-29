"""Web demo for the Flight Disruption Recovery agents.

    streamlit run app.py

Left: the passenger's conversation. Right: what the agents did (graph path, decision log, policy RAG,
seat inventory). Evaluation tab: run the benchmarks. Mock flight data, so every scenario is repeatable.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import date, timedelta

import streamlit as st
from langgraph.types import Command

from recovery import config
from recovery.graph import build_graph
from recovery.tools.inventory import InventoryProvider
from recovery.tools.mock_status import MockStatusProvider

st.set_page_config(page_title="Flight Disruption Recovery", page_icon="✈️", layout="wide")

SCENARIOS = {
    "Midterm: 2h mechanical delay breaks the Chicago connection": (
        "My Flight XYZ123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed. Final destination Montreal.", "XYZ876"),
    "Weather delay forces an overnight in Chicago": (
        "Flight XYZ160 from Dallas to Chicago on 11/12/2026 is delayed", "XYZ250"),
    "Crew cancels the first flight": ("My flight XYZ125 from Dallas on 11/30/2026 was cancelled", "XYZ876"),
    "Connecting flight cancelled for weather": ("Flight XYZ121 from Dallas on 11/30/2026", "XYZ877"),
    "First flight already in the air": ("Flight XYZ129 from Dallas on 11/30/2026 is late", "XYZ876"),
    "3h delay, no connection (meal voucher, compensation)": (
        "Flight XYZ100 from Dallas on 11/12/2026 is delayed 3 hours", ""),
    "Short delay, connection still works": ("Flight XYZ140 from Dallas on 11/12/2026 is delayed", "XYZ230"),
    "Flight is on time": ("Is flight XYZ400 on 11/12/2026 delayed?", ""),
    "LLM demo: free text, no airline code (needs LLM)": (
        "My Flight 123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed. My final destination is Montreal "
        "and I have a connecting flight, Flight 876. Can you check whether I will miss it?", ""),
}
QUICK_REPLIES = ["I'd prefer the earliest available flight", "no overnight please", "Can I get a refund?",
                 "Will you pay for my hotel if I stay overnight?", "none of these, I want a refund"]
NODE_LABEL = {"__start__": "start", "__end__": "end"}


# ----------------------------------------------------------------------------- helpers
def llm_available() -> tuple[bool, str]:
    if config.LLM_PROVIDER == "ollama":
        return True, f"Ollama · {config.OLLAMA_MODEL}"
    if os.getenv("GOOGLE_API_KEY"):
        return True, f"Gemini · {config.GEMINI_MODEL}"
    return False, "no GOOGLE_API_KEY in .env"


def new_conversation(message: str, connect: str, use_llm: bool, provider, inventory, today: date):
    parser = replies = None
    if use_llm:
        from recovery.agents.extraction import make_llm_parser
        from recovery.agents.reply_interpreter import make_llm_reply_interpreter
        parser, replies = make_llm_parser(), make_llm_reply_interpreter()
    graph = build_graph(provider=provider, inventory=inventory, parser=parser, reply_interpreter=replies, today=today)
    cfg = {"configurable": {"thread_id": f"ui-{uuid.uuid4().hex[:8]}"}}
    st.session_state.update(graph=graph, inventory=inventory, cfg=cfg, chat=[], result=None,
                            initial_seats={k: f["seats_available"] for k, f in inventory._flights.items()})
    st.session_state.chat.append(("user", message + (f"\n\n*Connecting flight: {connect}*" if connect else "")))
    with st.spinner("Agents working: verifying the flight, checking the connection, searching options, reading policy..."):
        result = graph.invoke({"message": message, "passenger_info": {"name": "Demo Passenger"},
                               "connecting_ident": connect or None}, cfg)
    record(result)


def aeroapi_provider():
    """One live provider per browser session, so its 5-minute cache saves AeroAPI calls."""
    if "aero" not in st.session_state:
        from recovery.tools.flight_status import AeroAPIStatusProvider
        st.session_state.aero = AeroAPIStatusProvider()          # raises if AEROAPI_KEY is missing
    return st.session_state.aero


def add_live_alternatives(provider, inventory, ident: str, day: date, connect: str) -> list[dict]:
    """Look up the real itinerary first (cached for the graph), then add SIM alternatives on that route."""
    from recovery.agents.central import _lookup_connection
    from recovery.tools.flight_status import ERROR, NOT_FOUND
    from recovery.tools.reservation import leg_from_status
    from recovery.tools.simulated_alternatives import add_simulated_alternatives
    first = provider.get_status(ident, day.isoformat()).to_dict()
    if first["status"] in (ERROR, NOT_FOUND):
        return []
    legs = [leg_from_status(first)]
    if connect:
        conn = _lookup_connection(provider, connect, legs[0])
        if conn["status"] not in (ERROR, NOT_FOUND) and conn.get("origin") == legs[0]["destination"]:
            legs.append(leg_from_status(conn))
    return add_simulated_alternatives(inventory, legs)


def send_reply(text: str):
    st.session_state.chat.append(("user", text))
    with st.spinner("Agents working..."):
        result = st.session_state.graph.invoke(Command(resume=text), st.session_state.cfg)
    record(result)


def record(result: dict):
    st.session_state.result = result
    if "__interrupt__" in result:
        st.session_state.chat.append(("assistant", result["__interrupt__"][0].value["message"]))
    else:
        st.session_state.chat.append(("assistant", result.get("passenger_message") or "(no message)"))


def paused() -> bool:
    r = st.session_state.get("result")
    return bool(r and "__interrupt__" in r)


def as_markdown(text: str) -> str:
    out = []
    for line in text.split("\n"):
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.startswith("CONFIRMED"):
            line = f"✅ **{stripped}**"
        elif stripped.startswith("What XYZ policy gives you") or stripped.startswith("About your question"):
            line = f"📘 **{stripped}**"
        elif stripped.startswith("Just to check"):
            line = f"❓ **{stripped}**"
        elif indent:
            stripped = "• " + stripped[2:] if stripped.startswith("- ") else stripped
            line = "&nbsp;" * indent * 2 + stripped
        out.append(line)
    return "  \n".join(out)


def graph_dot(graph, result: dict | None) -> str:
    g = graph.get_graph()
    visited = [e["agent"] for e in (result or {}).get("log", [])]
    current = "passenger_approval" if result and "__interrupt__" in result else None
    lines = ["digraph G {", 'rankdir=TB; bgcolor="transparent";',
             'node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=11, '
             'fillcolor="#f1f0fb", color="#b8b4e0"]; edge [color="#9a9a9a", fontsize=9];']
    for n in g.nodes:
        label = NODE_LABEL.get(n, n)
        if n == current:
            attrs = 'fillcolor="#ffd27a", color="#e0a100", penwidth=2'
        elif n in visited or (n == "__start__" and visited) or (n == "__end__" and result and not current):
            attrs = 'fillcolor="#b9f0c9", color="#2f9e57", penwidth=2'
        else:
            attrs = ""
        shape = ', shape=oval' if n.startswith("__") else ""
        lines.append(f'"{n}" [label="{label}"{shape}{", " + attrs if attrs else ""}];')
    for e in g.edges:
        style = "dashed" if e.conditional else "solid"
        label = f', label="{e.data}"' if e.data and isinstance(e.data, str) else ""
        lines.append(f'"{e.source}" -> "{e.target}" [style={style}{label}];')
    lines.append("}")
    return "\n".join(lines)


# ----------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("✈️ Start a scenario")
    source = st.radio("Flight data", ["Mock", "Live (FlightAware)"], horizontal=True,
                      help="Mock: repeatable demo data. Live: real flight status from FlightAware AeroAPI "
                           "(about 10 days back to 2 days ahead). Seats and booking are mock in both.")
    ok, llm_label = llm_available()

    if source == "Mock":
        preset = st.selectbox("Scenario", list(SCENARIOS) + ["Custom"])
        default_msg, default_conn = SCENARIOS.get(preset, ("", ""))
        message = st.text_area("Passenger report", default_msg, height=120, key=f"msg-{preset}")
        connect = st.text_input("Connecting flight (optional)", default_conn, key=f"conn-{preset}")
        use_llm = st.toggle("Use the LLM to read messages and replies", value=False, disabled=not ok,
                            help=f"{llm_label}. Off = rule-based parsing (fast, no quota).")
        st.caption(f"LLM: {llm_label}")
        with st.expander("Break something"):
            status_down = st.checkbox("Flight-status tool is down")
            inventory_down = st.checkbox("Seat inventory system is down")
        if st.button("▶ Start conversation", type="primary", width="stretch", disabled=not message.strip()):
            provider = MockStatusProvider(fail_idents=["XYZ123", "XYZ160", "XYZ125", "XYZ121", "XYZ129", "XYZ100",
                                                       "XYZ140", "XYZ400"] if status_down else [])
            st.session_state.source = "mock"
            new_conversation(message.strip(), connect.strip().upper(), use_llm, provider,
                             InventoryProvider(fail=inventory_down), date(2026, 11, 28))
            st.rerun()
    else:
        today = date.today()
        if not config.AEROAPI_KEY and "aero" not in st.session_state:
            st.error("AEROAPI_KEY is not set in .env, so live mode is unavailable.")
        ident = st.text_input("Flight number", "AAL1793", help="ICAO (AAL1793) or IATA (AA1793) style").strip().upper()
        day = st.date_input("Departure date", today, min_value=today - timedelta(days=9),
                            max_value=today + timedelta(days=2), help="AeroAPI covers ~10 days back to 2 days ahead.")
        connect = st.text_input("Connecting flight (optional)", "").strip().upper()
        note = st.text_input("What the passenger says (optional)", "Is my flight delayed? Will I make my connection?")
        simulate = st.checkbox("Add simulated alternative flights (SIM…) on this route", value=True,
                               help="AeroAPI has no seat inventory. Without this, rebooking only finds flights "
                                    "on the mock demo routes.")
        use_llm = st.toggle("Use the LLM to read messages and replies", value=False, disabled=not ok,
                            help=f"{llm_label}. Off = rule-based parsing (fast, no quota).")
        st.caption(f"LLM: {llm_label} · each lookup uses AeroAPI calls (cached 5 min).")
        can_start = bool(ident) and (bool(config.AEROAPI_KEY) or "aero" in st.session_state)
        if st.button("▶ Look up live flight", type="primary", width="stretch", disabled=not can_start):
            provider = aeroapi_provider()
            inventory = InventoryProvider()
            message = f"Flight {ident} on {day:%m/%d/%Y}. {note}".strip()
            if simulate:
                with st.spinner("Looking up the real flight on FlightAware..."):
                    added = add_live_alternatives(provider, inventory, ident, day, connect)
                st.session_state.simulated = added
            else:
                st.session_state.simulated = []
            st.session_state.source = "live"
            new_conversation(message, connect, use_llm, provider, inventory, today)
            st.rerun()
        if st.button("Test AeroAPI key", width="stretch", disabled=not can_start):
            r = aeroapi_provider().get_status(ident, day.isoformat())
            if r.status == "error":
                st.error(r.error)
            else:
                st.success(f"Key OK · {r.ident} on {r.date}: {r.status}" +
                           (f" ({r.origin}→{r.destination}, delay {r.delay_minutes} min)" if r.origin else ""))
    st.divider()
    st.caption("Fictional XYZ Airlines policies. Seats and booking are always simulated; nothing real is booked.")

# ----------------------------------------------------------------------------- main
st.title("Multi-Agent Flight Disruption Recovery")
demo_tab, eval_tab, about_tab = st.tabs(["💬 Live demo", "📊 Evaluation", "ℹ️ How it works"])

with demo_tab:
    if "graph" not in st.session_state:
        st.info("Pick a scenario in the sidebar and press **Start conversation**. "
                "Start with the **Midterm** scenario to see rebooking, the seat race and policy entitlements.")
    else:
        if st.session_state.get("source") == "live":
            sims = st.session_state.get("simulated") or []
            st.info("**Live mode:** flight status, delays and the connection check use real FlightAware data. "
                    "Seats and booking are simulated" + (f"; {len(sims)} simulated alternatives (SIM…) were added "
                    "on this route." if sims else "; no simulated alternatives were added."))
        left, right = st.columns([5, 6], gap="large")
        result = st.session_state.result

        with left:
            st.subheader("Passenger conversation")
            for role, text in st.session_state.chat:
                with st.chat_message(role, avatar="🧳" if role == "user" else "🤖"):
                    st.markdown(as_markdown(text), unsafe_allow_html=True)

            if paused():
                options = result["__interrupt__"][0].value["options"]
                st.markdown("**Choose an option**")
                cols = st.columns(len(options))
                for col, o in zip(cols, options):
                    flights = " + ".join(l["ident"] for l in o["legs"])
                    if col.button(f"{o['option_id']}. {flights}", key=f"opt-{o['option_id']}-{len(st.session_state.chat)}",
                                  width="stretch"):
                        send_reply(str(o["option_id"]))
                        st.rerun()
                st.markdown("**Or say something**")
                qcols = st.columns(len(QUICK_REPLIES))
                for col, q in zip(qcols, QUICK_REPLIES):
                    if col.button(q, key=f"q-{q}-{len(st.session_state.chat)}", width="stretch"):
                        send_reply(q)
                        st.rerun()
                with st.expander("🧨 Simulate another customer booking a seat (the breaking scenario)"):
                    idents = sorted({l["ident"] for o in options for l in o["legs"]})
                    pick = st.selectbox("Flight that sells out", idents, key=f"sell-{len(st.session_state.chat)}")
                    if st.button(f"Sell out {pick}", key=f"sellbtn-{len(st.session_state.chat)}"):
                        st.session_state.inventory.sell_out([pick])
                        st.toast(f"Someone else just booked the last seats on {pick}. Now choose it to see the re-check.")
                        st.rerun()
                reply = st.chat_input("Type a reply: an option number, 'the morning flight', a question...")
                if reply:
                    send_reply(reply)
                    st.rerun()
            else:
                outcome = (result or {}).get("outcome", "")
                badge = {"final_confirmation": "✅ Finished", "refund_cancel": "↩️ Refund path",
                         "human_review": "🧑‍💼 Escalated to an agent", "no_status_update": "ℹ️ No recovery needed"}
                st.success(f"{badge.get(outcome, outcome)} · outcome = `{outcome}`. Start a new scenario from the sidebar.")

        with right:
            st.subheader("Under the hood")
            t_graph, t_log, t_policy, t_flights = st.tabs(["Graph path", "Decision log", "Policy RAG", "Flights & seats"])

            with t_graph:
                st.caption("🟩 nodes that ran · 🟨 paused here, waiting for the passenger · dashed = conditional edge")
                st.graphviz_chart(graph_dot(st.session_state.graph, result), width="stretch")

            with t_log:
                rows = [{"#": i, "agent": e["agent"], "event": e["event"],
                         "detail": json.dumps(e.get("detail"), default=str)[:220]}
                        for i, e in enumerate(result.get("log", []), 1)]
                st.dataframe(rows, width="stretch", hide_index=True)

            with t_policy:
                policy = result.get("policy")
                if not policy:
                    st.info("The Policy_Agent runs only when a disruption is verified.")
                elif policy.get("error"):
                    st.warning(f"Policy lookup failed (recovery continued without it): {policy['error']}")
                else:
                    f = policy["facts"]
                    c1, c2 = st.columns(2)
                    c1.metric("Cause", f["cause"], f.get("delay_reason") or "", delta_color="off")
                    c2.metric("Delay", f"{f['delay_min']} min")
                    c3, c4 = st.columns(2)
                    c3.metric("Cancelled", "yes" if f["cancelled"] else "no")
                    c4.metric("Missed connection", "yes" if f["missed_connection"] else "no")
                    st.caption(f"Retriever: **{policy['retriever']}** · facts come from verified flight data, "
                               "never from the passenger's claims. Python checks each clause's condition.")
                    icon = {"applies": "✅ applies", "conditional": "⏳ depends on itinerary",
                            "not_applicable": "✖️ not applicable"}
                    cited = set(re.findall(r"\[(XYZ-[A-Z]+-\d+)\]", result.get("passenger_message") or ""))
                    finished = "__interrupt__" not in result
                    st.dataframe([{"clause": c["id"], "status when retrieved": icon[c["status"]],
                                   **({"in final message": "📩 cited" if c["id"] in cited else ""} if finished else {}),
                                   "title": c["title"], "condition": c["applies_when"], "score": c["score"]}
                                  for c in policy["retrieved"]], width="stretch", hide_index=True)
                    if finished and cited:
                        st.caption("⏳ clauses are resolved at the end: e.g. the hotel clause is cited only if the "
                                   "chosen itinerary has an overnight connection.")
                    with st.expander("Ask the policy retriever directly"):
                        q = st.text_input("Question", "Will you pay for my hotel tonight?", key="rag-q")
                        from recovery.rag import get_retriever
                        for c, s in get_retriever().retrieve(q, 3):
                            st.markdown(f"**{c.id}** ({s}) · {c.summary}")

            with t_flights:
                p = result.get("passenger")
                if p:
                    st.markdown(f"**Reservation {p['pnr']}** · {p['origin']} → {p['final_destination']}")
                    st.dataframe([{"flight": l["ident"], "route": f"{l['origin']}→{l['destination']}",
                                   "status": l["status"], "delay (min)": l.get("delay_minutes"),
                                   "reason": l.get("delay_reason"), "sched dep": l["scheduled_departure"],
                                   "new dep": l["estimated_departure"]} for l in p["legs"]],
                                 width="stretch", hide_index=True)
                check = result.get("connection_check")
                if check and check.get("next_flight"):
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Connection slack", f"{check['slack_minutes']} min" if check["slack_minutes"] is not None else "-")
                    c2.metric(f"Minimum at {check['hub']}", f"{check['mct_minutes']} min")
                    c3.metric("Decision", check["decision"], check["reason"])
                inv = st.session_state.inventory
                st.markdown("**Seat inventory (live)**")
                init = st.session_state.initial_seats
                st.dataframe([{"flight": f["ident"] + (" (simulated)" if f.get("simulated") else ""),
                               "date": f["date"], "route": f"{f['origin']}→{f['destination']}",
                               "seats": f["seats_available"],
                               "change": f["seats_available"] - init[k]} for k, f in inv._flights.items()],
                             width="stretch", hide_index=True)
                st.markdown("**Bookings made by the booking tool**")
                st.write([{k: b[k] for k in ("ident", "date", "ticket")} for b in inv.bookings] or "none")

with eval_tab:
    st.markdown("Each benchmark replays labelled cases through the real code (mock data, rule-based parsing: "
                "no LLM quota used). Reports are also saved in `eval/results/`.")
    from eval import run_rag, run_replies, run_scenarios
    c1, c2, c3 = st.columns(3)
    if c1.button("Run 26 end-to-end scenarios", width="stretch"):
        with st.spinner("Running scenarios..."):
            summary, results = run_scenarios.run_all()
        st.session_state.eval_md = run_scenarios.to_markdown(summary, results)
    if c2.button("Run policy retrieval benchmark", width="stretch"):
        st.session_state.eval_md = run_rag.to_markdown(run_rag.run())
    if c3.button("Run reply interpretation benchmark", width="stretch"):
        st.session_state.eval_md = run_replies.to_markdown(run_replies.run())
    if st.session_state.get("eval_md"):
        st.markdown(st.session_state.eval_md)

with about_tab:
    st.markdown("""
**Flow.** `central_agent` verifies the reported flight with the flight-status tool and builds the reservation.
`Passenger_Connections` compares the connection slack with the airport's minimum connection time.
If the connection breaks, `Rebooking` and the `Policy_Agent` run **in parallel**: one searches real seat inventory
for two strategies (keep the delayed flight and change the connection, or leave the origin on another routing),
the other retrieves the airline policy clauses that apply. The graph then **pauses** at `passenger_approval`
(human in the loop). Nothing is booked until the passenger chooses and the `Feasibility_Checker` re-checks the
seat live; then `confirm_booking` books and `final_confirmation` sends the message with cited policy entitlements.

**LLM.** Optional. Reads the passenger's report and replies into a fixed schema; Python validates every field.
A booking choice or decline that the rules don't independently confirm is confirmed with the passenger first.

**Policy RAG.** 22 fictional XYZ Airlines clauses (`data/policies/`), BM25 retrieval (optional hybrid with
embeddings), conditions checked in Python, every statement cited with its clause ID.

**Safety rules checked by the evaluation.** "CONFIRMED" only after the booking tool confirms · no oversold
flight · no seat taken unless the trip is confirmed · every cited clause exists and applies · hotel suggestions
labelled not booked · non-booking outcomes say the reservation is unchanged.
""")
