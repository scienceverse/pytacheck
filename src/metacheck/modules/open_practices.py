"""Open Practices Check (port of ``inst/modules/open_practices.R``)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, cast

import pandas as pd

from metacheck._r.base import plural
from metacheck._r.frames import bind_rows
from metacheck._r.regex import grepl, gsub, regexec, strsplit
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty
from metacheck.modules._paper_type import NO_RESEARCH, skipped_type, type_name
from metacheck.papers.model import Paper, PaperList
from metacheck.text.search import text_search

# patterns ----
# R string literals translated to regexes (``"\\bavailab"`` is ``\bavailab``).

# Something is offered on request: the word itself, with up to three words before it ("on
# reasonable written request"); the data are to be had from the authors, also when no request
# is named; or the reader is told whom to ask (``.open_practices_request``)
_REQUEST = (
    r"(on|by)\s+(\w+\s+){0,3}request"
    r"|\brequested from\b"
    r"|\b(available|obtained|obtainable|provided|shared|accessible|accessed)\s+(by|from|through|via)\s+the\s+"
    r"(corresponding\s+|first\s+|lead\s+|senior\s+|study\s+)?(authors?|investigators?|research team)\b"
    r"|\brequests?\s+(to\s+access|for)\b[^.]{0,60}\b(directed|addressed|sent|made|submitted)\s+to\b"
    r"|\b(by|upon)\s+contacting\b"
    r"|\bcontact(ing)?\s+the\s+(corresponding\s+|first\s+|lead\s+|senior\s+)?authors?\b"
)
_AVAILABILITY = (
    r"\bavailab",
    r"\bsupplement",
    r"\barchive",
    # "have been deposited in the Protein Data Bank" (#755)
    r"\bdeposit",
    r"\baccess",
    r"\bshare",
    r"\bonline\b",
    r"\bfound\b",
    r"\bfind\b",
    r"\bdetailed\b",
    r"\bsee\b",
)
_REPO_WORDS = (
    "http",  # url
    "repositor",
    "archive",
    r"\bosf\b",
    "open science framework",
    "researchbox",
    "zenodo",
    "github",
    "figshare",
    "datadryad",
    "kaggle",
    "mendeley",
    "ldbase",
    "ukbiobank",
    "ukdataservice",
    "dataverse",
    "clinicalstudydatarequest",
    "ourworldindata",
    _REQUEST,
)
_DATA_WORDS = ("data",)
# a capital R only (searched separately): ignoring case, the statistic "r(68) = .58" counted
# as code (U107). Of "analy..." only the nouns ("the analysis files"), not the verb: "The
# datasets generated and/or analysed during the current study are available ..." is the sentence
# many publishers give their authors for the data, and says nothing about code (U286). So other
# names of code are words of their own ("the syntax used to analyse the data"); "codes" alone can
# be the codes of interviews
_CODE_WORDS = (
    r"\bcode\b",
    r"\bcodes (?:used|needed|for|to)\b",
    r"\bsyntax\b",
    r"\bdo-?files?\b",
    r"\bnotebooks?\b",
    r"\bsoftware\b",
    r"\bscript",
    r"\banaly(?:sis|ses|tics?)\b",
    r"\bpython\b",
)
# a code that names an entry of a database ("in the Protein Data Bank under accession code
# 9X0E") or of a classification ("ICD-10 code") is no analysis code (U286). "Open access code"
# is, and so is a "diagnostic code" or "procedure code" in the singular
_OTHER_CODE = re.compile(
    r"\b(?:accession|(?<!open[ -])access|entry|PDB|identification|ICD(?:-?[0-9]+)?|diagnosis|"
    r"billing|CPT|postal|zip|QR)\s+codes?\b|\b(?:diagnostic|procedure)\s+codes\b",
    re.IGNORECASE,
)
_NAMES_CODE = re.compile("|".join(_CODE_WORDS), re.IGNORECASE)
_MATERIALS_WORDS = (
    r"\bmaterials?\b",
    r"\bquestionnaires?\b",
    r"\binstruments?\b",
    r"\bfigures?\b",
    r"\bplots?\b",
)
_PREREG_WORDS = ("pre-?regist", "aspredicted")
_FLAGS = ("data", "code", "materials", "prereg")

# A PDF can print the same destination as "doi:10..." or "www..." where
# publisher XML supplies a URL. Require an actual sharing clause so a
# citation, a full-size figure DOI or the survey host alone cannot trigger
# a finding. As with http, this says where, never that a repository is open.
_BARE_ADDRESS = r"\b(doi:\s*10[.][0-9]{4,9}/[a-z0-9]|www[.][a-z0-9-]+[.][a-z])"
_BARE_SHARE = (
    r"\b(data(sets?)?|code|scripts?|software|materials?|questionnaires?|instruments?)\b"
    r"[^.;!?]{0,90}\b(available|accessible|deposited|(can|may) be (accessed|downloaded|obtained|found))\b"
    r"[^.;!?]{0,45}\b(at|from|via|on|through|in)\b[^.;!?]{0,80}" + _BARE_ADDRESS
)
_BARE_PREREG = r"\bpre-?regist(ered|ration)\s+(on|at|via)\s+" + _BARE_ADDRESS

# A web address alone is no repository; a Handle is the lasting address of an item in one
_KNOWN_REPO = "|".join(
    [*(w for w in _REPO_WORDS if w not in (_REQUEST, "http")), "hdl[.]handle[.]net/"]
)

# A numbered data file of an article's supplement, as a sentence names it ("S1 Data", "Source
# data 1", "Data S1")
_DATA_ITEM = (
    r"\b(S[0-9]+[A-Z]? (Data|Dataset)s?"
    r"|(Source|Supplementa(l|ry)|Supporting|Underlying) (Data|Dataset)s? ?S?[0-9]+"
    r"|(Data|Dataset)s? ?S[0-9]+|(Data|Dataset) (File|Set) S?[0-9]+)\b"
)

# The places a sentence can name for data, code or materials, in the order in which they
# decide the answer for a paper (``.open_practices_kinds``)
_KINDS = (
    "repository",
    "supplement_data",
    "third_party",
    "on_request",
    "not_shared",
    "supplement",
    "later",
    "no_data",
)

# the denial must stand directly before the request: "not publicly available, but available
# on request" is an offer
_REQUEST_DENIED = (
    r"\b(not|cannot|can't|can not|unable to|no longer|never)\s+(be\s+)?(made\s+)?"
    r"(publicly\s+|openly\s+)?(available|accessible|provided|shared|share|released|given|obtained)"
    r"\s+(even\s+)?(up)?(" + _REQUEST + ")"
)

# A sentence that denies that data are available or shared
_DENIAL = (
    r"\b(not|cannot|can't|can not|unable|no longer|never|nor)\b[^.;]{0,50}"
    r"\b(availab|accessib|share\b|shared|sharing|provided|deposit|releas|disclos|public)"
    r"|\brestrictions? appl"
    r"|\bno (additional |further |other |more )?(data|datasets?|data sets?) (are|is|will be|were) (made )?(available|shared)\b"
)
# Data of others: the authors got the data from a source, or someone else holds them
_THIRD_PARTY = (
    r"\b(was|were|been|we|authors) (downloaded|retrieved|sourced) from\b"
    r"|\bpublicly available (data|datasets?|data sets?|databases?)\b"
    r"|\bpreviously published (data|datasets?|data sets?)\b"
    r"|\bthird[- ]part(y|ies)\b"
    r"|\b(owned|held|managed|maintained|curated|controlled) by\b|\bproperty of\b"
    r"|\bused under licen[cs]e\b"
    r"|\bdata (owner|custodian|provider|holder|controller)s?\b"
    r"|\brestrictions? appl(y|ies) to the availability\b"
    r"|\bappl(y|ication|ications) (to|through|via)\b"
    r"|\bwith (the )?permission (of|from)\b"
    r"|\bwe used\b[^.]{0,60}\b(data|datasets?|data sets?)\b[^.]{0,60}\bfrom\b"
)
# "available from Statsbomb": from a named party that is not the authors (case kept)
_FROM_PARTY = r"\b[Aa]vailable from (the )?(?!Corresponding|Authors?\b|First|Senior|Lead|Principal|[A-Z][.])[A-Z]"
# In the article itself or its supplement
_IN_ARTICLE = (
    r"\b(within|(included|contained|presented|present|provided|available|found|reported|given|shown|described|are|is)\s+in)"
    r"\s+(this|the|our)\s+(published\s+|present\s+|current\s+|main\s+)?"
    r"(article|paper|manuscript|text)\b"
    r"|\bsupplementa(l|ry)\b|\bsupporting information\b|\bappendi(x|ces)\b|\badditional files?\b"
)
# Promised for later
_LATER = (
    r"\bwill be (made )?(publicly |openly |freely )?(available|deposited|shared|released|uploaded|published)\b"
    r"|\b(up)?on (publication|acceptance)\b|\bafter (publication|acceptance)\b|\bembargo"
)
# No data of the article's own: the sentence says so in as many words ...
_NO_DATA_SAID = (
    r"\bno (new |original |additional |primary |underlying )?(data|datasets?|data sets?)\b[^.]{0,30}"
    r"\b(generated|created|collected|analy[sz]ed|produced|used|associated|reported)\b"
)
# ... or says that sharing data does not apply
_NO_DATA = (
    _NO_DATA_SAID
    + r"|\bnot applicable\b"
    + r"|\bdoes not (report|contain|include) (any )?(new |original )?data\b"
)
# Something else than data is named before the first word of availability in the sentence
_OTHER_FIRST = (
    r"^(?:(?!\b(availab|deposit|found|access|provid|shar|upload|stor|releas|includ|https?:)).)*"
    r"\b(code|codes|scripts?|software|packages?|algorithms?|(?<!supplementary )(?<!supplemental )materials?|"
    r"stimuli|questionnaires?|"
    r"protocols?|documents?|forms?|pre-?regist\w*|analysis plans?)\b"
)
# A reason for not sharing data
_REASON = (
    "consent|ethic|privacy|private|confidential|identif|sensitive|commercial|proprietary|"
    "licen[cs]e|legal|agreement|regulation|GDPR|restrict|protect|anonym"
)

# The 14 roles of the CRediT taxonomy (https://credit.niso.org)
_CREDIT_ROLES = (
    "conceptuali[sz]ation",
    "data curation",
    "formal analysis",
    "funding acquisition",
    "investigation",
    "methodology",
    "project administration",
    "resources",
    "software",
    "supervision",
    "validation",
    "visuali[sz]ation",
    "writing.{1,5}original draft",
    "writing.{1,5}review (and|&) editing",
)

_NO_DATA_REPORT = (
    "We did not detect open sharing of data, which could be because there is no data related "
    "to this article, or the repository is not recognized by our code. If there is data, please "
    "consider sharing it in a repository."
)
_NO_CODE_REPORT = (
    "We did not detect open sharing of code, which could be because there is no code related "
    "to this article, or the repository is not recognized by our code. If there is code, please "
    "consider sharing it in a repository."
)


def _papers(paper: Any) -> list[Paper]:
    return list(paper) if isinstance(paper, PaperList) else [paper]


def _missing(x: Any) -> bool:
    from metacheck._values import is_missing

    return x is None or (not isinstance(x, list | tuple) and is_missing(x))


def _tid(x: Any) -> str:
    """A text id as R's ``paste()`` writes it."""
    if _missing(x):
        return "NA"
    f = float(x)
    return str(int(f)) if f.is_integer() else str(x)


def _table(p: Paper, name: str) -> Any:
    """``p$<name>`` of one paper, without building it from the reader's JSON records (a
    paper whose text or section table is built gets a new Doc for its next search)."""
    from metacheck.core.doc import table_frame

    fast = table_frame(p, name)
    return fast if fast is not None else p.get(name)


def _keys(x: pd.DataFrame) -> list[str]:
    """``paste(x$paper_id, x$text_id)``."""
    tids = x["text_id"].tolist() if "text_id" in x.columns else [None] * len(x)
    return [
        f"{'NA' if _missing(p) else p} {_tid(t)}" for p, t in zip(x["paper_id"], tids, strict=True)
    ]


def _on_request(text: Sequence[Any]) -> list[bool]:
    """Port of ``.open_practices_on_request()``: whether each sentence offers something on
    request, and does not say the opposite ("not available on request", #750)."""
    req = grepl(_REQUEST, list(text), ignore_case=True)
    denied = grepl(_REQUEST_DENIED, list(text), ignore_case=True)
    return [bool(r) and not bool(d) for r, d in zip(req, denied, strict=True)]


def _own_links(paper: Any) -> dict[str, list[str]]:
    """Per paper, the addresses of the article itself: its DOI and publisher-hosted
    supplements (excluding recognised external repositories such as OSF, Zenodo, Figshare,
    Dryad, GitHub)."""
    from metacheck.archives import _is_repo_address
    from metacheck.papers.tables import paper_id

    def _norm(v: Any) -> str:
        s = str(v).strip().lower()
        return str(gsub("^(https?://)?((dx[.])?doi[.]org/)?", "", s))

    out: dict[str, list[str]] = {}
    for pid, p in zip(paper_id(paper), _papers(paper), strict=True):
        art: list[str] = []
        info = p.get("info")
        if isinstance(info, pd.DataFrame) and "doi" in info.columns:
            for v in info["doi"].tolist():
                if _missing(v):
                    continue
                nv = _norm(v)
                if len(nv) > 6:
                    art.append(nv)
        sup_raw: list[str] = []
        sup = p.get("supplement")
        if isinstance(sup, pd.DataFrame):
            for col in ("doi", "url"):
                if col in sup.columns:
                    sup_raw.extend(
                        str(v).strip()
                        for v in sup[col].tolist()
                        if not _missing(v) and str(v).strip()
                    )
        own = list(art)
        if sup_raw:
            is_repo = _is_repo_address(sup_raw)
            for raw, repo in zip(sup_raw, is_repo, strict=True):
                nv = _norm(raw)
                if len(nv) <= 6:
                    continue
                is_art = any(a in nv for a in art)
                if is_art or not repo:
                    own.append(nv)
        out[str(pid)] = list(dict.fromkeys(own))
    return out


_SUPP_NON_DATA_DESC = re.compile(
    r"\b(?:fig(?:ure)?s?|tables?|appendi(?:x|ces)|checklists?|protocols?|questionnaires?|"
    r"prisma?|consort|strobe|code|scripts?)\b",
    re.IGNORECASE,
)


def _supplement_repos(paper: Any) -> dict[str, list[str]]:
    """Port of ``.open_practices_supplement_repos()``: recognised data repository links
    surfaced in ``paper$supplement`` (``url`` or ``doi``), keyed by ``paper_id``."""
    import os

    from metacheck.archives import _is_repo_address
    from metacheck.datacheck.files import data_classify_files
    from metacheck.papers.tables import paper_id

    out: dict[str, list[str]] = {}
    for pid, p in zip(paper_id(paper), _papers(paper), strict=True):
        sup = p.get("supplement")
        if not isinstance(sup, pd.DataFrame) or not len(sup):
            out[str(pid)] = []
            continue
        info = p.get("info")
        art = ""
        if isinstance(info, pd.DataFrame) and "doi" in info.columns and len(info):
            d0 = info["doi"].iloc[0]
            if not _missing(d0):
                art = str(gsub("^(https?://)?((dx[.])?doi[.]org/)?", "", str(d0).strip().lower()))
        has_art = len(art) > 6

        n = len(sup)
        urls = sup["url"].tolist() if "url" in sup.columns else [None] * n
        dois = sup["doi"].tolist() if "doi" in sup.columns else [None] * n
        fnames = sup["file_name"].tolist() if "file_name" in sup.columns else [None] * n
        labels = sup["label"].tolist() if "label" in sup.columns else [None] * n
        captions = sup["caption"].tolist() if "caption" in sup.columns else [None] * n

        url_repo = _is_repo_address(urls)
        doi_repo = _is_repo_address(dois)
        entries: list[str] = []
        seen: set[str] = set()
        for j in range(n):
            addr: str | None = None
            if url_repo[j] and not _missing(urls[j]):
                addr = str(urls[j]).strip()
            elif doi_repo[j] and not _missing(dois[j]):
                d = re.sub(
                    r"^(?:https?://)?(?:(?:dx\.)?doi\.org/)?|^doi:\s*",
                    "",
                    str(dois[j]).strip(),
                    flags=re.IGNORECASE,
                )
                if d:
                    addr = "https://doi.org/" + d
            if not addr:
                continue
            norm = re.sub(r"^(?:https?://)?(?:www\.)?", "", addr, flags=re.IGNORECASE).lower()
            norm = norm.rstrip("/.")
            if has_art and art in norm:
                continue

            fn = "" if _missing(fnames[j]) else str(fnames[j]).strip()
            if fn:
                is_data = data_classify_files([os.path.basename(fn)])[0] == "data"
            else:
                lbl_s = "" if _missing(labels[j]) else str(labels[j]).strip()
                cap_s = "" if _missing(captions[j]) else str(captions[j]).strip()
                desc = f"{lbl_s} {cap_s}".strip()
                is_data = (
                    not desc
                    or bool(re.search(r"\bdata", desc, re.IGNORECASE))
                    or not bool(_SUPP_NON_DATA_DESC.search(desc))
                )
            if not is_data or norm in seen:
                continue
            seen.add(norm)
            lbl = "" if _missing(labels[j]) else str(labels[j]).strip()
            entries.append(f"{lbl} ({addr})" if lbl else addr)
        out[str(pid)] = entries
    return out


def _without_own_links(text: Sequence[Any], ids: Sequence[Any], paper: Any) -> list[Any]:
    """Port of ``.open_practices_without_own_links()``: the sentences without the words that
    hold a link to the article itself (an address with its own DOI, or a listed supplement)."""
    text = list(text)
    if not text:
        return []
    own = _own_links(paper)
    out: list[Any] = []
    for t, pid in zip(text, ids, strict=True):
        o = own.get(str(pid), [])
        if not o or _missing(t):
            out.append(None if _missing(t) else t)
            continue
        words = strsplit(t, "[[:space:]]+")
        kept = [w for w in words if not any(d in w.lower() for d in o)]
        out.append(" ".join(kept))
    return out


def _supplement_data(paper: Any) -> dict[str, bool | None]:
    """Port of ``.open_practices_supplement_data()``: per paper, whether a data file is among
    the supplements the publisher's XML lists (None when none is listed with a file name)."""
    import os

    from metacheck.papers.tables import paper_id

    ids = [str(i) for i in paper_id(paper)]
    out: dict[str, bool | None] = dict.fromkeys(ids)
    try:
        from metacheck.archives.supplements import supplement_files

        files = supplement_files(paper, lookup=False)
    except Exception:  # R: tryCatch(..., error = \(e) NULL)
        return out
    if not isinstance(files, pd.DataFrame) or not len(files) or "file_name" not in files.columns:
        return out
    files = files[[not _missing(f) and str(f) != "" for f in files["file_name"]]]
    if not len(files):
        return out
    from metacheck.datacheck.files import data_classify_files

    kinds = data_classify_files([os.path.basename(str(f)) for f in files["file_name"]])
    fids = [str(p) for p in files["paper_id"]]
    for pid in ids:
        if pid in fids:
            out[pid] = any(k == "data" for k, f in zip(kinds, fids, strict=True) if f == pid)
    return out


def _sentence_kind(
    text: Sequence[Any],
    is_data: Sequence[bool],
    in_repo: Sequence[bool],
    has_link: Sequence[bool],
    own_link: Sequence[bool],
) -> list[str | None]:
    """Port of ``.open_practices_sentence_kind()``: the place each sentence names for data, code
    or materials (one of the kinds, or None)."""
    text = list(text)
    if not text:
        return []

    def has(pattern: str, ignore_case: bool = False) -> list[bool]:
        return [bool(v) for v in grepl(pattern, text, ignore_case=ignore_case, perl=True)]

    request = _on_request(text)
    denial = [d and not r for d, r in zip(has(_DENIAL, True), request, strict=True)]
    third_word = has(_THIRD_PARTY, True)
    from_party = has(_FROM_PARTY)
    third = [
        bool(d) and (t or (f and not bool(r)))
        for d, t, f, r in zip(is_data, third_word, from_party, in_repo, strict=True)
    ]
    out: list[str | None] = [None] * len(text)

    def set_(which: Sequence[bool], kind: str) -> None:
        for i, w in enumerate(which):
            if out[i] is None and w:
                out[i] = kind

    no_data_said = has(_NO_DATA_SAID, True)
    data_item = has(_DATA_ITEM, True)
    in_article = has(_IN_ARTICLE, True)
    later = has(_LATER, True)
    no_data = has(_NO_DATA, True)
    n = range(len(text))
    # first of all a sentence that says no data were produced
    set_([bool(is_data[i]) and no_data_said[i] and not bool(in_repo[i]) for i in n], "no_data")
    set_(third, "third_party")
    set_([bool(in_repo[i]) and (bool(has_link[i]) or not denial[i]) for i in n], "repository")
    set_([bool(is_data[i]) and data_item[i] for i in n], "supplement_data")
    set_(request, "on_request")
    set_([bool(is_data[i]) and denial[i] for i in n], "not_shared")
    set_([bool(own_link[i]) or (bool(is_data[i]) and in_article[i]) for i in n], "supplement")
    set_([bool(is_data[i]) and later[i] for i in n], "later")
    set_([bool(is_data[i]) and no_data[i] for i in n], "no_data")
    return out


def _data_statement(paper: Any, use_bibr: bool = True) -> pd.DataFrame:
    """Port of ``.open_practices_data_statement()``: the sentences of each paper's data
    availability statement (``paper_id``, ``text_id``, None for a declared statement that is not
    in the text, and ``text``)."""
    from metacheck.io.jats_extras import _jats_extra_statement
    from metacheck.papers.tables import paper_id

    rows: list[dict[str, Any]] = []
    for pid, p in zip(paper_id(paper), _papers(paper), strict=True):
        se, tx = _table(p, "section"), _table(p, "text")
        if (
            isinstance(se, pd.DataFrame)
            and isinstance(tx, pd.DataFrame)
            and "section_type" in se.columns
            and "section_id" in tx.columns
        ):
            # also a section under an open-practices heading ("Research Transparency
            # Statement"), which the reader leaves among the sections of the text
            sids = {
                s
                for s, t, h in zip(se["section_id"], se["section_type"], se["header"], strict=True)
                if (isinstance(t, str) and t in ("data_availability", "open_data"))
                or _jats_extra_statement(None if _missing(h) else str(h)) == "open_practices"
            }
            hit = tx[tx["section_id"].isin(sids).fillna(False).to_numpy(dtype=bool)]
            if len(hit):
                rows.extend(
                    {"paper_id": str(pid), "text_id": t, "text": s}
                    for t, s in zip(hit["text_id"], hit["text"], strict=True)
                )
                continue
        info = p.get("info")
        declared_parts: list[str] = []
        if isinstance(info, pd.DataFrame) and len(info):
            for col in ("data_availability", *(["open_practices_statement"] if use_bibr else [])):
                if col in info.columns:
                    val = info[col].iloc[0]
                    if not _missing(val) and str(val).strip():
                        s_val = str(val).strip()
                        if s_val not in declared_parts:
                            declared_parts.append(s_val)
        if not declared_parts:
            continue
        declared = " ".join(declared_parts)
        sentences = [s.strip() for s in strsplit(declared, r"(?<=[.!?])\s+(?=[A-Z])", perl=True)]
        rows.extend({"paper_id": str(pid), "text_id": None, "text": s} for s in sentences if s)
    return pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "text_id": pd.Series([r["text_id"] for r in rows], dtype="Int64"),
            "text": pd.Series([r["text"] for r in rows], dtype="string"),
        }
    )


def _repo_sentences(paper: Any, sentences: pd.DataFrame) -> set[str]:
    """Port of ``.open_practices_repo_sentences()``: the sentences in which a finder of
    ``.repository_links()`` finds a link (not a Handle, not a package on CRAN), as
    "<paper_id> <text_id>"."""
    from metacheck.core.doc import sentence_subset
    from metacheck.core.scope import trusted_scope
    from metacheck.modules._repo_check import _repository_links
    from metacheck.papers.tables import paper_id

    if not len(sentences):
        return set()
    small = []
    sids = sentences["paper_id"].astype(str).tolist()
    stids = sentences["text_id"].tolist()
    for pid, p in zip(paper_id(paper), _papers(paper), strict=True):
        keep = {t for s, t in zip(sids, stids, strict=True) if s == str(pid) and not _missing(t)}
        # each paper with only these sentences (searched through its own Doc), and their links
        q = sentence_subset(p, list(keep)) if keep else None
        if q is None:
            continue
        u = _table(p, "url")
        if isinstance(u, pd.DataFrame) and "text_id" in u.columns:
            q["url"] = u[u["text_id"].isin(keep).fillna(False).to_numpy(dtype=bool)]
        sup = _table(p, "supplement")
        if isinstance(sup, pd.DataFrame) and "text_id" in sup.columns:
            q["supplement"] = sup[sup["text_id"].isin(keep).fillna(False).to_numpy(dtype=bool)]
        small.append(q)
    if not small:
        return set()
    try:
        with trusted_scope():
            found = _repository_links(
                small[0] if len(small) == 1 else PaperList(small), except_=("handle", "cran")
            )
    except Exception:  # R: tryCatch(..., error = \(e) list())
        return set()
    lower = [None if _missing(t) else str(t).lower() for t in sentences["text"]]
    all_keys = _keys(sentences)
    out: list[str] = []
    for links in found.values():
        if not isinstance(links, pd.DataFrame) or not len(links):
            continue
        link_pids: list[str | None] = (
            [None if _missing(v) else str(v) for v in links["paper_id"]]
            if "paper_id" in links.columns
            else [None] * len(links)
        )
        if len(small) == 1:
            link_pids = [str(small[0].paper_id) if v is None else v for v in link_pids]
        tid = links["text_id"].tolist() if "text_id" in links.columns else [None] * len(links)
        out.extend(f"{p} {_tid(t)}" for p, t in zip(link_pids, tid, strict=True) if not _missing(t))
        # a finder lists a link once per paper: the other sentences that hold it are found by
        # the link itself, or its accession number
        for col in ("href", "accession"):
            if col not in links.columns:
                continue
            for k, v in enumerate(links[col].tolist()):
                if _missing(v) or len(str(v)) <= 5:
                    continue
                v = str(v).lower()
                out.extend(
                    key
                    for key, s, low in zip(all_keys, sids, lower, strict=True)
                    if s == link_pids[k] and low is not None and v in low
                )
    return set(out)


def _badges(paper: Any) -> pd.DataFrame:
    """Port of ``.open_practices_badges()``: the open-science badges a publisher's XML declares
    (None for a paper not read from a publisher's XML)."""
    from metacheck.papers.tables import paper_id

    rows = []
    for pid, p in zip(paper_id(paper), _papers(paper), strict=True):
        row: dict[str, Any] = {
            "paper_id": str(pid),
            "badge_data": None,
            "badge_materials": None,
            "badge_prereg": None,
        }
        s = p.get("subject")
        info = p.get("info")
        fmt = (
            info["input_format"].iloc[0]
            if isinstance(info, pd.DataFrame) and "input_format" in info.columns and len(info)
            else None
        )
        if (
            isinstance(s, pd.DataFrame)
            and {"scheme", "term"} <= set(s.columns)
            and not _missing(fmt)
            and fmt in ("jats", "xml")
        ):
            codes = s["code"].tolist() if "code" in s.columns else [""] * len(s)
            b = [
                f"{'NA' if _missing(t) else t} {'NA' if _missing(c) else c}".lower()
                for t, c, sc in zip(s["term"], codes, s["scheme"], strict=True)
                if isinstance(sc, str) and sc == "open-science-badge"
            ]
            row["badge_data"] = any("data" in x for x in b)
            row["badge_materials"] = any("material" in x for x in b)
            row["badge_prereg"] = any("prereg" in x for x in b)
        rows.append(row)
    return pd.DataFrame(rows)


def _article_license(p: Paper) -> dict[str, Any]:
    """Port of ``.article_license()``: the licence an article declares (``url``, ``name``,
    ``open``), else that of the record bibr matched to this very article (the same DOI)."""
    from metacheck.papers.tables import _own_info_matches

    info = p.get("info")
    own: list[dict[Any, Any]] = (
        [info.iloc[0].to_dict()] if isinstance(info, pd.DataFrame) and len(info) else []
    )
    records: list[dict[Any, Any]] = [*own, *_own_info_matches(p)]
    url = spdx = None
    for record in records:
        url, spdx = (
            v if isinstance(v, str) and v.strip() else None
            for v in (record.get("license_url"), record.get("license_spdx"))
        )
        if url or spdx:
            break
    if _missing(url) or not str(url):
        if not _missing(spdx) and str(spdx).strip():
            s = str(spdx).strip()
            up = s.upper()
            is_open = up.startswith(("CC-BY", "CC0")) or up in ("PDDL", "ODC-BY", "CC-PDM-1.0")
            return {"url": None, "name": s, "open": is_open}
        return {"url": None, "name": None, "open": None}
    url = str(url)
    cc = regexec(
        r"creativecommons\.org/(licenses|publicdomain)/([a-z-]+)(/([0-9.]+))?", url.lower()
    )
    if not cc:
        if not _missing(spdx) and str(spdx).strip():
            s = str(spdx).strip()
            up = s.upper()
            is_open = up.startswith(("CC-BY", "CC0")) or up in ("PDDL", "ODC-BY", "CC-PDM-1.0")
            return {"url": url, "name": s, "open": is_open}
        return {"url": url, "name": None, "open": False}
    if cc[1] == "publicdomain":
        kind = "CC0" if cc[2] == "zero" else "Public Domain Mark"
    else:
        kind = f"CC {cc[2].upper()}"
    return {"url": url, "name": f"{kind} {cc[4] or ''}".strip(), "open": True}


def _contributions_declared(p: Paper) -> dict[str, bool]:
    """Port of ``.contributions_declared()``: whether an article declares its authors'
    contributions (``meta``, ``text``) and in the CRediT taxonomy (``credit``)."""
    from metacheck.io.jats import _statement_heading

    au = p.get("author")
    meta = isinstance(au, pd.DataFrame) and (
        (
            "credit_roles" in au.columns
            and any(isinstance(r, list | tuple) and len(r) > 0 for r in au["credit_roles"])
        )
        or (
            "role" in au.columns
            and any(
                (isinstance(r, list | tuple) and len(r) > 0)
                or (isinstance(r, str) and bool(r.strip()))
                for r in au["role"]
            )
        )
    )
    text = credit_text = False
    se, tx = _table(p, "section"), _table(p, "text")
    if (
        isinstance(se, pd.DataFrame)
        and len(se)
        and isinstance(tx, pd.DataFrame)
        and "section_id" in tx.columns
    ):
        types = se["section_type"].tolist() if "section_type" in se.columns else [None] * len(se)
        is_con = [
            (isinstance(t, str) and t == "author_contributions")
            or _statement_heading(None if _missing(h) else str(h)) == "contribution"
            for t, h in zip(types, se["header"], strict=True)
        ]
        if any(is_con):
            text = True
            sids = [s for s, c in zip(se["section_id"], is_con, strict=True) if c]
            words = " ".join(
                str(t)
                for t in tx.loc[tx["section_id"].isin(sids).fillna(False), "text"]
                if not _missing(t)
            ).lower()
            credit_text = sum(bool(grepl(r, words, perl=True)) for r in _CREDIT_ROLES) >= 2
    return {"meta": meta, "text": text, "credit": meta or credit_text}


def _source_of(text: bool, meta: bool | None) -> str | None:
    if text and meta is True:
        return "both"
    if meta is True:
        return "metadata"
    return "text" if text else None


def _indicators(paper: Any) -> pd.DataFrame:
    """Port of ``.open_practices_indicators()``: the article's licence and declared author
    contributions, one row per paper."""
    from metacheck.papers.tables import paper_id

    rows = []
    for pid, p in zip(paper_id(paper), _papers(paper), strict=True):
        lic = _article_license(p)
        con = _contributions_declared(p)
        rows.append(
            {
                "paper_id": str(pid),
                "license": lic["name"],
                "license_url": lic["url"],
                "license_open": lic["open"],
                "contributions": con["meta"] or con["text"],
                "contributions_credit": con["credit"],
                "contributions_source": _source_of(con["text"], con["meta"]),
            }
        )
    return pd.DataFrame(rows)


def _names_code(text: Any) -> bool:
    """Whether a sentence is about analysis code, once the codes of databases are left out."""
    from metacheck._values import is_missing

    if is_missing(text):
        return False
    rest = _OTHER_CODE.sub(" ", str(text))
    return bool(_NAMES_CODE.search(rest) or re.search(r"\bR\b", rest))


def _code_rows(frame: Any) -> Any:
    """``bind_rows(text_search(paper, code_words), text_search(paper, "\\bR\\b", ignore.case =
    FALSE)) |> distinct()``, without the sentences whose only code is an accession code."""
    worded = text_search(frame, list(_CODE_WORDS))
    capital_r = text_search(frame, r"\bR\b", ignore_case=False)
    rows = _distinct(bind_rows([worded, capital_r]))
    if not len(rows) or "text" not in rows.columns:
        return rows
    keep = [_names_code(t) for t in rows["text"].tolist()]
    return rows if all(keep) else rows.loc[keep].reset_index(drop=True)


def _chain(frame: Any, *steps: tuple[str | Sequence[str], bool]) -> pd.DataFrame:
    """Successive ``text_search(pattern, exclude = ...)`` calls."""
    out: pd.DataFrame = frame
    for pattern, exclude in steps:
        out = text_search(
            out, list(pattern) if not isinstance(pattern, str) else pattern, exclude=exclude
        )
    return out


def _key_value(v: Any) -> Any:
    if isinstance(v, list | tuple):  # a list column (an older bibr export's _bbox_2d)
        return tuple(_key_value(x) for x in v)
    return None if v is None or v is pd.NA or v != v else v


def _key(values: Sequence[Any]) -> tuple[Any, ...]:
    """A join key in which every missing value equals every other (dplyr's ``na_matches``)
    and a list is its elements (dplyr joins on list columns)."""
    return tuple(_key_value(v) for v in values)


def _distinct(df: pd.DataFrame) -> pd.DataFrame:
    """``dplyr::distinct()`` (missing values equal, list cells by their elements)."""
    seen: set[tuple[Any, ...]] = set()
    keep = []
    cols = [df[c].tolist() for c in df.columns]
    for row in zip(*cols, strict=True):
        k = _key(row)
        keep.append(k not in seen)
        seen.add(k)
    return df.loc[keep].reset_index(drop=True)


def _full_join(
    parts: Sequence[pd.DataFrame], by: list[str]
) -> tuple[pd.DataFrame, list[list[bool]]]:
    """Chained ``dplyr::full_join(..., by = by)`` of tables with unique keys: the first
    table's rows, then each later table's unmatched rows in order. Returns the joined key
    columns and, per table, whether each joined row was in it."""
    index: dict[tuple[Any, ...], int] = {}
    picks: list[tuple[int, int]] = []
    for k, part in enumerate(parts):
        cols = [part[c].tolist() for c in by]
        for i, key in enumerate(zip(*cols, strict=True)):
            norm = _key(key)
            if norm not in index:
                index[norm] = len(picks)
                picks.append((k, i))
    flags = [[False] * len(picks) for _ in parts]
    for k, part in enumerate(parts):
        cols = [part[c].tolist() for c in by]
        for key in zip(*cols, strict=True):
            flags[k][index[_key(key)]] = True
    offsets = [0]
    for part in parts[:-1]:
        offsets.append(offsets[-1] + len(part))
    combined = bind_rows([p.loc[:, by] for p in parts])
    rows = [offsets[k] + i for k, i in picks]
    return combined.iloc[rows].reset_index(drop=True), flags


def _arrange(table: pd.DataFrame, paper_ids: list[str]) -> pd.DataFrame:
    """``paper_id`` as ``factor(paper_id, paper_ids)``, then ``arrange(paper_id, text_id)``."""
    seen = {pid: i for i, pid in enumerate(paper_ids)}
    pids: list[Any] = (
        table["paper_id"].tolist() if "paper_id" in table.columns else [None] * len(table)
    )
    codes = [None if _missing(p) else seen.get(p) for p in pids]
    keys = pd.DataFrame(
        {
            "paper_id": pd.Series(codes, dtype="Int64"),
            "text_id": pd.array(table["text_id"].tolist(), dtype="Float64")
            if "text_id" in table.columns
            else pd.array([None] * len(table), dtype="Float64"),
        }
    )
    order = keys.sort_values(
        ["paper_id", "text_id"], kind="stable", na_position="last"
    ).index.to_numpy()
    out = table.iloc[order].reset_index(drop=True)
    labels = [None if c is None else paper_ids[c] for c in codes]
    out["paper_id"] = pd.Series([labels[i] for i in order], dtype="string")
    return out


def _best(x: Sequence[Any]) -> str | None:
    """The answer for a paper, in the order of the kinds (a request before the supplement)."""
    found = [_KINDS.index(v) for v in x if not _missing(v) and v in _KINDS]
    return _KINDS[min(found)] if found else None


@module(
    title="Open Practices Check",
    description=(
        "This module searches for open data, code, materials, and registration statements."
    ),
    details="""
        It is much faster than the previous ODDPub version of this module, and has a lower false negative rate, but also a higher false positive rate.

        For a paper read from a publisher's XML, the summary table also gives the open-science badges the journal awarded (`badge_data`, `badge_materials`, `badge_prereg`); they are NA for a paper read from a PDF.

        The summary table also says under which licence the article is published (`license`, `license_open`), and whether the authors' contributions are declared, and in the CRediT taxonomy (`contributions`, `contributions_credit`; from what the article declares, from its text, or from both: `contributions_source`). Whether the peer review is public is the peer_review module's.

        A link to the article itself (an address that holds the article's own DOI, or one the publisher's XML lists as a supplement) is not a repository; a repository is found by its words, or by a link that the finders of repo_check recognise. Each sentence in the table has a `sharing` category: "repository", "supplement_data" (it names a numbered data file of the supplement, such as "S1 Data"), "on_request" or "supplement". Data count as shared in a repository or as a data file of the supplement. The summary table gives the answer per paper (`data_sharing`, `code_sharing`, `materials_sharing`) and whether a data file is among the supplements the publisher's XML lists (`supplement_data_file`). A paper whose data are available only on request is red.

        The data availability statement of the article (the sentences of a section of that type, or the statement the publisher's XML declares) is sorted into one kind, `data_statement_kind`: "repository", "supplement_data", "third_party" (the data come from, or are held by, someone else), "on_request", "not_shared", "supplement" (in the article or its supplement), "later", "no_data" (the article has no data of its own), "other" (none of these) or "none" (no statement). `data_statement` holds its text, and `data_statement_reason` says whether a statement of kind "not_shared" or "third_party" gives a reason. When an article has a statement, the statement alone decides whether the data are only on request (`data_on_request`). A statement that the data are not shared, and an article without a statement, do not change the colour.
    """,
    keywords=["general"],
    author=["Lisa DeBruine <lisa.debruine@glasgow.ac.uk>"],
    params={
        "paper": "a paper object or paperlist object",
        "use_bibr": "whether a paper that bibr confidently classifies as a commentary, correction "
        "or retraction is one that reports no research of its own, and whether the "
        "`info$open_practices_statement` that bibr declares counts as a statement",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default "
        "copies the global setting `llm_use()`. This check calls no model itself, so the value "
        "has no effect yet",
    },
)
def open_practices(
    paper: Any,
    use_bibr: bool = True,
    llm: bool | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """Port of ``inst/modules/open_practices.R::open_practices()``.

    Searches *paper* (a paper or paper list) for sentences about open data, code, materials
    and preregistration that name a place, sorts each into a ``sharing`` kind, and sorts the
    article's data availability statement into a kind; adds the badges, licence and author
    contributions the article declares. D85: a commentary, correction or retraction (bibr's
    paper type) that shares neither data nor code is "na".
    """
    from metacheck.papers.tables import _paper_notice, paper_id

    # nothing to check in an empty paper or list: "na", not red or green
    if paper_is_empty(paper):
        return empty_input_result(paper)

    paper_ids = list(dict.fromkeys(str(i) for i in paper_id(paper)))
    # sentences that say data, code or materials are available ...
    avail = (_AVAILABILITY, False)
    data = _chain(paper, (_DATA_WORDS, False), avail)
    code = _chain(_code_rows(paper), avail)
    materials = _chain(paper, (_MATERIALS_WORDS, False), avail)

    # ... and where: a repository word, a link one of the repository finders recognises, or a
    # numbered data file of the supplement. The finders run on these sentences only, and on
    # the sentences of the data availability statement (#750)
    statement = _data_statement(paper, use_bibr)
    in_text = statement[statement["text_id"].notna().to_numpy(dtype=bool)]
    candidates = _distinct(
        bind_rows([data, code, materials, in_text.loc[:, ["paper_id", "text_id", "text"]]])
    )
    linked = _repo_sentences(paper, candidates)

    def with_place(x: pd.DataFrame, items: bool = False) -> pd.DataFrame:
        texts = x["text"].tolist() if "text" in x.columns else [None] * len(x)
        named = grepl(_DATA_ITEM, texts, ignore_case=True) if items else [False] * len(x)
        bare = grepl(_BARE_SHARE, texts, ignore_case=True, perl=True)
        keep = [
            k in linked or bool(n) or bool(b) for k, n, b in zip(_keys(x), named, bare, strict=True)
        ]
        return _distinct(bind_rows([text_search(x, list(_REPO_WORDS)), x.loc[keep]]))

    data = with_place(data, items=True)
    code = with_place(code)
    materials = with_place(materials)
    prereg = _chain(
        paper,
        (_PREREG_WORDS, False),
        ("non-?pre-?regist", True),
        (r"not\s+pre-?regist", True),
        ((*_REPO_WORDS, _BARE_PREREG), False),
    )

    # table ----
    by = list(code.columns)
    table, flags = _full_join([data, code, materials, prereg], by)
    for flag, values in zip(_FLAGS, flags, strict=True):
        table[flag] = pd.Series(values, dtype="boolean")
    # R: a text table without a `text` column fails (U79): its searches drop the column, so
    # the summary cannot be made
    if "text" not in table.columns:
        raise ValueError("open_practices needs a text table with a `text` column.")
    # flag on_request: not a sentence that says the opposite (#750)
    table["on_request"] = pd.Series(_on_request(table["text"].tolist()), dtype="boolean")
    # re-order by paper_id (same as paper) and text_id (inc)
    table = _arrange(table, paper_ids)

    # summary_table ----
    texts = table["text"].tolist()
    tpids = table["paper_id"].tolist()
    keys = _keys(table)
    # a link that leads to the article itself, and a web address alone, are no repository
    without_own = _without_own_links(texts, tpids, paper)
    in_repo = [
        bool(g) or k in linked
        for g, k in zip(grepl(_KNOWN_REPO, without_own, ignore_case=True), keys, strict=True)
    ]

    def sentence_kind(x: pd.DataFrame, is_data: Sequence[bool]) -> list[str | None]:
        xt = x["text"].tolist()
        without = _without_own_links(xt, x["paper_id"].tolist(), paper)
        by_finder = [
            not _missing(t) and k in linked
            for t, k in zip(x["text_id"].tolist(), _keys(x), strict=True)
        ]
        repo = grepl(_KNOWN_REPO, without, ignore_case=True)
        link = grepl("https?://|www[.]", without, ignore_case=True)
        return _sentence_kind(
            xt,
            is_data,
            in_repo=[f or bool(r) for f, r in zip(by_finder, repo, strict=True)],
            has_link=[f or bool(r) for f, r in zip(by_finder, link, strict=True)],
            own_link=[not _missing(t) and w != t for t, w in zip(xt, without, strict=True)],
        )

    fl = {f: [bool(v) for v in table[f].tolist()] for f in (*_FLAGS, "on_request")}
    sharing = sentence_kind(table, fl["data"])
    n = len(table)
    for i in range(n):
        if fl["prereg"][i] and not (fl["data"][i] or fl["code"][i] or fl["materials"][i]):
            sharing[i] = None
    table["sharing"] = pd.Series(sharing, dtype="string")
    # data of others, which the authors used, are not the authors' shared data
    in_repo = [
        in_repo[i]
        and not (
            fl["data"][i]
            and sharing[i] == "third_party"
            and not (fl["code"][i] or fl["materials"][i])
        )
        for i in range(n)
    ]

    rows: list[dict[str, Any]] = []
    for pid in paper_ids:
        idx = [i for i in range(n) if tpids[i] == pid]

        def stmts(flag: str, idx: list[int] = idx) -> list[str] | None:
            found = list(dict.fromkeys(texts[i] for i in idx if fl[flag][i]))
            return found or None  # R: character(0) -> NA_character_

        rows.append(
            {
                "paper_id": pid,
                "data_open": any(
                    fl["data"][i] and sharing[i] in ("repository", "supplement_data") for i in idx
                ),
                "code_open": any(fl["code"][i] and in_repo[i] for i in idx),
                "materials_open": any(fl["materials"][i] and in_repo[i] for i in idx),
                "prereg_open": any(fl["prereg"][i] for i in idx),
                "on_request": any(fl["on_request"][i] for i in idx),
                "data_sharing": _best([sharing[i] for i in idx if fl["data"][i]]),
                "code_sharing": _best([sharing[i] for i in idx if fl["code"][i]]),
                "materials_sharing": _best([sharing[i] for i in idx if fl["materials"][i]]),
                "data_statements": stmts("data"),
                "code_statements": stmts("code"),
                "materials_statements": stmts("materials"),
                "prereg_statements": stmts("prereg"),
            }
        )

    # whether a data file is among the supplements the publisher's XML lists: a paper that
    # points to its supplement has shared data when the supplement holds a data file
    sup = _supplement_data(paper)
    for r in rows:
        r["supplement_data_file"] = sup.get(r["paper_id"])
        if r["data_sharing"] == "supplement" and r["supplement_data_file"] is True:
            r["data_sharing"] = "supplement_data"
            r["data_open"] = True

    # the data availability statement (#750), sorted into one kind
    st_kind = sentence_kind(statement, [True] * len(statement))
    st_texts = statement["text"].tolist()
    other_first = grepl(_OTHER_FIRST, st_texts, ignore_case=True, perl=True)
    with_data = grepl(r"\bdata", st_texts, ignore_case=True)
    st_kind = [
        None if bool(o) and not bool(d) else k
        for k, o, d in zip(st_kind, other_first, with_data, strict=True)
    ]
    st_pids = statement["paper_id"].tolist()
    for r in rows:
        r["data_statement"] = None
        r["data_statement_kind"] = "none"
        r["data_statement_reason"] = None
        mine = [i for i, p in enumerate(st_pids) if p == r["paper_id"]]
        if not mine:
            continue
        r["data_statement"] = " ".join(str(st_texts[i]) for i in mine)
        kind = _best([st_kind[i] for i in mine])
        if kind == "supplement" and r["supplement_data_file"] is True:
            kind = "supplement_data"
        r["data_statement_kind"] = "other" if kind is None else kind
        # whether a statement that does not share the data says why
        if kind in ("not_shared", "third_party"):
            r["data_statement_reason"] = any(
                grepl(_REASON, [st_texts[i] for i in mine], ignore_case=True)
            )
    supp_repos = _supplement_repos(paper)
    for r in rows:
        # a repository the statement names counts as shared data
        if r["data_statement_kind"] in ("repository", "supplement_data"):
            r["data_open"] = True
        # a recognised data repository link surfaced in paper$supplement
        # (e.g. bibr v13 supplement[].url pointing to OSF/Zenodo/Figshare/Dryad)
        if (
            not r["data_open"]
            and supp_repos.get(r["paper_id"])
            and r["data_statement_kind"] in ("none", "other", "supplement")
            and not (
                r["data_statement_kind"] == "none"
                and r["data_sharing"]
                in ("on_request", "not_shared", "third_party", "no_data", "later")
            )
        ):
            r["data_open"] = True
            if r["data_sharing"] is None or r["data_sharing"] == "supplement":
                r["data_sharing"] = "repository"
        # the statement, when there is one, decides whether the data are only on request
        r["data_on_request"] = (
            r["data_statement_kind"] == "on_request"
            if r["data_statement_kind"] != "none"
            else r["data_sharing"] == "on_request"
        )

    # the badges the publisher awarded: what the publisher declares wins over a search that
    # found nothing
    badges = {b["paper_id"]: b for b in _badges(paper).to_dict("records")}
    for r in rows:
        b = badges.get(r["paper_id"], {})
        for col in ("badge_data", "badge_materials", "badge_prereg"):
            v = b.get(col)
            r[col] = None if _missing(v) else bool(v)
    for r in rows:
        r["data_source"] = _source_of(r["data_open"], r["badge_data"])
        r["materials_source"] = _source_of(r["materials_open"], r["badge_materials"])
        r["prereg_source"] = _source_of(r["prereg_open"], r["badge_prereg"])
        r["data_open"] = r["data_open"] or r["badge_data"] is True
        # a badge without a sentence: the journal checked that the data are shared
        if r["data_source"] == "metadata":
            r["data_sharing"] = "repository"
        if r["materials_source"] == "metadata":
            r["materials_sharing"] = "repository"
        r["materials_open"] = r["materials_open"] or r["badge_materials"] is True
        r["prereg_open"] = r["prereg_open"] or r["badge_prereg"] is True

    # the article's licence, author contributions
    # (its columns are named by strings)
    ind = {x["paper_id"]: cast("dict[str, Any]", x) for x in _indicators(paper).to_dict("records")}
    for r in rows:
        for col, v in ind.get(r["paper_id"], {}).items():
            if col != "paper_id":
                r[col] = None if _missing(v) else v

    # a notice about another article reports no study (see .paper_notice())
    notice = _paper_notice(paper)
    for r in rows:
        r["notice"] = notice.get(r["paper_id"])
    notice_neither = [
        r["notice"] is not None and not r["data_open"] and not r["code_open"] for r in rows
    ]

    types: dict[str, Any] = {
        "paper_id": "string",
        "data_open": "boolean",
        "code_open": "boolean",
        "materials_open": "boolean",
        "prereg_open": "boolean",
        "on_request": "boolean",
        "data_sharing": "string",
        "code_sharing": "string",
        "materials_sharing": "string",
        "data_statements": object,
        "code_statements": object,
        "materials_statements": object,
        "prereg_statements": object,
        "supplement_data_file": "boolean",
        "data_statement": "string",
        "data_statement_kind": "string",
        "data_statement_reason": "boolean",
        "data_on_request": "boolean",
        "badge_data": "boolean",
        "badge_materials": "boolean",
        "badge_prereg": "boolean",
        "data_source": "string",
        "materials_source": "string",
        "prereg_source": "string",
        "license": "string",
        "license_url": "string",
        "license_open": "boolean",
        "contributions": "boolean",
        "contributions_credit": "boolean",
        "contributions_source": "string",
        "notice": "string",
    }
    summary_table = pd.DataFrame(
        {c: pd.Series([r.get(c) for r in rows], dtype=t) for c, t in types.items()}
    )

    # D85: a commentary, correction or retraction bibr classifies (and that no declared
    # article type already makes a notice) reports no research of its own
    skipped = {
        str(pid): kind
        for pid, p in zip(paper_ids, _papers(paper), strict=False)
        if use_bibr
        and isinstance(p, Paper)
        and notice.get(str(pid)) is None
        and (kind := skipped_type(p, NO_RESEARCH)) is not None
    }

    # traffic_light / summary_text ----
    single = len(rows) == 1
    if len(rows) > 1:
        tl = "info"
        both = sum(r["data_open"] and r["code_open"] for r in rows)
        only_data = sum(r["data_open"] and not r["code_open"] for r in rows)
        only_code = sum(not r["data_open"] and r["code_open"] for r in rows)
        neither = sum(
            not r["data_open"] and not r["code_open"] and not nn
            for r, nn in zip(rows, notice_neither, strict=True)
        )
        # "1 paper shared" (metacheck: "1 papers", U82)
        summary_text = (
            f"{both:d} paper{plural(both)} shared both data and code, {only_data:d} only data, "
            f"{only_code:d} only code, and {neither:d} neither."
        )
        if all(notice_neither):
            tl = "na"
            summary_text = (
                "Neither shared data nor code detected; all "
                f"{len(rows)} papers are notices about another article, where none is expected."
            )
        elif any(notice_neither):
            k = sum(notice_neither)
            summary_text += (
                f" Not counted: {k} notice{plural(k)} about another article (a correction, a "
                "retraction) that shared neither, where none is expected."
            )
        # D85: papers that report no research of their own
        not_research = sum(pid in skipped for pid in paper_ids)
        if not_research and tl != "na":
            summary_text = summary_text[:-1] + (
                f"; {not_research:d} paper{plural(not_research)} "
                f"{'is' if not_research == 1 else 'are'} not research (a commentary, "
                "correction or retraction)."
            )
    elif not rows:
        summary_text = "Neither shared data nor code detected."
        tl = "yellow"
    else:
        r0 = rows[0]
        if r0["data_open"] and r0["code_open"]:
            summary_text, tl = "Shared data and code detected.", "green"
        elif r0["data_open"]:
            summary_text, tl = "Shared data detected.", "yellow"
        elif r0["code_open"]:
            summary_text, tl = "Shared code detected.", "yellow"
        else:
            # yellow, not red, until a validation shows people agree with most of its red
            # findings: red for 70 of 149 Meta-Psychology papers (#695, point 2)
            summary_text, tl = "Neither shared data nor code detected.", "yellow"
        if r0["data_on_request"] and not r0["data_open"]:
            # red: the data are in no repository, only promised on request
            summary_text = str(gsub(r"\.$", "; data is available only on request.", summary_text))
            tl = "red"
        elif r0["on_request"]:
            summary_text = str(gsub(r"\.$", "; some sharing is only on request.", summary_text))
            tl = "yellow"

    # report ----
    report: Any = None
    if single:
        r0 = rows[0]
        data_flag, code_flag, req_flag = fl["data"], fl["code"], fl["on_request"]
        if not r0["data_open"]:
            data_report: list[str] = [_NO_DATA_REPORT]
            # a sentence whose only link leads to the article itself (#751)
            in_supplement = list(
                dict.fromkeys(
                    texts[i] for i in range(n) if data_flag[i] and sharing[i] == "supplement"
                )
            )
            if in_supplement:
                files = r0["supplement_data_file"]
                holds = (
                    ""
                    if files is None
                    else ", which holds a data file"
                    if files
                    else ", which holds no data file"
                )
                data_report.append(
                    f"The article points to its own supplement{holds}:\n\n> "
                    + "\n\n> ".join(in_supplement)
                )
        elif r0["data_source"] == "metadata":
            data_report = [
                "Data was openly shared for this article, according to the Open Data badge the "
                "journal awarded; we did not find a sentence that says where."
            ]
        else:

            def _said(ks: Sequence[str]) -> list[str]:
                return list(
                    dict.fromkeys(
                        re.sub(r"\s+", " ", str(t)).strip()
                        for k, t in zip(st_kind, st_texts, strict=True)
                        if k in ks and not _missing(t) and str(t).strip()
                    )
                )

            cands = [
                [texts[i] for i in range(n) if data_flag[i] and sharing[i] in _KINDS[:2]],
                _said(_KINDS[:2]),
                [texts[i] for i in range(n) if data_flag[i] and sharing[i] == "supplement"],
                _said(("supplement",)),
                supp_repos.get(r0["paper_id"], []),
            ]
            picked = next((c for c in cands if c), [""])
            shared = list(dict.fromkeys(picked))
            data_report = [
                "Data was openly shared for this article, based on the following text:\n\n> "
                + "\n\n> ".join(shared)
            ]
        if not r0["code_open"]:
            code_report = _NO_CODE_REPORT
        else:
            code_report = (
                "Code was openly shared for this article, based on the following text:\n\n> "
                + "\n\n> ".join(texts[i] for i in range(n) if code_flag[i] and in_repo[i])
            )
        report = [*data_report, code_report]
        if r0["on_request"]:
            lead = (
                "Data available upon request is too often not available after some years have "
                "passed. Upload the data to a repository, under restriction if need be, so that "
                "files are stored and in principle accessible in the future."
                if r0["data_on_request"] and not r0["data_open"]
                else "Some materials are shared on request, which is not an acceptable method of "
                "sharing."
            )
            # each sentence once, in one paragraph (U107)
            asked = list(dict.fromkeys(texts[i] for i in range(n) if req_flag[i]))
            quoted = "\n\n> ".join(gsub("\n\n", "\n\n> ", asked))
            report.append(f"{lead} This is based on the following text:\n\n> {quoted}")

        # what the data availability statement says, when it is not a repository, a data file
        # of the supplement or a request (those are reported above)
        quoted = f"\n\n> {r0['data_statement']}"
        kind = r0["data_statement_kind"]
        said = {
            "not_shared": "The data availability statement says that the data are not shared, "
            + (
                "and gives a reason"
                if r0["data_statement_reason"] is True
                else "without giving a reason"
            )
            + ":",
            "third_party": "The data availability statement says that the data come from, or "
            "are held by, someone else:",
            "supplement": "The data availability statement says that the data are in the "
            "article or its supplement:",
            "later": "The data availability statement says that the data will be shared later, "
            "without a link:",
            "no_data": "The data availability statement says that there are no data to share:",
            "other": "The article has a data availability statement that we could not sort into "
            "a kind:",
        }.get(kind)
        if said is not None:
            report.append(said + quoted)

        got = [
            name
            for name, v in (
                ("Open Data", r0["badge_data"]),
                ("Open Materials", r0["badge_materials"]),
                ("Preregistered", r0["badge_prereg"]),
            )
            if v is True
        ]
        if got:
            report.append(
                f"The journal awarded this article the open-science badge{plural(len(got))} "
                f"{', '.join(got)}."
            )
        if r0["license_open"] is True:
            report.append(
                f"The article is published under an open licence: {r0['license'] or 'NA'} "
                f"({r0['license_url'] or 'NA'})."
            )
        if r0["contributions"] is True:
            credit = (
                ", in the roles of the CRediT taxonomy"
                if r0["contributions_credit"] is True
                else ""
            )
            report.append(f"The article declares what each author contributed{credit}.")

        # a single notice without shared data or code
        if notice_neither[0]:
            tl = "na"
            summary_text = (
                f"Neither shared data nor code detected; this is {r0['notice']}, where none is "
                "expected."
            )
            report = summary_text
        # D85: a commentary, correction or retraction reports no research of its own, so
        # missing data and code are not flagged
        elif paper_ids[0] in skipped and not (r0["data_open"] or r0["code_open"]):
            tl = "na"
            summary_text = (
                f"bibr classifies the paper as {type_name(skipped[paper_ids[0]])}, which reports "
                "no research of its own, so no shared data or code are expected."
            )
            report = None  # module_run() reports the summary text

    # return a list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {"data_open": False, "code_open": False},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
