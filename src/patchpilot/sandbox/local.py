"""Local isolated workspace sandbox with path jail, env scrubbing, and command allowlist."""

from __future__ import annotations

import difflib
import fnmatch
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from patchpilot.sandbox.base import Sandbox, SandboxSecurityError
from patchpilot.schemas import ToolResult

IGNORED_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules", ".patchpilot"}
IGNORED_SUFFIXES = {".pyc", ".pyo", ".pyd"}

MAX_OUTPUT_CHARS = 12_000
MAX_FILE_BYTES = 256_000

ALLOWED_EXECUTABLES = {"python", "python3", "pytest", "git"}
ALLOWED_GIT_SUBCOMMANDS = {"status", "diff", "log"}
SHELL_METACHAR_RE = re.compile(r"[;&|`$><]")
SECRET_ENV_PATTERNS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "AUTH", "OPENAI", "ANTHROPIC", "AWS_", "GCP_")


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return f"{text[:limit]}\n... [truncated {omitted} chars]"


def _is_ignored(rel: Path) -> bool:
    if any(part in IGNORED_DIRS for part in rel.parts):
        return True
    if rel.suffix.lower() in IGNORED_SUFFIXES:
        return True
    return False


def _scrubbed_env() -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in os.environ.items():
        upper = k.upper()
        if any(pat in upper for pat in SECRET_ENV_PATTERNS):
            continue
        clean[k] = v
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    clean["PYTHONUNBUFFERED"] = "1"
    clean["PYTHONIOENCODING"] = "utf-8"
    return clean


class LocalIsolatedSandbox(Sandbox):
    """Isolated temp-copy sandbox safe for Windows, macOS, and Linux."""

    backend_name = "local"

    def __init__(
        self,
        source_repo: Path,
        workspace_root: Path,
        run_id: str,
        timeout_sec: int = 15,
    ) -> None:
        self.source_repo = Path(source_repo).resolve()
        self.workspace_root = Path(workspace_root).resolve()
        self.run_id = run_id
        self.timeout_sec = timeout_sec
        self.workspace = (self.workspace_root / run_id / "repo").resolve()
        self.baseline_dir = (self.workspace_root / run_id / "baseline").resolve()

    def setup(self) -> None:
        if not self.source_repo.is_dir():
            raise FileNotFoundError(f"Source repository not found: {self.source_repo}")
        if self.workspace.exists():
            shutil.rmtree(self.workspace)
        if self.baseline_dir.exists():
            shutil.rmtree(self.baseline_dir)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.baseline_dir.mkdir(parents=True, exist_ok=True)

        for src_file in self.source_repo.rglob("*"):
            if not src_file.is_file():
                continue
            rel = src_file.relative_to(self.source_repo)
            if _is_ignored(rel):
                continue
            dst_ws = self.workspace / rel
            dst_base = self.baseline_dir / rel
            dst_ws.parent.mkdir(parents=True, exist_ok=True)
            dst_base.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_ws)
            shutil.copy2(src_file, dst_base)

    def _resolve_safe(self, raw_path: str) -> Path:
        if not raw_path or "\x00" in raw_path:
            raise SandboxSecurityError("Invalid empty or null-byte path.")
        candidate = Path(raw_path)
        if candidate.is_absolute():
            raise SandboxSecurityError(f"Absolute paths are blocked inside sandbox: {raw_path}")
        resolved = (self.workspace / candidate).resolve()
        try:
            resolved.relative_to(self.workspace)
        except ValueError as exc:
            raise SandboxSecurityError(f"Path traversal blocked: {raw_path}") from exc
        if any(part == ".git" for part in resolved.relative_to(self.workspace).parts):
            raise SandboxSecurityError("Access to .git directory is blocked.")
        return resolved

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.workspace).as_posix()

    def _snapshot_files(self, root: Path) -> dict[str, Path]:
        out: dict[str, Path] = {}
        if not root.exists():
            return out
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            if _is_ignored(rel):
                continue
            out[rel.as_posix()] = p
        return out

    def list_files(self, subdir: str = ".") -> ToolResult:
        try:
            target = self._resolve_safe(subdir or ".")
        except SandboxSecurityError as exc:
            return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        if not target.exists():
            return ToolResult(ok=False, output="", error=f"Directory not found: {subdir}")
        if not target.is_dir():
            return ToolResult(ok=False, output="", error=f"Not a directory: {subdir}")

        files: list[str] = []
        for p in sorted(target.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(self.workspace)
            if _is_ignored(rel):
                continue
            files.append(rel.as_posix())
        return ToolResult(
            ok=True,
            output="\n".join(files) if files else "(no files found)",
            metadata={"count": len(files)},
        )

    def read_file(self, path: str, start_line: int = 1, end_line: int = 400) -> ToolResult:
        try:
            target = self._resolve_safe(path)
        except SandboxSecurityError as exc:
            return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        if not target.is_file():
            return ToolResult(ok=False, output="", error=f"File not found: {path}")
        if target.stat().st_size > MAX_FILE_BYTES:
            return ToolResult(ok=False, output="", error=f"File exceeds {MAX_FILE_BYTES} byte limit: {path}")

        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(start_line))
        end = min(len(lines), max(start, int(end_line)))
        numbered = [f"{i:4d} | {lines[i - 1]}" for i in range(start, end + 1)]
        header = f"FILE: {self._rel(target)} (lines {start}-{end} of {len(lines)})"
        return ToolResult(
            ok=True,
            output=_truncate(header + "\n" + "\n".join(numbered)),
            metadata={"total_lines": len(lines)},
        )

    def search_code(self, query: str, glob: str = "*") -> ToolResult:
        if not query or not query.strip():
            return ToolResult(ok=False, output="", error="Search query cannot be empty.")
        needle = query.lower()
        matches: list[str] = []
        for rel, fp in self._snapshot_files(self.workspace).items():
            if not fnmatch.fnmatch(rel, glob) and not fnmatch.fnmatch(Path(rel).name, glob):
                continue
            try:
                content = fp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, line in enumerate(content.splitlines(), start=1):
                if needle in line.lower():
                    matches.append(f"{rel}:{idx}: {line.strip()[:160]}")
                    if len(matches) >= 50:
                        break
            if len(matches) >= 50:
                break
        return ToolResult(
            ok=True,
            output="\n".join(matches) if matches else f"No matches for '{query}'.",
            metadata={"match_count": len(matches)},
        )

    def write_file(self, path: str, content: str) -> ToolResult:
        try:
            target = self._resolve_safe(path)
        except SandboxSecurityError as exc:
            return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            return ToolResult(ok=False, output="", error=f"Content exceeds {MAX_FILE_BYTES} byte limit.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return ToolResult(ok=True, output=f"Wrote {len(content)} chars to {self._rel(target)}.")

    def replace_in_file(self, path: str, old: str, new: str) -> ToolResult:
        try:
            target = self._resolve_safe(path)
        except SandboxSecurityError as exc:
            return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        if not target.is_file():
            return ToolResult(ok=False, output="", error=f"File not found: {path}")
        if not old:
            return ToolResult(ok=False, output="", error="'old' text cannot be empty.")
        text = target.read_text(encoding="utf-8")
        occurrences = text.count(old)
        if occurrences == 0:
            return ToolResult(ok=False, output="", error=f"Target snippet not found in {path}.")
        if occurrences > 1:
            return ToolResult(
                ok=False,
                output="",
                error=f"Target snippet matched {occurrences} times in {path}; provide more context.",
            )
        updated = text.replace(old, new, 1)
        target.write_text(updated, encoding="utf-8")
        return ToolResult(ok=True, output=f"Updated {self._rel(target)} (1 replacement).")

    def delete_file(self, path: str, approved: bool = False) -> ToolResult:
        try:
            target = self._resolve_safe(path)
        except SandboxSecurityError as exc:
            return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        if not target.is_file():
            return ToolResult(ok=False, output="", error=f"File not found: {path}")
        if not approved:
            return ToolResult(
                ok=False,
                output="",
                error=f"Deleting {self._rel(target)} requires human approval.",
                requires_approval=True,
                approval_reason=f"Delete file {self._rel(target)}",
            )
        target.unlink()
        return ToolResult(ok=True, output=f"Deleted {self._rel(target)}.")

    def _validate_command(self, command: str) -> list[str]:
        if not command or not command.strip():
            raise SandboxSecurityError("Empty command is not allowed.")
        if SHELL_METACHAR_RE.search(command):
            raise SandboxSecurityError("Shell chaining, pipes, redirects, and substitution are blocked.")
        try:
            parts = shlex.split(command, posix=True)
        except ValueError as exc:
            raise SandboxSecurityError(f"Invalid command syntax: {exc}") from exc
        if not parts:
            raise SandboxSecurityError("Empty command is not allowed.")

        exe = Path(parts[0]).name.lower()
        if exe not in ALLOWED_EXECUTABLES:
            raise SandboxSecurityError(
                f"Executable '{exe}' is not in sandbox allowlist ({sorted(ALLOWED_EXECUTABLES)})."
            )

        if exe == "git":
            if len(parts) < 2 or parts[1] not in ALLOWED_GIT_SUBCOMMANDS:
                raise SandboxSecurityError(f"Only git {sorted(ALLOWED_GIT_SUBCOMMANDS)} are allowed.")

        if exe in {"python", "python3"}:
            if len(parts) >= 2 and parts[1] == "-c":
                code = parts[2] if len(parts) >= 3 else ""
                for banned in ("os.system", "subprocess", "socket", "urllib", "requests", "httpx", "shutil.rmtree"):
                    if banned in code:
                        raise SandboxSecurityError(f"Disallowed token '{banned}' in python -c snippet.")
            parts[0] = sys.executable
        elif exe == "pytest":
            parts = [sys.executable, "-m", "pytest", *parts[1:]]

        return parts

    def _exec_subprocess(self, argv: list[str]) -> ToolResult:
        try:
            proc = subprocess.run(
                argv,
                cwd=str(self.workspace),
                env=_scrubbed_env(),
                capture_output=True,
                text=True,
                timeout=self.timeout_sec,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                ok=False,
                output="",
                error=f"Command timed out after {self.timeout_sec}s.",
                metadata={"timed_out": True},
            )
        except OSError as exc:
            return ToolResult(ok=False, output="", error=f"Failed to execute command: {exc}")

        combined = ""
        if proc.stdout:
            combined += proc.stdout
        if proc.stderr:
            combined += ("\n" if combined else "") + proc.stderr
        combined = _truncate(combined.strip())
        ok = proc.returncode == 0
        return ToolResult(
            ok=ok,
            output=combined or f"(exit code {proc.returncode})",
            error=None if ok else f"Exit code {proc.returncode}",
            metadata={"returncode": proc.returncode},
        )

    def run_tests(self, target: str = "") -> ToolResult:
        argv = [sys.executable, "-m", "unittest"]
        if target:
            try:
                safe = self._resolve_safe(target)
                rel = self._rel(safe)
                argv.extend(["discover", "-s", rel, "-v"] if safe.is_dir() else [rel, "-v"])
            except SandboxSecurityError as exc:
                return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        else:
            test_dir = "tests" if (self.workspace / "tests").is_dir() else "."
            argv.extend(["discover", "-s", test_dir, "-p", "test*.py", "-v"])

        # Add workspace root to PYTHONPATH via env only for this subprocess
        env = _scrubbed_env()
        src_dir = self.workspace / "src"
        py_paths = [str(self.workspace)]
        if src_dir.is_dir():
            py_paths.insert(0, str(src_dir))
        env["PYTHONPATH"] = os.pathsep.join(py_paths)

        try:
            proc = subprocess.run(
                argv,
                cwd=str(self.workspace),
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout_sec,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                ok=False,
                output="",
                error=f"Tests timed out after {self.timeout_sec}s.",
                metadata={"timed_out": True},
            )
        except OSError as exc:
            return ToolResult(ok=False, output="", error=f"Failed to run tests: {exc}")

        combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
        ok = proc.returncode == 0
        return ToolResult(
            ok=ok,
            output=_truncate(combined) or f"(exit code {proc.returncode})",
            error=None if ok else f"Tests failed (exit code {proc.returncode})",
            metadata={"returncode": proc.returncode, "tests_passed": ok},
        )

    def run_command(self, command: str) -> ToolResult:
        try:
            argv = self._validate_command(command)
        except SandboxSecurityError as exc:
            return ToolResult(ok=False, output="", error=str(exc), blocked=True)
        return self._exec_subprocess(argv)

    def get_diff(self) -> tuple[str, int]:
        base_files = self._snapshot_files(self.baseline_dir)
        curr_files = self._snapshot_files(self.workspace)
        all_keys = sorted(set(base_files) | set(curr_files))
        chunks: list[str] = []
        changed_lines = 0

        for rel in all_keys:
            base_text = base_files[rel].read_text(encoding="utf-8", errors="replace").splitlines(True) if rel in base_files else []
            curr_text = curr_files[rel].read_text(encoding="utf-8", errors="replace").splitlines(True) if rel in curr_files else []
            if base_text == curr_text:
                continue
            diff = list(
                difflib.unified_diff(
                    base_text,
                    curr_text,
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                )
            )
            if diff:
                chunks.append("".join(diff))
                for line in diff:
                    if (line.startswith("+") and not line.startswith("+++")) or (
                        line.startswith("-") and not line.startswith("---")
                    ):
                        changed_lines += 1

        return "\n".join(chunks).strip(), changed_lines

    def changed_files(self) -> dict[str, str | None]:
        base_files = self._snapshot_files(self.baseline_dir)
        curr_files = self._snapshot_files(self.workspace)
        all_keys = sorted(set(base_files) | set(curr_files))
        changes: dict[str, str | None] = {}
        for rel in all_keys:
            base_content = base_files[rel].read_text(encoding="utf-8", errors="replace") if rel in base_files else None
            curr_content = curr_files[rel].read_text(encoding="utf-8", errors="replace") if rel in curr_files else None
            if base_content != curr_content:
                changes[rel] = curr_content
        return changes

    def apply_to_source(self) -> list[str]:
        applied: list[str] = []
        for rel, new_content in self.changed_files().items():
            dst = (self.source_repo / rel).resolve()
            dst.relative_to(self.source_repo)  # safety check
            if new_content is None:
                if dst.exists():
                    dst.unlink()
                    applied.append(f"deleted:{rel}")
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(new_content, encoding="utf-8")
                applied.append(f"updated:{rel}")
        return applied

    def cleanup(self) -> None:
        run_root = self.workspace_root / self.run_id
        if run_root.exists():
            shutil.rmtree(run_root, ignore_errors=True)
