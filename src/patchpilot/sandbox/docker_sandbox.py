"""Optional Docker sandbox backend (network disabled, capped CPU/memory)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from patchpilot.sandbox.local import LocalIsolatedSandbox, _truncate
from patchpilot.schemas import ToolResult


class DockerSandbox(LocalIsolatedSandbox):
    """Runs tests and allowlisted commands inside a hardened ephemeral container."""

    backend_name = "docker"

    def __init__(
        self,
        source_repo: Path,
        workspace_root: Path,
        run_id: str,
        timeout_sec: int = 15,
        image: str = "python:3.12-slim",
    ) -> None:
        super().__init__(source_repo, workspace_root, run_id, timeout_sec=timeout_sec)
        self.image = image

    @staticmethod
    def is_available() -> bool:
        if not shutil.which("docker"):
            return False
        try:
            proc = subprocess.run(["docker", "info"], capture_output=True, timeout=5)
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _run_in_container(self, inner_cmd: list[str]) -> ToolResult:
        if not self.is_available():
            return ToolResult(
                ok=False,
                output="",
                error="Docker daemon is not available on this host. Switch sandbox backend to 'local'.",
                blocked=True,
            )
        docker_cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--memory=512m",
            "--cpus=1",
            "--pids-limit=128",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "PYTHONPATH=/workspace:/workspace/src",
            "-v",
            f"{self.workspace}:/workspace",
            "-w",
            "/workspace",
            self.image,
            *inner_cmd,
        ]
        try:
            proc = subprocess.run(
                docker_cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout_sec + 15,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(ok=False, output="", error=f"Container timed out after {self.timeout_sec}s.")
        except OSError as exc:
            return ToolResult(ok=False, output="", error=f"Docker execution failed: {exc}")

        combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
        ok = proc.returncode == 0
        return ToolResult(
            ok=ok,
            output=_truncate(combined) or f"(exit code {proc.returncode})",
            error=None if ok else f"Exit code {proc.returncode}",
            metadata={"returncode": proc.returncode, "tests_passed": ok, "container": True},
        )

    def run_tests(self, target: str = "") -> ToolResult:
        if target:
            try:
                safe = self._resolve_safe(target)
                rel = self._rel(safe)
                inner = ["python", "-m", "unittest", rel, "-v"]
            except PermissionError as exc:
                return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        else:
            test_dir = "tests" if (self.workspace / "tests").is_dir() else "."
            inner = ["python", "-m", "unittest", "discover", "-s", test_dir, "-p", "test*.py", "-v"]
        return self._run_in_container(inner)

    def run_command(self, command: str) -> ToolResult:
        try:
            argv = self._validate_command(command)
        except PermissionError as exc:
            return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        argv[0] = "python" if "python" in Path(argv[0]).name.lower() else argv[0]
        return self._run_in_container(argv)
