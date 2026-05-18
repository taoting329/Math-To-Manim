from __future__ import annotations

import os

from math_to_manim.config import RuntimeConfig


def test_runtime_config_loads_local_env_file(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("M2M2_MODEL", raising=False)
    monkeypatch.delenv("M2M2_RUNS_DIR", raising=False)
    (tmp_path / ".env").write_text("M2M2_MODEL=test-model\nM2M2_RUNS_DIR=custom-runs\n", encoding="utf-8")

    config = RuntimeConfig.from_env()

    assert config.model == "test-model"
    assert str(config.runs_dir) == "custom-runs"


def test_runtime_config_defaults_codex_command_for_platform(monkeypatch) -> None:
    monkeypatch.delenv("M2M2_CODEX_COMMAND", raising=False)

    config = RuntimeConfig.from_env()

    assert config.codex_command == ("codex.cmd" if os.name == "nt" else "codex")
