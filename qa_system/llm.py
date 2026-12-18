"""LLM backends. Each backend is a callable:

    llm(system: str, user: str, schema: dict) -> (parsed_json: dict, usage: dict)

so retrieval, prompting and provenance checks are identical whichever model
answers.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Callable

LLM = Callable[[str, str, dict], "tuple[dict, dict]"]


def ollama_backend(model: str = "gemma4:e4b", host: str = "http://localhost:11434",
                   num_ctx: int = 32768, think: bool = False, timeout: int = 900) -> LLM:
    """Local model through Ollama's /api/chat with schema-constrained JSON."""

    def call(system: str, user: str, schema: dict):
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "format": schema,
            "stream": False,
            "think": think,
            # Deterministic decoding; num_ctx must fit ~10 filing pages (default is far smaller).
            "options": {"temperature": 0, "num_ctx": num_ctx, "num_predict": 4096},
        }
        req = urllib.request.Request(f"{host}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read())
        if resp.get("done_reason") == "length":
            raise RuntimeError("response hit num_predict")
        usage = {"input_tokens": resp.get("prompt_eval_count", 0), "output_tokens": resp.get("eval_count", 0)}
        if usage["input_tokens"] >= num_ctx:
            raise RuntimeError(f"prompt ({usage['input_tokens']} tokens) filled num_ctx={num_ctx}; it was truncated")
        return json.loads(resp["message"]["content"]), usage

    return call


def claude_backend(model: str = "claude-opus-5-5", effort: str = "high") -> LLM:
    import anthropic

    client = anthropic.Anthropic()

    def call(system: str, user: str, schema: dict):
        with client.beta.messages.stream(
            model=model,
            max_tokens=32000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # re-run on a fallback model if a safety classifier declines
        ) as stream:
            msg = stream.get_final_message()
        if msg.stop_reason == "refusal":
            raise RuntimeError("model declined the request")
        if msg.stop_reason == "max_tokens":
            raise RuntimeError("response hit max_tokens")
        text = "".join(b.text for b in msg.content if b.type == "text")
        return json.loads(text), {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}

    return call


def make_backend(name: str, model: str | None = None, **kw) -> LLM:
    if name == "ollama":
        return ollama_backend(model or "gemma4:e4b", **kw)
    if name == "claude":
        return claude_backend(model or "claude-opus-5-5")
    raise ValueError(f"unknown backend {name!r}")
