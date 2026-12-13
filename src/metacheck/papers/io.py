"""Reading and writing bibr JSON (``.read_bibr()``, ``paper_write()``, ...)."""

from __future__ import annotations

import importlib
import math
import os
from collections.abc import Mapping, Sequence
from importlib import resources
from os import PathLike
from pathlib import Path
from typing import Any

import orjson
import pandas as pd

from metacheck._r.base import as_character
from metacheck._r.regex import gsub
from metacheck._save_path import NO_SAVE_PATH, require_save_path
from metacheck._values import is_missing
from metacheck.papers.model import Paper, PaperList
from metacheck.papers.schema import coerce_table, records_to_frame

__all__ = [
    "demofile",
    "demopaper",
    "from_bibr",
    "paper",
    "paper_write",
    "read_bibr",
    "test_paper",
]

# Tables .read_bibr() copies from the JSON, in the order it reads them; any
# other top-level key (info_match, funding, ...) is kept in `Paper.extra`.
_BIBR_TABLES = ("author", "bib", "eq", "figure", "url", "section", "table", "text", "xref")


def _field(x: Any, name: str) -> Any:
    """The value of key *name* of a parsed JSON object (``None`` when it has none).

    metacheck reads these with R's ``$``, which also matches a unique prefix
    of a key: a file without ``bib`` but with ``bib_match`` reads the
    ``bib_match`` rows as its references, one without ``info`` or ``metadata``
    reads ``info_match`` or ``metadata_match`` as its own metadata (U25). The
    key must match exactly here.
    """
    return x.get(name) if isinstance(x, Mapping) else None


def _empty_paper(paper_id: str | None = None) -> Paper:
    """Port of ``R/paper.R::paper()``: an empty paper in the form every reader gives.

    The paper is in bibr export schema 12.x form, with the same tables and columns as a
    paper read from a file: an info table of one row (all missing but ``schema_version``
    "12.0") and empty tables. Its extraction block names the software that made it
    (pytacheck, as the converter of every 12.x file it writes; D4).
    """
    from metacheck.io.bibr12 import _bibr12_info, _bibr12_paper, _converter

    producer = {k: v for k, v in _converter().items() if k != "build_sha"}
    info = _bibr12_info({}, {}, "12.0", {"producer": producer})
    return _bibr12_paper(paper_id, info, {}, {"producer": producer, "warnings": []})


def paper(paper_id: str | None = None) -> Paper:
    """``metacheck::paper()``: an empty paper in bibr export schema 12.x form.

    Every table a paper read from a file has, with no rows; the info table has one row
    (there is a paper), with ``schema_version`` "12.0".
    """
    return _empty_paper(paper_id)


def _info_frame(info: Any) -> pd.DataFrame:
    """Reproduce the ``info`` handling of ``.read_bibr()``.

    ``info`` is an object in current bibr output and a one-element array in
    older output; both become a one-row table whose ``keywords`` cell holds
    the original keywords value, with ``abstract`` dropped.
    """
    if isinstance(info, list):
        record = info[0] if info else {}
        # R: info$keywords of the data frame jsonlite makes is the column, so
        # a flat array is wrapped in one more list (list(c("a", "b"))); an
        # array of one array (what paper_write() writes) is a 1-row matrix,
        # which the nested list already is
        keywords: Any = record.get("keywords")
        if isinstance(keywords, list) and not any(isinstance(e, list | dict) for e in keywords):
            keywords = [keywords]
        row = dict(record)
    elif isinstance(info, Mapping):
        row = dict(info)
        keywords = row.get("keywords")
        # empty values (null, [], {}) become NA
        for key, value in row.items():
            if value is None or (isinstance(value, list | dict) and len(value) == 0):
                row[key] = None
    else:
        row, keywords = {}, None
    if "keywords" in row:
        row["keywords"] = None
    row.pop("abstract", None)
    frame = records_to_frame("info", [row], list(row))
    if "keywords" in frame.columns:
        frame["keywords"] = pd.Series([keywords], dtype=object)
    else:
        frame["keywords"] = pd.Series([keywords], dtype=object)
    return frame


def _clean_url_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in records:
        r = dict(r)
        href = r.get("href")
        if href is not None:
            href = gsub(r"\s", "", str(href))
            href = gsub(r"\.$", "", href)
        r["href"] = href
        out.append(r)
    return out


def _union_columns(records: Sequence[Mapping[str, Any]]) -> list[str]:
    order: dict[str, None] = {}
    for r in records:
        for k in r:
            order.setdefault(k, None)
    return list(order)


def _is_record_list(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(e, Mapping) for e in v)


def _empty_record_frames(records: list[dict[str, Any]], columns: Sequence[str]) -> None:
    """jsonlite's simplification of a column of arrays of objects, in place.

    When every row holds an array whose elements are all objects (an empty
    array included) and one of them is not empty, jsonlite makes each cell a
    data frame, so an empty array is a 0 x 0 data frame, not ``list()``. The
    non-empty cells stay lists of records (the same data to the parity
    harness and to pytacheck's code).
    """
    for col in columns:
        cells: list[Any] = [r.get(col, None) for r in records]
        if (
            cells
            and all(_is_record_list(v) for v in cells)
            and any(len(v) for v in cells)
            and any(not len(v) for v in cells)
        ):
            for r in records:
                if not r[col]:
                    r[col] = pd.DataFrame()


def from_bibr(data: Mapping[str, Any] | Any, include_images: bool = False) -> Paper:
    """Build a :class:`Paper` from parsed bibr JSON (a dict) or a ``bibr.Result``.

    This is the in-memory equivalent of ``.read_bibr()`` and is what the
    bibr integration uses. Output of current bibr (bibr export schema 12.x, a
    root ``schema_version``) is read natively as a 12.x paper
    (:mod:`metacheck.io.bibr12`), any other root ``schema_version`` raises
    metacheck's error, and older payloads are read exactly as metacheck does.
    """
    if not isinstance(data, Mapping):
        data = getattr(data, "data", data)
    if not isinstance(data, Mapping):
        raise TypeError("from_bibr() needs a dict of bibr JSON or a bibr.Result")
    if _field(data, "schema_version") is not None:
        from metacheck.io.bibr12 import _bibr12_from_json

        # the JSON values metacheck would read, detached from the caller's dict
        try:
            data = orjson.loads(orjson.dumps(data, option=orjson.OPT_SERIALIZE_NUMPY))
        except TypeError:
            data = dict(data)
        return _bibr12_from_json(data, include_images, str(data.get("paper_id")))
    return _from_bibr_legacy(data, include_images)


def _from_bibr_legacy(
    data: Mapping[str, Any], include_images: bool, file_name: str | None = None
) -> Paper:
    """``.read_bibr()`` of a file without a root ``schema_version`` (bibr v10.x and older).

    The older form is brought to the 12.x form every paper has
    (:func:`metacheck.io.bibr10._bibr10_to_bibr12`), which also repairs the text and sets
    the columns' types. *file_name* names the file in the message for a layout that cannot
    be converted.
    """
    from metacheck.io.bibr12 import _bibr12_from_paper_object, _written_paper_version

    if _written_paper_version(data) is not None:
        # a 12.x paper saved as a paper object reads back as it was (U259)
        return _bibr12_from_paper_object(data, include_images)
    p = Paper(_field(data, "paper_id"))
    # R: paper$paper_id <- data$paper_id (NULL when missing)
    p.paper_id = _field(data, "paper_id")
    # R: info <- data$info (NULL when absent) still yields a one-row table
    p.info = _info_frame(_field(data, "info"))

    for name in _BIBR_TABLES:
        records = _field(data, name)
        if not records:
            continue
        records = [dict(r) for r in records]
        if name == "url":
            records = _clean_url_records(records)
        columns = _union_columns(records)
        if name == "figure":
            for r in records:
                if not include_images:
                    r["image"] = None
                r.pop("caption", None)
            if "image" not in columns:
                columns.append("image")
            columns = [c for c in columns if c != "caption"]
        if name == "table":
            for r in records:
                r.pop("caption", None)
                contents = r.get("contents")
                if contents is not None:
                    r["contents"] = [
                        list(row) if isinstance(row, list) else row for row in contents
                    ]
            columns = [c for c in columns if c != "caption"]
        _empty_record_frames(records, columns)
        p._set_raw(name, records, columns)

    bib_match = _field(data, "bib_match")
    if bib_match:
        records = [dict(r) for r in bib_match]
        columns = _union_columns(records)
        _empty_record_frames(records, columns)
        p._tables["bib_match"] = None
        p._set_raw("bib_match", records, columns)

    from metacheck.io.bibr10 import _bibr10_to_bibr12

    return _bibr10_to_bibr12(p, file_name)


def read_bibr(file_path: str | PathLike[str], include_images: bool = False) -> Paper:
    """``.read_bibr()``: read one bibr JSON file into a :class:`Paper`.

    A file with a root ``schema_version`` (bibr export schema 11 and later)
    goes to the 12.x reader (:func:`metacheck.io.bibr12.read_bibr12`), which
    reads 12.x and raises metacheck's error for any other version; files
    without one read exactly as before. A file without a ``paper_id`` at its
    root is not bibr output and is refused.
    """
    data = orjson.loads(Path(file_path).read_bytes())
    # a JSON file that is not a paper ("{}", the output of another tool) is no
    # paper: every bibr export has a paper_id at its root (#499). A number is an
    # id too (metacheck refuses it as "no paper_id"; U249).
    pid = data.get("paper_id") if isinstance(data, Mapping) else None
    numeric = isinstance(pid, int | float) and not isinstance(pid, bool)
    if not numeric and (not isinstance(pid, str) or pid == ""):
        raise ValueError(
            f"{os.path.basename(file_path)} is not bibr output (it has no paper_id), "
            "so it cannot be read as a paper"
        )
    if isinstance(data, Mapping) and _field(data, "schema_version") is not None:
        from metacheck.io.bibr12 import _bibr12_from_json

        return _bibr12_from_json(data, include_images, os.path.basename(file_path))
    return _from_bibr_legacy(data, include_images, os.path.basename(file_path))


def _decompress_zstd_bytes(data: bytes) -> bytes:
    """Decompress Zstandard bytes using stdlib 3.14, ``zstandard``, or ``pyarrow``."""
    try:
        stdlib_zstd = importlib.import_module("compression.zstd")

        return bytes(stdlib_zstd.decompress(data))
    except ImportError:
        pass
    try:
        zstandard = importlib.import_module("zstandard")

        return bytes(zstandard.ZstdDecompressor().decompress(data))
    except ImportError:
        pass
    try:
        pa = importlib.import_module("pyarrow")

        return bytes(pa.Codec("zstd").decompress(data))
    except ImportError as exc:
        raise ImportError(
            "Reading .zst / zstd-compressed bibr exports requires Python 3.14+, "
            "pyarrow, or zstandard."
        ) from exc


def read_bibr_parquet(file_path: str | PathLike[str], include_images: bool = False) -> Paper:
    """Read a single-paper nested bibr v13 Parquet export (``?format=parquet`` or ``write_nested_parquet``)."""
    try:
        corpus_mod = importlib.import_module("bibr.export.corpus")
        read_nested_parquet = getattr(corpus_mod, "read_nested_parquet", None)
        if callable(read_nested_parquet):
            payload = read_nested_parquet(file_path)
            return from_bibr(payload, include_images=include_images)
    except ImportError:
        pass
    try:
        pq = importlib.import_module("pyarrow.parquet")
    except ImportError as exc:
        raise ImportError("Reading bibr Parquet files requires pyarrow.") from exc

    table = pq.read_table(file_path)
    if table.num_rows == 0:
        raise ValueError(f"{os.path.basename(file_path)} contains no paper rows")
    row = table.to_pylist()[0]
    for json_col in ("source", "metadata", "extraction"):
        val = row.get(json_col)
        if isinstance(val, str | bytes):
            row[json_col] = orjson.loads(val)
    return from_bibr(row, include_images=include_images)


def read_bibr_parquet_dir(
    dir_path: str | PathLike[str], include_images: bool = False
) -> Paper | PaperList:
    """Read a bibr v13 relational Parquet directory (``<out>/tables/``)."""
    try:
        tables_mod = importlib.import_module("bibr.export.tables")
        iter_papers_from_tables = getattr(tables_mod, "iter_papers_from_tables", None)
    except ImportError:
        iter_papers_from_tables = None
    if not callable(iter_papers_from_tables):
        raise ImportError(
            "Reading bibr relational Parquet table directories requires bibr>=0.9 (with pyarrow)."
        )

    papers = [
        from_bibr(p, include_images=include_images) for p in iter_papers_from_tables(dir_path)
    ]
    if len(papers) == 1:
        return papers[0]
    return PaperList(papers)


def read_bibr_jsonl_zst(
    file_path: str | PathLike[str], include_images: bool = False
) -> Paper | PaperList:
    """Read a bibr v13 ``.jsonl.zst`` shard into a :class:`Paper` or :class:`PaperList`."""
    raw = _decompress_zstd_bytes(Path(file_path).read_bytes())
    papers = [
        from_bibr(orjson.loads(line), include_images=include_images)
        for line in raw.splitlines()
        if line.strip()
    ]
    if len(papers) == 1:
        return papers[0]
    return PaperList(papers)


def test_paper(text: Sequence[str] | None = None, url: Sequence[str] = ()) -> Paper:
    """``test_paper()``: a paper with the given sentences (default A-Z).

    A paper in bibr export schema 12.x form, as :func:`paper` makes: one section ("Test")
    holds every sentence, and ids count from 1, as in a paper read from a file. Each URL of
    *url* is a link in the sentence of the same position.
    """
    from metacheck.io.bibr12 import _bibr12_paper

    if text is None:
        text = [chr(c) for c in range(ord("A"), ord("Z") + 1)]
    if isinstance(text, str):
        text = [text]
    if isinstance(url, str):
        url = [url]
    empty = paper()
    # as.character(): NA stays NA, numbers use R's formatting
    chars = [None if is_missing(t) else t if isinstance(t, str) else as_character(t) for t in text]
    hrefs = [None if is_missing(u) else u if isinstance(u, str) else as_character(u) for u in url]
    tables: dict[str, list[dict[str, Any]]] = {
        "text": [
            {"text": t, "text_id": i, "paragraph_id": 1, "section_id": 1, "formatted": t}
            for i, t in enumerate(chars, 1)
        ],
        "section": [{"section_id": 1, "header": "Test", "section_type": "unknown"}],
        "url": [{"url_id": i, "href": h, "text_id": i} for i, h in enumerate(hrefs, 1)],
    }
    info = empty.info.copy()
    info["title"] = pd.Series(["Test Paper"], dtype="string")
    info["file_hash"] = pd.Series([empty.paper_id], dtype="string")
    info["input_format"] = pd.Series(["test"], dtype="string")
    return _bibr12_paper(empty.paper_id, info, tables, empty["extraction"])


def demofile(ext: str = "json") -> Path:
    """Path to a version of the demo paper (``json``, ``pdf``, ``docx``, ``doc``, ``xml``,
    ``qmd``), or, for ``"repo"``, the folder of a demo repository: a small copy of
    https://github.com/Lakens/stroop_effect_paper (data, code, codebook, README, licence and
    ``renv.lock``), for functions that check a repository on your own computer."""
    allowed = ("json", "pdf", "docx", "doc", "xml", "qmd", "repo")
    if ext not in allowed:
        raise ValueError(f"'arg' should be one of {', '.join(repr(a) for a in allowed)}")
    demos = resources.files("metacheck.resources.demos")
    if ext == "repo":
        return Path(str(demos.joinpath("stroop_effect_paper")))
    return Path(str(demos.joinpath(f"to_err_is_human.{ext}")))


def demopaper(paper: str = "to_err_is_human") -> Paper:
    """A demo paper (``demopaper()``): ``"to_err_is_human"`` (the default) is a short paper
    written to show metacheck's checks; ``"stroop_effect"`` is a small reproducible analysis
    whose data and code are bundled as a demo repository (see ``demofile("repo")``); the paper is
    its manuscript, converted with Grobid."""
    allowed = ("to_err_is_human", "stroop_effect")
    if paper not in allowed:
        raise ValueError(f"'arg' should be one of {', '.join(repr(a) for a in allowed)}")
    ref = resources.files("metacheck.resources.demos").joinpath(f"{paper}.json")
    return read_bibr(Path(str(ref)))


def _json_default(obj: Any) -> Any:
    if obj is pd.NA or obj is pd.NaT:
        return None
    if isinstance(obj, pd.DataFrame):
        return _frame_records(obj)
    if hasattr(obj, "tolist"):
        return obj.tolist()
    raise TypeError(f"cannot serialise {type(obj).__name__}")


def _clean(v: Any) -> Any:
    if v is None or v is pd.NA:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def _frame_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    cols = list(df.columns)
    return [
        {c: _clean(v) for c, v in zip(cols, row, strict=True)}
        for row in df.itertuples(index=False, name=None)
    ]


def paper_to_json(p: Paper) -> dict[str, Any]:
    """The paper as bibr-shaped JSON data (tables as arrays of row objects)."""
    out: dict[str, Any] = {"paper_id": p.paper_id}
    for name, value in p.items():
        if name == "info" and isinstance(value, pd.DataFrame):
            recs = _frame_records(value)
            out[name] = recs
        elif isinstance(value, pd.DataFrame):
            out[name] = _frame_records(value)
        else:
            out[name] = value
    out.update(p.extra)
    return out


def paper_write(
    paper: Paper | PaperList,
    file_name: str | Sequence[str] | None = None,
    save_path: str | PathLike[str] = NO_SAVE_PATH,
    schema_version: str | None = "auto",
) -> Path | list[Path]:
    """``paper_write()``: save paper(s) as pretty-printed JSON; returns the path(s).

    ``schema_version`` chooses the format:

    * ``"12.0"``: a bibr export schema 12.0 file, as metacheck's
      ``paper_write(schema_version = "12.0")`` writes it, for a paper read from
      a bibr 12.0 export (or converted from Grobid TEI to 12.0). It keeps the
      paper's extraction block (a bibr export keeps bibr as its producer and
      the time bibr extracted it) and names pytacheck as the converter. A paper
      in the older format, or read from a later 12.x, is refused.
    * ``None``: metacheck's default: the paper object as it is.
    * ``"auto"`` (the default, a deliberate pytacheck difference: metacheck's
      default is ``NULL``): ``"12.0"`` for a 12.x paper and ``None`` for a
      paper in the older format, so a paper read from a bibr export is saved
      as one. (A paper read from a later 12.x, e.g. 12.1, is refused, as with
      ``"12.0"``; pass ``None`` to save it as a paper object.)

    A :class:`PaperList` is written paper by paper with the same setting; its
    file names default to the paper IDs and are recycled as ``mapply()`` does
    (one name writes every paper to the same file, as in metacheck). One
    ``.json`` or ``.zip`` suffix is dropped from a file name.
    """
    if schema_version not in ("auto", None, "12.0", "13.0"):
        raise ValueError('schema_version must be "auto", None, "12.0", or "13.0"')
    require_save_path(save_path)  # there is no default folder
    save_dir = Path(save_path).resolve()
    save_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(paper, PaperList):
        if file_name is None:
            names = [str(n) for n in paper.names]
        elif isinstance(file_name, str | PathLike):
            names = [str(file_name)]
        else:
            names = [str(f) for f in file_name]
        if not names and len(paper):
            raise ValueError("zero-length inputs cannot be mixed with those of non-zero length")
        # R: mapply() recycles the file names over the papers
        return [
            Path(paper_write(q, names[i % len(names)], save_dir, schema_version))  # type: ignore[arg-type]
            for i, q in enumerate(paper)
        ]
    p = paper
    name = str(file_name) if file_name is not None else str(p.paper_id)
    # R: gsub("\\.(json|zip)$", "", file_name) drops one suffix
    for suffix in (".json", ".zip"):
        if name.endswith(suffix):
            name = name.removesuffix(suffix)
            break
    path = save_dir / f"{name}.json"
    allow_minor = False
    if schema_version == "auto":
        from metacheck.io.bibr12 import is_bibr12

        if is_bibr12(p):
            sv = str(p.info["schema_version"].iloc[0])
            schema_version = "13.0" if sv.startswith("13.") else "12.0"
            allow_minor = True
        else:
            schema_version = None
    if schema_version is not None:
        from metacheck.io.bibr12 import write_bibr12

        return write_bibr12(p, path, target_version=schema_version, allow_minor=allow_minor)
    payload = orjson.dumps(
        paper_to_json(p),
        default=_json_default,
        option=orjson.OPT_INDENT_2 | orjson.OPT_SERIALIZE_NUMPY,
    )
    path.write_bytes(payload)
    return path


def coerce_paper(p: Paper) -> Paper:
    """``.paper_coerce()``: coerce every schema table's columns in place."""
    for name in list(p.keys()):
        if p._raw_records(name) is not None:
            continue  # coerced when materialised
        value = p[name]
        if isinstance(value, pd.DataFrame):
            coerce_table(name, value)
    return p
