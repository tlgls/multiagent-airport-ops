"""Run disruption reports through the graph using live AeroAPI data.

  python main.py                                   # interactive: type your report
  python main.py -m "Flight AA1234 from Dallas today" --name "Jordan Lee" --connect AA567
  python main.py --check-key                       # just test your AeroAPI key
  python main.py --mermaid                         # print the graph as Mermaid
"""
import argparse
import json
import uuid
from datetime import datetime

from langgraph.types import Command

from recovery.graph import build_graph
from recovery.tools.flight_status import AeroAPIError, get_provider

QUIT_WORDS = {"q", "quit", "exit"}


def run_once(graph, message, name=None, email=None, connect=None, thread_id=None):
    """Start a conversation. Same thread_id = same conversation (the checkpointer remembers it)."""
    config = {"configurable": {"thread_id": thread_id or str(uuid.uuid4())}}
    state = {"message": message, "passenger_info": {"name": name, "email": email}, "connecting_ident": connect}
    return graph.invoke(state, config), config


def converse(graph, result, config):
    """While the graph is paused at passenger_approval, show the options and resume with the reply."""
    while "__interrupt__" in result:
        print("\n" + result["__interrupt__"][0].value["message"])
        reply = ask("\nYour reply: ")
        if reply.lower() in QUIT_WORDS:
            print("Stopped. Nothing was booked.")
            return result
        result = graph.invoke(Command(resume=reply), config)
    return result


def _t(iso):
    return datetime.fromisoformat(iso).strftime("%b %d %I:%M %p") if iso else "?"


def print_result(result, message, show_log):
    st = result.get("status", {})
    print(f"\nReport : {message}")
    print(f"Parsed : {result.get('request')}")
    print(f"Status : {st.get('status')} (raw={st.get('raw_status')}, delay={st.get('delay_minutes')} min)")

    res = result.get("passenger")
    if res:
        print(f"\nReservation {res['pnr']} for {res['name']} ({res['origin']} -> {res['final_destination']})")
        for leg in res["legs"]:
            print(f"  {leg['ident']:<8} {leg['origin']} -> {leg['destination']}   "
                  f"dep {_t(leg['scheduled_departure'])} (now {_t(leg['estimated_departure'])})   "
                  f"arr {_t(leg['scheduled_arrival'])} (now {_t(leg['estimated_arrival'])})   [{leg['status']}]")

    if result.get("discrepancies"):
        print("\nMismatch:", *result["discrepancies"], sep="\n  - ")
    print(f"\nRoute  : {result.get('route')}  ->  outcome: {result.get('outcome')}")
    print(f"\nPassenger message:\n{result.get('passenger_message')}")
    if show_log:
        print("\nDecision log:")
        for e in result["log"]:
            print(f"  {e['agent']:<22} {e['event']:<24} {json.dumps(e.get('detail'), default=str)[:160]}")


def ask(prompt):
    """input() that treats Ctrl+D / Ctrl+C as quitting."""
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return "quit"


def interactive(graph, show_log):
    print("Flight Disruption Recovery (live AeroAPI data)")
    print("Describe what's happening with a real flight departing between ~10 days ago and 2 days from now.")
    print("Example: Flight AA1234 out of Dallas is delayed, it was supposed to leave 3:00 PM today")
    print("Type 'quit' to exit.\n")
    while True:
        message = ask("Your report: ")
        if message.lower() in QUIT_WORDS:
            return
        if not message:
            continue
        name = ask("Your name (Enter to skip): ") or None
        email = ask("Email for confirmation (Enter to skip): ") or None
        connect = ask("Connecting flight number, if any (Enter to skip): ") or None
        if any(x and x.lower() in QUIT_WORDS for x in (name, email, connect)):
            return

        result, cfg = run_once(graph, message, name, email, connect)

        # If the central agent couldn't find a flight number or date, ask for just those and retry.
        missing = result.get("status", {}).get("missing") or []
        if missing:
            extra = []
            if "ident" in missing:
                extra.append("flight " + ask("Flight number (e.g. AA1234): "))
            if "date" in missing:
                extra.append("on " + ask("Departure date (e.g. today, or 10/30/2026): "))
            message = f"{message} {' '.join(extra)}"
            result, cfg = run_once(graph, message, name, email, connect)

        result = converse(graph, result, cfg)

        print_result(result, message, show_log)
        print("\n" + "-" * 60 + "\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("-m", "--message", help="run one report and exit (skips the prompts)")
    p.add_argument("--name", help="passenger name for --message")
    p.add_argument("--email", help="passenger email for --message")
    p.add_argument("--connect", help="connecting flight number for --message")
    p.add_argument("--log", action="store_true", help="print the decision log")
    p.add_argument("--llm", action="store_true",
                   help="use the LLM to read the report AND the replies to the options (needs GOOGLE_API_KEY)")
    p.add_argument("--check-key", action="store_true", help="test the AeroAPI key with one call")
    p.add_argument("--mermaid", action="store_true")
    args = p.parse_args()

    if args.mermaid:
        print(build_graph().get_graph().draw_mermaid())
        return

    if args.check_key:
        from datetime import date
        status = get_provider().get_status("AAL1793", date.today().isoformat())
        print(json.dumps(status.to_dict(), indent=2))
        print("\nKey OK." if status.status != "error" else "\nKey check failed - see 'error' above.")
        return

    try:
        provider = get_provider()      # one provider for the session, so its 5-minute cache is shared
    except AeroAPIError as exc:
        raise SystemExit(f"Can't start: {exc}")
    parser = reply_interpreter = None
    if args.llm:
        from recovery.agents.extraction import make_llm_parser
        from recovery.agents.reply_interpreter import make_llm_reply_interpreter
        parser, reply_interpreter = make_llm_parser(), make_llm_reply_interpreter()
    graph = build_graph(provider=provider, parser=parser, reply_interpreter=reply_interpreter)
    if args.message:
        result, cfg = run_once(graph, args.message, args.name, args.email, args.connect)
        print_result(converse(graph, result, cfg), args.message, args.log)
    else:
        interactive(graph, args.log)


if __name__ == "__main__":
    main()