"""Python side of the parity cases of ``parity/cases/rocrate.yaml`` (twin of ``parity_helpers.R``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd


def identity(x: Any) -> Any:
    """R ``identity()``: the parity cases call a helper that builds the value."""
    return x


def rc_supp(kind: str) -> pd.DataFrame:
    """The supplementary files of the report scenarios (as in test-publisher-supplements.R)."""
    s = "string"
    if kind == "three":
        return pd.DataFrame(
            {
                "file_path": pd.Series(["data.csv", "appendix.docx", "code.R"], dtype=s),
                "file_type": pd.Series(["data", "text", "code"], dtype=s),
                "file_url": pd.Series(
                    ["https://x.org/data.csv", None, "https://x.org/code.R"], dtype=s
                ),
                "page_url": pd.Series(
                    ["https://doi.org/10.1/x", "https://doi.org/10.1/x", None], dtype=s
                ),
                "copy_of": pd.Series([None, None, "https://osf.io/abcde"], dtype=s),
            }
        )
    if kind == "one":
        return pd.DataFrame(
            {
                "file_path": pd.Series(["s.zip/data.csv"], dtype=s),
                "file_type": pd.Series([None], dtype=s),
                "file_url": pd.Series([None], dtype=s),
                "page_url": pd.Series([None], dtype=s),
                "copy_of": pd.Series([None], dtype=s),
            }
        )
    if kind == "copies":
        return pd.DataFrame(
            {
                "file_path": pd.Series(["a.csv", "b.csv"], dtype=s),
                "file_type": pd.Series(["data", "data"], dtype=s),
                "file_url": pd.Series([None, None], dtype=s),
                "page_url": pd.Series(["https://doi.org/10.1/x", None], dtype=s),
                "copy_of": pd.Series(["https://osf.io/abcde", "https://osf.io/fghij"], dtype=s),
            }
        )
    raise ValueError("unknown kind")


def rc_supp_report(kind: str) -> dict[str, Any]:
    """``_supplement_report()`` with its table as data (see the R twin)."""
    from metacheck.archives.supplements import _supplement_report
    from metacheck.report.blocks import ReportTable

    r = _supplement_report(rc_supp(kind))
    if r["report"] is None:
        return r
    table = None
    text = []
    for block in r["report"]:
        if isinstance(block, ReportTable):
            table = block.data
        else:
            text.append(block)
    return {"summary": r["summary"], "report": text, "table": table}


# ---- repo_file_metadata() --------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]

RC_OSF = "https://osf.io/abcde/?view_only=0123456789abcdef"
RC_ZEN = "https://zenodo.org/records/123"
RC_ARC = "https://zenodo.org/api/records/123/files/all.zip/content"


def rc_fixture_dir(fixture: str) -> Path:
    """The folder of a fixture (see the R twin)."""
    if fixture == "demo":
        from metacheck.papers.io import demofile

        return Path(demofile("repo"))
    first, rest = fixture.split("/", 1)
    return ROOT / "tests" / first / "fixtures" / rest


def rc_addresses_listing() -> pd.DataFrame:
    """The listing of test-repo-file-metadata.R's last test."""
    s = "string"
    return pd.DataFrame(
        {
            "repo_url": pd.Series([RC_OSF, RC_OSF, RC_ZEN, RC_ZEN], dtype=s),
            "file_name": pd.Series(["survey.csv", "run.R", "all.zip", "inner.csv"], dtype=s),
            "file_path": pd.Series(
                ["data/survey.csv", "code/run.R", "all.zip", "all.zip/sub/inner.csv"], dtype=s
            ),
            "file_url": pd.Series(
                [
                    "https://osf.io/download/f1/?view_only=0123456789abcdef",
                    "https://raw.githubusercontent.com/u/r/main/code/run.R",
                    RC_ARC,
                    None,
                ],
                dtype=s,
            ),
            "provider": pd.Series(["osfstorage", "github", None, None], dtype=s),
            "archive_url": pd.Series([None, None, None, RC_ARC], dtype=s),
            "archive_member": pd.Series([None, None, None, "sub/inner.csv"], dtype=s),
        }
    )


def _put(repo: Path, rel: str, text: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))


def rc_copy(fixture: str, base: Path) -> Path:
    """Copy a fixture into *base* as ``<base>/<name>`` and return that path."""
    import os
    import shutil

    from metacheck.archives.download import _archive_member_paths, _repo_cache_rel

    if fixture == "empty":
        work = base / "empty"
        (work / "nothing").mkdir(parents=True)
        return work
    if fixture == "addresses":
        work = base / "addresses"
        osf_dir = os.path.dirname(str(_repo_cache_rel(RC_OSF, "x")))
        zen_dir = os.path.dirname(str(_repo_cache_rel(RC_ZEN, "x")))
        arc_path, _ = _archive_member_paths(RC_ARC, RC_ZEN)
        unpacked = f"{zen_dir}/.archive_members/{os.path.basename(arc_path)}.contents"
        _put(work, f"{osf_dir}/data/survey.csv", "a,b\n1,2\n")
        _put(work, f"{osf_dir}/_storage_github/code/run.R", "x <- 1\n")
        _put(work, f"{osf_dir}/notes.txt", "not in the list\n")
        _put(work, f"{unpacked}/sub/inner.csv", "a,b\n1,2\n")
        return work
    src = rc_fixture_dir(fixture)
    work = base / src.name
    shutil.copytree(src, work)
    return work


def rc_json(path: Path) -> Any:
    import json

    if not path.is_file():
        return None
    return json.loads(path.read_bytes().decode("utf-8"))


def rc_clean(x: Any, base: Path) -> Any:
    """Every string with the temporary folder, today's date and the package version masked."""
    import os
    import re
    import time

    if isinstance(x, str):
        for r in dict.fromkeys([os.path.realpath(base), str(base)]):
            x = x.replace(r, "<tmp>")
        x = re.sub(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$", "<datetime>", x)
        x = x.replace(time.strftime("%Y-%m-%d"), "<date>")
        return re.sub(r"described by metacheck [^ ]+[.]$", "described by metacheck <version>.", x)
    if isinstance(x, dict):
        return {k: rc_clean(v, base) for k, v in x.items()}
    if isinstance(x, list):
        return [rc_clean(v, base) for v in x]
    return x


def rc_paper(kind: str) -> Any:
    """The papers of test-repo-file-metadata.R (see the R twin)."""
    from metacheck.papers.io import demopaper, test_paper

    s = "string"
    if kind == "authors":
        p = test_paper(["x"])
        p.info["title"] = pd.Series(["A test paper"], dtype=s)
        p.info["doi"] = pd.Series(["10.1234/abc"], dtype=s)
        p.author = pd.DataFrame(
            {
                "given": pd.Series(["Ann", "Bob"], dtype=s),
                "family": pd.Series(["Lee", "Kim"], dtype=s),
                "email": pd.Series(["ann@x.org", None], dtype=s),
                "corresponding": pd.Series([True, False], dtype="boolean"),
                "orcid": pd.Series(["0000-0001-2345-6789", None], dtype=s),
            }
        )
        return p
    p = demopaper("stroop_effect")
    p.info["title"] = pd.Series(["A paper with references"], dtype=s)
    p.info["doi"] = pd.Series([None if kind == "refs_nodoi" else "10.1234/own"], dtype=s)
    text = p.text
    start = int(pd.to_numeric(text["text_id"]).max())
    ids = [start + k for k in range(1, 5)]
    added = text.iloc[[0, 0, 0, 0]].copy()
    added["text_id"] = pd.Series(ids, index=added.index).astype(text["text_id"].dtype)
    added["text"] = pd.Series(
        [
            "Bates, D. (2015). Fitting linear mixed-effects models. JSS.",
            "Smith, A. (2020). A report.",
            "Bates again.",
            "Own, A. (2024). Ourselves.",
        ],
        index=added.index,
        dtype=text["text"].dtype,
    )
    p.text = pd.concat([text, added], ignore_index=True)
    p.bib = pd.DataFrame(
        {
            "bib_id": pd.Series([1, 2, 3, 4], dtype="Int64"),
            "text_id": pd.Series(ids, dtype="Int64"),
            "bib_type": pd.Series(["article", "techreport", "article", "article"], dtype=s),
            "doi": pd.Series(
                [
                    "10.18637/JSS.V067.I01",
                    None,
                    "https://doi.org/10.18637/jss.v067.i01",
                    "10.1234/own",
                ],
                dtype=s,
            ),
            "title": pd.Series(
                ["Fitting mixed models", "A report", "Fitting mixed models", "Ourselves"], dtype=s
            ),
            "authors": pd.Series(
                ["Bates, D; Maechler, M", "Smith, A", "Bates, D", "Own, A"], dtype=s
            ),
            "year": pd.Series([2015, 2020, 2015, 2024], dtype="Int64"),
            "container": pd.Series(["J Stat Softw", None, "J Stat Softw", "Journal"], dtype=s),
            "volume": pd.Series(["67", None, "67", None], dtype=s),
            "issue": pd.Series(["1", None, "1", None], dtype=s),
            "first_page": pd.Series(["1", None, "1", None], dtype=s),
            "last_page": pd.Series(["48", None, "48", None], dtype=s),
            "url": pd.Series([None] * 4, dtype=s),
        }
    )
    m = pd.DataFrame(
        {
            "bib_id": pd.Series([1], dtype="Int64"),
            "service": pd.Series(["crossref"], dtype=s),
            "bib_type": pd.Series(["article"], dtype=s),
            "doi": pd.Series(["10.18637/jss.v067.i01"], dtype=s),
            "title": pd.Series(["Fitting Linear Mixed-Effects Models Using lme4"], dtype=s),
            "year": pd.Series([2015], dtype="Int64"),
            "container": pd.Series(["Journal of Statistical Software"], dtype=s),
            "volume": pd.Series(["67"], dtype=s),
            "issue": pd.Series(["1"], dtype=s),
            "first_page": pd.Series(["1"], dtype=s),
            "last_page": pd.Series(["48"], dtype=s),
            "url": pd.Series([None], dtype=s),
        }
    )
    m["authors"] = pd.Series(
        [pd.DataFrame({"given": ["Douglas", "Martin"], "family": ["Bates", "M\u00e4chler"]})],
        dtype=object,
    )
    p.bib_match = m
    return p


def rc_meta(
    fixture: str,
    url: str | None = None,
    paper: Any = None,
    psychds: bool = False,
    listing: Any = None,
    sub: str | None = None,
) -> dict[str, Any]:
    """``repo_file_metadata()`` on a copy of a fixture, the language model off (see the R twin)."""
    import contextlib
    import io
    import shutil
    import tempfile

    from metacheck.fair.repo_file_metadata import repo_file_metadata
    from metacheck.llm.core import llm_use

    base = Path(tempfile.mkdtemp(prefix="rc-"))
    old = llm_use()
    llm_use(False)
    try:
        work = rc_copy(fixture, base)
        if sub == "osf":
            import os

            from metacheck.archives.download import _repo_cache_rel

            sub = os.path.dirname(str(_repo_cache_rel(RC_OSF, "x")))
        if sub is not None:
            work = work / sub
        if isinstance(paper, str):
            paper = rc_paper(paper)
        if listing == "addresses":
            listing = rc_addresses_listing()
        elif listing == "addresses_first":
            listing = rc_addresses_listing().iloc[[0]].reset_index(drop=True)
        out = base / "out"
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            repo_file_metadata(
                str(work),
                str(out),
                url=url,
                paper=paper,
                psychds=psychds,
                quiet=True,
                listing=listing,
            )
        return {
            "rocrate": rc_clean(rc_json(out / "ro-crate-metadata.json"), base),
            "description": rc_clean(rc_json(out / "dataset_description.json"), base),
        }
    finally:
        llm_use(old)
        shutil.rmtree(base, ignore_errors=True)


def rc_meta_error(kind: str) -> dict[str, bool]:
    """Whether ``repo_file_metadata()`` fails for a wrong argument."""
    import shutil
    import tempfile

    from metacheck.fair.repo_file_metadata import repo_file_metadata
    from metacheck.papers.io import demofile

    base = Path(tempfile.mkdtemp(prefix="rc-"))
    try:
        try:
            if kind == "not_a_folder":
                repo_file_metadata(str(base / "none"), str(base / "out"), quiet=True)
            elif kind == "bad_paper":
                repo_file_metadata(
                    str(demofile("repo")), str(base / "out"), paper="not a paper", quiet=True
                )
            else:
                raise ValueError("unknown kind")
        except Exception:
            return {"error": True}
        return {"error": False}
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ---- the metadata cache ----------------------------------------------------------------------


def rc_cache(
    steps: Any = ("repo_check", "data_check", "codebook_check"),
    cache: bool = True,
    option: Any = None,
) -> dict[str, Any]:
    """The metadata cache after each module of *steps* (see the R twin)."""
    import os
    import shutil
    import tempfile

    from metacheck.archives import metadata_cache as mcache
    from metacheck.archives.download import _repo_cache_path
    from metacheck.llm.core import llm_use
    from metacheck.papers.io import demofile, test_paper
    from metacheck.report.report import report_module_run
    from metacheck.utils import local_options

    steps = [steps] if isinstance(steps, str) else list(steps)
    base = Path(tempfile.mkdtemp(prefix="rc-"))
    old = llm_use()
    llm_use(False)
    mcache._metadata_session.clear()
    try:
        with local_options({"metacheck.cache.dir": str(base), "metacheck.metadata": option}):
            url = "https://example.org/some/repository"
            repo = str(demofile("repo"))
            args = {
                "repo_check": {"local_path": repo, "local_only": True},
                "data_check": {"local_only": True},
                "codebook_check": {"local_only": True},
            }
            ops = report_module_run(test_paper(), list(args), args=args)
            res: dict[str, dict[str, Any]] = {}
            for m in args:
                o = ops[m]
                d: dict[str, Any] = {"table": o.table.copy()}
                for k in ("structure", "repo_metadata"):
                    v = o.get(k)
                    if isinstance(v, pd.DataFrame):
                        d[k] = v.copy()
                if m != "codebook_check":
                    d["table"]["repo_url"] = pd.Series([url] * len(d["table"]), dtype="string")
                    if "structure" in d:
                        d["structure"]["repo_url"] = pd.Series(
                            [url] * len(d["structure"]), dtype="string"
                        )
                res[m] = d
            cached = str(_repo_cache_path(url, "data/raw/stroop_raw.csv", cache=True))
            os.makedirs(os.path.dirname(cached), exist_ok=True)
            shutil.copy(os.path.join(repo, "data/raw/stroop_raw.csv"), cached)
            d_ = mcache._metadata_repo_dir(url)
            out: dict[str, Any] = {}
            for s in steps:
                mcache._metadata_after_module(
                    s, res[s], {} if s == "codebook_check" else {"cache": cache}
                )
                out[s] = rc_clean(rc_json(Path(d_) / "ro-crate-metadata.json"), base)
            return {"dir": rc_clean(d_, base), "crates": out}
    finally:
        llm_use(old)
        mcache._metadata_session.clear()
        shutil.rmtree(base, ignore_errors=True)


# ---- the compact archive -----------------------------------------------------------------------


def rc_archive(
    fixture: str = "rocrate/archive_repo",
    compression: str = "xz",
    metadata: bool = False,
    cache: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """repo_archive_pack() and repo_archive_unpack() of a fixture folder (see the R twin)."""
    import os
    import shutil
    import tempfile

    from metacheck.archives.archive_pack import (
        repo_archive_pack,
        repo_archive_unpack,
        repo_cache_archive,
    )
    from metacheck.repro.provenance import _sha256_file

    base = Path(tempfile.mkdtemp(prefix="rc-"))
    try:
        repo = Path(rc_fixture_dir(fixture))
        arc = base / "archive"

        def listing(d: Path, recursive: bool) -> list[str]:
            from metacheck._r import r_sort_key

            if recursive:
                out = [p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()]
            else:
                out = [p.name for p in d.iterdir()]
            return sorted(out, key=r_sort_key)

        if cache:
            for r in ("osf.io_abcde", "zenodo.org_1"):
                shutil.copytree(repo, base / "cache" / r)
            first = repo_cache_archive(
                arc, cache_dir=base / "cache", quiet=True, compression=compression, **kwargs
            )
            again = repo_cache_archive(
                arc, cache_dir=base / "cache", quiet=True, compression=compression, **kwargs
            )
            return {"first": first, "again": again, "files": listing(arc, True)}
        x = repo_archive_pack(
            repo, arc, quiet=True, metadata=metadata, compression=compression, **kwargs
        )
        dest = base / "restored"
        res = repo_archive_unpack(arc, dest, quiet=True)
        files = listing(arc, False)
        restored = listing(dest, True)
        out: dict[str, Any] = {
            "contents": x,
            "tsv": (arc / "contents.tsv").read_text(encoding="utf-8").splitlines(),
            "files": files,
            "sizes": [
                float(os.path.getsize(arc / f))
                for f in files
                if not f.startswith(("block_", "ro-crate"))
            ],
            "unpack": res,
            "restored": restored,
            "restored_sha256": _sha256_file([str(dest / r) for r in restored]),
        }
        if metadata:
            out["rocrate"] = rc_clean(rc_json(arc / "ro-crate-metadata.json"), base)
        return out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def rc_std_files(kind: str) -> pd.DataFrame:
    """R/repo-files.R ``.repo_standard_files()`` on a Figshare ``*_info()`` table (see the R
    twin), as repo_check's Figshare block (``_api_listing()``) makes its file table."""
    from metacheck.modules._repo_check import _repo_standard_files, figshare_row

    files: list[Any] = [None, None]
    error: list[Any] = ["HTTP 404", "HTTP 404"]
    if kind == "one_read":
        error[1] = None
        files[1] = [
            {"name": "data.csv", "size": 120.0,
             "download_url": "https://ndownloader.figshare.com/files/11"},
            {"name": "analysis.R", "size": 30.0,
             "download_url": "https://ndownloader.figshare.com/files/12"},
        ]  # fmt: skip
    info = pd.DataFrame(
        {
            "figshare_url": pd.Series(
                [
                    "https://figshare.com/articles/dataset/a/1",
                    "https://figshare.com/articles/dataset/b/2",
                ],
                dtype="string",
            ),
            "error": pd.Series(error, dtype="string"),
            "files": pd.Series(files, dtype=object),
        }
    )
    return _repo_standard_files(info, "figshare_url", figshare_row)
