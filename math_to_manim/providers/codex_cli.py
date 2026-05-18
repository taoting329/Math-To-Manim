"""Codex CLI provider for subscription-authenticated code generation."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import ValidationError

from math_to_manim.config import RuntimeConfig
from math_to_manim.schemas import GeneratedCode, ManimSceneSpec
from math_to_manim.schemas.base import ArtifactModel

Runner = Callable[..., subprocess.CompletedProcess[str]]
ArtifactT = TypeVar("ArtifactT", bound=ArtifactModel)


class CodexCliProvider:
    """Generate Manim artifacts through the locally authenticated Codex CLI.

    This provider intentionally talks to `codex exec` instead of the OpenAI API,
    so it can use a user's Codex subscription/OAuth login when that CLI is ready.
    """

    def __init__(self, config: RuntimeConfig | None = None, runner: Runner | None = None):
        self.config = config or RuntimeConfig.from_env()
        self._runner = runner or subprocess.run

    def generate_code(self, spec: ManimSceneSpec) -> GeneratedCode:
        """Generate a complete `GeneratedCode` artifact from a scene spec."""

        prompt = self._build_codegen_prompt(spec)
        raw = self._run_codex(prompt)
        generated = self._parse_generated_code(raw)
        metadata = dict(generated.metadata or {})
        metadata.update(
            {
                "runtime": "codex_cli",
                "provider": "codex-cli",
                "codex_command": self.config.codex_command,
                "source_agent": "codegen",
            }
        )
        metadata.setdefault("file_path", "generated_scene.py")
        return generated.model_copy(update={"metadata": metadata})

    def repair_code(self, spec: ManimSceneSpec, generated: GeneratedCode, failure: str) -> GeneratedCode:
        """Repair generated Manim code using Codex CLI."""

        prompt = self._build_repair_prompt(spec, generated, failure)
        raw = self._run_codex(prompt)
        repaired = self._parse_generated_code(raw)
        metadata = dict(repaired.metadata or {})
        metadata.update(
            {
                "runtime": "codex_cli",
                "provider": "codex-cli",
                "codex_command": self.config.codex_command,
                "source_agent": "repair",
                "repair_of": generated.scene_name,
            }
        )
        metadata.setdefault("file_path", generated.metadata.get("file_path", "generated_scene.py"))
        return repaired.model_copy(update={"metadata": metadata})

    def run_artifact(
        self,
        *,
        agent_name: str,
        instructions: str,
        prompt: str,
        output_type: type[ArtifactT],
    ) -> ArtifactT:
        """Generate a typed planning artifact through Codex CLI."""

        raw = self._run_codex(
            self._build_artifact_prompt(
                agent_name=agent_name,
                instructions=instructions,
                prompt=prompt,
                output_type=output_type,
            )
        )
        artifact = None
        last_error: ValidationError | None = None
        for payload in _extract_json_objects(raw):
            try:
                artifact = output_type.model_validate(payload)
                break
            except ValidationError as exc:
                last_error = exc
        if artifact is None:
            details = f": {last_error}" if last_error is not None else ""
            raise RuntimeError(
                f"Codex CLI returned no JSON object matching {output_type.__name__}{details}. Output tail:\n{raw[-2000:]}"
            )
        metadata = dict(getattr(artifact, "metadata", {}) or {})
        metadata.update(
            {
                "runtime": "codex_cli",
                "provider": "codex-cli",
                "codex_command": self.config.codex_command,
                "source_agent": agent_name,
            }
        )
        return artifact.model_copy(update={"metadata": metadata})

    def _run_codex(self, prompt: str) -> str:
        cmd = [self.config.codex_command, "exec", "-"]
        try:
            completed = self._runner(
                cmd,
                cwd=str(self.config.codex_workdir) if self.config.codex_workdir else None,
                text=True,
                encoding="utf-8",
                errors="replace",
                input=prompt,
                capture_output=True,
                timeout=self.config.codex_timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"Codex CLI command not found: {self.config.codex_command!r}. Install/login with Codex first."
            ) from exc
        if completed.returncode != 0:
            raise RuntimeError(
                "Codex CLI generation failed\n"
                f"command: {' '.join(cmd[:3])}\n"
                f"exit_code: {completed.returncode}\n"
                f"stderr:\n{(completed.stderr or '')[-4000:]}\n"
                f"stdout:\n{(completed.stdout or '')[-2000:]}"
            )
        return completed.stdout or ""

    def _parse_generated_code(self, text: str) -> GeneratedCode:
        for payload in _extract_json_objects(text):
            try:
                return GeneratedCode.model_validate(payload)
            except ValidationError:
                continue
        raise RuntimeError(f"Codex CLI returned no JSON object matching GeneratedCode. Output tail:\n{text[-2000:]}")

    def _build_codegen_prompt(self, spec: ManimSceneSpec) -> str:
        return (
            "You are the M2M2 Manim code generation provider running through Codex CLI.\n"
            "Return only valid JSON matching the GeneratedCode artifact shape. No Markdown fences.\n"
            "Required JSON keys: scene_name, code, dependencies, metadata.\n"
            "The code must be complete runnable Manim Community Edition Python.\n"
            "It must import `from manim import *`, define exactly the requested scene class, avoid network/file IO, "
            "avoid external assets, and preserve the educational visual intent.\n"
            "For Manim CE camera changes, use self.move_camera(...), self.set_camera_orientation(...), "
            "or begin_ambient_camera_rotation(...); do not call .animate on self.camera.\n"
            "Scene spec JSON:\n"
            f"{json.dumps(spec.to_public_dict(), indent=2)}"
        )

    def _build_repair_prompt(self, spec: ManimSceneSpec, generated: GeneratedCode, failure: str) -> str:
        return (
            "You are the M2M2 Manim repair provider running through Codex CLI.\n"
            "Return only valid JSON matching the GeneratedCode artifact shape. No Markdown fences.\n"
            "Repair the complete code file while preserving scene intent and scene class name.\n"
            "Make surgical fixes for the traceback first; avoid network/file IO and external assets.\n"
            "For Manim CE camera changes, use self.move_camera(...), self.set_camera_orientation(...), "
            "or begin_ambient_camera_rotation(...); do not call .animate on self.camera.\n"
            "Repair input JSON:\n"
            f"{json.dumps({'scene_spec': spec.to_public_dict(), 'generated_code': generated.to_public_dict(), 'failure': failure[-8000:]}, indent=2)}"
        )

    def _build_artifact_prompt(
        self,
        *,
        agent_name: str,
        instructions: str,
        prompt: str,
        output_type: type[ArtifactT],
    ) -> str:
        return (
            f"You are the M2M2 {agent_name} provider running through Codex CLI.\n"
            f"{instructions}\n"
            f"Return only valid JSON matching the {output_type.__name__} artifact shape. No Markdown fences.\n"
            "Use exactly the schema below: fields not listed are forbidden; required fields must be present.\n"
            f"{json.dumps(output_type.model_json_schema(), indent=2)}\n"
            "Input JSON:\n"
            f"{prompt}"
        )


def _extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first complete JSON object from Codex stdout."""

    for payload in _extract_json_objects(text):
        return payload
    raise RuntimeError(f"Codex CLI did not return a JSON object. Output tail:\n{text.strip()[-2000:]}")


def _extract_json_objects(text: str) -> list[dict[str, Any]]:
    """Extract complete JSON objects from mixed Codex stdout."""

    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`").strip()
        if stripped.startswith("json"):
            stripped = stripped[4:].strip()
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    index = 0
    while index < len(stripped):
        start = stripped.find("{", index)
        if start == -1:
            break
        try:
            parsed, offset = decoder.raw_decode(stripped[start:])
        except json.JSONDecodeError:
            index = start + 1
            continue
        if isinstance(parsed, dict):
            objects.append(parsed)
        index = start + max(offset, 1)
    return objects
