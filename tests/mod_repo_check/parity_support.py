"""Python side of the ``mod_repo_check`` parity cases (and shared by the tests).

The R side of those cases runs ``module_run(<paper>, "repo_check", ...)`` inside
httptest2 on recorded API responses -- metacheck's own recordings
(``upstream/.../testthat/apis``, with metacheck's test redactor that strips
``page[size]=100`` from OSF URLs) and synthetic ones for the platforms
metacheck records nothing for (``tests/mod_repo_check/mocks``, written by
``make_mocks.py``) -- with ``online()`` mocked to ``TRUE``. :func:`mocked`
sets up the same thing for pytacheck: the same recordings and redaction; an
unrecorded request fails the way it does under httptest2 (an error that is
not an HTTP failure, see :class:`UnexpectedRequest`); no OSF session cache or
token, no sleeping, every host online.
"""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock as umock

import httpx
import respx

from tests.httpmock import APIS_DEV, UPSTREAM_TESTS, fixture_response, r_digest

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
MOCKS = HERE / "mocks"
FIXTURES = HERE / "fixtures"
_REDACT = re.compile(r"[?&]page(%5[Bb]size%5[Dd]|\[size\])=100")
# the contributors osf_info() asks for with each guid: the recordings predate it
_REDACT_EMBED = re.compile(
    r"(/v2/guids/[^/?&]+/?(?:\?[^&]*)?)[?&]embed=bibliographic_contributors$"
)
_FILE_REF = re.compile(r'find_mock_file\("([^"]+)"\)')
# a table: an R chunk in R, a raw HTML block in pytacheck (D75)
_R_CHUNK = re.compile(
    r'\n```(?:\{r\}|\{=html\}\n<div class="(?:datatables|dt-static-wrap)).*?\n```\n', re.S
)


def mock_path(request: httpx.Request) -> str:
    """``httptest2::build_mock_url()`` after metacheck's ``page[size]`` redactor."""
    url = _REDACT_EMBED.sub(r"\1", _REDACT.sub("", str(request.url)))
    url = re.sub(r"^.*?://", "", url, count=1)
    parts = url.split("?")
    if len(parts) > 1 and parts[-1] == "":
        parts.pop()  # strsplit() drops a trailing empty piece
    path = re.sub(r"/$", "", parts[0]).replace(":", "-")
    if len(parts) > 1:
        path += "-" + r_digest(parts[1])[:6]
    body = request.content
    if body:
        path += "-" + r_digest(body.decode("utf-8", "replace"), native=True)[:6]
    if request.method != "GET":
        path += "-" + request.method
    return path


def _response(root: Path, path: str) -> httpx.Response | None:
    resp = fixture_response(root, path)
    if resp is None:
        return None
    r_file = root / f"{path}.R"
    if r_file.exists():
        ref = _FILE_REF.search(r_file.read_text(encoding="utf-8"))
        if ref and (root / ref.group(1)).exists():
            return httpx.Response(
                resp.status_code, headers=resp.headers, content=(root / ref.group(1)).read_bytes()
            )
    return resp


class UnexpectedRequest(RuntimeError):
    """httptest2's error for an unrecorded request (class ``httptest2_request``).

    It is not an HTTP failure: like in R, it propagates through the HTTP
    layer (``.batch_query()`` / :func:`metacheck.http.request` only absorb
    connection failures) and is caught only where metacheck catches any
    error.
    """

    def __init__(self, request: httpx.Request, path: str) -> None:
        body = request.content.decode("utf-8", "replace")
        shown = f"{request.method} {request.url}" + (f" {body}" if body else "")
        super().__init__(f"An unexpected request was made:\n{shown}\nExpected mock file: {path}.*")


@contextlib.contextmanager
def replay(*mock_dirs: str | Path) -> Iterator[respx.MockRouter]:
    """Serve recorded responses; an unrecorded request raises :class:`UnexpectedRequest`."""
    roots = [
        Path(d) if Path(d).is_absolute() else UPSTREAM_TESTS / d for d in mock_dirs or ("apis",)
    ]
    if UPSTREAM_TESTS / "apis" in roots:
        roots.append(APIS_DEV)

    def handler(request: httpx.Request) -> httpx.Response:
        path = mock_path(request)
        for root in roots:
            resp = _response(root, path)
            if resp is not None:
                return resp
        raise UnexpectedRequest(request, path)

    with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=handler)
        yield router


@contextlib.contextmanager
def _env(**values: str) -> Iterator[None]:
    saved = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextlib.contextmanager
def mocked(*mock_dirs: str | Path) -> Iterator[respx.MockRouter]:
    """metacheck's test setup around :func:`replay` (see the module docstring)."""
    from metacheck import utils
    from metacheck.archives import osf

    dirs = mock_dirs or (MOCKS, "apis")
    with (
        tempfile.TemporaryDirectory() as tmp,
        _env(OSF_PAT="", PYTACHECK_NO_SLEEP="1", GITHUB_PAT="", GITHUB_TOKEN="", GITLAB_PAT=""),
        utils.local_options(
            {
                "metacheck.osf.cache": False,
                "metacheck.osf.pat": None,
                "metacheck.osf.delay": 0,
                "metacheck.cache.dir": tmp,
            }
        ),
        umock.patch("metacheck.utils.online", return_value=True),
        replay(*dirs) as router,
    ):
        osf.osf_cache_clear()
        yield router


@contextlib.contextmanager
def in_root() -> Iterator[None]:
    """Run with the repository root as working directory (relative local paths)."""
    old = os.getcwd()
    os.chdir(ROOT)
    try:
        yield
    finally:
        os.chdir(old)


def tp(url: Sequence[str] | str, paper_id: str, text: Sequence[str] | None = None) -> Any:
    """``test_paper(text, url)`` with a fixed ``paper_id`` (R: ``p$paper_id <- id``)."""
    import metacheck as pc

    p = pc.test_paper(text, [url] if isinstance(url, str) else list(url))
    p.paper_id = paper_id
    return p


def make_paper(papers: Sequence[Mapping[str, Any]], paperlist: bool = False) -> Any:
    """Test papers (``{"url": [...], "id": ..., "text": [...]}``), a list when several."""
    import metacheck as pc

    items = [tp(p.get("url") or [], p["id"], p.get("text")) for p in papers]
    if paperlist or len(items) > 1:
        return pc.PaperList(items)
    return items[0]


def run_repo(
    papers: Sequence[Mapping[str, Any]] = (),
    read: Sequence[str] = (),
    paperlist: bool = False,
    args: Mapping[str, Any] | None = None,
    mocks: Sequence[str] | None = None,
    report: bool = False,
    tables: bool = False,
    rbox: str | None = None,
    nopaper: bool = False,
    scenario: str | None = None,
    build: Mapping[str, Any] | None = None,
) -> Any:
    """``module_run(<paper>, "repo_check", ...)`` on recorded responses (a parity case).

    With *nopaper*, the paper is ``NULL``: a local folder checked without a paper.

    The paper is made of test papers (*papers*) or read from *read*
    (repository-relative paths). *args* are passed to the module; a
    ``local_path`` is relative to the repository root. *mocks* are the mock
    directories searched (default: this area's synthetic mocks, then
    metacheck's ``apis``). With *tables*, returns the data of the report's
    tables (see :func:`report_tables`).
    """
    import metacheck as pc

    if nopaper:
        paper = None
    elif build:
        paper = BUILDERS[build["name"]](build)
    elif read:
        got = pc.read([ROOT / r for r in read])
        items = list(got) if isinstance(got, pc.PaperList) else [got]
        items.extend(make_paper(papers, paperlist=True) if papers else [])
        paper = pc.PaperList(items) if (paperlist or len(items) > 1) else items[0]
    else:
        paper = make_paper(papers, paperlist=paperlist)
    dirs = [
        MOCKS if m == "local" else (ROOT / m if m.startswith("tests/") else m)
        for m in (mocks or ["local", "apis"])
    ]
    with in_root(), mocked(*dirs), _rbox_scenario(rbox), _scenario(scenario):
        mo = pc.module_run(paper, "repo_check", **dict(args or {}))
    if tables:
        return report_tables(mo)
    if report:
        from metacheck.report.report import module_report

        return _R_CHUNK.sub("\n<R-CHUNK>\n", module_report(mo))
    return mo


@contextlib.contextmanager
def _rbox_scenario(name: str | None) -> Iterator[None]:
    """The ResearchBox answers of a case (see ``make_cases.py``, ``RBOX``): a served box
    with a status, or a box that was not served (R mocks the same two functions)."""
    if name is None:
        yield
        return
    import pandas as pd

    from metacheck.archives import researchbox as rb
    from tests.mod_repo_check.make_cases import RB_DATA, RBOX

    err, status = RBOX[name]

    def files(urls: Any, *a: Any, **k: Any) -> Any:
        urls = [urls] if isinstance(urls, str) else list(urls)
        if err is None:
            return pd.DataFrame(
                {
                    "rb_url": urls,
                    "name": ["Data/scores.csv"] * len(urls),
                    "file_location": [str(ROOT / RB_DATA)] * len(urls),
                    "size": [9.0] * len(urls),
                    "type": ["data"] * len(urls),
                    "isdir": [False] * len(urls),
                }
            )
        return rb._rbox_no_files(
            rb._failed_frame([{"rb_url": u, "name": None, "error": err} for u in urls])
        )

    def meta(url: Any, cache: bool = False) -> Any:
        if err is not None:
            raise RuntimeError("no licence request expected")
        return pd.DataFrame({"RB_license": ["CC-BY-4.0"], "RB_status": [status]})

    with (
        umock.patch.object(rb, "rbox_file_download", files),
        umock.patch.object(rb, "_rbox_box_meta", meta),
    ):
        yield


@contextlib.contextmanager
def _scenario(name: str | None) -> Iterator[None]:
    """The stand-ins of a case's scenario (see ``make_cases.py``, ``SCENARIO_R``): the
    publisher's supplementary files, archive and CRAN records, an LDbase listing the host could
    not give in full, GitHub and GitLab trees with a symbolic link."""
    if name is None:
        yield
        return
    import pandas as pd

    from metacheck.archives import cran, github, gitlab, ldbase, seq, supplements
    from metacheck.archives import registry as reg
    from tests.mod_repo_check.make_cases import GEO_URL, REGISTRY_ROWS, SUPP_DOI_URL, SUPP_FILES

    if name == "registry":
        saved = dict(reg._REGISTRY_CACHE)
        reg._REGISTRY_CACHE.clear()
        reg._REGISTRY_CACHE["table"] = pd.DataFrame(REGISTRY_ROWS)
        try:
            yield
        finally:
            reg._REGISTRY_CACHE.clear()
            reg._REGISTRY_CACHE.update(saved)
        return

    def as_list(x: Any) -> list[Any]:
        return [x] if isinstance(x, str) else list(x)

    def supp_files(paper: Any, lookup: bool = True, cache: bool = False) -> Any:
        fname, size = SUPP_FILES[name]  # type: ignore[misc]
        return pd.DataFrame(
            {
                "paper_id": [paper.paper_id],
                "repo_url": [SUPP_DOI_URL],
                "file_name": [fname],
                "file_path": [fname],
                "file_url": [SUPP_DOI_URL + ".s001"],
                "file_size": [size],
                "label": ["S1 Data"],
                "caption": ["Raw counts"],
                "source": ["address in the XML"],
                "page_url": [SUPP_DOI_URL],
                "holds": [None],
            }
        )

    def seq_info(seq_url: Any, *a: Any, **k: Any) -> Any:
        urls = as_list(seq_url)
        n = len(urls)
        return pd.DataFrame(
            {
                "seq_url": urls,
                "accession": ["GSE149523"] * n,
                "repo_type": ["geo"] * n,
                "title": ["Leaf fungal microbiome"] * n,
                "creators": ["Acer Vanwallendael; David Lowry"] * n,
                "organisation": ["Michigan State University"] * n,
                "publication_date": ["2021-05-10"] * n,
                "description": ["Sequencing of leaf samples"] * n,
                "resource_type": ["Dataset"] * n,
                "related": [None] * n,
                "error": [None] * n,
            }
        )

    def cran_info(cran_url: Any, *a: Any, **k: Any) -> Any:
        urls = as_list(cran_url)
        n = len(urls)
        return pd.DataFrame(
            {
                "cran_url": urls,
                "package": ["leafmicro"] * n,
                "title": ["Leaf Microbiome Tools"] * n,
                "creators": ["Acer Vanwallendael; David Lowry"] * n,
                "version": ["1.0.0"] * n,
                "publication_date": ["2021-05-10"] * n,
                "error": [None] * n,
            }
        )

    def ldbase_info(ldbase_url: Any, *a: Any, **k: Any) -> Any:
        urls = as_list(ldbase_url)
        n = len(urls)
        files = pd.DataFrame(
            {
                "file_name": ["data.csv", "analysis.R"],
                "file_path": ["Study/data.csv", "Study/analysis.R"],
                "file_url": [f"https://ldbase.org/f/{i}" for i in (1, 2)],
            }
        )
        return pd.DataFrame(
            {
                "ldbase_url": urls,
                "doi": [None] * n,
                "license": [None] * n,
                "files_incomplete": [True] * n,
                "files": [files] * n,
            }
        )

    def tree(raw: str) -> Any:
        def files(repo: str) -> dict[str, Any]:
            return {
                "gated": False,
                "reason": None,
                "default_branch": "main",
                "license": None,
                "files": pd.DataFrame(
                    {
                        "repo": [repo],
                        "clean_repo": ["a/b"],
                        "name": ["analysis.R"],
                        "path": ["analysis.R"],
                        "download_url": [f"{repo}/{raw}/analysis.R"],
                        "size": [10.0],
                        "type": ["code"],
                    }
                ),
                "links": pd.DataFrame(
                    {"path": ["data.csv"], "target": ["../big/data.csv"], "broken": [True]}
                ),
            }

        return files

    patches: list[Any] = []
    if name in SUPP_FILES:
        patches.append(umock.patch.object(supplements, "supplement_files", supp_files))
    if name == "supp":
        patches += [
            umock.patch.object(seq, "seq_archive_info", seq_info),
            umock.patch.object(cran, "cran_info", cran_info),
        ]
    if name == "ldbase_incomplete":
        patches.append(umock.patch.object(ldbase, "ldbase_info", ldbase_info))
    if name == "symlinks":
        patches += [
            umock.patch.object(github, "github_tree_files", tree("raw/main")),
            umock.patch.object(gitlab, "gitlab_tree_files", tree("-/raw/main")),
        ]
    assert patches, f"unknown scenario {name!r} ({GEO_URL})"
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        yield


def _ref_paper(build: Mapping[str, Any]) -> Any:
    """metacheck's test paper with a reference list (test-file-share.R): a sentence (*citing*)
    that cites reference b1, whose entry holds a Google Docs link."""
    import pandas as pd

    from metacheck.papers.model import Paper
    from tests.mod_repo_check.make_cases import REF_LINK

    ids = pd.Series([1, 2], dtype="Int64")
    return Paper(
        "p1",
        text=pd.DataFrame(
            {
                "text": [build["citing"], REF_LINK],
                "text_id": ids,
                "paragraph_id": ids,
                "section_id": ids,
                "paper_id": ["p1", "p1"],
            }
        ),
        section=pd.DataFrame(
            {
                "section_id": ids,
                "header": ["Methods", "References"],
                "section_type": ["method", "references"],
            }
        ),
        bib=pd.DataFrame(
            {
                "bib_id": ["b1"],
                "authors": ["Lee, T"],
                "year": ["2020"],
                "title": ["Coding manual"],
                "doi": [None],
                "text_id": pd.Series([2], dtype="Int64"),
            }
        ),
        xref=pd.DataFrame(
            {
                "xref_id": ["b1"],
                "xref_type": ["bibr"],
                "contents": ["Lee, 2020"],
                "text_id": pd.Series([1], dtype="Int64"),
            }
        ),
    )


BUILDERS = {"ref_paper": _ref_paper}


def report_tables(mo: Any) -> list[Any]:
    """The data of the tables in a module output's report, in report order."""
    from metacheck.report.blocks import ReportTable

    tables: list[Any] = []

    def walk(x: Any) -> None:
        if isinstance(x, ReportTable):
            tables.append(x.data.reset_index(drop=True))
        elif isinstance(x, list | tuple):
            for item in x:
                walk(item)

    walk(mo["report"])
    return tables


def identity(x: Any) -> Any:
    """The Python side of an ``identity`` case whose value is built by ``$expr``."""
    return x
