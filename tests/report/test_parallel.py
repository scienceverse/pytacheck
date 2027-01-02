"""Tests for DAG-based concurrent execution in ``report_module_run()`` and ``report()``."""

from __future__ import annotations

import re
import threading
import time
import warnings
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.core.scope import counting
from metacheck.module import ModuleOutput, _builtin_names, get_prev_outputs, module
from metacheck.report.report import (
    _BUILTIN_MODULE_DEPS,
    module_report,
    report,
    report_module_run,
)
from metacheck.utils import local_options


@pytest.fixture(autouse=True)
def _disable_mutation_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI sets METACHECK_CHECK_MUTATION=1, which forces report_module_run() and run_modules() serial."""
    monkeypatch.delenv("METACHECK_CHECK_MUTATION", raising=False)
    monkeypatch.delenv("PYTACHECK_CHECK_MUTATION", raising=False)


_PSYCHSCI = Path("upstream/metacheck/tests/testthat/fixtures/psychsci")
_OFFLINE_CHAIN = [
    "prereg_check",
    "funding_check",
    "coi_check",
    "power",
    "stat_check",
    "stat_p_exact",
    "stat_p_nonsig",
    "stat_effect_size",
    "marginal",
    "ref_replication",
    "ref_retraction",
    "ref_summary",
    "ref_consistency",
    "ref_miscitation",
    "ethics_check",
    "open_practices",
    "all_p_values",
    "all_urls",
    "figure_table_refs",
]


def _assert_report_outputs_equal(a: Any, b: Any) -> None:
    assert list(a.keys()) == list(b.keys())
    for k in a:
        ma: ModuleOutput = a[k]
        mb: ModuleOutput = b[k]
        assert ma.module == mb.module, k
        assert ma.title == mb.title, k
        assert ma.section == mb.section, k
        assert ma.traffic_light == mb.traffic_light, k
        assert ma.summary_text == mb.summary_text, k
        assert module_report(ma) == module_report(mb), k
        if isinstance(ma.table, pd.DataFrame):
            assert isinstance(mb.table, pd.DataFrame), k
            pd.testing.assert_frame_equal(ma.table, mb.table, check_like=False)
        else:
            assert ma.table == mb.table, k
        if isinstance(ma.summary_table, pd.DataFrame):
            assert isinstance(mb.summary_table, pd.DataFrame), k
            pd.testing.assert_frame_equal(ma.summary_table, mb.summary_table, check_like=False)
        else:
            assert ma.summary_table == mb.summary_table, k


def test_builtin_module_deps_complete_and_accurate() -> None:
    """Every built-in module is declared and every ``get_prev_outputs()`` edge is listed."""
    builtins = set(_builtin_names())
    assert set(_BUILTIN_MODULE_DEPS) == builtins

    modules_dir = Path(pc.__file__).resolve().parent / "modules"
    call_re = re.compile(r'get_prev_outputs\(\s*["\']([a-z0-9_]+)["\']')
    upstream_re = re.compile(r'upstream\(\s*["\']([a-z0-9_]+)["\']')

    for name in sorted(builtins):
        src = (modules_dir / f"{name}.py").read_text(encoding="utf-8")
        found = set(call_re.findall(src)) | set(upstream_re.findall(src))
        # Modules that loop over a tuple of module names (e.g. ethics_check)
        if name == "ethics_check":
            found |= {
                "power",
                "stat_p_exact",
                "stat_check",
                "repo_check",
                "data_check",
                "prereg_check",
            }
        missing = found - _BUILTIN_MODULE_DEPS[name]
        assert not missing, (
            f"{name} reads {missing} via get_prev_outputs() but not in _BUILTIN_MODULE_DEPS"
        )


def test_parallel_matches_serial_single_paper() -> None:
    paper = pc.read(_PSYCHSCI / "0956797613520608.json")
    serial = report_module_run(paper, _OFFLINE_CHAIN, parallel=False)
    par = report_module_run(paper, _OFFLINE_CHAIN, parallel=4)
    _assert_report_outputs_equal(serial, par)

    with local_options({"metacheck.parallel": True}):
        opt_par = report_module_run(paper, _OFFLINE_CHAIN)
    _assert_report_outputs_equal(serial, opt_par)


def test_parallel_matches_serial_paper_list() -> None:
    papers = pc.read(
        [
            _PSYCHSCI / "0956797613520608.json",
            _PSYCHSCI / "0956797614522816.json",
        ]
    )
    mods = [
        "marginal",
        "stat_check",
        "stat_p_exact",
        "ref_replication",
        "ref_retraction",
        "ref_summary",
        "ethics_check",
    ]
    serial = report_module_run(papers, mods, parallel=False)
    par = report_module_run(papers, mods, parallel=4)
    _assert_report_outputs_equal(serial, par)


def test_parallel_builds_doc_and_ref_table_once() -> None:
    paper = pc.read(_PSYCHSCI / "0956797613520608.json")
    mods = [
        "marginal",
        "stat_check",
        "stat_p_exact",
        "coi_check",
        "funding_check",
        "ref_replication",
        "ref_retraction",
        "ref_summary",
    ]
    with counting() as counts:
        report_module_run(paper, mods, parallel=4)
    # the sentences, and the sentences with the rows of the tables
    assert counts["doc_builds"] == 2
    assert counts["ref_table_builds"] == 1


def test_parallel_report_html_matches_serial(tmp_path: Path) -> None:
    paper = pc.demopaper()
    mods = [
        "marginal",
        "stat_check",
        "stat_p_exact",
        "ref_replication",
        "ref_retraction",
        "ref_summary",
    ]
    f_ser = tmp_path / "serial.html"
    f_par = tmp_path / "parallel.html"
    out_ser = report(paper, mods, output_file=f_ser, parallel=False)
    out_par = report(paper, mods, output_file=f_par, parallel=True)
    _assert_report_outputs_equal(out_ser, out_par)
    assert f_ser.read_text(encoding="utf-8") == f_par.read_text(encoding="utf-8")


def test_parallel_error_handling_and_barrier(test_module: Any) -> None:
    paper = pc.demopaper()

    @module(title="Custom reader", keywords=["general"])
    def custom_reader(p: Any) -> dict[str, Any]:
        prev = get_prev_outputs("marginal", "table")
        n = 0 if prev is None else len(prev)
        return {
            "summary_text": f"saw {n} marginal rows",
            "traffic_light": "info",
            "summary_table": pd.DataFrame({"paper_id": [p.paper_id], "seen_marginal": [n]}),
        }

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        serial = report_module_run(
            paper, ["marginal", test_module("rp_error"), custom_reader], parallel=False
        )
        par = report_module_run(
            paper, ["marginal", test_module("rp_error"), custom_reader], parallel=4
        )
    _assert_report_outputs_equal(serial, par)

    # PaperList first-module failure propagates identically
    papers = pc.read(
        [
            _PSYCHSCI / "0956797613520608.json",
            _PSYCHSCI / "0956797614522816.json",
        ]
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        serial_pl = report_module_run(papers, [test_module("rp_error"), "marginal"], parallel=False)
        par_pl = report_module_run(papers, [test_module("rp_error"), "marginal"], parallel=4)
    _assert_report_outputs_equal(serial_pl, par_pl)


def test_parallel_overlaps_io_and_respects_dag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Independent modules overlap while dependent ``ref_summary`` waits for its upstreams."""
    import metacheck.report.report as rep

    paper = pc.demopaper()
    lock = threading.Lock()
    events: dict[str, tuple[float, float]] = {}
    seen_by_summary: dict[str, Any] = {}

    def fake_module_run(op: Any, mod: Any, **kwargs: Any) -> ModuleOutput:
        name = str(mod)
        t0 = time.perf_counter()
        if name == "ref_summary":
            assert isinstance(op, ModuleOutput)
            prev = dict(op.prev_outputs)
            prev[op.module] = op
            seen_by_summary["keys"] = sorted(prev.keys())
            time.sleep(0.02)
        else:
            time.sleep(0.12)
        t1 = time.perf_counter()
        with lock:
            events[name] = (t0, t1)
        p = op.paper if isinstance(op, ModuleOutput) else op
        st = pd.DataFrame({"paper_id": pd.Series([p.paper_id], dtype="string"), f"{name}_ok": [1]})
        return ModuleOutput(
            module=name,
            title=name,
            section="general",
            traffic_light="green",
            summary_text=f"{name} ok",
            summary_table=st,
            paper=p,
        )

    monkeypatch.setattr(rep, "module_run", fake_module_run)
    mods = ["marginal", "stat_check", "ref_replication", "ref_retraction", "ref_summary"]

    t_start = time.perf_counter()
    out = report_module_run(paper, mods, parallel=4)
    elapsed = time.perf_counter() - t_start

    # 4 independent 0.12s tasks + 1 dependent 0.02s task should finish in ~0.14s, well under 0.45s
    assert elapsed < 0.45, f"expected concurrent execution, took {elapsed:.3f}s"
    assert seen_by_summary["keys"] == ["ref_replication", "ref_retraction"]
    # ref_summary must have started strictly after both upstreams finished
    assert events["ref_summary"][0] >= events["ref_replication"][1] - 1e-6
    assert events["ref_summary"][0] >= events["ref_retraction"][1] - 1e-6
    # Deterministic final summary_table has all 5 columns in input order
    st = out["ref_summary"].summary_table
    assert st is not None
    assert list(st.columns) == [
        "paper_id",
        "marginal_ok",
        "stat_check_ok",
        "ref_replication_ok",
        "ref_retraction_ok",
        "ref_summary_ok",
    ]


def test_invalid_parallel_value_raises() -> None:
    paper = pc.demopaper()
    with pytest.raises(ValueError, match="parallel"):
        report_module_run(paper, ["marginal"], parallel=0)
    with pytest.raises(ValueError, match="parallel"):
        report_module_run(paper, ["marginal"], parallel=-2)
    with pytest.raises(ValueError, match="parallel"):
        report_module_run(paper, ["marginal"], parallel="invalid")


def test_builtin_network_and_llm_sets_match_module_metadata() -> None:
    from metacheck.module import module_find
    from metacheck.report.report import _BUILTIN_LLM_MODULES, _BUILTIN_NETWORK_MODULES

    builtins = set(_builtin_names())
    assert builtins >= _BUILTIN_NETWORK_MODULES
    assert builtins >= _BUILTIN_LLM_MODULES
    for name in sorted(builtins):
        reqs = set(module_find(name).requires)
        if "network" in reqs:
            assert name in _BUILTIN_NETWORK_MODULES, f"{name} requires network"
        if "llm" in reqs:
            assert name in _BUILTIN_LLM_MODULES, f"{name} requires llm"


def test_parallel_auto_resolves_serial_offline_and_parallel_online() -> None:
    from metacheck.report.report import _resolve_workers

    # Pure offline chain stays serial under auto (prereg_check is network, power is LLM)
    pure_offline = [m for m in _OFFLINE_CHAIN if m not in ("prereg_check", "power")]
    assert _resolve_workers("auto", pure_offline, pure_offline, {}) == 1
    # Including a network or LLM module with independent peers enables auto-parallelism
    assert _resolve_workers("auto", _OFFLINE_CHAIN, _OFFLINE_CHAIN, {}) >= 4
    # Single module or linear chain stays serial even when online
    assert _resolve_workers("auto", ["repo_check"], ["repo_check"], {}) == 1
    assert (
        _resolve_workers("auto", ["repo_check", "code_check"], ["repo_check", "code_check"], {})
        == 1
    )
    # Online + independent modules automatically enable parallelism
    assert (
        _resolve_workers(
            "auto",
            ["repo_check", "peer_review", "marginal"],
            ["repo_check", "peer_review", "marginal"],
            {},
        )
        >= 4
    )
    # local_only=True suppresses network auto-parallelism on repo_check
    assert (
        _resolve_workers(
            "auto",
            ["repo_check", "marginal"],
            ["repo_check", "marginal"],
            {"repo_check": {"local_only": True}},
        )
        == 1
    )
    # Explicit boolean / integer overrides
    assert (
        _resolve_workers(False, ["repo_check", "peer_review"], ["repo_check", "peer_review"], {})
        == 1
    )
    assert _resolve_workers(3, ["marginal", "stat_check"], ["marginal", "stat_check"], {}) == 3


def test_report_module_run_auto_overlaps_online_and_coalesces_gets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    import respx

    import metacheck.report.report as rep
    from metacheck import http

    paper = pc.demopaper()
    barrier = threading.Barrier(2)
    http_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={"ok": True, "calls": http_calls})

    def fake_module_run(op: Any, mod: Any, **kwargs: Any) -> ModuleOutput:
        name = str(mod)
        if name in ("repo_check", "peer_review"):
            barrier.wait(timeout=5)
            resp = http.request("GET", "https://example.org/shared-paper-meta")
            assert resp is not None and resp.status_code == 200
        p = op.paper if isinstance(op, ModuleOutput) else op
        return ModuleOutput(
            module=name,
            title=name,
            section="general",
            traffic_light="green",
            summary_text=f"{name} ok",
            paper=p,
        )

    monkeypatch.setattr(rep, "module_run", fake_module_run)
    with respx.mock() as router:
        router.get("https://example.org/shared-paper-meta").mock(side_effect=handler)
        # Default parallel="auto" must overlap repo_check and peer_review AND coalesce GETs
        out = report_module_run(paper, ["repo_check", "peer_review", "marginal"])

    assert list(out.keys()) == ["repo_check", "peer_review", "marginal"]
    assert http_calls == 1


def test_run_modules_parallel_matches_serial_and_handles_errors(test_module: Any) -> None:
    from metacheck.provenance import run_modules

    paper = pc.read(_PSYCHSCI / "0956797613520608.json")
    mods = [
        ("marginal", {}),
        ("stat_check", {}),
        ("stat_p_exact", {}),
        ("ref_replication", {}),
        ("ref_retraction", {}),
        ("ref_summary", {}),
    ]
    serial = run_modules(paper, mods, parallel=False)
    par = run_modules(paper, mods, parallel=4)
    assert [m.module for m in serial] == [m.module for m in par]
    for a, b in zip(serial, par, strict=True):
        assert a.traffic_light == b.traffic_light
        assert a.summary_text == b.summary_text
        if isinstance(a.table, pd.DataFrame) and isinstance(b.table, pd.DataFrame):
            pd.testing.assert_frame_equal(a.table, b.table)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        err_ser = run_modules(
            paper, [("marginal", {}), (test_module("rp_error"), {})], parallel=False
        )
        err_par = run_modules(paper, [("marginal", {}), (test_module("rp_error"), {})], parallel=2)
    assert [m.traffic_light for m in err_par] == [m.traffic_light for m in err_ser]
    assert err_par[1].traffic_light == "fail"


def test_cli_parallel_and_serial_flags() -> None:
    from metacheck.cli import _parse_parallel, build_parser

    assert _parse_parallel(None) is None
    assert _parse_parallel("auto") == "auto"
    assert _parse_parallel("on") is True
    assert _parse_parallel("off") is False
    assert _parse_parallel("0") is False
    assert _parse_parallel("6") == 6
    with pytest.raises(SystemExit):
        _parse_parallel("-1")
    with pytest.raises(SystemExit):
        _parse_parallel("bogus")

    parser = build_parser()
    ns_run = parser.parse_args(["run", "paper.json", "--parallel", "4"])
    assert ns_run.parallel == "4" and ns_run.serial is False
    ns_ser = parser.parse_args(["report", "paper.json", "--serial"])
    assert ns_ser.serial is True


@pytest.mark.parametrize("parallel_mode", [False, 2, "auto"])
def test_qualified_builtin_names_preserve_parallel_dependencies(
    parallel_mode: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``["metacheck::codebook_check", "scale_check"]`` must chain codebook_check -> scale_check in all modes."""
    from metacheck.modules import codebook_check as cb_mod
    from metacheck.modules import scale_check as sc_mod

    cb_calls = 0
    real_cb = cb_mod.codebook_check

    def spy_cb(paper: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal cb_calls
        cb_calls += 1
        return {
            "scales_extracted": True,
            "scale_groups": pd.DataFrame(),
            "scale_report": [],
            "scales_osd": [],
            "scale_unassigned": pd.DataFrame(),
            "scale_groups_dropped": pd.DataFrame(),
            "traffic_light": "na",
            "summary_text": "none",
        }

    monkeypatch.setattr(cb_mod, "codebook_check", spy_cb)
    # Re-resolve through module_find (decorated func reference on module attr)
    from metacheck.module import ModuleSpec, module_find, spec_of

    orig_find = module_find
    orig_spec = spec_of(real_cb)
    assert isinstance(orig_spec, ModuleSpec)
    spy_spec = ModuleSpec(**{**orig_spec.__dict__, "func": spy_cb})
    monkeypatch.setattr(
        "metacheck.module.module_find",
        lambda name: (
            spy_spec if name in ("codebook_check", "metacheck::codebook_check") else orig_find(name)
        ),
    )

    paper = pc.test_paper(["No repos."])
    out = report_module_run(
        paper,
        ["metacheck::codebook_check", "scale_check"],
        args={"metacheck::codebook_check": {"extract_scales": True, "local_only": True}},
        parallel=parallel_mode,
    )
    assert "scale_check" in out
    assert cb_calls == 1, f"codebook_check ran {cb_calls} times under parallel={parallel_mode!r}"
    assert sc_mod is not None
