"""Version information for pytacheck and the metacheck release it tracks."""

from __future__ import annotations

from typing import NotRequired, TypedDict

#: The distribution is "metacheck"; "pytacheck" is what installs before 0.4.0a1 are called.
DISTRIBUTION = "metacheck"
_OLD_DISTRIBUTION = "pytacheck"


def _installed_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    for name in (DISTRIBUTION, _OLD_DISTRIBUTION):
        try:
            return version(name)
        except PackageNotFoundError:
            continue
    return "0.0.0+unknown"  # pragma: no cover - running from a source tree


def __getattr__(name: str) -> str:
    if name == "__version__":
        val = _installed_version()
        globals()["__version__"] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _Upstream(TypedDict):
    repository: str
    branch: str
    commit: str
    version: str
    pull_request: NotRequired[int]
    base_commit: NotRequired[str]


#: The metacheck commit this release is verified against (see parity/UPSTREAM.toml).
UPSTREAM: _Upstream = {
    "repository": "https://github.com/scienceverse/metacheck",
    "branch": "dev",
    "commit": "3b373fb54c260df2564f190c026584b398870fc1",
    "version": "0.5.2.26",
}
