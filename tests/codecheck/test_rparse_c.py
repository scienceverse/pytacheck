"""Tests for the optional C R-parser validator (``_rparse_c``) and pure-Python fallback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from metacheck.codecheck import _rparse

CORPUS = Path(__file__).resolve().parent / "fixtures" / "rparse_corpus.json"


def test_c_validator_matches_python_on_full_corpus() -> None:
    """Every case in the 1,127-case adversarial corpus gets the exact same verdict."""
    c_mod = _rparse._c_validator()
    if c_mod is None:
        pytest.skip("_rparse_c C extension not compiled")

    cases = json.loads(CORPUS.read_text(encoding="utf-8"))
    assert len(cases) > 1000
    c_hits = 0
    for i, (lines, expected) in enumerate(cases):
        raw = _rparse._source_bytes(lines)
        c_ok = c_mod.is_valid(raw) if lines else 1
        if c_ok:
            c_hits += 1
            assert expected is None, (
                f"C falsely accepted invalid R case #{i}: expected {expected!r}"
            )
        got = _rparse.parse_error(lines, engine="python")
        assert got == expected, f"parse_error mismatch on case #{i}"
    # C fast path should handle the vast majority of valid corpus scripts directly
    assert c_hits >= 250


def test_pure_python_fallback_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """``METACHECK_R_PARSER=pure-python`` disables the C fast path cleanly."""
    prev = _rparse._C_VALIDATOR
    monkeypatch.setenv("METACHECK_R_PARSER", "pure-python")
    _rparse._C_VALIDATOR = False
    try:
        assert _rparse._c_validator() is None
        assert _rparse.parse_error(["x <- 1 + 2"], engine="python") is None
        err = _rparse.parse_error(["x <- (1 + )"], engine="python")
        assert err is not None and "unexpected ')'" in err
    finally:
        monkeypatch.delenv("METACHECK_R_PARSER", raising=False)
        _rparse._C_VALIDATOR = prev
