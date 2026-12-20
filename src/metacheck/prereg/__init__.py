"""Study registry identifier finder and registry readers (port of ``R/prereg-*.R``)."""

from __future__ import annotations

from metacheck.prereg.aea import aea_info
from metacheck.prereg.asr import asr_info
from metacheck.prereg.ctgov import ctgov_info
from metacheck.prereg.ctis import ctis_info
from metacheck.prereg.drks import drks_info
from metacheck.prereg.euctr import euctr_info
from metacheck.prereg.ictrp import ictrp_info
from metacheck.prereg.inplasy import inplasy_info
from metacheck.prereg.isrctn import isrctn_info
from metacheck.prereg.pcte import pcte_info
from metacheck.prereg.prospero import prospero_info
from metacheck.prereg.registries import registration_ids

__all__ = [
    "aea_info",
    "asr_info",
    "ctgov_info",
    "ctis_info",
    "drks_info",
    "euctr_info",
    "ictrp_info",
    "inplasy_info",
    "isrctn_info",
    "pcte_info",
    "prospero_info",
    "registration_ids",
]
