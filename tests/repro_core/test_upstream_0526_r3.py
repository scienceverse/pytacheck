"""Ports of metacheck 0.5.2.26's testthat tests on #652 (recorded versions): the copy of
CRAN of one date, system libraries, unmet requirements and the report (round 3)."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.repro import core, docker, outcomes
from metacheck.repro import recorded as rec

FIXTURES = Path(__file__).parent / "fixtures" / "cran_meta"


def test_install_failing_for_a_missing_system_library_is_system_library() -> None:
    """an install that fails for a missing system library is classified system_library (#652, point 2)"""
    classify = core._repro_classify_install_message
    assert (
        classify(
            "ERROR: configuration failed for package 'tesseract'\n"
            "Package 'tesseract' was not found in the pkg-config search path"
        )
        == "system_library"
    )
    assert classify("No package 'libgit2' found\nconfigure: error: ...") == "system_library"
    assert (
        classify(
            "unable to load shared object '/lib/R/library/sf/libs/sf.so': libgdal.so.34: "
            "cannot open shared object file: No such file or directory"
        )
        == "system_library"
    )
    assert (
        classify("fatal error: jq.h: No such file or directory\ncompilation terminated.")
        == "system_library"
    )
    assert classify("/usr/bin/ld: cannot find -lgsl: No such file or directory") == "system_library"
    # a build that fails for another reason stays a compile failure
    assert (
        classify(
            "error: 'Rf_allocSExp' was not declared in this scope\nmake: *** [foo.o] Error 1\n"
            "ERROR: compilation failed for package 'foo'"
        )
        == "compile_failure"
    )
    assert classify("installation of package 'x' had non-zero exit status") == "compile_failure"
    # our own time limit is not the network's, and a package found nowhere says so
    assert classify("docker install timed out after 600s") == "other"
    assert (
        classify("package 'x' is not available; found nowhere else: Bioconductor, R-universe")
        == "source_unknown"
    )


def test_install_error_lines_take_the_section_with_the_reason() -> None:
    """the recorded version's build failed and the current version's then worked: the
    earlier section has the reason (#652)"""
    two = "\n".join(
        [
            "* installing *source* package 'dplyr' ...",
            "rlang.c:12:3: error: 'Rf_allocSExp' was not declared in this scope",
            "ERROR: compilation failed for package 'dplyr'",
            "* installing *source* package 'dplyr' ...",
            "** testing if installed package can be loaded",
            "* DONE (dplyr)",
        ]
    )
    out = docker._repro_install_error_lines(two, "dplyr")
    assert "Rf_allocSExp" in out
    assert out.startswith("ERROR: compilation failed for package 'dplyr'")


def test_snapshot_date_finds_the_copy_that_holds_every_recorded_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """.repro_snapshot_date finds the copy of CRAN that holds every recorded version (#652)"""
    versions = {"jsonlite": "2.0.0", "ggplot2": "4.0.1", "mypkg": "0.1"}  # mypkg never on CRAN
    monkeypatch.setattr(
        rec,
        "_repro_cran_published",
        lambda v: dict(zip(v, [dt.date(2025, 10, 1), dt.date(2025, 11, 14), None], strict=False)),
    )
    asked: list[tuple[list[str], str]] = []

    def date_versions(pkgs: list[str], date: str) -> Any:
        asked.append((list(pkgs), date))
        # ggplot2 4.0.1 appears in the copy of 2025-11-18 only
        got = ["2.0.0", "4.0.1" if date >= "2025-11-18" else "4.0.0"]
        out = rec._NamedVector(zip(pkgs, got, strict=False))
        out.attrs["failed"] = False
        return out

    monkeypatch.setattr(rec, "_repro_date_versions", date_versions)
    assert rec._repro_snapshot_date(versions) == "2025-11-18"
    assert [d for _, d in asked] == ["2025-11-17", "2025-11-18"]
    assert all("mypkg" not in p for p, _ in asked)
    # no publication date at all, or no copy readable: no snapshot
    monkeypatch.setattr(rec, "_repro_cran_published", lambda v: dict.fromkeys(v))
    assert rec._repro_snapshot_date(versions) is None
    assert rec._repro_snapshot_date({"a": None}) is None

    def failing(pkgs: list[str], date: str) -> Any:
        out = rec._NamedVector(dict.fromkeys(pkgs))
        out.attrs["failed"] = True
        return out

    monkeypatch.setattr(
        rec, "_repro_cran_published", lambda v: dict.fromkeys(v, dt.date(2025, 10, 1))
    )
    monkeypatch.setattr(rec, "_repro_date_versions", failing)
    assert rec._repro_snapshot_date(versions) is None
    # never later than yesterday
    monkeypatch.setattr(rec, "_repro_cran_published", lambda v: dict.fromkeys(v, dt.date.today()))
    monkeypatch.setattr(rec, "_repro_date_versions", lambda pkgs, date: dict.fromkeys(pkgs, "9.9"))
    assert (
        rec._repro_snapshot_date(versions) == (dt.date.today() - dt.timedelta(days=1)).isoformat()
    )

    # the install scripts then take their packages from that copy
    lines = docker._repos_lines("2025-11-18")
    assert any('snapshot <- "2025-11-18"' in ln for ln in lines)
    assert not any("snapshot <- " in ln for ln in docker._repos_lines(None))
    check = rec._repro_load_check_lines("/rlib", ["a"], ["a"], "/sandbox/r.rds", "2025-11-18")
    assert any("packagemanager.posit.co" in ln for ln in check)


def test_cran_published_reads_when_a_version_was_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """.repro_cran_published reads when a version was published (CRAN's lists mocked)"""
    fetched: list[str] = []

    def fetch(url: str) -> bytes | None:
        fetched.append(url)
        return (FIXTURES / url.rsplit("/", 1)[1]).read_bytes()

    monkeypatch.setattr(rec, "_fetch_packages_file", fetch)
    d = rec._repro_cran_published(
        {"R6": "2.5.0", "jsonlite": "1.7.2", "ggplot2": "4.0.1", "notapackage": "1.0"}
    )
    # an archived version, a current one, never on CRAN
    assert d == {
        "R6": dt.date(2020, 10, 28),
        "jsonlite": dt.date(2020, 12, 9),
        "ggplot2": dt.date(2025, 11, 14),
        "notapackage": None,
    }
    assert fetched == [
        "https://cran.r-project.org/src/contrib/Meta/current.rds",
        "https://cran.r-project.org/src/contrib/Meta/archive.rds",
    ]
    # the lists cannot be read: no date
    monkeypatch.setattr(rec, "_fetch_packages_file", lambda url: None)
    assert rec._repro_cran_published({"R6": "2.5.0"}) == {"R6": None}


def _recorded() -> dict[str, Any]:
    return {
        "deps": pd.DataFrame(
            {
                "package": ["a", "b", "c", "d"],
                "source": ["cran", "cran", "cran", "bioc"],
                "ref": pd.Series([None] * 4, dtype="string"),
                "base": False,
                "version": pd.Series(["1.0", "2.0", None, "3.0"], dtype="string"),
                "recorded_from": "renv.lock",
            }
        ),
        "kept_with_r": pd.DataFrame({"package": ["Matrix"], "version": ["1.5-1"]}),
        "dates": [],
        "date_failed": False,
    }


def _results() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "package": ["a", "b", "c", "d"],
            "source": "cran",
            "installed": [True, True, True, False],
            "message": ["", "", "", "no such package"],
            "version_recorded": pd.Series(["1.0", "2.0", None, "3.0"], dtype="string"),
            "version_installed": pd.Series(["1.0", "2.5", "9.9", None], dtype="string"),
            "version_note": ["", "could not build", "", ""],
        }
    )


_VP: dict[str, Any] = {
    "r_versions": ["4.3.1"],
    "renv_packages": pd.DataFrame(
        {"file_name": ["renv.lock"], "package": ["a"], "version": ["1.0"], "source": ["Repository"]}
    ),
    "session_packages": None,
    "pin_dates": None,
}


def _report(
    recorded: dict[str, Any], results: pd.DataFrame, sandbox: str, declared: bool = False
) -> str:
    out = rec._repro_recorded_report(recorded, results, _VP, sandbox, declared) or []
    return "\n".join(x for x in out if isinstance(x, str))


def test_report_names_the_copy_of_cran_and_the_recorded_r_version() -> None:
    """without a copy of CRAN the unlisted package got the current version, and nothing is
    said of a copy; with one, both say the date; two recorded versions that do not build
    suggest the recorded R version, in Docker only (#652)"""
    recorded, results = _recorded(), _results()
    txt = _report(recorded, results, "process")
    assert "got the current version" in txt
    assert "as it was on" not in txt
    snap = _report({**recorded, "snapshot_date": "2025-11-18"}, results, "process")
    assert "as it was on 2025-11-18" in snap
    assert "got the version of 2025-11-18" in snap
    no_build = results.copy()
    no_build.loc[0:1, "version_note"] = (
        "the recorded version does not build on R 4.6.1: error: 'Rf_allocSExp' was not declared"
    )
    no_build.loc[0, "version_installed"] = "1.5"
    assert "docker_use_declared_version = TRUE" in _report(recorded, no_build, "docker")
    assert "docker_use_declared_version" not in _report(recorded, no_build, "process")
    assert "docker_use_declared_version" not in _report(recorded, no_build, "docker", True)
    assert "docker_use_declared_version" not in _report(recorded, results, "docker")


def test_report_has_no_advice_of_the_r_version_on_a_shared_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """a shared server has no docker_use_declared_version setting (#652)"""
    from metacheck import utils

    no_build = _results()
    no_build.loc[0:1, "version_note"] = "the recorded version could not be installed on R 4.6.1"
    no_build.loc[0, "version_installed"] = "1.5"
    monkeypatch.setattr(
        utils, "get_option", lambda name, default=None: name == "metacheck.keys.shared" or default
    )
    assert "docker_use_declared_version" not in _report(_recorded(), no_build, "docker")


def _desc(
    lib: Path, pkg: str, version: str, imports: str | None = None, depends: str | None = None
) -> None:
    (lib / pkg / "Meta").mkdir(parents=True, exist_ok=True)
    lines = [f"Package: {pkg}", f"Version: {version}", "Title: t", "Description: d", "License: MIT"]
    if imports is not None:
        lines.append(f"Imports: {imports}")
    if depends is not None:
        lines.append(f"Depends: {depends}")
    (lib / pkg / "DESCRIPTION").write_text("\n".join(lines) + "\n")


def test_unmet_requirements_are_found_moved_and_reported(tmp_path: Path) -> None:
    """unmet requirements between installed packages are found, moved and reported (#652)"""
    lib = tmp_path
    _desc(lib, "xfun", "0.52")
    _desc(lib, "knitr", "1.50", imports="xfun (>= 0.54), evaluate (>= 0.15),\n    highr")
    _desc(lib, "evaluate", "1.0.0")
    _desc(lib, "rmarkdown", "2.29", depends="R (>= 3.5)", imports="knitr (>= 1.43), xfun (>= 0.36)")
    unmet = rec._repro_unmet_requirements([lib])
    assert unmet is not None
    assert list(unmet["package"]) == ["knitr"]
    assert list(unmet["needs"]) == ["xfun"]
    assert list(unmet["required"]) == ["0.54"]
    assert list(unmet["has"]) == ["0.52"]
    _desc(lib, "xfun", "0.54")
    assert rec._repro_unmet_requirements([lib]) is None
    # the first library's copy of a package counts
    other = tmp_path / "other"
    _desc(other, "xfun", "0.10")
    assert rec._repro_unmet_requirements([lib, other]) is None
    assert rec._repro_unmet_requirements([other, lib]) is not None

    # what the check found goes into the install results and the report
    ir = pd.DataFrame(
        {
            "package": ["xfun", "knitr"],
            "source": "cran",
            "installed": True,
            "message": "",
            "category": pd.Series([None, None], dtype="string"),
            "version_recorded": pd.Series(["0.52", None], dtype="string"),
            "version_installed": pd.Series(["0.52", "1.50"], dtype="string"),
            "version_note": "",
        }
    )
    found = {
        "set_aside": None,
        "not_loading": None,
        "replaced": pd.DataFrame(
            {
                "package": ["knitr"],
                "from": ["1.50"],
                "to": ["1.46"],
                "needs": ["xfun"],
                "has": ["0.52"],
            }
        ),
        "unmet": pd.DataFrame(
            {"package": ["rmarkdown"], "needs": ["xfun"], "required": ["0.53"], "has": ["0.52"]}
        ),
    }
    out = rec._repro_load_check_apply(ir, found)
    assert out["version_installed"].iloc[1] == "1.46"
    assert (
        "moved from 1.50 to 1.46, the newest version that accepts the recorded xfun 0.52"
        in out["version_note"].iloc[1]
    )
    assert list(out.attrs["requirements"]["unmet"]["package"]) == ["rmarkdown"]
    recorded = {
        "deps": pd.DataFrame(
            {
                "package": ["xfun", "knitr"],
                "source": "cran",
                "ref": pd.Series([None, None], dtype="string"),
                "base": False,
                "version": pd.Series(["0.52", None], dtype="string"),
                "recorded_from": "renv.lock",
            }
        ),
        "kept_with_r": pd.DataFrame(
            {"package": pd.Series([], dtype="string"), "version": pd.Series([], dtype="string")}
        ),
        "dates": [],
        "date_failed": False,
        "snapshot_date": None,
        "requirements": out.attrs["requirements"],
    }
    vp = {
        "r_versions": ["4.3.1"],
        "renv_packages": pd.DataFrame(
            {
                "file_name": ["renv.lock"],
                "package": ["xfun"],
                "version": ["0.52"],
                "source": ["Repository"],
            }
        ),
        "session_packages": None,
        "pin_dates": None,
    }
    txt = "\n".join(
        x
        for x in rec._repro_recorded_report(recorded, out, vp, "process") or []
        if isinstance(x, str)
    )
    assert (
        "an unlisted package was moved to an older version: knitr from 1.50 to 1.46 (it needs "
        "xfun newer than the recorded 0.52)" in txt
    )
    assert (
        "A requirement was not met: rmarkdown needs xfun >= 0.53, but the recorded xfun is 0.52"
        in txt
    )
    # a script that stops on such a version counts as a package problem, not an error in the code
    assert outcomes._repro_failure_reason(
        ["errored", "errored"],
        [
            "Error: namespace 'xfun' 0.52 is already loaded, but >= 0.54 is required",
            "namespace 'scales' 1.2.1 is being loaded, but >= 1.4.0 is required",
        ],
    ) == ["package", "package"]


def test_load_check_reads_what_was_moved_and_left_unmet(tmp_path: Path) -> None:
    """the load check's results file carries the moved packages and the unmet requirements"""
    path = tmp_path / "r.rds"
    code = (
        "saveRDS(list(set_aside = NULL, not_loading = NULL, replaced = data.frame(package = 'knitr', "
        "from = '1.50', to = '1.46', needs = 'xfun', has = '0.52', stringsAsFactors = FALSE), "
        "unmet = data.frame(package = 'rmarkdown', needs = 'xfun', required = '0.53', has = '0.52', "
        f"stringsAsFactors = FALSE)), {str(path)!r})"
    )
    res = core._run_r(code, timeout=120)
    if res is None or not path.exists():
        pytest.skip("Rscript not available")
    found = rec._read_found(str(path))
    assert found is not None
    assert list(found["replaced"]["to"]) == ["1.46"]
    assert list(found["unmet"]["required"]) == ["0.53"]
    assert found["set_aside"] is None


def test_install_script_takes_a_recorded_version_from_the_dated_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """the recorded version is taken from the repository when it has it, else built; a build
    that only warned gives its reason; with a copy of CRAN of one date, the script installs
    from it (#652)"""
    script = core._INSTALL_ONE_R
    assert "repo_versions[[pkg]], version" in script
    assert "the recorded version does not build on R " in script
    assert 'paste0("https://packagemanager.posit.co/cran/", snapshot_date)' in script
    calls: list[dict[str, Any]] = []

    def fake_install_r(mode: str, lib_dir: str, **values: Any) -> dict[str, Any]:
        calls.append({"mode": mode, **values})
        if mode == "check_main":
            return {"ok": True, "skipped": False}
        return {"ok": True, "msg": "", "version_installed": "1.0", "version_note": ""}

    monkeypatch.setattr(core, "_install_r", fake_install_r)
    deps = pd.DataFrame({"package": ["a"], "source": ["cran"], "ref": [None], "version": ["1.0"]})
    out = core.repro_install_deps(deps, tmp_path / "lib", snapshot_date="2025-11-18")
    assert bool(out["installed"].iloc[0]) is True
    assert [c.get("snapshot_date") for c in calls if c["mode"] == "install"] == ["2025-11-18"]
    calls.clear()
    core.repro_install_deps(deps, tmp_path / "lib")
    assert [c.get("snapshot_date") for c in calls if c["mode"] == "install"] == [None]


def test_docker_image_with_sysreqs_builds_a_derived_image_only_when_ubuntu_lacks_a_library(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """.repro_docker_image_with_sysreqs builds a derived image only when Ubuntu lacks a
    library (#652, point 2)"""
    built: dict[str, list[str]] = {}
    asked: dict[str, Any] = {}
    ubuntu = {"ID": "ubuntu", "VERSION_ID": "24.04", "VERSION_CODENAME": "noble"}
    state: dict[str, Any] = {"os": ubuntu, "have": ["libcurl4-openssl-dev", "libgdal-dev"]}
    messages: list[str] = []

    def sysreqs(pkgs: Any, distribution: str = "ubuntu", release: str = "24.04") -> Any:
        asked["release"] = release
        return ["libtesseract-dev", "libcurl4-openssl-dev", "tesseract-ocr-eng"]

    def lacks(image: str, debs: Any, timeout: float = 120) -> Any:
        return {"os": state["os"], "missing": [d for d in debs if d not in state["have"]]}

    def build(tag: str, dir_: str, timeout: float = 900, log: str | None = None) -> bool:
        built[tag] = (Path(dir_) / "Dockerfile").read_text().splitlines()
        return True

    monkeypatch.setattr(docker, "_repro_sysreqs", sysreqs)
    monkeypatch.setattr(docker, "_repro_docker_image_lacks", lacks)
    monkeypatch.setattr(docker, "_repro_docker_build", build)
    monkeypatch.setattr(docker, "_repro_docker_image_exists", lambda tag, timeout=30: tag in built)
    monkeypatch.setattr(
        docker, "_message", lambda *parts: messages.append("".join(map(str, parts)))
    )
    with_libs = docker._repro_docker_image_with_sysreqs
    # nothing to install: the image as it is, and nothing asked
    assert with_libs("img:1", []) == "img:1"
    assert "release" not in asked
    # two libraries missing: a derived image, named after the Dockerfile
    tag = with_libs("img:1", ["tesseract"])
    assert messages[-1].startswith(
        "[repro/docker]   Adding 2 system libraries to the image for tesseract: "
        "libtesseract-dev, tesseract-ocr-eng"
    )
    assert re.fullmatch(r"metacheck_run_[0-9a-f]{12}", tag)
    assert tag.debs == ["libtesseract-dev", "tesseract-ocr-eng"]  # type: ignore[attr-defined]
    assert asked["release"] == "24.04"
    df = built[str(tag)]
    assert df[0] == "FROM img:1"
    assert df[1] == "USER root"
    assert df[3].startswith(
        "RUN apt-get update && apt-get install -y --no-install-recommends "
        "libtesseract-dev tesseract-ocr-eng && "
    )
    assert re.fullmatch(r"USER [0-9]+:[0-9]+", df[4])
    # the same needs give the same tag, and the image built earlier is used, not built again
    again = with_libs("img:1", ["tesseract"])
    assert messages[-1].startswith(
        "[repro/docker]   Using the image built earlier with 2 system libraries added: "
        "libtesseract-dev, tesseract-ocr-eng"
    )
    assert str(again) == str(tag)
    assert len(built) == 1
    # all there: the image as it is
    state["have"] = [*state["have"], "libtesseract-dev", "tesseract-ocr-eng"]
    assert with_libs("img:1", ["tesseract"]) == "img:1"
    state["have"] = ["libcurl4-openssl-dev"]
    # not Ubuntu: nothing asked and the image as it is
    state["os"] = {"ID": "debian", "VERSION_ID": "12"}
    asked.clear()
    assert with_libs("img:1", ["tesseract"]) == "img:1"
    assert "release" not in asked
    state["os"] = ubuntu
    # the image cannot be asked: as it is
    monkeypatch.setattr(docker, "_repro_docker_image_lacks", lambda *a, **k: None)
    assert with_libs("img:1", ["tesseract"]) == "img:1"
    # the list cannot be read: as it is
    monkeypatch.setattr(docker, "_repro_docker_image_lacks", lacks)
    monkeypatch.setattr(docker, "_repro_sysreqs", lambda *a, **k: None)
    assert with_libs("img:1", ["tesseract"]) == "img:1"
    # the build fails: as it is, with a message that quotes the build's last lines
    monkeypatch.setattr(docker, "_repro_sysreqs", lambda *a, **k: ["libtesseract-dev"])

    def failing(tag: str, dir_: str, timeout: float = 900, log: str | None = None) -> bool:
        assert log is not None
        Path(log).write_text(
            "Step 3/4 : RUN apt-get update\nE: guard: docker build is not allowed\n"
        )
        return False

    monkeypatch.setattr(docker, "_repro_docker_build", failing)
    out = with_libs("img:1", ["tesseract"])
    assert out == "img:1"
    assert messages[-2].startswith("[repro/docker]   Adding 1 system library")
    assert messages[-1] == (
        "[repro/docker]   The image could not be built (Step 3/4 : RUN apt-get update | E: guard: "
        "docker build is not allowed); the run uses img:1 as it is."
    )


def test_docker_remove_image_touches_only_derived_images(monkeypatch: pytest.MonkeyPatch) -> None:
    """.repro_docker_remove_image touches only derived images (#652, point 2)"""
    seen: list[list[str]] = []
    monkeypatch.setattr(
        docker, "_docker", lambda args, **kw: seen.append(list(args)) or {"status": 1}
    )
    docker._repro_docker_remove_image("ghcr.io/scienceverse/metacheck_r_large:latest")
    assert seen == []
    docker._repro_docker_remove_image("metacheck_run_0123456789ab")
    assert seen == [["rmi", "-f", "metacheck_run_0123456789ab"]]


def test_sysreqs_reads_posits_list_in_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    """.repro_sysreqs names the Ubuntu packages, from Posit's list (request mocked; #652)"""
    import httpx

    from metacheck import http

    urls: list[str] = []

    def fake(method: str, url: str, **kw: Any) -> httpx.Response:
        urls.append(url)
        body = {
            "requirements": [
                {
                    "name": "tesseract",
                    "requirements": {"packages": ["libtesseract-dev", "tesseract-ocr-eng"]},
                },
                {
                    "name": "curl",
                    "requirements": {"packages": ["libcurl4-openssl-dev", "Bad Name"]},
                },
            ]
        }
        return httpx.Response(200, json=body, request=httpx.Request(method, url))

    monkeypatch.setattr(http, "request", fake)
    debs = docker._repro_sysreqs(["tesseract", "not a name", None, "tesseract"])
    assert debs == ["libtesseract-dev", "tesseract-ocr-eng", "libcurl4-openssl-dev"]
    assert urls == [
        "https://packagemanager.posit.co/__api__/repos/cran/sysreqs?distribution=ubuntu"
        "&release=24.04&pkgname=tesseract"
    ]
    assert docker._repro_sysreqs([]) == []
    assert docker._repro_sysreqs([None, "not a name"]) == []
    # in groups of 40 names
    urls.clear()
    docker._repro_sysreqs([f"p{i}" for i in range(45)])
    assert len(urls) == 2
    monkeypatch.setattr(http, "request", lambda *a, **k: None)
    assert docker._repro_sysreqs(["tesseract"]) is None


def test_sysreqs_leaves_out_unknown_name_and_keeps_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    """Port of test-reproducibility_check.R: '.repro_sysreqs leaves out a name Posit's list
    does not know, and keeps the rest (#589)'."""
    import re

    known = {
        "git2r": ["libgit2-dev", "libssl-dev"],
        "jqr": ["libjq-dev"],
        "dplyr": [],
    }
    asked: list[str] = []

    def fake_fetch(url: str) -> dict[str, Any] | None:
        asked.append(url)
        names = re.findall(r"(?<=pkgname=)[^&]+", url)
        if not all(n in known for n in names):
            return {"packages": [], "unknown": True}
        pkgs = [deb for n in names for deb in known[n]]
        return {"packages": pkgs, "unknown": False}

    monkeypatch.setattr(docker, "_repro_sysreqs_fetch", fake_fetch)
    assert set(docker._repro_sysreqs(["git2r", "limma", "jqr", "dplyr"]) or []) == {
        "libgit2-dev",
        "libssl-dev",
        "libjq-dev",
    }
    assert docker._repro_sysreqs(["limma"]) == []
    assert docker._repro_sysreqs(["limma", "minfi"]) == []
    # a request the list answers is asked once
    asked.clear()
    assert set(docker._repro_sysreqs(["git2r", "jqr"]) or []) == {
        "libgit2-dev",
        "libssl-dev",
        "libjq-dev",
    }
    assert len(asked) == 1

    # the list could not be read: None, also when only a later half fails
    def fake_fetch_later_fail(url: str) -> dict[str, Any] | None:
        names = re.findall(r"(?<=pkgname=)[^&]+", url)
        if names == ["jqr"]:
            return None
        if not all(n in known for n in names):
            return {"packages": [], "unknown": True}
        pkgs = [deb for n in names for deb in known[n]]
        return {"packages": pkgs, "unknown": False}

    monkeypatch.setattr(docker, "_repro_sysreqs_fetch", fake_fetch_later_fail)
    assert docker._repro_sysreqs(["git2r", "limma", "jqr"]) is None


def test_sysreqs_fetch_classifies_unrecognized_package_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_repro_sysreqs_fetch marks Posit's 'unrecognized package id' refusal as unknown=True."""
    import httpx

    from metacheck import http

    url = "https://packagemanager.posit.co/__api__/repos/cran/sysreqs?distribution=ubuntu&release=24.04&pkgname=limma"

    monkeypatch.setattr(
        http,
        "request",
        lambda m, u, **k: httpx.Response(
            400,
            text='{"code": 1, "error": "unrecognized package id: limma"}',
            request=httpx.Request(m, u),
        ),
    )
    assert docker._repro_sysreqs_fetch(url) == {"packages": [], "unknown": True}

    monkeypatch.setattr(
        http,
        "request",
        lambda m, u, **k: httpx.Response(500, text="server error", request=httpx.Request(m, u)),
    )
    assert docker._repro_sysreqs_fetch(url) is None

    monkeypatch.setattr(http, "request", lambda *a, **k: None)
    assert docker._repro_sysreqs_fetch(url) is None
