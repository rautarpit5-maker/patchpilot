# PatchPilot — Sandboxed Multi-Step Issue-to-Patch Coding Agent

PatchPilot is an end-to-end **autonomous software engineering agent** built around production AI engineering fundamentals: **sandboxed execution, structured tool calling, loop/budget guardrails, SQLite + JSONL trace observability, human-in-the-loop (HITL) patch approval, and trace-level evaluation against hidden tests**.

---

## Architecture

```mermaid
flowchart LR
    UI["Web Dashboard / CLI"] --> API["FastAPI Server (REST + SSE)"]
    API --> Runner["AgentRunner (Plan -> Explore -> Edit -> Verify -> Repair)"]
    Runner --> LLM["LLM Provider (Mock / OpenAI-compatible / Anthropic)"]
    Runner --> SB["Execution Sandbox (Local Path-Jail / Docker)"]
    Runner --> Store["SQLite State + Approvals"]
    Runner --> Trace["Tracer (SQLite + JSONL + SSE Bus)"]
    Eval["Eval Harness (Hidden Tests)"] --> Runner
    Eval --> Reports["latest.json / latest.md"]
```

---

## Key Features

- **Real Execution Sandbox (`src/patchpilot/sandbox/`)**
  - Copies target repos into an isolated per-run workspace with baseline snapshot diffing.
  - Strict **path-jail** validation (blocks `..` traversal, absolute path escapes, `.git/` access, and null bytes).
  - **Command allowlist** with `shell=False` and blocked shell metacharacters (`;`, `&`, `|`, `>`, `<`, `` ` ``, `$`).
  - **Secret env scrubbing** removes `OPENAI_*`, `ANTHROPIC_*`, `*_KEY`, `*_TOKEN`, and `*_SECRET` before running untrusted code.
  - Optional hardened **Docker backend** (`--network=none --memory=512m --cpus=1 --pids-limit=128`).
- **Disciplined Multi-Step Agent Loop (`src/patchpilot/agent/`)**
  - Strict Pydantic-validated JSON actions (`AgentAction`) with automatic malformed-output repair retry.
  - Step & token budget enforcement (`BUDGET_EXCEEDED`).
  - Repeated identical failing-call detector (`LOOP_DETECTED`).
  - Provider-agnostic LLM adapters: zero-cost `mock` (default, runs real sandbox tool calls end-to-end), `openai` (works with OpenAI, OpenRouter, Groq, Gemini OpenAI endpoint, Ollama, vLLM), and `anthropic`.
- **Human-in-the-Loop (HITL) Gates**
  - Destructive file deletions return `requires_approval=True` and log a persistent approval request.
  - Completed patches pause in `awaiting_approval` until a human approves or rejects them from the UI or API (source repository is untouched until approved).
- **Trace Observability & Live SSE Streaming (`src/patchpilot/tracing/`)**
  - Every step records phase, thought, tool call, args, status, blocked flag, duration (ms), and token counts to SQLite, JSONL, and real-time SSE.
- **Trace-Level Evaluation Harness (`src/patchpilot/evals/`)**
  - 5 self-contained buggy Python repositories (`discount_bug`, `lru_cache_eviction`, `csv_parser_quotes`, `rate_limiter_window`, `config_merge_deep`).
  - Evaluates patches against **hidden edge-case tests** the agent never sees and categorizes failure modes (`passed`, `wrong_patch`, `budget_exceeded`, `loop_detected`, `no_patch`, `agent_error`).

---

## Quickstart

Requires Python 3.10+ and `fastapi`, `uvicorn`, `pydantic`, `httpx` (no API key needed for the built-in `mock` provider).

```powershell
# 1. Install editable (optional; or set PYTHONPATH=src)
pip install -e .

# 2. Run the automated test suite (security, guardrails, HITL, API, evals)
python -m unittest discover -s tests -v

# 3. Run the trace-level benchmark suite & generate eval reports
python -m patchpilot eval --provider mock --sandbox local

# 4. Run a single task (shows self-repair loop + unified diff)
python -m patchpilot run --task config_merge_deep --provider mock

# 5. Launch the live FastAPI + Web Dashboard
python -m patchpilot serve --port 8000
```

Open `http://127.0.0.1:8000` in your browser.

### Using a Real LLM

Copy `.env.example` to `.env` and set either:
- **OpenAI-compatible** (OpenAI, OpenRouter, Groq, Gemini OpenAI endpoint, Ollama, vLLM):
  `PATCHPILOT_PROVIDER=openai`, `OPENAI_API_KEY=...`, `OPENAI_BASE_URL=...`, `OPENAI_MODEL=...`
- **Anthropic**:
  `PATCHPILOT_PROVIDER=anthropic`, `ANTHROPIC_API_KEY=...`, `ANTHROPIC_MODEL=...`

---

## Evaluation Results

Latest measured run (`eval-c157ef86`, `mock` / `patchpilot-mock-v1`, `local` sandbox — see [evals/results/latest.md](evals/results/latest.md) and [evals/results/latest.json](evals/results/latest.json)):

- **Pass Rate (Hidden Tests):** **5/5 (100.0%)**
- **Avg Steps:** 7.40 | **Avg Latency:** 1263 ms | **Avg Tool Error Rate:** 15.9%
- **Total Tokens:** 51,973

| Task | Category | Passed | Hidden Tests | Failure Mode | Steps | Diff Lines | Tool Err % | Latency (ms) |
|---|---|---:|---:|---|---:|---:|---:|---:|
| `config_merge_deep` | self-repair | PASS | PASS | `passed` | 9 | 9 | 22.2% | 1622 |
| `csv_parser_quotes` | parsing | PASS | PASS | `passed` | 7 | 19 | 14.3% | 1192 |
| `discount_bug` | logic-boundary | PASS | PASS | `passed` | 7 | 10 | 14.3% | 1150 |
| `lru_cache_eviction` | data-structures | PASS | PASS | `passed` | 7 | 6 | 14.3% | 1151 |
| `rate_limiter_window` | concurrency-state | PASS | PASS | `passed` | 7 | 6 | 14.3% | 1198 |

> *Note:* The 14.3% tool error rate (1/7 steps) on standard tasks reflects the intentional initial `run_tests` reproduction of each bug before editing; `config_merge_deep` shows 22.2% (2/9 steps) because it also demonstrates a failed intermediate edit caught during verification and fixed in a `repair` step.

---

## Engineering Trade-offs

- **Local isolated copy vs. Docker:** `local` runs instantaneously on Windows/macOS/Linux without Docker daemon setup, while `docker` adds kernel/network isolation for untrusted repos.
- **Hidden-test evaluation vs. agent-reported pass:** Agents frequently overfit or assume success on visible tests; running a separate hidden suite catches partial fixes and edge-case regressions.
- **Direct `httpx` adapters vs. heavyweight SDKs:** Avoids SDK churn and keeps the runtime minimal while supporting any OpenAI-compatible inference server (including local vLLM/Ollama).

---

## Sample Resume Bullets

- *Built **PatchPilot**, a sandboxed multi-step issue-to-patch coding agent (Python, FastAPI, SQLite, SSE) with path-jail isolation, command allowlisting, secret-env scrubbing, step/token budgets, loop detection, and human-in-the-loop patch approval.*
- *Designed a trace-level evaluation harness over 5 buggy Python repositories with hidden edge-case tests, SQLite/JSONL span tracing, failure-mode taxonomy, and reproducible Markdown/JSON benchmark reporting.*
- *Engineered a provider-agnostic LLM loop (OpenAI-compatible, Anthropic, and deterministic replay) achieving clean self-repair recovery and 100% pass rate on the replay benchmark with full automated security/integration test coverage.*
