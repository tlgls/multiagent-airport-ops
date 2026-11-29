"""Retrieval quality on the policy corpus.

Each question in eval/rag_questions.json is labelled with the clause(s) that answer it.
Metrics per retriever:
  hit@k     - share of questions where the BEST clause (first label) is in the top k
  recall@k  - share of all labelled clauses found in the top k (averaged over questions)
  MRR       - mean of 1 / rank of the first relevant clause (0 if not in the top 10)

  python -m eval.run_rag                       # BM25 (offline)
  python -m eval.run_rag --hybrid              # also BM25 + Gemini embeddings (needs GOOGLE_API_KEY)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean

from recovery.rag.corpus import load_corpus
from recovery.rag.retriever import BM25Retriever, HybridRetriever

HERE = Path(__file__).parent
KS = (1, 3, 5)


def evaluate_retriever(retriever, questions: list[dict], depth: int = 10) -> dict:
    rows = []
    for q in questions:
        ranked = [c.id for c, _ in retriever.retrieve(q["question"], depth)]
        rel = q["relevant"]
        first = next((i for i, cid in enumerate(ranked, 1) if cid in rel), None)
        best = ranked.index(rel[0]) + 1 if rel[0] in ranked else None
        rows.append({"id": q["id"], "question": q["question"], "relevant": rel, "top3": ranked[:3],
                     "best_rank": best, "rr": 1 / first if first else 0.0,
                     **{f"hit@{k}": bool(best and best <= k) for k in KS},
                     **{f"recall@{k}": len(set(ranked[:k]) & set(rel)) / len(rel) for k in KS}})
    summary = {"retriever": retriever.name, "questions": len(rows), "MRR": round(mean(r["rr"] for r in rows), 3),
               **{f"hit@{k}": round(mean(r[f"hit@{k}"] for r in rows), 3) for k in KS},
               **{f"recall@{k}": round(mean(r[f"recall@{k}"] for r in rows), 3) for k in KS},
               "error": getattr(retriever, "last_error", None)}
    return {"summary": summary, "rows": rows}


def check_labels(questions: list[dict]):
    ids = {c.id for c in load_corpus()}
    bad = [(q["id"], r) for q in questions for r in q["relevant"] if r not in ids]
    if bad:
        raise ValueError(f"labels not in corpus: {bad}")


def to_markdown(results: list[dict]) -> str:
    lines = ["# Policy retrieval evaluation", "",
             f"{results[0]['summary']['questions']} passenger-phrased questions over {len(load_corpus())} policy clauses.", "",
             "| Retriever | hit@1 | hit@3 | hit@5 | recall@3 | recall@5 | MRR |", "|---|---|---|---|---|---|---|"]
    for r in results:
        s = r["summary"]
        lines.append(f"| {s['retriever']} | {s['hit@1']:.0%} | {s['hit@3']:.0%} | {s['hit@5']:.0%} | "
                     f"{s['recall@3']:.0%} | {s['recall@5']:.0%} | {s['MRR']:.3f} |")
        if s["error"]:
            lines.append(f"\n> {s['retriever']} fell back to BM25: {s['error']}\n")
    for r in results:
        lines += ["", f"## {r['summary']['retriever']}: per question", "",
                  "| | Question | Expected | Top 3 retrieved | Rank of best |", "|---|---|---|---|---|"]
        for row in r["rows"]:
            mark = "ok" if row["hit@1"] else ("top3" if row["hit@3"] else "MISS")
            lines.append(f"| {mark} | {row['question']} | {', '.join(row['relevant'])} | {', '.join(row['top3'])} | "
                         f"{row['best_rank'] or '>10'} |")
    return "\n".join(lines) + "\n"


def run(hybrid: bool = False, path: Path = HERE / "rag_questions.json") -> list[dict]:
    questions = json.loads(Path(path).read_text())["questions"]
    check_labels(questions)
    retrievers = [BM25Retriever()] + ([HybridRetriever()] if hybrid else [])
    return [evaluate_retriever(r, questions) for r in retrievers]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hybrid", action="store_true", help="also evaluate BM25 + Gemini embeddings")
    ap.add_argument("--out", default=str(HERE / "results"))
    args = ap.parse_args()
    results = run(args.hybrid)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "rag.json").write_text(json.dumps(results, indent=2))
    md = to_markdown(results)
    (out / "rag.md").write_text(md)
    print(md.split("## ")[0])
    for r in results:
        for row in r["rows"]:
            if not row["hit@3"]:
                print(f"MISS@3 [{r['summary']['retriever']}] {row['question']} -> {row['top3']} (want {row['relevant'][0]})")
    print(f"Wrote {out / 'rag.md'} and rag.json")


if __name__ == "__main__":
    main()
