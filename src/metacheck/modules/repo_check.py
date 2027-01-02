"""Repository Check (port of ``inst/modules/repo_check.R``).

Lists the files in the repositories a paper links (OSF, GitHub, GitLab,
ResearchBox, DSpace, EPrints (ReShare and others), Invenio (Zenodo and others), Dataverse,
Figshare, Dryad, 4TU.ResearchData, Mendeley Data, DataONE, LDbase, CKAN data portals) and in
local folders, without
downloading them; peeks inside ``.zip`` archives; classifies and groups the
files by name; and reports missing READMEs, opaque archives, proprietary
E-Prime files, restricted or closed sources, unclassifiable files, a
study/repository mismatch and file-naming problems.

The per-platform listing blocks live in :mod:`metacheck.modules._repo_check`.
"""

from __future__ import annotations

import contextlib
import os
import re
import warnings
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck._r import bind_rows, grepl, plural, r_sort_key, sub
from metacheck._values import is_true
from metacheck.fileinfo.category import is_readme_name
from metacheck.module import module
from metacheck.modules import _repo_check as rc

_NO_REPOS = (
    "We found no links to repositories on the Open Science Framework, Github, GitLab, "
    "ResearchBox, DSpace, EPrints (ReShare and others), Invenio (Zenodo and others), "
    "Dataverse, Figshare, Dryad, 4TU.ResearchData, Mendeley Data, DataONE, LDbase, CKAN data "
    "portals, GEO, SRA, ENA, DDBJ, ArrayExpress, CRAN, or ICPSR (openICPSR, AEA Data and Code "
    "Repository), and no link to or name of another repository registered at re3data.org."
)

_README_REPORT = (
    "#### README Files\n\nREADME files are a way to document the contents and structure of a "
    "folder, helping users locate the information they need. You can use a README to document "
    "changes to a repository, and explain how files are named. Please consider adding a README "
    "to each repository or including 'README' in the name of your overview document."
)

_ZIP_REPORT = (
    "#### Archive Files\n\nThe following files are not ZIP archives: {}. We recommend the "
    "`.zip` format for archives: only ZIP stores its file listing in a way that lets a tool "
    "inspect the contents without downloading the whole archive, so a `.zip` is more "
    "discoverable and re-usable than a `.7z`, `.rar`, `.tar` or `.tar.gz`."
)

_EDAT_REPORT = (
    "#### Proprietary E-Prime Files\n\nThe repository contains {n} E-Prime file{s} ({files}). "
    "These are proprietary **binary** formats that only the E-Prime software can open, so "
    "metacheck does not download or read them and other researchers cannot reuse them directly."
)
_EDAT_MISSING = (
    " {n} of them ha{v} no matching plain-text export. Please also upload the E-Prime **.txt "
    "export** (File → Export in E-Prime) for each, so the trial-level data is readable without "
    "the proprietary software."
)
_EDAT_OK = (
    " A matching .txt export was found for each, which is the readable form metacheck uses — "
    "good. Keep including the .txt export alongside any .edat file."
)

_RESTRICTED_REPORT = (
    "#### Restricted-Access Files\n\n{n} {repos} ({urls}) {verb} files behind restricted or "
    "embargoed access. These files require a login and cannot be downloaded programmatically, "
    "so metacheck cannot examine them and other researchers cannot reuse them without "
    "requesting access. Consider making the files openly available to improve their "
    "reusability."
)

_CLOSED_REPORT = (
    "#### Registration Points to a Closed Project\n\n{n} OSF {projects} ({urls}) {is_are} "
    "referenced by a registration in this manuscript, but {it_is} closed or inaccessible, and "
    "no copy of {its} files could be found anywhere else. Some OSF registrations only describe "
    "what was shared, while the actual files live in the project they were registered from — "
    "if that project is closed and the registration holds no copy, metacheck cannot list or "
    "download its files, and other researchers cannot access them either. Consider making the "
    "source project openly available, or re-uploading its files directly into the registration."
)
_CLOSED_SUMMARY = (
    "We found {n} registration-linked OSF {projects} that {is_are} closed with no files "
    "reachable anywhere."
)
_MIRROR_REPORT = (
    "#### Registration's Source Project Is Closed\n\n{n} OSF source {projects} {is_are} closed. "
    "The files metacheck lists below were not read from {it} — they were retrieved from the OSF "
    "registration's own copy, which is separate from and unaffected by the project's access "
    "setting. Nothing is currently lost, but this is still worth fixing: a closed source "
    "project means the files only survive for as long as the registration's copy does, and "
    "anyone who follows the project link itself (rather than the registration) will find it "
    "inaccessible.\n\n{lines}\n\nConsider making the source project openly available."
)
_MIRROR_SUMMARY = (
    "We found {n} registration-linked OSF {projects} that {is_are} closed; {its} files were "
    "retrieved from the OSF registration instead."
)

# A type metacheck does not know is no fault of the deposit: a trained model (.joblib, .pth), a
# genome file (.bed), an R package's DESCRIPTION. Advice to rename such files, and a yellow light
# for them, were wrong in 40 of 132 preprints (metacheck #648, K5), so they are listed for
# information only, whatever their type.
_UNKNOWN_REPORT = (
    "#### Unclassified Files\n\n{n} file{is_are} of a kind metacheck does not know, so {it_they} "
    "not counted as data, code or documentation: {files}. This is no problem in itself."
)

_ROSTER_REPORT = (
    "#### Study/Repository Mismatch\n\nThe studies named in the manuscript do not match how "
    "the repository's files are grouped: {parts}. Check that every study has its own "
    "clearly-named folder or file prefix, and that the folder names match how the manuscript "
    "refers to each study."
)
_ROSTER_SUMMARY = "The manuscript's studies and the repository's file groups do not match."

_NAMING_BAD = (
    "File names should be machine-parseable: no spaces or special characters, and every file "
    "should be classifiable by name or extension."
)
_NAMING_OK = "File names are broadly machine-parseable."
_NAMING_SEVERITY_LABEL = {"bad": "Required", "suggestion": "Suggestion"}


@module(
    title="Repository Check",
    description="This module retrieves information from repositories.",
    details="""
        The Repository Check module lists files on the OSF, GitHub, GitLab, ResearchBox, DSpace (PsychArchives and other legacy- and DSpace 7-based installations), Zenodo and other Invenio repositories, Dataverse, Figshare, Dryad, ReShare and other EPrints repositories, 4TU.ResearchData, Mendeley Data, DataONE (Arctic Data Center, KNB, and other member nodes), LDbase, and CKAN data portals based on links in the manuscript. Deposits at ICPSR and openICPSR, and in other repositories registered at re3data.org, are named in the report, but their files cannot be read.

        A link to a file-sharing service (Google Drive, Dropbox, OneDrive, Box,
        WeTransfer, MEGA, iCloud Drive, Baidu Netdisk, SURFdrive; see
        [file_share_links()]) gets a warning and makes the light yellow: such
        services are not repositories, as files can be changed or deleted at any
        time, get no DOI, and the link stops working when the account is closed.
        The report advises a stable repository such as Zenodo instead. Their files are not
        read, and `summary_table$file_share_n` counts the links. A link that stands
        only in the reference list is a source the paper cites and gets no warning,
        unless a sentence citing that reference says data or code are available
        there.

        The supplementary files a publisher hosts with the article, which a paper
        read from the publisher's XML lists ([supplement_links()],
        [supplement_files()]), are listed in a section of their own, and counted
        in `summary_table$supplement_n`. A publisher's page is not a repository:
        the files are not counted among the repositories' files, get no advice
        about READMEs, zip files or file names, and do not change the traffic
        light. A supplementary file that is also in a repository the paper links
        to (the same name, and the same size where both sizes are known) is marked
        as a copy. The others that can be
        downloaded (a file with its own DOI, or Europe PMC's zip of the
        supplementary files of an article in PubMed Central) are added to `table`,
        so that data_check and code_check read them; all are in
        `supplement_files`. Wiley and SAGE refuse automatic downloads: their
        files are listed with the page a reader can get them from.

        Deposits in archives for sequence and expression data (GEO, the INSDC
        archives BioProject, SRA, ENA and DDBJ, and ArrayExpress; see
        [seq_archive_links()]), mostly named by accession number, are read for
        whose deposit they are. The authors' own are listed with what they hold
        ([seq_archive_size()]) and are not downloaded or checked as data and code;
        `summary_table$archive_own_n` counts them.

        R packages on CRAN ([cran_links()], [cran_info()]) are the paper's own when
        a paper author is a package author and the paper presents the package;
        the paper's own are listed with their version and not checked
        (`summary_table$cran_own_n`). A Handle link (`hdl.handle.net/...`) that
        leads to a repository read here is checked as a link to that repository
        ([handle_links()]).

        Listing a repository's files never requires an API key, but some hosts
        answer faster or more completely with one: OSF allows 100 requests/hour
        unauthenticated versus 10,000/day with a token (see [osf_pat()]), and
        Dryad enforces a strict per-IP daily quota on repeated listing (see
        `cache` below). Dryad is a special case beyond rate limits: listing a
        Dryad dataset's files works without a key, but actually downloading file
        CONTENTS from Dryad fails with HTTP 401 unless a key is set, even for a
        fully public dataset (see [dryad_pat()] or [dryad_auth()]). Without a
        key, this module can list a Dryad dataset's files but cannot look inside its
        `.zip` and `.tar` files; `data_check` and `code_check`, which download the
        files, need the key too -- see their own documentation.

        When a linked OSF page is a registration, its `registered_from` project (the
        one it was registered from, which the manuscript itself may never link
        directly) is also checked: if that project is public its files are listed
        under its own URL, and if it is closed or otherwise inaccessible the report
        flags it explicitly, since some registrations only describe their content
        rather than mirroring it.

        Whose deposit is each link? The `ownership` table gives, for every
        repository linked in the text and (with `references = TRUE`) every deposit
        cited in the reference list, one of seven labels: `own_this` (made by the
        authors for this paper), `own_earlier_data` or `own_earlier_code` (the
        authors' own, from earlier work), `others_data` or `others_code` (made by
        other people, reused here), `not_data` (a publication such as a
        preprint, not a deposit), or `preregistration` (an OSF page of the paper's
        own that is its preregistration or protocol, see below), with
        `ownership_group` ("own", "others", "not_data"; a preregistration is
        "not_data") and the reason. It is decided without a language model, from
        the sentence or reference that cites the link, the paper's authors (names,
        ORCID iDs, affiliations), and what the deposit's own record and files say
        (who made it, what it names, when, whether it is a software package; for
        an OSF project cited only in the reference list, its record alone). On a
        round of labelled links the rules had not been written from, the three
        groups were right for 98% of links in the main text (93 of 95) and 90% in
        reference lists (74 of 82); the labels were made by Claude agents from
        each link's evidence, and disputed ones checked against the deposits.
        Telling this paper's own deposit from the authors' earlier one is less
        certain.

        Only the deposits that are this paper's own are checked. A deposit linked
        in the text that holds other people's work (`others_data`, `others_code`)
        or the authors' earlier work (`own_earlier_data`, `own_earlier_code`) is
        listed in the report, with the reason, but its files are left out of
        `table` and kept in `table_not_checked`: they count toward nothing here
        (files that do not belong in a repository, naming, READMEs, studies, the
        traffic light), and code_check, data_check and reproducibility_check, which
        read `table`, do not check them either. reproducibility_check still puts the
        files of theirs that the paper's code names in the folder the code runs in,
        as a re-analysis needs the data it re-analyses. An OSF link of the paper's
        own through which no data or code file was reached is a preregistration
        or protocol (`preregistration`), not a deposit, when it is a registration
        under a preregistration template, or when the sentence that links it calls
        it a preregistration, registration or protocol and names no data, code or
        materials; it is listed in the report and set aside in the same way, and
        prereg_check reads it. A registration through which data or code were
        reached stays a deposit, whatever its template, and so does an
        Open-Ended Registration, which is also used to keep a fixed copy of files,
        unless the sentence calls it a preregistration. When every linked deposit
        is set aside, the traffic light is "na". A deposit that is the paper's own
        is counted as such when its title or description, or its README on GitHub
        and GitLab, names the paper (its title or DOI).

        If you want to extend the package to be able to download files from additional data repositories reach out to the Metacheck development team.

        <validation>This module has not been validated. All checks in the repo_check module have unknown error rates. Carefully evaluate the output of this module. You can help improve this module by reporting an issue on GitHub.</validation>
    """,
    keywords=["results"],
    requires=["network"],
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
    ],
    params={
        "paper": "a paper object or paperlist object",
        "peek_zips": "if TRUE (default), read each `.zip`'s file listing over HTTP without "
        "downloading it (one Range request per archive, see [zip_peek()]) and list its "
        "contents in place of the archive row. Set FALSE to leave archives as single opaque "
        "entries and make no per-archive request. Only `.zip` can be inspected this way; "
        "other archive formats have no tail index. A plain (uncompressed) `.tar` of known "
        "size up to 50 MB is listed too, by downloading it once; its files are later taken "
        "from that copy. Of 10 or more zips of the same kind and similar size in one folder "
        "(one per participant, say), only 3 are read; when these hold files of the same kind "
        "and number, and no code, the others are taken to hold the same, are not read, and "
        "keep one row each, with `similar_to` naming the first zip read. "
        "`options(metacheck.sample_similar = FALSE)` reads every zip.",
        "cache": "if TRUE, reuse a previously cached Dryad/Zenodo listing (see "
        "[repo_info_cache_clear()]) instead of re-querying the host's API for a repository already "
        "looked up. FALSE (the default) always queries fresh. This is a SEPARATE cache from "
        "the downloaded-file-bytes cache ([repo_cache_dir()]) -- listing a repository and "
        "downloading its files are different costs. Worth enabling for a corpus build likely "
        "to be interrupted and restarted: without it, a host with a strict per-IP quota "
        "(Dryad, confirmed live 2026-09-08) has its quota re-spent on every restart "
        "re-listing repositories nothing new needs fetching for, rather than on the actual "
        "(usually much smaller) download workload.",
        "model": "the LLM model name (`provider/model`, for example `groq/openai/gpt-oss-20b`), "
        "used only when `llm_use(TRUE)` for study grouping the deterministic passes cannot "
        "place; unused for now: this language model step is blocked, as it does not add enough "
        "to run it currently (#893), and the rules place every file",
        "params": "a named list passed to `llm()`, used only when `llm_use(TRUE)`",
        "skip_on_api_limit": "if TRUE, a confirmed exhausted rate-limit bucket hit while "
        "peeking a zip's contents (`peek_zips = TRUE`) skips that archive instead of waiting "
        "out the host's own reset. Default FALSE (always wait for a confirmed reset) -- see "
        "[download_repo_files()]'s parameter of the same name, which this matches for the "
        "listing-only requests `zip_peek()` makes here.",
        "references": "if TRUE (default), also look up the data and code deposits cited only in the "
        "reference list (one lookup each, as for a link in the text; a preprint server's "
        "record needs none), to tell whose deposit each one is. A deposit that is the authors' "
        "own for this paper (`own_this`) is then checked like a link in the text: its files "
        "are added to `table`, so data_check, code_check and reproducibility_check check them "
        "too, and `summary_table$ref_own` counts them. The files of the other deposits cited "
        "there are never added. FALSE leaves them out.",
        "osf_max_requests": "the largest number of requests to the OSF for listing the components and folders of "
        "one OSF project (default 50; `Inf` for no limit). The OSF needs one request per "
        "folder, and a project with many components or folders, or one the OSF answers slowly "
        "for, can take an hour to list in full. A project that reaches the limit is listed in "
        "part: it is named in `partial_repos` and in the report, and its row in `ownership` "
        "has `listing_cut` TRUE. With `cache = TRUE`, the next run goes on where the listing "
        "stopped (see [osf_info()]). A project part of whose listing the OSF refused, also "
        'when asked again, is named there too (`reason` "refused by the OSF" in '
        "`partial_repos`, `listing_short` TRUE in `ownership`). A Dryad dataset or LDbase "
        "project whose host could not list every file is named in `partial_repos` with the "
        '`reason` "listing incomplete".',
        "max_file_size,max_download_size": "the download limits, in MB, for ResearchBox boxes, which "
        "are listed by downloading them (defaults 100 and 500, as in data_check and code_check). "
        "With a ResearchBox API key only the smallest files up to `max_download_size` are "
        "downloaded, none over `max_file_size`; without a key a box larger than "
        "`max_download_size` is not downloaded. See [rbox_file_download()].",
        "check_ownership": "if TRUE (default), filter out linked deposits that ownership rules "
        "classify as other people's work (`others_*`), the authors' earlier work "
        "(`own_earlier_*`), or preregistrations/protocols without data or code (moving their "
        "files to `table_not_checked`). Set FALSE when checking a standalone repository URL "
        "without a paper (as the repository apps and external data-package modules do) so "
        "every text-linked deposit is kept as `own_this`. Downstream modules (`data_check`, "
        "`code_check`, `reproducibility_check`) re-run `repo_check` with its defaults if "
        "called without prior `repo_check` output, so pass the `repo_check` result to them "
        "when using `check_ownership = FALSE`.",
        "resolve_unknown_dois": "if TRUE, use [unknown_doi_links()] to find additional deposits "
        "through DOIs in the text. Default FALSE.",
        "datacite_reverse": "if TRUE, use [datacite_related_deposits()] to find datasets and "
        "software linked to this paper in DataCite. Default FALSE. A link alone does not "
        "establish ownership. When the evidence is insufficient, `ownership` and "
        "`ownership_group` are `unconfirmed` and the files are set aside. Both lookups respect "
        "`local_only` and `skip_on_api_limit`. Failures appear in the report and in "
        "`lookup_errors` with `paper_id`, `doi`, `lookup` and `repo_error`.",
        "llm": "whether this check may use the language model (TRUE or FALSE). The default "
        "copies the global setting `llm_use()`; give TRUE or FALSE to set it for this check "
        "only. A check that this check starts itself gets the same value",
    },
)
def repo_check(
    paper: Any,
    local_path: str | os.PathLike[str] | Sequence[str] | None = None,
    local_only: bool = False,
    peek_zips: bool = True,
    cache: bool = False,
    osf_max_requests: float = 50,
    model: str | None = None,
    params: Mapping[str, Any] | None = None,
    skip_on_api_limit: bool = False,
    references: bool = True,
    max_file_size: float = 100,
    max_download_size: float = 500,
    check_ownership: bool = True,
    resolve_unknown_dois: bool = False,
    datacite_reverse: bool = False,
    llm: bool | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """Port of ``inst/modules/repo_check.R::repo_check()``.

    Lists the files of every repository the paper(s) link, plus any
    *local_path* folders (*local_only* skips the online repositories), and
    reports on their documentation, archives and naming. *model* defaults to
    :func:`~metacheck.llm_model` and, like *params*, is only used for study
    grouping when ``llm_use(TRUE)``. *cache* also reuses zip listings
    peeked before, and *skip_on_api_limit* skips a zip whose host's rate limit
    is exhausted instead of waiting for its reset.

    *osf_max_requests* is the largest number of requests to the OSF for listing the components
    and folders of one OSF project (default 50; ``math.inf`` for no limit). The OSF needs one
    request per folder, and a project with many components or folders, or one the OSF answers
    slowly for, can take an hour to list in full. A project that reaches the limit is listed in
    part: it is named in ``partial_repos`` and in the report. With *cache*, the next run goes on
    where the listing stopped (see :func:`~metacheck.osf_info`).

    With *references* (the default), the data and code deposits cited only in the reference list
    are looked up too, to tell whose deposit each one is (``ownership``); one that is the
    authors' own for this paper is checked like a link in the text (``summary_table$ref_own``).

    *max_file_size* and *max_download_size* are the download limits, in MB, for ResearchBox
    boxes, which are listed by downloading them (defaults 100 and 500, as in data_check and
    code_check). With a ResearchBox API key only the smallest files up to *max_download_size*
    are downloaded, none over *max_file_size*; without a key a box larger than
    *max_download_size* is not downloaded. See :func:`~metacheck.rbox_file_download`.

    Listing needs no API key. Dryad, however, needs one to download file
    contents (:func:`~metacheck.dryad_pat` or :func:`~metacheck.dryad_auth`),
    which data_check and code_check do: the first Dryad lookup without a key
    says so once per session. A Dryad file row carries ``repo_size``, the
    dataset's own total size, with which ``download_repo_files()`` sizes the
    dataset's zip.
    """
    if not (
        isinstance(check_ownership, bool)
        or (
            type(check_ownership).__module__ == "numpy"
            and type(check_ownership).__name__ == "bool_"
        )
    ):
        raise ValueError("`check_ownership` must be TRUE or FALSE.")
    check_own = bool(check_ownership)

    from metacheck import http
    from metacheck.archives import _tick
    from metacheck.utils import pb as make_pb

    # R: pb(NA, "(:spin) :what"), finished by on.exit() (a no-op unless verbose())
    bar = make_pb(None, "(:spin) :what")
    _tick(bar, "Starting Repo Check")
    try:
        with http._request_session():
            return _repo_check(
                paper,
                local_path,
                local_only,
                peek_zips,
                cache,
                model,
                params,
                bar,
                skip_on_api_limit,
                osf_max_requests,
                max_file_size,
                max_download_size,
                references=references,
                check_ownership=check_own,
                resolve_unknown_dois=resolve_unknown_dois,
                datacite_reverse=datacite_reverse,
            )
    finally:
        _tick(bar, "Repo Check Complete")
        with contextlib.suppress(Exception):  # a progress display must never break a run
            bar.terminate()


def _repo_check(
    paper: Any,
    local_path: str | os.PathLike[str] | Sequence[str] | None,
    local_only: bool,
    peek_zips: bool,
    cache: bool,
    model: str | None,
    params: Mapping[str, Any] | None,
    bar: Any,
    skip_on_api_limit: bool = False,
    osf_max_requests: float = 50,
    max_file_size: float = 100,
    max_download_size: float = 500,
    references: bool = True,
    records_only: bool = False,
    check_ownership: bool = True,
    resolve_unknown_dois: bool = False,
    datacite_reverse: bool = False,
) -> dict[str, Any]:
    """The body of :func:`repo_check` (*bar* is the module's progress spinner).

    *records_only* is set only by the lookup of the deposits cited in the reference list
    (:func:`_own_references`): an OSF project is read as its record alone, not its components,
    file lists and folders, and no README is read. Whose deposit a reference is did not depend on
    either (metacheck #634), and they were more than half of that lookup's requests.
    """
    from metacheck.archives.datacite import _repo_lookup, _repo_report_lookups
    from metacheck.papers.tables import as_paper_list
    from metacheck.papers.tables import paper_id as paper_ids

    params = dict(params or {})
    if isinstance(local_path, os.PathLike):
        local_path = os.fspath(local_path)

    def pids() -> list[Any]:
        # paper = None (code_check()'s "local files only") has one paper of
        # unknown id; R stops in paper_id(NULL) (UPSTREAM_ISSUES U78)
        if paper is None:
            return [None]
        # an empty paper (paper()) has no info row, so paper_id() has no id for
        # it: its own id then (an empty paper list has none)
        return list(paper_ids(paper)) or [p.paper_id for p in as_paper_list(paper)]

    def first_pid() -> Any:
        # an empty paper list has no paper: rows added for it (a local folder)
        # get an NA paper_id; R's paper_id(paper)[[1]] stops with "subscript out
        # of bounds" there and for paper() (UPSTREAM_ISSUES U79)
        ids = pids()
        return ids[0] if ids else None

    # get repository links ----
    # an empty paper list has no links (R's link tables for it lack `href`, U79)
    found: dict[str, pd.DataFrame] = {}
    if local_only is True or paper is None or len(as_paper_list(paper)) == 0:
        repos = rc.Repos(rc.empty_links())
    else:
        links, fs_links, found = rc.collect_links(paper)
        # Damage from reading the PDF: a link in a security wrapper, two links run together, a
        # home page alone, a link cut inside a name beside its longer form; then a link that a
        # space split, with the rest after it in the text, is replaced by the joined form when
        # only that form exists (metacheck/archives/link_versions.py, #634).
        from metacheck.archives import _tick
        from metacheck.archives.link_versions import _repo_links_joined, _repo_links_tidy

        # A repository named in a sentence without a link (the registry finder, metacheck #755)
        # stands under its home page, which the tidying would take for no repository.
        is_reg = links["repo_type"].isin(["registry"]).to_numpy(dtype=bool)
        links = bind_rows(
            [_repo_links_tidy(links[~is_reg].reset_index(drop=True), paper), links[is_reg]]
        ).reset_index(drop=True)
        if len(links) > 0:
            _tick(bar, "Checking links that may be split")
            links = _repo_links_joined(links, paper)
        repos = rc.Repos(links)
        rc.flag_figshare_share_links(repos, fs_links)
    # Deposits found through DataCite (metacheck #786), only when asked for. A DOI in the text that
    # leads to one is a link in the text, with the sentence it stands in. One that only DataCite
    # links to the paper comes after the reference list, so that it replaces neither a citation
    # nor what the check says about it.
    lookup_errors: pd.DataFrame | None = None
    unknown_links: pd.DataFrame | None = None
    reverse_links: pd.DataFrame | None = None
    online = local_only is not True and paper is not None and len(as_paper_list(paper)) > 0
    if resolve_unknown_dois is True and online:
        unknown_links, lookup_errors = _repo_lookup(paper, repos.df, False, skip_on_api_limit)
        _add_links(repos, unknown_links)
    # the links as the paper gives them, for telling whose deposit each is (metacheck #634)
    # after the lookups below have changed `repos`
    own_links = (
        repos.df.loc[:, ["paper_id", "repo_url", "repo_type"]]
        .drop_duplicates()
        .reset_index(drop=True)
    )

    # links to file-sharing services (metacheck #660) ----
    # Google Drive, Dropbox, OneDrive and the like are not repositories: every such link gets a
    # warning and makes the light yellow. Their files are not read (see file_share_links()).
    file_share = _file_share_table(paper, local_only, pids)

    # deposits cited in the reference list (metacheck #634, #644) and the publisher's
    # supplementary files are independent lookups: run them concurrently when both apply.
    ref_rows: pd.DataFrame | None = None
    ref_checked = _str_frame(paper_id=[], repo_url=[])
    need_refs = references is True and local_only is not True and paper is not None
    need_supp = local_only is not True and paper is not None

    def _run_own_refs() -> pd.DataFrame | None:
        try:
            return _own_references(paper, own_links, cache, skip_on_api_limit, bar)
        except Exception:
            return None

    if need_refs and need_supp:
        from concurrent.futures import ThreadPoolExecutor
        from contextvars import copy_context

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_refs = pool.submit(copy_context().run, _run_own_refs)
            f_supp = pool.submit(copy_context().run, _supplement_table, paper, local_only, cache)
            ref_rows = f_refs.result()
            supp_files_tbl = f_supp.result()
    else:
        ref_rows = _run_own_refs() if need_refs else None
        supp_files_tbl = _supplement_table(paper, local_only, cache) if need_supp else None

    if need_refs and isinstance(ref_rows, pd.DataFrame) and len(ref_rows):
        from metacheck.archives.ownership import _own_key

        mine = ref_rows[(ref_rows["ownership"] == "own_this").fillna(False).to_numpy(dtype=bool)]
        have = set(
            zip(
                rc.vals(repos.df["paper_id"]),
                _own_key(rc.vals(repos.df["repo_url"])),
                strict=True,
            )
        )
        add: dict[tuple[Any, Any], tuple[Any, Any, Any]] = {}
        for p, u, t, k in zip(
            rc.vals(mine["paper_id"]),
            rc.vals(mine["repo_url"]),
            rc.vals(mine["repo_type"]),
            _own_key(rc.vals(mine["repo_url"])),
            strict=True,
        ):
            if (p, k) not in have:
                add.setdefault((p, k), (p, u, t))
        if add:
            rows = list(add.values())
            repos.add(
                rc.r_frame(
                    [
                        ("paper_id", [r[0] for r in rows], "string"),
                        ("repo_url", [r[1] for r in rows], "string"),
                        ("repo_type", [r[2] for r in rows], "string"),
                        ("repo_error", rc.NA_SCALAR, "string"),
                    ]
                )
            )
            ref_checked = _str_frame(paper_id=[r[0] for r in rows], repo_url=[r[1] for r in rows])

    if datacite_reverse is True and online:
        known = own_links
        if isinstance(ref_rows, pd.DataFrame) and len(ref_rows):
            known = bind_rows([own_links, ref_rows.loc[:, list(own_links.columns)]])
        reverse_links, failed = _repo_lookup(paper, known, True, skip_on_api_limit)
        lookup_errors = (
            failed if lookup_errors is None else bind_rows([lookup_errors, failed])
        ).reset_index(drop=True)
        added = _add_links(repos, reverse_links)
        if len(added):
            own_links = bind_rows([own_links, added]).reset_index(drop=True)

    # the publisher's supplementary files ----
    # A publisher's XML lists the files the publisher hosts with the article (the paper's
    # `supplement` table; metacheck.archives.supplements). They go through the listing as one
    # more place with files (repo_type "supplement", its address the article's DOI link), so
    # that they are classified like other files, and are taken out again before anything is
    # counted or judged: a publisher's page is not a repository. Added after the ownership
    # step, which is about deposits. A paper read from a PDF has no such table.
    if supp_files_tbl is not None:
        have_s = set(zip(rc.vals(repos.df["paper_id"]), rc.vals(repos.df["repo_url"]), strict=True))
        add_s = [
            (p, u)
            for p, u in dict.fromkeys(
                zip(
                    rc.vals(supp_files_tbl["paper_id"]),
                    rc.vals(supp_files_tbl["repo_url"]),
                    strict=True,
                )
            )
            if (p, u) not in have_s
        ]
        if add_s:
            repos.add(
                rc.repo_rows(
                    [p for p, _ in add_s], [u for _, u in add_s], "supplement", rc.NA_SCALAR
                )
            )

    # OSF projects whose listing stopped at `osf_max_requests`, and those part of whose listing
    # the OSF refused, also when asked again (`listing_short`, metacheck #681)
    osf_cut_urls: list[str] = []
    osf_short_urls: list[str] = []
    # the OSF's answer for the links and each registration's source project
    osf_out: dict[str, Any] = {}
    # the info tables of the deposits listed, not checked (sequence archives, CRAN, ICPSR)
    info_out: dict[str, Any] = {}
    osf_urls = repos.urls("osf")

    # get files ----
    if len(repos.df) > 0:
        file_named, meta_named = _online_listings(
            repos,
            cache,
            bar,
            first_pid,
            osf_max_requests,
            osf_cut_urls,
            osf_short_urls,
            max_file_size,
            max_download_size,
            osf_out=osf_out,
            info_out=info_out,
            records_only=records_only,
        )
    else:  # local_only, or no repository links: every platform's listing is empty
        file_named, meta_named = [("osf", rc.placeholder())], [("osf", rc.meta_frame())]
    reg_parent: dict[Any, str] = osf_out.get("reg_parent") or {}

    # Each OSF project's own title, description, category, dates and contributors, from the
    # listing osf_info() already made (no extra request; metacheck #634): for every OSF link the
    # paper gives, registrations included, for telling whose deposit each link is.
    osf_repo_urls = repos.urls("osf")
    osf_desc_all = _osf_desc_all(osf_urls, osf_repo_urls, osf_out.get("info"))
    meta_named = [
        (k, _osf_meta(m, osf_desc_all, osf_repo_urls) if k == "osf" else m) for k, m in meta_named
    ]

    local_files_df = rc.placeholder()
    if local_path is not None:
        local_files_df = rc.list_local(local_path)
        # a folder given twice is one repository
        paths = [local_path] if isinstance(local_path, str) else list(dict.fromkeys(local_path))
        pid = first_pid()
        repos.add(rc.repo_rows(rc.NA_SCALAR if pid is None else pid, paths, "local", rc.NA_SCALAR))

    # publications ----
    # A paper, book or thesis in a repository that also holds them (DSpace, EPrints, Zenodo and
    # the other Invenio installations) is not a deposit, and is ignored with its files
    # (metacheck #636, #637). Before the check below, so a paper whose only links are
    # publications has no repositories. Their records and files are kept for the ownership step
    # only, so `ownership` still says what each one is.
    pub: dict[str, Any] = {}
    file_parts, meta_parts = rc.drop_publications(
        repos, file_named, meta_named, pub, cache, skip_on_api_limit
    )
    pub_urls: list[Any] = pub.get("urls") or []
    pub_meta, pub_files = pub.get("meta"), pub.get("files")

    def own_ownership(meta: Any, files: Any) -> pd.DataFrame:
        return _own_ownership(
            paper,
            own_links,
            meta,
            files,
            osf_desc_all,
            pub_urls,
            ref_rows,
            unknown_links,
            reverse_links,
        )

    # no repos found ----
    if len(repos.df) == 0:
        return _repo_report_lookups(
            _no_repo_info(pids(), file_share, ownership=own_ownership(pub_meta, pub_files)),
            lookup_errors,
        )

    # file numbers and types ----
    all_files = bind_rows(
        [*file_parts, _supplement_listing(supp_files_tbl), local_files_df]
    ).reset_index(drop=True)
    repo_metadata = bind_rows(meta_parts).reset_index(drop=True)

    all_files, is_readme = _prepare_files(all_files, repos)
    listed_tars: list[str] = []
    if peek_zips is True and len(all_files) > 0:
        all_files, listed_tars = _peek_zips(all_files, cache, skip_on_api_limit)

    # files that do not belong in a repository ----
    all_files, useless_files = _split_useless(all_files)

    # preliminary classification ----
    all_files = _classify_files(all_files)

    # whose deposit is it (metacheck #634) ----
    # with the records and files of the publications set aside above, so their rows say what
    # they are
    own_files = all_files
    if isinstance(pub_files, pd.DataFrame) and len(pub_files):
        pub_cols = [
            c
            for c in ("repo_url", "file_name", "file_path", "file_url", "file_type")
            if c in pub_files.columns
        ]
        own_files = bind_rows([all_files, pub_files.loc[:, pub_cols]]).reset_index(drop=True)
    ownership = own_ownership(
        bind_rows([repo_metadata, *([pub_meta] if pub_meta is not None else [])]).reset_index(
            drop=True
        ),
        own_files,
    )
    # OSF projects listed only in part (`osf_max_requests`, `listing_cut`; or part of the
    # listing refused by the OSF, `listing_short`): what their row says about files describes
    # only the folders that were listed.
    if len(ownership):
        ownership["listing_cut"] = (
            ownership["repo_url"].isin(osf_cut_urls).fillna(False).astype("boolean")
        )
        ownership["listing_short"] = (
            ownership["repo_url"].isin(osf_short_urls).fillna(False).astype("boolean")
        )
    # a preregistration or protocol is not the paper's deposit (metacheck #747): it is set aside
    # below like a deposit that is not this paper's, unless data or code were reached through it
    from metacheck.archives.ownership import _own_keep_all, _own_not_this, _own_preregistrations

    ownership = _own_preregistrations(ownership, all_files, reg_parent)
    if check_ownership is False:
        ownership = _own_keep_all(ownership)
    # the links that were checked: those in the text, and the authors' own deposits cited in the
    # reference list (see above)
    ref_key = set(
        zip(rc.vals(ref_checked["paper_id"]), rc.vals(ref_checked["repo_url"]), strict=True)
    )
    own_cols = ["paper_id", "repo_url", "ownership", "ownership_group", "ownership_reason"]
    if len(ownership):
        is_text = [
            s in ("text", "datacite") or (s == "reference" and (p, u) in ref_key)
            for s, p, u in zip(
                rc.vals(ownership["source"]),
                rc.vals(ownership["paper_id"]),
                rc.vals(ownership["repo_url"]),
                strict=True,
            )
        ]
        own_text = ownership.loc[is_text, own_cols]
        own_text = own_text[~own_text.duplicated(subset=["paper_id", "repo_url"])].reset_index(
            drop=True
        )
    else:
        own_text = _str_frame(**{c: [] for c in own_cols})

    # deposits that are not this paper's (metacheck #648) ----
    # A deposit linked in the text that holds other people's work, or the authors' earlier work,
    # is listed (Whose Deposits) but not checked: its files leave `table`, which code_check,
    # data_check and, through code_check, reproducibility_check read, and they count toward
    # nothing here (files that do not belong, naming, READMEs, studies, the light). Its files
    # are kept in `table_not_checked`. A repository two papers link leaves the file list here
    # only when no paper counts it as its own; each paper's own rows are settled once paper_id
    # is attached below.
    not_this = _own_not_this(ownership, reg_parent)
    not_this_key = set(
        zip(rc.vals(not_this["paper_id"]), rc.vals(not_this["repo_url"]), strict=True)
    )
    linked_pids = rc.vals(repos.df["paper_id"])
    linked_urls = rc.vals(repos.df["repo_url"])
    set_aside_urls = {
        u
        for u in rc.unique(rc.vals(not_this["repo_url"]))
        if all(
            (p, u) in not_this_key
            for p, lu in zip(linked_pids, linked_urls, strict=True)
            if lu == u
        )
    }
    aside_files = rc.r_in(rc.vals(all_files["repo_url"]), set_aside_urls)
    files_not_checked = rc.take(all_files, aside_files).reset_index(drop=True)
    all_files = rc.take(all_files, [not a for a in aside_files]).reset_index(drop=True)
    if len(useless_files):
        useless_files = rc.take(
            useless_files,
            [not a for a in rc.r_in(rc.vals(useless_files["repo_url"]), set_aside_urls)],
        ).reset_index(drop=True)

    # preliminary study grouping ----
    all_files, roster_check, group_no_evidence = _group_studies(all_files, model, params, paper)

    # attach paper_id (a repository shared by several papers repeats its files)
    from metacheck.utils import left_join

    repo_keys = repos.df.loc[:, ["paper_id", "repo_url"]]
    all_files = left_join(all_files, repo_keys, by="repo_url")
    # the same for the files left out as useless, as their documentation says
    if len(useless_files) and "paper_id" not in useless_files.columns:
        useless_files = left_join(useless_files, repo_keys.drop_duplicates(), by="repo_url")
        useless_files = useless_files.loc[
            :, ["paper_id", *[c for c in useless_files.columns if c != "paper_id"]]
        ].reset_index(drop=True)
    if len(repo_metadata) > 0:
        repo_metadata = left_join(repo_metadata, repo_keys, by="repo_url")
        # whose deposit each link is (see "whose deposit is it" above)
        repo_metadata = left_join(repo_metadata, own_text, by=["paper_id", "repo_url"])
    else:
        repo_metadata = repo_metadata.copy()
        repo_metadata["paper_id"] = pd.Series([], dtype="string")

    # the deposits that are not this paper's, per paper (see "deposits that are not this
    # paper's" above): a repository another paper of a paper list counts as its own stayed in
    # the file list until here
    aside = [
        (p, u) in not_this_key
        for p, u in zip(rc.vals(all_files["paper_id"]), rc.vals(all_files["repo_url"]), strict=True)
    ]
    if any(aside):
        files_not_checked = bind_rows([files_not_checked, rc.take(all_files, aside)]).reset_index(
            drop=True
        )
        all_files = rc.take(all_files, [not a for a in aside]).reset_index(drop=True)
    repos.keep(
        [
            (p, u) not in not_this_key
            for p, u in zip(
                rc.vals(repos.df["paper_id"]), rc.vals(repos.df["repo_url"]), strict=True
            )
        ]
    )

    # the publisher's supplementary files: listed apart ----
    # Classified above like other files; from here on they are not among the repositories or
    # their files, so nothing below counts or judges them. A supplementary file that is also in
    # a repository of the paper is a copy: it is listed, and not checked a second time. The
    # others that can be downloaded are added to `table` at the end, for data_check and
    # code_check.
    is_supp_repo = repos.df["repo_type"].isin(["supplement"]).to_numpy(dtype=bool)
    supp_key = {
        (p, u)
        for p, u, s in zip(
            rc.vals(repos.df["paper_id"]), rc.vals(repos.df["repo_url"]), is_supp_repo, strict=True
        )
        if s
    }
    is_supp_file = [
        (p, u) in supp_key
        for p, u in zip(rc.vals(all_files["paper_id"]), rc.vals(all_files["repo_url"]), strict=True)
    ]
    supp_listed = rc.take(all_files, is_supp_file).reset_index(drop=True)
    all_files = rc.take(all_files, [not s for s in is_supp_file]).reset_index(drop=True)
    repos.keep(list(~is_supp_repo))
    supp = _supplement_split(supp_listed, all_files, supp_files_tbl)
    # supplementary files and nothing else (no repository, no archive, CRAN or ICPSR deposit --
    # these are still in `repos` here --, no local folder, no deposit set aside): as for a paper
    # without links to repositories
    if (
        is_supp_repo.any()
        and len(repos.df) == 0
        and len(all_files) == 0
        and len(files_not_checked) == 0
    ):
        return _repo_report_lookups(
            _no_repo_info(pids(), file_share, supp, ownership=own_ownership(pub_meta, pub_files)),
            lookup_errors,
        )

    # listed, not checked: sequence and expression archives, CRAN, ICPSR, re3data ----
    # (metacheck #660, #478, #755) GEO, the INSDC archives (SRA, ENA, DDBJ) and ArrayExpress keep
    # raw data such as sequencing reads, often hundreds of GB, in their own formats and without
    # READMEs; R packages on CRAN are checked by CRAN, and a package is not the paper's
    # analysis; the files of ICPSR and openICPSR cannot be read (their site answers automatic
    # requests with a browser check); the other repositories registered at re3data.org are not
    # read. The authors' own are listed with what their records say; others' are in Whose
    # Deposits. None is downloaded, and none changes the light.
    own_dep = _own_deposits(
        ownership, info_out, found.get("registry"), check_ownership=check_ownership
    )
    repos.keep(list(~repos.df["repo_type"].isin(rc.SET_ASIDE_TYPES).to_numpy(dtype=bool)))

    repo_sum = _summarise_repos(repos.df, all_files)

    # the deposits checked although the paper cites them only in its reference list (see
    # "deposits cited in the reference list")
    in_repos = set(zip(rc.vals(repo_sum["paper_id"]), rc.vals(repo_sum["repo_url"]), strict=True))
    ref_checked = rc.take(
        ref_checked,
        [
            (p, u) in in_repos
            for p, u in zip(
                rc.vals(ref_checked["paper_id"]), rc.vals(ref_checked["repo_url"]), strict=True
            )
        ],
    ).reset_index(drop=True)
    ref_text_line = None
    if len(ref_checked):
        n_rc = len(ref_checked)
        them = plural(n_rc, "it", "them")
        ref_text_line = (
            f"The paper cites {', '.join(_na_str(u) for u in rc.vals(ref_checked['repo_url']))} "
            f"only in its reference list; we checked {them} as the authors' deposit for this "
            f"paper. Linking {them} in the data availability statement as well makes {them} "
            "easier to find."
        )

    # deposits we did not check ----
    # one line per deposit with whose it is, and what an author can do when it is this paper's
    # after all; preregistrations and protocols are named apart (metacheck #747)
    nc = _not_checked_text(own_text, not_this_key, ownership)

    view_only = bind_rows([repos.osf_view_only, repos.rb_view_only]).reset_index(drop=True)
    report, summary, flags = _report(
        all_files,
        repo_sum,
        is_readme,
        roster_check,
        useless_files,
        listed_tars,
        repos.osf_view_only,
        repos.rb_view_only,
        repos.rb_not_public,
        osf_cut_urls,
        file_share,
        osf_short_urls,
        repos.symlinks,
        supp["text"],
        repos.host_short_urls,
        own={
            "ref_checked": ref_text_line,
            "deposits": own_dep,
            "not_checked": nc,
            "whose": [] if check_ownership is False else _whose_deposits(ownership),
        },
        check_ownership=check_ownership,
    )

    # traffic_light ----
    # Files that do not belong in a repository (useless_files) are something to
    # fix: red for a "problem" kind (TU/e's data managers require them removed
    # before a package is archived), yellow for a "suggestion" kind.
    green = (
        flags["zip_n"] == 0
        and flags["repo_no_readme"] == 0
        and not flags["roster"]
        and flags["n_naming_bad"] == 0
        and flags["n_closed_unreachable"] == 0
        and flags["n_unchecked"] == 0
        and flags["n_useless_suggestion"] == 0
        and flags["n_view_only"] == 0
    )
    # Every linked deposit holds other people's or the authors' earlier work, or is one that is
    # listed and not checked (a sequence archive, a CRAN package, ICPSR, a re3data repository):
    # there is nothing of this paper's to judge, as when no repository is linked. The same when
    # the only links are preregistrations or protocols (metacheck #747).
    if len(repo_sum) == 0 and (
        nc["n_reverse"] or nc["n_not_checked"] or nc["n_prereg"] or own_dep["n_own"]
    ):
        tl = "na"
    else:
        tl = "red" if flags["n_useless_problem"] > 0 else "green" if green else "yellow"
    # a link to a file-sharing service is something to fix (metacheck #660)
    if len(file_share) > 0 and tl in ("green", "na"):
        tl = "yellow"

    def own_counts(ids: Sequence[Any]) -> dict[str, list[int]]:
        def n_of(src: str, grp: str) -> list[int]:
            rows = (
                list(
                    zip(
                        rc.vals(ownership["paper_id"]),
                        rc.vals(ownership["source"]),
                        rc.vals(ownership["ownership_group"]),
                        strict=True,
                    )
                )
                if len(ownership)
                else []
            )
            return [sum(p == i and s == src and g == grp for p, s, g in rows) for i in ids]

        def per(df: pd.DataFrame) -> list[int]:
            got = rc.vals(df["paper_id"])
            return [sum(p == i for p in got) for i in ids]

        return {
            "repo_own": n_of("text", "own"),
            "repo_others": n_of("text", "others"),
            "ref_others": n_of("reference", "others"),
            "icpsr_own_n": per(own_dep["icpsr_own"]),
            "cran_own_n": per(own_dep["cran_own"]),
            "archive_own_n": per(own_dep["arch_own"]),
            "ref_own": per(ref_checked),
        }

    summary_table = _summary_table(
        repo_sum,
        all_files,
        flags,
        roster_check,
        view_only,
        file_share,
        pids(),
        supp["n_of"],
        own_counts,
    )
    summary_text = "".join(f"\n-  {s}" for s in summary)

    error_rows = repo_sum["repo_error"].notna().to_numpy(dtype=bool)
    # (with `paper_id`, as a paper list's run holds the repositories of every paper: code_check and
    # data_check name the ones with no files in their reports, metacheck #681)
    gated_cols = [
        c for c in ("paper_id", "repo_url", "repo_type", "repo_error") if c in repo_sum.columns
    ]
    gated_repos = repo_sum.loc[error_rows, gated_cols].reset_index(drop=True)

    result = {
        # with the publisher's supplementary files that can be downloaded and are not copies of a
        # repository's files, for data_check and code_check
        "table": bind_rows([all_files, supp["to_check"]]).reset_index(drop=True)
        if len(supp["to_check"])
        else all_files,
        # every supplementary file the publisher's XML lists: the columns of `table`, with
        # `copy_of` (the repository that holds the same file) and `page_url` (the page a reader
        # can get it from)
        "supplement_files": supp["files"],
        "summary_table": summary_table,
        "gated_repos": gated_repos,
        # the authors' own deposits in sequence and expression archives (GEO, SRA/ENA/DDBJ,
        # ArrayExpress): paper_id, accession, archive, repo_url. Listed, not in `table`.
        "archive_deposits": own_dep["arch_out"],
        # OSF projects listed only in part, because their listing stopped at `osf_max_requests`
        # or the OSF refused part of it: paper_id, repo_url, files_listed and reason ("request
        # limit", "refused by the OSF"). data_check and code_check warn that their files may be
        # missing from what they download, and name them in their reports (metacheck #681).
        "partial_repos": flags["partial_repos"],
        "naming_issues": flags["naming_issues_by_paper"],
        "repo_metadata": repo_metadata,
        # Whose deposit each link is (metacheck #634): one row per repository linked in the text
        # (source "text"), per deposit cited only in the reference list (source "reference") and
        # per deposit found through DataCite (source "datacite"), with `ownership`,
        # `ownership_group` and `ownership_reason`, and what the deposit's record and files showed.
        "ownership": ownership,
        # The files of the deposits linked in the text that hold other people's or the authors'
        # earlier work (metacheck #648), left out of `table` and so not checked by any module;
        # the same columns as `table`.
        "table_not_checked": files_not_checked,
        "roster_check": roster_check,
        "group_no_evidence": group_no_evidence,
        # Files that do not belong in a repository, left out of `table`: repo_url,
        # file_path, kind and severity ("problem" or "suggestion")
        "useless_files": useless_files,
        # Symbolic links of GitHub repositories, left out of `table` (metacheck #700): repo_url,
        # path, target (missing when it could not be read) and broken
        "symlinks": repos.symlinks,
        # Private OSF projects and ResearchBox boxes whose files were read through a
        # view-only or peer-review link in the paper: paper_id, repo_url (the link)
        # and project (its plain address)
        "view_only": view_only,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
    return _repo_report_lookups(result, lookup_errors)


# ---------------------------------------------------------------------------
# whose deposit is each link (metacheck #634; archives/ownership.py)
# ---------------------------------------------------------------------------


def _str_frame(**cols: Sequence[Any]) -> pd.DataFrame:
    """A table of text columns (R ``data.frame()`` of character vectors)."""
    return pd.DataFrame({k: pd.Series(list(v), dtype="string") for k, v in cols.items()})


def _osf_desc_all(
    osf_urls: Sequence[str], osf_repo_urls: Sequence[str], info: Any
) -> pd.DataFrame | None:
    """Each OSF link's own title, description, category, dates and contributors.

    From the listing ``osf_info()`` already made (no extra request; metacheck #634), for every
    OSF link the paper gives, registrations included: *osf_urls* are the links before the
    registrations were replaced by their projects, *osf_repo_urls* those after. ``None`` when
    the OSF gave nothing.
    """
    from metacheck.archives.osf import osf_check_id
    from metacheck.utils import _col_chr, _meta_text

    if not (
        len(osf_urls) and isinstance(info, pd.DataFrame) and len(info) and "osf_id" in info.columns
    ):
        return None
    otype = _col_chr(info, "osf_type")
    own = rc.take(info, [t in ("nodes", "registrations", "preprints") for t in otype])
    own = own[~own["osf_id"].duplicated()].reset_index(drop=True)
    desc_urls = rc.unique([*osf_urls, *osf_repo_urls])

    def bare(u: str) -> str | None:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                got = osf_check_id([u])
        except Exception:
            return None
        i = got[0] if isinstance(got, list | tuple) else got
        return None if rc._na(i) else re.sub(r"[?/].*$", "", str(i), flags=re.S).lower()

    at: dict[str, int] = {}
    for j, i in enumerate(_col_chr(own, "osf_id")):
        if i is not None:
            at.setdefault(i.lower(), j)
    k = [None if (b := bare(u)) is None else at.get(b) for u in desc_urls]

    def col(name: str) -> list[str | None]:
        values = _col_chr(own, name)
        return [None if j is None else values[j] for j in k]

    def cut(values: list[str | None]) -> list[str | None]:
        return [None if v is None else v[:10] for v in values]

    registered, created = col("date_registered"), col("date_created")
    return _str_frame(
        repo_url=desc_urls,
        title=col("name"),
        description=[None if v is None else _meta_text(v) for v in col("description")],
        category=col("category"),
        osf_type=col("osf_type"),
        # a registration's template, for telling a preregistration from a deposit (#747)
        template=col("template"),
        creators=col("contributors"),
        creator_orcids=col("contributor_orcids"),
        published=cut(
            [a if a is not None else b for a, b in zip(registered, created, strict=True)]
        ),
        updated=cut(col("date_modified")),
        # the contributors' own family names, and how many there are: the OSF names only the
        # first 10 (#682). For the ownership step only, not for repo_metadata.
        creator_families=col("contributor_families"),
        n_creators=col("n_contributors"),
    )


def _osf_meta(
    osf_meta: pd.DataFrame, osf_desc_all: pd.DataFrame | None, osf_repo_urls: Sequence[str]
) -> pd.DataFrame:
    """The OSF rows of ``repo_metadata``: the licence rows with each project's description."""
    from metacheck.utils import left_join

    if not len(osf_repo_urls) or osf_desc_all is None:
        return osf_meta
    at: dict[Any, int] = {}
    for j, u in enumerate(rc.vals(osf_desc_all["repo_url"])):
        at.setdefault(u, j)
    keep = [
        c for c in osf_desc_all.columns if c not in ("creator_families", "n_creators", "template")
    ]
    rows = [at.get(u) for u in osf_repo_urls]
    desc = pd.DataFrame(
        {
            c: pd.Series(
                [None if j is None else rc.vals(osf_desc_all[c])[j] for j in rows], dtype="string"
            )
            for c in keep
        }
    )
    desc["repo_url"] = pd.Series(list(osf_repo_urls), dtype="string")
    if len(osf_meta) > 0:
        return left_join(osf_meta, desc, by="repo_url")
    return pd.concat([_str_frame(doi=[None] * len(desc), license=[None] * len(desc)), desc], axis=1)


def _add_links(repos: rc.Repos, links: pd.DataFrame | None) -> pd.DataFrame:
    """Add deposits found through DataCite to *repos*; returns the rows added (R: ``rename()``)."""
    if links is None:
        links = _str_frame(paper_id=[], href=[], repo_type=[])
    add = links.loc[:, ["paper_id", "href", "repo_type"]].rename(columns={"href": "repo_url"})
    if len(add):
        repos.add(add.assign(repo_error=pd.Series(pd.NA, index=add.index, dtype="string")))
    return add


def _mark_datacite(x: pd.DataFrame, reverse_links: pd.DataFrame) -> None:
    """Mark the rows of *x* that only DataCite links to the paper, in place.

    Their title and type are DataCite's where the host gave none. Whose work they are is left to
    the rules, which see the same facts of the host as for any link.
    """
    at: dict[Any, int] = {}
    for i, k in enumerate(
        zip(rc.vals(reverse_links["paper_id"]), rc.vals(reverse_links["href"]), strict=True)
    ):
        at.setdefault(k, i)
    rows = [at.get(k) for k in zip(rc.vals(x["paper_id"]), rc.vals(x["repo_url"]), strict=True)]

    def given(col: str) -> list[Any]:
        values = rc.vals(reverse_links[col])
        return [None if i is None else values[i] for i in rows]

    x["source"] = pd.Series(["text" if i is None else "datacite" for i in rows], dtype="string")
    x["datacite_relation"] = pd.Series(given("relation"), dtype="string")
    for col, other in (("dep_title", "title"), ("dep_type", "resource_type")):
        has = rc.vals(x[col]) if col in x.columns else [None] * len(x)
        x[col] = pd.Series(
            [o if rc._na(h) else h for h, o in zip(has, given(other), strict=True)], dtype="string"
        )


def _own_ownership(
    paper: Any,
    own_links: pd.DataFrame,
    meta: Any,
    files: Any,
    osf_desc: Any,
    publications: Sequence[Any],
    ref_rows: pd.DataFrame | None,
    unknown_links: pd.DataFrame | None = None,
    reverse_links: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """R's ``own_ownership()``: whose deposit each link in the text is, with the reference rows.

    The links in the text (*own_links*), with what this check learnt about each (*meta*, the
    deposits' records; *files*, their files; *osf_desc*, the OSF descriptions), and the citing
    sentences; a link ignored as a publication (*publications*) is not a deposit. The deposits
    cited in the reference list (*ref_rows*) follow. *unknown_links* are the links found by
    resolving a DOI in the text, *reverse_links* those only DataCite gives (source "datacite").
    """
    from metacheck._r import bind_rows
    from metacheck.archives.ownership import (
        _own_classify,
        _own_facts,
        _own_mark_publications,
        _own_text_context,
        _paper_of,
    )
    from metacheck.utils import left_join

    x = _own_facts(paper, own_links, meta, files, osf_desc)
    x["source"] = pd.Series(["text"] * len(x), dtype="string")
    if reverse_links is not None and len(reverse_links):
        _mark_datacite(x, reverse_links)
    if len(x):
        pids = rc.vals(own_links["paper_id"])
        urls = rc.vals(own_links["repo_url"])
        parts = []
        for pid in rc.unique(pids):
            ctx = _own_text_context(
                _paper_of(paper, pid),
                rc.unique(u for p, u in zip(pids, urls, strict=True) if p == pid),
                None
                if unknown_links is None
                else unknown_links[(unknown_links["paper_id"] == pid).fillna(False)],
            )
            ctx.insert(0, "paper_id", pd.Series([pid] * len(ctx), dtype="string"))
            parts.append(ctx)
        ctx = bind_rows(parts).reset_index(drop=True)
        ctx = ctx[~ctx.duplicated(subset=["paper_id", "repo_url"])].reset_index(drop=True)
        x = left_join(x, ctx, by=["paper_id", "repo_url"])
    out: pd.DataFrame = _own_mark_publications(_own_classify(paper, x), list(publications))
    if "datacite_relation" in out.columns:
        out["ownership_reason"] = pd.Series(
            [
                f"DataCite ({r}) — {why}" if src == "datacite" else why
                for src, r, why in zip(
                    rc.vals(out["source"]),
                    rc.vals(out["datacite_relation"]),
                    rc.vals(out["ownership_reason"]),
                    strict=True,
                )
            ],
            dtype="string",
            index=out.index,
        )
    if isinstance(ref_rows, pd.DataFrame) and len(ref_rows):
        out = bind_rows([out, ref_rows]).reset_index(drop=True) if len(out) else ref_rows
    first = [
        "paper_id",
        "source",
        "repo_url",
        "repo_type",
        "ownership",
        "ownership_group",
        "ownership_reason",
    ]
    cols = [c for c in first if c in out.columns] + [
        c for c in out.columns if c not in first and c != "readme"
    ]
    return out.loc[:, cols].reset_index(drop=True)


_OWN_INNER_DROP = (
    "paper_id",
    "repo_url",
    "repo_type",
    "source",
    "context",
    "sections",
    "cites_others",
    "cites_own",
    "ownership",
    "ownership_group",
    "ownership_reason",
)


def _own_references(
    paper: Any, own_links: pd.DataFrame, cache: bool, skip_on_api_limit: bool, bar: Any
) -> pd.DataFrame | None:
    """R's ``own_references()``: the deposits cited only in the reference list (#634, #644).

    Each is looked up with this same check, its records only (no OSF file listings or READMEs,
    no zip peeks), and classified like a link in the text, with the reference's text in place of
    the citing sentence.
    """
    from metacheck._r import bind_rows
    from metacheck.archives import _tick
    from metacheck.archives.ownership import (
        _own_classify,
        _own_key,
        _own_mark_publications,
        _own_preprint_link,
        _own_pub_reason,
        _own_reference_links,
        _own_reference_paper,
        _paper_of,
    )
    from metacheck.papers.tables import paper_id as paper_ids

    parts = []
    link_pids, link_urls = rc.vals(own_links["paper_id"]), rc.vals(own_links["repo_url"])
    for pid in rc.unique(paper_ids(paper)):
        p = _paper_of(paper, pid)
        try:
            refl = _own_reference_links(
                p, exclude=[u for q, u in zip(link_pids, link_urls, strict=True) if q == pid]
            )
        except Exception:
            refl = None
        if refl is None or not len(refl):
            continue
        ref_urls = rc.vals(refl["repo_url"])
        pre = _own_preprint_link(ref_urls, rc.vals(refl["ref_text"]))
        inner: dict[str, Any] | None = None
        x = _str_frame(
            paper_id=[pid] * len(refl), repo_url=ref_urls, repo_type=rc.vals(refl["repo_type"])
        )
        if not all(pre):
            todo = [u for u, q in zip(ref_urls, pre, strict=True) if not q]
            n = len(todo)
            _tick(bar, f"Looking up {n} deposit{plural(n)} cited in the reference list")
            try:
                inner = _repo_check(
                    _own_reference_paper(pid, todo),
                    None,
                    False,
                    False,
                    cache,
                    None,
                    {},
                    bar,
                    skip_on_api_limit,
                    references=False,
                    records_only=True,
                )
            except Exception:
                inner = None
            facts = (inner or {}).get("ownership")
            if isinstance(facts, pd.DataFrame) and len(facts):
                at: dict[Any, int] = {}
                for j, key in enumerate(_own_key(rc.vals(facts["repo_url"]))):
                    if key is not None:
                        at.setdefault(key, j)
                k = [
                    None if (q or key is None) else at.get(key)
                    for key, q in zip(_own_key(ref_urls), pre, strict=True)
                ]
                for cc in facts.columns:
                    if cc in _OWN_INNER_DROP:
                        continue
                    values = facts[cc].tolist()
                    x[cc] = pd.Series(
                        [None if j is None or rc._na(values[j]) else values[j] for j in k],
                        dtype=facts[cc].dtype,
                    )
                # an OSF project read as its record alone: its files are unknown, not absent
                is_osf = [t == "osf" for t in rc.vals(x["repo_type"])]
                for cc in (
                    "n_files",
                    "listed",
                    "has_data",
                    "has_code",
                    "pkg_layout",
                    "file_paper_words",
                ):
                    if cc in x.columns and any(is_osf):
                        x[cc] = x[cc].mask(pd.Series(is_osf, index=x.index))
                im = (inner or {}).get("repo_metadata")
                if isinstance(im, pd.DataFrame) and len(im) and "readme" in im.columns:
                    at_m: dict[Any, int] = {}
                    for j, key in enumerate(_own_key(rc.vals(im["repo_url"]))):
                        if key is not None:
                            at_m.setdefault(key, j)
                    readme = rc.vals(im["readme"])
                    x["readme"] = pd.Series(
                        [
                            None if key is None or at_m.get(key) is None else readme[at_m[key]]
                            for key in _own_key(ref_urls)
                        ],
                        dtype="string",
                    )
        x["source"] = pd.Series(["reference"] * len(x), dtype="string")
        for cc in (
            "bib_id",
            "ref_text",
            "ref_authors",
            "ref_year",
            "ref_title",
            "citing",
            "citing_sections",
        ):
            if cc in refl.columns:
                x[cc] = refl[cc].reset_index(drop=True)
        # a deposit the inner check ignored as a publication is not a deposit
        own_inner = (inner or {}).get("ownership")
        inner_pub = (
            [
                u
                for u, r in zip(
                    rc.vals(own_inner["repo_url"]),
                    rc.vals(own_inner["ownership_reason"]),
                    strict=True,
                )
                if r == _own_pub_reason
            ]
            if isinstance(own_inner, pd.DataFrame) and len(own_inner)
            else []
        )
        parts.append(_own_mark_publications(_own_classify(paper, x), inner_pub))
    return bind_rows(parts).reset_index(drop=True) if parts else None


_ARCH_TYPES = ("geo", "ena", "arrayexpress")


def _own_rows(
    ownership: pd.DataFrame | None, types: Sequence[str], cols: Sequence[str]
) -> pd.DataFrame:
    """``unique(ownership[repo_type %in% types & ownership %in% "own_this", cols])``."""
    if (
        not isinstance(ownership, pd.DataFrame)
        or not len(ownership)
        or "repo_type" not in ownership.columns
    ):
        return _str_frame(**{c: [] for c in cols})
    hit = ownership["repo_type"].isin(list(types)).fillna(False) & (
        ownership["ownership"] == "own_this"
    ).fillna(False)
    return (
        ownership.loc[hit.to_numpy(dtype=bool), list(cols)].drop_duplicates().reset_index(drop=True)
    )


def _a_tag(urls: Sequence[Any], texts: Sequence[Any]) -> list[str]:
    """R ``sprintf("<a href='%s' target='_blank'>%s</a>", url, text)``."""
    return [
        f"<a href='{_na_str(u)}' target='_blank'>{_na_str(t)}</a>"
        for u, t in zip(urls, texts, strict=True)
    ]


def _own_deposits(
    ownership: pd.DataFrame | None,
    info: Mapping[str, Any],
    registry_found: Any,
    check_ownership: bool = True,
) -> dict[str, Any]:
    """The authors' own deposits that are listed, not checked (metacheck #660, #478, #755).

    Sequence and expression archives (GEO, SRA/ENA/DDBJ, ArrayExpress), R packages on CRAN,
    replication packages at ICPSR and other repositories registered at re3data.org: the paper's
    own (``own_this``) are listed with what their records say, each in a report section and a
    summary line. *info* holds the platforms' info tables (``seq_url``, ``cran_url``,
    ``icpsr_url``); *registry_found* is the registry finder's table.
    """
    from metacheck.archives.cran import _cran_pkg_of
    from metacheck.archives.icpsr import _icpsr_doi_of
    from metacheck.archives.seq import _seq_acc_of, seq_archive_size
    from metacheck.report.blocks import scroll_table

    standalone = check_ownership is False
    out: dict[str, Any] = {"report": [], "summary": []}
    arch_own = _own_rows(ownership, _ARCH_TYPES, ("paper_id", "repo_url", "repo_type"))
    cran_own = _own_rows(ownership, ("cran",), ("paper_id", "repo_url"))
    icpsr_own = _own_rows(ownership, ("icpsr",), ("paper_id", "repo_url"))
    registry_own = _own_rows(ownership, ("registry",), ("paper_id", "repo_url"))
    out.update(arch_own=arch_own, cran_own=cran_own, icpsr_own=icpsr_own, registry_own=registry_own)

    def lookup(tbl: Any, key_col: str, keys: Sequence[Any], col: str) -> list[Any]:
        if not isinstance(tbl, pd.DataFrame) or key_col not in tbl.columns:
            return [None] * len(keys)
        at: dict[Any, int] = {}
        for j, k in enumerate(rc.vals(tbl[key_col])):
            at.setdefault(k, j)
        values = rc.vals(tbl[col]) if col in tbl.columns else [None] * len(tbl)
        return [None if at.get(k) is None else values[at[k]] for k in keys]

    def cut120(values: list[Any]) -> list[Any]:
        return [None if rc._na(v) else str(v)[:120] for v in values]

    report_icpsr: list[Any] = []
    if len(icpsr_own):
        urls = rc.vals(icpsr_own["repo_url"])
        tbl = info.get("icpsr_url")
        doi = [_icpsr_doi_of(u) for u in urls]
        n_i = len(urls)
        icpsr_tbl = pd.DataFrame(
            {
                "Deposit": pd.Series(_a_tag(urls, doi), dtype="string"),
                "Title": pd.Series(cut120(lookup(tbl, "icpsr_url", urls, "title")), dtype="string"),
                "Published": pd.Series(
                    lookup(tbl, "icpsr_url", urls, "publication_date"), dtype="string"
                ),
            }
        )
        icpsr_lead = (
            f"This check includes {plural(n_i, 'a replication package', f'{n_i} replication packages')} "
            "at ICPSR (openICPSR, which holds the AEA Data and Code Repository)."
            if standalone
            else f"The paper's replication {plural(n_i, 'package is', 'packages are')} at ICPSR "
            "(openICPSR, which holds the AEA Data and Code Repository)."
        )
        report_icpsr = [
            "#### Replication packages at ICPSR",
            f"{icpsr_lead} "
            f"We list {plural(n_i, 'it', 'them')}, but cannot check {plural(n_i, 'its', 'their')} "
            "files: ICPSR's site does not allow automatic downloads.",
            scroll_table(icpsr_tbl, maxrows=10),
        ]
        out["summary_icpsr"] = (
            f"This check includes {plural(n_i, 'a replication package', f'{n_i} replication packages')} "
            f"at ICPSR ({', '.join(_na_str(d) for d in doi)}); we list {plural(n_i, 'it', 'them')} "
            f"but cannot check {plural(n_i, 'its', 'their')} files."
            if standalone
            else f"The paper's replication {plural(n_i, 'package is', 'packages are')} at ICPSR "
            f"({', '.join(_na_str(d) for d in doi)}); we list {plural(n_i, 'it', 'them')} but "
            f"cannot check {plural(n_i, 'its', 'their')} files."
        )

    report_registry: list[Any] = []
    if len(registry_own):
        pids, urls = rc.vals(registry_own["paper_id"]), rc.vals(registry_own["repo_url"])
        found = registry_found if isinstance(registry_found, pd.DataFrame) else None
        keys = [(p, u) for p, u in zip(pids, urls, strict=True)]
        if found is not None and len(found):
            fkeys = [
                (p, sub("[.,;:]+$", "", h) if not rc._na(h) else h)
                for p, h in zip(rc.vals(found["paper_id"]), rc.vals(found["href"]), strict=True)
            ]
            at: dict[Any, int] = {}
            for j, k in enumerate(fkeys):
                at.setdefault(k, j)
            idx = [at.get(k) for k in keys]
        else:
            idx = [None] * len(keys)

        def col(name: str) -> list[Any]:
            if found is None or name not in found.columns:
                return [None] * len(keys)
            values = rc.vals(found[name])
            return [None if j is None else values[j] for j in idx]

        reg_name, access = col("registry_name"), col("access")
        # An address a DOI led to was not among the links of the text: its name and access come
        # from the same registry.
        unnamed = [j for j, v in enumerate(reg_name) if rc._na(v)]
        if unnamed:
            from metacheck.archives.registry import _registry_match_hosts, _repo_registry

            reg = _repo_registry()
            for j, row in zip(
                unnamed, _registry_match_hosts([urls[j] for j in unnamed], reg), strict=True
            ):
                if row is not None:
                    reg_name[j], access[j] = reg["name"].iloc[row], reg["access"].iloc[row]
        reg_name = [u if rc._na(n) else n for n, u in zip(reg_name, urls, strict=True)]
        controlled = [
            (not rc._na(a)) and not grepl("open", str(a), ignore_case=True) for a in access
        ]
        named = [v is True for v in col("named")]
        n_r = len(urls)
        registry_tbl = pd.DataFrame(
            {
                "Repository": pd.Series(_a_tag(urls, reg_name), dtype="string"),
                "Found": pd.Series(
                    ["named in the text" if n else "linked" for n in named], dtype="string"
                ),
                "Access": pd.Series(
                    ["controlled access" if c else "open" for c in controlled], dtype="string"
                ),
            }
        )
        lead = plural(n_r, "links to or names a repository", "links to or names repositories")
        reg_lead = (
            f"This check includes {plural(n_r, 'a repository', 'repositories')} registered at "
            "re3data.org that metacheck does not read."
            if standalone
            else f"The paper {lead} registered at re3data.org that metacheck does not read."
        )
        text = (
            f"{reg_lead} "
            f"We list {plural(n_r, 'it', 'them')}, but cannot check {plural(n_r, 'its', 'their')} "
            f"files or whose deposit {plural(n_r, 'it is', 'each is')}."
        )
        if any(controlled):
            text += (
                " Data under controlled access cannot be opened; documentation should say how "
                "readers apply for them."
                if standalone
                else " Data under controlled access cannot be opened; the paper should say how "
                "readers apply for them."
            )
        report_registry = [
            "#### Repositories we recognise but cannot read",
            text,
            scroll_table(registry_tbl, maxrows=10),
        ]
        out["summary_registry"] = (
            f"This check includes {plural(n_r, 'a repository', 'repositories')} registered at "
            f"re3data.org ({', '.join(rc.unique(reg_name))}), which we list but cannot read."
            if standalone
            else f"The paper {lead} registered at re3data.org ({', '.join(rc.unique(reg_name))}), "
            "which we list but cannot read."
        )

    report_cran: list[Any] = []
    if len(cran_own):
        urls = rc.vals(cran_own["repo_url"])
        tbl = info.get("cran_url")
        pk = [_cran_pkg_of(u) for u in urls]
        n_c = len(urls)
        cran_tbl = pd.DataFrame(
            {
                "Package": pd.Series(_a_tag(urls, pk), dtype="string"),
                "Title": pd.Series(cut120(lookup(tbl, "cran_url", urls, "title")), dtype="string"),
                "Version": pd.Series(lookup(tbl, "cran_url", urls, "version"), dtype="string"),
                "Published": pd.Series(
                    lookup(tbl, "cran_url", urls, "publication_date"), dtype="string"
                ),
            }
        )
        cran_lead = (
            f"This check includes {plural(n_c, 'an R package', f'{n_c} R packages')} on CRAN."
            if standalone
            else f"The paper's own R {plural(n_c, 'package is', 'packages are')} on CRAN."
        )
        cran_what = "an analysis repository" if standalone else "the paper's analysis"
        report_cran = [
            "#### R packages on CRAN",
            f"{cran_lead} "
            f"We list {plural(n_c, 'it', 'them')}, but do not download or check "
            f"{plural(n_c, 'it', 'them')}: CRAN checks its packages, and a package is not "
            f"{cran_what}.",
            scroll_table(cran_tbl, maxrows=10),
        ]
        out["summary_cran"] = (
            f"This check includes {plural(n_c, 'an R package', f'{n_c} R packages')} on CRAN "
            f"({', '.join(_na_str(p) for p in pk)}), which we list but do not check."
            if standalone
            else f"The paper's own R {plural(n_c, 'package is', 'packages are')} on CRAN "
            f"({', '.join(_na_str(p) for p in pk)}), which we list but do not check."
        )

    report_archives: list[Any] = []
    arch_out = _str_frame(paper_id=[], accession=[], archive=[], repo_url=[])
    if len(arch_own):
        urls = rc.vals(arch_own["repo_url"])
        seq_all = info.get("seq_url")
        info_k = (
            seq_all[seq_all["seq_url"].isin(urls).fillna(False)].reset_index(drop=True)
            if isinstance(seq_all, pd.DataFrame) and "seq_url" in seq_all.columns
            else None
        )
        try:
            size = seq_archive_size(info_k) if info_k is not None else None
        except Exception:
            size = None
        acc = [_seq_acc_of(u) for u in urls]
        types = rc.vals(arch_own["repo_type"])

        def archive_name(t: Any, a: Any) -> str:
            if t == "geo":
                return "GEO"
            if t == "arrayexpress":
                return "ArrayExpress"
            s = "" if rc._na(a) else str(a)
            if re.match(r"^(PRJEB|ERP|ER|SAMEA)", s):
                return "ENA"
            if re.match(r"^(PRJDB|DRP|DR)", s):
                return "DDBJ"
            return "SRA / BioProject"

        names = [archive_name(t, a) for t, a in zip(types, acc, strict=True)]
        if isinstance(size, pd.DataFrame) and len(size):
            units = lookup(size, "seq_url", urls, "units")
            unit = lookup(size, "seq_url", urls, "unit")
            nbytes = lookup(size, "seq_url", urls, "bytes")
            held = [
                ""
                if rc._na(us)
                else f"{_na_str(us)} {_na_str(un)}"
                + ("" if rc._na(b) else f", {rc.format_object_size(float(b))}")
                for us, un, b in zip(units, unit, nbytes, strict=True)
            ]
        else:
            held = [""] * len(urls)
        arch_tbl = pd.DataFrame(
            {
                "Deposit": pd.Series(_a_tag(urls, acc), dtype="string"),
                "Archive": pd.Series(names, dtype="string"),
                "Title": pd.Series(
                    cut120(lookup(info_k, "seq_url", urls, "title"))
                    if info_k is not None
                    else [None] * len(urls),
                    dtype="string",
                ),
                "Holds": pd.Series(held, dtype="string"),
            }
        )
        n_a = len(urls)
        sets = plural(n_a, "a data set", f"{n_a} data sets")
        arch_lead = (
            f"This check includes {sets} in {plural(n_a, 'an archive', 'archives')} for sequence "
            "and expression data."
            if standalone
            else f"The paper deposited {sets} in {plural(n_a, 'an archive', 'archives')} for "
            "sequence and expression data."
        )
        report_archives = [
            "#### Sequence and expression archives",
            f"{arch_lead} We list them, but do not download them or check them as data and "
            "code: these archives keep raw data, such as sequencing reads, in their own formats.",
            scroll_table(arch_tbl, maxrows=10),
        ]
        arch_out = _str_frame(
            paper_id=rc.vals(arch_own["paper_id"]), accession=acc, archive=names, repo_url=urls
        )
        arch_out.attrs["standalone"] = standalone
        arch_summary_lead = (
            f"This check includes {sets}" if standalone else f"The paper deposited {sets}"
        )
        out["summary_archives"] = (
            f"{arch_summary_lead} in archives for sequence and expression data ("
            + "; ".join(f"{n}: {_na_str(a)}" for n, a in zip(names, acc, strict=True))
            + "), which we list but do not check."
        )
    out["arch_out"] = arch_out
    out["report"] = [*report_archives, *report_cran, *report_icpsr, *report_registry]
    out["n_own"] = len(arch_own) + len(cran_own) + len(icpsr_own) + len(registry_own)
    return out


_WHOSE_OF = {
    "own_earlier_data": "the authors' earlier data",
    "own_earlier_code": "the authors' earlier code",
    "others_data": "others' data",
    "others_code": "others' code",
}

_WHOSE = {
    "unconfirmed": "ownership unconfirmed",
    "own_this": "the authors', for this paper",
    **_WHOSE_OF,
    "not_data": "a publication, not a deposit",
    "preregistration": "a preregistration or protocol, not a deposit",
}


_CITED_IN = {"datacite": "DataCite", "text": "text"}


def _not_checked_text(
    own_text: pd.DataFrame, not_this_key: set[tuple[Any, Any]], ownership: pd.DataFrame
) -> dict[str, Any]:
    """The deposits linked in the text that we did not check, and the preregistrations (#648, #747).

    Those that only DataCite links to the paper (*ownership*, source "datacite") and that are not
    shown to be the authors' are named apart (#786).
    """
    from metacheck.report.blocks import link, scroll_table

    keys = list(zip(rc.vals(own_text["paper_id"]), rc.vals(own_text["repo_url"]), strict=True))
    # before repeated links are taken together, as another paper of the list can link the same
    # repository in its text
    reverse = (
        [
            (p, u)
            for p, u, s, o in zip(
                *(rc.vals(ownership[c]) for c in ("paper_id", "repo_url", "source", "ownership")),
                strict=True,
            )
            if s == "datacite" and o != "own_this"
        ]
        if len(ownership)
        else []
    )
    hit = [k in not_this_key and k not in reverse for k in keys]
    nc = rc.take(own_text, hit).reset_index(drop=True)
    nc = nc[~nc["repo_url"].duplicated()].reset_index(drop=True)
    is_pre = (nc["ownership"] == "preregistration").fillna(False).to_numpy(dtype=bool)
    prereg = nc[is_pre].reset_index(drop=True)
    nc = nc[~is_pre].reset_index(drop=True)
    out: dict[str, Any] = {
        "n_not_checked": len(nc),
        "n_prereg": len(prereg),
        "n_reverse": len(reverse),
    }
    out["summary_reverse"] = (
        "We set aside the following DataCite results because we could not confirm them as the "
        "authors' deposits for this paper. "
        + ", ".join(_na_str(u) for u in rc.unique(u for _, u in reverse))
        if reverse
        else None
    )
    out["summary_prereg"] = out["summary_not_checked"] = None
    out["report_prereg"] = out["report_not_checked"] = []
    if len(prereg):
        n = len(prereg)
        urls = rc.vals(prereg["repo_url"])
        out["summary_prereg"] = (
            f"We did not check {n} linked preregistration{plural(n)} or protocol{plural(n)} as a "
            f"deposit of data and code: {'; '.join(_na_str(u) for u in urls)}."
        )
        out["report_prereg"] = [
            "#### Preregistrations and protocols",
            "The paper links these pages as a preregistration or a study protocol, and no data or "
            "code file was reached through them, so we did not check them as the paper's "
            "repository (the table Whose Deposits gives the reason for each). The preregistration "
            "check reads preregistrations.",
            scroll_table(
                pd.DataFrame(
                    {
                        "Link": pd.Series(link(urls), dtype="string"),
                        "Why": pd.Series(rc.vals(prereg["ownership_reason"]), dtype="string"),
                    }
                ),
                maxrows=10,
            ),
        ]
    if len(nc):
        n = len(nc)
        urls = rc.vals(nc["repo_url"])
        whose = [_WHOSE_OF.get(o) for o in rc.vals(nc["ownership"])]
        out["summary_not_checked"] = (
            f"We did not check {n} linked deposit{plural(n)} that {'is' if n == 1 else 'are'} not "
            "this paper's own: "
            + "; ".join(f"{_na_str(u)} ({_na_str(w)})" for u, w in zip(urls, whose, strict=True))
            + "."
        )
        out["report_not_checked"] = [
            "#### Deposits we did not check",
            "The paper links these deposits, but the paper or the deposit itself shows that they "
            "hold other people's work or the authors' earlier work, so we did not check them as "
            "the data and code of this paper (the table Whose Deposits gives the reason for each). "
            "If one of them is where you shared the data or code of this paper, name this paper in "
            "it: its title or DOI in the deposit's description or README. Metacheck then checks it.",
            scroll_table(
                pd.DataFrame(
                    {
                        "Repository": pd.Series(link(urls), dtype="string"),
                        "Whose": pd.Series(whose, dtype="string"),
                        "Why": pd.Series(rc.vals(nc["ownership_reason"]), dtype="string"),
                    }
                ),
                maxrows=10,
            ),
        ]
    return out


def _whose_deposits(ownership: pd.DataFrame | None) -> list[Any]:
    """The report's Whose Deposits table (#634)."""
    from metacheck.report.blocks import link, scroll_table

    if not isinstance(ownership, pd.DataFrame) or not len(ownership):
        return []
    tbl = pd.DataFrame(
        {
            "Repository": pd.Series(link(rc.vals(ownership["repo_url"])), dtype="string"),
            "Cited in": pd.Series(
                [_CITED_IN.get(s, "reference list") for s in rc.vals(ownership["source"])],
                dtype="string",
            ),
            "Whose": pd.Series(
                [_WHOSE.get(o) for o in rc.vals(ownership["ownership"])], dtype="string"
            ),
            "Why": pd.Series(rc.vals(ownership["ownership_reason"]), dtype="string"),
        }
    )
    return ["#### Whose Deposits", scroll_table(tbl, maxrows=10)]


# ---------------------------------------------------------------------------
# listing
# ---------------------------------------------------------------------------


def _no_repo_info(
    ids: Sequence[Any],
    file_share: pd.DataFrame,
    supp: Mapping[str, Any] | None = None,
    ownership: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """The result for a paper without links to repositories (R: ``no_repo_info()``).

    *supp*: the publisher's supplementary files of such a paper (see :func:`_supplement_split`).
    *ownership*: whose deposit each link is (the publications ignored, the deposits cited in the
    reference list). The summary table has the columns a paper with repositories has (metacheck
    K-15); the deposits cited in the reference list are counted, as they are in ``ownership``.
    """
    n = len(ids)
    if ownership is None:
        ownership = _str_frame(
            paper_id=[], source=[], repo_url=[], repo_type=[], ownership=[], ownership_group=[]
        )
    own_rows = (
        list(
            zip(
                rc.vals(ownership["paper_id"]),
                rc.vals(ownership["source"]),
                rc.vals(ownership["ownership_group"]),
                strict=True,
            )
        )
        if len(ownership)
        else []
    )

    def n_own(src: str, grp: str) -> pd.Series:
        return pd.Series(
            [sum(p == i and s == src and g == grp for p, s, g in own_rows) for i in ids],
            dtype="Int64",
        )

    n_fs = len(file_share)
    zero = pd.Series([0] * n, dtype="Int64")
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series(ids, dtype="string"),
            "repo_n": pd.Series([0.0] * n, dtype="float64"),
            **{
                c: pd.Series([pd.NA] * n, dtype="boolean")
                for c in ("files_n", "files_data", "files_code", "files_readme", "files_zip")
            },
            "file_share_n": pd.Series(_file_share_n_of(file_share, ids), dtype="Int64"),
            "supplement_n": pd.Series(
                supp["n_of"](ids) if supp is not None else [0] * n, dtype="Int64"
            ),
            # the other columns a paper with repositories has, so that every paper's row has the
            # same columns
            "repo_unchecked": zero,
            "files_unknown": zero.copy(),
            "naming_issues": zero.copy(),
            "repo_own": n_own("text", "own"),
            "repo_others": n_own("text", "others"),
            "ref_others": n_own("reference", "others"),
            "icpsr_own_n": zero.copy(),
            "cran_own_n": zero.copy(),
            "archive_own_n": zero.copy(),
            "ref_own": zero.copy(),
            "repo_view_only": zero.copy(),
            "roster_mismatch": pd.Series([False] * n, dtype="boolean"),
        }
    )
    fs_report, fs_summary = _file_share_text(file_share) if n_fs > 0 else ([], None)
    info: dict[str, Any] = {
        # a link to a file-sharing service is something to fix (metacheck #660)
        "traffic_light": "yellow" if n_fs > 0 else "na",
        "summary_text": (
            "".join(f"\n-  {x}" for x in (_NO_REPOS, fs_summary)) if n_fs > 0 else _NO_REPOS
        ),
        "summary_table": summary_table,
        "ownership": ownership,
    }
    if n_fs > 0:
        info["report"] = [_NO_REPOS, *fs_report]
    if supp is not None:
        text = supp["text"]
        parts = [_NO_REPOS, *([fs_summary] if n_fs > 0 else []), text["summary"]]
        info["summary_text"] = "".join(f"\n-  {x}" for x in parts if x is not None)
        info["report"] = [_NO_REPOS, *(fs_report if n_fs > 0 else []), *(text["report"] or [])]
        info["supplement_files"] = supp["files"]
        # the files that can be downloaded, for data_check and code_check
        if len(supp["to_check"]):
            info["table"] = supp["to_check"]
    return info


def _supplement_table(paper: Any, local_only: bool, cache: bool) -> pd.DataFrame | None:
    """The paper's supplementary files (:func:`~metacheck.archives.supplements.supplement_files`),
    ``None`` for none, for ``local_only``, or where the lookup fails (R: ``tryCatch(..., error =
    NULL)``)."""
    from metacheck.archives.supplements import supplement_files

    if local_only is True or paper is None:
        return None
    try:
        tbl = supplement_files(paper, cache=cache)
    except Exception:
        return None
    return tbl if isinstance(tbl, pd.DataFrame) and len(tbl) else None


def _supplement_listing(tbl: pd.DataFrame | None) -> pd.DataFrame:
    """The files a publisher's XML lists with the article, as rows of the file table: each with
    its name, and with a download address when there is one (Wiley and SAGE refuse automatic
    downloads: such a file is listed and not downloaded)."""
    if tbl is None or not len(tbl):
        return rc.placeholder()
    files = pd.DataFrame(
        {
            "repo_url": pd.Series(rc.vals(tbl["repo_url"]), dtype="string"),
            "file_name": pd.Series(rc.vals(tbl["file_name"]), dtype="string"),
            "file_path": pd.Series(rc.vals(tbl["file_path"]), dtype="string"),
            "file_url": pd.Series(rc.vals(tbl["file_url"]), dtype="string"),
            "file_location": pd.Series([None] * len(tbl), dtype="string"),
            "file_size": pd.Series(
                [None if rc._na(v) else float(v) for v in rc.vals(tbl["file_size"])],
                dtype="float64",
            ),
        }
    )
    return rc.join_file_types(files)


def _supplement_split(
    supp_listed: pd.DataFrame, all_files: pd.DataFrame, tbl: pd.DataFrame | None
) -> dict[str, Any]:
    """The supplementary files taken out of the file table: ``files`` (each marked as a copy of
    a repository's file or not, with the page a reader can get it from), ``to_check`` (those
    with a download address of their own, or inside a zip that has one, that are not copies),
    ``text`` (the report section and summary sentence) and ``n_of`` (their number per paper)."""
    from metacheck.archives.supplements import _supplement_copies, _supplement_report

    files = _supplement_copies(supp_listed, all_files, tbl)
    files["repo_type"] = pd.Series(["supplement"] * len(files), dtype="string")
    if not len(files):
        files["page_url"] = pd.Series([], dtype="string")
        return {
            "files": files,
            "to_check": files,
            "text": {"summary": None, "report": None},
            "n_of": lambda ids: [0] * len(ids),
        }
    page: list[Any] = [None] * len(files)
    if len(files) and tbl is not None and "page_url" in tbl.columns:
        by_key: dict[tuple[Any, Any], Any] = {}
        for u, p, pg in zip(
            rc.vals(tbl["repo_url"]),
            rc.vals(tbl["file_path"]),
            rc.vals(tbl["page_url"]),
            strict=True,
        ):
            by_key.setdefault((u, p), pg)
        page = [
            by_key.get((u, None if rc._na(p) else str(sub(r"/.*$", "", p))))
            for u, p in zip(rc.vals(files["repo_url"]), rc.vals(files["file_path"]), strict=True)
        ]
    files["page_url"] = pd.Series(page, dtype="string")
    member = (
        [not rc._na(v) for v in rc.vals(files["archive_member"])]
        if "archive_member" in files.columns
        else [False] * len(files)
    )
    keep = [
        rc._na(c) and (not rc._na(u) or m)
        for c, u, m in zip(
            rc.vals(files["copy_of"]), rc.vals(files["file_url"]), member, strict=True
        )
    ]
    to_check = rc.take(files, keep).reset_index(drop=True)
    pids = [None if rc._na(v) else v for v in rc.vals(files["paper_id"])] if len(files) else []

    def n_of(ids: Sequence[Any]) -> list[int]:
        return [sum(1 for p in pids if p == (None if rc._na(i) else i)) for i in ids]

    return {"files": files, "to_check": to_check, "text": _supplement_report(files), "n_of": n_of}


def _file_share_table(paper: Any, local_only: bool, pids: Callable[[], list[Any]]) -> pd.DataFrame:
    """The links to file-sharing services: ``paper_id``, ``href``, ``service`` (R: ``file_share``).

    None for ``local_only``, and none where the lookup fails (R: ``tryCatch(..., error = NULL)``).
    """
    from metacheck.archives.file_share import _file_share_cited_only, file_share_links

    empty = pd.DataFrame(
        {
            "paper_id": pd.Series([], dtype="string"),
            "href": pd.Series([], dtype="string"),
            "service": pd.Series([], dtype="string"),
        }
    )
    if local_only is True:
        return empty
    try:
        fs = file_share_links(paper)
    except Exception:
        return empty
    if not isinstance(fs, pd.DataFrame) or len(fs) == 0:
        return empty
    fs = fs.copy()
    if "paper_id" not in fs.columns:
        ids = pids()
        fs["paper_id"] = pd.Series(
            [ids[0] if ids else None] * len(fs), index=fs.index, dtype="string"
        )
    fs = fs.reset_index(drop=True)
    # a link that stands only in the reference list, as a source the paper cites, is not where
    # the paper shares its data or code (metacheck #747)
    cited_only = _file_share_cited_only(paper, fs)
    return rc.take(fs, [not c for c in cited_only])


def _file_share_none() -> pd.DataFrame:
    return pd.DataFrame({"paper_id": pd.Series([], dtype="string")})


def _file_share_n_of(file_share: pd.DataFrame, ids: Sequence[Any]) -> list[int]:
    """R ``file_share_n_of()``: the number of file-sharing links of each paper (``%in%``: NA matches NA)."""
    have = [None if rc._na(v) else v for v in rc.vals(file_share["paper_id"])]
    return [sum(1 for h in have if h == (None if rc._na(i) else i)) for i in ids]


def _file_share_text(file_share: pd.DataFrame) -> tuple[list[str], str]:
    """The report block and the summary line for the links to file-sharing services."""
    n = len(file_share)
    services = rc.vals(file_share["service"])
    fs_list = "; ".join(
        f"{s}: {h}" for s, h in zip(services, rc.vals(file_share["href"]), strict=True)
    )
    report = [
        "#### File-sharing services",
        (
            f"The paper links to {plural(n, 'a file-sharing service', 'file-sharing services')} "
            f"({fs_list}). Such services are not repositories: files can be changed or deleted at "
            "any time, they get no DOI, and the link stops working when the account is closed. "
            "Share data and code in a stable repository such as Zenodo."
        ),
    ]
    summary = (
        f"The paper links to "
        f"{plural(n, 'a file-sharing service', f'{n} file-sharing services')} "
        f"({', '.join(rc.unique(services))}), which "
        f"{plural(n, 'is not a repository', 'are not repositories')}; share data and code in a "
        "stable repository such as Zenodo."
    )
    return report, summary


def _online_listings(
    repos: rc.Repos,
    cache: bool,
    bar: Any,
    first_pid: Callable[[], Any],
    osf_max_requests: float = 50,
    osf_cut_urls: list[str] | None = None,
    osf_short_urls: list[str] | None = None,
    max_file_size: float = 100,
    max_download_size: float = 500,
    osf_out: dict[str, Any] | None = None,
    info_out: dict[str, Any] | None = None,
    records_only: bool = False,
) -> tuple[list[tuple[str, pd.DataFrame]], list[tuple[str, pd.DataFrame]]]:
    """Every platform's ``(platform, file listing)`` and ``(platform, metadata)``, in R's order
    (for ``bind_rows()``).

    When two or more distinct repository platforms are linked, each active platform
    is queried concurrently on its own isolated ``Repos`` slice and merged back in
    exact R platform order so all outputs, row orders and metadata stay deterministic.

    *osf_out* receives the OSF's answer and the registrations' source projects (see
    :func:`~metacheck.modules._repo_check.list_osf`), *info_out* the info tables of the sequence
    archives, CRAN and ICPSR; *records_only* reads OSF projects as their records alone and no
    README."""
    from metacheck.archives import (
        cran,
        dataone,
        dataverse,
        dryad,
        figshare,
        fourtu,
        icpsr,
        mendeley,
        reshare,
        seq,
        zenodo,
    )

    osf_urls = repos.urls("osf")
    osf_ids = rc.vals(repos.df["paper_id"][(repos.df["repo_type"] == "osf").fillna(False)])
    osf_paper_id = osf_ids[0] if osf_ids else first_pid()
    seq_urls = list(dict.fromkeys(u for t in ("geo", "ena", "arrayexpress") for u in repos.urls(t)))

    # Ordered specs: (key, repo_types, urls, runner(sub_repos, urls))
    specs: list[
        tuple[
            str,
            tuple[str, ...],
            list[str],
            Callable[[rc.Repos, list[str]], tuple[pd.DataFrame, pd.DataFrame]],
        ]
    ] = [
        (
            "osf",
            ("osf",),
            osf_urls,
            lambda r, u: rc.list_osf(
                r,
                u,
                osf_paper_id,
                bar,
                cache,
                osf_max_requests,
                osf_cut_urls,
                osf_short_urls,
                osf_out,
                records_only,
            ),
        ),
        (
            "github",
            ("github",),
            repos.urls("github"),
            lambda r, u: rc.list_git(r, u, "github", cache, bar, records_only),
        ),
        (
            "gitlab",
            ("gitlab",),
            repos.urls("gitlab"),
            lambda r, u: rc.list_git(r, u, "gitlab", cache, bar, records_only),
        ),
        (
            "researchbox",
            ("researchbox",),
            repos.urls("researchbox"),
            lambda r, u: rc.list_researchbox(
                r,
                u,
                bar,
                cache,
                max_file_size=max_file_size,
                max_download_size=max_download_size,
            ),
        ),
        (
            "dspace",
            ("dspace",),
            repos.urls("dspace"),
            lambda r, u: rc.list_dspace(r, u, bar, cache),
        ),
        (
            "dspace7",
            ("dspace7",),
            repos.urls("dspace7"),
            lambda r, u: rc.list_dspace7(r, u, bar),
        ),
        (
            "zenodo",
            ("zenodo",),
            repos.urls("zenodo"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: zenodo.zenodo_info(u, pb=bar, cache=cache),
                "zenodo_url",
                rc.zenodo_row,
                "resource_type",
            ),
        ),
        (
            "dataverse",
            ("dataverse",),
            repos.urls("dataverse"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: dataverse.dataverse_info(u, cache=cache),
                "dataverse_url",
                rc.dataverse_row,
            ),
        ),
        (
            "figshare",
            ("figshare",),
            repos.urls("figshare"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: figshare.figshare_info(u, cache=cache),
                "figshare_url",
                rc.figshare_row,
            ),
        ),
        (
            "dryad",
            ("dryad",),
            repos.urls("dryad"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: dryad.dryad_info(u, cache=cache),
                "dryad_url",
                rc.dryad_row,
            ),
        ),
        (
            "reshare",
            ("reshare",),
            repos.urls("reshare"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: reshare.reshare_info(u, cache=cache),
                "reshare_url",
                rc.reshare_row,
            ),
        ),
        (
            "researchdata4tu",
            ("researchdata4tu",),
            repos.urls("researchdata4tu"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: fourtu.researchdata4tu_info(u, cache=cache),
                "researchdata4tu_url",
                rc.figshare_row,
            ),
        ),
        (
            "mendeley",
            ("mendeley",),
            repos.urls("mendeley"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: mendeley.mendeley_info(u, cache=cache),
                "mendeley_url",
                rc.mendeley_row,
            ),
        ),
        (
            "dataone",
            ("dataone",),
            repos.urls("dataone"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: dataone.dataone_info(u, cache=cache),
                "dataone_url",
                rc.dataone_row,
            ),
        ),
        (
            "ldbase",
            ("ldbase",),
            repos.urls("ldbase"),
            lambda r, u: rc.list_ldbase(r, u, bar, cache),
        ),
        (
            "ckan",
            ("ckan",),
            repos.urls("ckan"),
            lambda r, u: rc.list_ckan(r, u, bar, cache),
        ),
        (
            "seq",
            ("geo", "ena", "arrayexpress"),
            seq_urls,
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: rc._quiet(lambda: seq.seq_archive_info(u, pb=bar, cache=cache)),
                "seq_url",
                rc.zenodo_row,
                info_out=info_out,
            ),
        ),
        (
            "cran",
            ("cran",),
            repos.urls("cran"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: rc._quiet(lambda: cran.cran_info(u, pb=bar, cache=cache)),
                "cran_url",
                rc.zenodo_row,
                info_out=info_out,
            ),
        ),
        (
            "icpsr",
            ("icpsr",),
            repos.urls("icpsr"),
            lambda r, u: rc._api_listing(
                r,
                u,
                lambda: rc._quiet(lambda: icpsr.icpsr_info(u, pb=bar, cache=cache)),
                "icpsr_url",
                rc.zenodo_row,
                info_out=info_out,
            ),
        ),
    ]

    active_idx = [idx for idx, (_, _, urls, _) in enumerate(specs) if urls]
    results: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}

    if len(active_idx) <= 1:
        for key, _, urls, fn in specs:
            results[key] = fn(repos, urls) if urls else (rc.placeholder(), rc.meta_frame())
    else:
        from concurrent.futures import ThreadPoolExecutor
        from contextvars import copy_context

        # Tag original rows so per-platform slices merge back in exact original order.
        tagged_df = repos.df.copy()
        tagged_df["_row_id"] = pd.Series(range(len(tagged_df)), dtype="Int64")
        active_types = {t for idx in active_idx for t in specs[idx][1]}

        sub_repos_map: dict[str, rc.Repos] = {}
        sub_info_out: dict[str, dict[str, Any]] = {}
        for idx in active_idx:
            key, rtypes, _, _ = specs[idx]
            mask = tagged_df["repo_type"].isin(rtypes).fillna(False).to_numpy(dtype=bool)
            sub_repos_map[key] = rc.Repos(
                df=tagged_df.loc[mask].reset_index(drop=True),
                defer_warnings=True,
            )

        def _run_platform(idx: int) -> tuple[str, tuple[pd.DataFrame, pd.DataFrame]]:
            key, _, urls, fn = specs[idx]
            sub = sub_repos_map[key]
            if key in ("seq", "cran", "icpsr"):
                local_info: dict[str, Any] = {}
                sub_info_out[key] = local_info
                if key == "seq":
                    res = rc._api_listing(
                        sub,
                        urls,
                        lambda: rc._quiet(lambda: seq.seq_archive_info(urls, pb=bar, cache=cache)),
                        "seq_url",
                        rc.zenodo_row,
                        info_out=local_info,
                    )
                elif key == "cran":
                    res = rc._api_listing(
                        sub,
                        urls,
                        lambda: rc._quiet(lambda: cran.cran_info(urls, pb=bar, cache=cache)),
                        "cran_url",
                        rc.zenodo_row,
                        info_out=local_info,
                    )
                else:
                    res = rc._api_listing(
                        sub,
                        urls,
                        lambda: rc._quiet(lambda: icpsr.icpsr_info(urls, pb=bar, cache=cache)),
                        "icpsr_url",
                        rc.zenodo_row,
                        info_out=local_info,
                    )
                return key, res
            return key, fn(sub, urls)

        with ThreadPoolExecutor(max_workers=min(8, len(active_idx))) as pool:
            futs = [pool.submit(copy_context().run, _run_platform, idx) for idx in active_idx]
            for fut in futs:
                key, res = fut.result()
                results[key] = res

        for key, _, _, _ in specs:
            if key not in results:
                results[key] = (rc.placeholder(), rc.meta_frame())

        # Merge per-platform Repos mutations back into `repos` in exact R order.
        orig_cols = list(repos.df.columns)
        updated_by_id: dict[int, pd.DataFrame] = {}
        added_frames: list[pd.DataFrame] = []
        symlink_parts: list[pd.DataFrame] = []
        if repos.symlinks is not None and len(repos.symlinks) > 0:
            symlink_parts.append(repos.symlinks)

        for idx in active_idx:
            key = specs[idx][0]
            sub = sub_repos_map[key]
            sdf = sub.df
            if "_row_id" in sdf.columns:
                has_id = sdf["_row_id"].notna().to_numpy(dtype=bool)
                kept_rows = sdf.loc[has_id]
                for pos in range(len(kept_rows)):
                    rid = int(kept_rows["_row_id"].iloc[pos])
                    updated_by_id[rid] = kept_rows.iloc[[pos]][orig_cols]
                new_rows = sdf.loc[~has_id]
                if len(new_rows):
                    added_frames.append(new_rows[orig_cols])
            elif len(sdf):
                added_frames.append(sdf[orig_cols])

            if key == "osf" and len(sub.osf_view_only):
                repos.osf_view_only = sub.osf_view_only
            if key == "researchbox":
                if len(sub.rb_view_only):
                    repos.rb_view_only = sub.rb_view_only
                if sub.rb_not_public:
                    repos.rb_not_public = sub.rb_not_public
            if sub.symlinks is not None and len(sub.symlinks) > 0:
                symlink_parts.append(sub.symlinks)
            for k, v in sub.record_types.items():
                repos.record_types.setdefault(k, v)
            if sub.host_short_urls:
                repos.host_short_urls.extend(sub.host_short_urls)
            if info_out is not None and key in sub_info_out:
                info_out.update(sub_info_out[key])
            for w in sub.warnings_:
                warnings.warn(w, stacklevel=3)

        if symlink_parts:
            repos.symlinks = bind_rows(symlink_parts).reset_index(drop=True)

        merged_rows: list[pd.DataFrame] = []
        for row_i in range(len(tagged_df)):
            rtype = tagged_df["repo_type"].iloc[row_i]
            if rtype not in active_types:
                merged_rows.append(tagged_df.iloc[[row_i]][orig_cols])
            elif row_i in updated_by_id:
                merged_rows.append(updated_by_id[row_i])
        merged_rows.extend(added_frames)
        repos.df = (
            bind_rows(merged_rows).reset_index(drop=True)
            if merged_rows
            else repos.df.iloc[0:0].copy()
        )

    files = [(key, results[key][0]) for key, _, _, _ in specs]
    meta = [(key, results[key][1]) for key, _, _, _ in specs]
    return files, meta


def _prepare_files(all_files: pd.DataFrame, repos: rc.Repos) -> tuple[pd.DataFrame, list[bool]]:
    """De-duplicate, drop R package trees, mark READMEs and add ``repo_name``."""
    is_readme: list[bool] = []
    if len(all_files) > 0:
        # a file listed twice (one record linked as a URL and as a DOI, or a
        # folder given twice) is kept once: a remote file is identified by its
        # file_url and file_path, a local one by its location. metacheck tested
        # duplicated(file_url) & duplicated(file_path) each on its own until 0.4,
        # which dropped a file whose URL and path each occurred before, in
        # different rows (UPSTREAM_ISSUES U121)
        key = "file_path" if "file_path" in all_files.columns else "file_name"
        n = len(all_files)
        urls = rc.vals(all_files["file_url"]) if "file_url" in all_files.columns else [None] * n
        locs = (
            rc.vals(all_files["file_location"])
            if "file_location" in all_files.columns
            else [None] * n
        )
        repo_urls = (
            rc.vals(all_files["repo_url"]) if "repo_url" in all_files.columns else [None] * n
        )
        paths = rc.vals(all_files[key])

        def ident(i: int) -> tuple[Any, ...]:
            path = None if rc._na(paths[i]) else paths[i]
            if not rc._na(urls[i]):
                return ("url", urls[i], path)
            if not rc._na(locs[i]):
                return ("location", locs[i])
            return ("path", None if rc._na(repo_urls[i]) else repo_urls[i], path)

        dupes = rc.duplicated([ident(i) for i in range(n)])
        all_files = rc.take(all_files, [not d for d in dupes])
        # keep repos with explicit errors (e.g. gated/private) in summary/reporting, and the
        # deposits whose files are not listed by design (sequence and expression archives, CRAN,
        # ICPSR, re3data registry links): set aside further on, they would otherwise be dropped
        # here beside the publisher's supplementary files, and the paper counted as one with
        # supplementary files and nothing else (metacheck E-11)
        in_files = [
            a or not rc._na(e) or t in rc.SET_ASIDE_TYPES
            for a, e, t in zip(
                rc.r_in(rc.vals(repos.df["repo_url"]), rc.vals(all_files["repo_url"])),
                rc.vals(repos.df["repo_error"]),
                rc.vals(repos.df["repo_type"]),
                strict=True,
            )
        ]
        repos.keep(in_files)

    if len(all_files) == 0:
        all_files = all_files.copy()
        for col, dtype in (
            ("repo_url", "string"),
            ("file_name", "string"),
            ("file_path", "string"),
            ("file_url", "string"),
            ("file_location", "string"),
            ("file_size", "float64"),
            ("file_type", "string"),
        ):
            all_files[col] = pd.Series([], dtype=dtype)
    else:
        if "file_path" not in all_files.columns:
            all_files["file_path"] = all_files["file_name"]
        fp = rc.vals(all_files["file_path"])
        fn = rc.vals(all_files["file_name"])
        all_files["file_path"] = pd.Series(
            [n if (rc._na(p) or p == "") else p for p, n in zip(fp, fn, strict=True)],
            dtype="string",
        )
        all_files = _drop_r_packages(all_files)
        is_readme = is_readme_name(rc.vals(all_files["file_name"]))
        if "file_type" not in all_files.columns:
            all_files["file_type"] = pd.Series([None] * len(all_files), dtype="string")
        ftype = rc.vals(all_files["file_type"])
        all_files["file_type"] = pd.Series(
            ["readme" if r else t for r, t in zip(is_readme, ftype, strict=True)], dtype="string"
        )
    all_files["repo_name"] = pd.Series(
        [rc.r_basename(u) for u in rc.vals(all_files["repo_url"])], dtype="string"
    )
    return all_files.reset_index(drop=True), is_readme


def _drop_r_packages(all_files: pd.DataFrame) -> pd.DataFrame:
    """Drop an R package's own source tree (``ave(file_path, repo_url, FUN = .is_r_package_file)``)."""
    from metacheck.datacheck.files import _is_r_package_file

    paths = rc.vals(all_files["file_path"])
    repo = rc.vals(all_files["repo_url"])
    flags: list[bool | None] = [None] * len(paths)
    groups: dict[Any, list[int]] = {}
    for i, r in enumerate(repo):
        if rc._na(r):
            # ave() leaves rows outside every group as they are: as.logical(<path>)
            flags[i] = _as_logical(paths[i])
            continue
        groups.setdefault(r, []).append(i)
    for idx in groups.values():
        res = _is_r_package_file([paths[i] for i in idx])
        for i, v in zip(idx, res, strict=True):
            flags[i] = bool(v)
    if not any(v is True for v in flags):
        if any(v is None for v in flags):
            raise rc.RError("missing value where TRUE/FALSE needed")
        return all_files
    # df[!flags, ]: NA keeps a row of NAs, as R does
    rows = []
    for i, flag in enumerate(flags):
        if flag is None:
            rows.append(-1)
        elif not flag:
            rows.append(i)
    if all(r >= 0 for r in rows):
        return all_files.iloc[rows].reset_index(drop=True)
    parts = [
        all_files.iloc[[r]] if r >= 0 else all_files.iloc[[0]].map(lambda _: None) for r in rows
    ]
    return bind_rows(parts).reset_index(drop=True)


def _as_logical(x: Any) -> bool | None:
    """R ``as.logical()`` of a string."""
    if rc._na(x):
        return None
    s = str(x)
    if s in ("TRUE", "true", "T", "True"):
        return True
    if s in ("FALSE", "false", "F", "False"):
        return False
    return None


def _peek_zips(
    all_files: pd.DataFrame, cache: bool = False, skip_on_api_limit: bool = False
) -> tuple[pd.DataFrame, list[str]]:
    """Replace each listable ``.zip`` row by the archive's entries (one Range request each).

    A plain ``.tar`` has no index either, but its headers are not compressed,
    so one of up to 50 MB is downloaded once, whole, and listed from that copy
    (``_tar_peek()``, metacheck #487); the download step later takes its members
    from the same copy. Returns the table and the names of the tars that were
    listed: a listed tar is still not as reusable as a zip, so the report's
    archive advice keeps naming it.

    *cache* and *skip_on_api_limit* go to :func:`~metacheck.archives.zip_peek.zip_peek`,
    with the size the listing gave (which saves a HEAD request). A zip already
    on disk (a ResearchBox box is downloaded and unpacked whole, so a zip in it
    has its copy in ``file_location`` and the box's web page as ``file_url``)
    is listed from the file, with no request: peeking at the web page only
    earned a 406. Only rows with a ``file_url`` are expanded, as before.
    """
    from metacheck.archives.similar_files import _sample_similar_on, _zip_sample_similar
    from metacheck.archives.tar_peek import _tar_peek
    from metacheck.archives.zip_peek import _is_zip, _zip_local_source, zip_peek
    from metacheck.fileinfo.types import file_types

    names = rc.vals(all_files["file_name"])
    urls = rc.vals(all_files["file_url"])
    is_zip = [
        bool(z) and not rc._na(u) and u != "" for z, u in zip(_is_zip(names), urls, strict=True)
    ]
    is_tar = [
        bool(t) and not rc._na(u) and u != ""
        for t, u in zip(grepl("[.]tar$", names, ignore_case=True), urls, strict=True)
    ]
    local = _zip_local_source(all_files)
    on_disk = [loc is not None for loc in local]
    sources = [u if loc is None else loc for u, loc in zip(urls, local, strict=True)]
    sizes = (
        rc.vals(all_files["file_size"]) if "file_size" in all_files.columns else [None] * len(urls)
    )

    # Many zips of one kind in one folder (one per participant, say): a sample
    # of each group is opened, and when it agrees the others are taken to hold
    # the same and are not opened (#864, similar_files.py). A zip on disk costs
    # no request, so it is always read.
    remote_zips = [i for i in range(len(names)) if is_zip[i] and not on_disk[i]]
    sampled_peeks: dict[int, pd.DataFrame | None] = {}
    if _sample_similar_on() and remote_zips:

        def _sample_peek(i: int) -> pd.DataFrame | None:
            res = zip_peek(
                sources[i], cache=cache, skip_on_api_limit=skip_on_api_limit, size=sizes[i]
            )
            sampled_peeks[i] = res
            return res

        similar_to = _zip_sample_similar(all_files, remote_zips, sources, _sample_peek)
    else:
        similar_to = [None] * len(names)
    if any(s is not None for s in similar_to):
        all_files = all_files.copy()
        all_files["similar_to"] = pd.Series(similar_to, dtype="string")

    is_any = [(z or t) and s is None for z, t, s in zip(is_zip, is_tar, similar_to, strict=True)]
    if not any(is_any):
        return all_files, []
    ft = file_types()
    first_type: dict[str, Any] = {}
    for e, t in zip(rc.vals(ft["ext"]), rc.vals(ft["type"]), strict=True):
        first_type.setdefault(e, t)

    from metacheck.archives._parallel import map_ordered
    from metacheck.utils import pb as make_pb

    expanded: list[pd.DataFrame] = []
    consumed: list[int] = []
    archive_idx = [k for k, z in enumerate(is_any) if z]
    zpb = make_pb(len(archive_idx), "Reading archive contents [:bar] :current/:total")

    def _peek_one(i: int) -> pd.DataFrame | None:
        if i in sampled_peeks:
            return sampled_peeks[i]
        try:
            if is_tar[i]:
                return _tar_peek(
                    sources[i], size=sizes[i], cache=cache, skip_on_api_limit=skip_on_api_limit
                )
            return zip_peek(
                sources[i], cache=cache, skip_on_api_limit=skip_on_api_limit, size=sizes[i]
            )
        except Exception:
            return None

    try:
        peeks = map_ordered(_peek_one, archive_idx, workers=6)
        for i, peek in zip(archive_idx, peeks, strict=True):
            with contextlib.suppress(Exception):  # a progress display must never break a run
                zpb.tick()
            if peek is not None and len(peek) > 0:
                expanded.append(
                    _zip_rows(all_files, i, names[i], sources[i], peek, first_type, is_tar[i])
                )
                consumed.append(i)
    finally:
        with contextlib.suppress(Exception):
            zpb.terminate()
    listed_tars = [names[i] for i in consumed if is_tar[i]]
    if not consumed:
        return all_files, listed_tars
    kept = all_files.drop(index=consumed)
    return bind_rows([kept, bind_rows(expanded)]).reset_index(drop=True), listed_tars


def _zip_rows(
    all_files: pd.DataFrame,
    i: int,
    archive_name: Any,
    archive_url: Any,
    peek: pd.DataFrame,
    first_type: Mapping[Any, Any],
    is_tar: bool = False,
) -> pd.DataFrame:
    """Row *i* of *all_files* (a ``.zip``) repeated for each entry *peek* lists.

    R: the entry's name and size replace the archive's, the inner path is
    prefixed with the archive's name, ``file_url`` is ``NA`` and
    ``archive_url`` / ``archive_member`` locate the entry inside the archive
    (*archive_url* is the archive's path for a zip on disk); ``file_type`` is
    re-derived from the entry's extension. ``archive_size`` carries the
    archive's size, so the later member fetch need not ask for it, and
    ``file_location`` is ``NA``: the entry has no copy of its own yet.
    """
    members = [str(n) for n in rc.vals(peek["name"])]
    n = len(members)
    rows = all_files.iloc[[i] * n].reset_index(drop=True)
    rows["file_name"] = pd.Series([rc.r_basename(m) for m in members], dtype="string")
    prefix = "NA" if rc._na(archive_name) else str(archive_name)
    rows["file_path"] = pd.Series([f"{prefix}/{m}" for m in members], dtype="string")
    rows["file_size"] = pd.Series([rc._as_num(v) for v in rc.vals(peek["size"])], dtype="float64")
    rows["file_url"] = pd.Series([None] * n, dtype="string")
    rows["archive_url"] = pd.Series([archive_url] * n, dtype="string")
    # a tar member is taken by its name exactly as stored; `archive_format` tells
    # download_repo_files() which way to fetch it, since an archive's URL need not
    # end in .tar
    stored = [str(n) for n in rc.vals(peek["member"])] if is_tar else members
    rows["archive_member"] = pd.Series(stored, dtype="string")
    rows["archive_format"] = pd.Series(["tar" if is_tar else "zip"] * n, dtype="string")
    size = rc._as_num(all_files["file_size"].iloc[i]) if "file_size" in all_files.columns else None
    rows["archive_size"] = pd.Series([size] * n, dtype="float64")
    # Preserve the archive's original relative path in the repository
    # (including parent folders like "data/bundle.zip"), matching
    # data_check's .archive_rows() schema.
    fp = all_files["file_path"].iloc[i] if "file_path" in all_files.columns else None
    arc_fp = (
        str(fp)
        if not rc._na(fp) and str(fp) != ""
        else (None if rc._na(archive_name) else str(archive_name))
    )
    rows["archive_file_path"] = pd.Series([arc_fp] * n, dtype="string")
    if "file_location" in rows.columns:
        rows["file_location"] = pd.Series([None] * n, dtype="string")
    if "file_type" in rows.columns:
        types = []
        for name in rc.vals(rows["file_name"]):
            t = first_type.get(rc.file_ext(name).lower())
            types.append("file" if rc._na(t) else t)
        rows["file_type"] = pd.Series(types, dtype="string")
    return rows


def _classify_files(all_files: pd.DataFrame) -> pd.DataFrame:
    """Name/path-only classification: ``data_type``, ``doc_role`` and ``file_kind``.

    A preliminary pass from names and extensions (repo_check does not download files), which
    powers repo_check's own report and the ownership step; data_check's later classification
    is authoritative for placement.
    """
    from metacheck.datacheck.files import _data_doc_role, data_classify_files
    from metacheck.fileinfo.category import _repo_file_kind

    all_files = all_files.copy()
    names = rc.vals(all_files["file_name"])
    paths = rc.vals(all_files["file_path"])
    names_l = [None if rc._na(n) else n for n in names]
    paths_l = [None if rc._na(p) else p for p in paths]
    repo_urls = rc.vals(all_files["repo_url"])
    all_files["data_type"] = pd.Series(
        data_classify_files(names_l, paths_l, group=[None if rc._na(u) else u for u in repo_urls]),
        dtype="string",
    )
    # the role agrees with the type the folder path gave ("Materials/task.txt" is materials, so
    # it has no documentation role)
    all_files["doc_role"] = pd.Series(
        _data_doc_role(
            names_l, [None if rc._na(t) else t for t in rc.vals(all_files["data_type"])]
        ),
        dtype="string",
    )
    # what each file is for the counts per repository and the archive advice: the same
    # classification, so the two parts of the report agree (metacheck #648, K8d)
    all_files["file_kind"] = pd.Series(
        _repo_file_kind(names_l, rc.vals(all_files["data_type"]), rc.vals(all_files["file_size"])),
        dtype="string",
    )
    # A zip not opened because a sample of its group was (#864) takes the type
    # of the files in the first sampled zip, which all have one type.
    if "similar_to" in all_files.columns and "archive_url" in all_files.columns:
        sim = rc.vals(all_files["similar_to"])
        arc_urls = rc.vals(all_files["archive_url"])
        first_arc: dict[str, int] = {}
        for idx_a, au in enumerate(arc_urls):
            if not rc._na(au):
                first_arc.setdefault(str(au), idx_a)
        dt_col = rc.vals(all_files["data_type"])
        dr_col = rc.vals(all_files["doc_role"])
        fk_col = rc.vals(all_files["file_kind"])
        has_ft = "file_type" in all_files.columns
        ft_col = rc.vals(all_files["file_type"]) if has_ft else []
        changed = False
        for i, s in enumerate(sim):
            if rc._na(s):
                continue
            m = first_arc.get(str(s))
            if m is None:
                continue
            dt_col[i] = dt_col[m]
            dr_col[i] = dr_col[m]
            fk_col[i] = fk_col[m]
            if has_ft:
                ft_col[i] = ft_col[m]
            changed = True
        if changed:
            all_files["data_type"] = pd.Series(dt_col, dtype="string")
            all_files["doc_role"] = pd.Series(dr_col, dtype="string")
            all_files["file_kind"] = pd.Series(fk_col, dtype="string")
            if has_ft:
                all_files["file_type"] = pd.Series(ft_col, dtype="string")
    return all_files


def _group_studies(
    all_files: pd.DataFrame, model: str | None, params: dict[str, Any], paper: Any
) -> tuple[pd.DataFrame, Any, bool]:
    """The preliminary study grouping (``data_group_llm()``) of the classified files."""
    from metacheck.datacheck.files import _data_group_from_path, data_group_llm

    all_files = all_files.copy()
    names_l = [None if rc._na(n) else n for n in rc.vals(all_files["file_name"])]
    paths_l = [None if rc._na(p) else p for p in rc.vals(all_files["file_path"])]
    path_for_group = [
        n if (p is None or p == "") else p for p, n in zip(paths_l, names_l, strict=True)
    ]
    roles = rc.vals(all_files["doc_role"])
    # (the path is read only for the readme and licence rows: for every file it took 14 minutes
    # in a repository of 369,548 files, metacheck #702)
    is_root_readme = [(not rc._na(r)) and r in ("readme", "license") for r in roles]
    doc_at = [i for i, k in enumerate(is_root_readme) if k]
    if doc_at:
        doc_paths = [path_for_group[i] for i in doc_at]
        from_path = _data_group_from_path(doc_paths)
        study = grepl("study[-_]?[0-9]|/ex[0-9]|/pilot[0-9]", [rc.r_tolower(p) for p in doc_paths])
        for i, g, st in zip(doc_at, from_path, study, strict=True):
            is_root_readme[i] = g is None and not st

    group: list[Any] = [None] * len(all_files)
    by_repo: list[bool] = [False] * len(all_files)
    roster_check = None
    group_no_evidence = False
    if len(all_files) > 0 and not all(is_root_readme):
        sel = [not r for r in is_root_readme]
        grp = data_group_llm(rc.take(all_files, sel), model=model, params=params, paper=paper)
        if grp is not None:
            it = iter(rc.vals(grp["group"]))
            group = [next(it) if s else None for s in sel]
            if "by_repo" in grp.columns:
                br_it = iter(rc.vals(grp["by_repo"]))
                by_repo = [is_true(next(br_it)) if s else False for s in sel]
            roster_check = grp.attrs.get("roster_check")
            group_no_evidence = grp.attrs.get("no_evidence") is True
    all_files["group"] = pd.Series([None if rc._na(g) else g for g in group], dtype="string")
    all_files["group_by_repo"] = pd.Series(by_repo, dtype="boolean")
    return all_files, roster_check, group_no_evidence


def _split_useless(all_files: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Leave out the files software creates by itself (``.useless_file_kind()``).

    Operating-system files such as ``__MACOSX/`` and ``.DS_Store``, RStudio's
    ``.Rproj.user/``, Jupyter checkpoints, compiled Python files, open-document
    lock files, editor backups, temporary files, ``.Rhistory``, and as
    suggestions version-control folders and editor settings. Left out after
    zips are opened, so they are never counted, classified or flagged for
    naming; listed in the report and returned as ``useless_files``.
    """
    from metacheck.archives._useless import useless_file_kind, useless_file_severity

    columns = ["repo_url", "file_path", "kind", "severity"]
    if len(all_files) == 0:
        return all_files, pd.DataFrame({c: pd.Series([], dtype="string") for c in columns})
    paths = rc.vals(all_files["file_path"])
    names = rc.vals(all_files["file_name"])
    kind = useless_file_kind([n if rc._na(p) else p for p, n in zip(paths, names, strict=True)])
    hit = [k is not None for k in kind]
    cols = [c for c in ("paper_id", "repo_url", "file_path") if c in all_files.columns]
    useless = rc.take(all_files.loc[:, cols], hit).reset_index(drop=True)
    kinds = [k for k in kind if k is not None]
    useless["kind"] = pd.Series(kinds, dtype="string")
    useless["severity"] = pd.Series(useless_file_severity(kinds), dtype="string")
    return rc.take(all_files, [not h for h in hit]).reset_index(drop=True), useless


def _summarise_repos(repos: pd.DataFrame, all_files: pd.DataFrame) -> pd.DataFrame:
    """``full_join(repos, all_files, by = c("paper_id", "repo_url")) |> summarise(.by = ...)``."""

    def key(v: Any) -> Any:
        return None if rc._na(v) else v

    file_pid = [key(v) for v in rc.vals(all_files["paper_id"])]
    file_url = [key(v) for v in rc.vals(all_files["repo_url"])]
    file_name = rc.vals(all_files["file_name"])
    file_type = rc.vals(all_files["file_kind"])
    by_key: dict[tuple[Any, Any], list[int]] = {}
    for i, k in enumerate(zip(file_pid, file_url, strict=True)):
        by_key.setdefault(k, []).append(i)

    groups: dict[tuple[Any, ...], list[int]] = {}
    matched: set[tuple[Any, Any]] = set()
    for pid, url, rtype, err in zip(
        rc.vals(repos["paper_id"]),
        rc.vals(repos["repo_url"]),
        rc.vals(repos["repo_type"]),
        rc.vals(repos["repo_error"]),
        strict=True,
    ):
        k = (key(pid), key(url))
        g = (k[0], k[1], key(rtype), key(err))
        rows = groups.setdefault(g, [])
        if k in by_key:
            matched.add(k)
            rows.extend(by_key[k])
        else:
            rows.append(-1)
    for k, idx in by_key.items():
        if k not in matched:
            groups.setdefault((k[0], k[1], None, None), []).extend(idx)

    def count(idx: list[int], test: Any) -> int:
        return sum(1 for i in idx if i >= 0 and test(i))

    out: dict[str, list[Any]] = {
        "paper_id": [],
        "repo_url": [],
        "repo_type": [],
        "repo_error": [],
        "files_n": [],
        "files_data": [],
        "files_code": [],
        "files_readme": [],
        "files_zip": [],
    }
    for (pid, url, rtype, err), idx in groups.items():
        out["paper_id"].append(pid)
        out["repo_url"].append(url)
        out["repo_type"].append(rtype)
        out["repo_error"].append(err)
        out["files_n"].append(count(idx, lambda i: not rc._na(file_name[i])))
        for col, t in (
            ("files_data", "data"),
            ("files_code", "code"),
            ("files_readme", "readme"),
            ("files_zip", "archive"),
        ):
            out[col].append(count(idx, lambda i, t=t: file_type[i] == t))
    frame = {k: pd.Series(v, dtype="string") for k, v in out.items() if k[:5] != "files"}
    frame.update({k: pd.Series(v, dtype="Int64") for k, v in out.items() if k[:5] == "files"})
    return pd.DataFrame(frame)


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def _is_are(n: int) -> str:
    return "is" if n == 1 else "are"


def _split_levels(values: Sequence[Any]) -> list[str]:
    """``levels(factor(x))``: the sorted distinct non-missing values (R collation)."""
    return sorted({v for v in values if not rc._na(v)}, key=r_sort_key)


def _group_label(group: Any, by_repo: Any) -> str:
    """Format a study group label, showing repository-only groups as ``repo N``."""
    if rc._na(group):
        return "—"
    flag = is_true(by_repo)
    try:
        from metacheck.datacheck.files import _data_group_label
    except ImportError:
        label = str(group)
        return re.sub(r"^ex", "repo ", label) if flag else label
    res = _data_group_label(str(group), by_repo=flag)
    if isinstance(res, list):
        res = res[0] if res else None
    return "—" if rc._na(res) else str(res)


def _report(
    all_files: pd.DataFrame,
    repos: pd.DataFrame,
    _is_readme: list[bool],
    roster_check: Any,
    useless_files: pd.DataFrame,
    listed_tars: Sequence[str] = (),
    osf_view_only: pd.DataFrame | None = None,
    rb_view_only: pd.DataFrame | None = None,
    not_public: Sequence[str] = (),
    osf_cut_urls: Sequence[str] = (),
    file_share: pd.DataFrame | None = None,
    osf_short_urls: Sequence[str] = (),
    symlinks: pd.DataFrame | None = None,
    supp_text: Mapping[str, Any] | None = None,
    host_short_urls: Sequence[str] = (),
    own: Mapping[str, Any] | None = None,
    check_ownership: bool = True,
) -> tuple[list[Any], list[str], dict[str, Any]]:
    """The report blocks, the summary lines and the traffic-light inputs.

    *own* holds the ownership parts (metacheck #634): ``ref_checked`` (the sentence on the
    deposits checked although cited only in the reference list), ``deposits`` (the authors'
    own deposits listed, not checked: :func:`_own_deposits`), ``not_checked`` (the deposits
    and preregistrations we did not check: :func:`_not_checked_text`) and ``whose`` (the Whose
    Deposits table).
    """
    own = dict(own or {})
    dep = own.get("deposits") or {"report": [], "n_own": 0}
    nc = own.get("not_checked") or {}
    from metacheck.report.blocks import collapse_section, link, scroll_table

    files_n = int(repos["files_n"].sum())
    n_repos = len(repos)
    summary_files = (
        f"We found {files_n} file{plural(files_n)} in {n_repos} "
        f"{plural(n_repos, 'repository', 'repositories')}."
    )
    if own.get("ref_checked"):
        summary_files = f"{summary_files} {own['ref_checked']}"

    # repositories that could not be checked: a repository with a recorded
    # failure and no files (the OSF API down, a record that was not found, a
    # private link) was never listed. It is not "empty", and nothing is known
    # about its README (metacheck #501). It is named, with its reason.
    unchecked = (repos["repo_error"].notna() & (repos["files_n"] == 0)).to_numpy(dtype=bool)
    n_unchecked = int(unchecked.sum())
    summary_unchecked = None
    report_unchecked: list[str] = []
    if n_unchecked > 0:
        un_urls = [u for u, k in zip(rc.vals(repos["repo_url"]), unchecked, strict=True) if k]
        un_why = [e for e, k in zip(rc.vals(repos["repo_error"]), unchecked, strict=True) if k]
        listing = "; ".join(f"{_na_str(u)} ({e})" for u, e in zip(un_urls, un_why, strict=True))
        summary_unchecked = (
            f"We could not check {n_unchecked} "
            f"{plural(n_unchecked, 'repository', 'repositories')}: {listing}."
        )
        report_unchecked = [
            "#### Repositories that could not be checked",
            "These repositories are linked in the paper, but their contents could not be "
            "retrieved, so nothing below describes them. When the reason is that the platform "
            'did not answer ("unreachable") or did not give the record ("HTTP" and a number), the '
            "repository may well exist, and running the check again later may work.",
            *(f"- {_na_str(u)}: {e}" for u, e in zip(un_urls, un_why, strict=True)),
        ]

    # private repositories checked through a view-only or peer-review link: yellow,
    # the files could be checked, but readers of the paper need the link, which was
    # meant for peer review
    summary_view_only = None
    report_view_only: list[str] = []
    osf_projects = rc.unique(
        rc.vals((osf_view_only if osf_view_only is not None else rc.view_only_frame())["project"])
    )
    rb_projects = rc.unique(
        rc.vals((rb_view_only if rb_view_only is not None else rc.view_only_frame())["project"])
    )
    standalone = check_ownership is False
    if osf_projects or rb_projects:
        osf_msg = (
            "The OSF project {p} is private. Metacheck examined the files through the view_only "
            "link. Make the OSF project public when you are ready to share it openly."
            if standalone
            else "The OSF project {p} is private. Metacheck examined the files through the "
            "view_only link. As the preprint is public, and the OSF Files are accessible to "
            "anyone, consider making the OSF project public."
        )
        rb_msg = (
            "The ResearchBox box {p} is private. Metacheck examined the files through the "
            "peer-review link. Make the box public when you are ready to share it openly."
            if standalone
            else "The ResearchBox box {p} is private. Metacheck examined the files through the "
            "peer-review link. As the preprint is public, consider making the box public."
        )
        summary_view_only = " ".join(
            [
                *(osf_msg.format(p=p) for p in osf_projects),
                *(rb_msg.format(p=p) for p in rb_projects),
            ]
        )
        report_view_only = [
            "#### Private repositories checked through a view-only or peer-review link",
            summary_view_only,
        ]

    # OSF projects listed only in part ----
    # The listing of these stopped at `osf_max_requests` (reason "request limit"), or the OSF
    # refused part of it, also when asked again (reason "refused by the OSF", metacheck #681); see
    # `listing_cut` and `listing_short` in a listing. A project with both is named for the refusal:
    # the part listed is then not kept for a next run to go on with, so running the check again is
    # what helps.
    # A Dryad dataset or LDbase project whose host could not list every file is named here too
    # (reason "listing incomplete"): only a warning said so.
    host_set = set(host_short_urls)
    in_tables = set(rc.vals(repos["repo_url"])) | (
        set(rc.vals(all_files["repo_url"])) if "repo_url" in all_files else set()
    )
    part_urls = [
        u
        for u in dict.fromkeys([*osf_short_urls, *osf_cut_urls, *host_short_urls])
        if u in in_tables
    ]
    # one row for every paper that links the project, with that paper's files
    part: list[tuple[Any, Any]] = list(
        dict.fromkeys(
            (None if rc._na(p) else p, u)
            for p, u in zip(rc.vals(repos["paper_id"]), rc.vals(repos["repo_url"]), strict=True)
            if u in part_urls
        )
    )
    # a project with files but without a row in `repos` keeps its row, without a paper
    have_row = {u for _, u in part}
    part += [(None, u) for u in part_urls if u not in have_row]
    part.sort(key=lambda r: part_urls.index(r[1]))
    file_urls = rc.vals(all_files["repo_url"]) if "repo_url" in all_files else []
    file_pids = (
        [None if rc._na(p) else p for p in rc.vals(all_files["paper_id"])]
        if "paper_id" in all_files
        else [None] * len(file_urls)
    )
    listed = [
        sum(
            1
            for f, fp in zip(file_urls, file_pids, strict=True)
            if f == u and (p is None or fp == p)
        )
        for p, u in part
    ]
    short_set = set(osf_short_urls)
    reasons = [
        "listing incomplete"
        if u in host_set
        else ("refused by the OSF" if u in short_set else "request limit")
        for _, u in part
    ]
    partial_repos = pd.DataFrame(
        {
            "paper_id": pd.Series([p for p, _ in part], dtype="string"),
            "repo_url": pd.Series([u for _, u in part], dtype="string"),
            "files_listed": pd.Series(listed, dtype="Int64"),
            "reason": pd.Series(reasons, dtype="string"),
        }
    )
    summary_partial: list[str] = []
    report_partial: list[str] = []
    if len(partial_repos) > 0:
        urls_p = [u for _, u in part]
        cut_urls = [u for u, r in zip(urls_p, reasons, strict=True) if r == "request limit"]
        cut_listed = [n for n, r in zip(listed, reasons, strict=True) if r == "request limit"]
        short_urls = [u for u, r in zip(urls_p, reasons, strict=True) if r == "refused by the OSF"]
        short_listed = [
            n for n, r in zip(listed, reasons, strict=True) if r == "refused by the OSF"
        ]
        host_urls = [u for u, r in zip(urls_p, reasons, strict=True) if r == "listing incomplete"]
        host_listed = [n for n, r in zip(listed, reasons, strict=True) if r == "listing incomplete"]
        paragraphs = ["#### Partly Listed Repositories"]
        if cut_urls:
            n_cut = len(cut_urls)
            one = n_cut == 1
            counts = ", ".join(f"{n} {plural(n, 'file', 'files')}" for n in cut_listed)
            paragraphs.append(
                f"{n_cut} {plural(n_cut, 'OSF project', 'OSF projects')} "
                f"({', '.join(cut_urls)}) {'has' if one else 'have'} more folders than metacheck "
                f"lists by default, so only part of {'its' if one else 'their'} files "
                f"{'was' if sum(cut_listed) == 1 else 'were'} listed "
                f"({counts}), and what this "
                f"report says about {'its' if one else 'their'} files describes only that part. "
                "Run the check again with `cache = TRUE` to list the next part, or raise "
                "`osf_max_requests`."
            )
            summary_partial.append(
                f"We listed only part of {n_cut} OSF {plural(n_cut, 'project', 'projects')} "
                "(the request limit was reached)."
            )
        if short_urls:
            n_short = len(short_urls)
            named = ", ".join(
                f"{u} ({n} {plural(n, 'file', 'files')} listed)"
                for u, n in zip(short_urls, short_listed, strict=True)
            )
            paragraphs.append(
                f"The OSF refused part of the listing of {named}, also when asked again, so what "
                f"this report says about {'its' if n_short == 1 else 'their'} files describes "
                "only the part that was listed. Run the check again later."
            )
            summary_partial.append(
                f"We listed only part of {n_short} OSF {plural(n_short, 'project', 'projects')}, "
                "because the OSF refused part of the listing; run the check again."
            )
        if host_urls:
            n_host = len(host_urls)
            named = ", ".join(
                f"{u} ({n} {plural(n, 'file', 'files')} listed)"
                for u, n in zip(host_urls, host_listed, strict=True)
            )
            paragraphs.append(
                f"The host could not list every file of {named}, so what this report says about "
                f"{'its' if n_host == 1 else 'their'} files describes only the part that was "
                "listed. Run the check again later."
            )
            summary_partial.append(
                f"We listed only part of {n_host} "
                f"{plural(n_host, 'repository', 'repositories')}, because the host could not "
                "list every file; run the check again."
            )
        report_partial = ["\n\n".join(paragraphs)]

    # ResearchBox boxes that readers cannot open (#621): still repositories that
    # could not be checked (above); the authors are told how to make the link open
    # the box. ResearchBox's API gives the same answer for a box that does not
    # exist and one that is not public.
    summary_not_public = None
    report_not_public: list[str] = []
    if not_public:
        from metacheck.archives.researchbox import _rbox_id

        boxes = []
        for u in not_public:
            box = _rbox_id(u)
            boxes.append(u if box is None else f"https://researchbox.org/{box}")
        np_msg = (
            "The ResearchBox box {b} does not exist or is not public, so it could not be opened. "
            "If the box is private, check it with its full peer-review link "
            "({b}&PEER_REVIEW_passcode=...), or make the box public when ready to share."
            if standalone
            else "The ResearchBox box {b} does not exist or is not public, so readers who follow "
            "the link cannot open it. As the preprint is public, consider making the box "
            "public. If the box has to stay private for now, link to its full peer-review "
            "link ({b}&PEER_REVIEW_passcode=...), so that the link itself opens the box."
        )
        summary_not_public = " ".join(np_msg.format(b=b) for b in rc.unique(boxes))
        report_not_public = ["#### Repositories that readers cannot open", summary_not_public]

    # links to file-sharing services (metacheck #660)
    report_file_share: list[str] = []
    summary_file_share: str | None = None
    if file_share is not None and len(file_share) > 0:
        report_file_share, summary_file_share = _file_share_text(file_share)

    # empty repos
    repo_no_files = int(((repos["files_n"] == 0).to_numpy(dtype=bool) & ~unchecked).sum())
    summary_repo = report_repo = None
    if repo_no_files > 0:
        summary_repo = (
            f"We found {repo_no_files} empty {plural(repo_no_files, 'repository', 'repositories')}."
        )
        report_repo = "Double-check permissions on repositories with no detectable files."

    # missing READMEs
    # the files classified as READMEs (`file_kind`), as `files_readme` counts them: a file
    # named README that is documentation of a folder, or a readme inside a zip, counted alike
    readme_n = int(repos["files_readme"].sum())
    # only repositories that were listed (see `unchecked` above)
    repo_no_readme = int(((repos["files_readme"] == 0).to_numpy(dtype=bool) & ~unchecked).sum())
    summary_readme: str | None = (
        f"We found {readme_n} README file{plural(readme_n)} and {repo_no_readme} "
        f"{plural(repo_no_readme, 'repository', 'repositories')} without READMEs."
    )
    # no repository left to have one (all set aside, or in sequence archives)
    if n_repos == 0:
        summary_readme = None
    report_readme = (
        _README_REPORT if repo_no_readme > 0 else "README files were found in all repositories."
    )

    names = rc.vals(all_files["file_name"])
    # what each file is for the counts and the archive advice (R: `file_kind`)
    ftypes = rc.vals(all_files["file_kind"])

    # zip files
    zip_n = int(repos["files_zip"].sum())
    summary_zip: list[str] = []
    # A plain .tar listed by the peek (by downloading it) is no longer an archive
    # row, but the advice still applies to it, so it is named here too.
    zip_files = [n for n, t in zip(names, ftypes, strict=True) if not rc._na(t) and t == "archive"]
    nonzip = [
        n
        for n, z in zip(zip_files, grepl("[.]zip$", zip_files, ignore_case=True), strict=True)
        if not z
    ] + list(listed_tars)
    report_zip: list[str] = (
        [_ZIP_REPORT.format(", ".join(_na_str(n) for n in nonzip))] if nonzip else []
    )
    if zip_n > 0:
        summary_zip.append(f"We found {zip_n} archive file{plural(zip_n)}.")
    # zips not opened because a sample of their group was (#864)
    n_similar = (
        sum(1 for v in rc.vals(all_files["similar_to"]) if not rc._na(v))
        if "similar_to" in all_files.columns
        else 0
    )
    if n_similar > 0:
        n_sampled = len(rc.unique(v for v in rc.vals(all_files["similar_to"]) if not rc._na(v)))
        similar_text = (
            f"{n_similar} ZIP file{plural(n_similar)} {'was' if n_similar == 1 else 'were'} "
            f"not opened. {'It belongs' if n_similar == 1 else 'They belong'} to "
            f"{'a group' if n_sampled == 1 else f'{n_sampled} groups'} of many ZIP files of the "
            "same kind and similar size in one folder; we opened 3 of each group, and as these "
            "held files of the same kind and number, we took the others to hold the same."
        )
        summary_zip.append(similar_text)
        report_zip.append(f"#### ZIP Files Not Opened\n\n{similar_text}")

    # proprietary E-Prime binary files
    edat = [
        n
        for n, hit in zip(names, grepl("[.](edat2?|emrg2?)$", names, ignore_case=True), strict=True)
        if not rc._na(n) and hit
    ]
    summary_edat = report_edat = None
    if edat:
        txt = [
            n
            for n, hit in zip(names, grepl("[.]txt$", names, ignore_case=True), strict=True)
            if hit
        ]
        txt_stems = {rc.r_tolower(rc.file_path_sans_ext(n)) for n in txt}
        missing_txt = [e for e in edat if rc.r_tolower(rc.file_path_sans_ext(e)) not in txt_stems]
        report_edat = _EDAT_REPORT.format(
            n=len(edat), s=plural(len(edat)), files=", ".join(edat[:8])
        )
        if missing_txt:
            report_edat += _EDAT_MISSING.format(
                n=len(missing_txt), v="s" if len(missing_txt) == 1 else "ve"
            )
        else:
            report_edat += _EDAT_OK
        summary_edat = f"We found {len(edat)} proprietary E-Prime file{plural(len(edat))}."

    # restricted-access repositories
    errors = rc.vals(repos["repo_error"])
    repo_urls = rc.vals(repos["repo_url"])
    restricted = [u for u, e in zip(repo_urls, errors, strict=True) if e == "restricted access"]
    summary_restricted = report_restricted = None
    if restricted:
        n = len(restricted)
        report_restricted = _RESTRICTED_REPORT.format(
            n=n,
            repos=plural(n, "repository", "repositories"),
            urls=", ".join(_na_str(u) for u in restricted),
            verb="contains" if n == 1 else "contain",
        )
        summary_restricted = (
            f"We found {n} {plural(n, 'repository', 'repositories')} with restricted-access files."
        )

    # registrations pointing to a closed source project
    mirror = [
        not rc._na(e)
        and bool(grepl(r"^closed registration source \(files retrieved from registration: ", e))
        for e in errors
    ]
    mirrored = [u for u, m in zip(repo_urls, mirror, strict=True) if m]
    mirrored_src = [
        sub(
            r"^closed registration source \(files retrieved from registration: (.+)\)$",
            r"\1",
            e,
        )
        for e, m in zip(errors, mirror, strict=True)
        if m
    ]
    unreachable = [
        u for u, e in zip(repo_urls, errors, strict=True) if e == "closed registration source"
    ]
    report_closed: list[str] = []
    summary_closed: list[str] = []
    if unreachable:
        n = len(unreachable)
        report_closed.append(
            _CLOSED_REPORT.format(
                n=n,
                projects=plural(n, "project", "projects"),
                urls=", ".join(_na_str(u) for u in unreachable),
                is_are=_is_are(n),
                it_is="it is" if n == 1 else "they are",
                its="its" if n == 1 else "their",
            )
        )
        summary_closed.append(
            _CLOSED_SUMMARY.format(
                n=n, projects=plural(n, "project", "projects"), is_are=_is_are(n)
            )
        )
    if mirrored:
        n = len(mirrored)
        lines = "\n".join(
            f"- **{_na_str(u)}** is closed; its files were retrieved from the OSF registration {s}."
            for u, s in zip(mirrored, mirrored_src, strict=True)
        )
        report_closed.append(
            _MIRROR_REPORT.format(
                n=n,
                projects=plural(n, "project", "projects"),
                is_are=_is_are(n),
                it="it" if n == 1 else "them",
                lines=lines,
            )
        )
        summary_closed.append(
            _MIRROR_SUMMARY.format(
                n=n,
                projects=plural(n, "project", "projects"),
                is_are=_is_are(n),
                its="its" if n == 1 else "their",
            )
        )

    # unclassifiable files
    # Two kinds are left out, as no name the authors could choose would help (#648): an archive,
    # which is a container whose files are typed once it is opened (and which "Archive Files"
    # already reports), and a hidden settings file (".gitattributes", ".Rbuildignore",
    # ".gitkeep"), whose name the tool that reads it fixes. Hidden settings files were unknown in
    # 83 of 563 papers.
    dtypes = rc.vals(all_files["data_type"])
    is_unknown = _is_unknown(all_files)
    unknown = [n for n, u in zip(names, is_unknown, strict=True) if u]
    n_unknown = len(unknown)
    summary_unknown = report_unknown = None
    if n_unknown > 0:
        report_unknown = _UNKNOWN_REPORT.format(
            n=n_unknown,
            is_are=plural(n_unknown, " is", "s are"),
            it_they=plural(n_unknown, "it is", "they are"),
            files=", ".join(_na_str(u) for u in unknown[:10]),
        )
        summary_unknown = f"We could not classify {n_unknown} file{plural(n_unknown)}."

    # study roster mismatch
    report_roster = summary_roster = None
    if _roster_mismatch(roster_check):
        parts = []
        missing = list(roster_check.get("missing") or [])
        extra = list(roster_check.get("extra") or [])
        if missing:
            parts.append(
                f"the manuscript names {plural(len(missing), 'a study', 'studies')} "
                f"({', '.join(missing)}) with no matching files in the repository"
            )
        if extra:
            parts.append(
                f"the repository separates out {plural(len(extra), 'a study', 'studies')} "
                f"({', '.join(extra)}) not named in the manuscript"
            )
        report_roster = _ROSTER_REPORT.format(parts="; ".join(parts))
        summary_roster = _ROSTER_SUMMARY

    # file-naming conventions
    paths = rc.vals(all_files["file_path"])
    naming_issues = _check_naming(names, paths, dtypes, rc.vals(all_files["repo_url"]))
    sev = rc.vals(naming_issues["severity"])
    n_naming_bad = sum(1 for s in sev if s == "bad")
    n_naming_suggest = len(
        rc.unique(
            n
            for n, s in zip(rc.vals(naming_issues["file_name"]), sev, strict=True)
            if s == "suggestion"
        )
    )
    naming_by_paper = _naming_by_paper(all_files, naming_issues)

    report_naming: list[Any] = []
    summary_naming = None
    if len(naming_issues) > 0:
        naming_tbl = naming_issues.copy()
        # the report shows "Required"/"Suggestion"; the counts above use the
        # internal "bad"/"suggestion" (metacheck 8c1f6c1; D91)
        naming_tbl["severity"] = naming_tbl["severity"].map(_NAMING_SEVERITY_LABEL)
        naming_tbl.columns = ["File", "Rule", "Severity", "Detail"]
        lead = _NAMING_BAD if n_naming_bad > 0 else _NAMING_OK
        report_naming = [
            "#### File Naming",
            f"{lead} We found {n_naming_bad} naming problem{plural(n_naming_bad)} that should be "
            f"fixed, and {n_naming_suggest} file{plural(n_naming_suggest)} with a naming "
            "suggestion (not required, but a good habit).",
            scroll_table(naming_tbl, maxrows=10),
        ]
        if n_naming_bad > 0:
            summary_naming = (
                f"We found {n_naming_bad} file naming problem{plural(n_naming_bad)} to fix."
            )
        elif n_naming_suggest > 0:
            summary_naming = (
                f"We found {n_naming_suggest} file{plural(n_naming_suggest)} with a naming "
                "suggestion."
            )

    # files that do not belong in a repository
    useless = _useless_text(useless_files)

    # symbolic links, left out of the files (metacheck #700)
    summary_symlinks, report_symlinks = _symlinks_text(symlinks)

    # classification dropdown
    report_classification: list[Any] = []
    class_mask = [not rc._na(d) for d in dtypes]
    if any(class_mask):
        groups = rc.vals(all_files["group"])
        by_repos = (
            rc.vals(all_files["group_by_repo"])
            if "group_by_repo" in all_files.columns
            else [False] * len(all_files)
        )
        sections: list[Any] = []
        for dt in _split_levels(dtypes):
            idx = [i for i, d in enumerate(dtypes) if d == dt]
            tbl = pd.DataFrame(
                {
                    "File": pd.Series([names[i] for i in idx], dtype="string"),
                    "Group": pd.Series(
                        [_group_label(groups[i], by_repos[i]) for i in idx], dtype="string"
                    ),
                    "Path": pd.Series([paths[i] for i in idx], dtype="string"),
                }
            )
            sections.append(f"**{dt}** ({len(idx)} file{plural(len(idx))})")
            sections.append(scroll_table(tbl, maxrows=10))
        callout = collapse_section(
            sections, title="See how every file was classified and grouped", callout="note"
        )
        report_classification = ["#### File Classification", *_as_blocks(callout)]

    # tables
    furls = rc.vals(all_files["file_url"])
    linked = link(furls, names) if len(furls) else []
    report_tbl = pd.DataFrame(
        {
            "Repository": pd.Series(rc.vals(all_files["repo_url"]), dtype="string"),
            "File": pd.Series(
                [n if rc._na(lk) else lk for lk, n in zip(linked, names, strict=True)],
                dtype="string",
            ),
            "Size": pd.Series(
                [rc.size_label(s) for s in rc.vals(all_files["file_size"])], dtype="string"
            ),
            # a file without a known extension has no type; the table says "other"
            "Type": pd.Series(
                ["other" if rc._na(t) else t for t in rc.vals(all_files["file_type"])],
                dtype="string",
            ),
        }
    )
    repo_tbl = repos.drop(columns="paper_id").copy()
    repo_tbl["repo_url"] = pd.Series(
        link(rc.vals(repo_tbl["repo_url"])) if len(repo_tbl) else [], dtype="string"
    )
    repo_tbl.columns = [
        "Repository",
        "Platform",
        "Error",
        "All Files",
        "Data Files",
        "Code Files",
        "READMEs",
        "Archives",
    ]
    if repo_tbl["Error"].isna().all():
        repo_tbl = repo_tbl.drop(columns="Error")

    blocks: tuple[Any, ...] = (
        *report_unchecked,
        *report_partial,
        *report_not_public,
        *report_view_only,
        report_repo,
        own.get("ref_checked"),
        *dep["report"],
        *report_file_share,
        *((supp_text or {}).get("report") or []),
        *(nc.get("report_not_checked") or []),
        *(nc.get("report_prereg") or []),
        *(own.get("whose") or []),
        "#### Repositories" if len(repo_tbl) else None,
        scroll_table(repo_tbl, maxrows=10),
        "#### Files" if len(report_tbl) else None,
        scroll_table(report_tbl, maxrows=10),
        report_readme,
        *report_zip,
        report_edat,
        report_restricted,
        *report_closed,
        report_unknown,
        report_roster,
        *report_naming,
        *useless["report"],
        *report_symlinks,
        *report_classification,
    )
    report: list[Any] = [b for b in blocks if b is not None]

    summary = [
        s
        for s in (
            summary_unchecked,
            *summary_partial,
            summary_not_public,
            summary_view_only,
            summary_repo,
            # nothing to count where every deposit is listed, not checked
            summary_files if (n_repos > 0 or not dep["n_own"]) else None,
            dep.get("summary_archives"),
            dep.get("summary_cran"),
            dep.get("summary_icpsr"),
            dep.get("summary_registry"),
            summary_file_share,
            (supp_text or {}).get("summary"),
            nc.get("summary_not_checked"),
            nc.get("summary_reverse"),
            nc.get("summary_prereg"),
            summary_readme,
            *summary_zip,
            summary_edat,
            summary_restricted,
            *summary_closed,
            summary_unknown,
            summary_roster,
            summary_naming,
            *useless["summary"],
            summary_symlinks,
        )
        if s is not None
    ]
    flags = {
        "zip_n": zip_n,
        "repo_no_readme": repo_no_readme,
        "n_unknown": n_unknown,
        "roster": report_roster is not None,
        "n_naming_bad": n_naming_bad,
        "n_closed_unreachable": len(unreachable),
        "n_unchecked": n_unchecked,
        "partial_repos": partial_repos,
        "unchecked": unchecked,
        "n_useless_problem": useless["n_problem"],
        "n_useless_suggestion": useless["n_suggestion"],
        "n_view_only": len(osf_projects) + len(rb_projects),
        "naming_issues_by_paper": naming_by_paper,
    }
    return report, summary, flags


_USELESS_REMOVE = (
    "*Remove these:* "
    "*Operating system* files: macOS adds a `__MACOSX` folder and a `._` copy of "
    "every file it puts in a zip, and `.DS_Store` files to folders; Windows "
    "adds `Thumbs.db` and `desktop.ini`. On a Mac, create zips from the "
    "command line with `zip -r -X`, or remove them afterwards with "
    '`zip -d archive.zip "__MACOSX/*" "*.DS_Store"`. '
    "*RStudio session files* (`.Rproj.user/`) hold open tabs and unsaved "
    "edits; *R history* (`.Rhistory`, `.Rapp.history`) lists the commands typed in a session "
    "and can hold file paths and passwords; *Jupyter checkpoints* "
    "(`.ipynb_checkpoints/`) are automatic copies of notebooks; *compiled "
    "Python files* (`__pycache__/`, `.pyc`) are recreated when the code runs; "
    "*open-document lock files* (`~$...docx`, `.~lock...#`) are left while a "
    "document is open; *editor backups* (`file~`, `.bak`, `.swp`) and "
    "*temporary files* (`.tmp`, `.temp`, an interrupted save of R's workspace, `.RDataTmp`) are "
    "copies a program made by itself."
)
_USELESS_KEEP = (
    "*Keep only on purpose:* *version control* folders (`.git`, `.svn`, `.hg`) "
    "hold the project's history, which can include earlier versions of files "
    "and data that was later removed; *editor settings* (`.idea`, `.vscode`) "
    "can hold paths on your own computer. "
    "A `.gitignore` based on GitHub's templates "
    "(https://github.com/github/gitignore) keeps them out of a repository."
)


def _kinds_of(kinds: Sequence[str]) -> str:
    """``table(kind)`` as ``"kind (n), kind (n)"`` (names in R's collation)."""
    counts: dict[str, int] = {}
    for k in kinds:
        counts[k] = counts.get(k, 0) + 1
    return ", ".join(f"{k} ({counts[k]})" for k in sorted(counts, key=r_sort_key))


def _useless_text(useless_files: pd.DataFrame) -> dict[str, Any]:
    """The summary lines and report of the files left out as not belonging in a repository.

    A "problem" kind turns the light red (these files must be removed before a
    package is archived); a "suggestion" kind (version control, editor
    settings, which can be kept on purpose) turns it yellow.
    """
    from metacheck.report.blocks import scroll_table

    kinds = list(rc.vals(useless_files["kind"]))
    sev = rc.vals(useless_files["severity"])
    n = len(kinds)
    problem = [k for k, v in zip(kinds, sev, strict=True) if v == "problem"]
    suggestion = [k for k, v in zip(kinds, sev, strict=True) if v != "problem"]
    n_p, n_s = len(problem), len(suggestion)
    summary: list[str] = []
    if n_p > 0:
        summary.append(
            f"We left out {n_p} file{plural(n_p)} that do{'es' if n_p == 1 else ''} not belong in "
            f"a repository: {_kinds_of(problem)}. Remove {plural(n_p, 'it', 'them')} from the "
            "repository."
        )
    if n_s > 0:
        pron = plural(n_s, "it", "them")
        summary.append(
            f"We left out {n_s} file{plural(n_s)} of {_kinds_of(suggestion)}. Keep {pron} only "
            f"if you mean to share {pron}."
        )
    report: list[Any] = []
    if n > 0:
        table = pd.DataFrame(
            {
                "Repository": useless_files["repo_url"].astype("string"),
                "File": useless_files["file_path"].astype("string"),
                "Kind": useless_files["kind"].astype("string"),
            }
        )
        report = [
            "#### Files that do not belong in the repository",
            f"We left out {n} file{plural(n)} that software creates by itself, not the "
            f"authors: {_kinds_of(kinds)}. They hold nothing a reader can use, but they clutter "
            "the repository, and software can mistake them for real files (for example a `._` "
            "copy of a `.csv` for data).",
            _USELESS_REMOVE,
            _USELESS_KEEP,
            scroll_table(table, maxrows=10),
        ]
    return {"summary": summary, "report": report, "n_problem": n_p, "n_suggestion": n_s}


def _symlinks_text(symlinks: pd.DataFrame | None) -> tuple[str | None, list[str]]:
    """The summary line and report of the symbolic links left out of the files (#700).

    A link is stored as a small text file holding the path of the file it points to, so the
    checks would read that path as the file's content.
    """
    n = 0 if symlinks is None else len(symlinks)
    if symlinks is None or n == 0:
        return None, []
    summary = (
        f"We left out {n} symbolic link{plural(n)}: a link is stored as a small text file "
        "holding the path of the file it points to, so the checks would read that path as the "
        "file's content."
    )
    lines: list[str] = []
    for u, path, target, broken in zip(
        rc.vals(symlinks["repo_url"]),
        rc.vals(symlinks["path"]),
        rc.vals(symlinks["target"]),
        rc.vals(symlinks["broken"]),
        strict=True,
    ):
        if rc._na(target):
            what = "points to a file we could not read"
        else:
            what = f"points to `{target}`" + (
                ", which is not in the repository" if broken is True else ""
            )
        lines.append(f"- `{path}` ({_na_str(u)}) {what}")
    report = [
        "#### Symbolic links",
        summary + " Put the file itself in the repository instead of a link to it.",
        "",
        *lines,
    ]
    return summary, report


def _as_blocks(x: Any) -> list[Any]:
    return list(x) if isinstance(x, list) else [x]


def _na_str(x: Any) -> str:
    return "NA" if rc._na(x) else str(x)


def _roster_mismatch(roster_check: Any) -> bool:
    if not isinstance(roster_check, Mapping):
        return False
    roster = roster_check.get("roster") or []
    return len(roster) > 0 and (
        len(roster_check.get("missing") or []) > 0 or len(roster_check.get("extra") or []) > 0
    )


def _check_naming(
    names: list[Any], paths: list[Any], dtypes: list[Any], repos: list[Any] | None = None
) -> pd.DataFrame:
    """``check_file_naming()`` of the files that have a name.

    A listed file without a name (a platform record missing it) has nothing
    to check; R's ``check_file_naming()`` fails on it ("missing value where
    TRUE/FALSE needed") and the whole module errors (UPSTREAM_ISSUES U122).
    """
    from metacheck.fileinfo.naming import check_file_naming

    keep = [i for i, n in enumerate(names) if not rc._na(n)]
    return check_file_naming(
        [names[i] for i in keep],
        file_path=[names[i] if rc._na(paths[i]) else paths[i] for i in keep],
        data_type=[dtypes[i] for i in keep],
        # paths that differ only in capital letters are looked for within each repository
        repo=None if repos is None else [repos[i] for i in keep],
    )


def _is_unknown(all_files: pd.DataFrame) -> list[bool]:
    """The files ``data_classify_files()`` could not place at all, as repo_check lists them.

    ``data_type == "unknown"``, except an archive (readable by name, or typed "archive") and a
    hidden settings file (#648).
    """
    from metacheck.archives.zip_peek import _is_readable_archive

    n = len(all_files)
    dtypes = rc.vals(all_files["data_type"])
    names = rc.vals(all_files["file_name"])
    ftypes = rc.vals(all_files["file_kind"]) if "file_kind" in all_files.columns else [None] * n
    arch = _is_readable_archive(["" if rc._na(x) else x for x in names])
    return [
        (not rc._na(d) and d == "unknown")
        and not a
        and not (not rc._na(f) and f == "archive")
        and not (not rc._na(nm) and str(nm).startswith("."))
        for d, a, f, nm in zip(dtypes, arch, ftypes, names, strict=True)
    ]


def _naming_by_paper(all_files: pd.DataFrame, naming_issues: pd.DataFrame) -> pd.DataFrame:
    """``check_file_naming()`` per paper, tagged with ``paper_id`` (R: ``split()`` by paper)."""
    if len(all_files) == 0:
        return naming_issues.iloc[0:0].copy()
    pids = rc.vals(all_files["paper_id"])
    levels = _split_levels(pids)
    names = rc.vals(all_files["file_name"])
    paths = rc.vals(all_files["file_path"])
    dtypes = rc.vals(all_files["data_type"])
    repo_urls = rc.vals(all_files["repo_url"])
    rows_of: dict[Any, list[int]] = {}
    for i, p in enumerate(pids):
        rows_of.setdefault(p, []).append(i)
    # Files of a local folder checked without a paper have paper_id NA, which split() drops:
    # the summary named the naming problems, while summary_table$naming_issues was 0 and
    # naming_issues had no rows, so data_check saw none either (#650). NA is kept as a group of
    # its own, after the others.
    parts = []
    for pid in [*levels, *([None] if None in rows_of else [])]:
        idx = rows_of[pid]
        pf = _check_naming(
            [names[i] for i in idx],
            [paths[i] for i in idx],
            [dtypes[i] for i in idx],
            [repo_urls[i] for i in idx],
        )
        if len(pf) > 0:
            pf = pf.copy()
            pf["paper_id"] = pd.Series([pid] * len(pf), dtype="string")
        parts.append(pf)
    return bind_rows(parts).reset_index(drop=True)


def _summary_table(
    repos: pd.DataFrame,
    all_files: pd.DataFrame,
    flags: dict[str, Any],
    roster_check: Any,
    view_only: pd.DataFrame | None = None,
    file_share: pd.DataFrame | None = None,
    paper_ids: Sequence[Any] = (),
    supplement_n_of: Callable[[Sequence[Any]], list[int]] | None = None,
    own_counts: Callable[[Sequence[Any]], dict[str, list[int]]] | None = None,
) -> pd.DataFrame:
    """One row per paper: repository and file counts, unknown files, naming problems.

    *own_counts* gives, per paper, the counts of whose deposits (metacheck #634): the links in
    the text that are the authors' own or others', the deposits cited in the reference list that
    are others', the authors' own deposits listed and not checked, and those cited only in the
    reference list and checked.
    """
    counts = ["files_n", "files_data", "files_code", "files_readme", "files_zip"]
    rows: dict[Any, dict[str, int]] = {}
    unchecked = flags["unchecked"]
    for k, rec in enumerate(repos.loc[:, ["paper_id", *counts]].itertuples(index=False)):
        pid = None if rc._na(rec[0]) else rec[0]
        row = rows.setdefault(pid, {"repo_n": 0, "repo_unchecked": 0, **dict.fromkeys(counts, 0)})
        row["repo_n"] += 1
        # repositories linked but not retrieved (metacheck #501), so "repo_n = 0" and
        # "a repository could not be checked" are told apart
        row["repo_unchecked"] += int(unchecked[k])
        for c, v in zip(counts, rec[1:], strict=True):
            row[c] += int(v)

    # every paper has its row, also one whose deposits were all set aside (a sequence archive, a
    # CRAN package, ICPSR): it was left out here and filled with zeros later, so its counts of
    # whose deposits were lost
    for pid in paper_ids:
        key = None if rc._na(pid) else pid
        rows.setdefault(key, {"repo_n": 0, "repo_unchecked": 0, **dict.fromkeys(counts, 0)})

    unknown: dict[Any, int] = {}
    for pid, u in zip(rc.vals(all_files["paper_id"]), _is_unknown(all_files), strict=True):
        key = None if rc._na(pid) else pid
        unknown[key] = unknown.get(key, 0) + (1 if u else 0)
    naming = flags["naming_issues_by_paper"]
    bad: dict[Any, int] = {}
    if len(naming) > 0 and "paper_id" in naming.columns:
        for pid, s in zip(rc.vals(naming["paper_id"]), rc.vals(naming["severity"]), strict=True):
            key = None if rc._na(pid) else pid
            bad[key] = bad.get(key, 0) + (1 if s == "bad" else 0)
    elif len(naming) > 0:
        raise rc.RError("object 'paper_id' not found")

    # private OSF projects and ResearchBox boxes checked through a view-only or
    # peer-review link, per paper (a paper without an id has none)
    by_paper: dict[Any, set[Any]] = {}
    if view_only is not None:
        for pid, project in zip(
            rc.vals(view_only["paper_id"]), rc.vals(view_only["project"]), strict=True
        ):
            if not rc._na(pid):
                by_paper.setdefault(pid, set()).add(project)

    pids = list(rows)
    mismatch = _roster_mismatch(roster_check)
    fs_counts = _file_share_n_of(file_share if file_share is not None else _file_share_none(), pids)
    oc = own_counts(pids) if own_counts is not None else {}

    def own_col(name: str) -> pd.Series:
        return pd.Series(oc.get(name, [0] * len(pids)), dtype="Int64")

    return pd.DataFrame(
        {
            "paper_id": pd.Series(pids, dtype="string"),
            "repo_n": pd.Series([rows[p]["repo_n"] for p in pids], dtype="Int64"),
            "repo_unchecked": pd.Series([rows[p]["repo_unchecked"] for p in pids], dtype="Int64"),
            **{c: pd.Series([rows[p][c] for p in pids], dtype="Int64") for c in counts},
            "files_unknown": pd.Series([unknown.get(p, 0) for p in pids], dtype="Int64"),
            "naming_issues": pd.Series([bad.get(p, 0) for p in pids], dtype="Int64"),
            # whose deposits (metacheck #634): linked in the text and the authors' own, or
            # others'; cited in the reference list and others'
            "repo_own": own_col("repo_own"),
            "repo_others": own_col("repo_others"),
            "ref_others": own_col("ref_others"),
            # links to file-sharing services (metacheck #660)
            "file_share_n": pd.Series(fs_counts, dtype="Int64"),
            # the publisher's supplementary files (not among the repositories' files)
            "supplement_n": pd.Series(
                supplement_n_of(pids) if supplement_n_of else [0] * len(pids), dtype="Int64"
            ),
            "icpsr_own_n": own_col("icpsr_own_n"),
            "cran_own_n": own_col("cran_own_n"),
            "archive_own_n": own_col("archive_own_n"),
            # cited only in the reference list, and checked as the paper's own
            "ref_own": own_col("ref_own"),
            "repo_view_only": pd.Series([len(by_paper.get(p, ())) for p in pids], dtype="Int64"),
            "roster_mismatch": pd.Series([mismatch] * len(pids), dtype="boolean"),
        }
    )
