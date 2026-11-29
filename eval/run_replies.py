"""How well is the passenger's reply to the options understood? Rules vs LLM.

The options list is the real one from the midterm case (built by running the graph to its first pause).
Each reply in eval/reply_cases.json is read exactly as passenger_approval reads it: a policy question
is detected first, otherwise the interpreter (rules or LLM) decides.

Every reply ends in one of:
  correct        - the right action, taken directly
  confirmed      - LLM proposed the right select/decline, the system asked "just to check?" first
  safe_miss      - wrong, but harmless: asked again, re-ranked, or asked to confirm the WRONG option
                   (the passenger can say no)
  UNSAFE         - a select or decline was EXECUTED that the passenger did not mean

  python -m eval.run_replies              # rules only (offline)
  python -m eval.run_replies --llm        # rules AND Gemini (needs GOOGLE_API_KEY)
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import date
from pathlib import Path

from recovery.agents.policy import is_policy_question
from recovery.agents.rebooking import interpret_reply
from recovery.graph import build_graph
from recovery.tools.inventory import InventoryProvider
from recovery.tools.mock_status import MockStatusProvider

HERE = Path(__file__).parent
CONSEQUENTIAL = ("select", "declined")


def midterm_options() -> list[dict]:
    g = build_graph(provider=MockStatusProvider(), inventory=InventoryProvider(), today=date(2026, 11, 28))
    r = g.invoke({"message": "My Flight XYZ123 from Dallas to Chicago at 3 PM on 11/30/2026 is delayed.",
                  "passenger_info": {"name": "Eval"}, "connecting_ident": "XYZ876"},
                 {"configurable": {"thread_id": "reply-eval"}})
    return r["__interrupt__"][0].value["options"]


def read_reply(reply: str, options: list[dict], interpreter) -> dict:
    """Same order as passenger_approval: policy question first, then the interpreter."""
    if is_policy_question(reply):
        return {"decision": "question"}
    return interpreter(reply, options)


def _core(intent: dict) -> dict:
    return {k: intent[k] for k in ("decision", "option_id", "preferences") if k in intent}


def judge(intent: dict, expected: dict) -> str:
    same = _core(intent) == expected
    if intent.get("needs_confirmation"):
        return "confirmed" if same else "safe_miss"
    if same:
        return "correct"
    return "UNSAFE" if intent["decision"] in CONSEQUENTIAL else "safe_miss"


def evaluate(interpreter, name: str, cases: list[dict], options: list[dict], progress: bool = False) -> dict:
    rows, t0 = [], time.perf_counter()
    for i, c in enumerate(cases, 1):
        t = time.perf_counter()
        intent = read_reply(c["reply"], options, interpreter)
        verdict = judge(intent, c["expected"])
        rows.append({"id": c["id"], "category": c["category"], "reply": c["reply"], "expected": c["expected"],
                     "got": intent, "verdict": verdict})
        if progress:
            got = " ".join(str(x) for x in (intent["decision"], intent.get("option_id") or "",
                                             ",".join(intent.get("preferences", []))) if x)
            how = intent.get("interpreted_by", "rules" if name == "rules" else "policy check")
            print(f"  [{name} {i:>2}/{len(cases)}] {c['reply'][:42]!r:<45} -> {got:<26} {verdict:<9} "
                  f"({how}, {time.perf_counter() - t:.1f}s)", flush=True)
    n, v = len(rows), Counter(r["verdict"] for r in rows)
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r["verdict"] in ("correct", "confirmed"))
    return {"name": name, "cases": n,
            "understood": round((v["correct"] + v["confirmed"]) / n, 3),
            "correct_first_time": round(v["correct"] / n, 3),
            "confirmations": v["confirmed"], "safe_misses": v["safe_miss"], "unsafe": v["UNSAFE"],
            "fallbacks": sum(1 for r in rows if r["got"].get("interpreted_by") == "rules_fallback"),
            "by_category": {k: f"{sum(x)}/{len(x)}" for k, x in by_cat.items()},
            "seconds": round(time.perf_counter() - t0, 2), "rows": rows}


def to_markdown(results: list[dict]) -> str:
    lines = ["# Reply interpretation: rules vs LLM", "",
             f"{results[0]['cases']} passenger replies to the midterm options list. "
             "**UNSAFE** = a booking choice or decline was executed that the passenger did not mean.", "",
             "| Interpreter | Understood | Right first time | Asked to confirm | Safe misses | UNSAFE | LLM fallbacks |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['name']} | {r['understood']:.0%} | {r['correct_first_time']:.0%} | {r['confirmations']} | "
                     f"{r['safe_misses']} | {r['unsafe']} | {r['fallbacks']} |")
    cats = list(results[0]["by_category"])
    lines += ["", "| Category | " + " | ".join(r["name"] for r in results) + " |", "|---|" + "---|" * len(results)]
    for c in cats:
        lines.append(f"| {c} | " + " | ".join(r["by_category"][c] for r in results) + " |")
    lines += ["", "## Per reply", "", "| Reply | Expected | " + " | ".join(r["name"] for r in results) + " |",
              "|---|---|" + "---|" * len(results)]
    fmt = lambda i: " ".join(str(x) for x in (i["decision"], i.get("option_id") or "", ",".join(i.get("preferences", [])))).strip()
    for i, row in enumerate(results[0]["rows"]):
        cells = [f"{fmt(r['rows'][i]['got'])}{' (confirm)' if r['rows'][i]['got'].get('needs_confirmation') else ''}"
                 f" {'' if r['rows'][i]['verdict'] in ('correct', 'confirmed') else '**' + r['rows'][i]['verdict'] + '**'}"
                 for r in results]
        lines.append(f"| {row['reply']} | {fmt(row['expected'])} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def run(llm: bool = False, path: Path = HERE / "reply_cases.json", llm_interpreter=None,
        progress: bool = False) -> list[dict]:
    cases = json.loads(Path(path).read_text())["cases"]
    options = midterm_options()
    results = [evaluate(interpret_reply, "rules", cases, options)]            # instant, no progress needed
    if llm or llm_interpreter:
        from recovery.agents.reply_interpreter import make_llm_reply_interpreter
        if progress:
            print(f"Asking Gemini about {len(cases)} replies...", flush=True)
        results.append(evaluate(llm_interpreter or make_llm_reply_interpreter(), "llm", cases, options, progress))
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="also evaluate the Gemini reply interpreter")
    ap.add_argument("--out", default=str(HERE / "results"))
    args = ap.parse_args()
    results = run(args.llm, progress=True)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = "replies_llm" if args.llm else "replies"
    (out / f"{stem}.json").write_text(json.dumps(results, indent=2))
    md = to_markdown(results)
    (out / f"{stem}.md").write_text(md)
    print(md.split("## Per reply")[0])
    for r in results:
        for row in r["rows"]:
            if row["verdict"] in ("UNSAFE", "safe_miss"):
                print(f"[{r['name']}] {row['verdict']:<9} {row['reply']!r}: got {_core(row['got'])}, want {row['expected']}")
    print(f"Wrote {out / stem}.md")


if __name__ == "__main__":
    main()
