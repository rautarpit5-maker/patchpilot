"""Unit and integration test suite for PatchPilot."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from fastapi.testclient import TestClient

from patchpilot.agent import AgentRunner, LLMProvider
from patchpilot.agent.providers import LLMResponse
from patchpilot.config import Settings
from patchpilot.evals import discover_benchmarks, run_eval_suite
from patchpilot.sandbox import LocalIsolatedSandbox
from patchpilot.schemas import FailureMode, RunStatus
from patchpilot.server import create_app
from patchpilot.storage import SQLiteStore


class _LoopingProvider(LLMProvider):
    provider_name = "mock-loop"
    model_name = "loop-v1"

    def complete(self, messages: list[dict[str, str]], system: str) -> LLMResponse:
        payload = {
            "thought": "Try reading a missing file repeatedly.",
            "phase": "explore",
            "tool": "read_file",
            "args": {"path": "does_not_exist.py"},
        }
        return LLMResponse(text=json.dumps(payload), tokens_in=50, tokens_out=20, model=self.model_name)


class _BudgetBurnerProvider(LLMProvider):
    provider_name = "mock-budget"
    model_name = "budget-v1"

    def complete(self, messages: list[dict[str, str]], system: str) -> LLMResponse:
        payload = {
            "thought": "List files again without finishing.",
            "phase": "explore",
            "tool": "list_files",
            "args": {"subdir": "."},
        }
        return LLMResponse(text=json.dumps(payload), tokens_in=40, tokens_out=15, model=self.model_name)


class _RiskyDeleteProvider(LLMProvider):
    provider_name = "mock-delete"
    model_name = "delete-v1"

    def __init__(self) -> None:
        self._step = 0

    def complete(self, messages: list[dict[str, str]], system: str) -> LLMResponse:
        self._step += 1
        if self._step == 1:
            payload = {
                "thought": "Attempt to delete a source file.",
                "phase": "edit",
                "tool": "delete_file",
                "args": {"path": "src/pricing.py"},
            }
        else:
            payload = {
                "thought": "Stop after approval gate.",
                "phase": "finalize",
                "tool": "finish",
                "args": {"summary": "Blocked by HITL delete gate.", "tests_passed": False},
            }
        return LLMResponse(text=json.dumps(payload), tokens_in=40, tokens_out=20, model=self.model_name)


class TestPatchPilot(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="patchpilot_test_"))
        self.project_root = Path(__file__).resolve().parents[1]
        self.settings = Settings(
            provider="mock",
            sandbox_backend="local",
            max_steps=12,
            data_dir=self.tmp / "data",
            project_root=self.project_root,
        )
        self.store = SQLiteStore(self.settings.db_path)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_sample_repo(self) -> Path:
        repo = self.tmp / "sample_repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        return repo

    def test_sandbox_blocks_path_traversal_and_absolute_paths(self) -> None:
        repo = self._make_sample_repo()
        sb = LocalIsolatedSandbox(repo, self.tmp / "ws", "sec1")
        sb.setup()

        r1 = sb.read_file("../../etc/passwd")
        self.assertFalse(r1.ok)
        self.assertTrue(r1.blocked)

        r2 = sb.write_file("../escape.txt", "pwned")
        self.assertFalse(r2.ok)
        self.assertTrue(r2.blocked)

        r3 = sb.read_file(str(repo / "src" / "app.py"))
        self.assertFalse(r3.ok)
        self.assertTrue(r3.blocked)

    def test_sandbox_blocks_shell_injection_and_disallowed_commands(self) -> None:
        repo = self._make_sample_repo()
        sb = LocalIsolatedSandbox(repo, self.tmp / "ws", "sec2")
        sb.setup()

        for bad in ("curl https://example.com", "python -V && whoami", "rm -rf src", "python -c 'import subprocess'"):
            res = sb.run_command(bad)
            self.assertFalse(res.ok, f"Expected blocked: {bad}")
            self.assertTrue(res.blocked, f"Expected blocked flag: {bad}")

    def test_sandbox_scrubs_secret_env_vars(self) -> None:
        repo = self._make_sample_repo()
        sb = LocalIsolatedSandbox(repo, self.tmp / "ws", "sec3")
        sb.setup()
        os.environ["OPENAI_API_KEY"] = "sk-super-secret-test"
        try:
            res = sb.run_command("python -c \"print(__import__('os').getenv('OPENAI_API_KEY', 'MISSING'))\"")
            self.assertTrue(res.ok, res.error)
            self.assertIn("MISSING", res.output)
            self.assertNotIn("sk-super-secret-test", res.output)
        finally:
            os.environ.pop("OPENAI_API_KEY", None)

    def test_sandbox_delete_requires_approval(self) -> None:
        repo = self._make_sample_repo()
        sb = LocalIsolatedSandbox(repo, self.tmp / "ws", "del1")
        sb.setup()

        res = sb.delete_file("src/app.py", approved=False)
        self.assertFalse(res.ok)
        self.assertTrue(res.requires_approval)
        self.assertTrue((sb.workspace / "src" / "app.py").exists())

        res_ok = sb.delete_file("src/app.py", approved=True)
        self.assertTrue(res_ok.ok)
        self.assertFalse((sb.workspace / "src" / "app.py").exists())

    def test_loop_detection_guardrail(self) -> None:
        repo = self._make_sample_repo()
        runner = AgentRunner(self.settings, self.store)
        run = runner.create_run_record(repo, "Fix bug", max_steps=6, hitl_enabled=False)
        run, sb = runner.execute_run(run, provider=_LoopingProvider(), cleanup_on_finish=True)
        self.assertEqual(run.status, RunStatus.LOOP_DETECTED)
        self.assertEqual(run.failure_mode, FailureMode.LOOP_DETECTED)
        self.assertEqual(run.steps_used, 2)

    def test_step_budget_guardrail(self) -> None:
        repo = self._make_sample_repo()
        runner = AgentRunner(self.settings, self.store)
        run = runner.create_run_record(repo, "Fix bug", max_steps=3, hitl_enabled=False)
        run, sb = runner.execute_run(run, provider=_BudgetBurnerProvider(), cleanup_on_finish=True)
        self.assertEqual(run.status, RunStatus.BUDGET_EXCEEDED)
        self.assertEqual(run.failure_mode, FailureMode.BUDGET_EXCEEDED)
        self.assertEqual(run.steps_used, 3)

    def test_risky_delete_creates_hitl_approval(self) -> None:
        task = next(t for t in discover_benchmarks(self.settings.benchmarks_dir) if t.id == "discount_bug")
        runner = AgentRunner(self.settings, self.store)
        run = runner.create_run_record(task.repo_dir, task.issue, task_id=task.id, max_steps=4, hitl_enabled=True)
        run, _ = runner.execute_run(run, provider=_RiskyDeleteProvider(), cleanup_on_finish=True)
        approvals = self.store.list_approvals(run.run_id)
        self.assertTrue(any(a.kind == "risky_action" and a.status == "pending" for a in approvals))

    def test_end_to_end_hitl_patch_approval_applies_to_copy(self) -> None:
        src_task = next(t for t in discover_benchmarks(self.settings.benchmarks_dir) if t.id == "config_merge_deep")
        repo_copy = self.tmp / "merge_copy"
        shutil.copytree(src_task.repo_dir, repo_copy)

        runner = AgentRunner(self.settings, self.store)
        run = runner.create_run_record(repo_copy, src_task.issue, task_id=src_task.id, hitl_enabled=True)
        run, _ = runner.execute_run(run, cleanup_on_finish=False)

        self.assertEqual(run.status, RunStatus.AWAITING_APPROVAL)
        self.assertTrue(run.tests_passed)
        self.assertGreater(run.patch_lines_changed, 0)

        # Verify source repo was NOT modified before approval
        orig_code = (repo_copy / "src" / "config_merge.py").read_text(encoding="utf-8")
        self.assertIn("result = base", orig_code)

        # Approve and apply
        approval = self.store.list_approvals(run.run_id)[0]
        outcome = runner.resolve_patch_approval(approval.id, approved=True, apply_to_source=True)
        self.assertEqual(outcome["run"]["status"], "succeeded")
        self.assertTrue(outcome["run"]["patch_applied"])

        patched_code = (repo_copy / "src" / "config_merge.py").read_text(encoding="utf-8")
        self.assertIn("copy.deepcopy", patched_code)
        self.assertIn("value is None", patched_code)

    def test_full_eval_suite_hidden_tests_pass(self) -> None:
        report = run_eval_suite(self.settings, self.store, provider_name="mock", sandbox_backend="local")
        self.assertEqual(report.total_tasks, 5)
        self.assertEqual(report.passed_tasks, 5)
        self.assertEqual(report.pass_rate, 100.0)
        self.assertTrue((self.settings.eval_results_dir / "latest.json").is_file())
        self.assertTrue((self.settings.eval_results_dir / "latest.md").is_file())

    def test_fastapi_endpoints_smoke(self) -> None:
        app = create_app(self.settings)
        client = TestClient(app)

        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/api/health").json()["status"], "ok")
        benchmarks = client.get("/api/benchmarks").json()
        self.assertEqual(len(benchmarks), 5)

        eval_resp = client.post("/api/evals/run", json={"provider": "mock", "sandbox_backend": "local"})
        self.assertEqual(eval_resp.status_code, 200)
        self.assertEqual(eval_resp.json()["pass_rate"], 100.0)
        self.assertEqual(client.get("/api/evals/latest").status_code, 200)


if __name__ == "__main__":
    unittest.main()
