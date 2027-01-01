"""INPLASY protocol reader (port of ``R/prereg-inplasy.R``)."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd
import regex

from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.prospero import _prospero_date, _prospero_date_one
from metacheck.prereg.readers import (
    _prereg_fields_row,
    _prereg_get,
    _prereg_get_html,
    _prereg_read,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_INPLASY_LIGATURES",
    "_INPLASY_STOPS",
    "_inplasy_date",
    "_inplasy_fetch",
    "_inplasy_key",
    "_inplasy_pdf_text",
    "_inplasy_record_row",
    "_inplasy_sections",
    "_inplasy_url",
    "_prereg_inplasy_report",
    "inplasy_info",
]

_INPLASY_DOI_RE = regex.compile(
    r"^(?:HTTPS?://)?(?:DOI\.ORG/)?10\.37766/INPLASY(\d{4})\.(\d{1,2})\.(\d{4})$"
)
_INPLASY_ID_RE = regex.compile(r"^INPLASY\d{9,10}$")

_INPLASY_BANNER_RE = regex.compile(
    r"(?:^|\s+)(?:"
    r"(?:(?:Platform|latform|atform|tform|form|orm|rm|m)\s+of\s+|of\s+|f\s+)?Registered\s+|"
    r"(?:egistered|gistered|istered|stered|tered|ered|red|ed|d)\s+"
    r")?Systematic Review and Meta-analysis Protocols.*$"
)

_INPLASY_LIGATURES: dict[str, str] = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}

_INPLASY_STOPS: tuple[str, ...] = (
    "Contributions of each author",
    "Author Affiliation",
    "Author A liation",
    "To cite",
    "INPLASY registration number",
    "Amendments",
    "ADMINISTRATIVE INFORMATION",
    "Search strategy",
    "International Platform of Registered Systematic Review and Meta-analysis Protocols",
)


def _inplasy_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x)).upper()
    s = _INPLASY_DOI_RE.sub(r"INPLASY\1\2\3", s)
    return s if _INPLASY_ID_RE.match(s) else None


def _inplasy_key(x: Any) -> Any:
    """Port of ``R/prereg-inplasy.R::.inplasy_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _inplasy_key_one(x)
    return [_inplasy_key_one(v) for v in x]


def _inplasy_url_one(id_: Any) -> str | None:
    if is_missing(id_) or id_ is None:
        return None
    s = str(id_)
    d = regex.sub(r"^INPLASY", "", s)
    if len(d) < 9:
        return None
    try:
        mid = int(d[4:-4])
    except ValueError:
        return None
    return f"https://inplasy.com/inplasy-{d[:4]}-{mid}-{d[-4:]}/"


def _inplasy_url(id: Any) -> Any:
    """Port of ``R/prereg-inplasy.R::.inplasy_url()``."""
    if isinstance(id, str) or id is None or not isinstance(id, Sequence | pd.Series):
        return _inplasy_url_one(id)
    return [_inplasy_url_one(v) for v in id]


def _inplasy_pdf_pages(raw: bytes) -> list[str] | None:
    """Extract per-page layout text from PDF *raw* bytes.

    Uses poppler's ``pdftotext -layout`` when available (exact parity with
    R's ``pdftools::pdf_text``), falling back to ``pypdf`` layout mode.
    """
    from metacheck.datacheck._columns_codebook import _pdftotext

    exe = _pdftotext()
    if exe is not None:
        fd, tmp_name = tempfile.mkstemp(suffix=".pdf")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            res = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                [exe, "-layout", "-enc", "UTF-8", "-q", tmp_name, "-"],
                capture_output=True,
                check=False,
                timeout=300,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        if res.returncode != 0:
            return None
        text = res.stdout.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        pages = text.split("\f")
        if pages and pages[-1] == "":
            pages = pages[:-1]
        return pages

    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    try:
        reader = PdfReader(io.BytesIO(raw))
        return [p.extract_text(extraction_mode="layout") + "\n" for p in reader.pages]
    except Exception:
        return None


def _inplasy_pdf_text(pages: str | Sequence[str]) -> str:
    """Port of ``R/prereg-inplasy.R::.inplasy_pdf_text()``."""
    page_list = [pages] if isinstance(pages, str) else list(pages)

    def columns(lines: list[str]) -> str:
        if not lines:
            return ""
        long_lines = [line for line in lines if len(line) > 60]
        if not long_lines:
            return "\n".join(line.strip() for line in lines)
        hi = min(90, max(len(line) for line in long_lines) - 10)
        if hi < 30:
            return "\n".join(line.strip() for line in lines)
        best_k = 30
        best_score = -1.0
        best_clean = -1.0
        for k in range(30, hi + 1):
            past = [line for line in lines if regex.search(r"\S", line[k + 1 :])]
            if len(past) < 3:
                score = 0.0
                clean = 0.0
            else:
                score = sum(line[k - 2 : k + 1] == "   " for line in past) / len(past)
                clean = sum(
                    len(line) <= k or line[k - 1] == " " or line[k] == " " for line in past
                ) / len(past)
            if score > best_score or (score == best_score and clean > best_clean):
                best_score = score
                best_clean = clean
                best_k = k
        if best_score < 0.5:
            return "\n".join(line.strip() for line in lines)
        left = [line[:best_k].strip() for line in lines]
        right = [line[best_k:].strip() for line in lines]
        return "\n".join(left + right)

    out_pages: list[str] = []
    for p in page_list:
        lines = [
            line
            for line in p.split("\n")
            if not regex.search(
                r"Downloaded from https://inplasy\.com|Inplasy protocol \d+\. doi:", line
            )
        ]
        intro = [i for i, line in enumerate(lines) if regex.search(r"^\s*INTRODUCTION\b", line)]
        if intro:
            out_pages.append(columns(lines[: intro[0]]) + "\n" + columns(lines[intro[0] :]))
        else:
            out_pages.append(columns(lines))

    txt = "\n".join(out_pages)
    for lig, repl in _INPLASY_LIGATURES.items():
        txt = txt.replace(lig, repl)
    txt = regex.sub(r"(\w)-\n(\w)", r"\1\2", txt)
    txt = regex.sub(r"[ \t]+", " ", txt)
    return txt


def _inplasy_sections(txt: str, labels: Sequence[str]) -> dict[str, str]:
    """Port of ``R/prereg-inplasy.R::.inplasy_sections()``."""
    label_list = list(labels)
    all_labs = [*label_list, *_INPLASY_STOPS]
    esc: list[str] = []
    for lab in all_labs:
        e = regex.sub(r"([().|/?*+\[\]])", r"\\\1", lab)
        e = e.replace(" ", r"\s+")
        e = regex.sub(r"^(\w)", r"\1\\s*", e)
        esc.append(e)
    labs_alt = "|".join(esc)
    pattern = (
        rf"(?<=^|\s)(?:(?:{labs_alt})(?::|\s+-\s)|"
        rf"(?<=\n)(?:{labs_alt})\s|(?:INTRODUCTION|METHODS|REFERENCES)\b)"
    )
    matches = list(regex.finditer(pattern, txt))
    if not matches:
        return {}

    def norm_key(x: str) -> str:
        return regex.sub(r"[^A-Za-z]", "", x).lower()

    label_keys = [norm_key(lab) for lab in label_list]
    key_to_label: dict[str, str] = {}
    for lk, lab in zip(label_keys, label_list, strict=True):
        if lk not in key_to_label:
            key_to_label[lk] = lab

    out: dict[str, str] = {}
    for idx, m in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(txt)
        matched_lab = key_to_label.get(norm_key(m.group(0)))
        if matched_lab is None:
            continue
        val = regex.sub(r"\s+", " ", txt[m.end() : end]).strip()
        val = _INPLASY_BANNER_RE.sub("", val).strip()
        if val:
            out[matched_lab] = val
    return out


def _inplasy_fetch(id: str) -> dict[str, Any] | str:
    """Port of ``R/prereg-inplasy.R::.inplasy_fetch()``."""
    page_url = _inplasy_url_one(id)
    if page_url is None:
        return "not found on INPLASY"
    page = _prereg_get_html(page_url, "INPLASY")
    if isinstance(page, str):
        return page
    hrefs = [str(a.get("href") or "") for a in page.xpath("//a[contains(@href, '.pdf')]")]
    pdfs = [h for h in hrefs if "inplasy.com/wp-content/uploads" in h]
    if not pdfs:  # a number it does not have is answered with 404, read above
        return "INPLASY gave a page without a protocol"
    title_nodes = page.xpath(
        "//*[contains(@class, 'elementor-heading-title')]"
        "[not(starts-with(normalize-space(), 'INPLASY'))]"
    )
    title = "".join(title_nodes[0].itertext()).strip() if title_nodes else None
    resp = _prereg_get(pdfs[0], "INPLASY", accept="application/pdf")
    if isinstance(resp, str):
        return resp
    pages = _inplasy_pdf_pages(bytes(resp.content))
    if pages is None:
        return "INPLASY's protocol could not be read"
    return {"title": title, "text": _inplasy_pdf_text(pages), "pdf": pdfs[0]}


def _inplasy_date(x: Any) -> Any:
    """Port of ``R/prereg-inplasy.R::.inplasy_date()``."""
    return _prospero_date(x)


def _inplasy_record_row(record: Mapping[str, Any], fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-inplasy.R::.inplasy_record_row()``."""
    labels: list[str] = []
    for p in fields["path"].tolist():
        if is_missing(p):
            continue
        for part in str(p).split("|"):
            lab = part.strip()
            if lab and lab != "title" and lab not in labels:
                labels.append(lab)
    text = record.get("text")
    secs = _inplasy_sections(text, labels) if isinstance(text, str) and text else {}

    def value(path: str) -> list[str]:
        if path == "title":
            t = record.get("title")
            return [str(t)] if isinstance(t, str) and t else []
        for part in path.split("|"):
            lab = part.strip()
            if lab in secs:
                return [secs[lab]]
        return []

    row = _prereg_fields_row(fields, value)
    for f in ("date_registered", "date_first_posted"):
        if f in row.columns:
            v = row[f].iloc[0]
            if is_missing(v):
                row[f] = pd.Series([None], dtype="string")
            else:
                trimmed = regex.sub(r"^(\d{1,2} \w+ \d{4}).*", r"\1", str(v))
                row[f] = pd.Series([_prospero_date_one(trimmed)], dtype="string")
    if "contact" in row.columns and not is_missing(row["contact"].iloc[0]):
        c_val = regex.sub(r"\s+(\S+@\S+)", r", \1", str(row["contact"].iloc[0]), count=1)
        row["contact"] = pd.Series([c_val], dtype="string")
    pdf_url = record.get("pdf")
    row["pdf"] = pd.Series(
        [str(pdf_url) if isinstance(pdf_url, str) and pdf_url else None], dtype="string"
    )
    return _prereg_timing(row, start=None)


def inplasy_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from INPLASY.

    Port of ``R/prereg-inplasy.R::inplasy_info()``.
    """
    fields = _prereg_registry_fields("inplasy")

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any]:
        rec = _inplasy_fetch(keys[0])
        if isinstance(rec, str):
            return {keys[0]: rec}
        row = _inplasy_record_row(rec, fields)
        row["id"] = pd.Series([keys[0]], dtype="string")
        return {keys[0]: row}

    return _prereg_read(
        id,
        id_col,
        registry="inplasy",
        name="INPLASY",
        key=_inplasy_key,
        fetch=_fetch,
        empty=_inplasy_record_row({}, fields),
        url=_inplasy_url,
        batch=1,
        wait=1,
        cache=cache,
    )


def _prereg_inplasy_report(ip: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-inplasy.R::.prereg_inplasy_report()``."""
    outcomes: list[str | None] = []
    regs: list[str] = []
    for i in range(len(ip)):
        po = ip["primary_outcomes"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po)
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)
        u = ip["url"].iloc[i]
        rid = ip["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = ip["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": ip["date_registered"].reset_index(drop=True),
            "stage_when_registered": ip["review_stage"].reset_index(drop=True),
            "main_outcomes": pd.Series(outcomes, dtype="string"),
        }
    )
    shown = pd.DataFrame(cols)
    n_ip = len(ip)
    intro = (
        f"The review's registration{plural(n_ip)} on INPLASY {plural(n_ip, 'was', 'were')} read, "
        "from the protocol's PDF. INPLASY asks how far the review was when it was submitted, not "
        f"when it started. Compare {plural(n_ip, 'it', 'them')} with the article:"
    )
    return [intro, scroll_table(shown)]
