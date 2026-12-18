from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "financebench_open_source.jsonl"


def load_questions(ids: str | None = None, path: Path = QUESTIONS) -> list[dict]:
    """Load questions; `ids` is a comma-separated list of financebench_ids (or a
    path to a file with one id per line) to restrict to a subset."""
    qs = [json.loads(line) for line in open(path)]
    if ids:
        p = Path(ids)
        wanted = set(p.read_text().split()) if p.exists() else set(ids.split(","))
        qs = [q for q in qs if q["financebench_id"] in wanted]
    return qs
