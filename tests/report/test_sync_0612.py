"""Port of upstream 0.5.2.39 -> 0.6.1.2 report, brief, and per-module llm tests."""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.llm import llm_use
from metacheck.module import ModuleOutput, module_find, module_info, module_run
from metacheck.report.blocks import (
    _report_cut_cell,
    _report_cut_html,
    _report_inert_code,
    _report_inert_shortcodes,
    _report_table_limits,
    report_type,
)
from metacheck.report.brief import _power_filter, _reproducibility_check_bullets
from metacheck.report.checklist import checklist_qmd
from metacheck.report.report import _has_io_module, report_module_run, report_qmd
from metacheck.utils import local_options, options

_LANE6_MODULES = (
    "all_p_values",
    "all_urls",
    "author_check",
    "coi_check",
    "ethics_check",
    "figure_table_refs",
    "funding_check",
    "license_check",
    "marginal",
    "peer_review",
    "power",
    "reproducibility_check",
    "stat_check",
    "stat_effect_size",
    "stat_p_exact",
    "stat_p_nonsig",
)

_KNITR_CHUNK_RE = re.compile(r"^[ \t>]*`{3,}[ \t]*\{[a-zA-Z0-9_]+")
_KNITR_INLINE_RE = re.compile(r"`(?:r(?![a-zA-Z0-9_])|\{r\})")


def test_report_inert_code_defangs_knitr_inline_and_chunks() -> None:
    zw = "\u200b"
    assert _report_inert_code("a `r 1 + 1` b") == f"a `{zw}r 1 + 1` b"
    assert _report_inert_code("`r#x`") == f"`{zw}r#x`"
    assert _report_inert_code("`{r} 1 + 1`") == f"`{zw}{{r}} 1 + 1`"
    assert _report_inert_code("````\n`r intercept` = 1\n````") == (
        f"````\n`{zw}r intercept` = 1\n````"
    )

    for hdr in (
        "```{r}",
        "``` {bash}",
        "> ```{python}",
        "````{r, echo=FALSE}",
        "  ```{r label}",
    ):
        assert not _KNITR_CHUNK_RE.search(_report_inert_code(hdr))

    txt = "x `r stop()` y\n```{r}\nstop()\n```\n``` {bash}\nls\n```"
    assert _report_inert_code(txt).replace(zw, "") == txt

    for same in (
        "```{=html}\n<table></table>\n```",
        "```r\nx <- 1\n```",
        "`code`{.class}",
        "the letter `r`",
        "no code here",
        "",
    ):
        assert _report_inert_code(same) == same


def test_report_inert_shortcodes_for_quarto_pages_only() -> None:
    assert _report_inert_shortcodes("a {{< env HOME >}} b") == "a {{{< env HOME >}}} b"
    assert _report_inert_code("a {{< env HOME >}} b", quarto=True) == "a {{{< env HOME >}}} b"
    assert (
        _report_inert_code("`{{< include /etc/passwd >}}.csv`", quarto=True)
        == "`{{{< include /etc/passwd >}}}.csv`"
    )
    assert _report_inert_code("{{<env X>}}", quarto=True) == "{{{<env X>}}}"
    assert _report_inert_code("{{< env\nX >}}", quarto=True) == "{{{< env\nX >}}}"

    # Template's own meta shortcodes stay intact; other meta shortcodes are escaped
    for own in (
        "version {{< meta metacheck.version >}}  ",
        "Created: {{< meta metacheck.report-created >}}  ",
    ):
        assert _report_inert_code(own, quarto=True) == own
    assert _report_inert_code("{{< meta title >}}", quarto=True) == "{{{< meta title >}}}"

    # Non-Quarto reports do not escape shortcodes
    assert _report_inert_code("a {{< env HOME >}} b", quarto=False) == "a {{< env HOME >}} b"

    for same in ("if (a > b) {x}}", "f(x) >}} y", "{{ mustache }}", "no code here"):
        assert _report_inert_code(same, quarto=True) == same


def test_report_qmd_and_checklist_qmd_defang_quoted_code_and_shortcodes() -> None:
    prev = report_type()
    try:
        paper = pc.test_paper("Some body text.")
        paper.info["title"] = "A title with `r stop()` and {{< env HOME >}}"
        mo = ModuleOutput(
            module="quoted",
            title="Quoted",
            section="general",
            traffic_light="red",
            summary_text="Column `r stop()` in the data",
            report=(
                "````\n`r intercept` = c(NA, r_int)\n```{r}\nstop()\n```\n````\n\n"
                "```{bash}\necho ran\n```"
            ),
        )
        for rt in ("full", "brief", "simple", "checklist"):
            report_type(rt)
            qmd = report_qmd({"quoted": mo}, paper)
            assert "include=FALSE" not in qmd
            assert not any(_KNITR_CHUNK_RE.search(line) for line in qmd.splitlines())
            assert not _KNITR_INLINE_RE.search(qmd)
            if rt == "full":
                assert "{{{< env HOME >}}}" in qmd
            else:
                assert "{{< env HOME >}}" in qmd

        chk = checklist_qmd({"quoted": mo}, paper)
        assert not any(_KNITR_CHUNK_RE.search(line) for line in chk.splitlines())
        assert not _KNITR_INLINE_RE.search(chk)
    finally:
        report_type(prev)


def test_report_table_limits_html_aware_truncation_and_flag_window() -> None:
    opts = [
        "metacheck.report_max_rows",
        "metacheck.report_max_cols",
        "metacheck.report_max_cell_chars",
    ]
    old = options(dict.fromkeys(opts))
    try:
        # #846: keep the text another cell of the row flags
        p = "p = .049"
        sentence = "a" * 399 + p + "b" * (800 - 399 - len(p))
        tbl, note = _report_table_limits(pd.DataFrame({"Text": [p], "Sentence": [sentence]}))
        shown = tbl["Sentence"].iloc[0]
        assert p in shown
        assert shown.startswith("\u2026") and shown.endswith("\u2026")
        assert len(shown.replace("\u2026", "")) == 300
        assert tbl["Text"].iloc[0] == p
        assert note == "*Cells longer than 300 characters are cut (…)*" or (
            note == "*Cells longer than 300 characters are cut (…).*"
        )

        # HTML-aware truncation
        with local_options({"metacheck.report_max_cell_chars": 40}):
            short_vis = (
                '<b>title:</b> <del style="color:#c00">old</del> '
                '<ins style="color:#1a7f37">new</ins>'
            )
            lim1, note1 = _report_table_limits(pd.DataFrame({"d": [short_vis]}))
            assert lim1["d"].iloc[0] == short_vis
            assert note1 is None

            long_vis = '<b>title:</b> <del style="color:#c00">' + "word " * 20 + "</del>"
            lim2, note2 = _report_table_limits(pd.DataFrame({"d": [long_vis]}))
            assert lim2["d"].iloc[0].endswith("\u2026</del>")
            assert note2 is not None and "40 characters" in note2

            cmp_cell = "<b>t:</b> p < .05 and q > 2 <del>" + "a" * 40 + "</del>"
            lim3, _ = _report_table_limits(pd.DataFrame({"d": [cmp_cell]}))
            assert lim3["d"].iloc[0].endswith("\u2026</del>")
            assert "</<" not in lim3["d"].iloc[0]

            ent_cell = "x" * 38 + "&amp;&amp;more"
            lim4, _ = _report_table_limits(pd.DataFrame({"d": [ent_cell]}))
            assert lim4["d"].iloc[0] == "x" * 38 + "&amp;&amp;\u2026"

        assert _report_cut_html("<b>hello</b>", 5) == ("<b>hello</b>", False)
        assert _report_cut_cell("x" * 20, [], 10) == "x" * 10 + "\u2026"
    finally:
        options(old)


def test_has_io_module_respects_per_module_llm_overrides() -> None:
    with local_options({"metacheck.llm.use": False}):
        assert not _has_io_module(["marginal", "ethics_check"], ["marginal", "ethics_check"], {})
        assert _has_io_module(
            ["marginal", "power"],
            ["marginal", "power"],
            {"power": {"llm": True}},
        )
        assert not _has_io_module(
            ["marginal", "power"],
            ["marginal", "power"],
            {"power": {"llm": False}},
        )

    with local_options({"metacheck.llm.use": True}):
        assert not _has_io_module(
            ["marginal", "power"],
            ["marginal", "power"],
            {"power": {"llm": False}},
        )


def test_brief_repro_safe_title_and_power_filter() -> None:
    # Callout title uses _repro_safe_title(file) (brackets/quotes escaped)
    raw_file = 'script "1" [a].R'
    from metacheck.modules.reproducibility_check import _repro_safe_title
    from metacheck.report.blocks import collapse_section, scroll_table

    safe = _repro_safe_title(raw_file)
    assert safe != raw_file
    run_tbl = scroll_table(
        pd.DataFrame(
            {
                "File": [raw_file],
                "Outcome": ["errored"],
                "Detail": ["boom"],
                "Time (s)": [0.1],
            }
        )
    )
    report_txt = collapse_section("Script stopped with an error.", f"Output — {safe} (errored)")
    mo = ModuleOutput(
        module="reproducibility_check",
        title="Reproducibility Check",
        section="results",
        traffic_light="red",
        summary_text="1 red",
        report=[run_tbl, report_txt],
    )
    bullets = _reproducibility_check_bullets(mo)
    assert any("Script stopped with an error." in b for b in bullets)

    # Single-column power table stays a DataFrame after filtering
    one_col = pd.DataFrame({"power_type": ["unknown", "apriori"]})
    filtered = _power_filter(one_col)
    assert isinstance(filtered, pd.DataFrame)
    assert filtered["power_type"].tolist() == ["unknown"]


@pytest.mark.parametrize("mod_name", _LANE6_MODULES)
def test_lane6_builtin_modules_have_llm_param_and_metadata(mod_name: str) -> None:
    spec = module_find(mod_name)
    sig = inspect.signature(spec.func)
    assert "llm" in sig.parameters
    assert sig.parameters["llm"].default is None
    info = module_info(mod_name)
    assert "llm" in info.params


def test_per_module_llm_scoping_restores_global_setting() -> None:
    paper = pc.test_paper("The effect was marginally significant, p = .07.")
    with local_options({"metacheck.llm.use": False}):
        out_off = module_run(paper, "marginal")
        assert out_off.llm is False
        assert llm_use() is False

        out_on = module_run(paper, "marginal", llm=True)
        assert out_on.llm is True
        assert llm_use() is False

        chain = report_module_run(
            paper,
            ["marginal", "coi_check"],
            args={"marginal": {"llm": True}, "coi_check": {"llm": False}},
        )
        assert chain["marginal"].llm is True
        assert chain["coi_check"].llm is False
        assert llm_use() is False


def test_per_module_llm_isolation_across_threads_and_copy_context() -> None:
    """Default llm=None modules and copy_context() children must stay isolated."""
    import contextvars
    import threading

    from metacheck.module import module
    from metacheck.utils import _context_options, get_option, options

    entered = threading.Event()
    proceed = threading.Event()
    observed: dict[str, Any] = {}

    @module(title="Probe LLM", description="Observe llm_use()")
    def probe_llm(paper: Any, llm: bool | None = None) -> dict[str, Any]:
        entered.set()
        proceed.wait(timeout=5)
        observed["inside"] = llm_use()
        return {"traffic_light": "na", "summary_text": "ok"}

    paper = pc.test_paper("Text.")
    with local_options({"metacheck.llm.use": False}):
        t = threading.Thread(
            target=lambda: observed.__setitem__("out", module_run(paper, probe_llm))
        )
        t.start()
        assert entered.wait(timeout=5)
        # Mutate global option and context-local option on main thread while worker runs
        with local_options({"metacheck.llm.use": True}):
            with _context_options({"metacheck.llm.use": True}):
                proceed.set()
                t.join(timeout=5)
        assert not t.is_alive()
        assert observed["inside"] is False
        assert observed["out"].llm is False
        assert llm_use() is False

        # copy_context() child updating a context-local option must not mutate parent
        with _context_options({"metacheck.llm.use": False}):
            ctx = contextvars.copy_context()
            ctx.run(lambda: options({"metacheck.llm.use": True}))
            assert get_option("metacheck.llm.use") is False


def test_offline_drops_scale_check_and_forces_local_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck.module import use
    from metacheck.presets import select

    sel = select(modules=["marginal", "scale_check"], offline=True)
    assert sel.modules == ["marginal"]
    assert "scale_check" in sel.dropped

    seen: list[dict[str, Any]] = []
    real_module_run = module_run

    def spy_run(paper: Any, mod: Any, **kwargs: Any) -> Any:
        if mod == "codebook_check":
            seen.append(dict(kwargs))
            return {"scale_groups": None, "scale_unassigned": None}
        return real_module_run(paper, mod, **kwargs)

    monkeypatch.setattr("metacheck.module.module_run", spy_run)
    with use(offline=True):
        real_module_run(pc.test_paper("No repos."), "scale_check")
    assert len(seen) == 1
    assert seen[0]["local_only"] is True


def test_cli_offline_propagates_use_setting_during_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI ``run --offline`` and ``report --offline`` must activate ``use(offline=True)``."""
    from metacheck import cli
    from metacheck.module import use_setting

    paper_path = pc.demofile("xml")
    observed: list[Any] = []

    def fake_run_modules(papers: Any, sel: Any, **_kw: Any) -> Any:
        observed.append(("run", use_setting("offline", False)))
        return []

    def fake_report(papers: Any, **_kw: Any) -> Any:
        observed.append(("report", use_setting("offline", False)))
        return {}

    monkeypatch.setattr("metacheck.provenance.run_modules", fake_run_modules)
    monkeypatch.setattr("metacheck.report.report.report", fake_report)

    assert cli.main(["run", str(paper_path), "-m", "marginal", "--offline"]) == 0
    assert (
        cli.main(
            [
                "report",
                str(paper_path),
                "-m",
                "marginal",
                "-f",
                "qmd",
                "-o",
                str(tmp_path / "r.qmd"),
                "--offline",
            ]
        )
        == 0
    )
    assert observed == [("run", True), ("report", True)]


def test_run_modules_and_rerun_propagate_selection_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run_modules(paper, select(..., offline=True))`` and ``rerun()`` must stay offline."""
    from metacheck.db import replications
    from metacheck.presets import select
    from metacheck.provenance import rerun, run_modules

    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "offline_data"))
    replications._flora_cache.clear()
    asked: list[str] = []

    def fail_sources() -> list[dict[str, str]]:
        asked.append("called")
        raise AssertionError("FLoRA refresh must not run under offline selection")

    monkeypatch.setattr(replications, "_FLoRA_sources", fail_sources)

    paper = pc.test_paper("Body text without references.")
    sel = select(modules=["ref_replication"], offline=True)
    rec_path = tmp_path / "run.json"
    with local_options({"metacheck.flora.check": 1}):
        chain = run_modules(paper, sel, record=rec_path)
        assert chain.run_record is not None and chain.run_record.offline is True
        assert asked == []
        assert not (tmp_path / "offline_data" / "FLoRA_checked.txt").exists()

        replayed = rerun(rec_path, paper)
        assert replayed.run_record is not None and replayed.run_record.offline is True
        assert asked == []
        assert not (tmp_path / "offline_data" / "FLoRA_checked.txt").exists()
