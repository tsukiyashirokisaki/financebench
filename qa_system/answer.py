"""Answer generation + automatic provenance verification.

The model (a local Ollama model or Claude, see llm.py) sees the retrieved
pages (full page text, tagged with page ids) and must return JSON: the
numbers it needs (each with page and source row), a formula over them, an
answer, and verbatim quotes. Arithmetic is done here in Python, not by the
model. Every quote is then checked against the page
text, so a provenance entry is only marked verified when the passage really
is on that page.

If the model reports that the pages do not contain what it needs, it gives a
follow-up search query; we retrieve again with it and ask once more.
"""
from __future__ import annotations

import ast
import json
import operator
import re
from dataclasses import asdict, dataclass, field

from .llm import LLM
from .parse import load_pages
from .retrieve import PageHit, retrieve

SYSTEM = """You are a meticulous financial analyst answering questions about a single \
SEC filing or earnings report. You are given pages retrieved from that document, \
each wrapped in <page id="N"> tags (N is the 0-indexed PDF page).

Rules:
- Use only the provided pages. Do not use outside knowledge of the company's figures.
- Read tables carefully: confirm the row label, the column (fiscal year / period) and the \
units (thousands vs millions) before using a number.
- Use the metric definition given in the question if there is one; otherwise the standard one \
(e.g. a margin divides by revenue / net sales; capex is purchases of property, plant and equipment).
- If the question asks whether a metric is meaningful for this company, judge that and say so.
- Do NOT do arithmetic yourself. When numbers must be combined, list each number in `inputs` \
(a short snake_case name, the value exactly as printed, the page id, and the table row or \
sentence it comes from) and write `formula`: a Python arithmetic expression over those names. \
For a percentage multiply by 100 in the formula. The system computes it and puts the result \
where you write {result} in `answer`. For several results, separate the expressions with \
commas and write {result_0}, {result_1}, ... in `answer`.
  Example: inputs capex_2018=1577 and revenue_2018=32765, formula "capex_2018 / revenue_2018 * 100", \
decimals 1, answer "Capex was {result}% of revenue in FY2018."
- If no calculation is needed, leave `inputs` empty and `formula` "".
- `evidence`: short verbatim quotes (one table row or sentence each) copied exactly from the \
pages, with their page id, supporting the answer.
- If the pages do not contain what you need, set `insufficient_context` to true, give your \
best partial answer, and write a `follow_up_query` naming the specific line item, note or \
section to search for."""

SCHEMA = {
    "type": "object",
    "properties": {
        # Reasoning first: schema order is generation order, so the model plans before answering.
        "reasoning": {"type": "string", "description": "Brief: which table/rows/columns answer this."},
        "inputs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "value": {"type": "number"},
                    "page": {"type": "integer"},
                    "quote": {"type": "string"},
                },
                "required": ["name", "value", "page", "quote"],
                "additionalProperties": False,
            },
        },
        "formula": {"type": "string"},
        "decimals": {"type": "integer"},
        "answer": {"type": "string", "description": "Concise answer with units; {result} marks the computed number."},
        "evidence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "page": {"type": "integer"},
                    "quote": {"type": "string"},
                },
                "required": ["page", "quote"],
                "additionalProperties": False,
            },
        },
        "insufficient_context": {"type": "boolean"},
        "follow_up_query": {"type": "string"},
    },
    "required": ["reasoning", "inputs", "formula", "decimals", "answer", "evidence",
                 "insufficient_context", "follow_up_query"],
    "additionalProperties": False,
}

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expr: str, names: dict[str, float]) -> list[float]:
    """Evaluate + - * / ** and parentheses over numbers and the given names only.
    A comma-separated expression yields several results."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name) and n.id in names:
            return names[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError(f"unsupported expression: {ast.dump(n)[:80]}")
    tree = ast.parse(expr, mode="eval").body
    parts = tree.elts if isinstance(tree, (ast.Tuple, ast.List)) else [tree]
    return [float(ev(p)) for p in parts]


def compose_answer(out: dict) -> tuple[str, str]:
    """Run the model's formula; return (final answer, calculation trace)."""
    formula = out.get("formula", "").strip()
    if not formula:
        return out["answer"].replace("{result}", "?"), ""
    names = {i["name"]: float(i["value"]) for i in out["inputs"]}
    trace = ", ".join(f"{i['name']}={i['value']:,g} (p{i['page']})" for i in out["inputs"])
    try:
        values = safe_eval(formula, names)
    except Exception as e:
        return re.sub(r"\{result(_\d+)?\}", "?", out["answer"]), f"{trace}; formula {formula!r} failed: {e}"
    d = max(0, min(int(out.get("decimals", 2)), 6))
    shown = [f"{v:,.{d}f}" for v in values]
    trace = f"{formula} with {trace} = {', '.join(shown)}"
    ans = out["answer"].replace("{result}", shown[0])
    for i, v in enumerate(shown):  # several results: {result_0}, {result_1}, ...
        ans = ans.replace(f"{{result_{i}}}", v)
    if ans == out["answer"]:  # model wrote no placeholder
        text = out["answer"]
        if any(v in text for v in shown):  # its sentence already states the computed figure
            return text, trace
        # The sentence states a different number (the model did its own arithmetic).
        # The computed value is the answer; keep the sentence only as labelled context.
        ans = f"{', '.join(shown)} (computed from the cited inputs; model's note: \"{text}\")"
    return ans, trace


@dataclass
class Provenance:
    page: int  # 0-indexed, as in FinanceBench
    pdf_page: int  # 1-indexed, as shown in a PDF viewer
    quote: str
    verified: bool
    match: float


@dataclass
class Result:
    financebench_id: str
    doc_name: str
    question: str
    answer: str
    calculation: str
    provenance: list[Provenance]
    retrieved_pages: list[int]
    rounds: int
    insufficient_context: bool
    usage: dict = field(default_factory=dict)
    error: str | None = None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9.]", "", s.lower())


def verify_quote(quote: str, page_text: str) -> float:
    """1.0 if the quote is on the page (ignoring spacing/punctuation), else the
    share of the quote's tokens found on the page."""
    if not quote.strip():
        return 0.0
    if _norm(quote) in _norm(page_text):
        return 1.0
    toks = re.findall(r"[a-z]+|\d[\d,.]*", quote.lower())
    page = set(re.findall(r"[a-z]+|\d[\d,.]*", page_text.lower()))
    return sum(t in page for t in toks) / max(1, len(toks))


def _context(hits: list[PageHit]) -> str:
    ordered = sorted(hits, key=lambda h: h.page)  # document order reads better
    return "\n\n".join(f'<page id="{h.page}">\n{h.text}\n</page>' for h in ordered)


def _ask(llm: LLM, question: str, doc_name: str, hits: list[PageHit]) -> tuple[dict, dict]:
    content = (
        f"Document: {doc_name}\n\n{_context(hits)}\n\n"
        f"Question: {question}\n\nReturn the JSON object described in your instructions."
    )
    return llm(SYSTEM, content, SCHEMA)


def answer_question(q: dict, llm: LLM, top_pages: int = 10, max_rounds: int = 2) -> Result:
    doc, question = q["doc_name"], q["question"]
    pages = load_pages(doc)
    hits = retrieve(doc, question, top_pages=top_pages)
    usage = {"input_tokens": 0, "output_tokens": 0}
    out: dict = {}
    rounds = 0
    try:
        for rounds in range(1, max_rounds + 1):
            out, u = _ask(llm, question, doc, hits)
            for k in usage:
                usage[k] += u[k]
            if not out["insufficient_context"] or not out["follow_up_query"].strip():
                break
            # Second round: keep what we had, add pages found by the model's query.
            seen = {h.page for h in hits}
            extra = [h for h in retrieve(doc, out["follow_up_query"], top_pages=top_pages) if h.page not in seen]
            if not extra:
                break
            hits = hits + extra[:6]
    except Exception as e:  # keep going on other questions; report the failure
        return Result(q["financebench_id"], doc, question, "", "", [], [h.page for h in hits], rounds,
                      True, usage, error=f"{type(e).__name__}: {e}")

    answer, calc = compose_answer(out)
    prov = []
    evidence = [{"page": i["page"], "quote": i["quote"]} for i in out["inputs"]] + out["evidence"]
    seen_q = set()
    evidence = [e for e in evidence if not (e["quote"] in seen_q or seen_q.add(e["quote"]))]
    for ev in evidence:
        pg = ev["page"]
        score = verify_quote(ev["quote"], pages[pg]["text"]) if 0 <= pg < len(pages) else 0.0
        if score < 0.9:  # model mislabeled the page? look for the quote elsewhere
            # Retrieved pages first, so ties go to a page the model actually saw.
            order = [h.page for h in hits] + [i for i in range(len(pages)) if i not in {h.page for h in hits}]
            alt = max(order, key=lambda i: verify_quote(ev["quote"], pages[i]["text"]))
            alt_score = verify_quote(ev["quote"], pages[alt]["text"])
            if alt_score > score:
                pg, score = alt, alt_score
        prov.append(Provenance(pg, pg + 1, ev["quote"], score >= 0.9, round(score, 2)))

    return Result(q["financebench_id"], doc, question, answer, calc, prov,
                  [h.page for h in hits], rounds, out["insufficient_context"], usage)


def to_json(r: Result) -> str:
    return json.dumps(asdict(r), ensure_ascii=False)
