"""Pydantic schemas for agent actions, traces, runs, approvals, and eval reports."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    FAILED = "failed"
    BUDGET_EXCEEDED = "budget_exceeded"
    LOOP_DETECTED = "loop_detected"


class FailureMode(str, Enum):
    NONE = "passed"
    WRONG_PATCH = "wrong_patch"
    BUDGET_EXCEEDED = "budget_exceeded"
    LOOP_DETECTED = "loop_detected"
    TOOL_ERROR = "tool_error"
    SANDBOX_BLOCKED = "sandbox_blocked"
    NO_PATCH = "no_patch"
    AGENT_ERROR = "agent_error"


class ToolName(str, Enum):
    LIST_FILES = "list_files"
    READ_FILE = "read_file"
    SEARCH_CODE = "search_code"
    WRITE_FILE = "write_file"
    REPLACE_IN_FILE = "replace_in_file"
    DELETE_FILE = "delete_file"
    RUN_TESTS = "run_tests"
    RUN_COMMAND = "run_command"
    GET_DIFF = "get_diff"
    FINISH = "finish"


class AgentAction(BaseModel):
    """Structured action returned by the LLM at every step."""

    thought: str = Field(..., min_length=1, description="Concise reasoning for this step.")
    phase: Literal["plan", "explore", "edit", "verify", "repair", "finalize"] = "explore"
    tool: ToolName
    args: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    ok: bool
    output: str
    error: str | None = None
    blocked: bool = False
    requires_approval: bool = False
    approval_reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TraceSpan(BaseModel):
    id: int | None = None
    run_id: str
    step: int
    phase: str
    thought: str
    tool_name: str
    args: dict[str, Any] = Field(default_factory=dict)
    ok: bool = True
    blocked: bool = False
    result_summary: str = ""
    error: str | None = None
    duration_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    created_at: str = Field(default_factory=utc_now_iso)


class ApprovalRequest(BaseModel):
    id: str
    run_id: str
    kind: Literal["apply_patch", "risky_action"]
    title: str
    detail: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "approved", "rejected"] = "pending"
    decision_note: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    resolved_at: str | None = None


class RunRecord(BaseModel):
    run_id: str
    task_id: str | None = None
    repo_path: str
    issue: str
    provider: str
    model: str
    sandbox_backend: str
    status: RunStatus = RunStatus.PENDING
    failure_mode: FailureMode | None = None
    max_steps: int = 12
    steps_used: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    duration_ms: int = 0
    patch_diff: str = ""
    patch_lines_changed: int = 0
    tests_passed: bool | None = None
    summary: str = ""
    error: str | None = None
    hitl_enabled: bool = True
    patch_applied: bool = False
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class EvalTaskResult(BaseModel):
    task_id: str
    title: str
    category: str
    passed: bool
    agent_reported_pass: bool | None = None
    hidden_tests_passed: bool = False
    failure_mode: FailureMode
    steps_used: int
    tokens_total: int
    duration_ms: int
    patch_lines_changed: int
    tool_error_rate: float
    sandbox_blocks: int
    run_id: str
    error: str | None = None


class EvalReport(BaseModel):
    eval_id: str
    provider: str
    model: str
    sandbox_backend: str
    max_steps: int
    total_tasks: int
    passed_tasks: int
    pass_rate: float
    avg_steps: float
    avg_duration_ms: float
    avg_tool_error_rate: float
    total_tokens: int
    failure_breakdown: dict[str, int]
    created_at: str = Field(default_factory=utc_now_iso)
    results: list[EvalTaskResult]
