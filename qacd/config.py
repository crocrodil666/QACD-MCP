"""Runtime configuration. Secrets come from the environment only."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


@dataclass
class Settings:
    service_name: str = "qacd-mcp"
    title: str = "Quantum Agentic Cybernetic Decryption"
    version: str = "0.1.0"
    publisher: str = "OneNess Technologies"
    host: str = "0.0.0.0"
    port: int = 8000
    mcp_path: str = "/mcp"
    data_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("QACD_DATA_DIR", "./data")))
    # Per the QACD brief the MCP endpoint is anonymous by default; setting a
    # token enables bearer auth for deployments that want it.
    auth_token: str = field(default_factory=lambda: os.environ.get("MCP_AUTH_TOKEN", ""))
    base_url: str = field(default_factory=lambda: os.environ.get(
        "OLLAMA_BASE_URL", "https://ollama.com").rstrip("/"))
    api_key: str = field(default_factory=lambda: os.environ.get("OLLAMA_API_KEY", ""))
    model_a: str = field(default_factory=lambda: os.environ.get(
        "MODEL_A", "deepseek-v4.1-flash:cloud"))
    model_b: str = field(default_factory=lambda: os.environ.get(
        "MODEL_B", "glm-5.3-flash:cloud"))
    workers_per_model: int = field(default_factory=lambda: _int("WORKERS_PER_MODEL", 5))
    max_per_model: int = field(default_factory=lambda: _int("MAX_WORKERS_PER_MODEL", 50))
    max_total: int = field(default_factory=lambda: _int("MAX_TOTAL_WORKERS", 100))
    model_timeout_s: float = field(default_factory=lambda: float(
        os.environ.get("OLLAMA_TIMEOUT_S", "120")))
    seed: int = field(default_factory=lambda: _int("QACD_SEED", 20261203))

    @property
    def db_path(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / "qacd.sqlite3"

    @property
    def llm_ready(self) -> bool:
        return bool(self.api_key)

    def public(self) -> dict:
        return {
            "service": self.service_name,
            "title": self.title,
            "version": self.version,
            "model_a": self.model_a,
            "model_b": self.model_b,
            "base_url": self.base_url,
            "key_present": bool(self.api_key),
            "workers_per_model": self.workers_per_model,
            "max_total": self.max_total,
            "seed": self.seed,
        }


_SETTINGS: Settings | None = None


def get_settings() -> Settings:
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = Settings()
    return _SETTINGS
