"""Explicit non-production process runners for provider parser tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from sandbox.native_agent_executor import NativeAgentExecution


def _resolve_local_cli_command(command: list[str], environment: object) -> list[str]:
    """Run Python-shebang fake CLI scripts via sys.executable so noexec /tmp cannot block tests."""
    if not command:
        return command
    head = str(command[0])
    candidate = Path(head)
    resolved = candidate if candidate.is_file() else None
    if resolved is None:
        path_env = environment.get("PATH") if isinstance(environment, dict) else None
        if isinstance(path_env, str):
            for entry in path_env.split(os.pathsep):
                if not entry:
                    continue
                probe = Path(entry) / head
                if probe.is_file():
                    resolved = probe
                    break
        if resolved is None:
            found = shutil.which(head, path=path_env if isinstance(path_env, str) else None)
            if found is not None:
                resolved = Path(found)
    if resolved is None:
        return command
    try:
        with resolved.open("r", encoding="utf-8", errors="ignore") as stream:
            first_line = stream.readline()
    except OSError:
        return command
    if first_line.startswith("#!") and "python" in first_line.lower():
        return [sys.executable, str(resolved), *command[1:]]
    return command


class LocalNativeAgentRunner:
    """Run local fake CLIs only when a test explicitly injects this double."""

    def run(self, **kwargs: object) -> NativeAgentExecution:
        command = kwargs["command"]
        prompt = kwargs["prompt"]
        workspace = kwargs["workspace"]
        artifact_root = kwargs["artifact_root"]
        environment = kwargs["environment"]
        timeout_seconds = kwargs["timeout_seconds"]
        assert isinstance(command, list)
        assert prompt is None or isinstance(prompt, str)
        assert isinstance(artifact_root, Path)
        resolved_command = _resolve_local_cli_command(command, environment)
        manifest_path = artifact_root / "native-isolation-manifest.json"
        artifact_root.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps({"execution_backend": "test-local-runner"}), encoding="utf-8"
        )
        completed = subprocess.run(
            resolved_command,
            input=prompt,
            stdin=subprocess.DEVNULL if prompt is None else None,
            cwd=workspace.repo_path,
            env=dict(environment),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        return NativeAgentExecution(completed, "completed", manifest_path)
