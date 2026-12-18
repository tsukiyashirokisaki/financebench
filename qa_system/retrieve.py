"""Hybrid retrieval over one document's pages.

Pipeline (per question, scoped to the question's document):
  1. Chunk every page into overlapping line windows (keeps page id).
  2. Score chunks with BM25 (lexical, good for exact line items and years)
     and a dense bi-encoder (semantic, good for paraphrased questions).
  3. Fuse with reciprocal-rank fusion, rerank the top candidates with a
     cross-encoder.
  4. Aggregate to pages, add a boost for the financial statement the
     question names (cash flow statement, balance sheet, P&L...), and
     return the top pages with their best passage as provenance.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

from .parse import load_pages

ROOT = Path(__file__).resolve().parent.parent
EMB_CACHE = ROOT / "cache" / "emb"

DENSE_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"

CHUNK_LINES = 18
CHUNK_STRIDE = 12

# Per statement: (question names it, title on the page [matched with spaces
# removed, since PDFs split words like "Shee t"], line items the page must have).
STATEMENTS = {
    "cash_flow": (
        r"cash ?flows? statement|statement of cash flows?|cash flow",
        r"statements?of(consolidated)?cashflows?|cashflows?statements?",
        [r"operating activities", r"investing activities"],
    ),
    "balance_sheet": (
        r"balance sheet|statement of financial position",
        r"balancesheets?|statements?offinancial(position|condition)",
        [r"total assets", r"total (current )?liabilities"],
    ),
    "income": (
        r"income statement|p&l|statements? of (income|operations|earnings)|profit and loss",
        r"statements?of(consolidated)?(income|operations|earnings)(andcomprehensive(income|loss))?"
        r"|incomestatements?",
        [r"net (income|earnings|loss)|net \(loss\)", r"revenue|net sales|sales|total interest income"],
    ),
}

# Questions that need a statement without naming it.
IMPLIED = [
    (r"operating margin|gross margin|operating income|ebitda|revenue growth|cogs|cost of goods|"
     r"net income|net profit|profit margin|eps|earnings per share", ["income"]),
    (r"capital.intensive", ["cash_flow", "balance_sheet", "income"]),
    (r"return on assets|\broa\b|asset turnover", ["income", "balance_sheet"]),
    (r"liabilit|\bdebt\b|accounts receivable|\bnet ar\b|inventor|total assets|working capital|"
     r"quick ratio|current ratio|shareholders|equity|liquidat", ["balance_sheet"]),
    (r"capex|capital expenditure|free cash flow|dividend|cash from operations|operating cash flow",
     ["cash_flow"]),
]

# Metric vocabulary -> the line-item wording 10-Ks actually use.
EXPANSIONS = {
    "capital expenditure": "purchases of property plant and equipment capital expenditures additions",
    "capex": "purchases of property plant and equipment capital expenditures",
    "revenue": "net sales total revenues",
    "cogs": "cost of goods sold cost of sales cost of revenue",
    "cost of goods sold": "cost of sales cost of revenue",
    "ppne": "property plant and equipment net",
    "pp&e": "property plant and equipment net",
    "operating income": "operating income income from operations operating profit",
    "ebitda": "operating income depreciation and amortization",
    "dividend": "cash dividends paid dividends declared",
    "accounts payable": "accounts payable trade payables",
    "inventory": "inventories",
    "free cash flow": "net cash provided by operating activities purchases of property plant equipment",
    "working capital": "total current assets total current liabilities",
    "quick ratio": "cash and cash equivalents marketable securities accounts receivable total current liabilities",
    "net income": "net income net earnings attributable",
    "effective tax rate": "effective tax rate provision for income taxes",
    "total assets": "total assets",
    "eps": "earnings per share diluted",
    "segment": "segment reporting operating segments",
    "gross margin": "gross margin gross profit net sales cost of sales",
}

_TOKEN = re.compile(r"[a-z]+|\d+(?:\.\d+)?")
_STOP = set(
    "the a an of and or in on for to is was were be by as at what which how from with that this "
    "its it are has have had their they company s fy give response question relying details "
    "shown statement statements answer usd millions billions".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


@dataclass
class Chunk:
    page: int
    text: str


@dataclass
class PageHit:
    page: int
    score: float
    passage: str
    text: str
    reasons: list[str] = field(default_factory=list)


def chunk_pages(pages: list[dict]) -> list[Chunk]:
    chunks = []
    for p in pages:
        lines = p["text"].splitlines()
        if not lines:
            continue
        for start in range(0, max(1, len(lines) - CHUNK_LINES + CHUNK_STRIDE), CHUNK_STRIDE):
            body = "\n".join(lines[start : start + CHUNK_LINES])
            if body.strip():
                chunks.append(Chunk(p["page"], body))
    return chunks


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.docs, self.k1, self.b = docs, k1, b
        self.avgdl = sum(map(len, docs)) / max(1, len(docs))
        df = Counter(t for d in docs for t in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tfs = [Counter(d) for d in docs]

    def scores(self, query: list[str]) -> np.ndarray:
        out = np.zeros(len(self.docs))
        for i, (tf, d) in enumerate(zip(self.tfs, self.docs)):
            norm = self.k1 * (1 - self.b + self.b * len(d) / self.avgdl)
            out[i] = sum(
                self.idf[t] * tf[t] * (self.k1 + 1) / (tf[t] + norm) for t in query if t in tf
            )
        return out


@lru_cache(maxsize=1)
def _dense():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(DENSE_MODEL)


@lru_cache(maxsize=1)
def _reranker():
    from sentence_transformers import CrossEncoder

    return CrossEncoder(RERANK_MODEL)


@lru_cache(maxsize=8)
def _index(doc_name: str):
    pages = load_pages(doc_name)
    chunks = chunk_pages(pages)
    bm25 = BM25([tokenize(c.text) for c in chunks])
    EMB_CACHE.mkdir(parents=True, exist_ok=True)
    f = EMB_CACHE / f"{doc_name}.npy"
    if f.exists() and len(np.load(f)) == len(chunks):
        emb = np.load(f)
    else:
        emb = _dense().encode([c.text for c in chunks], batch_size=64, normalize_embeddings=True)
        np.save(f, emb)
    return pages, chunks, bm25, emb


def expand_query(question: str) -> str:
    q = question.lower()
    extra = [v for k, v in EXPANSIONS.items() if k in q]
    return question + (" " + " ".join(extra) if extra else "")


def wanted_statements(question: str) -> dict[str, float]:
    """Statements the question needs -> boost weight (named > implied)."""
    q = question.lower()
    out = {name: 1.0 for name, (qpat, _, _) in STATEMENTS.items() if re.search(qpat, q)}
    for pat, names in IMPLIED:
        if re.search(pat, q):
            for n in names:
                out.setdefault(n, 0.6)
    return out


_NUM = re.compile(r"\(?\$?\d[\d,]*(?:\.\d+)?\)?")


def statement_score(text: str, name: str) -> float:
    """>0 if the page looks like the primary `name` statement; higher = more so."""
    _, title, items = STATEMENTS[name]
    low = text.lower()
    # Any one signature item: long statements split across two pages.
    if not any(re.search(p, low) for p in items):
        return 0.0
    # The title must be a line of its own ("Consolidated Balance Sheets",
    # optionally "(continued)"), not a phrase inside "Analysis of ..." or
    # "Notes to ...". Spaces are dropped because PDFs split words ("Shee t").
    title_line = re.compile(
        rf"(?:[a-z]{{0,30}}(?:inc|corp|corporation|company|plc|ltd|llc))?"  # "NIKE, Inc."
        rf"(consolidated)?(?:{title})(continued)?"
        rf"(?:[a-z]{{0,40}}(?:inc|incorporated|subsidiaries|companies|corporation))?"
    )
    best = 0.0
    for line in text.splitlines()[:8]:
        norm = re.sub(r"[^a-z]", "", line.lower())
        if title_line.fullmatch(norm):
            best = max(best, 10.0 if "consolidated" in norm else 5.0)
    if not best:
        return 0.0
    # Tie-break: real statements are dense tables.
    lines = max(1, len(text.splitlines()))
    return best + len(_NUM.findall(text)) / lines


@lru_cache(maxsize=64)
def statement_pages(doc_name: str, name: str, keep: int = 1) -> list[int]:
    """Pages holding the primary statement. Keeps the densest match plus an
    adjacent page when the statement runs over two pages."""
    pages = load_pages(doc_name)
    scored = sorted(((statement_score(p["text"], name), p["page"]) for p in pages), reverse=True)
    scored = [(s, pg) for s, pg in scored if s > 0]
    if not scored:
        return []
    best = [pg for _, pg in scored[:keep]]
    # Two-page statements (assets / liabilities): the neighbour repeats the title.
    for nb in (best[0] - 1, best[0] + 1):
        if 0 <= nb < len(pages) and statement_score(pages[nb]["text"], name) >= scored[0][0] - 2:
            best.append(nb)
    return best


def _rrf(*rankings: np.ndarray, k: int = 60) -> np.ndarray:
    out = np.zeros(len(rankings[0]))
    for scores in rankings:
        order = np.argsort(-scores)
        ranks = np.empty_like(order)
        ranks[order] = np.arange(len(order))
        out += 1.0 / (k + ranks + 1)
    return out


def retrieve(doc_name: str, question: str, top_pages: int = 6, rerank_pool: int = 40) -> list[PageHit]:
    pages, chunks, bm25, emb = _index(doc_name)
    query = expand_query(question)

    lexical = bm25.scores(tokenize(query))
    dense = emb @ _dense().encode([question], normalize_embeddings=True)[0]
    fused = _rrf(lexical, dense)

    pool = np.argsort(-fused)[:rerank_pool]
    ce = _reranker().predict([(question, chunks[i].text) for i in pool], batch_size=32)
    # Sigmoid keeps cross-encoder scores in (0,1) so boosts are comparable.
    ce = 1 / (1 + np.exp(-np.asarray(ce)))

    best: dict[int, tuple[float, str]] = {}
    for i, s in zip(pool, ce):
        s = float(s) + 2.0 * float(fused[i])  # small tie-break from first stage
        pg = chunks[i].page
        if pg not in best or s > best[pg][0]:
            best[pg] = (s, chunks[i].text)

    # Statement pages get pulled in even if the retrievers missed them: when a
    # question says "based on the cash flow statement", that page is the answer.
    stmts = wanted_statements(question)
    hits: dict[int, PageHit] = {
        pg: PageHit(pg, s, passage, pages[pg]["text"], ["retrieved"]) for pg, (s, passage) in best.items()
    }
    for name, weight in stmts.items():
        for pg in statement_pages(doc_name, name):
            p = pages[pg]
            h = hits.setdefault(pg, PageHit(pg, 0.0, p["text"][:1500], p["text"], []))
            h.score += weight
            h.reasons.append(f"statement:{name}")

    ranked = sorted(hits.values(), key=lambda h: -h.score)
    return ranked[:top_pages]
