"""Command-line interface for PatchPilot."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

from patchpilot.agent import AgentRunner
from patchpilot.config import Settings
from patchpilot.evals import discover_benchmarks, render_markdown_report, run_eval_suite
from patchpilot.server import create_app
from patchpilot.storage import SQLiteStore


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = Settings.from_env()
    store = SQLiteStore(cfg.db_path)
    runner = AgentRunner(settings=cfg, store=store)

    if args.task:
        tasks = {t.id: t for t in discover_benchmarks(cfg.benchmarks_dir)}
        task = tasks.get(args.task)
        if not task:
            print(f"Unknown benchmark task: {args.task}. Available: {sorted(tasks)}", file=sys.stderr)
            return 1
        repo_path = task.repo_dir
        issue = args.issue or task.issue
        task_id = task.id
    else:
        if not args.repo or not args.issue:
            print("Specify either --task <id> or both --repo <path> and --issue <text>.", file=sys.stderr)
            return 1
        repo_path = Path(args.repo)
        issue = args.issue
        task_id = None

    run = runner.create_run_record(
        repo_path=repo_path,
        issue=issue,
        task_id=task_id,
        provider_name=args.provider,
        sandbox_backend=args.sandbox,
        max_steps=args.max_steps,
        hitl_enabled=not args.no_hitl,
    )
    print(f"Starting run {run.run_id} (provider={run.provider}, sandbox={run.sandbox_backend})...")
    run, _ = runner.execute_run(run, cleanup_on_finish=False)

    spans = store.list_spans(run.run_id)
    for s in spans:
        tag = "BLOCKED" if s.blocked else ("OK" if s.ok else "FAIL")
        print(f"  [{s.step:02d}] {s.phase:<8} {s.tool_name:<16} {tag:<7} {s.duration_ms:4d}ms | {s.thought}")

    print(f"\nStatus: {run.status.value} | Failure mode: {run.failure_mode.value if run.failure_mode else 'none'}")
    print(f"Steps: {run.steps_used}/{run.max_steps} | Tokens: {run.tokens_in + run.tokens_out} | Diff lines: {run.patch_lines_changed}")
    if run.patch_diff:
        print("\n--- PATCH DIFF ---")
        print(run.patch_diff)
    return 0 if run.status.value in {"succeeded", "awaiting_approval"} else 1


def _cmd_eval(args: argparse.Namespace) -> int:
    cfg = Settings.from_env()
    store = SQLiteStore(cfg.db_path)
    report = run_eval_suite(
        settings=cfg,
        store=store,
        provider_name=args.provider,
        sandbox_backend=args.sandbox,
        max_steps=args.max_steps,
        task_ids=args.tasks,
    )
    print(render_markdown_report(report))
    print(f"Saved reports to {cfg.eval_results_dir / 'latest.json'} and latest.md")
    return 0 if report.passed_tasks == report.total_tasks else 1


def _cmd_trace(args: argparse.Namespace) -> int:
    cfg = Settings.from_env()
    store = SQLiteStore(cfg.db_path)
    run = store.get_run(args.run_id)
    if not run:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1
    print(f"Run {run.run_id} | task={run.task_id} | status={run.status.value} | steps={run.steps_used}")
    for s in store.list_spans(run.run_id):
        print(f"  #{s.step} [{s.phase}] {s.tool_name} ok={s.ok} blocked={s.blocked} {s.duration_ms}ms")
        print(f"     thought: {s.thought}")
        print(f"     summary: {s.result_summary[:180]}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    app = create_app(Settings.from_env())
    print(f"PatchPilot dashboard running at http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="patchpilot", description="Sandboxed Multi-Step Issue-to-Patch Coding Agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run the agent on a benchmark task or local repo")
    p_run.add_argument("--task", help="Benchmark task ID (e.g. config_merge_deep)")
    p_run.add_argument("--repo", help="Path to local repository")
    p_run.add_argument("--issue", help="Issue description")
    p_run.add_argument("--provider", choices=["mock", "openai", "anthropic"], default=None)
    p_run.add_argument("--sandbox", choices=["local", "docker"], default=None)
    p_run.add_argument("--max-steps", type=int, default=None)
    p_run.add_argument("--no-hitl", action="store_true", help="Skip human approval gate")
    p_run.set_defaults(func=_cmd_run)

    p_eval = sub.add_parser("eval", help="Run the trace-level benchmark suite with hidden tests")
    p_eval.add_argument("--provider", choices=["mock", "openai", "anthropic"], default="mock")
    p_eval.add_argument("--sandbox", choices=["local", "docker"], default="local")
    p_eval.add_argument("--max-steps", type=int, default=12)
    p_eval.add_argument("--tasks", nargs="*", help="Optional subset of task IDs")
    p_eval.set_defaults(func=_cmd_eval)

    p_trace = sub.add_parser("trace", help="Inspect recorded trace spans for a run")
    p_trace.add_argument("run_id")
    p_trace.set_defaults(func=_cmd_trace)

    p_serve = sub.add_parser("serve", help="Start the FastAPI backend and web dashboard")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
