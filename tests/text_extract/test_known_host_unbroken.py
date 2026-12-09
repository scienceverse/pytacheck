"""Port of the known-host test of metacheck's tests/testthat/test-paper.R (#695, point 4)."""

from __future__ import annotations

import metacheck as pc
from metacheck.core.known_hosts import known_host_unbroken
from metacheck.papers.tables import paper_table


def test_names_of_known_sites_broken_by_a_line_end_hyphen_are_joined() -> None:
    x = [
        "see https://aspre-dicted.org/BUC_HUQ).",
        "code at git-hub.com/a/b and o-sf.io/abc12",
        "namecensus.com/baby-names",
        "the co-sf.io thing",
        "pro-cessmacro.org",
        None,
        "github.com/x/y-z",
    ]
    assert known_host_unbroken(x) == [
        "see https://aspredicted.org/BUC_HUQ).",
        "code at github.com/a/b and osf.io/abc12",
        "namecensus.com/baby-names",
        "the co-sf.io thing",
        "pro-cessmacro.org",
        None,
        "github.com/x/y-z",
    ]
    p = pc.test_paper("Our data are at fig-share.com/articles/123.")
    assert "figshare.com/articles/123" in paper_table(p, "text")["text"].iloc[0]


def test_a_single_paper_is_searched_with_known_hosts_joined() -> None:
    # R's text_search() reads paper_table(paper, "text"): a paper's own search (its
    # cached Doc) sees the repaired text too, so extract_urls() finds the link
    p = pc.test_paper(text="Prereg at aspre-dicted.org/BUC_HUQ and x.")
    found = pc.text_search(p, "aspredicted")
    assert found["text"].tolist() == ["Prereg at aspredicted.org/BUC_HUQ and x."]
    assert pc.extract_urls(p)["text"].tolist() == ["aspredicted.org/BUC_HUQ"]
    # the paper itself is not changed
    assert pc.text_search(p, "aspre-dicted", fixed=True).empty
    assert "aspre-dicted" in p["text"]["text"].iloc[0]
