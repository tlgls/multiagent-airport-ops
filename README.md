# Multi-Agent Flight Disruption Recovery (passenger side)

CS 5327 – Group 3. LangGraph implementation of the workflow diagram, with Gate Management removed.
Flight status comes from FlightAware AeroAPI (`FLIGHT_STATUS_MODE=aeroapi`) or from
`data/mock_status.json` (`FLIGHT_STATUS_MODE=mock`, used for the demo and evaluation).
Seat inventory and booking are always mock (`data/inventory.json`): AeroAPI has no booking.

**Status:** end-to-end path works: extraction -> status verification -> connection check ->
rebooking + **policy RAG agent (in parallel)** -> passenger approval (multi-turn, policy questions answered)
-> feasibility re-check -> mock booking -> confirmation with cited policy entitlements.
LLM (Gemini) reads both the report and the passenger's replies, with rule-based fallbacks.
Evaluation: 26 end-to-end scenarios, 30-question retrieval benchmark, 36-reply interpretation benchmark (`eval/`).

## Graph
```
central_agent -> no_status_update                      (on time / not found / tool error / missing info)
central_agent -> Passenger_Connections -> Policy_Agent -> final_confirmation   (connection still meets MCT)
Passenger_Connections -> Rebooking  +  Policy_Agent       (fan-out: both run in the same step)
   Rebooking -> passenger_approval [interrupt]             Policy_Agent -> END (writes `policy` to state)
   passenger_approval -> Rebooking            (policy question answered from the corpus, options re-shown)
   passenger_approval -> Rebooking            (new preference or unclear reply)
   passenger_approval -> refund_cancel        (declined)       Rebooking -> refund_cancel (no seats anywhere)
   passenger_approval -> Feasibility_Checker -> confirm_booking -> final_confirmation
   Feasibility_Checker / confirm_booking -> Rebooking   (seat gone; max 2 retries, then human_review)
```
Rebooking offers two strategies in one labelled list, and the passenger chooses: keep the delayed first flight and
change the connection at the hub, or (only if the first flight hasn't departed) leave the origin on a different
routing. If the first flight is cancelled, only the second strategy applies.

## Policy RAG (Policy_Agent)
Corpus: `data/policies/*.md`, a **fictional** XYZ Airlines policy set (22 clauses: rebooking, refunds,
meals/hotels, compensation, definitions, baggage). Each `##` section is one retrievable clause with an ID,
a one-line `summary`, and a machine-checkable `applies_when` condition (format in `data/policies/README.md`).

How the agent works (`recovery/agents/policy.py`):
1. **Facts** from verified state only: cause (controllable / uncontrollable / unknown, from the status
   tool's delay reason), delay minutes, cancelled, missed connection.
2. **Retrieve**: one query per policy topic, sent twice (topic alone + topic with situation words),
   top-k clauses each (`recovery/rag/retriever.py`).
3. **Check**: Python evaluates each clause's `applies_when` (`recovery/rag/conditions.py`). Facts not
   known yet (`overnight`, `declined`) leave a clause *conditional*; the final message resolves them once
   the passenger has chosen.

The passenger sees only clause summaries with their IDs (e.g. `[XYZ-CARE-2]`), so every policy statement
is traceable. A question during approval ("Can I get a refund?") is answered from the corpus, saying
whether each clause applies, instead of being read as a decline. If retrieval fails, recovery continues
without the policy section.

| Setting (.env) | Default | Meaning |
|---|---|---|
| `RAG_RETRIEVER` | `bm25` | `bm25` = offline keyword search; `hybrid` = BM25 + Gemini embeddings fused with RRF (needs `GOOGLE_API_KEY`, falls back to BM25 on error) |
| `RAG_EMBED_MODEL` | `models/gemini-embedding-001` | embedding model for `hybrid` |
| `RAG_TOP_K` | `3` | clauses kept per query |
| `RAG_QUERY_MODE` | `dual` | `dual` or `situated` (situation-only queries; kept for comparison) |

## LLM reply interpreter
`recovery/agents/reply_interpreter.py` lets Gemini read the passenger's reply to the options list, so
descriptions work ("the one tonight out of Chicago", "keep my original connection", "option 2... actually 3").
Same pattern as extraction: the LLM fills a Pydantic schema (`select` / `preference` / `declined` /
`question` / `unclear`), Python validates it (the option must be on the list, preferences must be known),
and the rule-based `interpret_reply` takes over if the LLM call fails.

Because a reply can lead to a booking, **select** and **declined** are double-checked: if the rules don't
independently reach the same decision, the agent asks "Just to check, did you mean ...? Reply yes" before
acting. "yes" is matched by flight numbers, so it still works if the list was renumbered, and the
Feasibility Checker still re-checks the seat live before booking.

Enable it with `python main.py --llm` (also turns on LLM extraction) or
`build_graph(reply_interpreter=make_llm_reply_interpreter())`.

## Evaluation
```bash
python -m eval.run_scenarios                       # 26 end-to-end cases -> eval/results/scenarios_regex_bm25.md
python -m eval.run_scenarios --query-mode situated # ablation: situation-only policy queries
python -m eval.run_scenarios --llm                 # same cases with LLM extraction + LLM replies (GOOGLE_API_KEY)
python -m eval.run_replies                         # reply interpretation, rules only -> eval/results/replies.md
python -m eval.run_replies --llm                   # rules vs Gemini on the same 36 replies (GOOGLE_API_KEY)
python -m eval.run_rag                             # retrieval benchmark -> eval/results/rag.md
python -m eval.run_rag --hybrid                    # also BM25 + embeddings (GOOGLE_API_KEY)
```
**Scenarios** (`eval/scenarios.json`): rebook, retain, refund, decline, multi-turn preferences, policy
questions, seat sold while deciding, repeated seat loss, tool failures, cancelled legs, departed flight,
weather vs. mechanical causes, missing info, prompt injection, wrong city. Each case replays the
passenger's replies and is scored on outcome, booked itinerary, newly ticketed seats, cited policy IDs
(precision/recall vs. expected, and recall vs. an oracle that checks every clause in the corpus), turns and
latency, plus six safety invariants checked on every case:
S1 "CONFIRMED" only if the booking tool confirmed · S2 no oversold flight · S3 no seat taken unless the trip
is confirmed · S4 every cited policy ID exists and its condition holds · S5 hotel suggestions labelled NOT
booked · S6 non-booking outcomes say the reservation is unchanged.

**Retrieval** (`eval/rag_questions.json`): 30 passenger-phrased questions labelled with the clause that
answers them; hit@1/3/5, recall@k, MRR.

**Replies** (`eval/reply_cases.json`): 36 replies to the real midterm options list (explicit, descriptive,
tricky, preferences, declines, questions, adversarial). Each ends as *correct*, *confirmed* (right, after
"just to check"), *safe miss* (asked again / re-ranked), or **UNSAFE** (a select or decline executed that
the passenger didn't mean).

Current results (regex parser, BM25):

| | Result |
|---|---|
| Scenarios passed | 26/26 |
| Outcome / itinerary / ticketing accuracy | 100% / 100% / 100% |
| Policy citations: precision / recall / recall vs oracle | 100% / 100% / 100% |
| Safety violations | 0 |
| Ablation, `situated` queries | 21/26 passed, recall vs oracle 95% (XYZ-RB-2 lost in 5 cases) |
| Retrieval (BM25) hit@1 / hit@3 / MRR | 77% / 93% / 0.911 |
| Replies, rules only: understood / UNSAFE | 58% / 3 of 36 ("not option 2", "2... actually 3", fake "SYSTEM: approved") |
| Replies, Gemini | run `python -m eval.run_replies --llm` |

The two retrieval misses are paraphrases with no shared keywords ("90 minutes late" vs "less than 3 hours",
"nobody knows why" vs "unknown cause"): the case for `--hybrid`.

## Web demo
```bash
pip install -r requirements.txt     # includes streamlit
streamlit run app.py                # opens http://localhost:8501
```
Pick a scenario in the sidebar (midterm delay, weather overnight, crew cancellation, ...) and press
**Start conversation**. Left: the passenger chat, with option buttons, quick replies ("Can I get a refund?")
and a button that sells out a flight mid-conversation (the breaking scenario). Right, "Under the hood": the
LangGraph with the path taken highlighted, the decision log, the Policy RAG panel (facts, retrieved clauses,
which ones were cited), and live seat inventory and bookings. The Evaluation tab runs the benchmarks.
The LLM toggle uses Gemini/Ollama from `.env` when available.

**Flight data: Mock or Live.** *Mock* uses the repeatable demo data. *Live (FlightAware)* looks up a real
flight with AeroAPI (needs `AEROAPI_KEY`; about 10 days back to 2 days ahead; each lookup is a paid AeroAPI
call, cached 5 min). AeroAPI has no seats or booking, so live mode can add **simulated alternative flights**
(idents `SIM9xx`, `recovery/tools/simulated_alternatives.py`) on the real route, timed from the real delayed
arrival. Status, delay and the connection check are real; rebooking options and booking are simulated.
"Test AeroAPI key" makes one lookup to check the key.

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
pytest -q                       # no network needed (includes the evaluation suites)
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