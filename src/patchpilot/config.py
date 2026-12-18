"""Runtime configuration loaded from environment variables with safe defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv_if_present(path: Path = Path(".env")) -> None:
    if not path.is_file():
        return
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            os.environ.setdefault(key, val)
    except OSError:
        pass


@dataclass
class Settings:
    provider: str = "mock"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-3-5-sonnet-latest"
    sandbox_backend: str = "local"
    max_steps: int = 12
    max_tokens: int = 60000
    cmd_timeout_sec: int = 15
    data_dir: Path = field(default_factory=lambda: Path(".patchpilot"))
    project_root: Path = field(default_factory=lambda: Path(__file__).resolve().parents[2])

    @classmethod
    def from_env(cls, project_root: Path | None = None) -> "Settings":
        root = project_root or Path(__file__).resolve().parents[2]
        _load_dotenv_if_present(root / ".env")
        data_dir_raw = os.getenv("PATCHPILOT_DATA_DIR", ".patchpilot")
        data_dir = Path(data_dir_raw)
        if not data_dir.is_absolute():
            data_dir = root / data_dir
        return cls(
            provider=os.getenv("PATCHPILOT_PROVIDER", "mock").strip().lower(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
            anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-3-5-sonnet-latest").strip(),
            sandbox_backend=os.getenv("PATCHPILOT_SANDBOX", "local").strip().lower(),
            max_steps=int(os.getenv("PATCHPILOT_MAX_STEPS", "12")),
            max_tokens=int(os.getenv("PATCHPILOT_MAX_TOKENS", "60000")),
            cmd_timeout_sec=int(os.getenv("PATCHPILOT_CMD_TIMEOUT", "15")),
            data_dir=data_dir,
            project_root=root,
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "patchpilot.db"

    @property
    def traces_dir(self) -> Path:
        return self.data_dir / "traces"

    @property
    def workspaces_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def benchmarks_dir(self) -> Path:
        return self.project_root / "evals" / "benchmarks"

    @property
    def eval_results_dir(self) -> Path:
        return self.project_root / "evals" / "results"
