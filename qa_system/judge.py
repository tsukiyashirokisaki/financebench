"""Optional grading: compare a system answer to the FinanceBench gold answer.

Numbers are compared with tolerance for rounding and units; for open-ended
questions the judge checks whether the system answer reaches the same
conclusion as the gold answer.
"""
from __future__ import annotations

from .llm import LLM

PROMPT = """Grade a financial QA answer against the gold answer.

Question: {question}
Gold answer: {gold}
System answer: {answer}

Label CORRECT if the system answer states the same figure (allow rounding differences \
and equivalent units, e.g. $1,577 million = $1.577 billion) or reaches the same conclusion \
with no contradicting claims. Label INCORRECT if it gives a different figure or conclusion, \
or REFUSED if it declines or says it cannot find the information."""

SCHEMA = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "enum": ["CORRECT", "INCORRECT", "REFUSED"]},
        "reason": {"type": "string"},
    },
    "required": ["label", "reason"],
    "additionalProperties": False,
}


def judge(llm: LLM, question: str, gold: str, answer: str) -> dict:
    try:
        out, _ = llm("You grade answers to financial questions.",
                     PROMPT.format(question=question, gold=gold, answer=answer), SCHEMA)
        return out
    except Exception as e:
        return {"label": "ERROR", "reason": f"{type(e).__name__}: {e}"}
