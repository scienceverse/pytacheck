"""Repository governance and long-term archival classification (port of ``R/repo-archival.R``)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import pandas as pd

__all__ = ["repo_archival_info"]

_NC_ARCHIVAL = frozenset(
    {
        "zenodo",
        "dspace",
        "psycharchives",
        "dspace7",
        "researchdata4tu",
        "dataverse",
        "dryad",
        "icpsr",
        "reshare",
        "dataone",
        "ldbase",
        "fsd",
        "seq",
        "geo",
        "bioproject",
        "sra",
        "ena",
        "arrayexpress",
        "ddbj",
    }
)
_OSF_REG_RX = re.compile(r"osf\.io/registrations/|10\.17605/osf\.io/", re.IGNORECASE)
_COMMERCIAL_HOST_RX = re.compile(
    r"(?:figshare\.com|github\.com|gitlab\.com|bitbucket\.org|mendeley\.com|"
    r"kaggle\.com|huggingface\.co|codeocean\.com|dropbox\.com|"
    r"drive\.google\.com|onedrive\.live\.com)",
    re.IGNORECASE,
)
_MUTABLE_HOST_RX = re.compile(
    r"(?:github\.com|gitlab\.com|bitbucket\.org|huggingface\.co|kaggle\.com|"
    r"dropbox\.com|drive\.google\.com)",
    re.IGNORECASE,
)


def repo_archival_info(
    repo_type: Sequence[Any], repo_url: Sequence[Any] | None = None
) -> pd.DataFrame:
    """Classify repository governance (non-commercial vs commercial) and archival suitability."""
    types = [str(t).lower() if t is not None else "" for t in repo_type]
    urls = (
        [str(u) if u is not None else "" for u in repo_url]
        if repo_url is not None
        else [""] * len(types)
    )
    govs: list[str] = []
    archs: list[Any] = []
    notes: list[str] = []

    for rt, ru in zip(types, urls, strict=True):
        if rt in _NC_ARCHIVAL:
            govs.append("non_commercial")
            archs.append(True)
            notes.append(
                "Non-commercial repository with persistent identifiers and long-term preservation."
            )
        elif rt == "cran":
            govs.append("non_commercial")
            archs.append(True)
            notes.append("Non-commercial community archive (CRAN).")
        elif rt == "ckan":
            govs.append("non_commercial")
            archs.append(True)
            notes.append("Public or institutional data portal (CKAN).")
        elif rt == "osf":
            govs.append("non_commercial")
            is_reg = bool(_OSF_REG_RX.search(ru))
            archs.append(is_reg)
            notes.append(
                "Non-profit OSF registration (frozen archival snapshot with persistent identifier)."
                if is_reg
                else "Non-profit OSF project, but mutable unless frozen as a registration or "
                "archived on Zenodo/PsychArchives."
            )
        elif rt in ("figshare", "mendeley"):
            govs.append("commercial")
            archs.append(True)
            notes.append("Commercial platform (mints DOIs, but operated by a commercial entity).")
        elif rt in ("github", "gitlab", "bitbucket"):
            govs.append("commercial")
            archs.append(False)
            notes.append(
                "Commercial code host; mutable repository without long-term archival guarantee "
                "(archive a release on Zenodo or Software Heritage)."
            )
        elif rt == "researchbox":
            govs.append("commercial")
            archs.append(False)
            notes.append(
                "ResearchBox does not provide persistent DOIs or certified long-term archival preservation."
            )
        elif rt == "file_share":
            govs.append("commercial")
            archs.append(False)
            notes.append(
                "Commercial file-sharing service; not a research repository and unsuitable for "
                "long-term archiving."
            )
        elif rt in ("registry", "unknown", "datacite") and _COMMERCIAL_HOST_RX.search(ru):
            govs.append("commercial")
            is_mut = bool(_MUTABLE_HOST_RX.search(ru))
            archs.append(not is_mut)
            notes.append(
                "Commercial platform without guaranteed long-term archival immutability."
                if is_mut
                else "Commercial repository."
            )
        elif rt == "registry":
            govs.append("non_commercial")
            archs.append(True)
            notes.append("Recognised research data repository in re3data.")
        else:
            govs.append("unknown")
            archs.append(pd.NA)
            notes.append(
                "Governance and archival preservation status could not be determined automatically."
            )

    return pd.DataFrame(
        {
            "repo_url": pd.Series(urls, dtype="string"),
            "repo_type": pd.Series(types, dtype="string"),
            "governance": pd.Series(govs, dtype="string"),
            "archival": pd.Series(archs, dtype="boolean"),
            "archival_note": pd.Series(notes, dtype="string"),
        }
    )
