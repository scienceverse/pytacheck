"""Port of ``R/archive-registry.R``: the research data repositories registered at re3data.org.

About 1,700 repositories with their names, abbreviations and web addresses, packaged as
``resources/data/repo_registry.tsv`` (metacheck's ``inst/extdata/repo_registry.tsv``, made by its
``data-raw/re3data.R`` and ``data-raw/repo_registry.R``; copied, never edited by hand). A paper
that names one of them, or links to one, shares its data in a repository, also when metacheck
cannot read that repository: the Protein Data Bank, ClinVar, ProteomeXchange, a university's data
archive (metacheck #755, #660). The list holds data providers that authors can deposit in; a
repository that another finder reads (Zenodo, the OSF, Figshare, ...) is not on it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pandas as pd

__all__ = ["registry_links"]

#: The table and its word index, read once per session (R: ``.repo_registry_cache``). Tests put a
#: small table in place of the real one under "table" and remove "names_rx".
_REGISTRY_CACHE: dict[str, Any] = {}

_COLUMNS = ("id", "name", "url", "host", "path", "names", "access", "type")


def _repo_registry() -> pd.DataFrame:
    """Port of ``.repo_registry()``: the registry table (``id``, ``name``, ``url``, ``host`` without
    "www.", ``path`` when the repository is a part of a site, ``names`` "|"-separated, ``access``
    "|"-separated, ``type``), all text, ``NA`` for an empty field."""
    if "table" in _REGISTRY_CACHE:
        return _REGISTRY_CACHE["table"]  # type: ignore[no-any-return]
    import csv
    import io
    from importlib import resources

    import pandas as pd

    try:
        raw = (
            resources.files("metacheck.resources")
            .joinpath("data/repo_registry.tsv")
            .read_text("utf-8")
        )
        tbl = pd.read_csv(
            io.StringIO(raw),
            sep="\t",
            dtype="string",
            quoting=csv.QUOTE_NONE,
            keep_default_na=False,
            na_values=[""],
        )
    except FileNotFoundError:
        tbl = pd.DataFrame({c: pd.Series([], dtype="string") for c in _COLUMNS})
    _REGISTRY_CACHE["table"] = tbl
    return tbl


def _col(registry: pd.DataFrame, name: str) -> list[str | None]:
    """A column of the registry as text, ``None`` for a missing value."""
    from metacheck._values import is_missing

    if name not in registry.columns:
        return [None] * len(registry)
    return [None if is_missing(v) else str(v) for v in registry[name].tolist()]


_HOST_RX = re.compile(r"^(?:https?://)?([^/?#]+).*$", re.DOTALL)
_REST_RX = re.compile(r"^(?:https?://)?[^/?#]+")


def _registry_hosts_index(
    reg: pd.DataFrame,
) -> tuple[list[str | None], list[str | None], dict[str, list[int]]]:
    cached = _REGISTRY_CACHE.get("hosts_idx")
    if cached is not None and cached[0] is reg:
        return cached[1], cached[2], cached[3]
    hosts = _col(reg, "host")
    paths = _col(reg, "path")
    by_host: dict[str, list[int]] = {}
    for j, h in enumerate(hosts):
        if h is not None:
            by_host.setdefault(h, []).append(j)
    if reg is _REGISTRY_CACHE.get("table"):
        _REGISTRY_CACHE["hosts_idx"] = (reg, hosts, paths, by_host)
    return hosts, paths, by_host


def _registry_match_hosts(
    href: Sequence[str | None], registry: pd.DataFrame | None = None
) -> list[int | None]:
    """Port of ``.registry_match_hosts()``: the registry row (0-based) each link is on, ``None``
    for none.

    The link's host is the repository's host or a subdomain of it ("files.pdbe.org" for
    "pdbe.org"), and, when the repository is a part of a site, the link is under its path. The
    most specific entry wins: one with a path over the whole host, a longer host over a shorter.
    """
    from metacheck._values import is_missing

    reg = _repo_registry() if registry is None else registry
    out: list[int | None] = [None] * len(href)
    if not len(href) or not len(reg):
        return out
    hosts, paths, by_host = _registry_hosts_index(reg)
    for i, h in enumerate(href):
        if is_missing(h):
            continue
        s = str(h)
        host = re.sub(r"^www\.", "", _HOST_RX.sub(r"\1", s)).lower()
        if not host:
            continue
        rest = re.sub("/+$", "", _REST_RX.sub("", s, count=1).lower())
        # the host itself and every domain it is a subdomain of
        labels = host.split(".")
        cand: list[int] = []
        for n in range(len(labels)):
            cand += by_host.get(".".join(labels[n:]), [])
        cand.sort()
        ok = [
            j
            for j in cand
            if paths[j] is None or (rest + "/").startswith(str(paths[j]).lower() + "/")
        ]
        if not ok:
            continue
        ok.sort(key=lambda j: (-len(paths[j] or ""), -len(str(hosts[j]))))
        out[i] = ok[0]
    return out


_WORD_SPLIT = re.compile(r"[\W_]+")


def _registry_words(text: Sequence[str | None]) -> list[list[str]]:
    """Port of ``.registry_words()``: the distinct words (letters and digits, case as given) of
    each text, in their order."""
    out: list[list[str]] = []
    for t in text:
        words = [] if t is None else [w for w in _WORD_SPLIT.split(str(t)) if w]
        out.append(list(dict.fromkeys(words)))
    return out


def _r_escape(x: str) -> str:
    return re.sub(r"([][{}()+*^$|\\?.])", r"\\\1", x)


def _registry_names_index(registry: pd.DataFrame | None = None) -> dict[str, Any]:
    """Port of ``.registry_names_index()``: the names as a word index.

    Each name with its registry row, whether it is an abbreviation (no space: matched with its
    capitals, "PDB" and not "pdb"; a name of several words is matched whatever its capitals),
    its words (in small letters for a name of several words) and the expression that confirms
    it, as whole words in their order.
    """
    if "names_rx" in _REGISTRY_CACHE:
        return _REGISTRY_CACHE["names_rx"]  # type: ignore[no-any-return]
    reg = _repo_registry() if registry is None else registry
    names: list[str] = []
    rows: list[int] = []
    for j, v in enumerate(_col(reg, "names")):
        for nm in [] if v is None else v.split("|"):
            if nm:
                names.append(nm)
                rows.append(j)
    abbr = [" " not in nm for nm in names]
    words = _registry_words([nm if a else nm.lower() for nm, a in zip(names, abbr, strict=True)])
    rx = [
        f"(?{'-i' if a else 'i'}:\\b{_r_escape(nm)}\\b)" for nm, a in zip(names, abbr, strict=True)
    ]
    by_word: dict[str, list[int]] = {}
    for i, ws in enumerate(words):
        for w in ws:
            by_word.setdefault(w, []).append(i)
    out = {"names": names, "rows": rows, "abbr": abbr, "words": words, "rx": rx, "by_word": by_word}
    _REGISTRY_CACHE["names_rx"] = out
    return out


def _registry_match_names(
    text: Sequence[str | None], registry: pd.DataFrame | None = None
) -> list[tuple[int, int, str]]:
    """Port of ``.registry_match_names()``: ``(k, row, name)`` for each repository text ``k`` names
    (0-based text index and registry row).

    A text is a candidate for a name only when it holds every word of the name; the name is
    then matched on it as whole words in their order. A name of several words followed by a
    further capitalised word is a longer name of something else ("NCBI Gene Expression
    Omnibus"), and a name inside a longer matched name of another repository in the same text
    ("Data Bank" in "Protein Data Bank") does not count. Texts in their order; one row per text
    and repository.
    """
    from metacheck._r.regex import detector

    reg = _repo_registry() if registry is None else registry
    if not len(text) or not len(reg):
        return []
    ix = _registry_names_index(reg)
    if not ix["names"]:
        return []
    by_word: dict[str, list[int]] = ix["by_word"]
    pairs: list[tuple[int, int]] = []
    for k, ws in enumerate(_registry_words(text)):
        low = list(dict.fromkeys(w.lower() for w in ws))
        # the names of several words by the words in small letters, then the abbreviations by
        # the words as written; each in the order its first word comes in the text
        for words, abbr in ((low, False), (ws, True)):
            have = set(words)
            seen: set[int] = set()
            for w in words:
                for i in by_word.get(w, ()):
                    if i in seen or ix["abbr"][i] != abbr:
                        continue
                    seen.add(i)
                    if all(x in have for x in ix["words"][i]):
                        pairs.append((k, i))
    hits: list[tuple[int, int, str]] = []
    for k, i in pairs:
        s = str(text[k])
        rx = ix["rx"][i]
        if not detector(rx, False, True, False)(s):
            continue
        if not ix["abbr"][i] and detector(rx + r"\s+[A-Z][a-z]+", False, True, False)(s):
            continue
        hits.append((k, ix["rows"][i], ix["names"][i]))
    # a name inside a longer matched name of the same text, of another row
    kept = []
    for k, row, name in hits:
        inside = detector(f"\\b{_r_escape(name)}\\b", True, True, False)
        if any(
            k2 == k and row2 != row and len(n2) > len(name) and inside(n2) for k2, row2, n2 in hits
        ):
            continue
        kept.append((k, row, name))
    kept.sort(key=lambda h: h[0])
    out: list[tuple[int, int, str]] = []
    done: set[tuple[int, int]] = set()
    for k, row, name in kept:
        if (k, row) not in done:
            done.add((k, row))
            out.append((k, row, name))
    return out


#: The data were put in a named repository, or a reader fetches them there: "deposited in", "are
#: available at", "can be found in the ... under accession". Not "data from X" or "obtained from
#: X", which is use of X's data (#755).
_REGISTRY_DEPOSIT_RX = (
    r"\bdeposit|\b(submitted|uploaded|added|contributed) to\b"
    r"|\b(available|accessible|archived|stored|hosted|released|published|found)"
    r"\s+(freely |publicly |openly )?(in|at|on|through|via|from|with)\b"
    r"|\b(are|is|were) (held |stored |archived )?(in|at|on|with) the\b|\baccession\b"
)
# Lossless ASCII literal prefilter covering every branch of _REGISTRY_DEPOSIT_RX
# (none contains 'k', so ASCII case-folding is exact across all of Unicode).
_DEPOSIT_LITERALS: tuple[str, ...] = (
    "deposit",
    "submitted to",
    "uploaded to",
    "added to",
    "contributed to",
    "available",
    "accessible",
    "archived",
    "stored",
    "hosted",
    "released",
    "published",
    "found",
    "in the",
    "at the",
    "on the",
    "with the",
    "accession",
)
_DEPOSIT_SCANNER: Any = None
_SKIP_SECTIONS = frozenset({"references", "acknowledgement", "acknowledgements", "funding"})


def _deposit_scanner() -> Any:
    global _DEPOSIT_SCANNER
    if _DEPOSIT_SCANNER is None:
        from metacheck._scan import MultiScanner

        _DEPOSIT_SCANNER = MultiScanner(_DEPOSIT_LITERALS, ignore_case=True)
    return _DEPOSIT_SCANNER


def _registry_text_kept(tx: pd.DataFrame, paper: Any) -> list[bool]:
    """Port of ``.registry_text_kept()``: which rows of a text table are in a section other than
    the references, acknowledgements and funding; ``True`` when the paper does not say."""
    from metacheck.papers.tables import paper_table

    n = len(tx)
    if not n or "section_id" not in tx.columns:
        return [True] * n
    try:
        se = paper_table(paper, "section", ["section_id", "section_type"])
    except Exception:
        return [True] * n
    if not {"section_id", "section_type"} <= set(se.columns):
        return [True] * n
    pid = se["paper_id"] if "paper_id" in se.columns else [tx["paper_id"].iloc[0]] * len(se)
    types = {
        (str(p), str(s)): t
        for p, s, t in zip(pid, se["section_id"], se["section_type"], strict=True)
    }
    skip = {"references", "acknowledgement", "acknowledgements", "funding"}
    return [
        types.get((str(p), str(s))) not in skip
        for p, s in zip(tx["paper_id"], tx["section_id"], strict=True)
    ]


_NONE_SPEC = (
    ("paper_id", "string"),
    ("href", "string"),
    ("repo_type", "string"),
    ("registry_id", "string"),
    ("registry_name", "string"),
    ("access", "string"),
    ("named", "boolean"),
    ("link", "string"),
    ("text_id", "Int64"),
)


def _none() -> pd.DataFrame:
    from metacheck._dtypes import empty_frame

    return empty_frame(_NONE_SPEC)


def registry_links(paper: Any) -> pd.DataFrame:
    """Port of ``R/archive-registry.R::registry_links()``: links to, and names of, the
    repositories registered at re3data.

    The research data repositories registered at re3data.org that metacheck does not read with
    a finder of its own: a link on one of their web addresses, or a sentence that names one (its
    name, or an abbreviation of four letters or more written with its capitals) and puts data
    there ("deposited in", "available at", "accession"), is a deposit in a repository. Names in
    the references, acknowledgements and funding sections do not count. Such a deposit is
    listed, not read.

    Returns a row for each repository a paper links to or names (a link before a name, the
    first of each): ``paper_id``, ``href`` (the link, or the repository's address when only its
    name is given), ``repo_type`` ("registry"), ``registry_id`` (the re3data id),
    ``registry_name``, ``access`` (re3data's data access types, "|"-separated), ``named``
    (``True`` when found by name alone), ``link`` (as the paper writes it, ``NA`` when named) and
    ``text_id``.
    """
    import pandas as pd

    from metacheck._r.regex import detector
    from metacheck._values import as_int, is_missing
    from metacheck.papers import paper_id as paper_ids
    from metacheck.papers.tables import _paper_links, paper_table

    reg = _repo_registry()
    if not len(reg):
        return _none()
    ids = list(paper_ids(paper))
    first = ids[0] if ids else None
    rows: list[tuple[Any, str | None, int, bool, str | None, int | None]] = []

    # links, by their address
    links = _paper_links(paper)
    hrefs = [None if is_missing(h) else str(h) for h in links["href"]] if len(links) else []
    lpid = links["paper_id"].tolist() if "paper_id" in links.columns else [first] * len(links)
    ltid = links["text_id"].tolist() if "text_id" in links.columns else [None] * len(links)
    for h, row, p, t in zip(hrefs, _registry_match_hosts(hrefs, reg), lpid, ltid, strict=True):
        if row is not None and h is not None:
            rows.append((p, re.sub("[.,;:]+$", "", h), row, False, h, as_int(t)))

    # names, in the sentences of the text that put the data in the repository, not of the
    # references, acknowledgements or funding (a paper cited or a funder is no deposit)
    from metacheck._dtypes import BOOL as _BOOL_DTYPE
    from metacheck._dtypes import INT64 as _INT64_DTYPE
    from metacheck._dtypes import STRING as _STRING_DTYPE
    from metacheck.core.doc import Doc
    from metacheck.papers.model import Paper

    deposit = detector(_REGISTRY_DEPOSIT_RX, True, True, False)
    scanner = _deposit_scanner()
    urls = _col(reg, "url")

    used_fast = False
    if isinstance(paper, Paper):
        raw_text = paper._tables.get("text")
        if not (isinstance(raw_text, pd.DataFrame) and (raw_text.columns == "text").sum() > 1):
            doc = Doc.of(paper)
            if doc._join is not None and "text" not in doc.missing:
                used_fast = True
                all_texts = doc.text
                sec_types = doc.section_type
                kept_idx = [
                    i
                    for i, (t, st) in enumerate(zip(all_texts, sec_types, strict=True))
                    if t is not None and st not in _SKIP_SECTIONS
                ]
                cand_idx = scanner.row_hits(all_texts, kept_idx) if kept_idx else []
                hit_idx = [i for i in cand_idx if deposit(all_texts[i])]
                if hit_idx:
                    texts: list[str | None] = [all_texts[i] for i in hit_idx]
                    tids = doc.values("text_id") if "text_id" in doc.columns else [None] * doc.n
                    tpid = [doc.paper_id] * len(hit_idx)
                    ttid = [tids[i] for i in hit_idx]
                    for k, row, _name in _registry_match_names(texts, reg):
                        rows.append((tpid[k], urls[row], row, True, None, as_int(ttid[k])))

    if not used_fast:
        tx = paper_table(paper, "text", ["text", "text_id", "section_id"])
        if "paper_id" not in tx.columns:
            tx = tx.assign(paper_id=first)
        tx = tx[_registry_text_kept(tx, paper)]
        raw_col = [None if is_missing(s) else str(s) for s in tx["text"].tolist()]
        cand_idx = scanner.row_hits(raw_col) if raw_col else []
        hit_idx = [i for i in cand_idx if deposit(raw_col[i])]
        if hit_idx:
            texts = [raw_col[i] for i in hit_idx]
            all_pid = tx["paper_id"].tolist()
            all_tid = tx["text_id"].tolist()
            tpid = [all_pid[i] for i in hit_idx]
            ttid = [all_tid[i] for i in hit_idx]
            for k, row, _name in _registry_match_names(texts, reg):
                rows.append((tpid[k], urls[row], row, True, None, as_int(ttid[k])))
    if not rows:
        return _none()

    # one row per paper and repository: a link before a name, and the first of each; papers in
    # their order, sentences in theirs
    order = {p: n for n, p in reversed(list(enumerate(ids)))}
    big = float("inf")
    rows.sort(
        key=lambda r: (
            order.get(r[0], big),
            r[3],
            big if r[5] is None else r[5],
        )
    )
    seen: set[tuple[Any, int]] = set()
    kept = []
    for r in rows:
        if (r[0], r[2]) not in seen:
            seen.add((r[0], r[2]))
            kept.append(r)
    reg_id, reg_name, access = _col(reg, "id"), _col(reg, "name"), _col(reg, "access")
    return pd.DataFrame(
        {
            "paper_id": pd.Series(
                [None if is_missing(r[0]) else str(r[0]) for r in kept], dtype=_STRING_DTYPE
            ),
            "href": pd.Series([r[1] for r in kept], dtype=_STRING_DTYPE),
            "repo_type": pd.Series(["registry"] * len(kept), dtype=_STRING_DTYPE),
            "registry_id": pd.Series([reg_id[r[2]] for r in kept], dtype=_STRING_DTYPE),
            "registry_name": pd.Series([reg_name[r[2]] for r in kept], dtype=_STRING_DTYPE),
            "access": pd.Series([access[r[2]] for r in kept], dtype=_STRING_DTYPE),
            "named": pd.Series([r[3] for r in kept], dtype=_BOOL_DTYPE),
            "link": pd.Series([r[4] for r in kept], dtype=_STRING_DTYPE),
            "text_id": pd.Series([r[5] for r in kept], dtype=_INT64_DTYPE),
        }
    )
