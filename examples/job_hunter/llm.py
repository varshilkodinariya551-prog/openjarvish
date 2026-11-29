"""Thin LLM wrapper: OpenJarvis SDK if available, else Ollama's HTTP API.

Everything stays local by default: your resume never leaves the machine.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

import httpx

_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)


def strip_thinking(text: str) -> str:
    """Remove <think>...</think> blocks that reasoning models (qwen3) emit."""
    return _THINK_RE.sub("", text or "").strip()


def extract_json(text: str) -> Optional[dict]:
    """Pull the first JSON object out of a model reply."""
    text = strip_thinking(text)
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = [fenced.group(1)] if fenced else []
    start = text.find("{")
    if start != -1:
        depth = 0
        for i, ch in enumerate(text[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start:i + 1])
                    break
    for c in candidates:
        try:
            val = json.loads(c)
            if isinstance(val, dict):
                return val
        except json.JSONDecodeError:
            continue
    return None


class LLM:
    def __init__(self, cfg: dict) -> None:
        self.model = cfg.get("model", "qwen3:8b")
        self.engine = cfg.get("engine", "ollama")
        self.ollama_url = cfg.get("ollama_url", "http://localhost:11434").rstrip("/")
        self._jarvis: Any = None
        if cfg.get("use_jarvis_sdk", True):
            try:
                from openjarvis import Jarvis

                self._jarvis = Jarvis(model=self.model, engine_key=self.engine)
            except Exception:
                self._jarvis = None

    def complete(self, prompt: str, *, max_tokens: int = 900,
                 temperature: float = 0.2) -> str:
        if self._jarvis is not None:
            try:
                out = self._jarvis.ask(
                    prompt, temperature=temperature, max_tokens=max_tokens,
                    context=False,
                )
                return strip_thinking(out)
            except Exception:
                self._jarvis = None  # fall back to direct Ollama for the rest
        r = httpx.post(
            f"{self.ollama_url}/api/chat",
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": temperature, "num_predict": max_tokens},
            },
            timeout=600,
        )
        r.raise_for_status()
        return strip_thinking(r.json()["message"]["content"])

    def complete_json(self, prompt: str, **kw) -> dict:
        reply = self.complete(prompt, **kw)
        data = extract_json(reply)
        if data is None:  # one retry with a sterner instruction
            reply = self.complete(
                prompt + "\n\nReply with ONLY a single JSON object. No prose.",
                **kw,
            )
            data = extract_json(reply)
        if data is None:
            raise ValueError(f"model did not return JSON: {reply[:200]!r}")
        return data

    def ping(self) -> str:
        """Quick reachability check for `check`."""
        return self.complete("Reply with the single word: ok", max_tokens=20)

    def close(self) -> None:
        if self._jarvis is not None:
            try:
                self._jarvis.close()
            except Exception:
                pass
