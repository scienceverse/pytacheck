"""Data packages: check the folder or archive of files that comes with a paper.

A data package is what a researcher archives or shares with a paper: data,
code and documentation. This package opens one (a folder, a zip or tar
archive of it, or the link of a public repository on GitHub, GitLab, OSF or
Zenodo) and lists its files and folders; the checks themselves are the
modules of the ``datapackage`` pack in :mod:`metacheck.datapackage.modules`,
which every installation has (``datapackage::package_files`` and so on).
:func:`check_package` runs them on a package and :func:`report_package` writes
the report; ``metacheck package PATH`` is the command line for both.

These checks are pytacheck's own: metacheck has no counterpart, so they are
not part of the ``metacheck::`` modules that mirror it.
"""

from __future__ import annotations

from metacheck.datapackage._check import (
    DEFAULT_PRESET,
    check_package,
    package_selection,
    report_package,
)
from metacheck.datapackage._findings import (
    CHECKLIST_COLUMNS,
    FINDING_COLUMNS,
    checklist_frame,
    findings_frame,
    status_from_findings,
    traffic_light,
)
from metacheck.datapackage._listing import DIR_COLUMNS, FILE_COLUMNS, list_dirs, list_files
from metacheck.datapackage._open import (
    ARCHIVE_SUFFIXES,
    PACKAGE_ERROR_CODES,
    AcquisitionProvenance,
    NestedArchiveInfo,
    NestedArchiveReadme,
    OpenedPackage,
    PackageError,
    is_archive,
    open_package,
)
from metacheck.datapackage._remote import (
    ALLOWED_HOSTS,
    FOURTU_MAX_FILES,
    ZENODO_MAX_FILES,
    FetchedArchive,
    RepositoryLink,
    fetch_archive,
    fetch_archive_info,
    is_link,
    open_link,
    parse_link,
)
from metacheck.datapackage._session import package_for, using_package

__all__ = [
    "ALLOWED_HOSTS",
    "ARCHIVE_SUFFIXES",
    "CHECKLIST_COLUMNS",
    "DEFAULT_PRESET",
    "DIR_COLUMNS",
    "FILE_COLUMNS",
    "FINDING_COLUMNS",
    "FOURTU_MAX_FILES",
    "PACKAGE_ERROR_CODES",
    "ZENODO_MAX_FILES",
    "AcquisitionProvenance",
    "FetchedArchive",
    "NestedArchiveInfo",
    "NestedArchiveReadme",
    "OpenedPackage",
    "PackageError",
    "RepositoryLink",
    "check_package",
    "checklist_frame",
    "fetch_archive",
    "fetch_archive_info",
    "findings_frame",
    "is_archive",
    "is_link",
    "list_dirs",
    "list_files",
    "open_link",
    "open_package",
    "package_for",
    "package_selection",
    "parse_link",
    "report_package",
    "status_from_findings",
    "traffic_light",
    "using_package",
]
