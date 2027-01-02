"""Replication Check (port of ``inst/modules/ref_replication.R``)."""

from __future__ import annotations

import threading
from typing import Any
from urllib.parse import unquote

import pandas as pd
import regex

from metacheck._r.base import plural, trimws
from metacheck._r.regex import grepl, gsub
from metacheck._values import is_missing
from metacheck.module import module
from metacheck.report import link, scroll_table

_NO_REFS = {
    "traffic_light": "na",
    "summary_text": "We found no references with DOIs, so none could be checked against FLoRA.",
}

# FLoRA column -> the name the module gives it (R: dplyr::select(doi = doi_o, ...))
_FLORA_COLS = {
    "doi_o": "doi",
    "apa_ref_r": "replication_ref",
    "doi_r": "replication_doi",
    "url_r": "replication_url",
    "title_r": "replication_title",
    "alt_identifier_r": "replication_alt",
    "outcome": "replication_outcome",
    "type": "replication_type",
}


def _chr(x: Any) -> str:
    """``sprintf("%s", x)`` for a character value (``NA`` prints as ``"NA"``)."""
    return "NA" if is_missing(x) else str(x)


def _with_doi(refs: pd.DataFrame) -> pd.DataFrame:
    """``dplyr::filter(refs, !is.na(doi), doi != "")``."""
    doi = refs["doi"]
    keep = (doi.notna() & (doi != "")).fillna(False).to_numpy(dtype=bool)
    return refs.loc[keep].reset_index(drop=True)


_RESOLVER = r"^(https?://(dx\.)?doi\.org/|doi:\s*)"
_RESOLVER_RE = regex.compile(_RESOLVER, regex.IGNORECASE)
_NON_WORD = regex.compile(r"[^\p{L}\p{N}]+")
_FIRST_PART = regex.compile(r"^\s*([^,(]+).*$", regex.DOTALL)
_REPORT_AT = r"available at:?\s+https?://"
_REPORT_AT_RE = regex.compile(_REPORT_AT, regex.IGNORECASE)

_FLORA_CACHE_LOCK = threading.Lock()
_FLORA_CACHE: tuple[Any, int, pd.DataFrame, list[str | None], dict[str, list[int]]] | None = None


def _no_prefix(x: Any) -> str | None:
    """A DOI without a resolver address or ``doi:`` before it."""
    if is_missing(x):
        return None
    return _RESOLVER_RE.sub("", str(x).strip(), count=1)


def _doi_key(x: Any) -> str | None:
    """A DOI as it is compared: without a resolver prefix, with percent-encoding undone
    (``%3c`` for ``<``), in lower case."""
    d = _no_prefix(x)
    return None if d is None else unquote(d).lower()


def _flora_backing_key(raw: pd.DataFrame) -> Any:
    """Stable identity for the underlying ``doi_o`` buffer across pandas 3.0 shallow copies.

    In pandas 3.0, ``FLoRA()`` returns ``.copy(deep=False)`` and ``raw["doi_o"].array``
    allocates a fresh ``StringArray`` wrapper each time, while sharing the underlying
    ``_ndarray`` (or Arrow chunked array). Keying on that backing buffer keeps the
    cache warm across papers while invalidating immediately if a caller supplies a
    different DataFrame or mutates ``doi_o``.
    """
    arr = raw["doi_o"].array
    buf = getattr(arr, "_ndarray", None)
    if buf is None:
        buf = getattr(arr, "_pa_array", arr)
    return buf


def _flora_index(
    raw: pd.DataFrame,
) -> tuple[pd.DataFrame, list[str | None], dict[str, list[int]]]:
    global _FLORA_CACHE
    backing = _flora_backing_key(raw)
    n = len(raw)
    with _FLORA_CACHE_LOCK:
        cached = _FLORA_CACHE
        if cached is not None and cached[0] is backing and cached[1] == n:
            return cached[2], cached[3], cached[4]
    flora = raw.loc[:, list(_FLORA_COLS)].rename(columns=_FLORA_COLS)
    keys = [_doi_key(d) for d in flora["doi"].tolist()]
    by_doi: dict[str, list[int]] = {}
    for i, k in enumerate(keys):
        if k is not None:
            by_doi.setdefault(k, []).append(i)
    flora_nodoi = flora.drop(columns="doi")
    with _FLORA_CACHE_LOCK:
        _FLORA_CACHE = (backing, n, flora_nodoi, keys, by_doi)
    return flora_nodoi, keys, by_doi


def _words(x: Any) -> str:
    """Words in lower case without punctuation, with a space at each end, so that a title
    or a name is found only as whole words."""
    s = "" if is_missing(x) else str(x)
    return " " + _NON_WORD.sub(" ", s.lower()).strip() + " "


def _first_author(ref: Any) -> str:
    """The surname of a reference's first author: the last word before the first comma or
    ``(`` ("Nauts, S., ...", "Open Science Collaboration (2015)")."""
    part = None if is_missing(ref) else _FIRST_PART.sub(r"\1", str(ref))
    w = _words(part).strip()
    return w.rsplit(" ", 1)[-1] if w else ""


def _split_ids(x: Any) -> list[str]:
    """FLoRA separates a replication's other identifiers by commas."""
    return [] if is_missing(x) else regex.split(r",\s*", str(x))


# -- tools::toTitleCase() -----------------------------------------------------------

_TC_ALONE = frozenset(
    [
        "2D", "3D", "AIC", "BayesX", "GoF", "HTML", "LaTeX", "MonetDB", "OpenBUGS", "TeX",
        "U.S.", "U.S.A.", "WinBUGS", "aka", "et", "al.", "ggplot2", "i.e.", "jar", "jars",
        "ncdf", "netCDF", "rgl", "rpart", "xls", "xlsx",
        # "either" words
        "all", "above", "after", "along", "also", "among", "any", "both", "can", "few", "it",
        "less", "log", "many", "may", "more", "over", "some", "their", "then", "this", "under",
        "until", "using", "von", "when", "where", "which", "will", "without", "yet", "you",
        "your",
    ]
)  # fmt: skip
_TC_LPAT = (
    r"^(a|an|and|are|as|at|be|but|by|en|for|if|in|is|nor|not|of|on|or|per|so|the|to|v[.]?"
    r"|via|vs[.]?|from|into|than|that|with)$"
)
_TC_SPLIT = frozenset(' -/"()\n\t')


def _split_string(x: str) -> list[str]:
    """``tools:::C_splitString``: runs of text, each delimiter its own token."""
    out: list[str] = []
    buf: list[str] = []
    for ch in x:
        if ch in _TC_SPLIT:
            if buf:
                out.append("".join(buf))
                buf = []
            out.append(ch)
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return out


def _title_case1(x: Any) -> Any:
    if is_missing(x):
        return None
    xx = _split_string(str(x))
    n = len(xx)
    if n == 0:
        return ""
    alone = [t in _TC_ALONE for t in xx]
    quoted = grepl(r"^'.*'$", xx)
    alone = [a or bool(q) for a, q in zip(alone, quoted, strict=True)]
    havecaps = grepl(r"^[[:alpha:]].*[[:upper:]]+", xx)
    low = [bool(v) for v in grepl(_TC_LPAT, xx, ignore_case=True)]
    low[0] = False
    ends = [i for i, v in enumerate(grepl(r"[-:]$", xx)) if v]
    ends = [i for i in ends if i + 2 <= n - 1]
    ends = [i for i in ends if xx[i + 1] == " " and grepl(r"^['[:alnum:]]", xx[i + 2])]
    ends = [i for i in ends if not (xx[i] == "-" and grepl(_TC_LPAT, xx[i + 2]))]
    for i in ends:
        low[i + 2] = False
    for i in [i for i, t in enumerate(xx) if t == '"' and i + 1 <= n - 1]:
        low[i + 1] = False
    xx = [t.lower() if lo else t for t, lo in zip(xx, low, strict=True)]
    out = []
    for t, hc, lo, al in zip(xx, havecaps, low, alone, strict=True):
        if hc or lo or len(t) == 1 or al:
            out.append(t)
        elif len(t) >= 3 and t[0] in ("'", '"'):
            out.append(t[0] + t[1].upper() + t[2:].lower())
        else:
            out.append(t[:1].upper() + t[1:].lower())
    return "".join(out)


def _to_title_case(text: list[Any]) -> list[Any]:
    """``tools::toTitleCase()`` (vectorised; ``NA`` stays ``NA``)."""
    return [_title_case1(t) for t in text]


def _summarise_n(table: pd.DataFrame, name: str) -> pd.DataFrame:
    """``dplyr::summarise(table, .by = "paper_id", <name> = dplyr::n())``."""
    sizes = table.groupby("paper_id", sort=False, dropna=False).size()
    return pd.DataFrame(
        {
            "paper_id": pd.array(list(sizes.index), dtype="string"),
            name: pd.array([int(v) for v in sizes.tolist()], dtype="Int64"),
        }
    )


@module(
    title="Replication Check",
    description=(
        "This module checks references and warns for citations of original studies for which "
        "replication or reproduction studies exist in the FLoRA database."
    ),
    details="""
        The Replication Check module compares the reference list against original studies in the FLoRA (FORRT Library of Reproduction and Replication Attempts) database based on the DOI. If a study in the database is found, a reminder is provided that a replication or reproduction of the original study exists, and should be cited.

        No reminder is given when the paper already cites that replication or reproduction, or is that replication. A reference matches when it has the replication's DOI or another DOI FLoRA gives for it (a preprint, the individual report of a study in a project paper, or that project paper), or when its text contains both the replication's title (of at least 20 characters, compared as words in lower case) and the surname of its first author. The title and surname also find a replication cited without a DOI or as another version, and keep apart replications with the same title by different authors. The paper itself counts as the replication when it has the replication's DOI or its title.

        No reminder is given either for a replication or reproduction published more than a year after the paper, which the authors could not have cited: the year in brackets in FLoRA's reference is compared with the year of the paper's publication date (`published_date` in `info`). A paper without a publication date, such as a manuscript, gets every reminder.

        Original studies are found only by DOI: the DOI in the paper's reference list, or one looked up with `add_bib_match()` before the module runs (see `ref_table()`). A cited original without a DOI is not checked.

        It is possible the original study was cited for other reasons than the empirical claim tested, or that the replication/reproduction in the FLoRA database is for only one of the studies in the paper, and not the study the authors discuss.

        metacheck looks for a newer FLoRA once a day (see `FLoRA()`), and `FLoRA_update()` looks at once. For more information, see <https://forrt.org/replication-hub/flora/>.
    """,
    keywords=["reference"],
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
        "Lukas Wallrich <l.wallrich@bbk.ac.uk>",
    ],
    params={
        "paper": "a paper object or paperlist object",
        "show_outcomes": (
            "logical. If TRUE, include the replication or\n"
            "reproduction outcome in the report table. Default is FALSE."
        ),
        "llm": (
            "whether this check may use the language model (TRUE or FALSE); the default "
            "copies the global setting `llm_use()`. This check calls no model itself, so "
            "the value has no effect yet"
        ),
    },
)
def ref_replication(
    paper: Any,
    show_outcomes: bool = False,
    llm: bool | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """Port of ``inst/modules/ref_replication.R::ref_replication()``.

    Joins the paper's references (with their ``bib_match``-fixed DOIs, via
    ``ref_table()``) to the FLoRA database of replications on the original
    study's DOI, and leaves out replications the paper already cites (by any of
    their DOIs, or by title and first author) or is itself.
    """
    from metacheck.db.replications import FLoRA, _ref_replication_year
    from metacheck.papers.tables import paper_table, ref_table
    from metacheck.report.blocks import _ref_checked_text, _ref_lookup_failed_text, _ref_shown

    # create table ----
    refs = ref_table(paper)
    n_refs = len(refs.loc[:, ["paper_id", "bib_id"]].drop_duplicates())
    bib = _with_doi(refs)
    failed_text = _ref_lookup_failed_text(paper, refs)

    # If there are no rows, return immediately
    if len(bib) == 0:
        return _NO_REFS | {"summary_text": _NO_REFS["summary_text"] + failed_text}

    flora_nodoi, flora_keys, flora_by_doi = _flora_index(FLoRA())

    # DOIs compared without a resolver prefix, with percent-encoding undone and in lower
    # case, as DOIs are (U157); the reference keeps its own DOI. A paper can cite an
    # original twice, and FLoRA lists several replications (many-to-many)
    bib_keys = [_doi_key(d) for d in bib["doi"].tolist()]
    wanted = {k for k in bib_keys if k is not None}
    keep_idx = sorted({idx for k in wanted for idx in flora_by_doi.get(k, ())})
    if not keep_idx:
        flora_sub = flora_nodoi.iloc[0:0].assign(_key=pd.array([], dtype=pd.StringDtype()))
    else:
        flora_sub = flora_nodoi.iloc[keep_idx].assign(
            _key=pd.array([flora_keys[i] for i in keep_idx], dtype=pd.StringDtype())
        )
    table = (
        bib.assign(_key=pd.array(bib_keys, dtype=pd.StringDtype()))
        .merge(flora_sub, on="_key", how="inner", sort=False)
        .drop(columns="_key")
        .reset_index(drop=True)
    )
    n_matched = len(table)

    ## each replication's DOIs: its DOI, the DOIs among its other identifiers (a preprint,
    ## a project paper's individual report, or the project paper itself), and its URL when
    ## that is a DOI link
    def rep_dois(doi: Any, alt: Any, url: Any) -> list[str]:
        keys = [_doi_key(v) for v in [doi, *_split_ids(alt), url]]
        return list(dict.fromkeys(k for k in keys if k is not None and k.startswith("10.")))

    rep_ids = [
        rep_dois(d, a, u)
        for d, a, u in zip(
            table["replication_doi"].tolist(),
            table["replication_alt"].tolist(),
            table["replication_url"].tolist(),
            strict=True,
        )
    ]

    ## remove rows that are already cited by the same paper (metacheck compared with every
    ## paper's references before 0.4.4.26, U116): by any of the replication's DOIs, or by a
    ## reference whose text holds both the replication's title and its first author's
    ## surname (a replication cited without a DOI, as another version, or with a title the
    ## PDF reader ran into the journal name). A reference without text is searched by its
    ## details in the reference list, as the report shows them
    cited: dict[Any, set[str]] = {}
    for pid, k in zip(bib["paper_id"].tolist(), bib_keys, strict=True):
        if k is not None:
            cited.setdefault(pid, set()).add(k)
    ref_words: dict[Any, list[str]] = {}
    ref_text = _ref_shown(refs["text"], refs, paper)
    for pid, txt in zip(refs["paper_id"].tolist(), ref_text.tolist(), strict=True):
        ref_words.setdefault(pid, []).append(_words(txt))
    # Also include structured bib / bib_match title+authors so truncated reference lines still match.
    # Use paper_table() (not p.get()) so lazy paper tables stay unmaterialized and ref_table() cache hits.
    from metacheck.papers.tables import (
        _paper_doi,
        _paper_info_fallback,
        as_paper_list,
    )

    for tbl_name in ("bib", "bib_match"):
        tbl = paper_table(paper, tbl_name)
        if not isinstance(tbl, pd.DataFrame) or not len(tbl) or "title" not in tbl.columns:
            continue
        t_pids = tbl["paper_id"].tolist()
        auths = tbl["authors"].tolist() if "authors" in tbl.columns else [None] * len(tbl)
        for pid, t_val, a_val in zip(t_pids, tbl["title"].tolist(), auths, strict=True):
            if is_missing(t_val):
                continue
            if isinstance(a_val, list | tuple):
                a_str = " ".join(
                    str(x.get("family") or x.get("literal") or "")
                    if isinstance(x, dict)
                    else str(x)
                    for x in a_val
                )
            else:
                a_str = "" if is_missing(a_val) else str(a_val)
            ref_words.setdefault(pid, []).append(_words(f"{a_str} {t_val}"))
    rep_title = [_words(t) for t in table["replication_title"].tolist()]
    rep_author = [f" {_first_author(r)} " for r in table["replication_ref"].tolist()]
    # a title of 20+ characters and a surname
    by_title = [len(t) >= 22 and len(a) >= 4 for t, a in zip(rep_title, rep_author, strict=True)]
    pids = table["paper_id"].tolist()
    already_cited = []
    for i, pid in enumerate(pids):
        txt = ref_words.get(pid, [])
        hit = any(k in cited.get(pid, ()) for k in rep_ids[i]) or (
            by_title[i] and any(rep_title[i] in w and rep_author[i] in w for w in txt)
        )
        already_cited.append(hit)
    kept = [not c for c in already_cited]
    table = table.loc[kept].reset_index(drop=True)
    rep_ids = [x for x, k in zip(rep_ids, kept, strict=True) if k]
    rep_title = [x for x, k in zip(rep_title, kept, strict=True) if k]
    by_title = [x for x, k in zip(by_title, kept, strict=True) if k]

    ## remove rows whose replication is the citing paper itself: a replication report cites
    ## the original it replicates, and was told to cite itself (#695). FLoRA can list only
    ## the preprint or thesis of a published paper, so the paper's own title, info_match,
    ## and related preprint/companion DOIs count as well.
    own = paper_table(paper, "info", ["doi", "title", "published_date"])
    own_doi = dict(zip(own["paper_id"].tolist(), own["doi"].tolist(), strict=True))
    titles = own["title"].tolist() if "title" in own.columns else [None] * len(own)
    own_title = dict(zip(own["paper_id"].tolist(), titles, strict=True))
    pub_dates = (
        own["published_date"].tolist() if "published_date" in own.columns else [None] * len(own)
    )
    own_pub_date: dict[Any, Any] = {}
    for pid, pd_val in zip(own["paper_id"].tolist(), pub_dates, strict=True):
        if pid not in own_pub_date:
            own_pub_date[pid] = pd_val
    related_self_dois: dict[Any, set[str]] = {}
    for p in as_paper_list(paper):
        pid = str(p.paper_id)
        if is_missing(own_doi.get(pid)):
            fb_doi = _paper_doi(p)
            if fb_doi:
                own_doi[pid] = fb_doi
        if is_missing(own_title.get(pid)):
            fb_title = _paper_info_fallback(p, "title")
            if isinstance(fb_title, str) and fb_title.strip():
                own_title[pid] = fb_title
        rel = p.get("related")
        if isinstance(rel, pd.DataFrame) and {"relation", "doi"} <= set(rel.columns):
            for r_kind, r_doi in zip(rel["relation"].tolist(), rel["doi"].tolist(), strict=True):
                if isinstance(r_kind, str) and r_kind.lower() in ("preprint", "companion"):
                    rk = _doi_key(r_doi)
                    if rk:
                        related_self_dois.setdefault(pid, set()).add(rk)
    is_self = []
    for i, pid in enumerate(table["paper_id"].tolist()):
        od = _doi_key(own_doi.get(pid))
        rel_keys = related_self_dois.get(pid, ())
        is_self.append(
            (od is not None and od != "" and od in rep_ids[i])
            or any(rk in rep_ids[i] for rk in rel_keys)
            or (by_title[i] and _words(own_title.get(pid)) == rep_title[i])
        )
    table = table.loc[[not x for x in is_self]].reset_index(drop=True)

    ## remove rows whose replication came out more than a year after the paper:
    ## the authors could not have cited it (#716: a replication of 2023 was
    ## suggested to a paper of 2021). The replication's year is the one in
    ## brackets in FLoRA's reference; the paper's is that of `published_date`.
    ## A year's difference stays, as a paper can cite a replication in press.
    ## Without either year the row stays: a manuscript has no publication date,
    ## and its authors can still cite every replication
    own_year = _ref_replication_year([own_pub_date.get(pid) for pid in table["paper_id"].tolist()])
    rep_year = _ref_replication_year(table["replication_ref"].tolist(), in_brackets=True)
    is_later = [
        oy is not None and ry is not None and ry > oy + 1
        for oy, ry in zip(own_year, rep_year, strict=True)
    ]
    n_later = sum(is_later)
    table = table.loc[[not x for x in is_later]].reset_index(drop=True)

    # Remove trailing URLs from reference text to avoid duplication with link, except in a
    # project paper's reference that names the individual report ("... Individual report
    # available at https://osf.io/yt5q8/"): that URL is the report itself
    ref_col = table["replication_ref"]
    names_report = [bool(v) for v in grepl(_REPORT_AT, ref_col, ignore_case=True)]
    stripped = trimws(gsub(r"https?://[^[:space:]]+$", "", ref_col, ignore_case=True))
    table["replication_ref"] = pd.array(
        [
            v if keep_url or is_missing(v) else s
            for v, s, keep_url in zip(ref_col.tolist(), stripped, names_report, strict=True)
        ],
        dtype="string",
    )

    # traffic_light ----
    tl = "info" if len(table) else "na"

    # each pair of an original and a replication counts once per paper, also when the paper
    # cites the original twice (e.g. its DOI in two spellings)
    pair = [
        tuple(_chr(v) for v in row)
        for row in zip(
            table["paper_id"].tolist(),
            [_doi_key(d) for d in table["doi"].tolist()],
            table["replication_doi"].tolist(),
            table["replication_url"].tolist(),
            table["replication_ref"].tolist(),
            table["replication_type"].tolist(),
            strict=True,
        )
    ]
    first = (~pd.Series(pair, dtype=object).duplicated()).tolist()

    # summary_table ----
    summary_table = _summarise_n(table.loc[first], "replications")

    # what was left out for its date, said in the report
    later_text = (
        f" We left out {n_later:d} replication{plural(n_later)} or "
        f"reproduction{plural(n_later)} published more than a year after the paper."
        if n_later > 0
        else ""
    )

    # summary_text & report ----
    n_doi = len(bib.loc[:, ["paper_id", "bib_id"]].drop_duplicates())
    checked_text = _ref_checked_text(n_doi, n_refs)
    report: Any
    if len(table) == 0:
        if n_matched > 0:
            summary_text = (
                "We found no replications or reproductions in the FLoRA database to add for "
                "the originals you cited."
            )
        else:
            summary_text = "No citations to original studies in the FLoRA database were found."
        summary_text += failed_text
        report = f"{checked_text} {summary_text}{later_text}"
    else:
        ## summary_text ----
        types = table["replication_type"].loc[first]
        n_replications = int((types == "replication").fillna(False).sum())
        n_reproductions = int((types == "reproduction").fillna(False).sum())
        n_originals = len({_chr(_doi_key(d)) for d in table["doi"].tolist()})

        if n_reproductions == 0:
            summary_text = (
                f"We found {n_replications:d} replication{plural(n_replications)} for "
                f"{n_originals:d} original{plural(n_originals)} you cited."
            )
        elif n_replications == 0:
            summary_text = (
                f"We found {n_reproductions:d} reproduction{plural(n_reproductions)} for "
                f"{n_originals:d} original{plural(n_originals)} you cited."
            )
        else:
            summary_text = (
                f"We found {n_replications:d} replication{plural(n_replications)} and "
                f"{n_reproductions:d} reproduction{plural(n_reproductions)} for "
                f"{n_originals:d} original{plural(n_originals)} you cited."
            )

        summary_text += failed_text

        ## report_text ----
        has_both_types = n_replications > 0 and n_reproductions > 0

        if n_reproductions == 0:
            study_type_text = plural(n_replications, "replication study", "replication studies")
            col_header = "Replication"
        elif n_replications == 0:
            study_type_text = plural(n_reproductions, "reproduction study", "reproduction studies")
            col_header = "Reproduction"
        else:
            study_type_text = "replication/reproduction studies"
            col_header = "Replication/Reproduction"

        report_text = (
            f"{checked_text} {summary_text}{later_text}\n\n"
            f"Check if you are aware of the {study_type_text}, and cite "
            f"{plural(n_replications + n_reproductions, 'it', 'them')} where appropriate."
        )

        ## report_table ----
        # the individual report's URL (after "available at") becomes a link
        ref_html: list[Any] = []
        for r, named in zip(table["replication_ref"].tolist(), names_report, strict=True):
            if named:
                m = _REPORT_AT_RE.search(r)
                at = m.start() if m else 0
                linked = gsub(
                    r"(https?://)([^[:space:]]+)",
                    r"<a href='\1\2' target='_blank'>\2</a>",
                    r[at:],
                )
                ref_html.append(r[:at] + str(linked))
            else:
                ref_html.append(r)

        # Create links using DOI if available, otherwise use URL
        rep_doi = table["replication_doi"]
        has_doi = (rep_doi.notna() & (rep_doi != "")).fillna(False).tolist()
        # Format DOI links with doi: prefix to match format_ref() output
        bare = [_chr(_no_prefix(v)) for v in rep_doi.tolist()]
        doi_links = link(
            url=[f"https://doi.org/{d}" for d in bare],
            text=[f"doi:{d}" for d in bare],
        )
        url_links = link(table["replication_url"].tolist())
        replication_links = [
            d if h else u for h, d, u in zip(has_doi, doi_links, url_links, strict=True)
        ]

        # Only label entries with type if both replications and reproductions are present
        if has_both_types:
            type_label = _to_title_case(table["replication_type"].tolist())
            rep_col = [
                f"<b>[{_chr(t)}]</b> {_chr(r)} {_chr(lk)}"
                for t, r, lk in zip(type_label, ref_html, replication_links, strict=True)
            ]
        else:
            rep_col = [
                f"{_chr(r)} {_chr(lk)}" for r, lk in zip(ref_html, replication_links, strict=True)
            ]
        report_table = pd.DataFrame(
            {
                "Reference": _ref_shown(table["text"], table, paper).to_numpy(),
                col_header: pd.array(rep_col, dtype="string"),
            }
        )

        # the type is in the column header, or in each row's label
        if show_outcomes:
            report_table["Outcome"] = table["replication_outcome"].to_numpy()

        ## report ----
        colwidths = [0.35, 0.45, 0.2] if show_outcomes else [0.5, 0.5]
        report = [report_text, scroll_table(report_table, colwidths=colwidths)]

    # return a list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
