from __future__ import annotations

import json
import subprocess
from unittest.mock import ANY

import pytest

from math_to_manim.config import RuntimeConfig
from math_to_manim.schemas import ConceptIntent, GeneratedCode, ManimSceneSpec, UserRequest


class FakeRunner:
    def __init__(self, payload: dict[str, object]):
        self.payload = payload
        self.calls: list[list[str]] = []
        self.kwargs: list[dict[str, object]] = []

    def __call__(self, cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        self.kwargs.append(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(self.payload), stderr="")


def test_codex_cli_provider_builds_exec_command_and_parses_generated_code() -> None:
    from math_to_manim.providers.codex_cli import CodexCliProvider

    payload = {
        "scene_name": "DemoScene",
        "code": "from manim import *\nclass DemoScene(Scene):\n    def construct(self):\n        self.wait()\n",
        "dependencies": ["manim"],
        "metadata": {"note": "from fake codex"},
    }
    runner = FakeRunner(payload)
    provider = CodexCliProvider(config=RuntimeConfig(codex_full_auto=True), runner=runner)
    spec = ManimSceneSpec(scene_name="DemoScene", code_requirements=["show a dot"])

    generated = provider.generate_code(spec)

    assert generated.scene_name == "DemoScene"
    assert generated.code.startswith("from manim import *")
    assert generated.metadata["runtime"] == "codex_cli"
    assert generated.metadata["file_path"] == "generated_scene.py"
    assert runner.calls == [["codex", "exec", "-"]]
    assert "Return only valid JSON" in runner.kwargs[0]["input"]
    assert "DemoScene" in runner.kwargs[0]["input"]


def test_codex_cli_provider_reads_subprocess_output_as_utf8() -> None:
    from math_to_manim.providers.codex_cli import CodexCliProvider

    payload = {
        "scene_name": "DemoScene",
        "code": "from manim import *\nclass DemoScene(Scene):\n    def construct(self):\n        self.wait()\n",
        "dependencies": ["manim"],
        "metadata": {},
    }
    runner = FakeRunner(payload)
    provider = CodexCliProvider(config=RuntimeConfig(), runner=runner)

    provider.generate_code(ManimSceneSpec(scene_name="DemoScene"))

    assert runner.calls == [["codex", "exec", "-"]]
    assert runner.kwargs[0]["encoding"] == "utf-8"
    assert runner.kwargs[0]["errors"] == "replace"


def test_codex_cli_provider_ignores_transcript_json_when_parsing_generated_code() -> None:
    from math_to_manim.providers.codex_cli import CodexCliProvider

    payload = {
        "scene_name": "DemoScene",
        "code": "from manim import *\nclass DemoScene(Scene):\n    def construct(self):\n        self.wait()\n",
        "dependencies": ["manim"],
        "metadata": {},
    }
    mixed_output = (
        json.dumps(payload)
        + "\nOpenAI Codex v0.130.0\nuser\nReturn {\"not\":\"the artifact\"}\ncodex\n"
        + json.dumps(payload)
    )
    runner = FakeRunner(payload)
    provider = CodexCliProvider(config=RuntimeConfig(), runner=runner)

    generated = provider._parse_generated_code(mixed_output)

    assert generated.scene_name == "DemoScene"


def test_codex_cli_provider_generates_typed_planning_artifact() -> None:
    from math_to_manim.providers.codex_cli import CodexCliProvider

    payload = {
        "primary_concept": "derivatives as slopes",
        "related_concepts": ["limits"],
        "prerequisites": ["functions", "slope"],
        "learning_objectives": ["Connect secant slopes to tangent slopes."],
        "misconceptions": ["The picture is not the proof."],
        "target_audience": "high_school",
        "metadata": {},
    }
    runner = FakeRunner(payload)
    provider = CodexCliProvider(config=RuntimeConfig(codegen_provider="codex-cli"), runner=runner)

    artifact = provider.run_artifact(
        agent_name="intent",
        instructions="Identify educational intent.",
        prompt=json.dumps({"prompt": "Explain derivatives as slopes"}),
        output_type=ConceptIntent,
    )

    assert artifact.primary_concept == "derivatives as slopes"
    assert artifact.metadata["runtime"] == "codex_cli"
    assert artifact.metadata["source_agent"] == "intent"
    assert "ConceptIntent" in runner.kwargs[0]["input"]


def test_manim_code_agent_routes_codegen_to_codex_provider_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    from math_to_manim.agents.codegen import ManimCodeAgent

    class StubProvider:
        def __init__(self, config: RuntimeConfig):
            self.config = config

        def generate_code(self, spec: ManimSceneSpec) -> GeneratedCode:
            return GeneratedCode(
                scene_name=spec.scene_name,
                code="from manim import *\nclass DemoScene(Scene):\n    def construct(self):\n        self.wait()\n",
                dependencies=["manim"],
                metadata={"runtime": "codex_cli", "file_path": "generated_scene.py"},
            )

    monkeypatch.setattr("math_to_manim.agents.codegen.CodexCliProvider", StubProvider)
    agent = ManimCodeAgent(RuntimeConfig(codegen_provider="codex-cli"))

    generated = agent.run(ManimSceneSpec(scene_name="DemoScene"))

    assert generated.metadata["runtime"] == "codex_cli"


def test_planning_agent_routes_to_codex_provider_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    from math_to_manim.agents.intent import IntentAgent

    class StubProvider:
        def __init__(self, config: RuntimeConfig):
            self.config = config

        def run_artifact(self, **kwargs: object) -> ConceptIntent:
            return ConceptIntent(
                primary_concept="codex planned concept",
                related_concepts=[],
                prerequisites=["visual model"],
                learning_objectives=["Show the concept visually."],
                misconceptions=[],
                target_audience="high_school",
                metadata={"runtime": "codex_cli", "source_agent": kwargs["agent_name"]},
            )

    monkeypatch.setattr("math_to_manim.providers.CodexCliProvider", StubProvider)
    agent = IntentAgent(RuntimeConfig(codegen_provider="codex-cli"))

    intent = agent.run(UserRequest(prompt="Explain derivatives as slopes", target_audience="high_school"))

    assert intent.primary_concept == "codex planned concept"
    assert intent.metadata["runtime"] == "codex_cli"
    assert intent.metadata["source_agent"] == "intent"


def test_runtime_config_reads_codex_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("M2M2_CODEGEN_PROVIDER", "codex-cli")
    monkeypatch.setenv("M2M2_CODEX_COMMAND", "codex-custom")
    monkeypatch.setenv("M2M2_CODEX_FULL_AUTO", "1")
    monkeypatch.setenv("M2M2_CODEX_TIMEOUT_SECONDS", "123")

    config = RuntimeConfig.from_env()

    assert config.codegen_provider == "codex-cli"
    assert config.codex_command == "codex-custom"
    assert config.codex_full_auto is True
    assert config.codex_timeout_seconds == 123
