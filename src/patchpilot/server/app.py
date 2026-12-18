"""FastAPI backend with SSE live trace streaming, HITL approvals, and eval endpoints."""

from __future__ import annotations

import asyncio
import json
import queue
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from patchpilot.agent import AgentRunner
from patchpilot.config import Settings
from patchpilot.evals import discover_benchmarks, run_eval_suite
from patchpilot.sandbox import DockerSandbox
from patchpilot.schemas import RunStatus
from patchpilot.storage import SQLiteStore
from patchpilot.tracing import TraceBus, Tracer


class StartRunRequest(BaseModel):
    task_id: str | None = None
    repo_path: str | None = None
    issue: str | None = None
    provider: str = "mock"
    sandbox_backend: str = "local"
    max_steps: int = Field(default=12, ge=1, le=40)
    hitl_enabled: bool = True


class ResolveApprovalRequest(BaseModel):
    approved: bool
    note: str | None = None
    apply_to_source: bool = False


class StartEvalRequest(BaseModel):
    provider: str = "mock"
    sandbox_backend: str = "local"
    max_steps: int = Field(default=12, ge=1, le=40)
    task_ids: list[str] | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    store = SQLiteStore(cfg.db_path)
    bus = TraceBus()
    tracer = Tracer(store=store, traces_dir=cfg.traces_dir, bus=bus)
    runner = AgentRunner(settings=cfg, store=store, tracer=tracer, bus=bus)

    app = FastAPI(title="PatchPilot API", version="0.1.0")
    web_index = Path(__file__).resolve().parents[1] / "web" / "index.html"

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        if not web_index.is_file():
            return HTMLResponse("<h1>PatchPilot UI missing</h1>", status_code=500)
        return HTMLResponse(web_index.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "default_provider": cfg.provider,
            "openai_configured": bool(cfg.openai_api_key),
            "anthropic_configured": bool(cfg.anthropic_api_key),
            "docker_available": DockerSandbox.is_available(),
            "max_steps": cfg.max_steps,
        }

    @app.get("/api/benchmarks")
    def list_benchmarks() -> list[dict[str, Any]]:
        tasks = discover_benchmarks(cfg.benchmarks_dir)
        return [
            {
                "id": t.id,
                "title": t.title,
                "category": t.category,
                "difficulty": t.difficulty,
                "issue": t.issue,
            }
            for t in tasks
        ]

    @app.get("/api/runs")
    def list_runs(limit: int = 40) -> list[dict[str, Any]]:
        return [r.model_dump() for r in store.list_runs(limit=limit)]

    @app.post("/api/runs", status_code=202)
    def start_run(req: StartRunRequest) -> dict[str, Any]:
        task_id = req.task_id
        if task_id:
            tasks = {t.id: t for t in discover_benchmarks(cfg.benchmarks_dir)}
            task = tasks.get(task_id)
            if not task:
                raise HTTPException(status_code=404, detail=f"Unknown benchmark task: {task_id}")
            repo_path = task.repo_dir
            issue = req.issue or task.issue
        else:
            if not req.repo_path or not req.issue:
                raise HTTPException(
                    status_code=400,
                    detail="Provide either task_id or both repo_path and issue.",
                )
            repo_path = Path(req.repo_path)
            if not repo_path.is_dir():
                raise HTTPException(status_code=400, detail=f"repo_path does not exist: {req.repo_path}")
            issue = req.issue

        run = runner.create_run_record(
            repo_path=repo_path,
            issue=issue,
            task_id=task_id,
            provider_name=req.provider,
            sandbox_backend=req.sandbox_backend,
            max_steps=req.max_steps,
            hitl_enabled=req.hitl_enabled,
        )

        def _worker() -> None:
            runner.execute_run(run, cleanup_on_finish=False)

        threading.Thread(target=_worker, name=f"patchpilot-{run.run_id}", daemon=True).start()
        return run.model_dump()

    @app.get("/api/runs/{run_id}")
    def get_run_detail(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found.")
        return {
            "run": run.model_dump(),
            "spans": [s.model_dump() for s in store.list_spans(run_id)],
            "approvals": [a.model_dump() for a in store.list_approvals(run_id)],
        }

    @app.get("/api/runs/{run_id}/stream")
    async def stream_run(run_id: str) -> StreamingResponse:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found.")

        event_queue: queue.Queue[dict[str, Any]] = queue.Queue()

        def _listener(event: dict[str, Any]) -> None:
            event_queue.put(event)

        bus.subscribe(run_id, _listener)

        async def _event_gen():
            try:
                # Replay existing spans so late subscribers never miss early steps
                for span in store.list_spans(run_id):
                    yield f"data: {json.dumps({'type': 'span', 'data': span.model_dump()})}\n\n"
                for appr in store.list_approvals(run_id):
                    yield f"data: {json.dumps({'type': 'approval', 'data': appr.model_dump()})}\n\n"

                current = store.get_run(run_id)
                terminal = {
                    RunStatus.SUCCEEDED,
                    RunStatus.REJECTED,
                    RunStatus.FAILED,
                    RunStatus.BUDGET_EXCEEDED,
                    RunStatus.LOOP_DETECTED,
                    RunStatus.AWAITING_APPROVAL,
                }
                if current and current.status in terminal:
                    yield f"data: {json.dumps({'type': 'done', 'data': current.model_dump()})}\n\n"
                    return

                idle_ticks = 0
                while idle_ticks < 600:
                    try:
                        event = event_queue.get_nowait()
                        idle_ticks = 0
                        yield f"data: {json.dumps(event)}\n\n"
                        if event.get("type") == "done":
                            return
                    except queue.Empty:
                        idle_ticks += 1
                        if idle_ticks % 20 == 0:
                            yield ": heartbeat\n\n"
                        await asyncio.sleep(0.15)
            finally:
                bus.unsubscribe(run_id, _listener)

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/approvals/{approval_id}/resolve")
    def resolve_approval(approval_id: str, req: ResolveApprovalRequest) -> dict[str, Any]:
        try:
            return runner.resolve_patch_approval(
                approval_id=approval_id,
                approved=req.approved,
                note=req.note,
                apply_to_source=req.apply_to_source,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/evals/latest")
    def get_latest_eval() -> dict[str, Any]:
        report = store.latest_eval_report()
        if not report:
            raise HTTPException(status_code=404, detail="No evaluation reports yet.")
        return report.model_dump()

    @app.get("/api/evals")
    def list_evals(limit: int = 20) -> list[dict[str, Any]]:
        return [r.model_dump() for r in store.list_eval_reports(limit=limit)]

    @app.post("/api/evals/run")
    def trigger_eval(req: StartEvalRequest) -> dict[str, Any]:
        try:
            report = run_eval_suite(
                settings=cfg,
                store=store,
                tracer=tracer,
                provider_name=req.provider,
                sandbox_backend=req.sandbox_backend,
                max_steps=req.max_steps,
                task_ids=req.task_ids,
            )
            return report.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app
