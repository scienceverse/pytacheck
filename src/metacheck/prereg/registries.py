"""Study registry identifiers in papers (port of ``R/prereg-registries.R``).

Finds registration numbers of clinical trial registries and other study
registries in the text and links of papers: ClinicalTrials.gov, ISRCTN,
EudraCT, CTIS, WHO primary registries (ANZCTR, ChiCTR, DRKS, CTRI, jRCT,
UMIN, PACTR, IRCT, NTR/OMON, ReBEC, CRiS, TCTR, ...), PROSPERO, INPLASY,
AEA RCT Registry, EGAP, RIDIE, PreclinicalTrials.eu and the Animal Study
Registry. One row per form of number in ``resources/data/prereg_registries.tsv``.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from importlib import resources
from typing import Any

import pandas as pd
import regex

from metacheck._values import is_missing

__all__ = ["registration_ids"]

#: The table, read once per session (R: ``.prereg_registries_cache``).
_PREREG_REGISTRIES_CACHE: dict[str, pd.DataFrame] = {}

_REGISTRY_COLUMNS = (
    "registry",
    "name",
    "pattern",
    "canonical",
    "context",
    "example",
    "url",
    "read_via",
    "field",
    "kind",
    "pad",
)

_RESULT_COLUMNS = (
    "paper_id",
    "id",
    "registry",
    "registry_name",
    "url",
    "read_via",
    "field",
    "role",
    "source",
    "text_id",
    "text",
    "error",
)


def _prereg_registries() -> pd.DataFrame:
    """Port of ``R/prereg-registries.R::.prereg_registries()``."""
    if "table" in _PREREG_REGISTRIES_CACHE:
        return _PREREG_REGISTRIES_CACHE["table"]
    try:
        raw = (
            resources.files("metacheck.resources")
            .joinpath("data/prereg_registries.tsv")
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
        tbl = pd.DataFrame({c: pd.Series([], dtype="string") for c in _REGISTRY_COLUMNS})

    patterns = [None if is_missing(v) else str(v) for v in tbl["pattern"].tolist()]
    kinds = [None if is_missing(v) else str(v) for v in tbl["kind"].tolist()]
    rxs: list[str] = []
    prefilters: list[str] = []
    for pat, kind in zip(patterns, kinds, strict=True):
        p = pat or ""
        if kind == "link":
            pf = regex.sub(r"/.*$", "", regex.sub(r"^\(\?i:", "", p))
            rx = rf"(?<![A-Za-z0-9])(?i:(?:https?://)?(?:[a-z0-9-]+\.)*){p}(?![A-Za-z0-9])"
            prefilters.append(pf)
            rxs.append(rx)
        else:
            rx = rf"(?<![A-Za-z0-9]){p}(?![A-Za-z0-9])"
            prefilters.append(rx)
            rxs.append(rx)

    tbl = tbl.copy()
    tbl["rx"] = pd.Series(rxs, dtype="string")
    tbl["prefilter"] = pd.Series(prefilters, dtype="string")
    _PREREG_REGISTRIES_CACHE["table"] = tbl
    return tbl


def _prereg_registry_url(
    template: Sequence[str | None], ids: Sequence[str | None]
) -> list[str | None]:
    """Port of ``R/prereg-registries.R::.prereg_registry_url()``.

    ``{id}`` is the number, ``{digits}`` its digits, ``{num}`` its digits
    without leading zeros.
    """
    out: list[str | None] = []
    for tmpl, ident in zip(template, ids, strict=True):
        if is_missing(tmpl) or tmpl is None:
            out.append(None)
            continue
        id_str = "" if is_missing(ident) or ident is None else str(ident)
        digits = regex.sub(r"[^0-9]", "", id_str)
        num = regex.sub(r"^0+(?=.)", "", digits)
        u = str(tmpl).replace("{id}", id_str).replace("{digits}", digits).replace("{num}", num)
        out.append(u)
    return out


def _prereg_numbers_in(
    text: Sequence[str | None], registries: pd.DataFrame | None = None
) -> pd.DataFrame:
    """Port of ``R/prereg-registries.R::.prereg_numbers_in()``.

    Returns one row per registration number found in *text*, ordered by
    text index ``i`` (0-based) and match position ``pos``.
    """
    if registries is None:
        registries = _prereg_registries()
    empty = pd.DataFrame(
        {
            "i": pd.Series([], dtype="Int64"),
            "pos": pd.Series([], dtype="Int64"),
            "registry": pd.Series([], dtype="string"),
            "id": pd.Series([], dtype="string"),
            "match": pd.Series([], dtype="string"),
        }
    )
    texts = list(text)
    if not texts or len(registries) == 0:
        return empty

    rows_i: list[int] = []
    rows_pos: list[int] = []
    rows_reg: list[str] = []
    rows_id: list[str] = []
    rows_match: list[str] = []

    reg_keys = registries["registry"].tolist()
    reg_rxs = registries["rx"].tolist()
    reg_pats = registries["pattern"].tolist()
    reg_cans = registries["canonical"].tolist()
    reg_ctxs = registries["context"].tolist()
    reg_pads = registries["pad"].tolist()

    for r in range(len(registries)):
        rx_pat = regex.compile(str(reg_rxs[r]))
        ctx_raw = reg_ctxs[r]
        ctx_pat = None if is_missing(ctx_raw) else regex.compile(str(ctx_raw), regex.IGNORECASE)
        core_pat = regex.compile(str(reg_pats[r]))
        canonical = str(reg_cans[r])
        pad_raw = reg_pads[r]
        pad: int | None = None
        if not is_missing(pad_raw):
            try:
                pad = int(str(pad_raw))
            except ValueError:
                pad = None
        reg_key = str(reg_keys[r])

        for idx, s in enumerate(texts):
            if is_missing(s) or s is None or not s:
                continue
            s_str = str(s)
            matches = list(rx_pat.finditer(s_str))
            if not matches:
                continue
            if ctx_pat is not None and ctx_pat.search(s_str) is None:
                continue
            for m in matches:
                matched = m.group(0)
                cm = core_pat.search(matched)
                core = cm.group(0) if cm is not None else matched
                ident = core_pat.sub(canonical, core, count=1)
                if pad is not None:
                    dm = regex.search(r"(\d+)$", ident)
                    if dm is not None:
                        digits = dm.group(1)
                        ident = ident[: len(ident) - len(digits)] + str(int(digits)).zfill(pad)
                rows_i.append(idx)
                rows_pos.append(m.start())
                rows_reg.append(reg_key)
                rows_id.append(ident)
                rows_match.append(matched)

    if not rows_i:
        return empty

    order = sorted(range(len(rows_i)), key=lambda k: (rows_i[k], rows_pos[k]))
    return pd.DataFrame(
        {
            "i": pd.Series([rows_i[k] for k in order], dtype="Int64"),
            "pos": pd.Series([rows_pos[k] for k in order], dtype="Int64"),
            "registry": pd.Series([rows_reg[k] for k in order], dtype="string"),
            "id": pd.Series([rows_id[k] for k in order], dtype="string"),
            "match": pd.Series([rows_match[k] for k in order], dtype="string"),
        }
    )


_ROLE_SAYS_RE = regex.compile(
    r"regist|identifier|trial (number|no\b|id\b)|\bprotocol\b|\bUTN\b",
    regex.IGNORECASE,
)
_ROLE_OWN_RE = regex.compile(
    r"\bwe (conducted|performed|carried out|ran|designed|did|undertook)\b|"
    r"\b(this|the present|the current|our) (\w+ ){0,3}(study|trial|review|meta-analysis)\b",
    regex.IGNORECASE,
)
_ROLE_HEADER_RE = regex.compile(r"regist", regex.IGNORECASE)
_ROLE_URL_RE = regex.compile(r"(?:https?://|www\.)\S+")
_ROLE_STOP_RE = regex.compile(
    r"\b(clinicaltrials|gov|number|no|id|registry|register|trial|trials|clinical|"
    r"the|and|at|in|with|on|of)\b"
)
_ROLE_WORD_RE = regex.compile(r"[a-z]{2,}")


def _prereg_role(
    sentence: Sequence[str | None],
    header: Sequence[str | None],
    match: Sequence[str | None],
) -> list[str]:
    """Port of ``R/prereg-registries.R::.prereg_role()``."""
    out: list[str] = []
    for s, h, m in zip(sentence, header, match, strict=True):
        s_str = "" if is_missing(s) or s is None else str(s)
        h_str = "" if is_missing(h) or h is None else str(h)
        m_str = "" if is_missing(m) or m is None else str(m)
        says = bool(_ROLE_SAYS_RE.search(s_str) or _ROLE_OWN_RE.search(s_str))
        in_section = bool(h_str and _ROLE_HEADER_RE.search(h_str))
        rest = _ROLE_URL_RE.sub(" ", s_str)
        if m_str:
            rest = rest.replace(m_str, " ")
        rest = _ROLE_STOP_RE.sub(" ", rest.lower())
        n_words = len(_ROLE_WORD_RE.findall(rest))
        out.append("registration" if (says or in_section or n_words <= 3) else "mentioned")
    return out


def _empty_result() -> pd.DataFrame:
    cols: dict[str, pd.Series] = {}
    for c in _RESULT_COLUMNS:
        if c == "text_id":
            cols[c] = pd.Series([], dtype="Int64")
        else:
            cols[c] = pd.Series([], dtype="string")
    return pd.DataFrame(cols)


def registration_ids(paper: Any) -> pd.DataFrame:
    """Find Registration Numbers of Study Registries in Papers.

    Port of ``R/prereg-registries.R::registration_ids()``: finds the
    registration numbers of clinical trial registries and other study
    registries in the text and the links of *paper*.
    """
    from metacheck.papers.model import is_paper, is_paper_list
    from metacheck.papers.tables import _paper_links, paper_table
    from metacheck.prereg.prospero import _prospero_key
    from metacheck.text.search import text_search

    if not is_paper(paper) and not is_paper_list(paper):
        raise ValueError("paper must be a paper or paperlist object.")

    registries = _prereg_registries()
    if len(registries) == 0:
        return _empty_result()

    link_mask = (registries["kind"] == "link").fillna(False).to_numpy(dtype=bool)
    non_link_pf = [str(x) for x in registries.loc[~link_mask, "prefilter"].tolist()]
    if non_link_pf:
        sentences = text_search(
            paper,
            "|".join(non_link_pf),
            return_="sentence",
            ignore_case=False,
            perl=True,
        )
    else:
        sentences = pd.DataFrame(columns=["paper_id", "text_id", "text", "header"])

    if bool(link_mask.any()):
        link_pf = list(
            dict.fromkeys(str(x) for x in registries.loc[link_mask, "prefilter"].tolist())
        )
        hosts = text_search(
            paper,
            "|".join(link_pf),
            return_="sentence",
            ignore_case=True,
            perl=True,
        )
        if len(hosts) > 0:
            existing = set(
                zip(
                    sentences["paper_id"].tolist() if "paper_id" in sentences.columns else [],
                    sentences["text_id"].tolist() if "text_id" in sentences.columns else [],
                    strict=True,
                )
            )
            keep_mask = [
                (pid, tid) not in existing
                for pid, tid in zip(
                    hosts["paper_id"].tolist(), hosts["text_id"].tolist(), strict=True
                )
            ]
            extra = hosts.loc[keep_mask]
            if len(extra) > 0:
                sentences = pd.concat([sentences, extra], ignore_index=True)

    links = _paper_links(paper)

    s_pid = (
        [None if is_missing(v) else str(v) for v in sentences["paper_id"].tolist()]
        if len(sentences)
        else []
    )
    s_tid = (
        [None if is_missing(v) else int(v) for v in sentences["text_id"].tolist()]
        if len(sentences)
        else []
    )
    s_txt = (
        [None if is_missing(v) else str(v) for v in sentences["text"].tolist()]
        if len(sentences)
        else []
    )
    s_hdr = (
        [None if is_missing(v) else str(v) for v in sentences["header"].tolist()]
        if len(sentences) and "header" in sentences.columns
        else [None] * len(sentences)
    )

    l_pid = (
        [None if is_missing(v) else str(v) for v in links["paper_id"].tolist()]
        if len(links)
        else []
    )
    l_tid = (
        [None if is_missing(v) else int(v) for v in links["text_id"].tolist()] if len(links) else []
    )
    l_href = (
        [None if is_missing(v) else str(v) for v in links["href"].tolist()] if len(links) else []
    )

    w_pid = s_pid + l_pid
    w_src = (["text"] * len(s_pid)) + (["link"] * len(l_pid))
    w_tid = s_tid + l_tid
    w_txt = s_txt + l_href
    w_hdr = s_hdr + ([None] * len(l_pid))

    found = _prereg_numbers_in(w_txt, registries)
    if len(found) == 0:
        return _empty_result()

    f_idx = [int(x) for x in found["i"].tolist()]
    f_reg = [str(x) for x in found["registry"].tolist()]
    f_id = [str(x) for x in found["id"].tolist()]
    f_match = [str(x) for x in found["match"].tolist()]

    out_pid = [w_pid[i] for i in f_idx]
    out_src = [w_src[i] for i in f_idx]
    out_tid = [w_tid[i] for i in f_idx]
    out_hdr = [w_hdr[i] for i in f_idx]
    sentence = [w_txt[i] for i in f_idx]

    # the sentence each number is in: for a link, the sentence that holds it
    if any(src == "link" for src in out_src):
        txt_tbl = paper_table(paper, "text", ["text", "text_id"])
        txt_map: dict[tuple[str | None, int | None], str | None] = {}
        if len(txt_tbl) > 0:
            for pid_v, tid_v, tx_v in zip(
                txt_tbl["paper_id"].tolist(),
                txt_tbl["text_id"].tolist(),
                txt_tbl["text"].tolist(),
                strict=True,
            ):
                key_pt = (
                    None if is_missing(pid_v) else str(pid_v),
                    None if is_missing(tid_v) else int(tid_v),
                )
                if key_pt not in txt_map:
                    txt_map[key_pt] = None if is_missing(tx_v) else str(tx_v)
        for j, src in enumerate(out_src):
            if src == "link":
                hit = txt_map.get((out_pid[j], out_tid[j]))
                if hit is not None:
                    sentence[j] = hit

    roles = _prereg_role(sentence, out_hdr, f_match)

    reg_lookup = {str(r): idx for idx, r in enumerate(registries["registry"].tolist())}
    r_idxs = [reg_lookup[r] for r in f_reg]
    templates = [
        None if is_missing(registries["url"].iloc[ri]) else str(registries["url"].iloc[ri])
        for ri in r_idxs
    ]
    urls = _prereg_registry_url(templates, f_id)
    for j, u in enumerate(urls):
        if u == "{match}":
            urls[j] = regex.sub(r"^(?!https?://)", "https://", f_match[j])

    out_reg = [regex.sub(r"_(record|search)$", "", r) for r in f_reg]
    out_reg_name = [str(registries["name"].iloc[ri]) for ri in r_idxs]
    out_read_via = [
        None
        if is_missing(registries["read_via"].iloc[ri])
        else str(registries["read_via"].iloc[ri])
        for ri in r_idxs
    ]
    out_field = [
        None if is_missing(registries["field"].iloc[ri]) else str(registries["field"].iloc[ri])
        for ri in r_idxs
    ]

    # a link to a PROSPERO record by its record number ("PROSPERO record 89581")
    # is the same registration as its CRD number (CRD42018089581) when the paper gives both
    pr_idxs = [j for j, r in enumerate(out_reg) if r == "prospero"]
    if len(pr_idxs) > 1:
        pkeys = _prospero_key([f_id[j] for j in pr_idxs])
        crd_map: dict[tuple[str | None, str | None], int] = {}
        for pos_in_pr, j in enumerate(pr_idxs):
            if f_id[j].startswith("CRD"):
                pk = (out_pid[j], pkeys[pos_in_pr])
                if pk not in crd_map:
                    crd_map[pk] = j
        for pos_in_pr, j in enumerate(pr_idxs):
            if not f_id[j].startswith("CRD"):
                pk = (out_pid[j], pkeys[pos_in_pr])
                if pk in crd_map:
                    to = crd_map[pk]
                    f_id[j] = f_id[to]
                    urls[j] = urls[to]

    # each number once per paper, where it is first found in the text; it is
    # the paper's registration when any of the sentences it is in says so
    is_reg_map: dict[tuple[str | None, str], bool] = {}
    for j in range(len(f_id)):
        k = (out_pid[j], f_id[j])
        if roles[j] == "registration":
            is_reg_map[k] = True
        else:
            is_reg_map.setdefault(k, False)
    roles = [
        "registration" if is_reg_map[(out_pid[j], f_id[j])] else "mentioned"
        for j in range(len(f_id))
    ]

    pid_order: dict[str | None, int] = {}
    for p in w_pid:
        if p not in pid_order:
            pid_order[p] = len(pid_order)

    order = sorted(
        range(len(f_id)),
        key=lambda j: (
            pid_order.get(out_pid[j], len(pid_order)),
            0 if out_src[j] == "text" else 1,
            (1, 0) if out_tid[j] is None else (0, out_tid[j]),
        ),
    )

    seen_keys: set[tuple[str | None, str]] = set()
    kept: list[int] = []
    for j in order:
        k = (out_pid[j], f_id[j])
        if k not in seen_keys:
            seen_keys.add(k)
            kept.append(j)

    return pd.DataFrame(
        {
            "paper_id": pd.Series([out_pid[j] for j in kept], dtype="string"),
            "id": pd.Series([f_id[j] for j in kept], dtype="string"),
            "registry": pd.Series([out_reg[j] for j in kept], dtype="string"),
            "registry_name": pd.Series([out_reg_name[j] for j in kept], dtype="string"),
            "url": pd.Series([urls[j] for j in kept], dtype="string"),
            "read_via": pd.Series([out_read_via[j] for j in kept], dtype="string"),
            "field": pd.Series([out_field[j] for j in kept], dtype="string"),
            "role": pd.Series([roles[j] for j in kept], dtype="string"),
            "source": pd.Series([out_src[j] for j in kept], dtype="string"),
            "text_id": pd.Series([out_tid[j] for j in kept], dtype="Int64"),
            "text": pd.Series([sentence[j] for j in kept], dtype="string"),
        }
    )
