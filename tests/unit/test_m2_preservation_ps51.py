"""Regression tests for Windows PowerShell 5.1 compatibility in m2_preservation.ps1."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
M2_PRESERVATION_SCRIPT = ROOT / "scripts" / "m2_preservation.ps1"


def test_m2_preservation_avoids_ps7_only_convert_to_hex_string() -> None:
    """m2_preservation.ps1 must stay compatible with Windows PowerShell 5.1."""
    content = M2_PRESERVATION_SCRIPT.read_text(encoding="utf-8")

    assert "[Convert]::ToHexString" not in content
    assert "[BitConverter]::ToString" in content
    assert ".Replace('-', '')" in content
    assert "$hasher.Dispose()" in content
