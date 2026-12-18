"""Measure retrieval: is a gold evidence page among the top-k retrieved pages?

Usage: python -m qa_system.eval_retrieval [--k 15] [--ids id1,id2] [--out outputs/retrieval_eval.jsonl]
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict

from .data import load_questions
from .retrieve import retrieve


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=6)
    ap.add_argument("--ids", default=None)
    ap.add_argument("--out", default=None, help="optional jsonl with per-question ranks")
    args = ap.parse_args()

    qs = load_questions(args.ids)
    hits_at = defaultdict(int)
    by_type = defaultdict(lambda: [0, 0])
    rows = []
    for q in qs:
        gold = {e["evidence_page_num"] for e in q["evidence"] if e["doc_name"] == q["doc_name"]}
        ranked = [h.page for h in retrieve(q["doc_name"], q["question"], top_pages=args.k)]
        first = next((r for r, p in enumerate(ranked, 1) if p in gold), None)
        for k in sorted({k for k in (1, 3, 6, 10) if k < args.k} | {args.k}):
            hits_at[k] += first is not None and first <= k
        by_type[q["question_type"]][0] += first is not None
        by_type[q["question_type"]][1] += 1
        rows.append({"id": q["financebench_id"], "gold": sorted(gold), "retrieved": ranked, "rank": first})

    n = len(qs)
    for k in sorted(hits_at):
        print(f"page recall@{k}: {hits_at[k]}/{n} = {hits_at[k]/n:.1%}")
    for t, (h, tot) in sorted(by_type.items()):
        print(f"  {t:20s} recall@{args.k}: {h}/{tot}")
    if args.out:
        with open(args.out, "w") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
