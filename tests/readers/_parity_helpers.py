"""Helpers of the parity cases of the readers area (parity/cases/readers*.yaml)."""

from __future__ import annotations

from parity.cases import case_path


def paths(*rel: str) -> list[str]:
    """The absolute paths of files of the checkout, as ``$file`` gives them (R's ``file.path(root, ...)``)."""
    return [case_path(r).as_posix() for r in rel]
