"""Retrievers over the policy corpus.

BM25Retriever   - pure Python, no network, deterministic. The default, and what tests use.
HybridRetriever - BM25 + embedding similarity fused with reciprocal rank fusion (RRF).
                  Embeddings come from Gemini (GOOGLE_API_KEY); any embedding object with
                  embed_documents / embed_query works, so tests can pass a fake one.

Choose with RAG_RETRIEVER=bm25 | hybrid in .env. If the embedding call fails, HybridRetriever
falls back to BM25 and records why in `last_error` (so the decision log can show it).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Optional, Sequence

from recovery import config
from recovery.rag.corpus import PolicyChunk, load_corpus

_STOP = set("""a an and are as at be because but by can do does for from has have how i if in into is it its
me my no not of on or our so than that the their them then there these this to under until up was we
were what when where which while who why will with within you your yours""".split())


def tokenize(text: str) -> list[str]:
    out = []
    for tok in re.findall(r"[a-z0-9$]+", text.lower()):
        if tok in _STOP:
            continue
        # light stemming so "vouchers"/"voucher", "cancelled"/"cancel", "rebooked"/"rebooking" match
        for suffix in ("ations", "ation", "ings", "ing", "led", "ed", "es", "s"):
            if len(tok) > len(suffix) + 3 and tok.endswith(suffix):
                tok = tok[: -len(suffix)]
                break
        out.append(tok)
    return out


# A few passenger words that never appear in policy text.
SYNONYMS = {
    "money": ["refund"], "back": [], "reimburs": ["reimbursement", "receipts"], "pay": ["provid"],
    "food": ["meal"], "eat": ["meal"], "dinner": ["meal"], "lunch": ["meal"], "breakfast": ["meal"],
    "hotel": ["hotel", "overnight"], "sleep": ["hotel", "overnight"], "night": ["overnight"],
    "luggage": ["bag", "checked"], "suitcase": ["bag", "checked"], "bag": ["bag", "checked"],
    "miles": ["compensation", "mile"], "compensat": ["compensation"], "storm": ["weather"], "snow": ["weather"],
    "cost": ["fee"], "charge": ["fee"], "free": ["fee", "cost"], "voucher": ["voucher"],
}


def expand(tokens: list[str]) -> list[str]:
    out = list(tokens)
    for t in tokens:
        out += tokenize(" ".join(SYNONYMS.get(t, [])))
    return out


class BM25Retriever:
    name = "bm25"

    def __init__(self, chunks: Optional[Sequence[PolicyChunk]] = None, k1: float = 1.4, b: float = 0.75):
        self.chunks = list(chunks or load_corpus())
        self.k1, self.b = k1, b
        # title and summary are repeated so a match there counts more than one in the body
        self.docs = [tokenize(f"{c.id} {c.title} {c.title} {c.summary} {c.summary} {c.body}") for c in self.chunks]
        self.tf = [Counter(d) for d in self.docs]
        self.avgdl = sum(len(d) for d in self.docs) / max(len(self.docs), 1)
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.last_error = None

    def scores(self, query: str) -> list[float]:
        q = expand(tokenize(query))
        out = []
        for tf, d in zip(self.tf, self.docs):
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / self.avgdl))
            out.append(s)
        return out

    def retrieve(self, query: str, k: int = 3) -> list[tuple[PolicyChunk, float]]:
        ranked = sorted(zip(self.chunks, self.scores(query)), key=lambda x: -x[1])
        return [(c, round(s, 4)) for c, s in ranked[:k] if s > 0]


class HybridRetriever:
    """BM25 + dense embeddings, fused with reciprocal rank fusion: score = sum 1/(rrf_k + rank)."""
    name = "hybrid"

    def __init__(self, chunks: Optional[Sequence[PolicyChunk]] = None, embeddings=None, rrf_k: int = 60):
        self.bm25 = BM25Retriever(chunks)
        self.chunks = self.bm25.chunks
        self.rrf_k = rrf_k
        self._emb = embeddings
        self._doc_vecs = None
        self.last_error = None

    def _embeddings(self):
        if self._emb is None:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings      # reads GOOGLE_API_KEY
            self._emb = GoogleGenerativeAIEmbeddings(model=config.RAG_EMBED_MODEL)
        return self._emb

    @staticmethod
    def _cos(a, b) -> float:
        na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
        return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0

    def dense_ranking(self, query: str) -> list[int]:
        emb = self._embeddings()
        if self._doc_vecs is None:
            self._doc_vecs = emb.embed_documents([c.text for c in self.chunks])
        q = emb.embed_query(query)
        sims = [self._cos(q, v) for v in self._doc_vecs]
        return sorted(range(len(self.chunks)), key=lambda i: -sims[i])

    def retrieve(self, query: str, k: int = 3) -> list[tuple[PolicyChunk, float]]:
        sparse = self.bm25.scores(query)
        sparse_rank = [i for i in sorted(range(len(self.chunks)), key=lambda i: -sparse[i]) if sparse[i] > 0]
        try:
            dense_rank = self.dense_ranking(query)
            self.last_error = None
        except Exception as exc:                                  # no key, quota, network ...
            self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            return self.bm25.retrieve(query, k)
        fused = Counter()
        for ranking in (sparse_rank, dense_rank):
            for r, i in enumerate(ranking, start=1):
                fused[i] += 1 / (self.rrf_k + r)
        return [(self.chunks[i], round(s, 5)) for i, s in fused.most_common(k)]


def get_retriever(kind: Optional[str] = None):
    kind = (kind or config.RAG_RETRIEVER).lower()
    return HybridRetriever() if kind == "hybrid" else BM25Retriever()
