"""Ground-truth validation runner and gate (``VAL-RUN`` / ``GT-GATE``).

Runs a metacheck module on full papers (from exported JSON/XML files) or
sentence-level ground truth tables, computes confusion counts (TP/FP/FN/TN),
PPV and sensitivity with Wilson score 95% confidence intervals, per-field
breakdowns, and registry-compatible evidence records (``docs/design/ROADMAP.md``
VAL-RUN & GT-GATE).
"""

from __future__ import annotations

import datetime
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

__all__ = [
    "GateResult",
    "ValidationResult",
    "check_gate",
    "load_ground_truth",
    "run_ground_truth",
    "wilson_interval",
]

_WS_RE = re.compile(r"\s+")
_Z_95 = 1.959963984540054  # scipy.stats.norm.ppf(0.975)


def wilson_interval(
    successes: int, total: int, *, z: float = _Z_95
) -> tuple[float | None, float | None]:
    """Two-sided Wilson score confidence interval for ``successes / total``.

    Returns ``(None, None)`` when ``total <= 0``.
    """
    if total <= 0:
        return (None, None)
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return (max(0.0, round(center - half, 4)), min(1.0, round(center + half, 4)))


def _norm_text(value: Any) -> str:
    if value is None or value is pd.NA:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return _WS_RE.sub(" ", str(value)).strip()


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or value is pd.NA:
        return False
    if isinstance(value, int | float):
        return not math.isnan(float(value)) and float(value) != 0.0
    s = str(value).strip().lower()
    return s in ("1", "true", "t", "yes", "y")


def _compute_metrics(tp: int, fp: int, fn: int, tn: int) -> dict[str, Any]:
    ppv = round(tp / (tp + fp), 4) if (tp + fp) > 0 else None
    sens = round(tp / (tp + fn), 4) if (tp + fn) > 0 else None
    spec = round(tn / (tn + fp), 4) if (tn + fp) > 0 else None
    f1 = round(2 * tp / (2 * tp + fp + fn), 4) if (2 * tp + fp + fn) > 0 else None
    ppv_ci = wilson_interval(tp, tp + fp)
    sens_ci = wilson_interval(tp, tp + fn)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "ppv": ppv,
        "ppv_ci95": list(ppv_ci),
        "sensitivity": sens,
        "sensitivity_ci95": list(sens_ci),
        "specificity": spec,
        "f1": f1,
    }


@dataclass(frozen=True)
class GateResult:
    """Outcome of a ground-truth gate check (``GT-GATE``)."""

    passed: bool
    status: str = "passed"
    reasons: tuple[str, ...] = ()
    thresholds: Mapping[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "status": self.status,
            "reasons": list(self.reasons),
            "thresholds": dict(self.thresholds),
        }


@dataclass(frozen=True)
class ValidationResult:
    """Full output of a ground-truth validation run (``VAL-RUN``)."""

    module: str
    papers: int
    unit: str
    counts: Mapping[str, int]
    metrics: Mapping[str, Any]
    by_field: Mapping[str, Mapping[str, Any]]
    evidence: Mapping[str, Any]
    gate: GateResult | None = None
    mode: str = "sentence"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "module": self.module,
            "mode": self.mode,
            "papers": self.papers,
            "unit": self.unit,
            "counts": dict(self.counts),
            "metrics": dict(self.metrics),
            "by_field": {k: dict(v) for k, v in self.by_field.items()},
            "evidence": dict(self.evidence),
        }
        if self.gate is not None:
            out["gate"] = self.gate.to_dict()
        return out


def load_ground_truth(path: str | Path) -> pd.DataFrame:
    """Load a ground-truth dataset from CSV, TSV, JSON, or JSONL."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Ground-truth file not found: {p}")
    suf = p.suffix.lower()
    if suf == ".csv":
        df = pd.read_csv(p)
    elif suf == ".tsv":
        df = pd.read_csv(p, sep="\t")
    elif suf in (".jsonl", ".ndjson"):
        rows = [
            json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        df = pd.DataFrame(rows)
    elif suf == ".json":
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("rows"), list):
            df = pd.DataFrame(raw["rows"])
        elif isinstance(raw, list):
            df = pd.DataFrame(raw)
        else:
            raise ValueError(
                f"{p}: JSON ground truth must be a list of objects or {{'rows': [...]}}"
            )
    else:
        raise ValueError(
            f"{p}: unsupported ground-truth format {suf!r} (use csv, tsv, json, jsonl)"
        )
    if "paper_id" not in df.columns:
        raise ValueError(f"{p}: ground-truth table must contain a 'paper_id' column")
    return df


_VALID_MODES = ("full_paper", "sentence")


def _resolve_mode(gt: pd.DataFrame, *, papers_dir: Path | None, mode: str | None) -> str:
    has_path = "paper_path" in gt.columns and gt["paper_path"].notna().any()
    has_text = "text" in gt.columns
    if mode is not None:
        if mode not in _VALID_MODES:
            raise ValueError(f"mode must be one of {_VALID_MODES!r}, got {mode!r}")
        if mode == "full_paper" and papers_dir is None and not has_path:
            raise ValueError(
                "mode='full_paper' requires papers_dir or a populated 'paper_path' column"
            )
        if mode == "sentence":
            if papers_dir is not None:
                raise ValueError(
                    "Cannot combine mode='sentence' with papers_dir; use mode='full_paper' or omit papers_dir"
                )
            if not has_text:
                raise ValueError("mode='sentence' requires a 'text' column in ground truth")
        return mode
    if papers_dir is not None or has_path:
        return "full_paper"
    if has_text:
        return "sentence"
    raise ValueError(
        "Cannot determine validation mode: pass papers_dir / 'paper_path' for full_paper "
        "validation, or provide a 'text' column for sentence-level validation"
    )


def _resolve_paper_file(paper_id: str, paper_path: Any, papers_dir: Path | None) -> Path | None:
    if isinstance(paper_path, str) and paper_path.strip():
        cand = Path(paper_path)
        if not cand.is_absolute() and papers_dir is not None:
            cand = papers_dir / cand
        if cand.is_file():
            return cand
        raise FileNotFoundError(f"Paper file for {paper_id!r} not found: {cand}")
    if papers_dir is None:
        return None
    for ext in (".json", ".xml", ".tei.xml", ".pdf.tei.xml"):
        cand = papers_dir / f"{paper_id}{ext}"
        if cand.is_file():
            return cand
    return None


def _build_papers(
    gt: pd.DataFrame, *, papers_dir: Path | None, mode: str
) -> tuple[list[Any], dict[str, str | None]]:
    from metacheck.io.read import read
    from metacheck.papers.io import test_paper
    from metacheck.papers.model import Paper

    has_path = "paper_path" in gt.columns
    has_text = "text" in gt.columns
    has_field = "field" in gt.columns

    paper_order: list[str] = []
    texts_by_pid: dict[str, list[str]] = {}
    path_by_pid: dict[str, Any] = {}
    field_by_pid: dict[str, str | None] = {}

    for row in gt.to_dict("records"):
        pid = str(row["paper_id"])
        if pid not in texts_by_pid:
            paper_order.append(pid)
            texts_by_pid[pid] = []
            path_by_pid[pid] = row.get("paper_path") if has_path else None
            raw_f = row.get("field") if has_field else None
            field_by_pid[pid] = (
                str(raw_f).strip() if isinstance(raw_f, str) and raw_f.strip() else None
            )
        if has_text:
            t = _norm_text(row.get("text"))
            if t:
                texts_by_pid[pid].append(t)

    papers: list[Any] = []
    for pid in paper_order:
        if mode == "full_paper":
            pfile = _resolve_paper_file(pid, path_by_pid[pid], papers_dir)
            if pfile is None:
                loc = f" in {papers_dir}" if papers_dir is not None else " (no paper_path given)"
                raise FileNotFoundError(
                    f"Paper file for {pid!r} not found{loc}; refusing to fabricate a synthetic "
                    f"sentence paper in mode='full_paper' (pass mode='sentence' explicitly for "
                    f"sentence-only ground truth)"
                )
            p = read(pfile)
            assert isinstance(p, Paper)
            p.paper_id = pid
        else:
            sents = texts_by_pid[pid]
            if not sents:
                raise ValueError(
                    f"Sentence-mode ground truth for paper_id={pid!r} has no non-empty 'text' rows"
                )
            p = test_paper(sents)
            p.paper_id = pid
        papers.append(p)
    return papers, field_by_pid


def _observed_keys(table: Any, unit_key: str, *, positive_col: str | None) -> dict[str, set[str]]:
    obs: dict[str, set[str]] = {}
    if not isinstance(table, pd.DataFrame) or not len(table):
        return obs
    if "paper_id" not in table.columns:
        return obs
    use_key = (
        unit_key if unit_key in table.columns else ("text" if "text" in table.columns else None)
    )
    for row in table.to_dict("records"):
        if (
            positive_col is not None
            and positive_col in table.columns
            and not _to_bool(row.get(positive_col))
        ):
            continue
        pid = str(row["paper_id"])
        key = _norm_text(row.get(use_key)) if use_key is not None else "__paper__"
        obs.setdefault(pid, set()).add(key)
    return obs


def check_gate(
    result: ValidationResult,
    *,
    min_ppv: float | None = None,
    min_sensitivity: float | None = None,
    tolerance: float = 0.05,
) -> GateResult:
    """Evaluate ``result`` against explicit thresholds or published baseline +/- tolerance."""
    from metacheck.status import status

    thresholds: dict[str, float] = {}
    if min_ppv is not None:
        thresholds["ppv"] = float(min_ppv)
    if min_sensitivity is not None:
        thresholds["sensitivity"] = float(min_sensitivity)
    if not thresholds:
        try:
            st = status(result.module)
            base = st.metrics
            if isinstance(base.get("ppv"), int | float):
                thresholds["ppv"] = round(max(0.0, float(base["ppv"]) - tolerance), 4)
            if isinstance(base.get("sensitivity"), int | float):
                thresholds["sensitivity"] = round(
                    max(0.0, float(base["sensitivity"]) - tolerance), 4
                )
        except (KeyError, ValueError, TypeError, LookupError):
            thresholds = {}

    if not thresholds:
        return GateResult(
            passed=False,
            status="insufficient_thresholds",
            reasons=(
                f"No applicable gate thresholds for module {result.module!r} "
                "(no explicit floors and no published baseline metrics); "
                "supply explicit min_ppv/min_sensitivity floors.",
            ),
            thresholds={},
        )

    reasons: list[str] = []
    ppv = result.metrics.get("ppv")
    sens = result.metrics.get("sensitivity")
    if "ppv" in thresholds:
        if ppv is None:
            reasons.append(
                f"PPV is undefined (0 predicted positives); floor is {thresholds['ppv']:.3f}"
            )
        elif float(ppv) < thresholds["ppv"]:
            reasons.append(f"PPV {float(ppv):.3f} < floor {thresholds['ppv']:.3f}")
    if "sensitivity" in thresholds:
        if sens is None:
            reasons.append(
                f"Sensitivity is undefined (0 expected positives); floor is {thresholds['sensitivity']:.3f}"
            )
        elif float(sens) < thresholds["sensitivity"]:
            reasons.append(f"Sensitivity {float(sens):.3f} < floor {thresholds['sensitivity']:.3f}")
    passed = not reasons
    return GateResult(
        passed=passed,
        status="passed" if passed else "failed",
        reasons=tuple(reasons),
        thresholds=thresholds,
    )


def run_ground_truth(
    module: str,
    gt: pd.DataFrame | str | Path,
    *,
    papers_dir: str | Path | None = None,
    mode: str | None = None,
    unit_key: str = "text",
    compare: str = "table",
    positive_col: str | None = None,
    module_args: Mapping[str, Any] | None = None,
    gate: bool = False,
    min_ppv: float | None = None,
    min_sensitivity: float | None = None,
    tolerance: float = 0.05,
    source_name: str | None = None,
) -> ValidationResult:
    """Run *module* against *gt* and compute TP/FP/FN/TN, PPV/sensitivity + Wilson 95% CIs."""
    from metacheck.module import module_run
    from metacheck.papers.model import PaperList

    df = load_ground_truth(gt) if isinstance(gt, str | Path) else gt.copy()
    if "paper_id" not in df.columns:
        raise ValueError("Ground-truth DataFrame must have a 'paper_id' column")
    if "expected" not in df.columns:
        raise ValueError("Ground-truth DataFrame must have an 'expected' boolean column")

    pdir = Path(papers_dir) if papers_dir is not None else None
    effective_mode = _resolve_mode(df, papers_dir=pdir, mode=mode)
    papers, field_by_pid = _build_papers(df, papers_dir=pdir, mode=effective_mode)
    paper_arg = papers[0] if len(papers) == 1 else PaperList(papers)
    mo = module_run(paper_arg, module, **dict(module_args or {}))
    out_table = mo.get(compare)

    paper_level = unit_key == "paper_id" or unit_key not in df.columns
    obs = _observed_keys(out_table, unit_key, positive_col=positive_col)

    tp = fp = fn = tn = 0
    per_field_counts: dict[str, list[int]] = {}
    seen_units: dict[str, set[str]] = {}

    for row in df.to_dict("records"):
        pid = str(row["paper_id"])
        exp = _to_bool(row["expected"])
        f_raw = row.get("field")
        fld = (
            str(f_raw).strip()
            if isinstance(f_raw, str) and f_raw.strip()
            else field_by_pid.get(pid) or "unspecified"
        )
        bucket = per_field_counts.setdefault(fld, [0, 0, 0, 0])
        if paper_level:
            pred = bool(obs.get(pid))
            seen_units.setdefault(pid, set()).add("__paper__")
        else:
            key = _norm_text(row.get(unit_key))
            seen_units.setdefault(pid, set()).add(key)
            pred = key in obs.get(pid, set())
        if exp and pred:
            tp += 1
            bucket[0] += 1
        elif not exp and pred:
            fp += 1
            bucket[1] += 1
        elif exp and not pred:
            fn += 1
            bucket[2] += 1
        else:
            tn += 1
            bucket[3] += 1

    # Any extra module detections on real papers that were not listed in gt are false positives
    if not paper_level:
        for pid, keys in obs.items():
            extra = keys - seen_units.get(pid, set())
            if extra:
                fp += len(extra)
                fld = field_by_pid.get(pid) or "unspecified"
                per_field_counts.setdefault(fld, [0, 0, 0, 0])[1] += len(extra)

    metrics = _compute_metrics(tp, fp, fn, tn)
    by_field = {fld: _compute_metrics(*counts) for fld, counts in sorted(per_field_counts.items())}
    n_papers = len(papers)
    unit_label = "paper" if paper_level else unit_key
    today = datetime.date.today().isoformat()
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", module.split("::")[-1])
    ev_metrics: dict[str, float] = {}
    if metrics["ppv"] is not None:
        ev_metrics["ppv"] = float(metrics["ppv"])
    if metrics["sensitivity"] is not None:
        ev_metrics["sensitivity"] = float(metrics["sensitivity"])
    ppv_str = f"{metrics['ppv'] * 100:.1f}%" if metrics["ppv"] is not None else "n/a"
    sens_str = (
        f"{metrics['sensitivity'] * 100:.1f}%" if metrics["sensitivity"] is not None else "n/a"
    )
    evidence: dict[str, Any] = {
        "id": f"{slug}-py-{today}",
        "validators": None,
        "date": today,
        "unit": unit_label,
        "corpus": {
            "source": source_name,
            "papers": n_papers,
            "fields": None,
            "sampling": None,
            "labels": None,
        },
        "counts": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        **({"metrics": ev_metrics} if ev_metrics else {}),
        "settings": None,
        "server_safe": None,
        "protocol": None,
        "summary": (
            f"Validated {module} on {n_papers} papers ({unit_label} level): "
            f"TP={tp}, FP={fp}, FN={fn}, TN={tn}; PPV={ppv_str}, sensitivity={sens_str}."
        ),
    }

    res = ValidationResult(
        module=module,
        papers=n_papers,
        unit=unit_label,
        counts={"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        metrics=metrics,
        by_field=by_field,
        evidence=evidence,
        mode=effective_mode,
    )
    if gate or min_ppv is not None or min_sensitivity is not None:
        g = check_gate(
            res,
            min_ppv=min_ppv,
            min_sensitivity=min_sensitivity,
            tolerance=tolerance,
        )
        res = ValidationResult(
            module=res.module,
            papers=res.papers,
            unit=res.unit,
            counts=res.counts,
            metrics=res.metrics,
            by_field=res.by_field,
            evidence=res.evidence,
            gate=g,
            mode=res.mode,
        )
    return res
