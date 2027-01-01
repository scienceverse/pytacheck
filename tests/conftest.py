"""Shared pytest fixtures."""

from __future__ import annotations

import contextlib
import ipaddress
import os
import socket
import sys
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from metacheck._env import fold_to_legacy

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))  # makes the `parity` harness importable

# The tests set and read only the old names. Fold any METACHECK_* twin from the shell into
# its old name first, or it would shadow the folders below (and keep an API key alive).
fold_to_legacy()

# Hermetic module system: no user/project config files and no installed
# packs from the real data dir, unless the caller set these explicitly.
_CALLER_DATA_DIR = os.environ.get("PYTACHECK_DATA_DIR")
os.environ.setdefault("PYTACHECK_CONFIG", "none")
os.environ.pop("PYTACHECK_API_KEY", None)  # the API tests start without a key

UPSTREAM = ROOT / "upstream" / "metacheck"
FIXTURES = UPSTREAM / "tests" / "testthat" / "fixtures"


def pytest_configure(config: pytest.Config) -> None:
    # the parity cases' tiers (parity/corpus.toml): `pytest -m "parity and tier1"`
    config.addinivalue_line(
        "markers", "tier1: parity cases on the realistic corpus (parity/corpus.toml)"
    )
    config.addinivalue_line("markers", "tier2: parity cases on synthetic edge-case inputs")


def _require_r() -> bool:
    return os.environ.get("METACHECK_REQUIRE_R", "").strip().lower() in ("1", "true", "yes", "on")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Iterator[None]:
    """With METACHECK_REQUIRE_R set (the r-engine CI job), a test that needs R fails where it
    would be skipped: a run that skipped its real-R tests must not pass as one that ran them."""
    outcome = yield
    report = outcome.get_result()  # type: ignore[attr-defined]
    needs_r = item.get_closest_marker("r") or item.get_closest_marker("r_root")
    if report.skipped and needs_r and _require_r() and not hasattr(report, "wasxfail"):
        reason = report.longrepr[-1] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome = "failed"
        report.longrepr = f"skipped, but METACHECK_REQUIRE_R is set: {reason}"


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector: pytest.Collector) -> Iterator[None]:
    """With METACHECK_REQUIRE_R set, a whole file skipped while it is collected (a
    ``pytest.importorskip`` at its top) fails too: its real-R tests would never be seen."""
    outcome = yield
    report = outcome.get_result()  # type: ignore[attr-defined]
    if report.skipped and _require_r() and isinstance(collector, pytest.Module):
        reason = report.longrepr[-1] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome = "failed"
        report.longrepr = f"skipped while collected, but METACHECK_REQUIRE_R is set: {reason}"


@pytest.fixture(autouse=True)
def _r_runs_allowed() -> None:
    """A test that calls ``rengine.stop_runs`` or ``rengine.shutdown`` stops R runs for the
    whole process until ``allow_runs`` (a server's lifespan allows them again when it ends):
    each test starts with them allowed."""
    rengine = sys.modules.get("metacheck.rengine")
    if rengine is not None:
        rengine.allow_runs()


@pytest.fixture(scope="session")
def upstream_dir() -> Path:
    """The pinned metacheck checkout (git submodule)."""
    if not (UPSTREAM / "DESCRIPTION").exists():
        pytest.skip("upstream/metacheck submodule not checked out")
    return UPSTREAM


@pytest.fixture(scope="session")
def fixtures_dir(upstream_dir: Path) -> Path:
    """metacheck's testthat fixtures directory."""
    return upstream_dir / "tests" / "testthat" / "fixtures"


@pytest.fixture
def demo():
    import metacheck as pc

    return pc.demopaper()


@pytest.fixture
def psychsci(fixtures_dir: Path):
    import metacheck as pc

    return pc.read(fixtures_dir / "psychsci")


@pytest.fixture(autouse=True)
def _isolated_state(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep logs and caches out of the user's home directory."""
    base = tmp_path_factory.getbasetemp()
    monkeypatch.setenv("PYTACHECK_LOG", str(base / "pytacheck.log.jsonl"))
    monkeypatch.setenv("PYTACHECK_CACHE_DIR", str(base / "cache"))
    if not _CALLER_DATA_DIR:
        monkeypatch.setenv("PYTACHECK_DATA_DIR", str(base / "data"))


@pytest.fixture(autouse=True)
def _no_http_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Courtesy delays and retry backoff are pointless against mocks."""
    monkeypatch.setenv("PYTACHECK_NO_SLEEP", "1")


@pytest.fixture(autouse=True)
def _no_rate_limit_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rate limit one test records (a host's reset) is not the next test's."""
    from metacheck import http

    monkeypatch.setattr(http, "_host_reset", {})
    monkeypatch.setattr(http, "_LONG_WAIT_TOLD", {})


@pytest.fixture(autouse=True)
def _no_session_memory() -> Iterator[None]:
    """Answers one test leaves in a session memo (a DOI's URL) are not the next test's."""
    from metacheck.archives._memo import clear_session_memos

    clear_session_memos()
    yield
    clear_session_memos()


@pytest.fixture(autouse=True)
def _key_state_in_tmp(tmp_path: Path) -> Iterator[None]:
    """What metacheck keeps between sessions (key problems, ResearchBox's count of boxes it
    could not find) goes to a folder of the test, and the keys checked in this process are
    forgotten: one test's key never changes the next one's."""
    from metacheck.archives import api_keys
    from metacheck.utils import local_options

    api_keys._CHECKED.clear()
    with local_options({"metacheck.state.dir": str(tmp_path / "state")}):
        yield
    api_keys._CHECKED.clear()


@pytest.fixture(autouse=True)
def _no_online_db_checks() -> Iterator[None]:
    """Same offline test defaults as upstream tests/testthat/setup.R: no online
    snapshot lookups or daily database refresh checks during tests."""
    from metacheck.utils import local_options

    with local_options(
        {
            "metacheck.snapshot.url": False,
            "metacheck.flora.check": False,
            "metacheck.rw.check": False,
            "metacheck.journals.check": False,
            "metacheck.pps.check": False,
        }
    ):
        yield


@pytest.fixture(autouse=True)
def _default_report_type() -> None:
    """A type of report one test sets for the session is not the next test's."""
    blocks = sys.modules.get("metacheck.report.blocks")
    if blocks is not None:
        blocks._report_type_state.clear()


@pytest.fixture
def full_report() -> str:
    """The interactive report with a section for every module, not the default checklist."""
    from metacheck.report.blocks import report_type

    return report_type("full")


@pytest.fixture(autouse=True)
def _no_remembered_file_servers() -> Iterator[None]:
    """The OSF file servers a listing remembered (``_osf_file_server_remember``) are kept for the
    session, so no test starts from another test's memo."""
    from metacheck.archives import download

    download._OSF_FILE_SERVER_MEMO.clear()
    yield
    download._OSF_FILE_SERVER_MEMO.clear()


@pytest.fixture(autouse=True)
def _concepts_as_metacheck(monkeypatch: pytest.MonkeyPatch) -> None:
    """data_check's concepts come from metacheck's rules/LLM tier, not the local
    classifier (a model download); tests/datacheck_concepts opts back in."""
    monkeypatch.setenv("METACHECK_CONCEPTS", "llm")


@pytest.fixture(autouse=True)
def _python_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python runs the checks, whatever R this computer has (where R runs metacheck, R is the
    app's default); tests/rengine switches R on where it needs it."""
    monkeypatch.setenv("METACHECK_APP_R_ENGINE", "off")
    monkeypatch.setenv("METACHECK_API_ENGINE", "python")


# -- hygiene: a test not marked `network` never reaches the internet ---------------
#
# A request a test forgets to mock goes out for real, and the offline suite
# (`-m "not network and not r"`) then waits on the network and fails without it.
# A socket connecting to anything but loopback, or to a local proxy the
# environment configures (`HTTPS_PROXY`, ...), fails the test there and then;
# loopback and Unix sockets work as before. A name lookup alone is allowed: it
# sends no request (`online()` makes one), and the connection that would follow
# it is caught. `no_network()` (tests/httpmock.py) patches the same methods
# inside a test and, when it ends, puts back what it found (this guard), so the
# two nest.


def _is_loopback(host: Any) -> bool:
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return bool(host == "localhost")


def _local_proxy_ports() -> set[int]:
    ports = set()
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        for value in filter(None, (os.environ.get(name), os.environ.get(name.upper()))):
            url = urlsplit(value if "://" in value else f"http://{value}")
            with contextlib.suppress(ValueError):  # not a port number
                if _is_loopback(url.hostname):
                    ports.add(url.port or 80)
    return ports


@pytest.fixture(autouse=True)
def _no_internet(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("network"):
        return
    proxies = _local_proxy_ports()
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex

    def check(sock: socket.socket, address: Any) -> None:
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return
        local = _is_loopback(address[0])
        if local and address[1] not in proxies:
            return
        pytest.fail(
            f"the test reached for the internet (connect to {address!r}"
            f"{', a proxy' if local else ''}): mock the request (tests/httpmock.py) "
            "or mark the test `network`"
        )

    def guarded_connect(self: socket.socket, address: Any) -> None:
        check(self, address)
        return connect(self, address)

    def guarded_connect_ex(self: socket.socket, address: Any) -> int:
        check(self, address)
        return connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)


@pytest.fixture(scope="session", autouse=True)
def _databases_as_shipped(tmp_path_factory: pytest.TempPathFactory) -> None:
    """The guard holds in the test process only. A program that a test starts (the hosted app's
    check) looked for newer databases, as metacheck does once a day, and kept them in the data
    folder that all tests of a worker share. The parity cases after it then compared today's
    FLoRA with the one R had read. So that look is already done for today."""
    from metacheck.db.online import _db_stamp

    for name in ("FLoRA", "journals", "pps", "retractionwatch"):
        _db_stamp(tmp_path_factory.getbasetemp() / "data" / f"{name}_checked.txt")


# -- hygiene: tests write to tmp_path, never into the checkout's root ---------------
#
# A function that saves files takes metacheck's default ``save_path = "."``
# (``paper_write()``, ``grobid_to_bibr()``, ``convert()``, the CLI's ``read``),
# and pytest runs in the checkout, so a test that forgets the path leaves a
# paper JSON in the repository root. Any new entry there fails the run; a
# warning names the test it appeared in (with pytest-xdist, also any test that
# ran at the same time).

# what pytest, its plugins and the linters themselves keep in the root: CI runs
# `pytest --cov --cov-report=xml`, and pytest-cov writes coverage.xml before
# pytest_sessionfinish (and .coverage.<suffix> files in parallel mode)
_ROOT_TOOL_ENTRIES = frozenset(
    {
        ".pytest_cache",
        ".hypothesis",
        ".ruff_cache",
        ".mypy_cache",
        ".benchmarks",
        "coverage.xml",
        "coverage.json",
        "coverage.lcov",
        "htmlcov",
    }
)


def _root_entries() -> frozenset[str]:
    return frozenset(
        p.name
        for p in ROOT.iterdir()
        if p.name not in _ROOT_TOOL_ENTRIES and not p.name.startswith(".coverage")
    )


def _is_xdist_worker(config: pytest.Config) -> bool:
    return hasattr(config, "workerinput")


_ROOT_BEFORE = pytest.StashKey[frozenset[str]]()
_ROOT_NEW = pytest.StashKey[list[str]]()


def pytest_sessionstart(session: pytest.Session) -> None:
    session.config.stash[_ROOT_BEFORE] = _root_entries()


@pytest.fixture(autouse=True)
def _no_files_in_the_root() -> Iterator[None]:
    before = _root_entries()
    yield
    new = sorted(_root_entries() - before)
    if new:
        warnings.warn(
            f"{', '.join(new)} appeared in the repository root during this test: "
            "write to tmp_path instead",
            stacklevel=1,
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _is_xdist_worker(session.config) or _ROOT_BEFORE not in session.config.stash:
        return
    new = sorted(_root_entries() - session.config.stash[_ROOT_BEFORE])
    if new:
        session.config.stash[_ROOT_NEW] = new
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter: Any, exitstatus: int, config: pytest.Config) -> None:
    new = config.stash.get(_ROOT_NEW, None)
    if new:
        terminalreporter.write_sep(
            "=",
            f"tests left {', '.join(new)} in the repository root {ROOT} (see the warnings "
            "for the test; write to tmp_path instead)",
            red=True,
        )
