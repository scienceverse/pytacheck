"""Preregistration Check (port of ``inst/modules/prereg_check.R``)."""

from __future__ import annotations

import warnings
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

import numpy as np
import pandas as pd

from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.module import module
from metacheck.report import collapse_section, format_ref, link, scroll_table

# R: format_ref(vandenAkker2024) / format_ref(Lakens2024), rendered by R's bibentry html style.
_VAN_DEN_AKKER_2024 = (
    "van den Akker O, Bakker M, van Assen M, Pennington C, Verweij L, Elsherif M, Claesen A, "
    "Gaillard S, Yeung S, Frankenberger J, Krautter K, Cockcroft J, Kreuer K, Evans T, "
    "Heppel F, Schoch S, Korbmacher M, Yamada Y, Albayrak-Aydemir N, Wicherts J (2024). "
    "&ldquo;The potential of preregistration in psychology: Assessing preregistration "
    "producibility and preregistration-study consistency.&rdquo; "
    "<em>Psychological Methods</em>. "
    '<a href="https://doi.org/10.1037/met0000687">doi:10.1037/met0000687</a>.'
)
_LAKENS_2024 = (
    "Lakens, Daniël (2024). &ldquo;When and How to Deviate From a Preregistration.&rdquo; "
    "<em>Collabra: Psychology</em>, <b>10</b>(1), 117094. "
    '<a href="https://doi.org/10.1525/collabra.117094">doi:10.1525/collabra.117094</a>.'
)

#: at most this many OSF requests in flight at once (R makes them one by one)
_MAX_WORKERS = 8

_REG_API = "https://api.osf.io/v2/registrations/%s"


def _parallel_map(fn: Callable[[Any], Any], items: Sequence[Any]) -> list[Any]:
    """``lapply(items, fn)`` with the calls made concurrently (results in order)."""
    items = list(items)
    if len(items) <= 1:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(items))) as pool:
        futures = [pool.submit(copy_context().run, fn, x) for x in items]
        return [f.result() for f in futures]


def _unique(values: Iterable[Any]) -> list[Any]:
    """``unique()``: first appearance order, ``NA`` kept once."""
    return list(dict.fromkeys(values))


def _no_prereg_summary(paper: Any) -> pd.DataFrame:
    """``.per_paper_table(paper, preregistration = 0)``."""
    from metacheck.modules._empty import per_paper_table

    out = per_paper_table(paper)
    out["preregistration"] = pd.Series([0.0] * len(out), dtype="float64")
    return out


def _link_key(hrefs: Sequence[Any]) -> list[str | None]:
    """Joins a registration to its papers: the OSF id, or the AsPredicted address.

    The address without scheme, ``www.`` and case: http://, upper-case, view_only and
    path links matched no paper (every paper counting 0), and a link given twice in a
    paper counted its registration twice (U110).
    """
    import re

    from metacheck.archives.osf import osf_check_id

    hrefs = list(hrefs)
    with warnings.catch_warnings():  # suppressWarnings()
        warnings.simplefilter("ignore")
        ids = osf_check_id(hrefs) if hrefs else []
    keys: list[str | None] = []
    for href, osf_id in zip(hrefs, ids, strict=True):
        if osf_id is not None:
            keys.append("osf:" + re.sub(r"[?#/].*$", "", osf_id).lower())
        elif href is None or (not isinstance(href, str) and pd.isna(href)):
            keys.append(None)
        else:
            keys.append(re.sub(r"/+$", "", re.sub(r"^(https?://)?(www\.)?", "", str(href))).lower())
    return keys


def _rows_frame(rows: Sequence[Mapping[str, str | None]]) -> pd.DataFrame:
    """``dplyr::bind_rows()`` of one-row named lists (empty lists are skipped)."""
    rows = [r for r in rows if r]
    columns = list(dict.fromkeys(c for r in rows for c in r))  # first-appearance order
    return pd.DataFrame(
        {c: pd.Series([r.get(c) for r in rows], dtype="string") for c in columns},
        index=pd.RangeIndex(len(rows)),
    )


@module(
    title="Preregistration Check",
    description="""
        Retrieve information from preregistrations in a standardised way,
        and make them easier to check.
    """,
    details="""
        The Preregistration Check module identifies preregistrations on the OSF and AsPredicted based on links in the manuscript, retrieves the preregistration text, and organizes the information into a template. The module retrieves text from the OSF with its API, and from AsPredicted with ResearchBox's API when a ResearchBox key is set (see `rbox_token()`), or else from the preregistration's web page. The information in the preregistration is returned. An AsPredicted link that could not be read is named in the report, with the reason.

        The module can’t extract information from non-structured preregistration templates (i.e., where the preregistration is uploaded in a single text field) and it can’t retrieve information in preregistrations that are stored as text documents on the OSF.

        When the article links an OSF project and not the registration, the registrations made from that project are read, and the report says that the article links the project. When the sentence with the link says the study was registered, and no registration was made from the project, the report says so and the check is yellow: a project can be changed after the fact. An Open-Ended Registration, the OSF's free-text template that is also used to store a fixed copy of files, counts as a preregistration only when the article says, without denying it, that the study was preregistered, or the sentence with the link says it was registered; otherwise it is named in the report and not counted (`open_ended_not_counted`). The OSF is asked once per linked id, and the answers are kept for the session (`osf_cache_clear()`).

        The module also finds the registration numbers of other study registries in the text and links of the article (`registration_ids()`): ClinicalTrials.gov, ISRCTN, the EU registers (EudraCT, CTIS), the WHO's primary clinical trial registries (ANZCTR, ChiCTR, DRKS, CTRI, jRCT and UMIN, PACTR, IRCT, the Netherlands Trial Register, ReBEC, CRiS, TCTR and others), PROSPERO and INPLASY, the AEA RCT Registry, EGAP, RIDIE, PreclinicalTrials.eu and the Animal Study Registry. These are named in the report with a link to the record where one can be made, and returned as `registrations`; they are not counted in `preregistration`. The summary table gives their number (`registrations_other`) and the numbers themselves (`registration_ids`). The study's own registrations on ClinicalTrials.gov (`ctgov_info()`, up to 100 in one request), ISRCTN (`isrctn_info()`, up to 40 in one request), DRKS (`drks_info()`, one request every 10 seconds), the EU Clinical Trials Register (`euctr_info()`, up to 5 in one request), CTIS (`ctis_info()`, one request each), the AEA RCT Registry (`aea_info()`, one request each), PreclinicalTrials.eu (`pcte_info()`, all in one request), the Animal Study Registry (`asr_info()`, its DataCite metadata), INPLASY (`inplasy_info()`, the protocol's PDF) , PROSPERO (`prospero_info()`, one request each) and, from a snapshot of the WHO ICTRP when there is one (`ictrp_info()`, no requests), the other registries of the WHO network (ANZCTR, ChiCTR, CRiS, CTRI, jRCT and UMIN, IRCT, PACTR, the Dutch register and others) are read. For ClinicalTrials.gov the report gives when each was registered and the study started, the sample size and the primary outcomes; ClinicalTrials.gov gives the current version of a registration, which may have been changed since the study started. For ISRCTN, which keeps the earlier text of a changed item, it gives when the trial was registered and recruitment started, which items have changed, and the primary outcomes as registered. For PROSPERO, which keeps every version, it gives when the review was registered and started, how far the review was when it was registered, which items have changed since, and the main outcomes as registered. They are returned as `registration_info`, and `registered_after_start` in the summary table counts those registered after the study started (for a review on PROSPERO: after data extraction had started), which makes the check yellow. The content of the other registries is not read yet.

        The summary table also says what the article itself states: `not_preregistered` (with the sentence in `not_preregistered_statement`) when it says the study was not preregistered, and `registered_report` when the article type or the title names a Registered Report.

        In the table, `sample_size_text` is the answer about the sample size as it was written, and `sample_size` the sample size as a whole number only when the whole answer is one ("120", "1,200"; not "14 people"), as the other registries give it.

        If you want to extend the package to be able to download information from other registries, reach out to the Metacheck development team.
    """,
    keywords=["method"],
    requires=["network"],
    params={
        "paper": "a paper object or paperlist object",
        "cache": (
            "if TRUE, reuse a previously cached AsPredicted preregistration (see "
            "`aspredicted_info()` and `repo_info_cache_clear()`) instead of asking again"
        ),
        "llm": (
            "whether this check may use the language model (TRUE or FALSE); the default "
            "copies the global setting `llm_use()`. This check calls no model itself, so "
            "the value has no effect yet"
        ),
    },
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
    ],
)
def prereg_check(paper: Any, cache: bool = False, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of inst/modules/prereg_check.R::prereg_check().

    Finds OSF and AsPredicted links, keeps the OSF links that are
    registrations, retrieves every registration (OSF API) and AsPredicted
    page, and returns their contents in standard fields (one row per
    registration). OSF links that cannot be read (private, embargoed,
    withdrawn, deleted) are reported by name.
    """
    from metacheck import http
    from metacheck.archives.api_keys import KEY_SERVICES, rbox_token
    from metacheck.archives.aspredicted import aspredicted_info, aspredicted_links
    from metacheck.archives.osf import OSF_SCHEMA_CACHE, _osf_lookup, osf_check_id, osf_links
    from metacheck.modules import _prereg
    from metacheck.utils import get_option, suppress_messages

    with http._request_session():
        return _prereg_check_body(
            paper,
            cache,
            KEY_SERVICES=KEY_SERVICES,
            rbox_token=rbox_token,
            aspredicted_info=aspredicted_info,
            aspredicted_links=aspredicted_links,
            OSF_SCHEMA_CACHE=OSF_SCHEMA_CACHE,
            _osf_lookup=_osf_lookup,
            osf_check_id=osf_check_id,
            osf_links=osf_links,
            _prereg=_prereg,
            get_option=get_option,
            suppress_messages=suppress_messages,
        )


def _prereg_check_body(
    paper: Any,
    cache: bool,
    *,
    KEY_SERVICES: Any,
    rbox_token: Any,
    aspredicted_info: Any,
    aspredicted_links: Any,
    OSF_SCHEMA_CACHE: Any,
    _osf_lookup: Any,
    osf_check_id: Any,
    osf_links: Any,
    _prereg: Any,
    get_option: Any,
    suppress_messages: Any,
) -> dict[str, Any]:

    from metacheck.prereg.registries import registration_ids

    # table ----
    links_ap = aspredicted_links(paper)
    links_osf = osf_links(paper)
    # registration numbers of the other registries (ClinicalTrials.gov, ISRCTN,
    # the WHO's primary registries, PROSPERO, ...): found and named, and read where supported
    regs_other = registration_ids(paper)

    # what the article itself says ----
    # Whether it says the study was (not) preregistered, and whether it is a Registered Report
    # (#749): without this, "no registration found" could not be told from "the authors say
    # there is none". Read from the text, so it costs no request.
    said = _prereg_statements(paper)

    ## no links ----
    if len(links_ap) == 0 and len(links_osf) == 0:
        return _finish(
            {
                "traffic_light": "na",
                "summary_text": "No preregistration links were found.",
                "summary_table": _no_prereg_summary(paper),
            },
            said,
            regs_other=regs_other,
            cache=cache,
        )

    ## AsPredicted & OSF preregs ----
    # Overlap AsPredicted and OSF fetches when both kinds of links are present.
    osf_hrefs = links_osf["href"].tolist()
    checked = osf_check_id(osf_hrefs) if osf_hrefs else []
    osf_ids = [i for i in _unique(checked) if isinstance(i, str)]

    def _fetch_ap() -> Any:
        with suppress_messages():  # R: suppressMessages(aspredicted_info(...))
            return aspredicted_info(links_ap["href"].tolist(), cache=cache)

    def _fetch_osf() -> dict[str, Any]:
        return dict(zip(osf_ids, _parallel_map(_osf_lookup, osf_ids), strict=True))

    if len(links_ap) and osf_ids:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ap = pool.submit(copy_context().run, _fetch_ap)
            f_osf = pool.submit(copy_context().run, _fetch_osf)
            table_ap = f_ap.result()
            lookups = f_osf.result()
    else:
        table_ap = _fetch_ap() if len(links_ap) else pd.DataFrame()
        lookups = _fetch_osf() if osf_ids else {}

    # A preregistration that could not be read is named in the report with the
    # reason, like an OSF registration that cannot be accessed
    if "error" in table_ap.columns:
        ap_failed = table_ap["error"].notna().to_numpy(dtype=bool)
    else:
        ap_failed = np.zeros(len(table_ap), dtype=bool)
    inaccessible_ap = (
        _unique(
            f"{u} ({e})"
            for u, e in zip(
                table_ap["ap_url"].to_numpy()[ap_failed],
                table_ap["error"].to_numpy()[ap_failed],
                strict=True,
            )
        )
        if ap_failed.any()
        else []
    )
    ap_schema_table = _prereg.ap_schema(table_ap.loc[~ap_failed].reset_index(drop=True))
    link_types = {i: lookups[i].get("type") for i in osf_ids}
    # A validly-formed OSF id that cannot be read (private, embargoed, withdrawn, or deleted)
    # is a different finding from "not a registration at all" (#361); a link the OSF did not
    # answer for (no connection, a server error, too many requests) could not be checked at
    # all: it may be a registration, and it is not known to be private or withdrawn (#541)
    inaccessible_ids = [i for i in osf_ids if link_types[i] == "inaccessible"]
    unreachable_ids = [i for i in osf_ids if link_types[i] == "unreachable"]

    # the registrations: those the article links, then those made from a project it links;
    # each once
    regs: dict[str, tuple[Any, str | None]] = {}
    for i in osf_ids:
        if link_types[i] != "registrations":
            continue
        info = lookups[i].get("info")
        rid = info.get("id") if isinstance(info, dict) else None
        if rid is None or rid in regs:
            continue
        regs[rid] = (info, None)
    project_ids = [i for i in osf_ids if link_types[i] == "nodes"]
    for i in project_ids:
        for info in lookups[i].get("registrations") or []:
            rid = info.get("id") if isinstance(info, dict) else None
            if rid is None or rid in regs:
                continue
            regs[rid] = (info, _bare_id(i))

    # whether the sentence that holds a link says the study was registered
    link_pid = [_paste1(p) for p in links_osf["paper_id"].tolist()]
    link_tid = (
        [_paste1(t) for t in links_osf["text_id"].tolist()]
        if "text_id" in links_osf.columns
        else ["NA"] * len(links_osf)
    )
    link_id = [_bare_id(c) for c in checked]
    claims = set(said["claim_sentences"])
    link_claim = [f"{p} {t}" in claims for p, t in zip(link_pid, link_tid, strict=True)]

    def href_of(ids: Iterable[Any]) -> list[str]:
        want = {_bare_id(i) for i in ids}
        return _unique(h for h, i in zip(osf_hrefs, link_id, strict=True) if i in want)

    # A project the article calls registered, from which no registration was made: an OSF
    # project can be changed at any time, so it does not do what the article says (#749)
    no_reg = {_bare_id(i) for i in project_ids if not lookups[i].get("registrations")}
    project_only: list[tuple[str, str | None, str]] = []  # (paper_id, id, href)
    seen: set[tuple[str, str | None]] = set()
    for p, lid, h, c in zip(link_pid, link_id, osf_hrefs, link_claim, strict=True):
        if lid in no_reg and c and (p, lid) not in seen:
            seen.add((p, lid))
            project_only.append((p, lid, h))
    n_project_only = len(project_only)
    project_only_text = (
        "The article says the study was registered, but the linked OSF page is a project, not "
        "a registration; a project can be changed after the fact: "
        + ", ".join(link(_unique(h for _, _, h in project_only)))
        + "."
        if project_only
        else None
    )
    flagged: dict[str, dict[str, int]] = {
        "project_without_registration": _table([p for p, _, _ in project_only]),
        "open_ended_not_counted": {},
    }
    tl_none = "yellow" if project_only else "na"

    ## no registrations ----
    n_osf = len(links_osf)
    if not regs and not inaccessible_ids and not unreachable_ids and len(table_ap) == 0:
        summary_text = f"We found {n_osf} OSF link{plural(n_osf)}, but no registrations."
        if project_only:
            summary_text += (
                f" The article calls {n_project_only} linked OSF project"
                f"{plural(n_project_only)} registered."
            )
        resp: dict[str, Any] = {
            "traffic_light": tl_none,
            "summary_text": summary_text,
            "na_replace": 0,
            "summary_table": _no_prereg_summary(paper),
        }
        if project_only:
            resp["report"] = [summary_text, project_only_text]
        return _finish(resp, said, flagged, regs_other=regs_other, cache=cache)

    inaccessible_regs = href_of(inaccessible_ids)
    unreachable_regs = href_of(unreachable_ids)

    ## read the registrations ----
    # a template's labels do not change, so they are asked once per session
    # (OSF_SCHEMA_CACHE, osf_cache_clear()) and once per run without the session cache
    use_cache = get_option("metacheck.osf.cache", True) is True
    schema_bodies: dict[str, Any] = {}

    def fetch_schema(url: str) -> Any:
        if use_cache and url in OSF_SCHEMA_CACHE:
            return OSF_SCHEMA_CACHE[url]
        if url not in schema_bodies:
            schema_bodies[url] = _prereg.fetch_schema_json(url)
            if use_cache and schema_bodies[url] is not None:
                OSF_SCHEMA_CACHE[url] = schema_bodies[url]
        return schema_bodies[url]

    schema_urls = _unique(
        u for info, _ in regs.values() for u in [_prereg.needs_schema(info)] if u is not None
    )
    for u, b in zip(
        schema_urls,
        _parallel_map(fetch_schema, schema_urls),
        strict=True,
    ):
        schema_bodies.setdefault(u, b)

    ps: list[dict[str, str | None]] = []
    for info, via in regs.values():
        row: dict[str, str | None] = dict(
            _prereg.flatten_schema(_prereg.osf_prereg_extract(info, fetch_schema))
        )
        row["via_project"] = via
        ps.append(row)

    # one row per AsPredicted preregistration (U109)
    ap_rows = _prereg.schema_rows(ap_schema_table)

    # make sure all items are not lists
    prereg_info = _rows_frame([*ps, *ap_rows])
    # collapse_field() made every field text; the sample size is a number, as
    # in the other registries, and the answer is in sample_size_text (#889)
    if "sample_size_text" in prereg_info.columns:
        prereg_info["sample_size"] = pd.Series(
            _prereg._prereg_sample_count(prereg_info["sample_size_text"]),
            dtype="Int64",
            index=prereg_info.index,
        )
    n_inacc = len(inaccessible_regs)
    n_unreach = len(unreachable_regs)
    n_inacc_ap = len(inaccessible_ap)
    # The sentences naming the links that could not be read
    inaccessible_summary = []
    inaccessible_text = []
    if n_inacc > 0:
        inaccessible_summary.append(
            f"{n_inacc} registration link{plural(n_inacc)} could not be accessed "
            "(private, embargoed, or withdrawn)."
        )
        inaccessible_text.append(
            f"The following registration link{plural(n_inacc)} could not be accessed and may be "
            f"private, embargoed, or withdrawn: {', '.join(inaccessible_regs)}."
        )
    if n_unreach > 0:
        inaccessible_summary.append(
            f"{n_unreach} OSF link{plural(n_unreach)} could not be checked, because the OSF did "
            "not answer."
        )
        inaccessible_text.append(
            f"The OSF did not answer for the following link{plural(n_unreach)} (no connection, a "
            f"server error, or too many requests), so {plural(n_unreach, 'it', 'they')} could not "
            f"be checked; it may be a registration. Run the check again later, or open the "
            f"link{plural(n_unreach)}: {', '.join(unreachable_regs)}."
        )
    if n_inacc_ap > 0:
        inaccessible_summary.append(
            f"{n_inacc_ap} AsPredicted link{plural(n_inacc_ap)} could not be read."
        )
        inaccessible_text.append(
            f"The following AsPredicted link{plural(n_inacc_ap)} could not be read, for the "
            f"reason given: {', '.join(inaccessible_ap)}."
        )
    # Without a ResearchBox API key AsPredicted's web pages are read, which stop
    # after AsPredicted's captcha
    no_key_text = None
    if len(links_ap) > 0 and not rbox_token():
        key_hint = (
            'You can enter your own ResearchBox key under "Your own API keys"'
            if get_option("metacheck.keys.shared")
            else "Set a key with `rbox_token()`"
        )
        no_key_text = (
            "These AsPredicted preregistrations were read from AsPredicted's web pages, "
            "because no ResearchBox API key is set. AsPredicted asks for a captcha after "
            f"several pages, after which no more are read. {key_hint} "
            f"(make one at {KEY_SERVICES['researchbox'].url})."
        )

    if len(prereg_info) == 0 and (n_inacc > 0 or n_unreach > 0 or n_inacc_ap > 0):
        n_links = n_osf + len(links_ap)
        return _finish(
            {
                "traffic_light": tl_none,
                "summary_text": (
                    f"We found {n_links} {'OSF or AsPredicted' if len(links_ap) > 0 else 'OSF'} "
                    f"link{plural(n_links)}, but no accessible registrations. "
                    + " ".join(inaccessible_summary)
                ),
                "na_replace": 0,
                "summary_table": _no_prereg_summary(paper),
                "report": [
                    *inaccessible_text,
                    *([no_key_text] if no_key_text else []),
                    *([project_only_text] if project_only_text else []),
                ],
            },
            said,
            flagged,
            regs_other=regs_other,
            cache=cache,
        )

    if "via_project" not in prereg_info.columns:
        prereg_info["via_project"] = pd.Series([None] * len(prereg_info), dtype="string")
    if len(prereg_info):
        # Joined by OSF id, or by the AsPredicted address without scheme, "www."
        # and case (U110). A registration found through a project is joined by the
        # project's id, which is what the paper links.
        pairs = _unique(
            zip(
                [*links_ap["paper_id"].tolist(), *links_osf["paper_id"].tolist()],
                _link_key([*links_ap["href"].tolist(), *links_osf["href"].tolist()]),
                strict=True,
            )
        )
        by_key: dict[Any, list[Any]] = {}
        for pid, key in pairs:
            by_key.setdefault(key, []).append(pid)
        row_keys = _link_key(prereg_info["link"].tolist())
        row_keys = [
            k if is_missing(v) else f"osf:{v}"
            for k, v in zip(row_keys, prereg_info["via_project"].tolist(), strict=True)
        ]
        rows = [(i, pid) for i, key in enumerate(row_keys) for pid in (by_key.get(key) or [None])]
        prereg_info = prereg_info.iloc[[i for i, _ in rows]].reset_index(drop=True)
        if "paper_id" in prereg_info.columns:
            # a registration field called "paper_id" keeps its value (dplyr's suffix)
            prereg_info = prereg_info.rename(columns={"paper_id": "paper_id.x"})
        prereg_info["paper_id"] = pd.Series([pid for _, pid in rows], dtype="string")
    elif "paper_id" not in prereg_info.columns:
        prereg_info["paper_id"] = pd.Series([], dtype="string")

    # An Open-Ended Registration is the OSF's free-text template, which is also used to store a
    # fixed copy of data or materials: it counts as a preregistration only when the article
    # itself says, without denying it, that the study was preregistered, or the sentence with
    # the link says it was registered (#324). The OSF record alone cannot tell the two apart.
    claim_pids = {p for p, c in zip(said["paper_id"], said["prereg_claim"], strict=True) if c}
    link_claims = {f"{p} {i}" for p, i, c in zip(link_pid, link_id, link_claim, strict=True) if c}
    templates = _col(prereg_info, "template_name") or [None] * len(prereg_info)
    reg_ids = _col(prereg_info, "id") or [None] * len(prereg_info)
    vias = _col(prereg_info, "via_project") or [None] * len(prereg_info)
    pids = _col(prereg_info, "paper_id") or [None] * len(prereg_info)
    counted_mask = []
    for t, rid, via, pid in zip(templates, reg_ids, vias, pids, strict=True):
        linked = via if via is not None else (None if rid is None else str(rid).lower())
        claimed = (pid is not None and pid in claim_pids) or (
            f"{_paste1(pid)} {_paste1(linked)}" in link_claims
        )
        counted_mask.append(not (t == "Open-Ended Registration" and not claimed))
    prereg_info["counted"] = pd.Series(counted_mask, dtype="boolean")
    keep_rows = np.asarray(counted_mask, dtype=bool)
    counted = prereg_info.loc[keep_rows].reset_index(drop=True)
    not_counted = prereg_info.loc[~keep_rows].reset_index(drop=True)
    flagged["open_ended_not_counted"] = _table(_col(not_counted, "paper_id") or [])
    open_ended_text = [
        f"{link(lk)} is an Open-Ended Registration. This template is also used to store a "
        "fixed copy of files, and the article does not say the study was preregistered, so it "
        "is not counted as a preregistration."
        for lk in _unique(_col(not_counted, "link") or [])
    ]
    # a registration found through the project the article links
    via_text = []
    c_via = _col(counted, "via_project") or []
    c_link = _col(counted, "link") or []
    for p in _unique(v for v in c_via if v is not None):
        found = _unique(lk for lk, v in zip(c_link, c_via, strict=True) if v == p)
        via_text.append(
            f"The article links the OSF project {', '.join(link(href_of([p])))}, not the "
            f"registration. {plural(len(found), 'A registration', 'Registrations')} made from "
            f"this project {plural(len(found), 'is', 'are')}: {', '.join(link(found))}."
        )

    # traffic light ----
    # yellow when the article calls a project registered that has no registration; info when a
    # preregistration was read
    tl = "yellow" if project_only else "info"

    # summary_text ----
    n = len(counted)
    summary_text = f"We found {n} preregistration{plural(n)}."
    if inaccessible_summary:
        summary_text = " ".join([summary_text, *inaccessible_summary])
    if len(not_counted) > 0:
        k = len(not_counted)
        summary_text += f" {k} Open-Ended Registration{plural(k, ' was', 's were')} not counted."
    if project_only:
        summary_text += (
            f" The article calls {n_project_only} linked OSF project{plural(n_project_only)} "
            "registered."
        )

    ## summary output for paperlists ----
    summary_table = _no_prereg_summary(paper)
    n_counted = _table(_col(counted, "paper_id") or [])
    summary_table["preregistration"] = pd.Series(
        [float(n_counted.get(str(p), 0)) for p in summary_table["paper_id"].tolist()],
        dtype="float64",
    )

    # nothing counted: the links, what could not be read, and why
    if n == 0:
        return _finish(
            {
                "table": prereg_info,
                "summary_table": summary_table,
                "na_replace": 0,
                "traffic_light": tl_none,
                "report": [
                    summary_text,
                    *open_ended_text,
                    *([project_only_text] if project_only_text else []),
                    *inaccessible_text,
                    *([no_key_text] if no_key_text else []),
                ],
                "summary_text": summary_text,
            },
            said,
            flagged,
            regs_other=regs_other,
            cache=cache,
        )

    # report ----
    has_sample_size = "sample_size_text" in counted.columns
    report_text = (
        "Meta-scientific research has shown that deviations from preregistrations are often "
        "not reported or checked, and that the most common deviations concern the sample "
        "size. We recommend manually checking the full preregistration at the "
        f"link{plural(n)} above"
        f"{', and have provided the preregistered sample size' if has_sample_size else ''}."
    )

    link_cols: dict[str, Any] = {
        "id": pd.Series(link(_col(counted, "link"), _col(counted, "id")), dtype="string")
    }
    if "title" in counted.columns:
        link_cols["title"] = counted["title"].reset_index(drop=True)
    if "template_name" in counted.columns:
        link_cols["template"] = counted["template_name"].reset_index(drop=True)
    prereg_link_table = pd.DataFrame(link_cols)

    samplesize_table = (
        pd.DataFrame(
            {
                "id": counted["id"].reset_index(drop=True),
                "sample_size": counted["sample_size_text"].reset_index(drop=True),
            }
        )
        if has_sample_size
        else None
    )

    ## prereg table ----
    # Remove columns where all values are NA, and the two that say how the registration was
    # found
    shown = counted.drop(columns=["via_project", "counted"])
    keep = [c for c in shown.columns if shown[c].notna().any()]
    # t(): one row per field, one column per registration (built in one go:
    # inserting a column per registration fragments the frame on large lists)
    cells = shown.loc[:, keep].to_numpy(dtype=object).T
    prereg_table = pd.DataFrame(
        {
            "Field": pd.Series(keep, dtype="string"),
            **{
                f"Preregistration {i + 1}": pd.Series(
                    [None if is_missing(v) else str(v) for v in cells[:, i]],
                    dtype="string",
                )
                for i in range(n)
            },
        }
    )

    ## guidance ----
    guidance = [
        "For metascientific articles demonstrating the rate of deviations from "
        "preregistrations, see:",
        format_ref(_VAN_DEN_AKKER_2024),
        "For educational material on how to report deviations from preregistrations, see:",
        format_ref(_LAKENS_2024),
    ]

    full = collapse_section(scroll_table(prereg_table, maxrows=5), "Full Preregistration")
    blocks: list[Any] = [
        summary_text,
        scroll_table(prereg_link_table),
        *via_text,
        report_text,
        *open_ended_text,
        project_only_text,
        *inaccessible_text,
        no_key_text,
        scroll_table(samplesize_table),
        *(full if isinstance(full, list) else [full]),
        collapse_section(guidance),
    ]
    # c(): NULL blocks vanish, but scroll_table(NULL) is "" and stays (R's report
    # then has an empty paragraph where the sample size table would be)
    report = [b for b in blocks if b is not None]

    return _finish(
        {
            "table": prereg_info,
            "summary_table": summary_table,
            "na_replace": 0,
            "traffic_light": tl,
            "report": report,
            "summary_text": summary_text,
        },
        said,
        flagged,
        regs_other=regs_other,
        cache=cache,
    )


def _bare_id(x: Any) -> str | None:
    """``tolower(sub("[?#/].*$", "", x))``: an OSF id without view-only key or path."""
    import re

    if not isinstance(x, str):
        return None
    return re.sub(r"[?#/].*$", "", x).lower()


def _paste1(x: Any) -> str:
    """One value as ``paste()`` writes it: ``NA`` for a missing value, whole numbers
    without decimals."""
    from metacheck._r import as_character

    if is_missing(x):
        return "NA"
    return x if isinstance(x, str) else str(as_character(x))


def _table(values: Iterable[Any]) -> dict[str, int]:
    """``c(table(x))``: the count of each value, missing values left out."""
    out: dict[str, int] = {}
    for v in values:
        if not is_missing(v):
            out[str(v)] = out.get(str(v), 0) + 1
    return out


def _finish(
    resp: dict[str, Any],
    said: Mapping[str, Any],
    flagged: Mapping[str, Mapping[str, int]] | None = None,
    *,
    regs_other: pd.DataFrame | None = None,
    cache: bool = False,
) -> dict[str, Any]:
    """Every result leaves through here: the summary table gets the columns for what the article
    says (and the flagged counts and other registries), and the report the sentences about it."""
    from metacheck._r.frames import bind_rows
    from metacheck.prereg.readers import _prereg_readers
    from metacheck.prereg.registries import _empty_result

    if regs_other is None:
        regs_other = _empty_result()

    st = resp["summary_table"].copy()
    ids = [str(p) for p in st["paper_id"].tolist()]
    for col in ("project_without_registration", "open_ended_not_counted", "aspredicted_not_read"):
        counts = (flagged or {}).get(col) or {}
        st[col] = pd.Series([int(counts.get(p, 0)) for p in ids], dtype="Int64")
    pos = {p: i for i, p in enumerate(said["paper_id"])}
    not_pre = [said["not_preregistered"][pos[p]] if p in pos else None for p in ids]
    st["not_preregistered"] = pd.Series([s is not None for s in not_pre], dtype="boolean")
    # "" and not NA, which the summary of a list replaces with 0
    st["not_preregistered_statement"] = pd.Series(
        [s if s is not None else "" for s in not_pre], dtype="string"
    )
    st["registered_report"] = pd.Series(
        [bool(said["registered_report"][pos[p]]) if p in pos else False for p in ids],
        dtype="boolean",
    )

    # the registrations of the study in other registries, per paper ("" and
    # not NA); a trial the article only mentions is not counted
    own_mask = (regs_other["role"] == "registration").fillna(False).to_numpy(dtype=bool)
    own = regs_other.loc[own_mask].reset_index(drop=True)
    mentioned = regs_other.loc[~own_mask].reset_index(drop=True)

    n_other = _table(own["paper_id"].tolist())
    st["registrations_other"] = pd.Series([int(n_other.get(p, 0)) for p in ids], dtype="Int64")
    own_ids_by_paper: dict[str, list[str]] = {}
    for pid_v, rid_v in zip(own["paper_id"].tolist(), own["id"].tolist(), strict=True):
        if not is_missing(pid_v) and not is_missing(rid_v):
            own_ids_by_paper.setdefault(str(pid_v), []).append(str(rid_v))
    st["registration_ids"] = pd.Series(
        ["; ".join(own_ids_by_paper.get(p, [])) for p in ids], dtype="string"
    )

    # the study's own registrations in the registries metacheck reads
    readers = _prereg_readers()
    own_read_vias = {str(v) for v in own["read_via"].tolist() if not is_missing(v)}
    info_by: dict[str, pd.DataFrame] = {}
    read_pairs: set[tuple[str, str]] = set()
    for rv in readers:
        if rv not in own_read_vias:
            continue
        sub_own = own.loc[(own["read_via"] == rv).fillna(False)].reset_index(drop=True)
        x = readers[rv]["info"](sub_own, cache=cache)
        x = x.loc[x["error"].isna()].reset_index(drop=True)
        for pid_v, rid_v in zip(x["paper_id"].tolist(), x["id"].tolist(), strict=True):
            read_pairs.add((_paste1(pid_v), _paste1(rid_v)))
        # one row per registration of a paper ("CRD42018089581" and its record
        # link "PROSPERO record 89581" are one)
        if len(x) > 0:
            seen_pu: set[tuple[str, str]] = set()
            keep_x: list[bool] = []
            for pid_v, url_v in zip(x["paper_id"].tolist(), x["url"].tolist(), strict=True):
                pu = (_paste1(pid_v), _paste1(url_v))
                if pu in seen_pu:
                    keep_x.append(False)
                else:
                    seen_pu.add(pu)
                    keep_x.append(True)
            x = x.loc[keep_x].reset_index(drop=True)
        if len(x) > 0:
            info_by[rv] = x

    late_rows: list[tuple[str | None, str | None]] = []
    for df_r in info_by.values():
        mask_l = (df_r["registered_prospectively"] == False).fillna(False).to_numpy(dtype=bool)  # noqa: E712
        for pid_v, rid_v in zip(
            df_r.loc[mask_l, "paper_id"].tolist(),
            df_r.loc[mask_l, "id"].tolist(),
            strict=True,
        ):
            late_rows.append(
                (
                    None if is_missing(pid_v) else str(pid_v),
                    None if is_missing(rid_v) else str(rid_v),
                )
            )
    n_late = _table([p for p, _ in late_rows])
    st["registered_after_start"] = pd.Series([int(n_late.get(p, 0)) for p in ids], dtype="Int64")

    resp = {**resp, "summary_table": st, "registrations": regs_other}
    if info_by:
        resp["registration_info"] = bind_rows(list(info_by.values())).reset_index(drop=True)

    def as_table(x: pd.DataFrame) -> pd.DataFrame:
        reg_col = [
            str(rid) if is_missing(u) else link(str(u), str(rid))
            for u, rid in zip(x["url"].tolist(), x["id"].tolist(), strict=True)
        ]
        cols_t: dict[str, Any] = {}
        if len(st) > 1:
            cols_t["paper_id"] = x["paper_id"].reset_index(drop=True)
        cols_t["registry"] = x["registry_name"].reset_index(drop=True)
        cols_t["registration"] = pd.Series(reg_col, dtype="string")
        return pd.DataFrame(cols_t)

    if len(regs_other) > 0:
        old_summary = resp.get("summary_text")
        other_text: list[Any] = []
        if len(own) > 0:
            reg_names = _unique(str(v) for v in own["registry_name"].tolist() if not is_missing(v))
            if resp.get("summary_text") == "No preregistration links were found.":
                resp["summary_text"] = "No OSF or AsPredicted preregistration links were found."
            resp["summary_text"] = (
                f"{resp['summary_text']} We found {len(own)} registration{plural(len(own))} "
                f"in other registries ({', '.join(reg_names)})."
            )
            if late_rows:
                prospero_ids = (
                    {str(v) for v in info_by["prospero"]["id"].tolist() if not is_missing(v)}
                    if "prospero" in info_by
                    else set()
                )
                prospero_note = (
                    " (for a review: after data extraction had started)"
                    if any(rid in prospero_ids for _, rid in late_rows if rid is not None)
                    else ""
                )
                resp["summary_text"] = (
                    f"{resp['summary_text']} {len(late_rows)} "
                    f"{plural(len(late_rows), 'was', 'were')} registered after the study "
                    f"started{prospero_note}."
                )
            for rv, df_r in info_by.items():
                other_text.extend(readers[rv]["report"](df_r, len(st) > 1))
            read_mask = [
                (_paste1(p), _paste1(rid)) in read_pairs
                for p, rid in zip(own["paper_id"].tolist(), own["id"].tolist(), strict=True)
            ]
            unread = own.loc[[not r for r in read_mask]].reset_index(drop=True)
            if len(unread) > 0:
                unread_names = _unique(
                    str(v) for v in unread["registry_name"].tolist() if not is_missing(v)
                )
                n_u = len(unread)
                other_text.extend(
                    [
                        f"The article names {n_u} registration{plural(n_u)} in "
                        f"{plural(len(unread_names), 'a registry', 'registries')} that metacheck "
                        f"cannot read yet. Check {plural(n_u, 'it', 'them')} by hand, and compare "
                        f"{plural(n_u, 'it', 'them')} with the article:",
                        scroll_table(as_table(unread)),
                    ]
                )
        if len(mentioned) > 0:
            n_m = len(mentioned)
            sec = collapse_section(
                [
                    f"The article also names {n_m} registered "
                    f"stud{plural(n_m, 'y', 'ies')} without saying "
                    f"{plural(n_m, 'it is', 'they are')} the study's own registration:",
                    scroll_table(as_table(mentioned)),
                ],
                "Other registered studies named in the article",
            )
            other_text.extend(sec if isinstance(sec, list) else [sec])

        cur_report = resp.get("report")
        if cur_report is None:
            rep_list: list[Any] = [resp["summary_text"]]
        else:
            rep_list = list(cur_report) if isinstance(cur_report, list) else [cur_report]
            if rep_list and rep_list[0] == old_summary:
                rep_list[0] = resp["summary_text"]
        resp["report"] = [*rep_list, *other_text]
        if len(own) > 0 and resp.get("traffic_light") == "na":
            resp["traffic_light"] = "info"
        if late_rows and resp.get("traffic_light") in ("na", "info"):
            resp["traffic_light"] = "yellow"

    said_text: list[str] = []
    if len(st) == 1:
        if not_pre[0] is not None:
            said_text.append(
                f"The article states that the study was not preregistered:\n\n> {not_pre[0]}"
            )
        if st["registered_report"].iloc[0]:
            said_text.append("The article is a Registered Report.")
    elif len(st) > 1:
        n_not = int(st["not_preregistered"].sum())
        n_rr = int(st["registered_report"].sum())
        if n_not > 0:
            said_text.append(
                f"{n_not} article{plural(n_not)} state{plural(n_not, 's', '')} that the study "
                "was not preregistered."
            )
        if n_rr > 0:
            said_text.append(
                f"{n_rr} article{plural(n_rr)} {plural(n_rr, 'is', 'are')} a Registered Report."
            )
    if said_text:
        report = resp.get("report")
        if report is None:
            report = resp.get("summary_text")
        report = list(report) if isinstance(report, list) else [report]
        resp["report"] = [*report, *said_text]
        if resp.get("traffic_light") == "na":
            resp["traffic_light"] = "info"
    return resp


# A denial of the registering itself: the word of denial stands at the verb ("was not
# preregistered", "did not want to preregister", "none of the experiments was
# preregistered"), at the noun ("no preregistration"), or in the word ("non-preregistered").
# A denial of something else in the sentence is none: "there were no deviations from the
# preregistration", "none met the pre-registered exclusion criteria".
_DENIED = (
    r"\b(not|never)\s+(\w+\s+){0,2}?(pre-?)?regist(er|ered)\b"
    # "wasn't", also with the typographic apostrophe (U+2019)
    "|n['\u2019]t"
    r"\s+(\w+\s+){0,2}?(pre-?)?regist(er|ered)\b"
    r"|\b(none|neither)\s+of\b[^.;]{0,60}\b(was|were)\s+(pre-?)?registered\b"
    r"|\b(no|without)\s+(prior\s+|formal\s+)?(pre-?)?registration\b"
    r"|\bnon-?(pre-?)?regist|\bun(pre-?)?registered\b"
)
# "not registered" only of a study, review, protocol, trial, analysis or hypothesis
_NOT_REGISTERED = (
    r"\b(study|studies|review|protocol|trial|experiments?|analys[ei]s|hypothes[ei]s)\b"
    r"[^.;]{0,60}\b(not|never)\s+(been\s+)?(prospectively\s+)?registered"
)
# a sentence about the registered study, not about people ("registered nurses")
_CLAIM = (
    r"\bregistered\s+(on|at|with|in|under|via|through|prospectively|online|prior|before|a\s+priori)\b"
    r"|\b(was|were|been|is|are)\s+(prospectively\s+|pre-?)?registered\b|\bregistration\b"
)


def _prereg_statements(paper: Any) -> dict[str, Any]:
    """Port of ``inst/modules/prereg_check.R::.prereg_statements()``: what the article says
    about preregistration.

    From the sentences that hold "regist": whether one says, without denying it, that the
    study was preregistered (``prereg_claim``); the sentence that says it was not
    (``not_preregistered``, or ``None``); which sentences say something was registered
    (``claim_sentences``, "paper_id text_id"); and whether the article is a Registered Report
    (by the article type a publisher's XML declares, or its title). One value per paper.
    """
    from metacheck._r.regex import grepl
    from metacheck.papers.model import Paper, is_paper_list
    from metacheck.papers.tables import paper_id
    from metacheck.text import text_search

    try:
        ids = [str(i) for i in (paper_id(paper) or [])]
    except (TypeError, ValueError):
        ids = []
    sent = text_search(paper, "regist")
    text = (
        [t if isinstance(t, str) else None for t in sent["text"].tolist()] if "text" in sent else []
    )
    spid = [_paste1(p) for p in sent["paper_id"].tolist()] if "paper_id" in sent else []
    stid = (
        [_paste1(t) for t in sent["text_id"].tolist()] if "text_id" in sent else ["NA"] * len(text)
    )
    if isinstance(paper, Paper):
        papers: list[Any] = [paper]
    elif is_paper_list(paper):
        papers = list(paper.values()) if isinstance(paper, Mapping) else list(paper)
    else:
        papers = []
    # Also scan bibr declared open_practices_statement & data_availability for prereg statements
    for p in papers:
        info = p.get("info") if isinstance(p, Paper) else None
        if not isinstance(info, pd.DataFrame) or not len(info):
            continue
        pid_str = _paste1(p.paper_id)
        for col in ("open_practices_statement", "data_availability"):
            if col not in info.columns:
                continue
            val = info[col].iloc[0]
            if isinstance(val, str) and "regist" in val.lower():
                text.append(val)
                spid.append(pid_str)
                stid.append("NA")
    denied = [bool(x) for x in grepl(_DENIED, text, ignore_case=True, perl=True)] if text else []
    prereg = [bool(x) for x in grepl("pre-?regist", text, ignore_case=True)] if text else []
    not_reg = [bool(x) for x in grepl(_NOT_REGISTERED, text, ignore_case=True)] if text else []
    claim_rx = [bool(x) for x in grepl(_CLAIM, text, ignore_case=True)] if text else []
    not_prereg = [d and (p or r) for d, p, r in zip(denied, prereg, not_reg, strict=True)]
    claim = [not d and (p or c) for d, p, c in zip(denied, prereg, claim_rx, strict=True)]
    prereg_claim = []
    not_preregistered: list[str | None] = []
    # Also recognize publisher open-science preregistration badge in subject table
    badge_prereg: set[str] = set()
    for p in papers:
        subj = p.get("subject") if isinstance(p, Paper) else None
        if isinstance(subj, pd.DataFrame) and {"scheme", "term"} <= set(subj.columns):
            codes = subj["code"].tolist() if "code" in subj.columns else [""] * len(subj)
            for sc, tm, cd in zip(subj["scheme"], subj["term"], codes, strict=True):
                if (
                    isinstance(sc, str)
                    and sc == "open-science-badge"
                    and "prereg" in f"{tm or ''} {cd or ''}".lower()
                ):
                    badge_prereg.add(_paste1(p.paper_id))
                    break
    for i in ids:
        rows = [k for k, p in enumerate(spid) if p == i]
        has_claim = any(prereg[k] and not denied[k] for k in rows) or i in badge_prereg
        prereg_claim.append(has_claim)
        first = next((text[k] for k in rows if not_prereg[k]), None)
        # "These analyses were not preregistered" in an article that elsewhere says the study
        # was preregistered denies a part, not the study
        not_preregistered.append(None if has_claim else first)
    registered_report = []
    for p in papers:
        info = p.get("info") if isinstance(p, Paper) else None
        vals = []
        for col in ("article_type", "title"):
            v = (
                info[col].iloc[0]
                if isinstance(info, pd.DataFrame) and col in info and len(info)
                else None
            )
            vals.append(_paste1(v))
        subj = p.get("subject") if isinstance(p, Paper) else None
        if isinstance(subj, pd.DataFrame) and "term" in subj.columns:
            vals.extend(str(t) for t in subj["term"].dropna().tolist())
        registered_report.append(bool(grepl("registered report", " ".join(vals), ignore_case=True)))
    registered_report = (registered_report + [False] * len(ids))[: len(ids)]
    return {
        "paper_id": ids,
        "prereg_claim": prereg_claim,
        "not_preregistered": not_preregistered,
        "registered_report": registered_report,
        "claim_sentences": [f"{p} {t}" for p, t, c in zip(spid, stid, claim, strict=True) if c],
    }


def _col(df: pd.DataFrame, name: str) -> list[Any] | None:
    """``df$name`` as a list (``None`` when the column is missing)."""
    if name not in df.columns:
        return None
    return [None if pd.isna(v) else v for v in df[name].tolist()]
