"""Extraction quality, abstention state, and language helpers for bibr ``Paper`` objects.

Reads ``paper["extraction"]`` (``fields``, ``validation``, ``diagnostics``,
``enrichment``, ``warnings``) and ``info.language`` so check modules can avoid
false flags when upstream extraction abstained or failed, and reports can warn
readers when extraction quality was degraded.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import pandas as pd

from metacheck.papers.model import Paper, PaperList

__all__ = [
    "enrichment_incomplete",
    "extraction_banner_md",
    "extraction_issues",
    "extraction_meta",
    "extraction_quality",
    "field_state",
    "field_unreliable",
    "is_non_english",
    "paper_language",
    "references_incomplete",
]

#: Field states from ``extraction.fields.<name>.state`` indicating that a missing value
#: reflects an extraction limitation rather than genuine absence in the paper.
UNRELIABLE_FIELD_STATES = frozenset({"abstained", "failed", "not_attempted"})

#: ``diagnostics.text_quality`` below this threshold indicates a degraded text/OCR layer.
LOW_TEXT_QUALITY = 0.7

#: Warning codes worth surfacing in reports even when no structured flag already explains them.
_SURFACE_WARNING_CODES = frozenset(
    {
        "OCR_PAGE_FAILED",
        "OCR_FAILED",
        "REF_UNDER_EXTRACTION_SUSPECTED",
        "AUTHORS_TRUNCATED",
        "ENRICHMENT_TIMEOUT",
        "TEXT_LAYER_POOR",
        "LLM_CALL_FAILED",
        "LLM_PARSE_FAILED",
    }
)


def _papers(paper: Any) -> list[Paper]:
    if isinstance(paper, Paper):
        return [paper]
    if isinstance(paper, PaperList):
        return list(paper)
    if isinstance(paper, list | tuple) and all(isinstance(p, Paper) for p in paper):
        return list(paper)
    return []


def extraction_meta(paper: Any) -> Mapping[str, Any]:
    """Return ``paper["extraction"]`` as a mapping, or ``{}`` when absent."""
    if not isinstance(paper, Paper):
        return {}
    ext = paper.get("extraction")
    return ext if isinstance(ext, Mapping) else {}


def field_state(paper: Any, field: str) -> str | None:
    """Return ``extraction.fields.<field>.state``, or ``None`` when unrecorded."""
    fields = extraction_meta(paper).get("fields")
    if not isinstance(fields, Mapping):
        return None
    rec = fields.get(field)
    if not isinstance(rec, Mapping):
        return None
    state = rec.get("state")
    return str(state) if isinstance(state, str) and state else None


def field_unreliable(paper: Any, field: str) -> bool:
    """Whether *field* was ``abstained``, ``failed``, or ``not_attempted`` during extraction."""
    state = field_state(paper, field)
    return state in UNRELIABLE_FIELD_STATES


def _warning_codes(ext: Mapping[str, Any]) -> dict[str, str]:
    """Map uppercase warning code -> human-readable message from ``extraction.warnings``."""
    out: dict[str, str] = {}
    warns = ext.get("warnings")
    if not isinstance(warns, list | tuple):
        return out
    for w in warns:
        if isinstance(w, Mapping):
            code = w.get("code")
            msg = w.get("message")
            if isinstance(code, str) and code:
                out.setdefault(code, str(msg) if isinstance(msg, str) and msg else code)
    return out


def references_incomplete(paper: Any) -> bool:
    """Whether reference extraction on *paper* is known to be incomplete or skipped."""
    if not isinstance(paper, Paper):
        return False
    ext = extraction_meta(paper)
    if not ext:
        return False
    if field_unreliable(paper, "bib"):
        return True
    diag = ext.get("diagnostics")
    if isinstance(diag, Mapping) and diag.get("references_complete") is False:
        return True
    codes = _warning_codes(ext)
    return "REF_UNDER_EXTRACTION_SUSPECTED" in codes


def enrichment_incomplete(paper: Any) -> bool:
    """Whether external reference enrichment on *paper* stopped before finishing."""
    ext = extraction_meta(paper)
    enr = ext.get("enrichment")
    if isinstance(enr, Mapping) and enr.get("complete") is False:
        return True
    return "ENRICHMENT_TIMEOUT" in _warning_codes(ext)


def paper_language(paper: Any) -> str | None:
    """BCP-47 language tag declared in ``info.language``, normalized to lowercase, or ``None``."""
    if not isinstance(paper, Paper):
        return None
    info = paper.get("info")
    if not isinstance(info, pd.DataFrame) or "language" not in info.columns or not len(info):
        return None
    val = info["language"].iloc[0]
    if val is None or (not isinstance(val, str) and pd.isna(val)):
        return None
    s = str(val).strip().lower()
    return s or None


def is_non_english(paper: Any) -> bool:
    """Whether *paper* declares a non-English ``info.language`` tag."""
    lang = paper_language(paper)
    if lang is None:
        return False
    primary = lang.split("-", 1)[0].split("_", 1)[0]
    return primary not in ("en", "eng", "und")


def _paper_issues(paper: Paper) -> list[dict[str, str]]:
    """Collect extraction-quality alerts for one *paper*."""
    pid = str(paper.paper_id) if paper.paper_id is not None else ""
    issues: list[dict[str, str]] = []
    seen_codes: set[str] = set()

    def add(code: str, severity: str, message: str) -> None:
        if code in seen_codes:
            return
        seen_codes.add(code)
        issues.append({"paper_id": pid, "code": code, "severity": severity, "message": message})

    ext = extraction_meta(paper)
    if ext:
        # 1. Validation gate
        val = ext.get("validation")
        if isinstance(val, Mapping):
            blocking = val.get("blocking")
            promotable = val.get("promotable")
            if promotable is False or (isinstance(blocking, int) and blocking > 0):
                n_blk = blocking if isinstance(blocking, int) and blocking > 0 else 1
                detail = ""
                val_issues = val.get("issues")
                if isinstance(val_issues, list):
                    msgs = [
                        str(it.get("message") or it.get("code"))
                        for it in val_issues
                        if isinstance(it, Mapping)
                        and (it.get("blocking") is True or it.get("severity") == "error")
                    ]
                    if msgs:
                        detail = f" ({'; '.join(msgs[:3])})"
                add(
                    "VALIDATION_BLOCKING",
                    "warning",
                    f"Extraction validation reported {n_blk} blocking issue(s){detail}.",
                )

        # 2. Diagnostics: text quality, reference completeness, CRF fallback
        diag = ext.get("diagnostics")
        if isinstance(diag, Mapping):
            tq = diag.get("text_quality")
            if isinstance(tq, int | float) and not isinstance(tq, bool) and tq < LOW_TEXT_QUALITY:
                add(
                    "LOW_TEXT_QUALITY",
                    "warning",
                    f"Low PDF text-layer quality ({tq:.0%}); text-based checks may miss content.",
                )
            if diag.get("references_complete") is False:
                add(
                    "REFERENCES_INCOMPLETE",
                    "warning",
                    "Reference extraction was flagged as incomplete; reference checks may miss entries.",
                )
            if diag.get("ref_seg_fallback_used") is True:
                add(
                    "REF_SEG_FALLBACK",
                    "info",
                    "Reference segmentation used the fallback model; verify flagged reference mismatches.",
                )

        # 3. Enrichment completeness
        enr = ext.get("enrichment")
        if isinstance(enr, Mapping) and enr.get("complete") is False:
            enriched = enr.get("refs_enriched")
            total = enr.get("refs_total")
            counts = (
                f" ({enriched}/{total} references matched)"
                if isinstance(enriched, int) and isinstance(total, int)
                else ""
            )
            add(
                "ENRICHMENT_INCOMPLETE",
                "warning",
                f"External reference enrichment did not finish{counts}; unmatched references may not indicate errors.",
            )

        # 4. Abstained / failed fields
        fields = ext.get("fields")
        if isinstance(fields, Mapping):
            abstained = [
                k
                for k, v in fields.items()
                if isinstance(v, Mapping) and v.get("state") == "abstained"
            ]
            failed = [
                k
                for k, v in fields.items()
                if isinstance(v, Mapping) and v.get("state") == "failed"
            ]
            if failed:
                add(
                    "FIELDS_FAILED",
                    "warning",
                    f"Extraction failed for field(s): {', '.join(failed)}.",
                )
            if abstained:
                add(
                    "FIELDS_ABSTAINED",
                    "info",
                    f"Extraction abstained on ambiguous field(s): {', '.join(abstained)}.",
                )

        # 5. Selected warnings not already represented above
        warns = _warning_codes(ext)
        for code, msg in warns.items():
            if code not in _SURFACE_WARNING_CODES:
                continue
            if code == "REF_UNDER_EXTRACTION_SUSPECTED" and "REFERENCES_INCOMPLETE" in seen_codes:
                continue
            if code == "ENRICHMENT_TIMEOUT" and "ENRICHMENT_INCOMPLETE" in seen_codes:
                continue
            add(code, "warning", msg)

    # 6. Non-English language notice
    if is_non_english(paper):
        lang = paper_language(paper)
        add(
            "NON_ENGLISH",
            "info",
            f"Paper language is '{lang}'; English-only text heuristics may miss statements.",
        )

    return issues


def extraction_issues(paper: Any) -> list[dict[str, str]]:
    """Return extraction-quality alerts across *paper* (a ``Paper`` or ``PaperList``)."""
    out: list[dict[str, str]] = []
    for p in _papers(paper):
        out.extend(_paper_issues(p))
    return out


_BANNER_BREAK_RE = re.compile(r"[\r\n\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u0085\u2028\u2029]+")


def _escape_banner_text(text: str) -> str:
    """Make an untrusted metadata/warning string safe inside a Markdown warning bullet."""
    clean = _BANNER_BREAK_RE.sub(" ", text)
    return clean.replace("<", "&lt;").replace(">", "&gt;").replace("![", "!\\[")


def extraction_banner_md(paper: Any) -> str:
    """Render a Markdown/Quarto warning callout summarizing extraction quality issues.

    Returns ``""`` when *paper* has no extraction-quality issues so clean papers
    and non-bibr inputs produce identical reports.
    """
    issues = extraction_issues(paper)
    if not issues:
        return ""
    papers = _papers(paper)
    multi = len(papers) > 1
    lines = ["::: {.callout-warning}", "## Extraction Quality Notes", ""]
    if multi:
        lines.extend(
            f"- **{_escape_banner_text(item['paper_id'])}**: {_escape_banner_text(item['message'])}"
            for item in issues
        )
    else:
        lines.extend(f"- {_escape_banner_text(item['message'])}" for item in issues)
    lines.append(":::")
    return "\n".join(lines)


_ABSTAIN_STATUSES = frozenset({"abstain", "abstained", "rejected", "failed"})
_INCOMPLETE_STATUSES = frozenset({"partial", "incomplete", "degraded"})
_INCOMPLETE_WARN_RE = re.compile(r"incomplete|truncat|partial_extraction|missing_pages")


def _scalar_str(val: Any) -> str | None:
    if val is None or isinstance(val, bool | list | tuple | dict):
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        return None
    return str(val)


def _extraction_quality_one(paper: Paper) -> dict[str, Any]:
    """Port of ``R/paper-extraction.R::.extraction_quality_one()``."""
    pid = _scalar_str(paper.paper_id)
    info = paper.get("info")
    sv: str | None = None
    if isinstance(info, pd.DataFrame) and len(info) and "schema_version" in info.columns:
        sv = _scalar_str(info["schema_version"].iloc[0])

    ext = extraction_meta(paper)
    prod_obj = ext.get("producer")
    producer = _scalar_str(prod_obj.get("name")) if isinstance(prod_obj, Mapping) else None

    raw_warns = ext.get("warnings")
    warn_strs: list[str] = []
    if isinstance(raw_warns, list | tuple):
        for w in raw_warns:
            if isinstance(w, Mapping):
                code = _scalar_str(w.get("code")) or ""
                msg = _scalar_str(w.get("message")) or ""
                if code and msg:
                    entry = f"{code}: {msg}"
                elif code:
                    entry = code
                else:
                    entry = msg
            else:
                entry = _scalar_str(w) or ""
            if entry.strip():
                warn_strs.append(entry)

    abstained = False
    incomplete = False

    qual = ext.get("qualification")
    if isinstance(qual, Mapping):
        q_status = (_scalar_str(qual.get("status")) or "").lower()
        if q_status in _ABSTAIN_STATUSES:
            abstained = True
        elif q_status in _INCOMPLETE_STATUSES:
            incomplete = True
        if qual.get("abstained") is True:
            abstained = True

    diag = ext.get("diagnostics")
    if isinstance(diag, Mapping):
        if diag.get("abstained") is True or diag.get("front_matter_abstained") is True:
            abstained = True
        if diag.get("incomplete") is True or diag.get("truncated") is True:
            incomplete = True

    val = ext.get("validation")
    if isinstance(val, Mapping) and val.get("valid") is False:
        incomplete = True

    if warn_strs:
        low = [s.lower() for s in warn_strs]
        if any("abstain" in s for s in low):
            abstained = True
        if any(_INCOMPLETE_WARN_RE.search(s) is not None for s in low):
            incomplete = True

    return {
        "paper_id": pid,
        "producer": producer,
        "schema_version": sv,
        "abstained": abstained,
        "incomplete": incomplete,
        "n_warnings": len(warn_strs),
        "warnings": "; ".join(warn_strs),
    }


def extraction_quality(paper: Any) -> pd.DataFrame:
    """Summarise bibr extraction quality diagnostics (port of ``R/paper-extraction.R::extraction_quality()``).

    Reads the ``extraction`` metadata block of one or more paper objects
    (populated by bibr schema 12.x / 13.x exports) and reports whether extraction
    recorded abstentions, incomplete-extraction signals, or warnings.

    Returns a DataFrame with one row per paper and columns ``paper_id``,
    ``producer``, ``schema_version``, ``abstained``, ``incomplete``,
    ``n_warnings``, and ``warnings``.
    """
    papers = _papers(paper)
    if not papers:
        return pd.DataFrame(
            {
                "paper_id": pd.Series([], dtype="string"),
                "producer": pd.Series([], dtype="string"),
                "schema_version": pd.Series([], dtype="string"),
                "abstained": pd.Series([], dtype="boolean"),
                "incomplete": pd.Series([], dtype="boolean"),
                "n_warnings": pd.Series([], dtype="Int64"),
                "warnings": pd.Series([], dtype="string"),
            }
        )
    rows = [_extraction_quality_one(p) for p in papers]
    return pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "producer": pd.Series([r["producer"] for r in rows], dtype="string"),
            "schema_version": pd.Series([r["schema_version"] for r in rows], dtype="string"),
            "abstained": pd.Series([r["abstained"] for r in rows], dtype="boolean"),
            "incomplete": pd.Series([r["incomplete"] for r in rows], dtype="boolean"),
            "n_warnings": pd.Series([r["n_warnings"] for r in rows], dtype="Int64"),
            "warnings": pd.Series([r["warnings"] for r in rows], dtype="string"),
        }
    )
