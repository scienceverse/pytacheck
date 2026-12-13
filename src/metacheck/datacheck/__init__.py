"""data_check helpers (port of ``R/data_check_helpers.R`` and friends).

* :mod:`metacheck.datacheck.files` -- file classification, formats, manifests,
  study grouping, text sniffing and reading data files (``data_read_head()``);
* :mod:`metacheck.datacheck.columns` -- column typing, codebooks and labels;
* :mod:`metacheck.datacheck.checks` -- data-quality checks.

Public names are resolved lazily so importing the package stays cheap.
"""

from __future__ import annotations

import importlib
from typing import Any

# name -> submodule that defines it
_EXPORTS: dict[str, str] = {
    "data_classify_files": "metacheck.datacheck.files",
    "data_format": "metacheck.datacheck.files",
    "data_group_llm": "metacheck.datacheck.files",
    "data_is_manifest": "metacheck.datacheck.files",
    "data_read_head": "metacheck.datacheck.files",
    "data_study_roster": "metacheck.datacheck.files",
    "manifest_merge": "metacheck.datacheck.files",
    "rscript_path": "metacheck.datacheck.files",
    "text_peek": "metacheck.datacheck.files",
    "txt_classify_content": "metacheck.datacheck.files",
}

# private helpers resolved lazily so sibling packages (codebook_check, fair/rocrate)
# can import them cleanly from metacheck.datacheck without eager loading
_INTERNAL_EXPORTS: dict[str, str] = {
    "OutOfMemoryError": "metacheck.datacheck._memory_guard",
    "OutOfMemoryWarning": "metacheck.datacheck._memory_guard",
    "_answer_neutral": "metacheck.datacheck._relations",
    "_answer_numbers": "metacheck.datacheck._relations",
    "_col_answer_order": "metacheck.datacheck._relations",
    "_col_ordered_rank": "metacheck.datacheck.columns",
    "_col_ordered_text": "metacheck.datacheck.columns",
    "_col_shape_level": "metacheck.datacheck._relations",
    "_copy_how": "metacheck.datacheck._relations",
    "_data_read_file": "metacheck.datacheck._read_file",
    "_dv_ods_facts_combine": "metacheck.datacheck._spreadsheet_blocks",
    "_dv_ods_sheet_facts": "metacheck.datacheck._spreadsheet_blocks",
    "_excel_sheets_safe": "metacheck.datacheck._spreadsheet_blocks",
    "_file_facts_get": "metacheck.datacheck._read_file",
    "_file_facts_put": "metacheck.datacheck._read_file",
    "_file_scan_get": "metacheck.datacheck._read_file",
    "_file_scan_put": "metacheck.datacheck._read_file",
    "_memory_guard_needed": "metacheck.datacheck._memory_guard",
    "_memory_limit": "metacheck.datacheck._memory_guard",
    "_memory_reserve_bytes": "metacheck.datacheck._memory_guard",
    "_ods_inspect_blocks": "metacheck.datacheck._spreadsheet_blocks",
    "_ods_sheets_safe": "metacheck.datacheck._spreadsheet_blocks",
    "_read_excel_safe": "metacheck.datacheck._spreadsheet_blocks",
    "_read_ods_safe": "metacheck.datacheck._spreadsheet_blocks",
    "_recoded_copies": "metacheck.datacheck._relations",
    "_reorder_value_counts": "metacheck.datacheck._relations",
    "_reversed_items": "metacheck.datacheck._relations",
    "_run_memory_guarded": "metacheck.datacheck._memory_guard",
    "_scale_alpha_prefix": "metacheck.datacheck._checks_blocks",
    "_scale_block_is_ratinglike": "metacheck.datacheck._checks_blocks",
    "_scale_name_prefix": "metacheck.datacheck._checks_blocks",
    "_scale_number_groups": "metacheck.datacheck._checks_blocks",
    "_table_relations": "metacheck.datacheck._relations",
    "_warn_out_of_memory": "metacheck.datacheck._memory_guard",
    "_xlsx_inspect_sheet": "metacheck.datacheck._spreadsheet_blocks",
    "_xlsx_inspector": "metacheck.datacheck._spreadsheet_blocks",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name) or _INTERNAL_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module 'metacheck.datacheck' has no attribute {name!r}")
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
