"""Multi-step coding agent loop with guardrails, tracing, loop detection, and HITL gating."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from patchpilot.agent.prompts import SYSTEM_PROMPT, build_initial_user_prompt
from patchpilot.agent.providers import LLMProvider, create_provider
from patchpilot.config import Settings
from patchpilot.sandbox import Sandbox, create_sandbox
from patchpilot.schemas import (
    AgentAction,
    ApprovalRequest,
    FailureMode,
    RunRecord,
    RunStatus,
    ToolName,
    ToolResult,
    TraceSpan,
)
from patchpilot.storage import SQLiteStore
from patchpilot.tracing import TraceBus, Tracer

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def parse_agent_action(raw_text: str) -> AgentAction:
    cleaned = raw_text.strip()
    m = _JSON_FENCE_RE.search(cleaned)
    if m:
        cleaned = m.group(1)
    elif not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    data = json.loads(cleaned)
    return AgentAction.model_validate(data)


def _summarize_tool_result(res: ToolResult, limit: int = 420) -> str:
    text = res.output if res.ok else (res.error or res.output or "error")
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f"... [{len(text) - limit} more chars]"


class AgentRunner:
    """Orchestrates end-to-end execution of a single PatchPilot run."""

    def __init__(
        self,
        settings: Settings,
        store: SQLiteStore,
        tracer: Tracer | None = None,
        bus: TraceBus | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.bus = bus or (tracer.bus if tracer else TraceBus())
        self.tracer = tracer or Tracer(store=store, traces_dir=settings.traces_dir, bus=self.bus)

    def _dispatch_tool(self, sandbox: Sandbox, action: AgentAction) -> ToolResult:
        tool = action.tool
        args = action.args or {}
        if tool == ToolName.LIST_FILES:
            return sandbox.list_files(subdir=str(args.get("subdir", ".")))
        if tool == ToolName.READ_FILE:
            return sandbox.read_file(
                path=str(args.get("path", "")),
                start_line=int(args.get("start_line", 1)),
                end_line=int(args.get("end_line", 400)),
            )
        if tool == ToolName.SEARCH_CODE:
            return sandbox.search_code(
                query=str(args.get("query", "")),
                glob=str(args.get("glob", "*")),
            )
        if tool == ToolName.WRITE_FILE:
            return sandbox.write_file(
                path=str(args.get("path", "")),
                content=str(args.get("content", "")),
            )
        if tool == ToolName.REPLACE_IN_FILE:
            return sandbox.replace_in_file(
                path=str(args.get("path", "")),
                old=str(args.get("old", "")),
                new=str(args.get("new", "")),
            )
        if tool == ToolName.DELETE_FILE:
            return sandbox.delete_file(path=str(args.get("path", "")), approved=False)
        if tool == ToolName.RUN_TESTS:
            return sandbox.run_tests(target=str(args.get("target", "")))
        if tool == ToolName.RUN_COMMAND:
            return sandbox.run_command(command=str(args.get("command", "")))
        if tool == ToolName.GET_DIFF:
            diff, changed = sandbox.get_diff()
            return ToolResult(
                ok=True,
                output=diff or "(no changes yet)",
                metadata={"changed_lines": changed},
            )
        if tool == ToolName.FINISH:
            return ToolResult(
                ok=True,
                output=str(args.get("summary", "Run completed.")),
                metadata={"tests_passed": args.get("tests_passed")},
            )
        return ToolResult(ok=False, output="", error=f"Unsupported tool: {tool}")

    def create_run_record(
        self,
        repo_path: Path,
        issue: str,
        task_id: str | None = None,
        provider_name: str | None = None,
        sandbox_backend: str | None = None,
        max_steps: int | None = None,
        hitl_enabled: bool = True,
        run_id: str | None = None,
    ) -> RunRecord:
        chosen_provider = (provider_name or self.settings.provider or "mock").lower()
        chosen_sandbox = (sandbox_backend or self.settings.sandbox_backend or "local").lower()
        model_label = {
            "mock": "patchpilot-mock-v1",
            "openai": self.settings.openai_model,
            "anthropic": self.settings.anthropic_model,
        }.get(chosen_provider, chosen_provider)
        record = RunRecord(
            run_id=run_id or uuid.uuid4().hex[:12],
            task_id=task_id,
            repo_path=str(Path(repo_path).resolve()),
            issue=issue,
            provider=chosen_provider,
            model=model_label,
            sandbox_backend=chosen_sandbox,
            status=RunStatus.PENDING,
            max_steps=max_steps or self.settings.max_steps,
            hitl_enabled=hitl_enabled,
        )
        self.store.upsert_run(record)
        return record

    def execute_run(
        self,
        run: RunRecord,
        provider: LLMProvider | None = None,
        cleanup_on_finish: bool = False,
    ) -> tuple[RunRecord, Sandbox]:
        t0 = time.perf_counter()
        llm = provider or create_provider(self.settings, provider_name=run.provider, task_id=run.task_id)
        run.model = llm.model_name
        run.status = RunStatus.RUNNING
        self.store.upsert_run(run)
        self.tracer.emit_event(run.run_id, "status", {"status": run.status.value, "model": run.model})

        sandbox = create_sandbox(
            backend=run.sandbox_backend,
            source_repo=Path(run.repo_path),
            workspace_root=self.settings.workspaces_dir,
            run_id=run.run_id,
            timeout_sec=self.settings.cmd_timeout_sec,
        )
        try:
            sandbox.setup()
        except Exception as exc:
            run.status = RunStatus.FAILED
            run.failure_mode = FailureMode.AGENT_ERROR
            run.error = f"Sandbox setup failed: {exc}"
            run.duration_ms = int((time.perf_counter() - t0) * 1000)
            self.store.upsert_run(run)
            self.tracer.emit_event(run.run_id, "done", run.model_dump())
            return run, sandbox

        messages: list[dict[str, str]] = [
            {"role": "user", "content": build_initial_user_prompt(run.issue, run.task_id, run.max_steps)}
        ]
        recent_failures: dict[str, int] = {}
        last_tests_passed: bool | None = None
        finished_summary = ""
        stop_reason: tuple[RunStatus, FailureMode] | None = None

        for step in range(1, run.max_steps + 1):
            if run.tokens_in + run.tokens_out >= self.settings.max_tokens:
                stop_reason = (RunStatus.BUDGET_EXCEEDED, FailureMode.BUDGET_EXCEEDED)
                run.error = f"Token budget exceeded ({self.settings.max_tokens})."
                break

            step_start = time.perf_counter()
            try:
                resp = llm.complete(messages, SYSTEM_PROMPT)
            except Exception as exc:
                run.error = str(exc)
                stop_reason = (RunStatus.FAILED, FailureMode.AGENT_ERROR)
                self.tracer.record_span(
                    TraceSpan(
                        run_id=run.run_id,
                        step=step,
                        phase="plan",
                        thought="LLM provider call failed.",
                        tool_name="llm_error",
                        ok=False,
                        error=str(exc),
                        duration_ms=int((time.perf_counter() - step_start) * 1000),
                    )
                )
                break

            run.tokens_in += resp.tokens_in
            run.tokens_out += resp.tokens_out
            run.steps_used = step

            try:
                action = parse_agent_action(resp.text)
            except (json.JSONDecodeError, ValidationError) as exc:
                err_msg = f"Invalid action JSON: {exc}"
                self.tracer.record_span(
                    TraceSpan(
                        run_id=run.run_id,
                        step=step,
                        phase="plan",
                        thought="Malformed structured output from model.",
                        tool_name="schema_error",
                        ok=False,
                        result_summary=resp.text[:200],
                        error=err_msg,
                        duration_ms=int((time.perf_counter() - step_start) * 1000),
                        tokens_in=resp.tokens_in,
                        tokens_out=resp.tokens_out,
                    )
                )
                messages.append({"role": "assistant", "content": resp.text})
                messages.append(
                    {
                        "role": "user",
                        "content": f"ERROR: {err_msg}. Reply with ONLY valid JSON matching the required schema.",
                    }
                )
                continue

            # Execute tool inside sandbox
            res = self._dispatch_tool(sandbox, action)
            duration_ms = int((time.perf_counter() - step_start) * 1000)

            if action.tool == ToolName.RUN_TESTS:
                last_tests_passed = bool(res.metadata.get("tests_passed", res.ok))

            self.tracer.record_span(
                TraceSpan(
                    run_id=run.run_id,
                    step=step,
                    phase=action.phase,
                    thought=action.thought,
                    tool_name=action.tool.value,
                    args=action.args,
                    ok=res.ok,
                    blocked=res.blocked,
                    result_summary=_summarize_tool_result(res),
                    error=res.error,
                    duration_ms=duration_ms,
                    tokens_in=resp.tokens_in,
                    tokens_out=resp.tokens_out,
                )
            )

            # Record risky action HITL request if triggered
            if res.requires_approval:
                req = ApprovalRequest(
                    id=uuid.uuid4().hex[:10],
                    run_id=run.run_id,
                    kind="risky_action",
                    title=res.approval_reason or f"Approve {action.tool.value}",
                    detail=f"Step {step}: {action.thought}",
                    payload={"tool": action.tool.value, "args": action.args},
                )
                self.store.create_approval(req)
                self.tracer.emit_event(run.run_id, "approval", req.model_dump())

            # Loop detection on repeated identical failing non-test calls
            call_sig = f"{action.tool.value}:{json.dumps(action.args, sort_keys=True)}"
            if not res.ok and action.tool != ToolName.RUN_TESTS:
                recent_failures[call_sig] = recent_failures.get(call_sig, 0) + 1
                if recent_failures[call_sig] >= 2:
                    stop_reason = (RunStatus.LOOP_DETECTED, FailureMode.LOOP_DETECTED)
                    run.error = f"Repeated failing tool call detected: {action.tool.value}"
                    break
            else:
                recent_failures.pop(call_sig, None)

            if action.tool == ToolName.FINISH:
                finished_summary = str(action.args.get("summary", "Completed."))
                break

            messages.append({"role": "assistant", "content": resp.text})
            observation = {
                "tool": action.tool.value,
                "ok": res.ok,
                "blocked": res.blocked,
                "output": res.output,
                "error": res.error,
            }
            messages.append({"role": "user", "content": f"TOOL_RESULT:\n{json.dumps(observation)}"})
            self.store.upsert_run(run)
        else:
            stop_reason = (RunStatus.BUDGET_EXCEEDED, FailureMode.BUDGET_EXCEEDED)
            run.error = f"Exceeded maximum step budget ({run.max_steps})."

        # Finalize diff & metrics
        diff_text, changed_lines = sandbox.get_diff()
        run.patch_diff = diff_text
        run.patch_lines_changed = changed_lines
        run.tests_passed = last_tests_passed
        run.summary = finished_summary or (run.error or "Run finished.")
        run.duration_ms = int((time.perf_counter() - t0) * 1000)

        if stop_reason is not None:
            run.status, run.failure_mode = stop_reason
        elif changed_lines == 0:
            run.status = RunStatus.FAILED
            run.failure_mode = FailureMode.NO_PATCH
        elif last_tests_passed is False:
            run.status = RunStatus.FAILED
            run.failure_mode = FailureMode.WRONG_PATCH
        elif run.hitl_enabled:
            run.status = RunStatus.AWAITING_APPROVAL
            run.failure_mode = FailureMode.NONE
            approval = ApprovalRequest(
                id=uuid.uuid4().hex[:10],
                run_id=run.run_id,
                kind="apply_patch",
                title="Approve verified patch",
                detail=f"Patch changes {changed_lines} line(s). Tests passed: {last_tests_passed}.",
                payload={"changed_lines": changed_lines, "files": list(sandbox.changed_files().keys())},
            )
            self.store.create_approval(approval)
            self.tracer.emit_event(run.run_id, "approval", approval.model_dump())
        else:
            run.status = RunStatus.SUCCEEDED
            run.failure_mode = FailureMode.NONE

        self.store.upsert_run(run)
        self.tracer.emit_event(run.run_id, "done", run.model_dump())

        if cleanup_on_finish:
            sandbox.cleanup()
        return run, sandbox

    def resolve_patch_approval(
        self,
        approval_id: str,
        approved: bool,
        note: str | None = None,
        apply_to_source: bool = True,
    ) -> dict[str, Any]:
        approval = self.store.get_approval(approval_id)
        if not approval:
            raise KeyError(f"Approval not found: {approval_id}")
        if approval.status != "pending":
            raise ValueError(f"Approval {approval_id} is already {approval.status}.")

        updated = self.store.resolve_approval(approval_id, approved=approved, note=note)
        run = self.store.get_run(approval.run_id)
        if not run:
            raise KeyError(f"Run not found: {approval.run_id}")

        applied_files: list[str] = []
        if approval.kind == "apply_patch":
            if approved:
                if apply_to_source:
                    sandbox = create_sandbox(
                        backend=run.sandbox_backend,
                        source_repo=Path(run.repo_path),
                        workspace_root=self.settings.workspaces_dir,
                        run_id=run.run_id,
                        timeout_sec=self.settings.cmd_timeout_sec,
                    )
                    if sandbox.workspace.exists():
                        applied_files = sandbox.apply_to_source()
                        run.patch_applied = bool(applied_files)
                run.status = RunStatus.SUCCEEDED
            else:
                run.status = RunStatus.REJECTED
            self.store.upsert_run(run)
            self.tracer.emit_event(run.run_id, "approval_resolved", {"approval": updated.model_dump() if updated else {}, "run": run.model_dump(), "applied_files": applied_files})

        return {"approval": updated.model_dump() if updated else None, "run": run.model_dump(), "applied_files": applied_files}
