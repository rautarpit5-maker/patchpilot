"""Trace-level evaluation harness with hidden test verification and failure taxonomy."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from patchpilot.agent import AgentRunner
from patchpilot.config import Settings
from patchpilot.schemas import EvalReport, EvalTaskResult, FailureMode
from patchpilot.storage import SQLiteStore
from patchpilot.tracing import Tracer


@dataclass
class BenchmarkTask:
    id: str
    title: str
    category: str
    difficulty: str
    issue: str
    repo_dir: Path
    hidden_tests_dir: Path


def discover_benchmarks(benchmarks_dir: Path) -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    if not benchmarks_dir.is_dir():
        return tasks
    for child in sorted(benchmarks_dir.iterdir()):
        meta_file = child / "task.json"
        if not child.is_dir() or not meta_file.is_file():
            continue
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        tasks.append(
            BenchmarkTask(
                id=meta["id"],
                title=meta["title"],
                category=meta.get("category", "general"),
                difficulty=meta.get("difficulty", "medium"),
                issue=meta["issue"],
                repo_dir=child / "repo",
                hidden_tests_dir=child / "hidden_tests",
            )
        )
    return tasks


def _run_hidden_tests(sandbox_workspace: Path, hidden_tests_dir: Path, timeout_sec: int = 15) -> tuple[bool, str]:
    if not hidden_tests_dir.is_dir():
        return True, "No hidden tests defined."
    eval_copy = sandbox_workspace.parent / "hidden_eval"
    if eval_copy.exists():
        shutil.rmtree(eval_copy, ignore_errors=True)
    shutil.copytree(sandbox_workspace, eval_copy)
    dst_tests = eval_copy / "hidden_tests"
    if dst_tests.exists():
        shutil.rmtree(dst_tests, ignore_errors=True)
    shutil.copytree(hidden_tests_dir, dst_tests)

    env = {
        k: v
        for k, v in os.environ.items()
        if not any(p in k.upper() for p in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(eval_copy / "src"), str(eval_copy)])

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "hidden_tests", "-p", "test*.py", "-v"],
            cwd=str(eval_copy),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            shell=False,
        )
        out = "\n".join(p for p in (proc.stdout.strip(), proc.stderr.strip()) if p)
        return proc.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, f"Hidden tests timed out after {timeout_sec}s."
    finally:
        shutil.rmtree(eval_copy, ignore_errors=True)


def render_markdown_report(report: EvalReport) -> str:
    lines = [
        f"# PatchPilot Evaluation Report (`{report.eval_id}`)",
        "",
        f"- **Provider / Model:** `{report.provider}` / `{report.model}`",
        f"- **Sandbox Backend:** `{report.sandbox_backend}`",
        f"- **Pass Rate (Hidden Tests):** **{report.passed_tasks}/{report.total_tasks} ({report.pass_rate:.1f}%)**",
        f"- **Avg Steps:** {report.avg_steps:.2f} | **Avg Latency:** {report.avg_duration_ms:.0f} ms | **Avg Tool Error Rate:** {report.avg_tool_error_rate:.1f}%",
        f"- **Total Tokens:** {report.total_tokens}",
        "",
        "## Per-Task Results",
        "",
        "| Task | Category | Passed | Hidden Tests | Failure Mode | Steps | Diff Lines | Tool Err % | Latency (ms) |",
        "|---|---|---:|---:|---|---:|---:|---:|---:|",
    ]
    for r in report.results:
        lines.append(
            f"| `{r.task_id}` | {r.category} | {'PASS' if r.passed else 'FAIL'} | "
            f"{'PASS' if r.hidden_tests_passed else 'FAIL'} | `{r.failure_mode.value}` | "
            f"{r.steps_used} | {r.patch_lines_changed} | {r.tool_error_rate:.1f}% | {r.duration_ms} |"
        )
    lines.extend(["", "## Failure Breakdown", ""])
    for mode, count in sorted(report.failure_breakdown.items()):
        lines.append(f"- `{mode}`: {count}")
    return "\n".join(lines) + "\n"


def run_eval_suite(
    settings: Settings,
    store: SQLiteStore,
    tracer: Tracer | None = None,
    provider_name: str | None = None,
    sandbox_backend: str | None = None,
    max_steps: int | None = None,
    task_ids: list[str] | None = None,
) -> EvalReport:
    tasks = discover_benchmarks(settings.benchmarks_dir)
    if task_ids:
        wanted = set(task_ids)
        tasks = [t for t in tasks if t.id in wanted]
    if not tasks:
        raise ValueError(f"No benchmark tasks found in {settings.benchmarks_dir}")

    runner = AgentRunner(settings=settings, store=store, tracer=tracer)
    eval_id = f"eval-{uuid.uuid4().hex[:8]}"
    results: list[EvalTaskResult] = []
    failure_counts: Counter[str] = Counter()

    for task in tasks:
        run = runner.create_run_record(
            repo_path=task.repo_dir,
            issue=task.issue,
            task_id=task.id,
            provider_name=provider_name,
            sandbox_backend=sandbox_backend,
            max_steps=max_steps,
            hitl_enabled=False,
        )
        run, sandbox = runner.execute_run(run, cleanup_on_finish=False)
        try:
            hidden_ok, hidden_out = _run_hidden_tests(
                sandbox.workspace,
                task.hidden_tests_dir,
                timeout_sec=settings.cmd_timeout_sec,
            )
            spans = store.list_spans(run.run_id)
            total_spans = len(spans)
            errored_spans = sum(1 for s in spans if not s.ok)
            sandbox_blocks = sum(1 for s in spans if s.blocked)
            tool_err_rate = round((errored_spans / total_spans * 100.0) if total_spans else 0.0, 1)

            if run.failure_mode in {
                FailureMode.BUDGET_EXCEEDED,
                FailureMode.LOOP_DETECTED,
                FailureMode.AGENT_ERROR,
                FailureMode.NO_PATCH,
            }:
                final_mode = run.failure_mode
                passed = False
            elif run.tests_passed and hidden_ok:
                final_mode = FailureMode.NONE
                passed = True
            else:
                final_mode = FailureMode.WRONG_PATCH
                passed = False

            failure_counts[final_mode.value] += 1
            results.append(
                EvalTaskResult(
                    task_id=task.id,
                    title=task.title,
                    category=task.category,
                    passed=passed,
                    agent_reported_pass=run.tests_passed,
                    hidden_tests_passed=hidden_ok,
                    failure_mode=final_mode,
                    steps_used=run.steps_used,
                    tokens_total=run.tokens_in + run.tokens_out,
                    duration_ms=run.duration_ms,
                    patch_lines_changed=run.patch_lines_changed,
                    tool_error_rate=tool_err_rate,
                    sandbox_blocks=sandbox_blocks,
                    run_id=run.run_id,
                    error=None if passed else (run.error or hidden_out[-300:]),
                )
            )
        finally:
            sandbox.cleanup()

    total = len(results)
    passed_count = sum(1 for r in results if r.passed)
    first = results[0]
    first_run = store.get_run(first.run_id)
    report = EvalReport(
        eval_id=eval_id,
        provider=first_run.provider if first_run else (provider_name or settings.provider),
        model=first_run.model if first_run else "unknown",
        sandbox_backend=first_run.sandbox_backend if first_run else (sandbox_backend or settings.sandbox_backend),
        max_steps=max_steps or settings.max_steps,
        total_tasks=total,
        passed_tasks=passed_count,
        pass_rate=round((passed_count / total) * 100.0, 1),
        avg_steps=round(sum(r.steps_used for r in results) / total, 2),
        avg_duration_ms=round(sum(r.duration_ms for r in results) / total, 1),
        avg_tool_error_rate=round(sum(r.tool_error_rate for r in results) / total, 1),
        total_tokens=sum(r.tokens_total for r in results),
        failure_breakdown=dict(failure_counts),
        results=results,
    )

    store.save_eval_report(report)
    settings.eval_results_dir.mkdir(parents=True, exist_ok=True)
    (settings.eval_results_dir / "latest.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (settings.eval_results_dir / "latest.md").write_text(render_markdown_report(report), encoding="utf-8")
    return report
