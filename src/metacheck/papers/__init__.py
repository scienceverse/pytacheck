"""Paper objects in the bibr schema, and reading/writing them."""

from metacheck.papers.citations import (
    export_references,
    paper_to_bibtex,
    paper_to_csl_json,
    paper_to_ris,
)
from metacheck.papers.extraction import extraction_quality
from metacheck.papers.io import (
    coerce_paper,
    demofile,
    demopaper,
    from_bibr,
    paper,
    paper_to_json,
    paper_write,
    read_bibr,
    test_paper,
)
from metacheck.papers.locations import attach_page_numbers, pdf_highlights
from metacheck.papers.model import Paper, PaperList, is_paper, is_paper_list
from metacheck.papers.schema import empty_table, load_schema
from metacheck.papers.tables import as_paper_list, paper_id, paper_table, ref_table
from metacheck.papers.validate import PaperValidationError, paper_validate

__all__ = [
    "Paper",
    "PaperList",
    "PaperValidationError",
    "as_paper_list",
    "attach_page_numbers",
    "coerce_paper",
    "demofile",
    "demopaper",
    "empty_table",
    "export_references",
    "extraction_quality",
    "from_bibr",
    "is_paper",
    "is_paper_list",
    "load_schema",
    "paper",
    "paper_id",
    "paper_table",
    "paper_to_bibtex",
    "paper_to_csl_json",
    "paper_to_json",
    "paper_to_ris",
    "paper_validate",
    "paper_write",
    "pdf_highlights",
    "read_bibr",
    "ref_table",
    "test_paper",
]
