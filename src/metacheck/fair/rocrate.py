"""The RO-Crate metacheck writes (port of ``R/rocrate.R`` and the shared parts of
``R/repo-file-metadata.R``).

``ro-crate-metadata.json`` (RO-Crate 1.3), as ``FAIR_repo()`` and ``repo_file_metadata()`` both
write it, is built in layers:

* the inventory, always: every file with its path, size, format, SHA-256 hash and kind of file,
  and for a data table its number of rows and its variables, named with DDI-Lifecycle terms
  (:func:`_rocrate_variables`, :func:`_repo_metadata_variables`);
* the paper, when one is given: its title, its authors with their CRediT roles, the contact, the
  funding (:func:`_rocrate_paper`) and the works it cites (:func:`_rocrate_references`);
* how the study was run, always (:func:`_rocrate_study`), mostly "unknown" for the authors to
  fill in.

The helpers of ``metacheck.fair.metadata`` (``.FAIR_repo_*()`` in R) are imported inside the
functions: that module imports this one.
"""

from __future__ import annotations

import copy
import math
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, cast

import pandas as pd

from metacheck._values import is_missing

__all__: list[str] = []

# The terms of DDI-Lifecycle 3.3 used in the file, by the name they have in the file
# (.repo_metadata_ddi_terms).
_repo_metadata_ddi_terms: dict[str, str] = {
    "caseQuantity": "ddi:CaseQuantity",
    "classificationLevel": "ddi:ClassificationLevel",
    "missingValue": "ddi:MissingValue",
    "summaryStatistic": "ddi:SummaryStatistic",
    "categoryStatistic": "ddi:CategoryStatistic",
    "codeList": "ddi:CodeList",
    "concept": "ddi:Concept",
    "questionText": "ddi:QuestionText",
}

# The fields .FAIR_repo_variable_measured() writes under metacheck's prefix that have a DDI
# term, and the name of that term in the file (.repo_metadata_ddi_rename).
_repo_metadata_ddi_rename: dict[str, str] = {
    "metacheck:measurementLevel": "classificationLevel",
    "metacheck:missingValues": "missingValue",
    "metacheck:statistics": "summaryStatistic",
    "metacheck:categoryStatistics": "categoryStatistic",
    "metacheck:codeList": "codeList",
    "metacheck:concept": "concept",
    "metacheck:question": "questionText",
}

# The DDI-Lifecycle 3.3 terms of how a study was run, by their name in the file
# (.rocrate_study_terms).
_rocrate_study_terms: dict[str, str] = {
    "populationOfConcern": "ddi:PopulationOfConcern",
    "targetSampleSize": "ddi:OverallTargetSampleSize",
    "obtainedDate": "ddi:DataCollectionDate",
    "eventType": "ddi:EventType",
    "dataCollectionMethodology": "ddi:DataCollectionMethodology",
    "purpose": "ddi:Purpose",
}

# The schema.org type of a work a paper cites, by its bib_type (.rocrate_reference_types).
_rocrate_reference_types: dict[str, str] = {
    "article": "ScholarlyArticle",
    "journal_article": "ScholarlyArticle",
    "book": "Book",
    "incollection": "Chapter",
    "inbook": "Chapter",
    "chapter": "Chapter",
    "phdthesis": "Thesis",
    "mastersthesis": "Thesis",
    "thesis": "Thesis",
    "techreport": "Report",
    "report": "Report",
    "software": "SoftwareSourceCode",
    "dataset": "Dataset",
}


def _plain(v: Any) -> Any:
    """A cell as a plain value; a missing one ``None``."""
    if hasattr(v, "item") and not isinstance(v, list | tuple | dict | str):
        try:
            v = v.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(v, list | tuple | dict | pd.DataFrame | pd.Series):
        return v
    return None if is_missing(v) else v


def _rocrate_context() -> list[Any]:
    """The @context of every RO-Crate metacheck writes (``.rocrate_context()``)."""
    return [
        "https://w3id.org/ro/crate/1.3/context",
        {
            "metacheck": "https://scienceverse.org/schema/metacheck/terms/",
            "ddi": "https://ddialliance.org/Specification/DDI-Lifecycle/3.3/",
            **_repo_metadata_ddi_terms,
            **_rocrate_study_terms,
        },
    ]


def _rocrate_ref(ids: Sequence[Any]) -> list[dict[str, Any]]:
    """References to entities by their @id (``.rocrate_ref()``): always an array."""
    from metacheck.fair.metadata import _RList

    return _RList({"@id": x} for x in ids)


def _rocrate_descriptor() -> dict[str, Any]:
    """The metadata descriptor of the crate (``.rocrate_descriptor()``)."""
    return {
        "@id": "ro-crate-metadata.json",
        "@type": "CreativeWork",
        "conformsTo": {"@id": "https://w3id.org/ro/crate/1.3"},
        "about": {"@id": "./"},
    }


# characters utils::URLencode(reserved = FALSE) leaves as they are
_URI_SAFE = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~:/?#[]@!$&'()*+,;="
)
_ESCAPE_RE = re.compile(r"%[0-9A-Fa-f]{2}")


def _repo_metadata_id_one(path: Any) -> str | None:
    if is_missing(path):
        return None
    p = str(path).replace("\\", "/")
    # (a path that already holds an escape is taken as encoded, as URLencode() does)
    if _ESCAPE_RE.search(p):
        return p
    return "".join(
        ch if ch in _URI_SAFE else "".join(f"%{b:02X}" for b in ch.encode("utf-8")) for ch in p
    )


def _repo_metadata_id(path: Any) -> Any:
    """A path as the @id of a file in an RO-Crate (``.repo_metadata_id()``).

    Relative to the top of the repository, with "/" between folders and the characters a URI
    cannot hold (a space, for one) percent-encoded. One path gives one id, a sequence a list.
    """
    if isinstance(path, str) or path is None or not isinstance(path, Sequence | pd.Series):
        return _repo_metadata_id_one(path)
    return [_repo_metadata_id_one(p) for p in list(path)]


# ── variables ────────────────────────────────────────────────────────────────


def _rocrate_variables(
    variables: Sequence[Mapping[str, Any]], file_ids: Sequence[str] | None = None
) -> dict[str, Any]:
    """The variables as entities "#variable-<n>" that link to their file (``.rocrate_variables()``).

    *variables* are those of :func:`_repo_metadata_variables` (each with the path of its file
    as "metacheck:sourceFile"). With *file_ids*, a variable whose file is not among them is left
    out. The columns of a table without column names are not written; ``unnamed`` gives, by
    the file's @id, how many columns such a file has. Returns ``entities``, ``ids``,
    ``file`` (each variable's file @id), ``of_file`` (by such an @id, which of them are in that
    file), ``table`` and ``unnamed``.
    """
    variables = list(variables)
    file = [_repo_metadata_id_one(v.get("metacheck:sourceFile")) for v in variables]
    if file_ids is not None:
        known = set(file_ids)
        keep = [f in known for f in file]
        variables = [v for v, k in zip(variables, keep, strict=True) if k]
        file = [f for f, k in zip(file, keep, strict=True) if k]
    no_names = [
        isinstance(v.get("metacheck:table"), Mapping)
        and v["metacheck:table"].get("metacheck:tableKind") == "no column names"
        for v in variables
    ]
    unnamed: dict[str, int] = {}
    for f, nn in zip(file, no_names, strict=True):
        if nn and f is not None:
            unnamed[f] = unnamed.get(f, 0) + 1
    variables = [v for v, nn in zip(variables, no_names, strict=True) if not nn]
    file = [f for f, nn in zip(file, no_names, strict=True) if not nn]
    ids = [f"#variable-{i + 1}" for i in range(len(variables))]
    entities = []
    for i, v in enumerate(variables):
        e: dict[str, Any] = {"@id": ids[i]}
        for k, val in v.items():
            if k == "metacheck:table":
                continue  # said of the file, see _rocrate_table_fields()
            if k == "metacheck:sourceFile":
                if file[i] is not None:
                    e[k] = {"@id": file[i]}
                continue
            e[k] = val
        entities.append(e)
    of_file: dict[str, list[int]] = {}
    for i, f in enumerate(file):
        if f is not None:
            of_file.setdefault(f, []).append(i)
    return {
        "entities": entities,
        "ids": ids,
        "file": file,
        "of_file": of_file,
        "table": [v.get("metacheck:table") for v in variables],
        "unnamed": unnamed,
    }


# The OpenScales specification the scales' .osd files follow
_rocrate_osd_spec = (
    "https://github.com/stmueller/OpenScales/blob/main/documentation/SPECIFICATION.md"
)

_SCALE_REL_RENAME: dict[str, str] = {
    "n_complete": "nComplete",
    "alpha": "alpha",
    "alpha_standardized": "alphaStandardized",
    "omega_total": "omegaTotal",
    "mean_r": "meanInterItemCorrelation",
    "alpha_as_stored": "alphaAsStored",
    "item_rest_r": "itemRestCorrelation",
}

_WIN_RESERVED_RE = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])$", re.IGNORECASE)


def _deep_identical(a: Any, b: Any) -> bool:
    """Structural equality treating ``NaN == NaN`` (matches R's ``identical()`` on OSD dicts)."""
    if a is b:
        return True
    if isinstance(a, float) and isinstance(b, float):
        return (math.isnan(a) and math.isnan(b)) or a == b
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if len(a) != len(b) or list(a.keys()) != list(b.keys()):
            return False
        return all(_deep_identical(a[k], b[k]) for k in a)
    if isinstance(a, list | tuple) and isinstance(b, list | tuple):
        if len(a) != len(b):
            return False
        return all(_deep_identical(x, y) for x, y in zip(a, b, strict=True))
    return bool(a == b)


def _rocrate_scales(
    scales: Sequence[Mapping[str, Any]],
    unassigned: Mapping[str, Sequence[str]],
    vars: Mapping[str, Any],
    taken: str | Sequence[str] = (),
) -> dict[str, Any]:
    """Scale entities (``metacheck:Scale``), item links, and ``openscales/<code>/<code>.osd`` files.

    Port of ``R/rocrate.R::.rocrate_scales()``. Never mutates *scales*,
    *unassigned*, or *vars*.
    """
    from metacheck.fair.metadata import _RList

    taken_set = {taken} if isinstance(taken, str) else set(taken)
    taken_lower = {str(p).lower() for p in taken_set}
    variables = [dict(v) for v in vars["entities"]]
    var_ids = list(vars["ids"])
    var_files = list(vars["file"])
    vname = [
        None if (v.get("name") is None or is_missing(v.get("name"))) else str(v["name"])
        for v in variables
    ]
    key_index: dict[str, int] = {}
    for j in range(len(variables) - 1, -1, -1):
        key_index[f"{var_files[j]}\x01{vname[j]}"] = j

    in_scale: list[list[str]] = [[] for _ in variables]
    entities: list[dict[str, Any]] = []
    by_file: dict[str, list[str]] = {}
    free: dict[str, list[str]] = {}
    osd_files: dict[str, Any] = {}
    osd_about: dict[str, list[str]] = {}
    osd_seen: list[tuple[str, Any]] = []

    for k, s in enumerate(scales, start=1):
        fid = _repo_metadata_id_one(s.get("file"))
        assert fid is not None
        sid = f"#scale-{k}"
        items = [str(it) for it in (s.get("items") or ())]
        at = [key_index.get(f"{fid}\x01{it}") for it in items]
        for var_j in at:
            if var_j is not None:
                in_scale[var_j].append(sid)
        by_file.setdefault(fid, []).append(sid)

        rel_in = s.get("reliability")
        rel: dict[str, Any] | None = None
        if isinstance(rel_in, Mapping) and len(rel_in) > 0:
            rel_map: Mapping[str, Any] = rel_in
            rel = {_SCALE_REL_RENAME.get(rk, rk): rv for rk, rv in rel_map.items()}

        osd_id: str | None = None
        o = s.get(".osd")
        if isinstance(o, Mapping) and len(o) > 0:
            seen_id = next((pid for pid, prev in osd_seen if _deep_identical(prev, o)), None)
            if seen_id is not None:
                osd_id = seen_id
            else:
                si = (
                    (o.get("definition") or {}).get("scale_info")
                    if isinstance(o.get("definition"), Mapping)
                    else None
                )
                raw_code = str(si.get("code") or "") if isinstance(si, Mapping) else ""
                code = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_code)
                if not code:
                    code = "scale"
                # a name Windows reserves for a device (CON, NUL, COM1, ...) cannot be
                # a file or folder there, also with an extension: "con" becomes "con_"
                if _WIN_RESERVED_RE.match(code):
                    code = f"{code}_"

                def osd_path(cd: str) -> str:
                    return f"openscales/{cd}/{cd}.osd"

                stem = code
                suffix_i = 1
                # compared without regard to case: on Windows and pCloud "SWLS" and
                # "swls" are one folder, so the second would overwrite the first
                while osd_path(code).lower() in taken_lower:
                    suffix_i += 1
                    code = f"{stem}-{suffix_i}"
                osd_id = osd_path(code)
                taken_lower.add(osd_id.lower())
                osd_seen.append((osd_id, o))
                o_out = copy.deepcopy(dict(o))
                if isinstance(o_out.get("definition"), dict) and isinstance(
                    o_out["definition"].get("scale_info"), dict
                ):
                    o_out["definition"]["scale_info"]["code"] = code
                osd_files[osd_id] = o_out
            osd_about.setdefault(osd_id, []).append(sid)

        matched_ids = [var_ids[j] for j in at if j is not None]
        raw_entity: dict[str, Any] = {
            "@id": sid,
            "@type": "metacheck:Scale",
            "name": s.get("name"),
            "subjectOf": {"@id": osd_id} if osd_id is not None else None,
            "metacheck:sourceFile": {"@id": fid},
            "metacheck:sameDataIn": _RList(
                {"@id": _repo_metadata_id_one(f)} for f in s["same_data"]
            )
            if s.get("same_data")
            else None,
            "metacheck:instrumentCode": s.get("code"),
            "metacheck:abbreviation": s.get("abbreviation"),
            "metacheck:nameSource": s.get("name_source"),
            "metacheck:nameConfidence": s.get("confidence"),
            "metacheck:occasion": s.get("occasion"),
            "metacheck:numberOfItems": len(items),
            "metacheck:items": _rocrate_ref(matched_ids) if matched_ids else None,
            "metacheck:itemNames": _RList(items),
            "metacheck:referenceItemCount": s.get("reference_items"),
            "metacheck:responseOptions": s.get("response"),
            "metacheck:itemScoring": "correct (1) or incorrect (0)"
            if s.get("item_scoring") == "correct_incorrect"
            else None,
            "metacheck:totalOnly": True if s.get("total_only") is True else None,
            "metacheck:reliability": rel,
            "metacheck:reversedItems": _RList(s["reversed"]) if s.get("reversed") else None,
            "metacheck:evidence": s.get("evidence") if s.get("evidence") else None,
            "metacheck:selectionProbability": s.get("rule_p"),
            "metacheck:proposedBy": s.get("rule_sources"),
            "metacheck:scoredAs": s.get("scored_as"),
        }
        entities.append({ek: ev for ek, ev in raw_entity.items() if ev is not None})

    for f, ucols in (unassigned or {}).items():
        fid = _repo_metadata_id_one(f)
        if fid is None:
            continue
        matched = [
            var_ids[var_j] for c in ucols if (var_j := key_index.get(f"{fid}\x01{c}")) is not None
        ]
        if matched:
            existing = free.get(fid, [])
            free[fid] = list(dict.fromkeys([*existing, *matched]))

    for j, sids in enumerate(in_scale):
        if sids:
            variables[j]["metacheck:inScale"] = _rocrate_ref(list(dict.fromkeys(sids)))

    osd_entities = [
        {
            "@id": p,
            "@type": "File",
            "name": os.path.basename(p),
            "description": "The scale's definition in the OpenScales format (OSD 1.1.0).",
            "encodingFormat": "application/json",
            "conformsTo": {"@id": _rocrate_osd_spec},
            "about": _rocrate_ref(osd_about[p]),
        }
        for p in osd_files
    ]
    return {
        "entities": entities,
        "variables": variables,
        "by_file": by_file,
        "free": free,
        "osd_entities": osd_entities,
        "osd_files": osd_files,
    }


def _rocrate_table_fields(
    id: str, vars: Mapping[str, Any], rows_of: Mapping[str, float]
) -> dict[str, Any]:
    """What a data table's File entity says of its rows and variables (``.rocrate_table_fields()``)."""
    at = vars["of_file"].get(id, ())
    mine = [vars["ids"][i] for i in at]
    tables: list[Any] = []
    for i in at:
        if vars["table"][i] not in tables:
            tables.append(vars["table"][i])
    # the kind of table and its unit, when the file is one table
    table = tables[0] if len(tables) == 1 else None
    if not mine and id in vars["unnamed"]:
        table = {
            "metacheck:tableKind": "no column names",
            "metacheck:columnCount": int(vars["unnamed"][id]),
        }
    out: dict[str, Any] = {}
    if id in rows_of:
        out["caseQuantity"] = rows_of[id]
    if mine:
        out["metacheck:variableCount"] = len(mine)
    if table:
        out.update(table)
    if mine:
        out["metacheck:variables"] = _rocrate_ref(mine)
    return out


def _rocrate_rows(cols: Any, path_of: Mapping[str, str]) -> dict[str, float]:
    """The number of rows of each data table, by its path (``.rocrate_rows()``).

    The most values (observed and missing) of any of its columns.
    """
    if (
        not isinstance(cols, pd.DataFrame)
        or not len(cols)
        or not {"n", "n_missing"} <= set(cols.columns)
    ):
        return {}
    src = [
        path_of.get(s, s) if not is_missing(s) else None
        for s in cols.get("source_file", pd.Series([None] * len(cols))).tolist()
    ]
    n = pd.to_numeric(cols["n"], errors="coerce").astype("float64") + pd.to_numeric(
        cols["n_missing"], errors="coerce"
    ).astype("float64")
    out: dict[str, float] = {}
    for s, v in zip(src, n.tolist(), strict=True):
        if v != v or s is None:  # NaN
            continue
        out[s] = max(out.get(s, v), v)
    from metacheck._r import r_sort_key

    return {k: out[k] for k in sorted(out, key=r_sort_key)}


def _repo_metadata_sheets(cols: Any, path_of: Mapping[str, str]) -> pd.DataFrame:
    """The tables of data_check that are a sheet of a spreadsheet (``.repo_metadata_sheets()``).

    data_check names such a table "file [sheet]" (#789): ``key`` is that name, ``path`` the
    path of the spreadsheet in the repository and ``sheet`` the sheet.
    """
    none = pd.DataFrame(
        {
            "key": pd.Series([], dtype="string"),
            "path": pd.Series([], dtype="string"),
            "sheet": pd.Series([], dtype="string"),
        }
    )
    if not isinstance(cols, pd.DataFrame) or not len(cols) or "sheet" not in cols.columns:
        return none
    seen: set[tuple[Any, Any]] = set()
    rows = []
    for key, sheet in zip(cols["source_file"].tolist(), cols["sheet"].tolist(), strict=True):
        key, sheet = _plain(key), _plain(sheet)
        if (key, sheet) in seen:
            continue
        seen.add((key, sheet))
        if key is None or sheet is None or sheet == "":
            continue
        key, sheet = str(key), str(sheet)
        suffix = f" [{sheet}]"
        if key in path_of or not key.endswith(suffix) or len(key) <= len(suffix):
            continue
        file = key[: len(key) - len(suffix)]
        rows.append((key, path_of.get(file, file), sheet))
    if not rows:
        return none
    return pd.DataFrame(
        {
            "key": pd.Series([r[0] for r in rows], dtype="string"),
            "path": pd.Series([r[1] for r in rows], dtype="string"),
            "sheet": pd.Series([r[2] for r in rows], dtype="string"),
        }
    )


class _Variables(list):  # type: ignore[type-arg]
    """The variables of :func:`_repo_metadata_variables`, with their Psych-DS form in
    ``psychds`` (R's attribute "psychds")."""

    psychds: list[dict[str, Any]]

    def __init__(self, items: Sequence[Any] = (), psychds: Sequence[Any] = ()) -> None:
        super().__init__(items)
        self.psychds = list(psychds)


_TABLE_FIELDS = {
    "table_kind": "metacheck:tableKind",
    "unit_column": "metacheck:unitVariable",
    "rows_per_unit": "metacheck:rowsPerUnit",
    "unit_evidence": "metacheck:unitEvidence",
}


def _repo_metadata_variables(cols: Any, labels: Any, path_of: Mapping[str, str]) -> _Variables:
    """The variables of the data files (``.repo_metadata_variables()``).

    The PropertyValue objects of ``_FAIR_repo_variable_measured()``, each with the DDI name
    for every field that has one, the example values data_check found and, as
    "metacheck:sourceFile", the path of its file (with the sheet as "metacheck:sheet" for a
    sheet of a spreadsheet with several tables). The same variables with the names a Psych-DS
    ``dataset_description.json`` uses are the attribute ``psychds``.
    """
    from metacheck.fair.metadata import _FAIR_repo_variable_measured

    if not isinstance(cols, pd.DataFrame) or not len(cols):
        return _Variables()
    vars_ = _FAIR_repo_variable_measured(cols, labels, dict(path_of))
    n = len(cols)
    src_raw = cols["source_file"].tolist() if "source_file" in cols.columns else [None] * n
    src = [path_of.get(s, s) if s is not None else None for s in (_plain(x) for x in src_raw)]
    names = cols["column_name"].tolist() if "column_name" in cols.columns else [None] * n
    keys = [f"{s if s is not None else 'NA'}\r{_plain(c)}" for s, c in zip(src, names, strict=True)]
    samples_col = cols["sample_values"].tolist() if "sample_values" in cols.columns else [None] * n
    row_of: dict[str, int] = {}
    for i, k in enumerate(keys):
        row_of.setdefault(k, i)
    sheets = _repo_metadata_sheets(cols, path_of)
    sheet_of = {
        k: (p, s)
        for k, p, s in reversed(
            list(
                zip(
                    sheets["key"].tolist(),
                    sheets["path"].tolist(),
                    sheets["sheet"].tolist(),
                    strict=True,
                )
            )
        )
    }
    has_kind = all(f in cols.columns for f in _TABLE_FIELDS)

    ddi_out: list[dict[str, Any]] = []
    psychds_out: list[dict[str, Any]] = []
    for v in vars_:
        file = v.get("metacheck:sourceFile")
        key = f"{file if file is not None else 'NA'}\r{v.get('name')}"
        r = row_of.get(key)
        sample = _plain(samples_col[r]) if r is not None else None
        table: dict[str, Any] | None = None
        if has_kind and r is not None:
            table = {}
            for f, name in _TABLE_FIELDS.items():
                val = _plain(cols[f].iloc[r])
                if val is not None:
                    table[name] = val
        sheet: dict[str, Any] | None = None
        if file is not None and file in sheet_of:
            sheet = {"metacheck:sheet": sheet_of[file][1]}
            file = sheet_of[file][0]
        psychds = {k: val for k, val in v.items() if k != "metacheck:sourceFile"}
        if sheet:
            psychds.update(sheet)
        if file is not None:
            psychds["metacheck:sourceFile"] = file
        ddi = {
            _repo_metadata_ddi_rename.get(k, k): val
            for k, val in v.items()
            if k not in ("metacheck:valueLabels", "metacheck:sourceFile")
        }
        # Example values: the distinct ones among the first five values; none where every
        # value is listed with its count, and none for an identifier, free text or a column
        # in which every value differs
        private = ddi.get("metacheck:role") == "identifier" or ddi.get("metacheck:shape") in (
            "all different",
            "free text",
        )
        sample_text: str | None = None
        if (
            isinstance(sample, str)
            and sample
            and not private
            and ddi.get("categoryStatistic") is None
        ):
            seen: list[str] = []
            for part in sample.split(" | "):
                if part not in seen:
                    seen.append(part)
            sample_text = " | ".join(seen)
        if sample_text:
            ddi["metacheck:sampleValues"] = sample_text
        if sheet:
            ddi.update(sheet)
        if table:
            ddi["metacheck:table"] = table
        ddi["metacheck:sourceFile"] = file
        ddi_out.append(ddi)
        psychds_out.append(psychds)
    return _Variables(ddi_out, psychds_out)


def _repo_metadata_tables(cols: Any, structure_df: Any, labels: Any) -> dict[str, Any]:
    """The variables and the number of rows of the data tables (``.repo_metadata_tables()``).

    From data_check's tables (*cols*, and *structure_df*, which gives the path in the
    repository for a source_file) and codebook_check's (*labels*).
    """
    path_of: dict[str, str] = {}
    if isinstance(structure_df, pd.DataFrame) and {"source_file", "file_path"} <= set(
        structure_df.columns
    ):
        for s, p in zip(
            structure_df["source_file"].tolist(), structure_df["file_path"].tolist(), strict=True
        ):
            s, p = _plain(s), _plain(p)
            if s is not None and p is not None and s not in path_of:
                path_of[str(s)] = str(p)
    return {
        "variables": _repo_metadata_variables(cols, labels, path_of),
        "rows": _rocrate_rows(cols, path_of),
    }


# ── the paper ────────────────────────────────────────────────────────────────


def _rocrate_paper(
    authors: pd.DataFrame,
    doi_url: str | None,
    title: Any,
    funding: Mapping[str, Any] | None,
    references: Mapping[str, Any] | None = None,
    *,
    paper: Any = None,
) -> dict[str, Any]:
    """What a paper tells about the data, as RO-Crate entities (``.rocrate_paper()``).

    The paper itself (``paper_entity``), the authors (``author_entities``, ``contacts``),
    their CRediT roles (``credit``), the funding (``grant``, ``funders``), the works the paper
    cites (``reference_entities``), and the root's ``citation``, ``author`` ("unknown"
    without authors) and ``funding``. A paper with references but no DOI is "#paper".
    """
    from metacheck.fair.metadata import (
        _FAIR_repo_credit_entities,
        _FAIR_repo_unknown,
        _RList,
    )

    au = authors
    refs = references or {"entities": [], "ids": [], "journals": []}
    paper_id = doi_url if doi_url is not None else ("#paper" if refs["ids"] else None)

    def col(name: str) -> list[Any]:
        return [_plain(v) for v in au[name].tolist()] if name in au.columns else [None] * len(au)

    a_id, a_name, a_aff, a_email = col("id"), col("name"), col("affiliation"), col("email")
    a_corr = [bool(v) for v in col("corresponding")]
    author_entities = []
    for i in range(len(au)):
        e: dict[str, Any] = {"@id": a_id[i], "@type": "Person", "name": a_name[i]}
        if a_aff[i] is not None:
            e["affiliation"] = a_aff[i]
        if a_email[i] is not None:
            e["email"] = a_email[i]
            if a_corr[i]:
                e["contactPoint"] = {"@id": f"mailto:{a_email[i]}"}
        author_entities.append(e)
    contacts = [
        {
            "@id": f"mailto:{a_email[i]}",
            "@type": "ContactPoint",
            "contactType": "corresponding author",
            "email": a_email[i],
            "name": a_name[i],
        }
        for i in range(len(au))
        if a_corr[i] and a_email[i] is not None
    ]
    credit = _FAIR_repo_credit_entities(au)
    paper_entity: list[dict[str, Any]] = []
    if paper_id is not None:
        pe: dict[str, Any] = {"@id": paper_id, "@type": "ScholarlyArticle"}
        if title is not None:
            pe["name"] = title
        if paper is not None:
            from metacheck.fair.metadata import _FAIR_repo_info

            pub_date = _FAIR_repo_info(paper, "published_date")
            if _has(pub_date):
                pe["datePublished"] = _text(pub_date)
            lang = _FAIR_repo_info(paper, "language")
            if _has(lang):
                pe["inLanguage"] = _text(lang)
            lic = _FAIR_repo_info(paper, "license_url") or _FAIR_repo_info(paper, "license_spdx")
            if _has(lic):
                pe["license"] = _text(lic)
            same_as: list[str] = []
            pmid = _FAIR_repo_info(paper, "pmid")
            if _has(pmid):
                same_as.append(f"https://pubmed.ncbi.nlm.nih.gov/{_text(pmid)}/")
            pmcid = _FAIR_repo_info(paper, "pmcid")
            if _has(pmcid):
                same_as.append(f"https://pmc.ncbi.nlm.nih.gov/articles/{_text(pmcid)}/")
            arxiv = _FAIR_repo_info(paper, "arxiv")
            if _has(arxiv):
                same_as.append(f"https://arxiv.org/abs/{_text(arxiv)}")
            if same_as:
                pe["sameAs"] = same_as[0] if len(same_as) == 1 else _RList(same_as)
        if refs["ids"]:
            pe["citation"] = _rocrate_ref(refs["ids"])
        paper_entity = [pe]
    funders: list[dict[str, Any]] = []
    grant: list[dict[str, Any]] = []
    if funding is not None:
        fnames = list(funding.get("funders") or [])
        awards = list(funding.get("awards") or [])
        raw_fids = list(funding.get("funder_ids") or [])
        funder_ids = [
            raw_fids[k] if k < len(raw_fids) and _has(raw_fids[k]) else f"#funder-{k + 1}"
            for k in range(len(fnames))
        ]
        funders = [
            {"@id": funder_ids[k], "@type": "Organization", "name": f} for k, f in enumerate(fnames)
        ]
        g: dict[str, Any] = {"@id": "#funding", "@type": "Grant", "name": "Funding"}
        if funding.get("statement") is not None:
            g["description"] = funding["statement"]
        if awards:
            g["identifier"] = _RList(awards)
        if funders:
            g["funder"] = _rocrate_ref(funder_ids)
        grant = [g]
    return {
        "paper_entity": paper_entity,
        "author_entities": author_entities,
        "contacts": contacts,
        "credit": credit,
        "grant": grant,
        "funders": funders,
        "reference_entities": [*refs["entities"], *refs["journals"]],
        "citation": {"@id": paper_id} if paper_id is not None else None,
        "author": _rocrate_ref(a_id) if len(au) else _FAIR_repo_unknown,
        "funding": {"@id": "#funding"} if grant else None,
    }


def _has(x: Any) -> bool:
    x = _plain(x)
    if x is None or isinstance(x, list | tuple | dict | pd.DataFrame | pd.Series):
        return False
    if isinstance(x, float) and x != x:
        return False
    return bool(str(x).strip())


def _text(x: Any) -> str:
    """``as.character()`` of one value: a whole double without its ".0"."""
    from metacheck._r import as_character

    return str(as_character(x))


_DOI_PREFIX_RE = re.compile(r"^(https?://(dx\.)?doi\.org/|doi:\s*)")


def _clean_doi(d: Any) -> str | None:
    if not _has(d):
        return None
    return _DOI_PREFIX_RE.sub("", str(_plain(d)).strip(), count=1).lower()


def _slug(x: str) -> str:
    return re.sub(r"(^-|-$)", "", re.sub(r"[^a-z0-9]+", "-", x.lower()))


def _author_names(au: Any) -> list[str]:
    """The authors of a reference: Crossref's given and family names, or the paper's list
    ("Bates, D; Maechler, M")."""
    rows: list[Mapping[str, Any]] | None = None
    if isinstance(au, pd.DataFrame):
        rows = cast("list[Mapping[str, Any]]", au.to_dict("records")) if len(au) else None
    elif isinstance(au, list | tuple) and au and all(isinstance(a, Mapping) for a in au):
        rows = list(au)
    if rows is not None:
        names = []
        for r in rows:
            fam = _plain(r.get("family"))
            given = _plain(r.get("given"))
            lit = _plain(r.get("literal"))
            fam_t = "" if fam is None else str(fam)
            tail = "" if given is None or str(given) == "" else f", {given}"
            joined = f"{fam_t}{tail}".strip()
            if not joined and lit is not None and str(lit).strip():
                joined = str(lit).strip()
            names.append(joined)
    elif _has(au):
        names = [p.strip() for p in str(_plain(au)).split(";")]
    else:
        names = []
    return [n for n in names if n and n != ","]


def _rocrate_references(paper: Any, own_doi: str | None = None) -> dict[str, Any]:
    """The works a paper cites, as RO-Crate entities (``.rocrate_references()``).

    From its reference list (``paper.bib``) and Crossref's matches (``paper.bib_match``): a
    matched reference as Crossref gives it, else as read from the paper
    ("metacheck:referenceSource"), with "metacheck:referenceText", the reference as printed. A
    reference with a DOI has its DOI address as @id, else "#reference-<bib_id>"; a work listed
    twice is described once, and the paper's citation of itself is left out. Returns
    ``entities``, ``ids`` and ``journals`` (Periodical entities).
    """
    from metacheck.fair.metadata import _RList

    none: dict[str, Any] = {"entities": [], "ids": [], "journals": []}
    bib = getattr(paper, "bib", None) if paper is not None else None
    if not isinstance(bib, pd.DataFrame) or not len(bib) or "bib_id" not in bib.columns:
        return none
    match = getattr(paper, "bib_match", None)
    if not isinstance(match, pd.DataFrame) or not len(match) or "bib_id" not in match.columns:
        match = None
    texts = getattr(paper, "text", None)
    text_of: dict[str, Any] = {}
    if isinstance(texts, pd.DataFrame) and {"text_id", "text"} <= set(texts.columns):
        for tid, t in zip(texts["text_id"].tolist(), texts["text"].tolist(), strict=True):
            key = _text(tid)
            if key not in text_of:
                text_of[key] = _plain(t)

    def val(df: pd.DataFrame | None, i: int, f: str) -> Any:
        if df is None or f not in df.columns:
            return None
        return _plain(df[f].iloc[i])

    own = _clean_doi(own_doi)
    match_ids = [_plain(x) for x in match["bib_id"].tolist()] if match is not None else []
    entities: list[dict[str, Any]] = []
    ids: list[str] = []
    journals: list[dict[str, Any]] = []
    for i in range(len(bib)):
        bid = _plain(bib["bib_id"].iloc[i])
        m: int | None = None
        if match is not None and bid is not None:
            for j, x in enumerate(match_ids):
                if x is not None and _text(x) == _text(bid):
                    m = j
                    break
        src = match if m is not None else bib
        k = m if m is not None else i
        doi = _clean_doi(val(src, k, "doi"))
        if doi is None and m is not None:
            doi = _clean_doi(val(bib, i, "doi"))
        if doi is not None and own is not None and doi == own:
            continue
        id_ = f"https://doi.org/{doi}" if doi is not None else f"#reference-{_text(bid)}"
        if id_ in ids:
            continue
        names = _author_names(val(src, k, "authors"))
        type_ = val(src, k, "bib_type")
        journal = val(src, k, "container")
        jid = None
        if _has(journal):
            jid = f"#journal-{_slug(str(journal))}"
            if jid not in [j["@id"] for j in journals]:
                journals.append({"@id": jid, "@type": "Periodical", "name": _text(journal)})
        first, last = val(src, k, "first_page"), val(src, k, "last_page")
        pages = (
            f"{_text(first)}-{_text(last)}"
            if _has(first) and _has(last)
            else (_text(first) if _has(first) else None)
        )
        year = val(src, k, "year")
        url = val(src, k, "url")
        raw = (
            text_of.get(_text(val(bib, i, "text_id")))
            if val(bib, i, "text_id") is not None
            else None
        )
        title = val(src, k, "title")
        volume, issue = val(src, k, "volume"), val(src, k, "issue")
        e: dict[str, Any] = {
            "@id": id_,
            "@type": _rocrate_reference_types.get(str(type_), "CreativeWork")
            if _has(type_)
            else "CreativeWork",
        }
        if _has(title):
            e["name"] = _text(title)
        if names:
            e["author"] = _RList(names)
        if _has(year):
            e["datePublished"] = _text(year)
        if jid is not None:
            e["isPartOf"] = {"@id": jid}
        if pages is not None:
            e["pagination"] = pages
        if _has(volume):
            e["metacheck:volume"] = _text(volume)
        if _has(issue):
            e["metacheck:issue"] = _text(issue)
        if doi is None and _has(url):
            e["url"] = _text(url)
        if m is not None:
            svc = val(match, m, "service")
            svc_map = {
                "crossref": "Crossref",
                "datacite": "DataCite",
                "openalex": "OpenAlex",
                "pubmed": "PubMed",
                "europepmc": "Europe PMC",
            }
            e["metacheck:referenceSource"] = (
                svc_map.get(str(svc).strip().lower(), str(svc).strip()) if _has(svc) else "Crossref"
            )
        else:
            e["metacheck:referenceSource"] = "the paper"
        if _has(raw):
            e["metacheck:referenceText"] = str(raw)
        entities.append(e)
        ids.append(id_)
    return {"entities": entities, "ids": ids, "journals": journals}


# ── how the study was run ────────────────────────────────────────────────────


def _rocrate_study(ops: Any, pid: Any) -> dict[str, Any]:
    """How the study was run, for a folder of one study (``.rocrate_study()``)."""
    from metacheck.fair.metadata import (
        _FAIR_repo_lifecycle_entities,
        _FAIR_repo_lifecycle_ids,
        _FAIR_repo_study_design_entity,
    )

    design = [_FAIR_repo_study_design_entity(ops, pid)]
    lifecycle = _FAIR_repo_lifecycle_entities()
    return {
        "design": design,
        "lifecycle": lifecycle,
        "about": [
            *_rocrate_ref(["#study-design"]),
            *_rocrate_ref([f"#lifecycle-{x}" for x in _FAIR_repo_lifecycle_ids]),
        ],
    }


def _rocrate_encode_ids(graph: Sequence[Any], paths: Sequence[Any]) -> list[Any]:
    """The same *graph* with every @id that is one of the file *paths* written as the @id of a
    file (``.rocrate_encode_ids()``): percent-encoded, as a URI must be."""
    enc: dict[str, str] = {}
    for p in paths:
        if p is None or is_missing(p) or p == "":
            continue
        e = _repo_metadata_id_one(p)
        if e is not None and e != p:
            enc[str(p)] = e
    if not enc:
        return list(graph)

    def walk(x: Any) -> Any:
        if isinstance(x, Mapping):
            out = dict(x)
            i = out.get("@id")
            if isinstance(i, str) and i in enc:
                out["@id"] = enc[i]
            for k, v in out.items():
                if isinstance(v, Mapping | list):
                    out[k] = walk(v)
            return out
        if isinstance(x, list):
            items = [walk(v) for v in x]
            return type(x)(items) if type(x) is not list else items
        return x

    return [walk(g) for g in graph]
