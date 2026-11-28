# Multi-Agent Flight Disruption Recovery (passenger side)

CS 5327 – Group 3. LangGraph implementation of the workflow diagram, with Gate Management removed.
Flight status comes from FlightAware AeroAPI (`FLIGHT_STATUS_MODE=aeroapi`) or from
`data/mock_status.json` (`FLIGHT_STATUS_MODE=mock`, used for the demo and evaluation).
Seat inventory and booking are always mock (`data/inventory.json`): AeroAPI has no booking.

**Status:** end-to-end path works: extraction -> status verification -> connection check ->
rebooking -> passenger approval (multi-turn) -> feasibility re-check -> mock booking -> confirmation.
Next: policy RAG, parallel policy agent, LLM reply interpreter, evaluation.

## Graph
```
central_agent -> no_status_update                      (on time / not found / tool error / missing info)
central_agent -> Passenger_Connections -> final_confirmation          (connection still meets MCT)
Passenger_Connections -> Rebooking -> passenger_approval [interrupt]
   passenger_approval -> Rebooking            (new preference or unclear reply)
   passenger_approval -> refund_cancel        (declined)       Rebooking -> refund_cancel (no seats anywhere)
   passenger_approval -> Feasibility_Checker -> confirm_booking -> final_confirmation
   Feasibility_Checker / confirm_booking -> Rebooking   (seat gone; max 2 retries, then human_review)
```
Rebooking offers two strategies in one labelled list, and the passenger chooses: keep the delayed first flight and
change the connection at the hub, or (only if the first flight hasn't departed) leave the origin on a different
routing. If the first flight is cancelled, only the second strategy applies.

## Setup
```bash
pip install -r requirements.txt
cp .env.example .env        # add your AEROAPI_KEY
```

## Run
```bash
python main.py                  # interactive (set FLIGHT_STATUS_MODE=mock for demo data): report, name, email, optional connecting flight
python main.py --log            # same, plus the decision log after each report
python main.py -m "Flight AA1234 from Dallas today" --name "Jordan Lee" --connect AA567
python main.py --check-key      # one live AeroAPI call to test your key
python main.py --mermaid        # graph as Mermaid text
pytest -q                       # no network needed
```
AeroAPI only covers flights departing roughly 10 days ago through 2 days from now.

## Central agent (Step 1)
1. **Parse** the report: flight number, date, claimed time, claimed origin/destination (rule-based; `parse_report` is the swap point for an LLM).
2. **Verify** with the Flight Status tool. Delayed = departure slips ≥ 15 min; cancelled counts as disrupted.
3. **Build the reservation** from the verified flight (`recovery/tools/reservation.py`): a new 6-character PNR, the passenger's name/email, and one leg per verified flight. An optional connecting flight is also looked up live and added only if it departs from the airport the first flight lands at.
4. **Flag mismatches** between the report and verified data (wrong time or city, a connection that doesn't line up). They are logged, never acted on.
5. **Route:** delayed/cancelled → `Passenger_Connections`; on time / not found / API error / missing info → `no_status_update`.

## Flight Status tool
`recovery/tools/flight_status.py` — `AeroAPIStatusProvider` calls `GET /flights/{ident}` with the
`x-apikey` header, checks the date is inside AeroAPI's window before calling, matches the instance
by local departure date, converts times to local, caches for 5 min, and turns 400/401/403/429 into
an `error` status instead of crashing.