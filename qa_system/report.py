"""Turn outputs/answers.jsonl into a readable Markdown table of answers with
provenance, plus summary metrics.

Usage: python -m qa_system.report [--in outputs/answers.jsonl] [--out outputs/answers.md]
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _cell(s: str, limit: int | None = 400) -> str:
    s = " ".join(str(s).split())
    if limit is not None and len(s) > limit:
        s = s[: limit - 1] + "…"
    return s.replace("|", "\\|")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default=str(ROOT / "outputs" / "answers.jsonl"))
    ap.add_argument("--out", default=str(ROOT / "outputs" / "answers.md"))
    args = ap.parse_args()

    recs = [json.loads(l) for l in open(args.inp) if l.strip()]
    # Claude's audit of the LLM judge's labels (outputs/audit_overrides.json), if present.
    ov_path = Path(args.inp).parent / "audit_overrides.json"
    overrides = json.loads(ov_path.read_text()) if ov_path.exists() else {}
    for r in recs:
        judge_label = r.get("grade", {}).get("label")
        r["audited"] = overrides.get(r["financebench_id"], {}).get("label", judge_label)
    recs.sort(key=lambda r: r["financebench_id"])
    n = len(recs)

    grades = Counter(r.get("grade", {}).get("label") for r in recs if r.get("grade"))
    cited_gold = sum(any(p["page"] in r["gold_pages"] for p in r["provenance"]) for r in recs)
    prov = [p for r in recs for p in r["provenance"]]
    verified = sum(p["verified"] for p in prov)
    errors = sum(bool(r.get("error")) for r in recs)
    tokens_in = sum(r["usage"].get("input_tokens", 0) for r in recs)
    tokens_out = sum(r["usage"].get("output_tokens", 0) for r in recs)

    lines = ["# FinanceBench QA results", ""]
    lines.append(f"- Questions: {n} (errors: {errors})")
    if grades:
        graded = sum(grades.values())
        lines.append(
            f"- Graded vs gold: {grades['CORRECT']}/{graded} correct "
            f"({grades['CORRECT']/graded:.1%}), {grades['INCORRECT']} incorrect, {grades['REFUSED']} refused"
        )
    audited = Counter(r["audited"] for r in recs if r.get("audited"))
    if overrides:
        lines.append(
            f"- After Claude audit of the judge ({len(overrides)} labels changed): "
            f"{audited['CORRECT']}/{n} correct ({audited['CORRECT']/n:.1%})"
        )
    lines.append(f"- Answers citing a gold evidence page: {cited_gold}/{n} ({cited_gold/max(1,n):.1%})")
    lines.append(f"- Evidence quotes verified verbatim on the cited page: {verified}/{len(prov)}")
    lines.append(f"- Tokens: {tokens_in:,} in / {tokens_out:,} out")
    lines += ["", "Page numbers: `p` is 0-indexed (FinanceBench convention); the PDF-viewer page is p+1.", ""]
    lines.append("| ID | Document | Question | Answer | Provenance | Gold | Judge | Audited |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in recs:
        prov_s = "<br>".join(
            f"p{p['page']} (PDF {p['pdf_page']}){'' if p['verified'] else ' ⚠unverified'}: “{_cell(p['quote'], None)}”"
            for p in r["provenance"]
        ) or "—"
        answer = r.get("error") or r["answer"]
        if r.get("calculation"):
            answer += f"<br>*Calc:* {_cell(r['calculation'], None)}"
        lines.append(
            f"| {r['financebench_id'].replace('financebench_id_', '')} | {r['doc_name']} | {_cell(r['question'], 250)} "
            f"| {_cell(answer, None)} | {prov_s} | {_cell(r['gold_answer'], 200)} (p{', '.join(map(str, r['gold_pages']))}) "
            f"| {r.get('grade', {}).get('label', '')} | {r.get('audited') or ''} |"
        )
    Path(args.out).write_text("\n".join(lines) + "\n")
    print("\n".join(lines[:9]))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
