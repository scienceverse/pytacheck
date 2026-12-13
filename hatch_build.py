"""Build the C reader of R's serialization format, where a C compiler is available.

``metacheck.datacheck._rdata_c`` reads ``.rds`` and ``.RData`` files about ten
times faster than the Python reader in ``_files_rdata.py``, which builds the
same objects and is used when the extension is missing. So the extension is
optional: without a C compiler (or with ``METACHECK_PURE_PYTHON=1``) the wheel
is pure Python, as before, and nothing fails.

A wheel with the extension is tagged ``cp311-abi3-<platform>``: it uses the
limited C API of Python 3.11, so one build serves every supported version. An
editable install (``uv sync``) builds it in place, next to its source.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

EXTENSIONS = (
    ("metacheck._scan_c", "src/metacheck/_scan_c.c", "metacheck"),
    ("metacheck.datacheck._rdata_c", "src/metacheck/datacheck/_rdata_c.c", "metacheck/datacheck"),
    ("metacheck.codecheck._rparse_c", "src/metacheck/codecheck/_rparse_c.c", "metacheck/codecheck"),
)
EXTENSION = EXTENSIONS[0][0]
SOURCE = EXTENSIONS[0][1]
LIMITED_API = "0x030B0000"  # 3.11, the oldest supported Python


def _no_compiler_dialog() -> bool:
    """Whether calling the C compiler is safe from a GUI prompt.

    On macOS without the Command Line Tools, ``clang`` is a stub that opens a
    dialog offering to install them; only call it when they are installed.
    """
    if sys.platform != "darwin":
        return True
    try:
        done = subprocess.run(
            ["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and Path(done.stdout.strip()).is_dir()


def _build(root: Path, tmp: str, inplace: bool) -> list[tuple[Path, str]]:
    """Compile all present C extensions (objects in *tmp*); ``(built_path, pkg_dir)`` pairs."""
    from setuptools import Distribution, Extension

    specs = [(name, src, pkg) for name, src, pkg in EXTENSIONS if (root / src).is_file()]
    if not specs:
        return []
    exts = [
        Extension(
            name,
            sources=[src],
            py_limited_api=True,
            define_macros=[("Py_LIMITED_API", LIMITED_API)],
        )
        for name, src, _ in specs
    ]
    dist = Distribution({"name": "metacheck", "ext_modules": exts, "package_dir": {"": "src"}})
    cmd: Any = dist.get_command_obj("build_ext")
    cmd.build_temp = os.path.join(tmp, "temp")
    cmd.build_lib = os.path.join(tmp, "lib")
    cmd.inplace = inplace
    with contextlib.chdir(root):
        cmd.ensure_finalized()
        cmd.run()
        return [(Path(cmd.get_ext_fullpath(name)).resolve(), pkg) for name, _, pkg in specs]


class CustomBuildHook(BuildHookInterface):  # type: ignore[type-arg]
    _tmp: str | None = None

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:  # noqa: ARG002
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if self.target_name != "wheel":
            return
        if os.environ.get("METACHECK_PURE_PYTHON", "").strip() not in ("", "0"):
            return
        root = Path(self.root)
        if not any((root / src).is_file() for _, src, _ in EXTENSIONS) or not _no_compiler_dialog():
            return
        self._tmp = tempfile.mkdtemp(prefix="metacheck-build-")
        try:
            built = _build(root, self._tmp, inplace=version == "editable")
        except (Exception, SystemExit) as exc:  # the Python implementations take over
            self.app.display_warning(
                f"metacheck: the optional C extensions were not built ({exc}); "
                "pure-Python fallbacks are used instead."
            )
            return
        if not built or version == "editable":
            return  # in place, found through the editable path
        for path, pkg in built:
            build_data["force_include"][str(path)] = f"{pkg}/{path.name}"
        build_data["pure_python"] = False
        platform = sysconfig.get_platform().replace("-", "_").replace(".", "_")
        build_data["tag"] = f"cp311-abi3-{platform}"
