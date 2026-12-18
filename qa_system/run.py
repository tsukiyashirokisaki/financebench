"""Run the QA system over FinanceBench questions.

Examples:
  python -m qa_system.run                                  # all 150 questions, local gemma4:e4b
  python -m qa_system.run --backend claude                 # same pipeline with Claude
  python -m qa_system.run --ids financebench_id_03029,financebench_id_04672
  python -m qa_system.run --ids my_subset.txt --judge      # subset + grade vs gold

Results are appended to outputs/answers.jsonl; questions already answered
there are skipped, so an interrupted run resumes where it stopped.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .answer import answer_question, to_json
from .data import load_questions
from .judge import judge
from .llm import make_backend
from .retrieve import _index, retrieve

ROOT = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", help="comma-separated financebench_ids or a file with one per line")
    ap.add_argument("--out", default=str(ROOT / "outputs" / "answers.jsonl"))
    ap.add_argument("--top-pages", type=int, default=10)
    ap.add_argument("--workers", type=int, default=None, help="default: 1 for ollama, 4 for claude")
    ap.add_argument("--judge", action="store_true", help="grade answers against the gold answers")
    ap.add_argument("--backend", default="ollama", choices=["ollama", "claude"])
    ap.add_argument("--model", default=None, help="e.g. gemma4:e4b (ollama) or claude-opus-5-5")
    ap.add_argument("--think", action="store_true", help="ollama: let the model think before answering")
    args = ap.parse_args()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        done = {json.loads(l)["financebench_id"] for l in out.open() if l.strip()}
    qs = [q for q in load_questions(args.ids) if q["financebench_id"] not in done]
    print(f"{len(qs)} questions to answer ({len(done)} already in {out})")

    # Build indexes and load models on the main thread; the embedding/cross-
    # encoder models are not safe to initialise concurrently.
    for q in qs:
        _index(q["doc_name"])
        retrieve(q["doc_name"], q["question"], top_pages=args.top_pages)

    kw = {"think": args.think} if args.backend == "ollama" else {}
    llm = make_backend(args.backend, args.model, **kw)
    gold = {q["financebench_id"]: q["answer"] for q in qs}

    def work(q):
        r = answer_question(q, llm, top_pages=args.top_pages)
        rec = json.loads(to_json(r))
        rec["gold_answer"] = gold[q["financebench_id"]]
        rec["gold_pages"] = sorted({e["evidence_page_num"] for e in q["evidence"]})
        if args.judge and not r.error:
            rec["grade"] = judge(llm, q["question"], rec["gold_answer"], r.answer)
        return rec

    workers = args.workers or (1 if args.backend == "ollama" else 4)
    with ThreadPoolExecutor(workers) as pool, out.open("a") as f:
        futures = [pool.submit(work, q) for q in qs]
        for i, fut in enumerate(as_completed(futures), 1):
            rec = fut.result()
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            status = rec.get("error") or rec.get("grade", {}).get("label", "") or "ok"
            print(f"[{i}/{len(qs)}] {rec['financebench_id']}: {status}")


if __name__ == "__main__":
    main()
