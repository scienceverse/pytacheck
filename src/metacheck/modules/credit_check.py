"""CRediT Contributor Roles Check (port of ``inst/modules/credit_check.R``)."""

from __future__ import annotations

import contextlib
import re
import unicodedata
from collections import Counter
from typing import Any

import pandas as pd

from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

__all__ = ["credit_check"]

_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Conceptualization", re.compile(r"conceptual(?:ization|isation)", re.IGNORECASE)),
    ("Data curation", re.compile(r"data\s+curation", re.IGNORECASE)),
    ("Formal analysis", re.compile(r"formal\s+analys(?:is|es)", re.IGNORECASE)),
    ("Funding acquisition", re.compile(r"funding\s+acquisition", re.IGNORECASE)),
    ("Investigation", re.compile(r"investigation", re.IGNORECASE)),
    ("Methodology", re.compile(r"methodology", re.IGNORECASE)),
    ("Project administration", re.compile(r"project\s+administration", re.IGNORECASE)),
    ("Resources", re.compile(r"resources", re.IGNORECASE)),
    ("Software", re.compile(r"software", re.IGNORECASE)),
    ("Supervision", re.compile(r"supervision", re.IGNORECASE)),
    ("Validation", re.compile(r"validation", re.IGNORECASE)),
    ("Visualization", re.compile(r"visual(?:ization|isation)", re.IGNORECASE)),
    (
        "Writing - original draft",
        re.compile(r"writing\s*[-–—:,]?\s*original\s+draft(?:\s+preparation)?", re.IGNORECASE),
    ),
    (
        "Writing - review & editing",
        re.compile(r"writing\s*[-–—:,]?\s*review\s*(?:&|and)\s*editing", re.IGNORECASE),
    ),
)
_ANY_ROLE_SRC = "|".join(p.pattern for _, p in _ROLE_PATTERNS)
_ANY_ROLE_RX = re.compile(rf"\b(?:{_ANY_ROLE_SRC})\b", re.IGNORECASE)
_ROLE_FIRST_RX = re.compile(
    rf"({_ANY_ROLE_SRC})(?:\s*\((?:lead|equal|supporting)\))?\s*:\s*", re.IGNORECASE
)
_ROLE_DASH_RX = re.compile(rf"({_ANY_ROLE_SRC})\s*[-–—]\s*", re.IGNORECASE)
_CONTRIB_HEAD_RX = re.compile(
    r"authorcontributions?|credit(?:author)?statement|contributorship|contributorroles?"
)
_CREDIT_CUE_RX = re.compile(
    r"\bCRediT\b|author\s+contributions?\s*[:\-]|contributor\s+roles?", re.IGNORECASE
)
_BOILERPLATE_PERSON_RX = re.compile(
    r"^(?:all\s+authors|none|n/a|na|the\s+authors?|credit|author\s+contributions?|et\s+al|"
    r"lead|equal|supporting|lead\s+author|equal\s+contribution|supporting\s+role)$",
    re.IGNORECASE,
)


def _norm(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", plain)).strip()


def _canonical_roles(text: str) -> list[str]:
    return [name for name, rx in _ROLE_PATTERNS if rx.search(text)]


def _author_entries(au_p: pd.DataFrame | None) -> list[tuple[str, set[str]]]:
    if au_p is None or len(au_p) == 0:
        return []
    fams = [
        str(v).strip() if isinstance(v, str) else ""
        for v in (au_p["family"].tolist() if "family" in au_p.columns else [""] * len(au_p))
    ]
    givs = [
        str(v).strip() if isinstance(v, str) else ""
        for v in (au_p["given"].tolist() if "given" in au_p.columns else [""] * len(au_p))
    ]
    lits = [
        str(v).strip() if isinstance(v, str) else ""
        for v in (au_p["literal"].tolist() if "literal" in au_p.columns else [""] * len(au_p))
    ]
    fam_counts = Counter(_norm(f) for f in fams if _norm(f))
    entries: list[tuple[str, set[str]]] = []
    for idx, (g, f, lit) in enumerate(zip(givs, fams, lits, strict=True), start=1):
        disp = f"{g} {f}".strip() if f else (lit or f"Author {idx}")
        keys: set[str] = set()
        if disp:
            keys.add(_norm(disp))
        if lit:
            keys.add(_norm(lit))
        if f:
            fn = _norm(f)
            if g:
                g_parts = [p for p in _norm(g).split() if p]
                g_init = "".join(p[0] for p in g_parts)
                f_parts = [p for p in fn.split() if p]
                f_init = "".join(p[0] for p in f_parts)
                if g_init and f_init:
                    keys.update(
                        {
                            g_init + f_init,
                            g_init[0] + f_init,
                            f"{g_init[0]} {fn}",
                            f"{fn} {g_init[0]}",
                        }
                    )
            if fn and fam_counts[fn] == 1:
                keys.add(fn)
        entries.append((disp, {k for k in keys if k}))
    return entries


def _match_person(token: str, au_info: list[tuple[str, set[str]]]) -> int | None:
    tok = _norm(token)
    if not tok:
        return None
    compact = tok.replace(" ", "")
    for i, (_, keys) in enumerate(au_info):
        if tok in keys or any(k.replace(" ", "") == compact for k in keys):
            return i
    return None


def _split_people(chunk: str) -> list[str]:
    clean = re.sub(r"\band\b|&", ",", chunk, flags=re.IGNORECASE)
    out: list[str] = []
    for part in re.split(r"[,;]", clean):
        p = re.sub(r"^[\-–—:•*\s]+|[.\s]+$", "", part).strip()
        if not p or len(p) > 60:
            continue
        if _BOILERPLATE_PERSON_RX.match(p) or _ANY_ROLE_RX.search(p):
            continue
        out.append(p)
    return out


def _parse_statement(stmt: str) -> list[tuple[str, list[str]]]:
    if not stmt.strip():
        return []
    clean = re.sub(
        r"^\s*(?:CRediT\s+(?:authorship\s+)?contribution\s+statement|"
        r"Author\s+contributions?|Contributor\s+roles?)\s*[:\-–—]?\s*",
        "",
        stmt,
        flags=re.IGNORECASE,
    )
    assignments: list[tuple[str, list[str]]] = []

    # Strategy 1: Role-first ("Conceptualization: Alice Smith, Bob Jones; Software: B.J.")
    matches = list(_ROLE_FIRST_RX.finditer(clean))
    if matches:
        for k, m in enumerate(matches):
            roles = _canonical_roles(m.group(1))
            val_start = m.end()
            val_end = matches[k + 1].start() if k + 1 < len(matches) else len(clean)
            val = re.sub(r"[.;]\s*$", "", clean[val_start:val_end].strip())
            assignments.extend((person, roles) for person in _split_people(val))
        if assignments:
            return assignments

    # Strategy 2: Author-first ("Alice Smith: Conceptualization, Methodology. Bob Jones: Software.")
    for seg in re.split(r"(?:[.;]\s+|\n+)", clean):
        seg = seg.strip()
        if ":" not in seg:
            continue
        lhs, rhs = seg.split(":", 1)
        roles = _canonical_roles(rhs)
        if not roles:
            continue
        assignments.extend((person, roles) for person in _split_people(lhs))
    if assignments:
        return assignments

    # Strategy 3: Role-first with dash ("Conceptualization - Alice Smith; Software - Bob Jones")
    dmatches = list(_ROLE_DASH_RX.finditer(clean))
    if dmatches:
        for k, m in enumerate(dmatches):
            roles = _canonical_roles(m.group(1))
            val_start = m.end()
            val_end = dmatches[k + 1].start() if k + 1 < len(dmatches) else len(clean)
            val = re.sub(r"[.;]\s*$", "", clean[val_start:val_end].strip())
            assignments.extend((person, roles) for person in _split_people(val))
    return assignments


@module(
    title="CRediT Contributor Roles Check",
    description=(
        "Check for a CRediT author contribution statement and verify bidirectional consistency "
        "between credited contributors and the paper's author list."
    ),
    details="""
        Checks two things for manuscript editorial screening (metacheck #571):

        1. **Presence** of CRediT contributor roles (either structured in
           `paper$author$credit_roles` as extracted by `bibr`/JATS XML, or written in an Author
           Contributions / CRediT section or sentence).
        2. **Bidirectional consistency** against the author list (`paper$author`): every listed
           author should have at least one CRediT role, and every person credited with a CRediT
           role in the statement should appear in the author list.
    """,
    keywords=["general"],
    author=["Jakub Werner"],
    params={"paper": "a paper object or paperlist object"},
)
def credit_check(paper: Any) -> dict[str, Any]:
    """Check CRediT presence and bidirectional consistency with the author list."""
    from metacheck._r.base import plural
    from metacheck.papers.tables import paper_id, paper_table
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    ids = [str(i) for i in paper_id(paper)]
    au_all: pd.DataFrame | None = None
    sec_all: pd.DataFrame | None = None
    tx_all: pd.DataFrame | None = None
    with contextlib.suppress(Exception):
        au_all = paper_table(paper, "author")
    with contextlib.suppress(Exception):
        sec_all = paper_table(paper, "section")
    with contextlib.suppress(Exception):
        tx_all = paper_table(paper, "text")

    def find_statement(pid: str) -> str:
        if tx_all is None or len(tx_all) == 0:
            return ""
        tx_p = (
            tx_all[tx_all["paper_id"].astype(str) == pid]
            if "paper_id" in tx_all.columns
            else tx_all
        )
        if len(tx_p) == 0:
            return ""
        chunks: list[str] = []
        if (
            sec_all is not None
            and len(sec_all) > 0
            and {"header", "section_id"} <= set(sec_all.columns)
        ):
            sec_p = (
                sec_all[sec_all["paper_id"].astype(str) == pid]
                if "paper_id" in sec_all.columns
                else sec_all
            )
            sids: set[Any] = set()
            for row in sec_p.itertuples(index=False):
                h = getattr(row, "header", None)
                st = getattr(row, "section_type", None)
                flat = re.sub(r"[^a-z]", "", str(h).lower()) if isinstance(h, str) else ""
                if _CONTRIB_HEAD_RX.search(flat) or str(st) == "author_contributions":
                    sids.add(getattr(row, "section_id", None))
            if sids and "section_id" in tx_p.columns:
                sub = tx_p[tx_p["section_id"].isin(sids)]
                chunks = [
                    str(t).strip() for t in sub["text"].tolist() if isinstance(t, str) and t.strip()
                ]
        if not chunks:
            for t in tx_p["text"].tolist():
                if not isinstance(t, str) or not t.strip():
                    continue
                if _CREDIT_CUE_RX.search(t) or len(_canonical_roles(t)) >= 2:
                    chunks.append(t.strip())
        return " ".join(chunks)

    rows: list[dict[str, Any]] = []
    sum_rows: list[dict[str, Any]] = []

    for pid in ids:
        au_p = (
            au_all[au_all["paper_id"].astype(str) == pid]
            if isinstance(au_all, pd.DataFrame) and len(au_all) and "paper_id" in au_all.columns
            else (au_all if isinstance(au_all, pd.DataFrame) and len(au_all) else None)
        )
        au_info = _author_entries(au_p)
        n_au = len(au_info)

        au_roles: list[list[str]] = [[] for _ in range(n_au)]
        au_sources: list[str] = ["" for _ in range(n_au)]
        has_meta_roles = False

        if au_p is not None and n_au > 0 and "credit_roles" in au_p.columns:
            for i, raw_r in enumerate(au_p["credit_roles"].tolist()):
                if raw_r is None or (isinstance(raw_r, float) and pd.isna(raw_r)):
                    continue
                vals = [raw_r] if isinstance(raw_r, str) else list(raw_r)
                clean_r = [str(v).strip() for v in vals if isinstance(v, str) and v.strip()]
                if clean_r:
                    has_meta_roles = True
                    au_roles[i] = list(dict.fromkeys(clean_r))
                    au_sources[i] = "metadata"

        stmt = find_statement(pid)
        has_stmt_text = bool(stmt.strip())
        parsed = _parse_statement(stmt)

        extra_people: dict[str, list[str]] = {}
        for person, roles in parsed:
            idx = _match_person(person, au_info)
            if idx is not None:
                au_roles[idx] = list(dict.fromkeys([*au_roles[idx], *roles]))
                au_sources[idx] = "both" if au_sources[idx] == "metadata" else "text"
            else:
                extra_people[person] = list(dict.fromkeys([*extra_people.get(person, []), *roles]))

        if re.search(r"\ball\s+authors\b", stmt, re.IGNORECASE) and n_au > 0 and not parsed:
            stmt_roles = _canonical_roles(stmt)
            if stmt_roles:
                for i in range(n_au):
                    au_roles[i] = list(dict.fromkeys([*au_roles[i], *stmt_roles]))
                    au_sources[i] = "both" if au_sources[i] == "metadata" else "text"

        statement_found = has_meta_roles or has_stmt_text
        n_with = sum(1 for r in au_roles if r)
        n_missing = n_au - n_with
        n_extra = len(extra_people)

        for i, (disp, _) in enumerate(au_info):
            r_i = au_roles[i]
            has_r = bool(r_i)
            rows.append(
                {
                    "paper_id": pid,
                    "person": disp,
                    "in_author_list": True,
                    "has_credit_role": has_r,
                    "roles": "; ".join(r_i) if has_r else None,
                    "source": au_sources[i] or None,
                    "status": "ok" if has_r else "missing_role",
                }
            )
        for nm, r_e in extra_people.items():
            rows.append(
                {
                    "paper_id": pid,
                    "person": nm,
                    "in_author_list": False,
                    "has_credit_role": True,
                    "roles": "; ".join(r_e),
                    "source": "text",
                    "status": "not_an_author",
                }
            )

        consistent: Any = (
            False
            if not statement_found
            else (pd.NA if n_au == 0 else (n_missing == 0 and n_extra == 0))
        )
        sum_rows.append(
            {
                "paper_id": pid,
                "statement_found": statement_found,
                "n_authors": n_au,
                "n_authors_with_roles": n_with,
                "n_authors_missing_roles": n_missing,
                "n_credited_not_authors": n_extra,
                "consistent": consistent,
            }
        )

    table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "person": pd.Series([r["person"] for r in rows], dtype="string"),
            "in_author_list": pd.Series([r["in_author_list"] for r in rows], dtype="boolean"),
            "has_credit_role": pd.Series([r["has_credit_role"] for r in rows], dtype="boolean"),
            "roles": pd.Series([r["roles"] for r in rows], dtype="string"),
            "source": pd.Series([r["source"] for r in rows], dtype="string"),
            "status": pd.Series([r["status"] for r in rows], dtype="string"),
        }
    )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in sum_rows], dtype="string"),
            "statement_found": pd.Series([r["statement_found"] for r in sum_rows], dtype="boolean"),
            "n_authors": pd.Series([r["n_authors"] for r in sum_rows], dtype="Int64"),
            "n_authors_with_roles": pd.Series(
                [r["n_authors_with_roles"] for r in sum_rows], dtype="Int64"
            ),
            "n_authors_missing_roles": pd.Series(
                [r["n_authors_missing_roles"] for r in sum_rows], dtype="Int64"
            ),
            "n_credited_not_authors": pd.Series(
                [r["n_credited_not_authors"] for r in sum_rows], dtype="Int64"
            ),
            "consistent": pd.Series([r["consistent"] for r in sum_rows], dtype="boolean"),
        }
    )

    any_stmt = (
        bool(summary_table["statement_found"].fillna(False).any()) if len(summary_table) else False
    )
    total_au = int(summary_table["n_authors"].sum()) if len(summary_table) else 0
    total_missing = int(summary_table["n_authors_missing_roles"].sum()) if len(summary_table) else 0
    total_extra = int(summary_table["n_credited_not_authors"].sum()) if len(summary_table) else 0

    if not any_stmt:
        tl = "red"
        summary_text = "No CRediT author contribution statement was detected."
        report: Any = (
            f"{summary_text} Add a CRediT statement listing contributor roles for every author."
        )
    elif total_au == 0:
        tl = "yellow"
        summary_text = "A CRediT statement was found, but no author list metadata was available to verify consistency."
        report = summary_text
    elif total_missing == 0 and total_extra == 0:
        tl = "green"
        summary_text = (
            f"CRediT statement is consistent: all {total_au} author{plural(total_au)} have "
            "assigned roles and no uncredited names appear."
        )
        report = [summary_text, scroll_table(table[["person", "roles", "status"]], maxrows=15)]
    else:
        tl = "yellow"
        bits: list[str] = []
        if total_missing > 0:
            miss = [str(p) for p in table.loc[table["status"] == "missing_role", "person"].tolist()]
            bits.append(
                f"{total_missing} author{plural(total_missing)} without a CRediT role "
                f"({', '.join(miss[:5])})"
            )
        if total_extra > 0:
            extra = [
                str(p) for p in table.loc[table["status"] == "not_an_author", "person"].tolist()
            ]
            bits.append(
                f"{total_extra} credited {plural(total_extra, 'person', 'people')} not matched "
                f"to the author list ({', '.join(extra[:5])})"
            )
        summary_text = f"CRediT statement found, with inconsistencies: {'; '.join(bits)}."
        report = [
            summary_text,
            scroll_table(table[["person", "in_author_list", "roles", "status"]], maxrows=15),
        ]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {
            "statement_found": False,
            "n_authors": 0,
            "n_authors_with_roles": 0,
            "n_authors_missing_roles": 0,
            "n_credited_not_authors": 0,
        },
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
