"""Scale Check (port of ``inst/modules/scale_check.R``).

The result assembler lives in :mod:`metacheck.modules._scale_check`.
"""

from __future__ import annotations

import os
from typing import Any

from metacheck._values import is_true
from metacheck.module import module


@module(
    title="Scale Check",
    description="""
        This module reports the scales in the shared data: the sets of columns that
        are the items of one questionnaire. It lists the scales it recognised, and
        the columns that could be a scale but that it could not recognise as one,
        with what the authors can do so that they are recognised. It says nothing
        when the data hold no columns that could be a scale.
    """,
    details="""
        The scales are found by `codebook_check` (its `extract_scales = TRUE`),
        from the columns and files of `data_check`: the names of the columns, their
        answers, the labels of a codebook, the authors' scripts and stored scores
        propose sets of columns, and a selection rule keeps the likely scales (see
        `codebook_check` for what makes a scale easy to find and name). When
        `codebook_check` ran with `extract_scales = TRUE` before this module in
        the same run (`report()`, `report_module_run()`), its results are used
        and nothing is read again; give it `scale_report = FALSE` there, so that
        the scales are reported once, by this module. Otherwise this module runs
        `codebook_check` itself, which reads the data again.

        The result is "na" when no set of columns could be a scale, green when
        every scale found was matched with high confidence to a named instrument
        and no file has rating columns left over, and yellow when something could
        be a scale but was not recognised as one: a set of columns without a name
        or with a name of medium or low confidence, a set named after what the
        paper says it measures and not after an instrument (scale_source "topic"),
        a score without its items, or a file with five or more rating columns that
        are in no scale.

        Returns the scales as `scales_osd` (OpenScales records, OSD 1.1.0), which
        [repo_file_metadata()] writes into the RO-Crate, `table` (one row per
        scale), `scale_unassigned` (per data file, the rating columns in no
        scale) and `scale_groups_dropped` (sets of columns proposed and rejected).

        <validation>This module has not been validated. All checks in the scale_check module have unknown error rates. Carefully evaluate the output of this module.</validation>
    """,
    keywords=["results"],
    requires=["network"],
    author=["Daniel Lakens <D.Lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object, or NULL to check local "
        "files only (see [test_paper()])",
        "local_path": "optional path to a local directory, passed through to "
        "`codebook_check` when its scales are not already available",
        "local_only": "if TRUE, skip online repository lookups (see `repo_check`)",
        "scale_method": "how the sets of columns that are scales are chosen, "
        "when this module runs `codebook_check` itself (see `codebook_check`)",
        "deposit_files": "names of files of the deposit that are not among the "
        "files checked, when this module runs `codebook_check` itself (see "
        "`codebook_check`)",
        "llm": "whether this check may use the language model (TRUE or FALSE); "
        "the default copies the global setting `llm_use()`. This check calls no "
        "model itself, so the value has no effect yet",
    },
)
def scale_check(
    paper: Any,
    local_path: str | os.PathLike[str] | None = None,
    local_only: bool = False,
    scale_method: str = "rule",
    deposit_files: Any = None,
    llm: bool | None = None,
) -> dict[str, Any]:
    """Port of ``inst/modules/scale_check.R::scale_check()``.

    Reports psychometric scales detected in shared data files. Reuses the
    results of an earlier ``codebook_check(extract_scales=True)`` in the same
    run when present; otherwise runs ``codebook_check`` itself.
    """
    from metacheck.module import _chain_with_prev, get_prev_outputs, module_run, use_setting
    from metacheck.modules._scale_check import _scale_check_result
    from metacheck.utils import match_arg

    scale_method = match_arg(scale_method, ("rule", "groups"))
    effective_local_only = bool(local_only) or bool(use_setting("offline", False))

    # the scales codebook_check found, when it ran before this module with
    # extract_scales; otherwise it is run here
    if is_true(get_prev_outputs("codebook_check", "scales_extracted")):
        found: Any = {
            "scale_groups": get_prev_outputs("codebook_check", "scale_groups"),
            "scale_report": get_prev_outputs("codebook_check", "scale_report"),
            "scales_osd": get_prev_outputs("codebook_check", "scales_osd"),
            "scale_unassigned": get_prev_outputs("codebook_check", "scale_unassigned"),
            "scale_groups_dropped": get_prev_outputs("codebook_check", "scale_groups_dropped"),
        }
    else:
        kwargs: dict[str, Any] = {
            "local_only": effective_local_only,
            "extract_scales": True,
            "scale_method": scale_method,
            "deposit_files": deposit_files,
            "scale_report": False,
        }
        if local_path is not None:
            kwargs["local_path"] = local_path
        if llm is not None:
            kwargs["llm"] = llm
        found = module_run(_chain_with_prev(paper), "codebook_check", **kwargs)

    return _scale_check_result(paper, found)
