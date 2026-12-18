"""Thread-safe SQLite persistence for runs, trace spans, HITL approvals, and eval reports."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

from patchpilot.schemas import (
    ApprovalRequest,
    EvalReport,
    FailureMode,
    RunRecord,
    RunStatus,
    TraceSpan,
    utc_now_iso,
)


class SQLiteStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._tx() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    task_id TEXT,
                    repo_path TEXT NOT NULL,
                    issue TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    sandbox_backend TEXT NOT NULL,
                    status TEXT NOT NULL,
                    failure_mode TEXT,
                    max_steps INTEGER NOT NULL,
                    steps_used INTEGER NOT NULL DEFAULT 0,
                    tokens_in INTEGER NOT NULL DEFAULT 0,
                    tokens_out INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    patch_diff TEXT NOT NULL DEFAULT '',
                    patch_lines_changed INTEGER NOT NULL DEFAULT 0,
                    tests_passed INTEGER,
                    summary TEXT NOT NULL DEFAULT '',
                    error TEXT,
                    hitl_enabled INTEGER NOT NULL DEFAULT 1,
                    patch_applied INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trace_spans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    step INTEGER NOT NULL,
                    phase TEXT NOT NULL,
                    thought TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    blocked INTEGER NOT NULL DEFAULT 0,
                    result_summary TEXT NOT NULL,
                    error TEXT,
                    duration_ms INTEGER NOT NULL,
                    tokens_in INTEGER NOT NULL,
                    tokens_out INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    decision_note TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS eval_reports (
                    eval_id TEXT PRIMARY KEY,
                    report_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def upsert_run(self, run: RunRecord) -> None:
        run.updated_at = utc_now_iso()
        with self._lock, self._tx() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, task_id, repo_path, issue, provider, model, sandbox_backend,
                    status, failure_mode, max_steps, steps_used, tokens_in, tokens_out,
                    duration_ms, patch_diff, patch_lines_changed, tests_passed, summary,
                    error, hitl_enabled, patch_applied, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status=excluded.status,
                    failure_mode=excluded.failure_mode,
                    steps_used=excluded.steps_used,
                    tokens_in=excluded.tokens_in,
                    tokens_out=excluded.tokens_out,
                    duration_ms=excluded.duration_ms,
                    patch_diff=excluded.patch_diff,
                    patch_lines_changed=excluded.patch_lines_changed,
                    tests_passed=excluded.tests_passed,
                    summary=excluded.summary,
                    error=excluded.error,
                    patch_applied=excluded.patch_applied,
                    updated_at=excluded.updated_at
                """,
                (
                    run.run_id,
                    run.task_id,
                    run.repo_path,
                    run.issue,
                    run.provider,
                    run.model,
                    run.sandbox_backend,
                    run.status.value,
                    run.failure_mode.value if run.failure_mode else None,
                    run.max_steps,
                    run.steps_used,
                    run.tokens_in,
                    run.tokens_out,
                    run.duration_ms,
                    run.patch_diff,
                    run.patch_lines_changed,
                    None if run.tests_passed is None else int(run.tests_passed),
                    run.summary,
                    run.error,
                    int(run.hitl_enabled),
                    int(run.patch_applied),
                    run.created_at,
                    run.updated_at,
                ),
            )

    def _row_to_run(self, row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            task_id=row["task_id"],
            repo_path=row["repo_path"],
            issue=row["issue"],
            provider=row["provider"],
            model=row["model"],
            sandbox_backend=row["sandbox_backend"],
            status=RunStatus(row["status"]),
            failure_mode=FailureMode(row["failure_mode"]) if row["failure_mode"] else None,
            max_steps=row["max_steps"],
            steps_used=row["steps_used"],
            tokens_in=row["tokens_in"],
            tokens_out=row["tokens_out"],
            duration_ms=row["duration_ms"],
            patch_diff=row["patch_diff"],
            patch_lines_changed=row["patch_lines_changed"],
            tests_passed=None if row["tests_passed"] is None else bool(row["tests_passed"]),
            summary=row["summary"],
            error=row["error"],
            hitl_enabled=bool(row["hitl_enabled"]),
            patch_applied=bool(row["patch_applied"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row else None

    def list_runs(self, limit: int = 50) -> list[RunRecord]:
        with self._lock, self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def add_span(self, span: TraceSpan) -> TraceSpan:
        with self._lock, self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO trace_spans (
                    run_id, step, phase, thought, tool_name, args_json, ok, blocked,
                    result_summary, error, duration_ms, tokens_in, tokens_out, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    span.run_id,
                    span.step,
                    span.phase,
                    span.thought,
                    span.tool_name,
                    json.dumps(span.args),
                    int(span.ok),
                    int(span.blocked),
                    span.result_summary,
                    span.error,
                    span.duration_ms,
                    span.tokens_in,
                    span.tokens_out,
                    span.created_at,
                ),
            )
            span.id = cur.lastrowid
        return span

    def list_spans(self, run_id: str) -> list[TraceSpan]:
        with self._lock, self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM trace_spans WHERE run_id = ? ORDER BY step ASC, id ASC", (run_id,)
            ).fetchall()
        return [
            TraceSpan(
                id=r["id"],
                run_id=r["run_id"],
                step=r["step"],
                phase=r["phase"],
                thought=r["thought"],
                tool_name=r["tool_name"],
                args=json.loads(r["args_json"]),
                ok=bool(r["ok"]),
                blocked=bool(r["blocked"]),
                result_summary=r["result_summary"],
                error=r["error"],
                duration_ms=r["duration_ms"],
                tokens_in=r["tokens_in"],
                tokens_out=r["tokens_out"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def create_approval(self, req: ApprovalRequest) -> None:
        with self._lock, self._tx() as conn:
            conn.execute(
                """
                INSERT INTO approvals (
                    id, run_id, kind, title, detail, payload_json, status, decision_note, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    req.id,
                    req.run_id,
                    req.kind,
                    req.title,
                    req.detail,
                    json.dumps(req.payload),
                    req.status,
                    req.decision_note,
                    req.created_at,
                    req.resolved_at,
                ),
            )

    def resolve_approval(self, approval_id: str, approved: bool, note: str | None = None) -> ApprovalRequest | None:
        status = "approved" if approved else "rejected"
        now = utc_now_iso()
        with self._lock, self._tx() as conn:
            conn.execute(
                """
                UPDATE approvals
                SET status = ?, decision_note = ?, resolved_at = ?
                WHERE id = ?
                """,
                (status, note, now, approval_id),
            )
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            return self._row_to_approval(row) if row else None

    def _row_to_approval(self, row: sqlite3.Row) -> ApprovalRequest:
        return ApprovalRequest(
            id=row["id"],
            run_id=row["run_id"],
            kind=row["kind"],
            title=row["title"],
            detail=row["detail"],
            payload=json.loads(row["payload_json"]),
            status=row["status"],
            decision_note=row["decision_note"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    def list_approvals(self, run_id: str | None = None) -> list[ApprovalRequest]:
        with self._lock, self._tx() as conn:
            if run_id:
                rows = conn.execute(
                    "SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at DESC", (run_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM approvals ORDER BY created_at DESC").fetchall()
            return [self._row_to_approval(r) for r in rows]

    def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            return self._row_to_approval(row) if row else None

    def save_eval_report(self, report: EvalReport) -> None:
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO eval_reports (eval_id, report_json, created_at) VALUES (?, ?, ?)",
                (report.eval_id, report.model_dump_json(), report.created_at),
            )

    def latest_eval_report(self) -> EvalReport | None:
        with self._lock, self._tx() as conn:
            row = conn.execute(
                "SELECT report_json FROM eval_reports ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            return EvalReport.model_validate_json(row["report_json"]) if row else None

    def list_eval_reports(self, limit: int = 20) -> list[EvalReport]:
        with self._lock, self._tx() as conn:
            rows = conn.execute(
                "SELECT report_json FROM eval_reports ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [EvalReport.model_validate_json(r["report_json"]) for r in rows]
