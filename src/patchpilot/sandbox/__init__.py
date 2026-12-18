"""Sandbox factory."""

from __future__ import annotations

from pathlib import Path

from patchpilot.sandbox.base import Sandbox
from patchpilot.sandbox.docker_sandbox import DockerSandbox
from patchpilot.sandbox.local import LocalIsolatedSandbox


def create_sandbox(
    backend: str,
    source_repo: Path,
    workspace_root: Path,
    run_id: str,
    timeout_sec: int = 15,
) -> Sandbox:
    normalized = backend.strip().lower()
    if normalized == "docker":
        return DockerSandbox(source_repo, workspace_root, run_id, timeout_sec=timeout_sec)
    if normalized == "local":
        return LocalIsolatedSandbox(source_repo, workspace_root, run_id, timeout_sec=timeout_sec)
    raise ValueError(f"Unsupported sandbox backend: {backend!r} (expected 'local' or 'docker').")


__all__ = ["Sandbox", "LocalIsolatedSandbox", "DockerSandbox", "create_sandbox"]
