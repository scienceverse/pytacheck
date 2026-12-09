"""Sentences about random assignment (port of ``R/randomization.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck._r import grepl, gsub

# R: ``include_re``, ``exclude_re`` and ``negated_re``, PCRE with inline (?ix) flags
# (extended mode: layout white space and ``#`` comments are ignored). Changed from
# metacheck (U85, which metacheck 0.5.2 fixed only in part): a randomised order is left out
# as a randomized one is (R's order, trial and block exclusions spell only "randomized",
# while "randomised" is a randomisation word), and more negations are removed with the
# exclusions ("not randomly assigned", "were not assigned at random", "no randomization",
# "lack of random assignment"), as pytacheck did before. metacheck's negated_re, which
# leaves out a whole sentence, is kept as it is.
_INCLUDE_RE = r"""(?ix)(
    \brandom(?:ly)?\s+assign(?:ed|ment)\b
  | \bassign(?:ed)?\s+at\s+random\b
  | \bassign(?:ed)?\s+random(?:ly)?\b
  | \brandomi[sz](?:e|ed|ation)\b
  | \brandom(?:ly)?\s+allocat(?:ed|ion)\b
  | \brandom(?:ly)?\s+divid(?:e|ed)\b
  | \brandom(?:ly)?\s+split\b
  | \bstratified\s+random\s+assign(?:ment|ed)\b
)"""

_EXCLUDE_RE = r"""(?ix)(
    \brandom\s+effects?\b
  | \brandom\s+intercepts?\b
  | \brandom\s+slopes?\b
  | \brandom\s+factors?\b
  | \brandom\s+coefficients?\b
  | \brandom\s+error\b
  | \brandom\s+fields?\b
  | \brandom\s+generator\b

  # order / trial / block randomized (either side of the word)
  | (?:\border\b[^\n]{0,60}\brandom(?:ly|i[sz]ed)?\b)|(?:\brandom(?:ly|i[sz]ed)?\b[^\n]{0,60}\border\b)
  | (?:\btrial\b[^\n]{0,60}\brandom(?:ly|i[sz]ed)?\b)|(?:\brandom(?:ly|i[sz]ed)?\b[^\n]{0,60}\btrial\b)
  | (?:\bblock\b[^\n]{0,60}\brandom(?:ly|i[sz]ed)?\b)|(?:\brandom(?:ly|i[sz]ed)?\b[^\n]{0,60}\bblock\b)
  | \brandom\s+jitter(?:ed|ing)?\b
  | \brandom\s+noise\b
  | \brandom\s+pixels?\b|\brandom\-pixel\b
  | \bpseudo\-?random(?:ly|i[sz]ed)?\b

  # sampling / lotteries / non-arm selection
  | \brandom\s+digit\-?dial(?:ing)?\b
  | \brandom\s+samples?\b|\brandom\s+sampling\b|\brandom\s+sampled\b
  | \brandom\s+lotter(y|ies)\b|\brandom\s+offer\b
  | \brandom\s+distribut(?:ion|ed)\b
  | \brandom\s+locations?\b
  | \brandom(?:ly)?\s+intermixed\b

  # diagnostic mentions rather than the assignment sentence itself
  | \bsuccessful\s+random\s+assignment\b

  # negated or absent random assignment (pytacheck, U85): only these words are removed, so
  # "not randomly assigned in Study 1; randomly assigned in Study 2" still counts
  | \bnon\-?randomi[sz](?:e|ed|ation)\b
  | \bnot\s+(?:been\s+|be\s+)?(?:randomi[sz]ed|random(?:ly)?\s+(?:assign|allocat|divid)\w*|assigned\s+(?:at\s+)?random(?:ly)?)\b
  | \b(?:without|no|lack\s+of|absence\s+of)\s+(?:randomi[sz]ation|random\s+(?:assignment|allocation))\b
)"""

# a negated statement is not one of randomisation (U85)
_NEGATED_RE = r"""(?ix)(
    \b(?:not|never)\s+(?:been\s+)?randomi[sz]ed\b
  | \bnon\-?randomi[sz]ed\b
  | \bwithout\s+random(?:isation|ization|\s+assignment)\b

)"""


def randomization_sentences(paper: Any) -> pd.DataFrame:
    """Sentences about random assignment.

    Finds the sentences of a paper that describe random assignment to conditions, with
    regular expressions. Sentences about random effects, random sampling or a randomized
    order of trials are left out, as are negated statements ("not randomized"). The
    regular expressions can miss statements about randomization, or take a sentence for
    one that is not.

    Args:
        paper: a paper or paper list.

    Returns:
        A data frame of sentences, with the columns of
        :func:`~metacheck.text.search.text_search`.
    """
    from metacheck.text.search import text_search

    random_sentences: pd.DataFrame = text_search(paper, "random")
    text = random_sentences["text"]
    # An exclusion removes only its own words: a sentence was dropped whole, so "randomly
    # assigned ... random intercepts" did not count (U85).
    kept_text = gsub(_EXCLUDE_RE, " ", text, perl=True)
    inc = grepl(_INCLUDE_RE, kept_text, perl=True)
    neg = grepl(_NEGATED_RE, text, perl=True)
    keep = [bool(i) and not bool(n) for i, n in zip(inc, neg, strict=True)]
    return random_sentences.loc[keep]
