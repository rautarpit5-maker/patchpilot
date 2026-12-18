"""Provider-agnostic LLM adapters (OpenAI-compatible, Anthropic, and deterministic Mock)."""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import httpx

from patchpilot.config import Settings


@dataclass
class LLMResponse:
    text: str
    tokens_in: int
    tokens_out: int
    model: str


class LLMProvider(ABC):
    provider_name: str
    model_name: str

    @abstractmethod
    def complete(self, messages: list[dict[str, str]], system: str) -> LLMResponse:
        """Send chat history and system prompt; return raw text and token counts."""


class OpenAICompatibleProvider(LLMProvider):
    """Works with OpenAI, OpenRouter, Groq, Gemini OpenAI endpoint, vLLM, and Ollama."""

    provider_name = "openai"

    def __init__(self, api_key: str, base_url: str, model: str, timeout_sec: int = 60) -> None:
        if not api_key and "localhost" not in base_url and "127.0.0.1" not in base_url:
            raise ValueError("OPENAI_API_KEY is required when using provider='openai'.")
        self.api_key = api_key or "not-needed"
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self.timeout_sec = timeout_sec

    def complete(self, messages: list[dict[str, str]], system: str) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "temperature": 0.1,
            "messages": [{"role": "system", "content": system}, *messages],
            "response_format": {"type": "json_object"},
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                with httpx.Client(timeout=self.timeout_sec) as client:
                    resp = client.post(url, headers=headers, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                text = data["choices"][0]["message"]["content"]
                usage = data.get("usage") or {}
                return LLMResponse(
                    text=text,
                    tokens_in=int(usage.get("prompt_tokens", 0)),
                    tokens_out=int(usage.get("completion_tokens", 0)),
                    model=data.get("model", self.model_name),
                )
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(f"OpenAI-compatible request failed: {last_err}")


class AnthropicProvider(LLMProvider):
    """Direct HTTP client for Anthropic Messages API."""

    provider_name = "anthropic"

    def __init__(self, api_key: str, model: str, timeout_sec: int = 60) -> None:
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is required when using provider='anthropic'.")
        self.api_key = api_key
        self.model_name = model
        self.timeout_sec = timeout_sec

    def complete(self, messages: list[dict[str, str]], system: str) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "max_tokens": 1600,
            "temperature": 0.1,
            "system": system,
            "messages": messages,
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                with httpx.Client(timeout=self.timeout_sec) as client:
                    resp = client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                blocks = data.get("content", [])
                text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                usage = data.get("usage") or {}
                return LLMResponse(
                    text=text,
                    tokens_in=int(usage.get("input_tokens", 0)),
                    tokens_out=int(usage.get("output_tokens", 0)),
                    model=data.get("model", self.model_name),
                )
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(f"Anthropic request failed: {last_err}")


# Deterministic scripted plans keyed by benchmark task_id so the entire
# agent -> sandbox -> test -> self-repair -> diff -> HITL -> eval pipeline
# runs end-to-end out of the box with zero external API calls.
_MOCK_PLANS: dict[str, list[dict[str, Any]]] = {
    "discount_bug": [
        {
            "thought": "List repository files to locate pricing implementation and tests.",
            "phase": "plan",
            "tool": "list_files",
            "args": {"subdir": "."},
        },
        {
            "thought": "Run the existing test suite to reproduce the discount calculation failure.",
            "phase": "explore",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Read src/pricing.py to inspect boundary conditions and rounding logic.",
            "phase": "explore",
            "tool": "read_file",
            "args": {"path": "src/pricing.py"},
        },
        {
            "thought": "Fix the tier threshold (>= instead of >) and clamp final discount rate to 1.0 with proper currency rounding.",
            "phase": "edit",
            "tool": "replace_in_file",
            "args": {
                "path": "src/pricing.py",
                "old": (
                    "def apply_discount(subtotal: float, quantity: int, promo_pct: float = 0.0) -> float:\n"
                    "    if subtotal < 0:\n"
                    "        raise ValueError(\"subtotal must be non-negative\")\n"
                    "    tier_discount = 0.0\n"
                    "    if quantity > 10:\n"
                    "        tier_discount = 0.15\n"
                    "    elif quantity > 5:\n"
                    "        tier_discount = 0.05\n"
                    "    total_pct = tier_discount + promo_pct\n"
                    "    return round(subtotal * (1 - total_pct), 2)"
                ),
                "new": (
                    "def apply_discount(subtotal: float, quantity: int, promo_pct: float = 0.0) -> float:\n"
                    "    if subtotal < 0:\n"
                    "        raise ValueError(\"subtotal must be non-negative\")\n"
                    "    if promo_pct < 0:\n"
                    "        raise ValueError(\"promo_pct must be non-negative\")\n"
                    "    tier_discount = 0.0\n"
                    "    if quantity >= 10:\n"
                    "        tier_discount = 0.15\n"
                    "    elif quantity >= 5:\n"
                    "        tier_discount = 0.05\n"
                    "    total_pct = min(tier_discount + promo_pct, 1.0)\n"
                    "    return round(subtotal * (1.0 - total_pct) + 1e-9, 2)"
                ),
            },
        },
        {
            "thought": "Re-run tests inside the sandbox to verify the pricing fix.",
            "phase": "verify",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Inspect unified diff to ensure the patch is minimal and clean.",
            "phase": "finalize",
            "tool": "get_diff",
            "args": {},
        },
        {
            "thought": "All tests pass and diff is minimal. Finish the run.",
            "phase": "finalize",
            "tool": "finish",
            "args": {
                "summary": "Fixed inclusive tier thresholds (>= 5 and >= 10), clamped stacked discount percentage at 100%, rejected negative promo rates, and stabilized rounding.",
                "tests_passed": True,
            },
        },
    ],
    "lru_cache_eviction": [
        {
            "thought": "Inspect project layout to find the LRU cache module.",
            "phase": "plan",
            "tool": "list_files",
            "args": {"subdir": "."},
        },
        {
            "thought": "Reproduce failing eviction behavior via unittest.",
            "phase": "explore",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Read src/cache.py to examine get/put recency tracking.",
            "phase": "explore",
            "tool": "read_file",
            "args": {"path": "src/cache.py"},
        },
        {
            "thought": "Move accessed keys to the MRU end in get() and handle zero/negative capacity safely.",
            "phase": "edit",
            "tool": "replace_in_file",
            "args": {
                "path": "src/cache.py",
                "old": (
                    "    def get(self, key):\n"
                    "        if key not in self._store:\n"
                    "            return None\n"
                    "        return self._store[key]\n\n"
                    "    def put(self, key, value) -> None:\n"
                    "        if key in self._store:\n"
                    "            self._store[key] = value\n"
                    "            return\n"
                    "        if len(self._store) >= self.capacity:\n"
                    "            self._store.popitem(last=True)\n"
                    "        self._store[key] = value"
                ),
                "new": (
                    "    def get(self, key):\n"
                    "        if key not in self._store:\n"
                    "            return None\n"
                    "        self._store.move_to_end(key)\n"
                    "        return self._store[key]\n\n"
                    "    def put(self, key, value) -> None:\n"
                    "        if self.capacity <= 0:\n"
                    "            return\n"
                    "        if key in self._store:\n"
                    "            self._store[key] = value\n"
                    "            self._store.move_to_end(key)\n"
                    "            return\n"
                    "        if len(self._store) >= self.capacity:\n"
                    "            self._store.popitem(last=False)\n"
                    "        self._store[key] = value"
                ),
            },
        },
        {
            "thought": "Verify eviction order with the sandbox test suite.",
            "phase": "verify",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Check final diff before concluding.",
            "phase": "finalize",
            "tool": "get_diff",
            "args": {},
        },
        {
            "thought": "Tests pass. Complete the task.",
            "phase": "finalize",
            "tool": "finish",
            "args": {
                "summary": "Called move_to_end(key) on get()/update, evicted the least-recently-used head item (last=False), and guarded non-positive capacity.",
                "tests_passed": True,
            },
        },
    ],
    "csv_parser_quotes": [
        {
            "thought": "List files in the repository.",
            "phase": "plan",
            "tool": "list_files",
            "args": {"subdir": "."},
        },
        {
            "thought": "Run tests to see how CSV parsing fails.",
            "phase": "explore",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Read src/parser.py to examine how lines and quotes are split.",
            "phase": "explore",
            "tool": "read_file",
            "args": {"path": "src/parser.py"},
        },
        {
            "thought": "First try replacing naive comma split with csv.reader, skipping blank lines.",
            "phase": "edit",
            "tool": "replace_in_file",
            "args": {
                "path": "src/parser.py",
                "old": (
                    "def parse_csv_rows(text: str) -> list[dict[str, str]]:\n"
                    "    lines = text.strip().splitlines()\n"
                    "    if not lines:\n"
                    "        return []\n"
                    "    headers = [h.strip() for h in lines[0].split(\",\")]\n"
                    "    rows: list[dict[str, str]] = []\n"
                    "    for line in lines[1:]:\n"
                    "        values = [v.strip() for v in line.split(\",\")]\n"
                    "        rows.append(dict(zip(headers, values)))\n"
                    "    return rows"
                ),
                "new": (
                    "import csv\n"
                    "import io\n\n\n"
                    "def parse_csv_rows(text: str) -> list[dict[str, str]]:\n"
                    "    if not text or not text.strip():\n"
                    "        return []\n"
                    "    reader = csv.reader(io.StringIO(text))\n"
                    "    parsed = [row for row in reader if any(cell.strip() for cell in row)]\n"
                    "    if not parsed:\n"
                    "        return []\n"
                    "    headers = [h.strip() for h in parsed[0]]\n"
                    "    rows: list[dict[str, str]] = []\n"
                    "    for values in parsed[1:]:\n"
                    "        padded = values + [\"\"] * (len(headers) - len(values))\n"
                    "        rows.append({h: padded[i].strip() for i, h in enumerate(headers)})\n"
                    "    return rows"
                ),
            },
        },
        {
            "thought": "Verify quoted commas, escaped quotes, and blank line handling with tests.",
            "phase": "verify",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Review final unified diff.",
            "phase": "finalize",
            "tool": "get_diff",
            "args": {},
        },
        {
            "thought": "All tests pass cleanly.",
            "phase": "finalize",
            "tool": "finish",
            "args": {
                "summary": "Replaced naive str.split(',') with stdlib csv.reader over StringIO, skipped empty rows, and stripped headers/values while preserving quoted commas and escaped quotes.",
                "tests_passed": True,
            },
        },
    ],
    "rate_limiter_window": [
        {
            "thought": "List files in the repository.",
            "phase": "plan",
            "tool": "list_files",
            "args": {"subdir": "."},
        },
        {
            "thought": "Run test suite to reproduce sliding-window expiration failure.",
            "phase": "explore",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Read src/limiter.py to check window boundary condition.",
            "phase": "explore",
            "tool": "read_file",
            "args": {"path": "src/limiter.py"},
        },
        {
            "thought": "Fix initial attempt: prune expired timestamps strictly older than or equal to now - window_sec.",
            "phase": "edit",
            "tool": "replace_in_file",
            "args": {
                "path": "src/limiter.py",
                "old": (
                    "        # Keep timestamps from the window\n"
                    "        while bucket and (now - bucket[0]) > self.window_sec:\n"
                    "            bucket.popleft()\n"
                    "        if len(bucket) > self.max_requests:\n"
                    "            return False"
                ),
                "new": (
                    "        # Evict timestamps at or outside the sliding window boundary\n"
                    "        while bucket and (now - bucket[0]) >= self.window_sec:\n"
                    "            bucket.popleft()\n"
                    "        if len(bucket) >= self.max_requests:\n"
                    "            return False"
                ),
            },
        },
        {
            "thought": "Run tests to confirm sliding window rate limiting now passes.",
            "phase": "verify",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Check unified diff.",
            "phase": "finalize",
            "tool": "get_diff",
            "args": {},
        },
        {
            "thought": "All tests pass; finish.",
            "phase": "finalize",
            "tool": "finish",
            "args": {
                "summary": "Fixed off-by-one window eviction (>= window_sec) and strict request cap check (>= max_requests) in SlidingWindowRateLimiter.",
                "tests_passed": True,
            },
        },
    ],
    "config_merge_deep": [
        {
            "thought": "List files in the repository.",
            "phase": "plan",
            "tool": "list_files",
            "args": {"subdir": "."},
        },
        {
            "thought": "Run tests to see the config merge bugs.",
            "phase": "explore",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Read src/config_merge.py.",
            "phase": "explore",
            "tool": "read_file",
            "args": {"path": "src/config_merge.py"},
        },
        {
            "thought": "Attempt first fix using copy.deepcopy and recursion (intentionally leaves falsy check to demonstrate verify+repair loop).",
            "phase": "edit",
            "tool": "replace_in_file",
            "args": {
                "path": "src/config_merge.py",
                "old": (
                    "def deep_merge(base: dict, override: dict) -> dict:\n"
                    "    result = base\n"
                    "    for key, value in override.items():\n"
                    "        if not value:\n"
                    "            continue\n"
                    "        if isinstance(value, dict) and isinstance(result.get(key), dict):\n"
                    "            result[key] = deep_merge(result[key], value)\n"
                    "        else:\n"
                    "            result[key] = value\n"
                    "    return result"
                ),
                "new": (
                    "import copy\n\n\n"
                    "def deep_merge(base: dict, override: dict) -> dict:\n"
                    "    result = copy.deepcopy(base)\n"
                    "    for key, value in override.items():\n"
                    "        if not value:\n"
                    "            continue\n"
                    "        if isinstance(value, dict) and isinstance(result.get(key), dict):\n"
                    "            result[key] = deep_merge(result[key], value)\n"
                    "        else:\n"
                    "            result[key] = copy.deepcopy(value)\n"
                    "    return result"
                ),
            },
        },
        {
            "thought": "Run tests to verify the first edit.",
            "phase": "verify",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Tests still fail because falsy overrides (0, False, '', []) are skipped by `if not value:`. Repair by only skipping None when appropriate or preserving all explicit keys.",
            "phase": "repair",
            "tool": "replace_in_file",
            "args": {
                "path": "src/config_merge.py",
                "old": (
                    "    for key, value in override.items():\n"
                    "        if not value:\n"
                    "            continue\n"
                    "        if isinstance(value, dict) and isinstance(result.get(key), dict):"
                ),
                "new": (
                    "    for key, value in override.items():\n"
                    "        if value is None:\n"
                    "            continue\n"
                    "        if isinstance(value, dict) and isinstance(result.get(key), dict):"
                ),
            },
        },
        {
            "thought": "Re-run tests after self-repair.",
            "phase": "verify",
            "tool": "run_tests",
            "args": {},
        },
        {
            "thought": "Inspect final unified diff.",
            "phase": "finalize",
            "tool": "get_diff",
            "args": {},
        },
        {
            "thought": "All tests pass after self-repair cycle. Complete the run.",
            "phase": "finalize",
            "tool": "finish",
            "args": {
                "summary": "Eliminated input mutation via copy.deepcopy and repaired falsy value handling (0, False, '', []) by skipping only None overrides.",
                "tests_passed": True,
            },
        },
    ],
}


class MockAgentProvider(LLMProvider):
    """Zero-cost deterministic agent driving real sandbox tool calls."""

    provider_name = "mock"
    model_name = "patchpilot-mock-v1"

    def __init__(self, task_id: str | None = None) -> None:
        self.task_id = task_id
        self._cursor = 0

    def _plan(self) -> list[dict[str, Any]]:
        if self.task_id and self.task_id in _MOCK_PLANS:
            return _MOCK_PLANS[self.task_id]
        # Generic exploratory trace for custom repos when running without an API key
        return [
            {
                "thought": "List files in the target repository to map the codebase.",
                "phase": "plan",
                "tool": "list_files",
                "args": {"subdir": "."},
            },
            {
                "thought": "Run test suite to capture baseline status.",
                "phase": "explore",
                "tool": "run_tests",
                "args": {},
            },
            {
                "thought": "Mock provider cannot invent patches for arbitrary repos; configure OPENAI_API_KEY or ANTHROPIC_API_KEY for live reasoning.",
                "phase": "finalize",
                "tool": "finish",
                "args": {
                    "summary": "Baseline inspection completed in mock mode. Set OPENAI_API_KEY or ANTHROPIC_API_KEY to enable autonomous patch generation for custom repositories.",
                    "tests_passed": False,
                },
            },
        ]

    def complete(self, messages: list[dict[str, str]], system: str) -> LLMResponse:
        plan = self._plan()
        idx = min(self._cursor, len(plan) - 1)
        self._cursor += 1
        action = plan[idx]
        text = json.dumps(action)
        tokens_in = max(80, sum(len(m.get("content", "")) for m in messages) // 4 + len(system) // 4)
        tokens_out = max(25, len(text) // 4)
        time.sleep(0.08)  # tiny delay so SSE live timeline animates smoothly
        return LLMResponse(text=text, tokens_in=tokens_in, tokens_out=tokens_out, model=self.model_name)


def create_provider(settings: Settings, provider_name: str | None = None, task_id: str | None = None) -> LLMProvider:
    chosen = (provider_name or settings.provider or "mock").strip().lower()
    if chosen == "mock":
        return MockAgentProvider(task_id=task_id)
    if chosen == "openai":
        return OpenAICompatibleProvider(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            model=settings.openai_model,
        )
    if chosen == "anthropic":
        return AnthropicProvider(
            api_key=settings.anthropic_api_key,
            model=settings.anthropic_model,
        )
    raise ValueError(f"Unknown provider: {chosen!r} (expected 'mock', 'openai', or 'anthropic').")
