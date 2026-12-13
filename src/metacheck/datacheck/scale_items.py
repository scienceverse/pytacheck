"""Item-level psychometric scale tables (port of ``R/scale_items.R``).

metacheck ships three companion tables harvested from the OpenScales ``.osd``
definition files alongside :func:`metacheck.datacheck.scales.scales`:

* :func:`scale_meta` -- one row per instrument (metadata, domain, item counts,
  languages, and ``text_ok``).
* :func:`scale_items` -- one row per item (English wording, dimension, type,
  ground-truth ``reverse`` flag, 1-based ``position``).
* :func:`scale_scoring` -- one row per instrument-subscale (scoring method,
  item/reverse counts, reported Cronbach's ``alpha``, description).

The data are converted from ``data/{scale_meta,scale_items,scale_scoring}.rda``
into ``metacheck/resources/data/{scale_meta,scale_items,scale_scoring}.json.gz``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from metacheck.datacheck.scales import _bundled

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["scale_items", "scale_meta", "scale_scoring"]


def scale_meta() -> pd.DataFrame:
    """Psychometric Scale Metadata (metacheck's ``scale_meta`` data set).

    Port of ``R/scale_items.R`` (``data/scale_meta.rda``): one row per
    instrument with columns ``code``, ``name``, ``acronym``, ``collection``,
    ``license``, ``citation``, ``url``, ``domain``, ``n_items``,
    ``n_reverse``, ``languages`` and ``text_ok``. Returns a fresh copy.
    """
    return _bundled("scale_meta").copy()


def scale_items() -> pd.DataFrame:
    """Psychometric Scale Items (metacheck's ``scale_items`` data set).

    Port of ``R/scale_items.R`` (``data/scale_items.rda``): one row per item
    with columns ``code``, ``item_id``, ``text``, ``dimension``, ``type``,
    ``reverse`` and ``position``. Returns a fresh copy.
    """
    return _bundled("scale_items").copy()


def scale_scoring() -> pd.DataFrame:
    """Psychometric Scale Scoring (metacheck's ``scale_scoring`` data set).

    Port of ``R/scale_items.R`` (``data/scale_scoring.rda``): one row per
    instrument-subscale with columns ``code``, ``dimension``, ``method``,
    ``n_items``, ``n_reverse``, ``alpha`` and ``description``. Returns a fresh
    copy.
    """
    return _bundled("scale_scoring").copy()
