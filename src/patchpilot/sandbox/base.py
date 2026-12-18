"""Sandbox interface and shared security helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from patchpilot.schemas import ToolResult


class SandboxSecurityError(PermissionError):
    """Raised when an agent tool call violates sandbox boundaries."""


class Sandbox(ABC):
    """Isolated execution environment scoped to a single agent run."""

    backend_name: str
    workspace: Path
    source_repo: Path

    @abstractmethod
    def setup(self) -> None:
        """Prepare an isolated copy of the repository."""

    @abstractmethod
    def list_files(self, subdir: str = ".") -> ToolResult:
        """List relative file paths inside the sandbox."""

    @abstractmethod
    def read_file(self, path: str, start_line: int = 1, end_line: int = 400) -> ToolResult:
        """Read a UTF-8 file inside the sandbox with line numbers."""

    @abstractmethod
    def search_code(self, query: str, glob: str = "*") -> ToolResult:
        """Case-insensitive substring search across files inside the sandbox."""

    @abstractmethod
    def write_file(self, path: str, content: str) -> ToolResult:
        """Write or overwrite a file inside the sandbox."""

    @abstractmethod
    def replace_in_file(self, path: str, old: str, new: str) -> ToolResult:
        """Replace exact target text inside a sandbox file."""

    @abstractmethod
    def delete_file(self, path: str, approved: bool = False) -> ToolResult:
        """Delete a file inside the sandbox (requires HITL approval)."""

    @abstractmethod
    def run_tests(self, target: str = "") -> ToolResult:
        """Run the test suite inside the sandbox."""

    @abstractmethod
    def run_command(self, command: str) -> ToolResult:
        """Run a safe, allowlisted command inside the sandbox (shell=False)."""

    @abstractmethod
    def get_diff(self) -> tuple[str, int]:
        """Return (unified_diff, changed_lines_count) relative to baseline."""

    @abstractmethod
    def changed_files(self) -> dict[str, str | None]:
        """Return mapping of relative path -> new content (or None if deleted)."""

    @abstractmethod
    def apply_to_source(self) -> list[str]:
        """Apply verified sandbox edits back to the original repository."""

    @abstractmethod
    def cleanup(self) -> None:
        """Remove temporary workspace resources if appropriate."""
