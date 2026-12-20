"""Reference Accuracy (port of ``inst/modules/ref_accuracy.R``)."""

from __future__ import annotations

import functools
import gzip
import math
import numbers
import re
import unicodedata
import warnings
from collections.abc import Mapping, Sequence
from importlib import resources
from typing import Any, Literal, NamedTuple

import numpy as np
import pandas as pd
import regex

from metacheck._r.base import plural
from metacheck._values import is_true
from metacheck.module import module

__all__ = ["ref_accuracy"]

_KEYS = ["paper_id", "bib_id"]
_COLS = ["paper_id", "bib_id", "doi", "title", "year", "authors", "container", "bib_type"]
_ARTICLE_SET = frozenset({"article", "journal_article", "inproceedings"})
_RECORD_ARTICLE_TYPES = frozenset(
    {
        "journal-article",
        "proceedings-article",
        "posted-content",
        "JournalArticle",
        "Conference",
        "Preprint",
    }
)
_PUB_TYPES = frozenset({"journal-article", "proceedings-article", "JournalArticle", "Conference"})
_NON_JOURNAL_TYPES = frozenset(
    {
        "inproceedings",
        "proceedings",
        "conference",
        "book",
        "inbook",
        "incollection",
        "techreport",
        "phdthesis",
        "mastersthesis",
        "misc",
        "preprint",
    }
)

_ISSPACE = " \t\n\v\f\r"
_LOWER_FIX = str.maketrans({"İ": "i", "Σ": "σ"})

# Multi-character Latin-ASCII transliterations matching ICU Latin-ASCII
_LATIN_MULTI: dict[str, str] = {
    "ß": "ss",
    "ẞ": "SS",
    "æ": "ae",
    "Æ": "AE",
    "œ": "oe",
    "Œ": "OE",
    "þ": "th",
    "Þ": "TH",
    "ð": "d",
    "Ð": "D",
    "đ": "d",
    "Đ": "D",
    "ł": "l",
    "Ł": "L",
    "ø": "o",
    "Ø": "O",
    "ı": "i",
    "İ": "I",
    "ħ": "h",
    "Ħ": "H",
    "ŧ": "t",
    "Ŧ": "T",
    "ŋ": "n",
    "Ŋ": "N",
    "ĳ": "ij",
    "Ĳ": "IJ",
    "ﬁ": "fi",
    "ﬂ": "fl",
    "ﬀ": "ff",
    "ﬃ": "ffi",
    "ﬄ": "ffl",
    "«": "<<",
    "»": ">>",
    "…": "...",
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": ",",
    "\u201b": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": ",,",
    "\u201f": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2015": "-",
    "\u2212": "-",
    "\u00a0": " ",
}

_HTML_ENTITIES: tuple[tuple[str, str], ...] = (
    ("&lt;", "<"),
    ("&gt;", ">"),
    ("&quot;", '"'),
    ("&apos;", "'"),
    ("&nbsp;", " "),
    ("&ndash;", "-"),
    ("&mdash;", "\u2014"),
    ("&minus;", "-"),
    ("&lsquo;", "'"),
    ("&rsquo;", "'"),
    ("&ldquo;", '"'),
    ("&rdquo;", '"'),
    ("&times;", "x"),
    ("&plusmn;", "\u00b1"),
    ("&hellip;", "\u2026"),
    ("&alpha;", "\u03b1"),
    ("&beta;", "\u03b2"),
    ("&gamma;", "\u03b3"),
    ("&delta;", "\u03b4"),
    ("&epsilon;", "\u03b5"),
    ("&zeta;", "\u03b6"),
    ("&eta;", "\u03b7"),
    ("&theta;", "\u03b8"),
    ("&iota;", "\u03b9"),
    ("&kappa;", "\u03ba"),
    ("&lambda;", "\u03bb"),
    ("&mu;", "\u03bc"),
    ("&micro;", "\u03bc"),
    ("&nu;", "\u03bd"),
    ("&xi;", "\u03be"),
    ("&omicron;", "\u03bf"),
    ("&pi;", "\u03c0"),
    ("&rho;", "\u03c1"),
    ("&sigma;", "\u03c3"),
    ("&tau;", "\u03c4"),
    ("&upsilon;", "\u03c5"),
    ("&phi;", "\u03c6"),
    ("&chi;", "\u03c7"),
    ("&psi;", "\u03c8"),
    ("&omega;", "\u03c9"),
    ("&Alpha;", "\u0391"),
    ("&Beta;", "\u0392"),
    ("&Gamma;", "\u0393"),
    ("&Delta;", "\u0394"),
    ("&Epsilon;", "\u0395"),
    ("&Zeta;", "\u0396"),
    ("&Eta;", "\u0397"),
    ("&Theta;", "\u0398"),
    ("&Iota;", "\u0399"),
    ("&Kappa;", "\u039a"),
    ("&Lambda;", "\u039b"),
    ("&Mu;", "\u039c"),
    ("&Nu;", "\u039d"),
    ("&Xi;", "\u039e"),
    ("&Omicron;", "\u039f"),
    ("&Pi;", "\u03a0"),
    ("&Rho;", "\u03a1"),
    ("&Sigma;", "\u03a3"),
    ("&Tau;", "\u03a4"),
    ("&Upsilon;", "\u03a5"),
    ("&Phi;", "\u03a6"),
    ("&Chi;", "\u03a7"),
    ("&Psi;", "\u03a8"),
    ("&Omega;", "\u03a9"),
)

_GREEK_MAP: dict[str, str] = {
    "\u03b1": "alpha",
    "\u03b2": "beta",
    "\u03b3": "gamma",
    "\u03b4": "delta",
    "\u03b5": "epsilon",
    "\u03b6": "zeta",
    "\u03b7": "eta",
    "\u03b8": "theta",
    "\u03d1": "theta",
    "\u03b9": "iota",
    "\u03ba": "kappa",
    "\u03f0": "kappa",
    "\u03bb": "lambda",
    "\u03bc": "mu",
    "\u00b5": "mu",
    "\u03bd": "nu",
    "\u03be": "xi",
    "\u03bf": "omicron",
    "\u03c0": "pi",
    "\u03d6": "pi",
    "\u03c1": "rho",
    "\u03f1": "rho",
    "\u03c3": "sigma",
    "\u03c2": "sigma",
    "\u03c4": "tau",
    "\u03c5": "upsilon",
    "\u03c6": "phi",
    "\u03d5": "phi",
    "\u03c7": "chi",
    "\u03c8": "psi",
    "\u03c9": "omega",
}

_SHORT_UK_US = frozenset(
    {
        "grey",
        "haem",
        "aeon",
        "tyre",
        "gaol",
        "axe",
        "kerb",
        "cosy",
        "tsar",
        "tzar",
        "thru",
        "ikon",
        "mum",
        "mums",
        "fuze",
        "gage",
        "nett",
        "okay",
        "saki",
        "tiro",
        "wiz",
        "egis",
        "aery",
        "eyry",
        "cagy",
        "joky",
        "nite",
        "pouf",
    }
)

_ISO4_CONTRACTIONS: dict[str, str] = {
    "jt": "joint",
    "natl": "national",
    "intl": "international",
    "wkly": "weekly",
    "qtrly": "quarterly",
    "qtly": "quarterly",
    "mthly": "monthly",
    "dept": "department",
    "dpt": "department",
    "mgmt": "management",
    "mfg": "manufacturing",
    "assn": "association",
    "govt": "government",
    "jrnl": "journal",
    "hlth": "health",
    "bldg": "building",
    "cntrl": "control",
    "ctrl": "control",
    "envt": "environment",
    "cnty": "county",
    "hsp": "hospital",
    "compost": "composition",
    "jpn": "japan",
    "dtsch": "deutsch",
}

_SEC_WORDS = frozenset({"series", "ser", "section", "sect", "part", "pt"})
_JOURNAL_STOPS = frozenset(
    {
        "of",
        "and",
        "the",
        "for",
        "in",
        "on",
        "a",
        "an",
        "de",
        "et",
        "i",
        "y",
        "e",
        "und",
        "der",
        "die",
        "das",
        "des",
        "du",
        "la",
        "le",
        "les",
        "di",
        "del",
        "della",
        "delle",
        "en",
        "fur",
        "fuer",
        "zur",
        "",
    }
)

_RECORD_DATES: tuple[tuple[str, str], ...] = (
    ("published", "published-online"),
    ("published", "published-print"),
    ("published", "issued"),
    ("published", "posted"),
    ("created", "created"),
    ("accepted", "accepted"),
    ("approved", "approved"),
)
_N_PUB_DATES = 4

# Precompiled regex patterns
_DOI_IN_TEXT_RE = regex.compile(r"(?i)(?:doi\.org/|\bdoi:\s*)\S+|10\.\d{4,9}(?:/|%2F)\S+")
_DOI_PREFIX_STRIP_RE = regex.compile(r"(?i)^.*?(?:doi\.org/|doi:\s*)")
_DOUBLE_SLASH_DOI_RE = re.compile(r"^(10\.\d+)//")
_TEXT_URL_RE = regex.compile(r"(?i)(?:https?://\S+|\bdoi:\s*\S+|10\.\d{3,9}/\S+)")
_FOOTER_PAT_RE = regex.compile(
    r"(?i)downloaded\s+from\s+https?://[^\s]+.*?(?:"
    r"wiley\s+online\s+library(?:\s+on\s*\[?[0-9/.-]+\]?)?\.?"
    r"(?:\s*see\s+the\s+terms\s+and\s+conditions(?:\s*\([^)]*\))?(?:\s+on\s+wiley\s+online\s+library)?(?:\s+for\s+rules\s+of\s+use[^.]*\.?)?)?|"
    r"see\s+the\s+terms\s+and\s+conditions(?:\s*\([^)]*\))?(?:\s+on\s+wiley\s+online\s+library)?(?:\s+for\s+rules\s+of\s+use[^.]*\.?)?|"
    r"all\s+use\s+subject\s+to\s+\S+\.?|"
    r"on\s*\[?\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\]?\.?)|"
    r"(?i)this\s+content\s+downloaded\s+from\s+\S+.*?all\s+use\s+subject\s+to\s+\S+\.?|"
    r"(?i)see\s+the\s+terms\s+and\s+conditions\s*\(https?://onlinelibrary\.wiley\.com[^)]*\)\s+on\s+wiley\s+online\s+library(?:\s+for\s+rules\s+of\s+use[^.]*\.?)?"
)
_FOOTER_WORDS_RE = regex.compile(
    r"(?i)wiley\s+online\s+library|downloaded\s+from|terms\s+and\s+conditions|onlinelibrary\.wiley|about\.jstor\.org"
)
_APA_START_RE = regex.compile(r"\.\s\(((?:19|20)\d{2}[a-z]?|n\.d\.|in press)\)\.")
_DEHYPHEN_RE = regex.compile(r"(?<=\p{L})[\p{Pd}\u00ad]\s+(?=\p{L})")
_AMP_DOUBLE_ESC_RE = re.compile(r"&amp;(lt|gt);", re.IGNORECASE)
_NUM_ENT_RE = re.compile(r"&#(?:x([0-9A-Fa-f]+)|([0-9]+));")
_MML_ANNO_RE = regex.compile(r"(?i)<mml:annotation\b[^>]*>.*?</mml:annotation>")
_MARKUP_TAG_RE = regex.compile(
    r"(?i)</?(?:i|b|em|strong|u|sup|sub|scp|small|span|italic|bold|monospace|inf|sc|"
    r"mml:[a-z0-9-]+|jats:[a-z0-9-]+|tex-math|inline-formula)\b[^>]*>"
)
_TITLE_PAGES_RE = regex.compile(r";\s*pp?\.\s*\d+\s*[\u2010-\u2015-]\s*\d+\s*$")
_SUP_SYM_RE = regex.compile(r"(?i)<sup>\s*[*\u2020\u2021\u00a7,\- ]+\s*</sup>\s*$")
_SUP_NUM_RE = regex.compile(
    r"(?i)(?<=\p{L}{4}|[.\"'?!\u2019\u201d)])<sup>\s*[0-9,\- ]+\s*</sup>\s*$"
)
_COUNTED_ONE_RE = regex.compile(
    r"(?i)\b(?:part|study|experiment|volume|phase|type|version|chapter|book|number|no)\.?\s?1\s*$"
)
_BARE_ONE_RE = regex.compile(r"(?<=\p{Ll}{4})\s?1\s*$")
_HAS_GREEK_RE = regex.compile(r"[\p{Greek}\u00b5]")
_ISOLATED_GREEK_RES = {
    g: regex.compile(rf"(?<![\p{{Greek}}\u00b5]){regex.escape(g)}(?![\p{{Greek}}\u00b5])")
    for g in _GREEK_MAP
}
_REJOIN_DIACRITIC_RE = regex.compile(
    r"(?<=\p{L})\s*[\u00b4\u00a8\u00b8\u02c6\u02dc\u00af\u02da\u02c7\u0300-\u036f]+\s*(?=\p{L})"
)
_CF_RE = regex.compile(r"\p{Cf}")
_TM_RE = re.compile(r"[\u00ae\u2122\u00a9]")
_PD_RE = regex.compile(r"\p{Pd}")
_WS_RE = re.compile(r"\s+")
_SINGLE_Q_RE = re.compile(r"[\u2018\u2019\u201A\u201B\u0060]")
_DOUBLE_Q_RE = re.compile(r'["\u201C\u201D\u201E\u201F]')
_TRAIL_DOT_RE = re.compile(r"\.\s*$")
_NON_LETTER_RE = regex.compile(r"[^\p{L}]")
_NON_ALNUM_RE = regex.compile(r"[^\p{L}\p{N}]")
_NON_ALNUM_RUN_RE = regex.compile(r"[^\p{L}\p{N}]+")
_NON_JOURNAL_CHAR_RE = regex.compile(r"[^\p{L}\p{N}\x01 ]")
_FOR_DOT_RE = regex.compile(r"(?i)\bfor\.")
_WIRES_RE = re.compile(r"\bwires\b")
_CAPS2_RE = re.compile(r"\b[A-Z]{2}\b")
_LEADING_ACRO_PUNCT_RE = re.compile(r"^\s*[A-Z]{2,6}\s*[.:\u2013\u2014-]\s*(?=\S)")
_LEADING_ACRO_SPACE_RE = re.compile(r"^\s*([A-Z]{2,6})\s+(\S.*)$")
_PROC_RE = re.compile(r"(?i)^\s*proceedings\s+of\s+(?:the\s+)?")
_CITY_PAT_RE = re.compile(r"\s*\([A-Za-z][A-Za-z .,-]{1,35}\)?\s*$")
_SUB_SEP_RE = re.compile(r"\s*(?::|\s[\u2013\u2014-]\s)\s*")
_YEAR_4_RE = re.compile(r"^(?:19|20)\d{2}$")
_ARTICLE_NUM_RE = re.compile(r"^(?:article\s*)?e?\d+$")
_SENT_BOUND_RE = re.compile(r"[.?!]\s+")
_DELIM_STRIP_RE = regex.compile(r"[^\p{L}\p{N}:?.!]+")
_BRACKET_TR_RE = re.compile(r"\[[^\]]+\]")
_APA_TRAIL_BRACKET_RE = re.compile(r"\s*\[[^\]]*\]?\s*$")
_CORRUPT_TITLE_RE = regex.compile(r"\uFFFD|(?<=\p{L})\?{2,}")
_CORRUPT_TITLE_SUB_RE = regex.compile(r"\uFFFD+|(?<=\p{L})\?{2,}")
_GLUED_FN_RE = regex.compile(r"(?<=\p{L}{4})(['\"\u2019\u201d]?)[1-9][0-9]?(?=\.?\s*$)")
_COMMENTARY_PREFIX_RE = re.compile(
    r"^(?:re|comment(?:\s+on)?|comments(?:\s+on)?|reply(?:\s+to)?|response(?:\s+to)?|"
    r"erratum(?:\s+to)?|corrigendum(?:\s+to)?|correction(?:\s+to)?|retraction(?:\s+of)?|"
    r"letter(?:\s+to|\s+regarding|\s+on)?|book\s+review|review\s+of|"
    r"editorial\s+on|discussion(?:\s+of)?)$"
)
_PREPRINT_WORDS_RE = re.compile(
    r"(?i)\b(?:arxiv|corr|biorxiv|medrxiv|psyarxiv|socarxiv|edarxiv|chemrxiv|ssrn|research square|preprints?)\b"
)
_CONF_WORDS_RE = re.compile(
    r"(?i)\b(?:proc|proceedings|conference|conf|workshops?|symposium|meeting|congress|"
    r"colloquium|summit|track)\b|advances in neural information processing"
)
_ACRONYM_WORD_RE = regex.compile(
    r"(?:^|[^[:alnum:]])[[:alnum:]]*[A-Z][[:alnum:]]*[A-Z][[:alnum:]]*(?:$|[^[:alnum:]])"
)
_EVENT_WORDS_RE = re.compile(
    r"(?i)\b(?:conferences?|symposium|workshops?|meetings?|congress|colloquium|summit)\b"
)
_JOURNAL_WORDS_RE = re.compile(
    r"(?i)\b(?:journal|reviews?|wires|letters|transactions|bulletin|annals|quarterly|magazine)\b"
)
_MEMBERS_RE = re.compile(r"^\W*members\W*$", re.IGNORECASE)
_LEAD_INITIALS_RE = regex.compile(r"^(?:\p{Lu}\.)+(?=\p{Lu}\p{Ll}{2})")
_CORRUPT_SURNAME_RE = re.compile(r"\uFFFD|\?{2,}")
_CORRUPT_SURNAME_SUB_RE = re.compile(r"\uFFFD+|\?{2,}")
_GEN_SUFFIX_RE = re.compile(r",?\s+(?:jr|sr|ii|iii|iv)\.?,?$", re.IGNORECASE)
_LAST_PART_RE = re.compile(r".*([\s\u00a0\u2010-]|\b[DdLlOo]['\u2019])")
_ETAL_RE = re.compile(r"(?i)\bet\.?\s*al\b|(?:^|[;,&]\s*|\band\s+)others\b")
_ELLIPSIS_RE = re.compile(r"\u2026|\.\s*\.\s*\.")
_DETACHED_DIACRITIC_RE = re.compile(
    r"[\u00b4\u00a8\u00b8\u02c6\u02dc\u00af\u02da\u02c7\u0300-\u036f]"
)
_AUTH_YEAR_RE = re.compile(
    r"(?:\(\s*(?:1[89]\d{2}|20\d{2})[a-z]?\s*\)|\.\s+(?:1[89]\d{2}|20\d{2})[a-z]?\.)"
)
_DEPOSIT_DOI_RE = re.compile(r"^10\.(?:32614|5281|6084|5061|17605)/")
_REPO_TITLE_RE = regex.compile(r"^[[:alnum:]_.-]+/[[:alnum:]_.-]+(?::|\s|$)")
_NO_JOURNAL_PUB_RE = re.compile(
    r"(?i)\buniversit|\bresearch collection\b|\brepositor(?:y|ies)\b|"
    r"\b(?:zenodo|figshare|dryad|dataverse|osf|open science framework)\b|^cran\b|"
    r"^(?:springer|elsevier|wiley|sage|routledge|taylor (?:\&|and) francis|eth zurich)"
    r"(?: (?:nature|bv|ltd|inc|verlag|publications|publishing))*$|"
    r"\b(?:publishers?|verlag)$| press$"
)
_JOURNAL_KEEP_RE = re.compile(
    r"(?i)\b(?:journal|review|bulletin|proceedings|annals|quarterly|transactions|letters|archives)\b"
)
_UNPUBLISHED_RE = re.compile(
    r"(?i)\b(?:unpublished|in preparation|manuscript (?:submitted|under review)|"
    r"submitted for publication|under review|personal communication)\b"
)
_PREPRINT_DOI_RE = re.compile(r"^10\.48550/", re.IGNORECASE)
_PREPRINT_NOTE_DOI_RE = re.compile(
    r"^10\.(?:1101/\d|31234/|31235/|31219/|48550/|21203/|20944/)", re.IGNORECASE
)
_ICU_WORD_RE = regex.compile(
    r"[\p{Han}\p{Hiragana}\p{Katakana}]|[\p{L}\p{N}]+(?:['\u2019-][\p{L}\p{N}]+)*"
)
_ASCII_HYPHEN_BREAK_RE = re.compile(r"(?<=[a-z])- (?=[a-z])")
_SICI_SINGLE_COLON_RE = re.compile(r"<[^<>:]+:[^<>:]")
_CITED_AS_RE = re.compile(r"^(.*) is cited as (.*)$")


# ---------------------------------------------------------------------------
# Basic R-compatible helpers (and _key_kind imported by ref_summary.py)
# ---------------------------------------------------------------------------


def _na(x: Any) -> bool:
    if x is None or x is pd.NA or x is pd.NaT:
        return True
    return isinstance(x, float) and math.isnan(x)


def _blank(x: Any) -> bool:
    return _na(x) or not str(x).strip()


def _chr(values: Any) -> list[str | None]:
    return [None if _na(v) else str(v) for v in values]


def _tolower(x: str | None) -> str | None:
    return None if x is None else x.translate(_LOWER_FIX).lower()


def _alnum(x: Any) -> str:
    if _na(x):
        return ""
    return re.sub(r"[^a-z0-9]", "", str(x).lower())


def _as_numeric(x: Any) -> float | None:
    if _na(x):
        return None
    if isinstance(x, bool | np.bool_):
        return float(int(x))
    if isinstance(x, numbers.Real):
        value = float(x)
        return None if math.isnan(value) else value
    s = str(x).strip(_ISSPACE)
    if not s or not s.isascii() or "_" in s:
        return None
    body = s[1:] if s[0] in "+-" else s
    try:
        if body[:2] in ("0x", "0X") and len(body) > 2:
            value = float.fromhex(body)
            value = -value if s[0] == "-" else value
        else:
            value = float(s)
    except ValueError:
        return None
    return None if math.isnan(value) else value


def _as_int(x: Any) -> int | None:
    v = _as_numeric(x)
    if v is None or math.isinf(v):
        return None
    return int(v)


def _key_kind(s: pd.Series) -> str:
    """The vctrs type class of a join key: ``chr``, ``num``, ``lgl`` or ``unspecified``."""
    dt = s.dtype
    if pd.api.types.is_object_dtype(dt):
        kinds = {
            "lgl"
            if isinstance(v, bool | np.bool_)
            else "num"
            if isinstance(v, numbers.Number)
            else "chr"
            for v in s.dropna().tolist()
        }
        if not kinds:
            return "unspecified"
        return "chr" if "chr" in kinds else "num" if "num" in kinds else "lgl"
    if (
        len(s)
        and not s.notna().any()
        and (pd.api.types.is_bool_dtype(dt) or (isinstance(dt, np.dtype) and dt.kind == "f"))
    ):
        return "unspecified"
    if pd.api.types.is_bool_dtype(dt):
        return "lgl"
    return "num" if pd.api.types.is_numeric_dtype(dt) else "chr"


def _align_key(x: pd.DataFrame, y: pd.DataFrame, key: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    kinds = {_key_kind(x[key]), _key_kind(y[key])}
    if "chr" in kinds and kinds & {"num", "lgl"}:
        raise TypeError(f"Can't join `x${key}` with `y${key}` due to incompatible types.")
    dx, dy = x[key].dtype, y[key].dtype
    if dx == dy:
        return x, y
    num = pd.api.types.is_numeric_dtype
    target: Literal["Float64", "Int64", "string"]
    if num(dx) and num(dy):
        target = "Float64" if "float" in str(dx).lower() or "float" in str(dy).lower() else "Int64"
    else:
        target = "string"
    return x.assign(**{key: x[key].astype(target)}), y.assign(**{key: y[key].astype(target)})


def _left_join(
    x: pd.DataFrame,
    y: pd.DataFrame,
    by: Sequence[str],
    suffixes: tuple[str, str] = (".x", ".y"),
) -> pd.DataFrame:
    for k in by:
        x, y = _align_key(x, y, k)
    return x.merge(y, on=list(by), how="left", sort=False, suffixes=suffixes).reset_index(drop=True)


@functools.cache
def _levenshtein() -> Any:
    from rapidfuzz.distance import Levenshtein

    return Levenshtein.distance


def _adist(a: str, b: str) -> int:
    return int(_levenshtein()(a, b))


def _adist_trafos(a: str, b: str) -> list[str]:
    """R ``utils::adist(a, b, counts = TRUE)`` optimal edit script (I < D < M/S tie-breaking)."""
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    parent = [[""] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = i
        parent[i][0] = "D"
    for j in range(1, m + 1):
        dp[0][j] = j
        parent[0][j] = "I"
    for i in range(1, n + 1):
        ai = a[i - 1]
        row = dp[i]
        prev = dp[i - 1]
        prow = parent[i]
        for j in range(1, m + 1):
            c_ins = row[j - 1] + 1
            c_del = prev[j] + 1
            eq = ai == b[j - 1]
            c_sub = prev[j - 1] + (0 if eq else 1)
            best_c = c_ins
            best_op = "I"
            if c_del < best_c:
                best_c = c_del
                best_op = "D"
            if c_sub < best_c:
                best_c = c_sub
                best_op = "M" if eq else "S"
            row[j] = best_c
            prow[j] = best_op
    tr: list[str] = []
    i, j = n, m
    while i > 0 or j > 0:
        op = parent[i][j]
        tr.append(op)
        if op in ("M", "S"):
            i -= 1
            j -= 1
        elif op == "D":
            i -= 1
        else:
            j -= 1
    tr.reverse()
    return tr


def _count_words(s: str | None) -> int:
    if not s:
        return 0
    return len(_ICU_WORD_RE.findall(s))


def _doi_clean_one(x: Any) -> str | None:
    if _na(x):
        return None
    from metacheck.db.doi import doi_clean

    out = doi_clean(str(x))
    return None if _na(out) else str(out)


def _norm_doi(x: Any) -> str | None:
    cl = _doi_clean_one(x)
    if cl is None:
        return None
    return _DOUBLE_SLASH_DOI_RE.sub(r"\1/", cl).lower()


# ---------------------------------------------------------------------------
# Text normalisation, entities, markup, Greek, VarCon spelling variants
# ---------------------------------------------------------------------------


def _deaccent(x: str | None) -> str | None:
    """Fold accented Latin letters to ASCII (approximating ICU ``Latin-ASCII``)."""
    if x is None:
        return None
    if x.isascii():
        return x
    out: list[str] = []
    for ch in x:
        if ord(ch) < 128:
            out.append(ch)
            continue
        rep = _LATIN_MULTI.get(ch)
        if rep is not None:
            out.append(rep)
            continue
        decomp = unicodedata.normalize("NFD", ch)
        if len(decomp) > 1 and ord(decomp[0]) < 128 and decomp[0].isalpha():
            base = "".join(c for c in decomp if unicodedata.category(c) != "Mn")
            out.append(base)
        else:
            out.append(ch)
    return "".join(out)


def _dehyphen(x: str | None) -> str | None:
    if x is None:
        return None
    return _DEHYPHEN_RE.sub("", x)


def _decode_entities(x: str | None) -> str | None:
    if x is None:
        return None
    if "&" not in x:
        return x
    s = _AMP_DOUBLE_ESC_RE.sub(r"&\1;", x)
    for ent, rep in _HTML_ENTITIES:
        if ent in s:
            s = s.replace(ent, rep)
    if "&#" in s:

        def _num_rep(m: re.Match[str]) -> str:
            hx, dec = m.group(1), m.group(2)
            try:
                cp = int(hx, 16) if hx is not None else int(dec)
            except ValueError:
                return " "
            if cp < 32 or cp > 1114111 or (55296 <= cp <= 57343):
                return " "
            return chr(cp)

        s = _NUM_ENT_RE.sub(_num_rep, s)
    return s.replace("&amp;", "&")


def _strip_markup(x: str | None) -> str | None:
    if x is None:
        return None
    if "<" not in x:
        return x
    s = _MML_ANNO_RE.sub("", x)
    return _MARKUP_TAG_RE.sub("", s)


def _strip_footnote_sup(x: str | None) -> str | None:
    if x is None:
        return None
    s = _TITLE_PAGES_RE.sub("", x)
    s = _SUP_SYM_RE.sub("", s)
    s = _SUP_NUM_RE.sub("", s)
    if not _COUNTED_ONE_RE.search(s):
        s = _BARE_ONE_RE.sub("", s)
    return s


def _fold_greek(x: str | None) -> str | None:
    if x is None or not _HAS_GREEK_RE.search(x):
        return x
    s = x
    for g, name in _GREEK_MAP.items():
        if g in s:
            s = _ISOLATED_GREEK_RES[g].sub(f" {name} ", s)
    return s


def _rejoin_diacritics(x: str | None) -> str | None:
    if x is None or x.isascii():
        return x
    return _REJOIN_DIACRITIC_RE.sub("", x)


def _clean(x: str | None) -> str | None:
    if x is None:
        return None
    s = _decode_entities(x) or ""
    s = _strip_markup(s) or ""
    s = _CF_RE.sub("", s)
    s = _TM_RE.sub("", s)
    s = _rejoin_diacritics(s) or ""
    s = _tolower(s) or ""
    s = _deaccent(s) or ""
    s = _PD_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s)
    s = _SINGLE_Q_RE.sub("'", s)
    s = _DOUBLE_Q_RE.sub("'", s)
    return _TRAIL_DOT_RE.sub("", s)


@functools.cache
def _spelling_map() -> dict[str, str]:
    import orjson

    raw = (
        resources.files("metacheck.resources.databases")
        .joinpath("spelling_variants.json.gz")
        .read_bytes()
    )
    obj = orjson.loads(gzip.decompress(raw))
    variants: dict[str, str] = obj.get("variants") or {}
    return {k: v for k, v in variants.items() if len(k) >= 5 or k in _SHORT_UK_US}


@functools.lru_cache(maxsize=65536)
def _uk_us_word(w: str) -> str:
    if not w:
        return w
    sp = _spelling_map()
    hit = sp.get(w)
    if hit is not None:
        return hit
    nw = len(w)
    if nw > 6:
        for k in range(nw - 1, 5, -1):
            rep = sp.get(w[nw - k :])
            if rep is not None:
                return w[: nw - k] + rep
    return w


def _uk_us_list(words: Sequence[str]) -> list[str]:
    return [_uk_us_word(w) for w in words]


# ---------------------------------------------------------------------------
# Journal / container comparison
# ---------------------------------------------------------------------------


class _JournalTokens(NamedTuple):
    folded: tuple[str, ...]
    raw: tuple[str, ...]


def _journal_tokens(x: str | None) -> _JournalTokens:
    if _na(x):
        return _JournalTokens((), ())
    s = _decode_entities(str(x)) or ""
    s = _FOR_DOT_RE.sub("\x01for ", s)
    s = _clean(s) or ""
    s = s.replace("&", " and ")
    s = _WIRES_RE.sub("wiley interdisciplinary reviews", s)
    s = _NON_JOURNAL_CHAR_RE.sub(" ", s)
    raw_toks = [t for t in _WS_RE.sub(" ", s).strip().split(" ") if t]
    n = len(raw_toks)
    filt: list[str] = []
    for idx, tok in enumerate(raw_toks):
        nxt = raw_toks[idx + 1] if idx + 1 < n else ""
        prv = raw_toks[idx - 1] if idx > 0 else ""
        nxt_clean = nxt.replace("\x01", "")
        is_sec_word = tok in _SEC_WORDS and len(nxt_clean) == 1 and "a" <= nxt_clean <= "z"
        is_sec_letter = tok in ("a", "e", "i") and (prv in _SEC_WORDS or (n >= 2 and idx == n - 1))
        is_lead_i = n >= 2 and idx == 0 and tok == "i"
        if not is_sec_word and (is_sec_letter or is_lead_i or tok not in _JOURNAL_STOPS):
            cleaned_tok = tok.replace("\x01", "")
            if cleaned_tok:
                filt.append(cleaned_tok)
    folded = tuple(_uk_us_word(t) for t in filt)
    return _JournalTokens(folded, tuple(filt))


def _is_iso4_contraction(s: str, l_tok: str) -> bool:
    target = _ISO4_CONTRACTIONS.get(s)
    return target is not None and l_tok.startswith(target)


def _tok_match(a: str, b: str) -> bool:
    return (
        b.startswith(a)
        or a.startswith(b)
        or _is_iso4_contraction(a, b)
        or _is_iso4_contraction(b, a)
    )


def _tokens_at(ta: _JournalTokens, tb: _JournalTokens, from_idx: int) -> bool:
    na = len(ta.folded)
    if from_idx + na > len(tb.folded):
        return False
    for k in range(na):
        if not (
            _tok_match(ta.folded[k], tb.folded[from_idx + k])
            or _tok_match(ta.raw[k], tb.raw[from_idx + k])
        ):
            return False
    return True


def _in_sequence(
    ta: _JournalTokens,
    tb: _JournalTokens,
    caps_a: frozenset[str] = frozenset(),
    caps_b: frozenset[str] = frozenset(),
) -> bool:
    fa, ra = ta.folded, ta.raw
    fb, rb = tb.folded, tb.raw
    na, nb = len(fa), len(fb)

    def join_hit(single: str, s_raw: str, p1: str, p2: str, r1: str, r2: str) -> bool:
        f12 = p1 + p2
        r12 = r1 + r2
        return (
            f12 == single
            or r12 == s_raw
            or (len(single) > len(p1) and f12.startswith(single))
            or (len(s_raw) > len(r1) and r12.startswith(s_raw))
        )

    i = 0
    j = 0
    while i < na:
        if j >= nb:
            return False
        if i + 1 < na and join_hit(fb[j], rb[j], fa[i], fa[i + 1], ra[i], ra[i + 1]):
            i += 2
            j += 1
        elif (j + 1 < nb and join_hit(fa[i], ra[i], fb[j], fb[j + 1], rb[j], rb[j + 1])) or (
            j + 1 < nb
            and len(fa[i]) == 2
            and fa[i] in caps_a
            and (fb[j][:1] + fb[j + 1][:1]) == fa[i]
        ):
            i += 1
            j += 2
        elif (
            i + 1 < na
            and len(fb[j]) == 2
            and fb[j] in caps_b
            and (fa[i][:1] + fa[i + 1][:1]) == fb[j]
        ):
            i += 2
            j += 1
        elif _tok_match(fa[i], fb[j]) or _tok_match(ra[i], rb[j]):
            i += 1
            j += 1
        else:
            return False
    return True


def _near_journal_tokens(ta: _JournalTokens, tb: _JournalTokens) -> bool:
    if len(ta.folded) < 2 or len(ta.folded) != len(tb.folded):
        return False

    def is_adj_swap(a: str, b: str) -> bool:
        if len(a) != len(b) or len(a) < 7:
            return False
        diffs = [k for k in range(len(a)) if a[k] != b[k]]
        return (
            len(diffs) == 2
            and diffs[1] == diffs[0] + 1
            and a[diffs[0]] == b[diffs[1]]
            and a[diffs[1]] == b[diffs[0]]
        )

    def lcp_len(a: str, b: str) -> int:
        lim = min(len(a), len(b))
        for k in range(lim):
            if a[k] != b[k]:
                return k
        return lim

    fuzzy = 0
    for k in range(len(ta.folded)):
        if _tok_match(ta.folded[k], tb.folded[k]) or _tok_match(ta.raw[k], tb.raw[k]):
            continue
        a, b = ta.folded[k], tb.folded[k]
        if len(a) < 7 or len(b) < 7:
            return False
        ok = is_adj_swap(a, b)
        if not ok:
            short_t, long_t = (a, b) if len(a) <= len(b) else (b, a)
            lcp = lcp_len(short_t, long_t)
            if lcp >= max(6, len(short_t) - 3):
                d_full = _adist(a, b)
                d_pref = _adist(short_t, long_t[: len(short_t)]) if len(short_t) >= 8 else 999
                ok = min(d_full, d_pref) <= 1
        if not ok:
            return False
        fuzzy += 1
        if fuzzy > 1:
            return False
    return fuzzy == 1


def _caps2_tokens(s: str | None) -> frozenset[str]:
    if not s:
        return frozenset()
    return frozenset(m.lower() for m in _CAPS2_RE.findall(s))


def _publisher_code_match(cited: str | None, record: str | None, doi: str | None) -> bool:
    if _na(cited) or _na(record) or _na(doi):
        return False
    rc = str(record).strip()
    if not re.match(r"^[a-z]{3,6}$", rc):
        return False
    if not re.search(rf"(?i)(?:/|\.){re.escape(rc)}(?:\.|/|-|$)", str(doi)):
        return False
    cl = re.sub(r"[^a-z]", "", _clean(str(cited)) or "")
    if len(cl) < len(rc):
        return False
    pos = 0
    for ch in rc:
        at = cl.find(ch, pos)
        if at < 0:
            return False
        pos = at + 1
    return True


def _prefix_code_match(cited: str | None, record: str | None) -> bool:
    if _na(cited) or _na(record):
        return False
    rc = str(record).strip()
    if not re.match(r"^[A-Z]{4,8}$", rc):
        return False
    toks = _journal_tokens(str(cited)).folded
    if len(toks) < 2:
        return False

    def fits(code: str, idx: int) -> bool:
        if idx == len(toks):
            return code == ""
        t = toks[idx]
        for k in range(1, min(len(code), len(t)) + 1):
            if not t.startswith(code[:k]):
                break
            if fits(code[k:], idx + 1):
                return True
        return False

    return fits(rc.lower(), 0)


def _drop_one_sided_year(u: _JournalTokens, v: _JournalTokens) -> _JournalTokens:
    v_set = set(v.folded)
    has_yr = any(_YEAR_4_RE.match(t) for t in u.folded)
    if not has_yr:
        return u
    kept_idx = [i for i, t in enumerate(u.folded) if not _YEAR_4_RE.match(t) or t in v_set]
    if not kept_idx:
        return u
    return _JournalTokens(tuple(u.folded[i] for i in kept_idx), tuple(u.raw[i] for i in kept_idx))


def _names_coherent(cited: str, record: str, text: str | None) -> bool:
    ta = _journal_tokens(cited)
    tb = _journal_tokens(record)
    if not ta.folded or not tb.folded:
        return True
    ta = _drop_one_sided_year(ta, tb)
    tb = _drop_one_sided_year(tb, ta)
    if len(ta.folded) == 1 and len(tb.folded) == 1:
        return ta.folded == tb.folded
    ca, cb = _caps2_tokens(cited), _caps2_tokens(record)
    if len(ta.folded) > len(tb.folded):
        short, long_t, caps_s, caps_l, long_raw = tb, ta, cb, ca, cited
    else:
        short, long_t, caps_s, caps_l, long_raw = ta, tb, ca, cb, record
    if (
        len(short.folded) == 1
        and len(long_t.folded) == 2
        and (
            long_t.folded[0] + long_t.folded[1] == short.folded[0]
            or long_t.raw[0] + long_t.raw[1] == short.raw[0]
        )
    ):
        return True
    if not (len(short.folded) == 1 and len(long_t.folded) > 1) and _in_sequence(
        short, long_t, caps_s, caps_l
    ):
        return True
    if _near_journal_tokens(ta, tb):
        return True
    if len(short.folded) == 1 and len(long_t.folded) > 1 and _SUB_SEP_RE.search(long_raw):
        main_part = _SUB_SEP_RE.split(long_raw, maxsplit=1)[0]
        if _journal_tokens(main_part).folded == short.folded:
            return True
    if len(ta.folded) >= len(tb.folded):
        return False
    if _na(text):
        return False
    tt = _journal_tokens(_ASCII_HYPHEN_BREAK_RE.sub("", str(text)))
    nb = len(tb.folded)
    return len(tt.folded) >= nb and any(
        _tokens_at(tb, tt, k) for k in range(len(tt.folded) - nb + 1)
    )


def _strip_leading_acro(s: str) -> str:
    if _LEADING_ACRO_PUNCT_RE.match(s):
        return _LEADING_ACRO_PUNCT_RE.sub("", s, count=1)
    m = _LEADING_ACRO_SPACE_RE.match(s)
    if m:
        lead, rest = m.group(1), m.group(2)
        rt = _journal_tokens(rest).folded
        if len(rt) >= len(lead):
            initials = "".join(t[:1] for t in rt).upper()
            if initials.startswith(lead):
                return rest
    return s


def _journal_coherent(cited: str, record: str, text: str | None) -> bool:
    if _prefix_code_match(cited, record):
        return True
    if "=" in cited and re.search(r"\s*=\s*", cited):
        parts = [p.strip() for p in re.split(r"\s*=\s*", cited) if p.strip()]
        if len(parts) >= 2 and any(_journal_coherent(p, record, text) for p in parts):
            return True
    if "=" in record and re.search(r"\s*=\s*", record):
        parts = [p.strip() for p in re.split(r"\s*=\s*", record) if p.strip()]
        if len(parts) >= 2 and any(_journal_coherent(cited, p, text) for p in parts):
            return True
    if not _na(text):
        ct = _clean(str(text)) or ""
        cc = _clean(cited) or ""
        cr = _clean(record) or ""
        if f"{cr}: {cc}" in ct:
            return True
        if cc and cr.endswith(f": {cc}") and cr in ct:
            return True
    if _PROC_RE.match(record):
        conf = _PROC_RE.sub("", record, count=1)
        if re.match(r"^\s*[A-Z]{3,}\s*$", cited) and cited.strip() in regex.split(
            r"[^[:alnum:]]+", conf
        ):
            return True
        if _names_coherent(cited, conf, text):
            return True
    short_alpha = regex.sub(r"[^[:alpha:]]", "", cited)
    caps = re.sub(r"[^A-Z]", "", short_alpha)
    no_yr = re.sub(r"\b\d{4}\b", "", cited).strip()
    if not re.search(r"\s", no_yr) and len(caps) >= 3:
        rec_init = "".join(t[:1] for t in _journal_tokens(record).folded).upper()
        if caps == rec_init:
            return True
    has_c_city = bool(_CITY_PAT_RE.search(cited))
    has_r_city = bool(_CITY_PAT_RE.search(record))
    if has_c_city ^ has_r_city:
        t1 = _journal_tokens(_CITY_PAT_RE.sub("", cited)).folded
        t2 = _journal_tokens(_CITY_PAT_RE.sub("", record)).folded
        if len(t1) == 1 and t1 == t2:
            return True
    c_stripped = _strip_leading_acro(cited)
    r_stripped = _strip_leading_acro(record)
    if _names_coherent(cited, record, text):
        return True
    return bool(
        (c_stripped != cited or r_stripped != record)
        and _names_coherent(c_stripped, r_stripped, text)
    )


def _as_listed(cited: str, name: str) -> bool:
    ta = _journal_tokens(cited)
    tb = _journal_tokens(name)
    if not ta.folded or not tb.folded:
        return False
    if len(ta.folded) == 1:
        if ta.folded == tb.folded:
            return True
        base = _SUB_SEP_RE.split(name, maxsplit=1)[0]
        base = _CITY_PAT_RE.sub("", base)
        return base != name and ta.folded == _journal_tokens(base).folded
    return len(ta.folded) <= len(tb.folded) and _in_sequence(
        ta, tb, _caps2_tokens(cited), _caps2_tokens(name)
    )


def _quick_key_journal(x: str) -> str:
    s = (_deaccent(x) or "").strip().lower()
    s = re.sub(r"^(?:the|a|an)\s+", "", s)
    return _NON_LETTER_RE.sub("", s)[:5]


class _JournalSuccessions:
    """Lazy indexed wrapper around ``.journal_lists()["successions"]``."""

    def __init__(self) -> None:
        self._loaded = False
        self._names: list[str] = []
        self._by_quick: dict[str, list[int]] = {}
        self._journal_of: list[int] = []
        self._names_by_journal: dict[int, list[str]] = {}
        self._links_from: dict[int, list[int]] = {}

    def _load(self) -> None:
        if self._loaded:
            return
        from metacheck.db.journals import _journal_lists

        js = _journal_lists()["successions"]
        self._names = list(js["names"])
        sizes: list[int] = list(js["size"])
        journal_of: list[int] = []
        names_by_journal: dict[int, list[str]] = {}
        pos = 0
        for j_id, sz in enumerate(sizes, start=1):
            slice_names = self._names[pos : pos + sz]
            names_by_journal[j_id] = slice_names
            journal_of.extend([j_id] * sz)
            pos += sz
        by_quick: dict[str, list[int]] = {}
        for idx, nm in enumerate(self._names):
            by_quick.setdefault(_quick_key_journal(nm), []).append(idx)
        links_from: dict[int, list[int]] = {}
        for pair in js["links"]:
            links_from.setdefault(int(pair[0]), []).append(int(pair[1]))
        self._journal_of = journal_of
        self._names_by_journal = names_by_journal
        self._by_quick = by_quick
        self._links_from = links_from
        self._loaded = True

    def succeeds(self, cited: str | None, record: str | None) -> bool:
        if _blank(cited) or _blank(record):
            return False
        self._load()
        cited_s, record_s = str(cited), str(record)
        rec = _journal_tokens(record_s).folded
        if not rec:
            return False
        cand = self._by_quick.get(_quick_key_journal(record_s), [])
        journals: set[int] = set()
        for idx in cand:
            wc = _journal_tokens(self._names[idx]).folded
            if (len(rec) == 1 and wc == rec) or (
                len(rec) > 1 and len(rec) <= len(wc) and wc[: len(rec)] == rec
            ):
                journals.add(self._journal_of[idx])
        if not journals and ":" in record_s:
            main_str = re.sub(r"\s*:.*$", "", record_s)
            rec_main = _journal_tokens(main_str).folded
            if len(rec_main) >= 2:
                for idx in self._by_quick.get(_quick_key_journal(main_str), []):
                    if _journal_tokens(self._names[idx]).folded == rec_main:
                        journals.add(self._journal_of[idx])
        if not journals:
            return False
        expanded = set(journals)
        for j_id in journals:
            expanded.update(self._links_from.get(j_id, ()))
        alt = [
            nm for j_id in expanded for nm in self._names_by_journal.get(j_id, ()) if nm != record_s
        ]
        if any(_as_listed(cited_s, a) for a in alt):
            return True
        if ":" in cited_s:
            cited_main = re.sub(r"\s*:.*$", "", cited_s)
            sub_ok = (":" not in record_s) or _journal_coherent(
                re.sub(r"^[^:]*:\s*", "", cited_s),
                re.sub(r"^[^:]*:\s*", "", record_s),
                None,
            )
            if (
                sub_ok
                and len(_journal_tokens(cited_main).folded) >= 2
                and any(_as_listed(cited_main, a) for a in alt)
            ):
                return True
        return False


class _ListedJournals:
    """Lazy helper matching ``listed_journal()`` against ``.journal_lists()["names"]``."""

    def __init__(self, journal_names: Mapping[str, Any]) -> None:
        self._titles: list[str] = list(journal_names.get("titles") or [])
        self._acronyms: frozenset[str] = frozenset(journal_names.get("acronyms") or ())
        self._first: list[str] | None = None

    @staticmethod
    def _first_word(x: str) -> str:
        s = (_deaccent(x) or "").strip().lower()
        s = _WIRES_RE.sub("wiley", s)
        s = regex.sub(r"^(?:(?:of|and|the|for|in|on|a|an|de|et)\b[^\p{L}]*)+", "", s)
        m = regex.match(r"^[^\p{L}]*([\p{L}]+)", s)
        return m.group(1) if m else ""

    def is_listed(self, x: str) -> bool:
        if x.strip() in self._acronyms:
            return True
        tok = _journal_tokens(x)
        if not tok.folded:
            return False
        if self._first is None:
            self._first = [_uk_us_word(self._first_word(t)) for t in self._titles]
        t0 = tok.folded[0]
        cand = [
            title
            for title, f in zip(self._titles, self._first, strict=True)
            if f and (f.startswith(t0) or t0.startswith(f))
        ]
        if len(cand) > 50 and len(tok.folded) >= 2 and len(tok.folded[1]) >= 2:
            p2 = tok.folded[1][: min(3, len(tok.folded[1]))]
            p2_raw = tok.raw[1][: min(3, len(tok.raw[1]))]
            cand = [
                t
                for t in cand
                if (low := (_deaccent(t) or "").lower())
                and (p2 in low or (p2_raw != p2 and p2_raw in low))
            ]
        if _EVENT_WORDS_RE.search(x):
            cand = [t for t in cand if _EVENT_WORDS_RE.search(t)]
        if not cand:
            return False
        return any(_journal_coherent(x, t, None) for t in cand)


# ---------------------------------------------------------------------------
# Title comparison
# ---------------------------------------------------------------------------


def _norm_title(x: str | None) -> str | None:
    if _na(x):
        return None
    s = _strip_footnote_sup(_decode_entities(str(x))) or ""
    s = _fold_greek(_clean(s)) or ""
    return _NON_ALNUM_RE.sub("", s)


def _title_words(x: str | None) -> list[str]:
    if _na(x):
        return []
    s = _strip_footnote_sup(_decode_entities(str(x))) or ""
    s = _fold_greek(_clean(s)) or ""
    s = s.replace("&", " and ")
    toks = [t for t in _NON_ALNUM_RUN_RE.sub(" ", s).strip().split(" ") if t]
    return _uk_us_list(toks)


def _title_squash(x: str | None) -> str:
    return "".join(_title_words(x))


def _subseq_pos(needle: Sequence[str], haystack: Sequence[str]) -> list[int]:
    nl, hl = len(needle), len(haystack)
    if nl == 0 or hl < nl:
        return []
    n0 = needle[0]
    needle_list = list(needle)
    return [
        s
        for s in range(hl - nl + 1)
        if haystack[s] == n0 and list(haystack[s : s + nl]) == needle_list
    ]


def _title_spill_in_container(
    cited_c: str | None,
    rec_c: str | None,
    cited_t: str | None,
    rec_t: str | None,
    text: str | None,
    successions: _JournalSuccessions,
) -> bool:
    if _na(cited_c) or _na(rec_c) or _na(rec_t):
        return False
    cc_str = str(cited_c)
    matches = list(_SENT_BOUND_RE.finditer(cc_str))
    if not matches:
        return False
    rec_sq = _title_squash(str(rec_t))
    if not rec_sq:
        return False
    cit_sq = "" if _blank(cited_t) else _title_squash(str(cited_t))
    for m in matches:
        prefix = cc_str[: m.start()].strip()
        rest = cc_str[m.end() :].strip()
        if not prefix or not rest:
            continue
        pref_sq = _title_squash(prefix)
        if not pref_sq or not rec_sq.endswith(pref_sq):
            continue
        if cit_sq and (cit_sq + pref_sq) != rec_sq:
            if not rec_sq.startswith(cit_sq):
                continue
            gap_end = len(rec_sq) - len(pref_sq)
            gap = rec_sq[len(cit_sq) : gap_end] if gap_end >= len(cit_sq) else ""
            if len(cit_sq) + len(pref_sq) < len(rec_sq) - 2 and not re.match(r"^[0-9]+$", gap):
                continue
        if _journal_coherent(rest, str(rec_c), text) or successions.succeeds(rest, str(rec_c)):
            return True
    return False


class _TitleCheckResult(NamedTuple):
    mismatch: list[bool]
    agrees: list[bool]
    starts_same: list[bool]
    charsim: list[float | None]
    exact: list[bool]
    same: list[bool]


def _same_title(x: str | None, y: str | None) -> bool:
    if _na(x) or _na(y):
        return False
    xs = _APA_TRAIL_BRACKET_RE.sub("", unicodedata.normalize("NFKC", str(x)))
    ys = unicodedata.normalize("NFKC", str(y))
    sx = _title_squash(xs)
    sy = _title_squash(ys)
    if not sx or not sy:
        return False
    if sx == sy:
        return True
    if _CORRUPT_TITLE_RE.search(ys):
        y_mark = _CORRUPT_TITLE_SUB_RE.sub("\x02", ys)
        parts = (y_mark + " ").split("\x02")
        psq = [_title_squash(p) for p in parts]
        if sum(len(p) for p in psq) >= 10:
            pat = "^" + "[a-z0-9]{1,3}".join(re.escape(p) for p in psq) + "$"
            if re.match(pat, sx):
                return True
    if sy.startswith(sx) and re.match(r"^[0-9]{1,3}[a-z]{20,}", sy[len(sx) :]):
        return True
    if _GLUED_FN_RE.search(ys) and _title_squash(_GLUED_FN_RE.sub(r"\1", ys, count=1)) == sx:
        return True
    if _GLUED_FN_RE.search(xs) and _title_squash(_GLUED_FN_RE.sub(r"\1", xs, count=1)) == sy:
        return True
    if len(sx) > len(sy):
        long_s, short_sq, long_is_rec = xs, sy, False
    else:
        long_s, short_sq, long_is_rec = ys, sx, True
    for k, ch in enumerate(long_s):
        if ch not in ":?.!\u2014":
            continue
        if _title_squash(long_s[:k]) == short_sq:
            return True
        if _title_squash(long_s[k + 1 :]) == short_sq:
            if long_is_rec and _COMMENTARY_PREFIX_RE.match(long_s[:k].strip().lower()):
                continue
            return True
    return False


def _title_check(
    cited: Sequence[str | None],
    record: Sequence[str | None],
    text: Sequence[str | None],
    title_similarity: float,
    container: Sequence[str | None] | None = None,
) -> _TitleCheckResult:
    n = len(cited)
    if n == 0:
        return _TitleCheckResult([], [], [], [], [], [])
    cont_seq = list(container) if container is not None else [None] * n

    a_list = [_norm_title(c) for c in cited]
    b_list = [_norm_title(r) for r in record]
    charsim: list[float | None] = []
    for x, y in zip(a_list, b_list, strict=True):
        if not x or not y:
            charsim.append(None)
        else:
            charsim.append(1.0 - _adist(x, y) / max(len(x), len(y)))

    def _delimited(v: str | None) -> str | None:
        if _na(v):
            return None
        s = _strip_footnote_sup(_decode_entities(str(v))) or ""
        s = _fold_greek(_clean(s)) or ""
        return _DELIM_STRIP_RE.sub(" ", s).strip()

    def _starts_at_delim(long_s: str | None, short_s: str | None) -> bool:
        if not long_s or not short_s or len(short_s) < 20 or not long_s.startswith(short_s):
            return False
        if short_s[-1] in ":?.!":
            return True
        rest = long_s[len(short_s) :]
        return bool(re.match(r"^ ?[:?.!]", rest))

    in_text = [False] * n
    main_title = [False] * n
    translated = [False] * n
    starts_same = [False] * n
    same = [False] * n
    agrees = [False] * n
    exact = [False] * n
    mismatch = [False] * n

    for j in range(n):
        c_val, r_val, t_val, k_val = cited[j], record[j], text[j], cont_seq[j]
        a_val, b_val = a_list[j], b_list[j]

        # anchored in_text
        if not _blank(r_val) and not _blank(t_val):
            rw = _title_words(r_val)
            tw = _title_words(_dehyphen(str(t_val)))
            if rw and len(tw) >= len(rw):
                cw = _title_words(c_val)
                kw = _title_words(k_val)
                if not (kw and rw == kw):
                    if _na(c_val):
                        # In R, title_words(NA) yields NA_character_ (nzchar(NA) is TRUE),
                        # so `length(cw) == 1` and anchored is FALSE when cited title is NA.
                        anchored = False
                    elif cw:
                        in_book_title = (
                            bool(re.match(r"(?i)^in\s*:", str(c_val).strip())) and len(rw) >= 4
                        )
                        anchored = (
                            in_book_title
                            or rw == cw
                            or (len(cw) >= 2 and len(rw) >= len(cw) and rw[: len(cw)] == cw)
                            or (len(rw) >= 2 and len(cw) > len(rw) and cw[: len(rw)] == rw)
                            or (len(cw) >= 3 and len(rw) >= len(cw) and rw[-len(cw) :] == cw)
                            or (
                                len(cw) >= 3
                                and len(rw) >= len(cw)
                                and len(cw) / len(rw) >= 0.4
                                and bool(_subseq_pos(cw, rw))
                            )
                        )
                    else:
                        anchored = len(rw) >= 3
                    if anchored:
                        pos = _subseq_pos(rw, tw)
                        if pos:
                            clean_t = _clean(_dehyphen(str(t_val))) or ""
                            match_c = _clean(str(r_val)) or ""
                            found_it = False
                            if match_c and match_c in clean_t:
                                end_pat = "" if match_c[-1] in ":?.!" else r"\s*(?:$|[:?.!(\[])"
                                if regex.search(
                                    rf"(?:^|[^\p{{L}}\p{{N}}]){regex.escape(match_c)}{end_pat}",
                                    clean_t,
                                ):
                                    found_it = True
                            if not found_it:
                                if any(p + len(rw) == len(tw) for p in pos):
                                    found_it = True
                                else:
                                    last_w = rw[-1]
                                    if regex.search(
                                        rf"\b{regex.escape(last_w)}\s*(?:$|[:?.!(\[])",
                                        _fold_greek(clean_t) or "",
                                    ):
                                        found_it = True
                            in_text[j] = found_it

        cd = _delimited(c_val)
        rd = _delimited(r_val)
        main_title[j] = _starts_at_delim(cd, rd) or _starts_at_delim(rd, cd)

        if not _na(c_val) and b_val:
            tr_m = _BRACKET_TR_RE.search(str(c_val))
            if tr_m:
                tx = _norm_title(tr_m.group(0))
                if tx and (1.0 - _adist(tx, b_val) / max(len(tx), len(b_val))) >= title_similarity:
                    translated[j] = True

        if a_val and b_val:
            sh, lg = (a_val, b_val) if len(a_val) < len(b_val) else (b_val, a_val)
            starts_same[j] = len(sh) >= 20 and lg.startswith(sh)

        known = charsim[j] is not None
        ag = (
            (known and (charsim[j] or 0.0) >= title_similarity)
            or in_text[j]
            or main_title[j]
            or translated[j]
        )
        agrees[j] = ag
        sm = known and _same_title(c_val, r_val)
        if (
            known
            and in_text[j]
            and a_val is not None
            and b_val is not None
            and len(b_val) >= len(a_val)
        ):
            sm = True
        same[j] = sm
        exact[j] = sm or (known and (in_text[j] or translated[j]))
        mismatch[j] = known and not ag

    return _TitleCheckResult(mismatch, agrees, starts_same, charsim, exact, same)


# ---------------------------------------------------------------------------
# Author parsing & comparison
# ---------------------------------------------------------------------------


class _AuthorNames(NamedTuple):
    family: list[str | None]
    given: list[str | None]


def _parse_match_authors(a: Any) -> _AuthorNames:
    """Extract (family, given) lists from DataFrame, list[dict], or ``"Family, Given; ..."``."""
    if _na(a) if not isinstance(a, pd.DataFrame | list | tuple | Mapping) else False:
        return _AuthorNames([], [])
    fams: list[str | None] = []
    givs: list[str | None] = []
    if isinstance(a, pd.DataFrame):
        if len(a) == 0 or "family" not in a.columns:
            return _AuthorNames([], [])
        fams = [None if _na(v) else str(v) for v in a["family"].tolist()]
        if "given" in a.columns:
            givs = [None if _na(v) else str(v) for v in a["given"].tolist()]
        else:
            givs = [None] * len(fams)
    elif isinstance(a, list | tuple):
        if not a:
            return _AuthorNames([], [])
        if all(isinstance(x, Mapping) for x in a):
            for x in a:
                fv = x.get("family")
                gv = x.get("given")
                fams.append(None if _na(fv) else str(fv))
                givs.append(None if _na(gv) else str(gv))
        else:
            return _parse_match_authors("; ".join(str(x) for x in a if not _na(x)))
    elif isinstance(a, str):
        if not a:
            return _AuthorNames([], [])
        for part in a.split("; "):
            bits = part.split(", ")
            fams.append(bits[0] if bits else None)
            givs.append(bits[1] if len(bits) > 1 else None)
    else:
        return _AuthorNames([], [])

    # Drop non-person "Members*" entries and strip leading initials without space ("Y.L.Wang")
    out_f: list[str | None] = []
    out_g: list[str | None] = []
    for f_v, g_v in zip(fams, givs, strict=True):
        if f_v is not None and _MEMBERS_RE.match(f_v):
            continue
        if f_v is not None:
            f_v = _LEAD_INITIALS_RE.sub("", f_v)
        out_f.append(f_v)
        out_g.append(g_v)
    return _AuthorNames(out_f, out_g)


def _split_semicolon_names(a: str | None) -> _AuthorNames:
    if _na(a) or not str(a):
        return _AuthorNames([], [])
    fams: list[str | None] = []
    givs: list[str | None] = []
    for p in str(a).split(";"):
        ps = p.strip()
        if "," in ps:
            fam, _, giv = ps.partition(",")
            fams.append(fam.strip())
            givs.append(giv.strip())
        else:
            fams.append(ps)
            givs.append(None)
    return _AuthorNames(fams, givs)


def _letters_only(x: str | None) -> str:
    if _na(x):
        return ""
    return _NON_LETTER_RE.sub("", _clean(str(x)) or "")


def _umlaut_expand(x: str | None) -> str:
    if _na(x):
        return ""
    s = (_decode_entities(str(x)) or "").lower()
    s = s.replace("\u00e4", "ae").replace("\u00f6", "oe").replace("\u00fc", "ue")
    return s.replace("\u00f8", "oe").replace("\u00e5", "aa")


def _letters_umlaut(x: str | None) -> str:
    return _letters_only(_umlaut_expand(x))


def _corrupt_surname_pat(x: str) -> re.Pattern[str] | None:
    if not _CORRUPT_SURNAME_RE.search(x):
        return None
    x_mark = _CORRUPT_SURNAME_SUB_RE.sub("\x02", x)
    parts = (x_mark + " ").split("\x02")
    pl = [_letters_only(p) for p in parts]
    if sum(len(p) for p in pl) < 4:
        return None
    return re.compile("^" + "[a-z]{1,2}".join(re.escape(p) for p in pl) + "$")


def _strip_gen_suffix(x: str) -> str:
    return _GEN_SUFFIX_RE.sub("", x.strip())


def _last_part_raw(x: str) -> str:
    return _LAST_PART_RE.sub("", _strip_gen_suffix(x))


def _last_part(x: str) -> str:
    return _letters_only(_last_part_raw(x))


def _last_part_u(x: str) -> str:
    return _letters_umlaut(_last_part_raw(x))


class _CitedSurnames(NamedTuple):
    name: list[str]
    name_u: list[str]
    last: list[str]
    last_u: list[str]
    one_word: list[bool]
    given_first: list[bool]
    given: list[str]
    ends: list[frozenset[str]]


def _cited_surnames(o: str) -> _CitedSurnames:
    raw = _rejoin_diacritics(o) or ""
    people = [p.strip() for p in raw.split(";") if p.strip()]
    names: list[str] = []
    names_u: list[str] = []
    lasts: list[str] = []
    lasts_u: list[str] = []
    one_word: list[bool] = []
    given_first: list[bool] = []
    givens: list[str] = []
    ends: list[frozenset[str]] = []

    for p in people:
        has_comma = "," in p
        fam_raw = p.split(",", 1)[0] if has_comma else p
        fam = _strip_gen_suffix(fam_raw.strip())
        names.append(_letters_only(fam))
        names_u.append(_letters_umlaut(fam))
        lasts.append(_last_part(fam))
        lasts_u.append(_last_part_u(fam))
        one_word.append(has_comma and not bool(re.search(r"[\s\u00a0]", fam)))
        given_first.append(not has_comma)
        givens.append(_letters_only(p.split(",", 1)[1]) if has_comma else "")
        w_parts = [t for t in re.split(r"[\s\u00a0]+", fam) if t]
        w = [_letters_only(t) for t in w_parts]
        w = [t for t in w if t]
        wu = [_letters_umlaut(t) for t in w_parts]
        wu = [t for t in wu if t]
        end_set: set[str] = set()
        for k in range(1, len(w) + 1):
            end_set.add("".join(w[-k:]))
        for k in range(1, len(wu) + 1):
            end_set.add("".join(wu[-k:]))
        ends.append(frozenset(end_set))

    return _CitedSurnames(names, names_u, lasts, lasts_u, one_word, given_first, givens, ends)


def _person_matches(
    x: str, cs: _CitedSurnames, g: str | None = None, swapped: bool = False
) -> list[bool]:
    x_clean = _strip_gen_suffix(x)
    full = _letters_only(x_clean)
    full_u = _letters_umlaut(x_clean)
    fulls = {full, full_u}
    last = _last_part(x_clean)
    last_u = _last_part_u(x_clean)
    lasts = {last, last_u}
    record_one_word = not bool(re.search(r"[\s\u00a0]", x_clean))
    rec_ends: set[str] = set()
    if not record_one_word:
        parts = [t for t in re.split(r"[\s\u00a0]+", x_clean) if t]
        rw = [_letters_only(t) for t in parts]
        rw = [t for t in rw if t]
        rwu = [_letters_umlaut(t) for t in parts]
        rwu = [t for t in rwu if t]
        if len(rw) >= 2:
            for k in range(1, len(rw) + 1):
                rec_ends.add("".join(rw[-k:]))
        if len(rwu) >= 2:
            for k in range(1, len(rwu) + 1):
                rec_ends.add("".join(rwu[-k:]))
    g_let = "" if _na(g) else _letters_only(str(g))
    rec_words = [_letters_only(t) for t in re.split(r"[\s\u00a0]+", x_clean) if t]
    rec_words = [t for t in rec_words if t]
    family_first = (not g_let) and len(rec_words) == 2
    corrupt_pat = _corrupt_surname_pat(x_clean)

    out: list[bool] = []
    for i in range(len(cs.name)):
        cn, cnu = cs.name[i], cs.name_u[i]
        cl, clu = cs.last[i], cs.last_u[i]
        hit = (
            cn in fulls
            or cnu in fulls
            or (cs.one_word[i] and (cn in lasts or cnu in lasts))
            or (not cs.given_first[i] and len(cn) >= 4 and (cn in rec_ends or cnu in rec_ends))
            or (record_one_word and not cs.given_first[i] and (cl in fulls or clu in fulls))
            or (cs.given_first[i] and bool(fulls & cs.ends[i]))
            or (
                corrupt_pat is not None
                and (bool(corrupt_pat.search(cn)) or bool(corrupt_pat.search(cl)))
            )
            or (
                family_first
                and cs.one_word[i]
                and cn == rec_words[0]
                and bool(cs.given[i])
                and cs.given[i][:1] == rec_words[1][:1]
            )
            or (
                swapped
                and bool(g_let)
                and bool(full)
                and cn == g_let
                and bool(cs.given[i])
                and cs.given[i][:1] == full[:1]
            )
        )
        out.append(hit)
    return out


def _printed_words(o: str) -> list[str]:
    return [w for w in re.split(r"[\s\u00a0,;&]+", o) if _letters_only(w)]


def _words_match(x: str, w: Sequence[str]) -> bool:
    x_clean = _strip_gen_suffix(x)
    fulls = {_letters_only(x_clean), _letters_umlaut(x_clean)}
    lasts = {_last_part(x_clean), _last_part_u(x_clean)}
    wl = [_letters_only(t) for t in w]
    wlu = [_letters_umlaut(t) for t in w]

    def join_vec(v: list[str]) -> set[str]:
        res: set[str] = set()
        nv = len(v)
        for k in (1, 2, 3):
            if nv < k:
                continue
            if k == 1:
                res.update(t for t in v if t)
            else:
                for s in range(nv - k + 1):
                    seg = v[s : s + k]
                    if all(len(t) >= 2 for t in seg):
                        res.add("".join(seg))
        return res

    joined = join_vec(wl) | join_vec(wlu)
    corrupt_pat = _corrupt_surname_pat(x_clean)
    if corrupt_pat is not None and any(corrupt_pat.search(t) for t in joined):
        return True
    if fulls & joined:
        return True
    if lasts & set(wl) or lasts & set(wlu):
        return True
    w_lasts = {_last_part(t) for t in w} | {_last_part_u(t) for t in w}
    return bool(fulls & w_lasts)


def _author_block(text: str | None, title: str | None) -> str:
    if _blank(text):
        return ""
    tx = _clean(_dehyphen(str(text))) or ""
    if not _blank(title):
        tt = _clean(_dehyphen(str(title))) or ""
        if tt:
            at = tx.find(tt[:20])
            if at >= 0:
                return tx[:at]
            tw = [t for t in _NON_ALNUM_RUN_RE.sub(" ", tt).strip().split(" ") if t]
            if len(tw) >= 3:
                m = regex.search(r"\W+".join(regex.escape(t) for t in tw[:3]), tx)
                if m:
                    return tx[: m.start()]
    head_tx = tx[:350]
    ym = _AUTH_YEAR_RE.search(head_tx)
    return head_tx[: ym.start()] if ym and ym.start() > 0 else ""


def _r_head(seq: list[Any], n: int | float) -> list[Any]:
    """Match R's ``utils::head.default(x, n)`` for int, float, negative, and Inf."""
    length = len(seq)
    k = max(length + n, 0) if n < 0 else min(n, length)
    return seq[: int(k)]


def _author_check_one(
    rec_authors: _AuthorNames,
    cited_o: Any,
    as_printed: bool,
    text: str | None,
    title: str | None,
    max_authors: int | float,
) -> str | None:
    l_in = rec_authors.family
    g_in = rec_authors.given
    if not l_in or all(_na(x) for x in l_in):
        return None
    if isinstance(cited_o, list | tuple):
        o_raw = "; ".join(str(x) for x in cited_o if not _na(x))
    elif _na(cited_o):
        o_raw = ""
    else:
        o_raw = str(cited_o)
    if not o_raw.strip():
        return None

    first = l_in[0] if (l_in[0] is not None and _letters_only(l_in[0])) else None
    first_g = g_in[0] if g_in else None
    l_full: list[str] = []
    g_full: list[str | None] = []
    for f_v, g_v in zip(l_in, g_in, strict=True):
        if f_v is not None and _letters_only(f_v):
            l_full.append(f_v)
            g_full.append(g_v)

    l_chk = _r_head(l_full, max_authors)
    g_chk = _r_head(g_full, max_authors)

    before = _author_block(text, title)
    cut_etal = bool(_ETAL_RE.search(o_raw) or _ETAL_RE.search(before))
    cut_ellipsis = bool(_ELLIPSIS_RE.search(o_raw) or _ELLIPSIS_RE.search(before))
    o_no_etal = _ETAL_RE.sub("", o_raw)
    o_no_ell = _ELLIPSIS_RE.sub("", o_no_etal)
    tail_mismatch: list[str] = []
    swap: list[bool] = [False] * len(l_chk)

    if as_printed:
        w = _printed_words(o_no_ell)
        if cut_ellipsis:
            if _ELLIPSIS_RE.search(o_no_etal):
                parts_e = _ELLIPSIS_RE.split(o_no_etal)
                pre_o = parts_e[0]
                post_o = parts_e[-1] if len(parts_e) >= 2 else ""
                n_pre = len(
                    [
                        s
                        for s in re.split(r"(?<=\.),\s*|\s*&\s*|\s+and\s+|;", pre_o)
                        if _letters_only(s)
                    ]
                )
                l_chk = l_chk[: max(1, n_pre)]
                if _letters_only(post_o) and len(l_full) > len(l_chk):
                    last_rec = l_full[-1]
                    if not _words_match(last_rec, _printed_words(post_o)):
                        tail_mismatch.append(
                            f"{last_rec} is in the record but not in the reference"
                        )
            else:
                l_chk = l_chk[:1]
        elif cut_etal:
            n_vis = len(
                [
                    s
                    for s in re.split(r"(?<=\.),\s*|\s*&\s*|\s+and\s+|;", o_no_ell)
                    if _letters_only(s)
                ]
            )
            l_chk = l_chk[: max(1, n_vis)]
        found = [_words_match(x, w) for x in l_chk]
        first_ok = first is None or _words_match(first, _printed_words(o_no_ell.split(",", 1)[0]))
    else:
        cs = _cited_surnames(o_no_ell)
        n_cited = sum(1 for nm in cs.name if nm)
        if cut_ellipsis:
            if _ELLIPSIS_RE.search(o_no_etal):
                parts_e = _ELLIPSIS_RE.split(o_no_etal)
                cs_pre = _cited_surnames(parts_e[0])
                n_pre = max(1, sum(1 for nm in cs_pre.name if nm))
                l_chk = l_chk[:n_pre]
                g_chk = g_chk[:n_pre]
                if len(parts_e) >= 2 and _letters_only(parts_e[-1]) and len(l_full) > n_pre:
                    cs_post = _cited_surnames(parts_e[-1])
                    last_rec, last_g = l_full[-1], g_full[-1]
                    if not any(_person_matches(last_rec, cs_post, last_g, swapped=True)):
                        tail_mismatch.append(
                            f"{last_rec} is in the record but not in the reference"
                        )
            elif n_cited >= 2 and len(l_full) >= n_cited:
                last_rec, last_g = l_full[-1], g_full[-1]
                lead_ok = all(
                    any(_person_matches(l_chk[k], cs, g_chk[k], swapped=True))
                    for k in range(min(len(l_chk), n_cited))
                )
                if not lead_ok:
                    n_pre = max(1, n_cited - 1)
                    l_chk = l_chk[:n_pre]
                    g_chk = g_chk[:n_pre]
                    if len(l_full) > n_pre and not any(
                        _person_matches(last_rec, cs, last_g, swapped=True)
                    ):
                        tail_mismatch.append(
                            f"{last_rec} is in the record but not in the reference"
                        )
                else:
                    l_chk = l_chk[:n_cited]
                    g_chk = g_chk[:n_cited]
            else:
                l_chk = l_chk[: max(1, n_cited)]
                g_chk = g_chk[: max(1, n_cited)]
        elif cut_etal:
            l_chk = l_chk[: max(1, n_cited)]
            g_chk = g_chk[: max(1, n_cited)]

        found_plain = [any(_person_matches(x, cs)) for x in l_chk]
        swap = [
            (not fp) and any(_person_matches(l_chk[k], cs, g_chk[k], swapped=True))
            for k, fp in enumerate(found_plain)
        ]
        found = [fp or sw for fp, sw in zip(found_plain, swap, strict=True)]
        first_ok = (
            first is None or not cs.name or _person_matches(first, cs, first_g, swapped=True)[0]
        )

        if (not all(found) or not first_ok) and before:
            bw = _printed_words(before)
            people_raw = [
                p.strip() for p in (_rejoin_diacritics(o_no_ell) or "").split(";") if p.strip()
            ]
            given_parts = [p.split(",", 1)[1].strip() if "," in p else "" for p in people_raw]
            non_empty_given = [gp for gp in given_parts if gp]

            def in_given_slot(nm: str) -> bool:
                return any(_words_match(nm, _printed_words(gp)) for gp in non_empty_given)

            has_detached = not _na(text) and bool(_DETACHED_DIACRITIC_RE.search(str(text)))
            if not all(found):
                for k, ok_k in enumerate(found):
                    if (
                        not ok_k
                        and len(_letters_only(_strip_gen_suffix(l_chk[k]))) >= 2
                        and _words_match(l_chk[k], bw)
                        and (in_given_slot(l_chk[k]) or has_detached)
                    ):
                        found[k] = True
            if not first_ok and first is not None:
                lead_clause = re.sub(r"^\s*\[?\d+\]?\.?\s+", "", before.strip())
                lead_clause = re.sub(r"[,;&].*|\s+and\s+.*", "", lead_clause)
                first_given = given_parts[0] if given_parts else ""
                first_shifted = bool(first_given) and _words_match(
                    first, _printed_words(first_given)
                )
                if _words_match(first, _printed_words(lead_clause)) and (
                    first_shifted or has_detached
                ):
                    first_ok = True

    cited_words_all = list(dict.fromkeys(re.split(r"[;,&\s\u00a0]+", o_no_ell.strip())))
    cited_words = [cw for cw in cited_words_all if len(_letters_only(cw)) >= 2]
    cited_letters = [_letters_only(cw) for cw in cited_words]
    missing_notes: list[str] = []
    for x, ok_x in zip(l_chk, found, strict=True):
        if ok_x:
            continue
        xl = _letters_only(x)
        if cited_words:
            dists = [_adist(xl, cl) / max(len(xl), len(cl), 1) for cl in cited_letters]
            min_d = min(dists)
            if min_d <= 1.0 / 3.0:
                best_cw = cited_words[dists.index(min_d)]
                missing_notes.append(f"{x} is cited as {best_cw}")
                continue
        missing_notes.append(f"{x} is in the record but not in the reference")

    all_missing = missing_notes + tail_mismatch
    if all_missing:
        return "; ".join(all_missing)
    if not first_ok and first is not None:
        return f"the record's first author, {first}, is not cited first"
    if not as_printed and any(swap):
        swapped_names = [x for x, sw in zip(l_chk, swap, strict=True) if sw]
        return "SWAP:" + ", ".join(swapped_names)
    return None


def _split_swap(notes: Sequence[str | None]) -> tuple[list[str | None], list[str | None]]:
    out_note: list[str | None] = []
    out_swap: list[str | None] = []
    for n in notes:
        if n is not None and n.startswith("SWAP:"):
            out_note.append(None)
            out_swap.append(
                f"given and family names are swapped in the record or the citation "
                f"(family name in the record: {n[5:]})"
            )
        else:
            out_note.append(n)
            out_swap.append(None)
    return out_note, out_swap


# ---------------------------------------------------------------------------
# Crossref date lookup (year_source)
# ---------------------------------------------------------------------------


def _year_source(
    dois: Sequence[str | None],
    cited: Sequence[int | None],
    records: Sequence[int | None],
    year_tolerance: int,
) -> tuple[list[str | None], list[int | None]]:
    from metacheck.db.crossref import crossref_doi
    from metacheck.db.doi import doi_clean, doi_valid_format

    n = len(dois)
    out_src: list[str | None] = [None] * n
    out_yr: list[int | None] = [None] * n
    ok_idx = [
        i
        for i in range(n)
        if dois[i] is not None
        and doi_valid_format(doi_clean(str(dois[i]))) is True
        and cited[i] is not None
    ]
    if not ok_idx:
        return out_src, out_yr
    date_cols = [col for _, col in _RECORD_DATES]
    try:
        cr = crossref_doi([dois[i] for i in ok_idx], select=["DOI", *date_cols])
    except Exception:
        return out_src, out_yr
    if cr is None or len(cr) != len(ok_idx):
        return out_src, out_yr

    for row_i, orig_i in enumerate(ok_idx):
        yrs: list[int | None] = []
        for _, col in _RECORD_DATES:
            if col in cr.columns:
                val = cr[col].iloc[row_i]
                if not _na(val):
                    yrs.append(_as_int(str(val)[:4]))
                else:
                    yrs.append(None)
            else:
                yrs.append(None)
        pub_yrs = [y for y in yrs[:_N_PUB_DATES] if y is not None]
        pub_min = min(pub_yrs) if pub_yrs else None
        if pub_min is not None:
            for c_idx in range(_N_PUB_DATES, len(yrs)):
                if yrs[c_idx] is not None and yrs[c_idx] > pub_min:  # type: ignore[operator]
                    yrs[c_idx] = None
        c_yr = cited[orig_i]
        assert c_yr is not None
        chosen_k: int | None = None
        for k, y in enumerate(yrs):
            if y is not None and abs(y - c_yr) <= year_tolerance:
                chosen_k = k
                break
        if chosen_k is None:
            continue
        kind = _RECORD_DATES[chosen_k][0]
        rec_yr = records[orig_i]
        if kind != "published" and not (
            rec_yr is not None and abs(c_yr - rec_yr) <= year_tolerance + 1
        ):
            continue
        out_src[orig_i] = kind
        out_yr[orig_i] = yrs[chosen_k]
    return out_src, out_yr


def _year_note_text(src: str, year: int | None, record_yr: Any) -> str:
    label = {
        "created": "DOI's creation",
        "accepted": "work's acceptance",
        "approved": "work's approval",
    }.get(src, src)
    yr_s = "NA" if _na(year) else str(year)
    rec_s = "NA" if _na(record_yr) else str(record_yr)
    return f"the cited year is near the year of the {label} ({yr_s}); the work was published in {rec_s}"


# ---------------------------------------------------------------------------
# Report HTML escaping, word/letter diffs, links
# ---------------------------------------------------------------------------


def _esc(x: Any) -> str:
    if _na(x):
        return "NA"
    s = _strip_markup(_decode_entities(str(x))) or ""
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _WS_RE.sub(" ", s).strip()


def _strike(x: str) -> str:
    return f'<del style="color:#c00">{_esc(x)}</del>' if x else ""


def _added(x: str) -> str:
    return f'<ins style="color:#1a7f37">{_esc(x)}</ins>' if x else ""


def _letter_diff(a: str, b: str) -> str:
    a = _PD_RE.sub("-", a)
    b = _PD_RE.sub("-", b)
    tr = _adist_trafos(a, b)
    out: list[str] = []
    same = d = ins = ""
    i = j = 0

    def flush() -> None:
        nonlocal same, d, ins
        if same:
            out.append(_esc(same))
        if d:
            out.append(_strike(d))
        if ins:
            out.append(_added(ins))
        same = d = ins = ""

    for t in tr:
        if t == "M":
            if d or ins:
                flush()
            same += a[i]
            i += 1
            j += 1
        else:
            if same:
                out.append(_esc(same))
                same = ""
            if t in ("S", "D"):
                d += a[i]
                i += 1
            if t in ("S", "I"):
                ins += b[j]
                j += 1
    flush()
    return "".join(out)


def _word_diff(a: str, b: str) -> str:
    ta = a.strip().split()
    tb = b.strip().split()

    def key(w: str) -> str:
        s = _deaccent(w.lower()) or ""
        return _uk_us_word(regex.sub(r"[^[:alnum:]]", "", s))

    ka = [key(w) for w in ta]
    kb = [key(w) for w in tb]
    na, nb = len(ta), len(tb)
    lcs = [[0] * (nb + 1) for _ in range(na + 1)]
    for i in range(na - 1, -1, -1):
        for j in range(nb - 1, -1, -1):
            if ka[i] == kb[j]:
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])

    out: list[str] = []
    da: list[str] = []
    db: list[str] = []

    def flush() -> None:
        nonlocal da, db
        if (
            len(da) == 1
            and len(db) == 1
            and _adist(da[0], db[0]) / max(len(da[0]), len(db[0]), 1) <= 0.4
        ):
            out.append(_letter_diff(da[0], db[0]))
        else:
            parts: list[str] = []
            if da:
                parts.append(_strike(" ".join(da)))
            if db:
                parts.append(_added(" ".join(db)))
            if parts:
                out.append(" ".join(parts))
        da = []
        db = []

    i = j = 0
    while i < na or j < nb:
        if i < na and j < nb and ka[i] == kb[j]:
            if da or db:
                flush()
            out.append(_esc(ta[i]))
            i += 1
            j += 1
        elif j >= nb or (i < na and lcs[i + 1][j] >= lcs[i][j + 1]):
            da.append(ta[i])
            i += 1
        else:
            db.append(tb[j])
            j += 1
    if da or db:
        flush()
    return " ".join(p for p in out if p)


def _correction(label: str, cited: Any, record: Any, words: bool = True) -> str:
    c_str = "" if _na(cited) else _WS_RE.sub(" ", str(cited).strip())
    r_str = _WS_RE.sub(" ", (_strip_markup(_decode_entities(str(record))) or "").strip())
    if not c_str:
        return f"<b>{label}:</b> (not printed) {_added(r_str)}"
    diff = _word_diff(c_str, r_str) if words else _letter_diff(c_str, r_str)
    return f"<b>{label}:</b> {diff}"


def _author_diff(note: str) -> str:
    parts: list[str] = []
    for n in note.split("; "):
        m = _CITED_AS_RE.match(n)
        if m:
            parts.append(_letter_diff(m.group(2), m.group(1)))
        else:
            parts.append(_esc(n))
    return "; ".join(parts)


def _source_name(x: Any) -> str:
    if _na(x) or x == "crossref":
        return "Crossref"
    if x == "datacite":
        return "DataCite"
    if x == "semanticscholar":
        return "Semantic Scholar"
    return str(x)


def _is_preprint_rec(rec_type: Any, rec_doi: Any) -> bool:
    if not _na(rec_type) and str(rec_type) in ("posted-content", "Preprint"):
        return True
    return bool(not _na(rec_doi) and _PREPRINT_DOI_RE.match(str(rec_doi)))


def _doi_href(doi: Any) -> str | None:
    from metacheck.db._utils import url_encode

    cl = _doi_clean_one(doi)
    if not cl:
        return None
    enc = "/".join(url_encode(p, reserved=True) for p in cl.split("/"))
    return f"https://doi.org/{enc}".replace("'", "%27").replace('"', "%22")


def _safe_url(u: Any) -> str | None:
    if _na(u):
        return None
    s = str(u)
    if not re.match(r"^https?://", s, re.IGNORECASE):
        return None
    return s.replace("'", "%27").replace('"', "%22").replace("<", "%3C").replace(">", "%3E")


def _record_link(doi: Any, url: Any) -> str:
    from metacheck.report import link

    if not _na(doi) and str(doi):
        href = _doi_href(doi)
        res = link(href, _esc(doi))
        return res if isinstance(res, str) else ""
    su = _safe_url(url)
    if su is not None:
        res = link(su, "Semantic Scholar")
        return res if isinstance(res, str) else ""
    return ""


def _ref_text_row(r: Mapping[str, Any]) -> str:
    txt = r.get("text")
    if not _na(txt):
        return str(txt)

    def _s(v: Any) -> str:
        return "NA" if _na(v) else str(v)

    return f"{_s(r.get('authors.orig'))} ({_s(r.get('year.orig'))}). {_s(r.get('title.orig'))}. {_s(r.get('container.orig'))}"


# ---------------------------------------------------------------------------
# Module
# ---------------------------------------------------------------------------


def _bib_author_names(paper: Any) -> dict[tuple[str, Any], str]:
    """Build ``(paper_id, bib_id) -> '; '.join(names)`` from bibr 13.0 ``bib_author``."""
    from metacheck.papers.tables import as_paper_list

    out: dict[tuple[str, Any], list[str]] = {}
    for p in as_paper_list(paper):
        ba = p.get("bib_author")
        if not isinstance(ba, pd.DataFrame) or not len(ba) or "bib_id" not in ba.columns:
            continue
        pid = str(p.paper_id)
        fams = ba["family"].tolist() if "family" in ba.columns else [None] * len(ba)
        lits = ba["literal"].tolist() if "literal" in ba.columns else [None] * len(ba)
        for bid, fam, lit in zip(ba["bib_id"].tolist(), fams, lits, strict=True):
            if _na(bid):
                continue
            name = (
                str(fam).strip()
                if not _na(fam) and str(fam).strip()
                else str(lit).strip()
                if not _na(lit) and str(lit).strip()
                else ""
            )
            if name:
                out.setdefault((pid, bid), []).append(name)
    return {k: "; ".join(v) for k, v in out.items()}


def _in_press_keys(bib: pd.DataFrame) -> set[tuple[str, Any]]:
    """``(paper_id, bib_id)`` keys whose ``bib.is_in_press`` flag is True."""
    if "is_in_press" not in bib.columns or not {"paper_id", "bib_id"} <= set(bib.columns):
        return set()
    return {
        (str(p), b)
        for p, b, ip in zip(
            bib["paper_id"].tolist(),
            bib["bib_id"].tolist(),
            bib["is_in_press"].tolist(),
            strict=True,
        )
        if is_true(ip)
    }


def _enrichment_notes(paper: Any) -> list[str]:
    """Report notes from bibr 13.x ``extraction.enrichment`` and ``diagnostics.verification``."""
    from metacheck.papers.extraction import enrichment_incomplete, extraction_meta
    from metacheck.papers.tables import as_paper_list

    notes: list[str] = []
    for p in as_paper_list(paper):
        ext = extraction_meta(p)
        if not ext:
            continue
        if enrichment_incomplete(p):
            enr = ext.get("enrichment")
            detail = ""
            if (
                isinstance(enr, Mapping)
                and isinstance(enr.get("refs_enriched"), int)
                and isinstance(enr.get("refs_total"), int)
            ):
                detail = f" ({enr['refs_enriched']}/{enr['refs_total']} matched)"
            notes.append(
                f"**Note:** Reference enrichment did not complete{detail}; unmatched references "
                "may reflect a lookup timeout rather than missing records."
            )
        enr = ext.get("enrichment")
        lookups = enr.get("lookups") if isinstance(enr, Mapping) else None
        unreg = 0
        rejected = 0
        if isinstance(lookups, list):
            for lk in lookups:
                if not isinstance(lk, Mapping):
                    continue
                if lk.get("outcome") == "doi_404" and lk.get("registration_agency") == "none":
                    unreg += 1
                elif lk.get("outcome") == "doi_rejected":
                    rejected += 1
        if unreg:
            notes.append(
                f"**Unregistered DOIs:** doi.org confirmed {unreg} cited DOI(s) do not exist."
            )
        if rejected:
            notes.append(
                f"**Mismatched DOIs:** {rejected} cited DOI(s) resolved to a different work or year."
            )
        diag = ext.get("diagnostics")
        verif = diag.get("verification") if isinstance(diag, Mapping) else None
        if isinstance(verif, list):
            disagree = sum(
                1
                for row in verif
                if isinstance(row, Mapping)
                and any(
                    row.get(f) == "disagree" for f in ("volume", "issue", "first_page", "last_page")
                )
            )
            if disagree:
                notes.append(
                    f"**Locator verification:** {disagree} matched reference(s) have a printed "
                    "volume, issue, or page number that disagrees with the registry record."
                )
    return notes


@module(
    title="Reference Accuracy",
    description=(
        "This module compares the details each reference cites with the record of the cited work "
        "and flags references whose details differ. For a reference without a DOI, it searches "
        "for the work by its title and suggests its DOI when the record agrees with the citation."
    ),
    details="""
        A flagged reference is a *possible citation error* (`incoherent` in the tables): its cited details differ from the record. The difference may come from a citation mistake, an error in reading the reference list from the PDF, an error in the record, or an AI-generated reference, so check the original source. Only possible citation errors make the traffic light yellow.

        **Sources and time.** The module uses the Crossref records in the `bib_match` table (see `add_bib_match()`). It also asks doi.org for the record of a cited DOI that Crossref did not return (from DataCite, mEDRA or another agency), Crossref for the dates of records whose year differs, and Crossref, DataCite and Semantic Scholar for the titles of references without a DOI. Semantic Scholar holds many books and conference papers that have no DOI but has strict rate limits. Therefore, it is only queried when the other two did not find the cited work, at about one title a second. A free key in the environment variable `SEMANTIC_SCHOLAR_API_KEY` makes refused requests rarer. With `semantic_scholar = FALSE` it is not queried, and the references it would have been asked about are counted as not checked, not as not found.

        **References with a DOI** are compared field by field with the record of their DOI, after `doi_clean()` has removed the URLs, spaces and punctuation that reading the PDF adds. A cited DOI without a Crossref record is looked up at doi.org, which returns the record from the agency that registered it, and the reference is compared with that record. If the DOI is not registered, the reference is flagged and searched by its title: the work found is shown, and a reference found in no source is listed as not found instead. Any other cited DOI without a record is listed as not checked.

        **References without a DOI** are compared with Crossref's match when its title is almost the cited title (a character similarity of at least 0.9), or is similar and has a Crossref score of at least `suggest_score`; the others are searched by their title in Crossref, DataCite and Semantic Scholar. A record whose title, authors, journal or year differ flags the reference. A record that agrees has its DOI suggested, if it is the only work with a DOI, that title and that year among the records found. A reference found in none of the sources is listed as not found, not flagged: most are books, reports and web pages that these sources do not hold, but a journal article that cannot be found may have a wrong title or may not exist. Each reference without a suggested DOI is listed with the reason. Titles of fewer than three words, and works the reference calls unpublished, are not searched.

        **Books** and other works not cited as articles (as the PDF reader classifies the reference) are never flagged when they have no DOI, because the record found by their title is often not the cited work. They can still get a suggested DOI, when the record lists the cited authors or lists no authors (as publishers' records of books often do). A journal article is not suggested for a cited book, as a journal article with a book's title is usually a review of it; the exception is a reference that names the journal outside the title, which is probably an article that the PDF reader wrongly classified as a book.

        **Fields.** Differences that are usually harmless are tolerated:

        - **DOI**: URL wrappers, spaces, punctuation, the old double slash (`10.1037//`), and DOIs truncated or split by a PDF line-break hyphen when the intact DOI is recoverable. A cited DOI that the registry lists as an alias of the record's DOI is a note.
        - **Year**: up to `year_tolerance` years, or the year of the record's online, print or issue date. A year off by one more year is a note when it is near the year the DOI was created or the work accepted.
        - **Authors**: the record's first `max_authors` surnames must all be cited, its first author first. Surnames are compared on their letters (accents, spacing and case are ignored), allowing shortened compound surnames, particles, ASCII umlaut/Nordic transliterations (`ue`, `oe`, `ae`, `aa`), and corrupted replacement characters in the registry record. A list truncated with "et al." needs only the authors it cites, and given and family names swapped on one side are a note (as they are often metadata errors).
        - **Journal**: ISO 4 abbreviations and common contractions (`Jt.`, `Natl.`, `Compost`), acronyms, a journal code in capitals as the record's name (`QUAGEO`), "&" for "and", British and American spellings, European stopwords, bilingual `=` titles, publisher journal codes, a missing subtitle, a 1-character tail or transposition typo in a long word of a multi-word name, and a conference's proceedings cited without "Proceedings of" or by its acronym ("AAAI"). No word may be skipped. A journal cited by another of its names is accepted when Wikidata gives that name for the journal or for its predecessor or successor (including aliases with a city or subtitle); other names may be flagged. Only journal articles are compared.
        - **Title**: case, punctuation, Unicode forms, a missing subtitle, a translation in square brackets, corrupted replacement characters in the registry record, and British, Canadian and Australian spellings (folded to the American from VarCon's list of spelling variants). Any other difference, even of one word, is flagged.
        - **Preprints**: a cited preprint is not compared on its year, journal or title with its published version, which is a note. A reference cited in a journal whose work is found only as a preprint is flagged, unless its venue is a conference.

        Each limit errs towards not flagging, to keep false alarms few; they are judgement calls set on the papers described under validation. Raising `title_similarity` or `suggest_score` compares fewer records, so it gives fewer flags but also fewer suggested DOIs. Entries that were not read reliably from the PDF (two references read as one, a DOI read without its reference) are listed and not compared. The report shows each difference as a diff of the printed reference and the record.

        <validation>In the earlier 30-paper Psychological Science development benchmark (1,269 references), the module flagged 29 references (24 citation errors by hand), suggested 561 DOIs (63/64 checked correct), and caught 140/141 synthetic errors; on CiteTracer, it flagged or listed as not found 68% of fabricated citations (including 197/197 fabricated venues on the current code) and flagged 0.7% of real ones. In a held-out multi-discipline sample of 160 papers across 8 journals (480 sampled references, `semantic_scholar = FALSE`), it flagged 5.8% of references (28/480): 36% were genuine citation errors (10/28, 95% CI 21-54%), with 25% PDF-reading artifacts, 18% registry or preprint-revision differences, and 21% overly strict rules or title-search mismatches, while 30/30 sampled suggested DOIs were correct. In 24 separate full-bibliography papers (1,622 references), median flags per paper was 2.0 (range 0-15; 25/50 audited flags were citation errors, 50%, 95% CI 37-63%). Precision is highest on cleanly typeset APA papers with full English journal names and lower (~35-50%) on heterogeneous biomedical or preprint-heavy PDFs; check every flag against the original source.</validation>
    """,
    keywords=["reference"],
    requires=["network"],
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
        "Lukas Wallrich <l.wallrich@bbk.ac.uk>",
    ],
    params={
        "paper": "a paper object or paperlist object",
        "max_authors": (
            "how many of the leading authors to compare against the\n"
            'retrieved record. Author lists are routinely truncated with "et al.",\n'
            "and GROBID often drops the tail of long lists, so only\n"
            "the first `max_authors` surnames must match."
        ),
        "title_similarity": (
            "the minimum character-level similarity (0-1, after\n"
            "stripping case, punctuation, footnote markers and diacritics) for a record\n"
            "to be taken as the cited work. Its title must then be the cited title, by\n"
            "the rules under Details."
        ),
        "min_mismatches": (
            "deprecated, and will be removed. How many of the\n"
            "fields most affected by reading the PDF (title and authors) must disagree\n"
            "with the record before a reference is flagged. The default (1) flags a\n"
            "single title or author mismatch. Set to 2 to require both; in the\n"
            "validation this lost all seven author errors and all ten title errors. A mismatched\n"
            "DOI, journal or year flags on its own, whatever this setting."
        ),
        "year_tolerance": (
            "how many years the cited year may differ from the\n"
            "retrieved record before the year is flagged. The default (1) allows a\n"
            "one-year difference, because the online-first and print publication years\n"
            "of an article routinely differ by a year. Set to 0 to require the same\n"
            "year (apart from the date and version rules under Details), or higher\n"
            "to be more lenient."
        ),
        "suggest_score": (
            "for references with no DOI, the minimum Crossref\n"
            "relevance score for Crossref's match to be compared with the\n"
            "reference, and its DOI suggested when nothing differs. A match with a\n"
            "lower score is compared only when it has almost the cited title, as\n"
            "low-scoring matches are often the wrong paper. Raise to be more conservative, lower to\n"
            "suggest more.\n"
            "Scores of 1 or less, as bibr 12.x exports give, are on a 0-1 scale and\n"
            "are compared with `suggest_score / 100`."
        ),
        "semantic_scholar": (
            "whether to search Semantic Scholar for works that\n"
            "Crossref and DataCite did not find (default TRUE). Its requests are paced\n"
            "at about one a second, so FALSE is faster; the references it would have\n"
            "been asked about are then counted as not checked (`search_failed`), not\n"
            "as not found."
        ),
        "llm": (
            "whether this check may use the language model (TRUE or FALSE); the default "
            "copies the global setting `llm_use()`. This check calls no model itself, so "
            "the value has no effect yet"
        ),
    },
)
def ref_accuracy(
    paper: Any,
    max_authors: int = 6,
    title_similarity: float = 0.7,
    min_mismatches: int = 1,
    year_tolerance: int = 1,
    suggest_score: float = 70,
    semantic_scholar: bool = True,
    llm: bool | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """Port of ``inst/modules/ref_accuracy.R::ref_accuracy()``."""
    from metacheck.db.crossref import crossref_doi, crossref_query, datacite_query, doi_csl, doi_ra
    from metacheck.db.doi import doi_valid_format
    from metacheck.db.journals import _journal_lists
    from metacheck.db.semanticscholar import semanticscholar_query
    from metacheck.io.bibr12 import _bibr12_paper_ids
    from metacheck.papers.tables import as_paper_list, paper_table, ref_table
    from metacheck.report import link, scroll_table

    if min_mismatches != 1:
        warnings.warn(
            "`min_mismatches` is deprecated and will be removed: set to 2, it misses "
            "citation errors in a title or in the authors.",
            stacklevel=2,
        )

    bib = paper_table(paper, "bib")
    bib_match = paper_table(paper, "bib_match")

    if len(bib) == 0:
        return {"traffic_light": "na", "summary_text": "We found no references"}

    bib = bib.copy()
    for _opt_col in ("doi", "title", "year", "authors", "container", "bib_type"):
        if _opt_col not in bib.columns:
            bib[_opt_col] = pd.Series(
                [pd.NA] * len(bib),
                index=bib.index,
                dtype="Int64" if _opt_col == "year" else "string",
            )

    paper_list = list(as_paper_list(paper))
    explicit_ids: set[str] = set()
    prov_paper_ids: set[str] = set()
    doi_bib_keys: set[str] = set()
    for p in paper_list:
        bm_p = p.get("bib_match")
        pid_s = None if _na(p.paper_id) else str(p.paper_id)
        if isinstance(bm_p, pd.DataFrame) and pid_s is not None:
            if is_true(bm_p.attrs.get("looked_up")):
                explicit_ids.add(pid_s)
            ids_attr = bm_p.attrs.get("doi_bib_ids")
            if ids_attr is not None:
                prov_paper_ids.add(pid_s)
                for bid in ids_attr:
                    doi_bib_keys.add(f"{pid_s}\x01{bid}")

    if len(bib_match) == 0:
        bib_match = bib.iloc[0:0][list(_COLS)].copy()
    else:
        bib_match = bib_match.copy()
        for _opt_col in ("doi", "title", "year", "authors", "container", "bib_type"):
            if _opt_col not in bib_match.columns:
                bib_match[_opt_col] = pd.Series(
                    [pd.NA] * len(bib_match),
                    index=bib_match.index,
                    dtype="Int64" if _opt_col == "year" else "string",
                )
    if "score" not in bib_match.columns:
        bib_match["score"] = pd.Series([float("nan")] * len(bib_match), dtype="float64")
    if "service" not in bib_match.columns:
        bib_match["service"] = pd.Series([pd.NA] * len(bib_match), dtype="string")

    looked_up_ids = {str(x) for x in bib_match["paper_id"].dropna().tolist()} | explicit_ids

    rt = ref_table(paper)
    rt = (
        rt.drop(columns=["doi"], errors="ignore")
        .drop_duplicates(subset=_KEYS)
        .reset_index(drop=True)
    )

    if len(bib_match) > 0:
        bib_doi_map: dict[tuple[Any, Any], Any] = {}
        for p_v, b_v, d_v in zip(
            bib["paper_id"].tolist(), bib["bib_id"].tolist(), bib["doi"].tolist(), strict=True
        ):
            bib_doi_map.setdefault((p_v, b_v), d_v)
        bm_scores = [_as_numeric(s) for s in bib_match["score"].tolist()]
        bm_svcs = bib_match["service"].tolist()
        order_keys = []
        for idx, (p_v, b_v, sc, svc_v) in enumerate(
            zip(
                bib_match["paper_id"].tolist(),
                bib_match["bib_id"].tolist(),
                bm_scores,
                bm_svcs,
                strict=True,
            )
        ):
            cited_d = bib_doi_map.get((p_v, b_v))
            prefer_doi = (sc is None) and (not _blank(cited_d))
            svc_rank = 0 if isinstance(svc_v, str) and svc_v.lower() == "crossref" else 1
            # sort: prefer_doi True first (0 before 1), then descending score, then Crossref tie-breaker
            score_key = (0, -sc) if sc is not None else (1, 0.0)
            order_keys.append((0 if prefer_doi else 1, score_key[0], score_key[1], svc_rank, idx))
        order_idx = [k[4] for k in sorted(order_keys)]
        bib_match = bib_match.iloc[order_idx].drop_duplicates(subset=_KEYS).reset_index(drop=True)

    bib_author_map = _bib_author_names(paper)
    in_press_keys = _in_press_keys(bib)

    table = _left_join(
        bib.loc[:, _COLS],
        bib_match.loc[:, [*_COLS, "score", "service"]],
        _KEYS,
        suffixes=(".orig", ".match"),
    )
    table = _left_join(table, rt, _KEYS)
    n = len(table)

    # Extract mutable column lists for clean, fast row-level logic
    paper_ids = [None if _na(v) else str(v) for v in table["paper_id"].tolist()]
    bib_ids = table["bib_id"].tolist()
    doi_orig = _chr(table["doi.orig"].tolist())
    title_orig = _chr(table["title.orig"].tolist())
    year_orig_raw = table["year.orig"].tolist()
    authors_orig = table["authors.orig"].tolist()
    container_orig = _chr(table["container.orig"].tolist())
    bib_type_orig = _chr(table["bib_type.orig"].tolist())

    doi_match = _chr(table["doi.match"].tolist())
    title_match = _chr(table["title.match"].tolist())
    year_match_raw = table["year.match"].tolist()
    authors_match = table["authors.match"].tolist()
    container_match = _chr(table["container.match"].tolist())
    bib_type_match = _chr(table["bib_type.match"].tolist())
    scores = [_as_numeric(v) for v in table["score"].tolist()]
    services = _chr(table["service"].tolist())
    texts: list[str | None] = (
        _chr(table["text"].tolist()) if "text" in table.columns else [None] * n
    )

    # 1. Extract DOIs printed in raw text and recover GROBID-truncated / hyphen-inserted doi.orig
    text_doi_n: list[int] = []
    text_doi: list[str | None] = []
    for tx in texts:
        if tx is None:
            text_doi_n.append(0)
            text_doi.append(None)
            continue
        raw_hits = [m.group(0) for m in _DOI_IN_TEXT_RE.finditer(tx)]
        if not raw_hits:
            text_doi_n.append(0)
            text_doi.append(None)
            continue
        cleaned_hits = list(
            dict.fromkeys(
                c
                for h in raw_hits
                if (c := _doi_clean_one(_DOI_PREFIX_STRIP_RE.sub("", h))) is not None
            )
        )
        text_doi_n.append(len(cleaned_hits))
        text_doi.append(cleaned_hits[0] if cleaned_hits else None)

    for ri in range(n):
        if _blank(doi_orig[ri]) or text_doi_n[ri] != 1 or text_doi[ri] is None:
            continue
        if doi_valid_format(text_doi[ri]) is not True:
            continue
        d_o = _norm_doi(doi_orig[ri])
        d_t = _norm_doi(text_doi[ri])
        if d_o is None or d_t is None or d_o == d_t:
            continue
        is_trunc = len(d_o) >= 8 and d_t.startswith(d_o) and len(d_t) > len(d_o)
        is_extra_hyphen = (
            _blank(title_match[ri])
            and len(d_o) > len(d_t)
            and d_o.replace("-", "") == d_t.replace("-", "")
        )
        if is_trunc and not _blank(title_match[ri]) and bib_type_match[ri] in _ARTICLE_SET:
            t1 = _alnum(title_orig[ri])
            t2 = _alnum(title_match[ri])
            if not t1 or not t2 or (1.0 - _adist(t1, t2) / max(len(t1), len(t2))) >= 0.7:
                continue
        if is_trunc or is_extra_hyphen:
            doi_orig[ri] = text_doi[ri]
            if is_trunc and not _blank(title_match[ri]):
                doi_match[ri] = None
                title_match[ri] = None
                year_match_raw[ri] = None
                authors_match[ri] = None
                container_match[ri] = None
                bib_type_match[ri] = None
                scores[ri] = None
                services[ri] = None

    # 2. doi.org lookup (doi_ra + doi_csl) for cited DOIs without a Crossref record
    doi_exists: list[bool | None] = [None] * n
    doi_ra_col: list[str | None] = [None] * n
    unres_idx = [
        i
        for i in range(n)
        if not _blank(doi_orig[i]) and _blank(title_match[i]) and paper_ids[i] in looked_up_ids
    ]
    if unres_idx:
        ra_df = doi_ra([doi_orig[i] for i in unres_idx])
        ra_ex = ra_df["exists"].tolist()
        ra_nm = ra_df["ra"].tolist()
        reg_idx: list[int] = []
        for idx_i, ex_v, nm_v in zip(unres_idx, ra_ex, ra_nm, strict=True):
            doi_exists[idx_i] = None if _na(ex_v) else bool(ex_v)
            doi_ra_col[idx_i] = None if _na(nm_v) else str(nm_v)
            if doi_exists[idx_i] is True:
                reg_idx.append(idx_i)
        if reg_idx:
            csl_df = doi_csl([doi_orig[i] for i in reg_idx])
            for j, idx_i in enumerate(reg_idx):
                ct = csl_df["title"].iloc[j]
                if _blank(ct):
                    continue
                doi_match[idx_i] = (
                    None if _na(csl_df["doi"].iloc[j]) else str(csl_df["doi"].iloc[j])
                )
                title_match[idx_i] = str(ct)
                yr_v = csl_df["year"].iloc[j]
                year_match_raw[idx_i] = None if _na(yr_v) else int(yr_v)
                authors_match[idx_i] = csl_df["authors"].iloc[j]
                cont_v = csl_df["container"].iloc[j]
                container_match[idx_i] = None if _na(cont_v) else str(cont_v)
                bt_v = csl_df["bib_type"].iloc[j]
                bib_type_match[idx_i] = None if _na(bt_v) else str(bt_v)
                ra_cur = doi_ra_col[idx_i]
                services[idx_i] = ra_cur.lower() if ra_cur in ("Crossref", "DataCite") else ra_cur

    # 3. PDF reading problems
    read_problem: list[str | None] = [None] * n
    for i in range(n):
        if _blank(doi_orig[i]) and text_doi[i] is not None and len(_alnum(text_doi[i])) >= 8:
            td = text_doi[i]
            assert td is not None
            dm = doi_match[i]
            same_d = dm is not None and (
                _alnum(td) == _alnum(dm) or _alnum(td) == _alnum(re.sub(r"^[^/]*/", "", dm))
            )
            if same_d:
                doi_orig[i] = td
            else:
                read_problem[i] = (
                    f"A DOI is printed in this reference ({td}), but it was not read from the "
                    "PDF, so it was not looked up."
                )

    doi_only = [
        (not _blank(doi_orig[i]))
        and _blank(title_orig[i])
        and _blank(authors_orig[i])
        and _blank(container_orig[i])
        for i in range(n)
    ]
    for i in range(n):
        if not doi_only[i]:
            continue
        prev_i = i - 1 if (i > 0 and paper_ids[i] == paper_ids[i - 1]) else None
        if (
            prev_i is not None
            and _blank(doi_orig[prev_i])
            and doi_match[prev_i] is not None
            and _norm_doi(doi_orig[i]) == _norm_doi(doi_match[prev_i])
        ):
            doi_orig[prev_i] = doi_orig[i]
            read_problem[i] = "fragment"
        else:
            read_problem[i] = (
                "Only the DOI was read for this entry; the rest of the reference was not "
                "separated from the entry before it."
            )

    text_no_url = ["" if tx is None else _TEXT_URL_RE.sub(" ", tx) for tx in texts]
    for i in range(n):
        if (
            read_problem[i] is None
            and texts[i] is not None
            and not _blank(doi_orig[i])
            and _blank(title_orig[i])
            and _blank(authors_orig[i])
            and len(_NON_LETTER_RE.sub("", text_no_url[i])) < 15
        ):
            read_problem[i] = (
                "This entry is a fragment split from another reference when reading the PDF, "
                "so it was not checked."
            )

    for i in range(n):
        if read_problem[i] is not None or texts[i] is None:
            continue
        tx = texts[i]
        assert tx is not None
        m_f = _FOOTER_PAT_RE.search(tx)
        if not m_f:
            continue
        ftxt = m_f.group(0)
        before_f = tx[: m_f.start()].strip()
        after_f = tx[m_f.end() :].strip()
        cleaned_tx = f"{before_f} {after_f}".strip()
        fields_blob = f"{authors_orig[i]} {title_orig[i]} {container_orig[i]}"
        yr_str = "" if _na(year_orig_raw[i]) else str(year_orig_raw[i])
        yr_in_footer = (
            bool(yr_str)
            and bool(re.search(rf"\b{re.escape(yr_str)}\b", ftxt))
            and not bool(re.search(rf"\b{re.escape(yr_str)}\b", cleaned_tx))
        )
        in_middle = (
            len(_NON_LETTER_RE.sub("", before_f)) >= 6 and len(_NON_LETTER_RE.sub("", after_f)) >= 6
        )
        if _FOOTER_WORDS_RE.search(fields_blob) or yr_in_footer or in_middle:
            read_problem[i] = (
                "A publisher download footer was merged into this reference when reading the PDF, "
                "so it was not checked."
            )
        else:
            texts[i] = cleaned_tx

    for i in range(n):
        tx = texts[i]
        if read_problem[i] is None and tx is not None and len(_APA_START_RE.findall(tx)) >= 2:
            read_problem[i] = (
                "This entry contains two references, which were read from the PDF as one, "
                "so it was not checked."
            )

    # 4. DOI mismatch & alias
    bibr12_ids = {str(x) for x in _bibr12_paper_ids(paper)}
    scores_lost = {
        paper_ids[i]
        for i in range(n)
        if _blank(doi_orig[i])
        and not _blank(title_match[i])
        and scores[i] is None
        and doi_exists[i] is None
        and paper_ids[i] in bibr12_ids
    }
    doi_alias: list[bool] = [False] * n
    doi_mismatch: list[bool] = [False] * n
    for i in range(n):
        has_o = doi_orig[i] is not None and doi_orig[i] != ""
        nd_o = _norm_doi(doi_orig[i])
        nd_m = _norm_doi(doi_match[i])
        differs = has_o and nd_m is not None and nd_o != nd_m
        pid_s = paper_ids[i]
        prov_k = pid_s in prov_paper_ids
        if prov_k:
            by_doi_evid = (f"{pid_s}\x01{bib_ids[i]}" in doi_bib_keys) or (doi_exists[i] is True)
        else:
            by_doi_evid = scores[i] is None
        valid_clean = (
            doi_valid_format(_doi_clean_one(doi_orig[i])) is True if doi_orig[i] else False
        )
        looked_up_by_doi = by_doi_evid and valid_clean and (prov_k or pid_s not in scores_lost)
        doi_alias[i] = differs and looked_up_by_doi
        doi_mismatch[i] = differs and not doi_alias[i]

    # 5. Year mismatch
    year_num = [_as_numeric(v) for v in year_orig_raw]
    year_match_num = [_as_numeric(v) for v in year_match_raw]
    year_mismatch: list[bool] = [False] * n
    for i in range(n):
        if (paper_ids[i], bib_ids[i]) in in_press_keys:
            continue
        yn = year_num[i]
        ym = year_match_num[i]
        if yn is None or ym is None:
            continue
        from_doi = False
        if yn < 1500:
            from_doi = True
        else:
            ys = str(int(yn))
            doi_i = doi_orig[i]
            tx_i = texts[i]
            in_doi = (doi_i is not None and bool(re.search(rf"\b{ys}\b", doi_i))) or (
                tx_i is not None and f"10.{ys}/" in tx_i
            )
            if in_doi and text_no_url[i].strip() and not re.search(rf"\b{ys}\b", text_no_url[i]):
                from_doi = True
        if not from_doi and abs(yn - ym) > year_tolerance:
            year_mismatch[i] = True

    # 6. Journal / container comparison + Wikidata successions + title spill
    article_number = [
        c is not None and bool(_ARTICLE_NUM_RE.match(c.strip().lower())) for c in container_orig
    ]
    is_article = [
        bib_type_match[i] in ("article", "journal_article") or bib_type_match[i] is None
        for i in range(n)
    ]
    container_mismatch: list[bool] = [False] * n
    for i in range(n):
        if (
            is_article[i]
            and not article_number[i]
            and not _blank(container_orig[i])
            and not _blank(container_match[i])
        ):
            a_c, b_c = container_orig[i], container_match[i]
            assert a_c is not None and b_c is not None
            if not _journal_coherent(a_c, b_c, texts[i]) and not _publisher_code_match(
                a_c, b_c, doi_match[i]
            ):
                container_mismatch[i] = True

    successions = _JournalSuccessions()
    for k in range(n):
        if not container_mismatch[k]:
            continue
        co, cm = container_orig[k], container_match[k]
        assert co is not None and cm is not None
        if successions.succeeds(co, cm):
            container_mismatch[k] = False
            continue
        if texts[k] is not None and ":" in cm:
            cc = _clean(co) or ""
            cr = _clean(cm) or ""
            if cc and cr.endswith(f": {cc}"):
                ct = _clean(texts[k]) or ""
                at = ct.find(cc)
                if at > 0:
                    pre_sub = ct[:at].strip()
                    cand_j = re.sub(r"^.*\.\s+(?=[a-z][^.]*$)", "", pre_sub).strip()
                    if pre_sub:
                        tt = _clean(title_orig[k]) or "" if not _blank(title_orig[k]) else ""
                        if tt and tt in pre_sub:
                            after_t = re.sub(rf"^.*?{re.escape(tt)}\W*", "", pre_sub).strip()
                        else:
                            after_t = cand_j
                        full_in_text = f"{after_t} {cc}".strip()
                        if after_t and (
                            _journal_coherent(full_in_text, cm, None)
                            or successions.succeeds(full_in_text, cm)
                        ):
                            container_mismatch[k] = False

    for k in range(n):
        if container_mismatch[k] and _title_spill_in_container(
            container_orig[k],
            container_match[k],
            title_orig[k],
            title_match[k],
            texts[k],
            successions,
        ):
            container_mismatch[k] = False

    # 7. Title check
    tc = _title_check(title_orig, title_match, texts, title_similarity, container_orig)
    title_mismatch = [tc.charsim[i] is not None and not tc.exact[i] for i in range(n)]
    title_starts_same = list(tc.starts_same)
    title_agrees = list(tc.agrees)
    title_charsim = list(tc.charsim)

    # 8. Crossref record dates check for year mismatches
    year_note: list[str | None] = [None] * n
    note_record: list[str | None] = [None] * n
    ychk = [i for i in range(n) if year_mismatch[i] and (title_agrees[i] or title_starts_same[i])]
    if ychk:
        srcs, src_yrs = _year_source(
            [doi_match[i] for i in ychk],
            [_as_int(year_orig_raw[i]) for i in ychk],
            [_as_int(year_match_raw[i]) for i in ychk],
            year_tolerance,
        )
        for idx_y, src_v, yr_v in zip(ychk, srcs, src_yrs, strict=True):
            if src_v is not None:
                year_mismatch[idx_y] = False
                if src_v != "published":
                    year_note[idx_y] = _year_note_text(src_v, yr_v, year_match_raw[idx_y])
                    note_record[idx_y] = doi_match[idx_y]

    # 9. Preprints and conference venues
    cited_preprint = [
        bib_type_orig[i] == "preprint"
        or (
            not _blank(container_orig[i])
            and bool(_PREPRINT_WORDS_RE.search(container_orig[i] or ""))
        )
        or (
            _blank(container_orig[i])
            and texts[i] is not None
            and bool(_PREPRINT_WORDS_RE.search(texts[i] or ""))
        )
        for i in range(n)
    ]
    published_doi: list[str | None] = [None] * n
    looks_like_conference = [
        (not _blank(container_orig[i]))
        and (
            bool(_CONF_WORDS_RE.search(container_orig[i] or ""))
            or bool(_ACRONYM_WORD_RE.search(container_orig[i] or ""))
        )
        and not (
            bool(_JOURNAL_WORDS_RE.search(container_orig[i] or ""))
            and not bool(_EVENT_WORDS_RE.search(container_orig[i] or ""))
        )
        for i in range(n)
    ]
    need_jc = [
        looks_like_conference[i]
        and not cited_preprint[i]
        and paper_ids[i] in looked_up_ids
        and (_blank(doi_orig[i]) or _blank(title_match[i]))
        for i in range(n)
    ]
    check_venues: list[str] = list(
        dict.fromkeys(v for v, need in zip(container_orig, need_jc, strict=True) if need and v)
    )
    listed_set: set[str] = set()
    if check_venues:
        lj = _ListedJournals(_journal_lists()["names"])
        listed_set = {v for v in check_venues if lj.is_listed(v)}
    journal_cited = [
        (not cited_preprint[i])
        and (not _blank(container_orig[i]))
        and ((not looks_like_conference[i]) or (container_orig[i] in listed_set))
        and (bib_type_orig[i] not in _NON_JOURNAL_TYPES)
        for i in range(n)
    ]
    preprint_only = [False] * n

    # 10. Author check
    # 10. Author check (supplement with bibr 13.0 bib_author when present)
    authors_for_check = list(authors_orig)
    if bib_author_map:
        for i in range(n):
            extra_au = bib_author_map.get((paper_ids[i] or "", bib_ids[i]))
            if extra_au:
                cur_au = authors_for_check[i]
                if isinstance(cur_au, list | tuple):
                    cur_s = "; ".join(str(x) for x in cur_au if not _na(x))
                elif _na(cur_au):
                    cur_s = ""
                else:
                    cur_s = str(cur_au).strip()
                authors_for_check[i] = f"{cur_s}; {extra_au}" if cur_s else extra_au

    last_names = [_parse_match_authors(a) for a in authors_match]
    per_person: list[bool] = []
    for o in authors_for_check:
        if isinstance(o, list | tuple):
            o_str = "; ".join(str(x) for x in o if not _na(x))
        elif _na(o):
            o_str = ""
        else:
            o_str = str(o)
        per_person.append(
            ";" in o_str or (o_str.count(",") <= 1 and not bool(re.search(r"&|\band\b", o_str)))
        )
    bibr = [paper_ids[i] in bibr12_ids and not per_person[i] for i in range(n)]
    raw_auth_notes = [
        _author_check_one(
            last_names[i], authors_for_check[i], bibr[i], texts[i], title_orig[i], max_authors
        )
        for i in range(n)
    ]
    author_note, name_note = _split_swap(raw_auth_notes)
    author_mismatch = [x is not None for x in author_note]

    # 11. Tiers & record_note & initial incoherence / doi_suggested
    has_own_doi = [not _blank(d) for d in doi_orig]
    has_record = [not _blank(t) for t in title_match]
    looked_up = [pid in looked_up_ids for pid in paper_ids]
    tier: list[str] = []
    for i in range(n):
        if read_problem[i] == "fragment":
            t = "fragment"
        elif read_problem[i] is not None:
            t = "unreadable"
        elif has_own_doi[i] and has_record[i]:
            t = "provided"
        elif has_own_doi[i] and looked_up[i]:
            t = "unresolved"
        elif has_own_doi[i]:
            t = "not_checked"
        elif has_record[i]:
            t = "crossref"
        else:
            t = "none"
        if t == "unresolved":
            if doi_exists[i] is True:
                t = "registered"
            elif doi_exists[i] is None:
                t = "unconfirmed"
        tier.append(t)

    no_match = [(not has_record[i]) and tier[i] != "fragment" for i in range(n)]

    provided_pub = [
        tier[i] == "provided"
        and cited_preprint[i]
        and bib_type_match[i] in _ARTICLE_SET
        and (title_agrees[i] or title_starts_same[i])
        for i in range(n)
    ]
    for i in range(n):
        if provided_pub[i]:
            year_mismatch[i] = False
            container_mismatch[i] = False
            title_mismatch[i] = False
            year_note[i] = None

    record_note: list[str | None] = [None] * n

    def _add_record_note(idx: int, txt: str) -> None:
        if record_note[idx] is None:
            record_note[idx] = txt
        else:
            record_note[idx] = f"{record_note[idx]} {txt}"

    for i in range(n):
        rd = (doi_match[i] or "").lower()
        deposit = bool(_DEPOSIT_DOI_RE.match(rd))
        soft_type = bib_type_match[i] in ("software", "dataset")
        cran = rd.startswith("10.32614/")
        repo_title = deposit and bool(_REPO_TITLE_RE.match(title_match[i] or ""))
        soft_year = (soft_type or deposit) and year_mismatch[i]
        soft_title = (soft_type or cran or repo_title) and title_mismatch[i]
        if soft_year or soft_title:
            _add_record_note(
                i,
                "The record is of software or data: its title can be the name of the deposit "
                "and its year that of another version, so these were not compared.",
            )
            if soft_year:
                year_mismatch[i] = False
            if soft_title:
                title_mismatch[i] = False

        if (
            year_mismatch[i]
            and bool(_TITLE_PAGES_RE.search(title_match[i] or ""))
            and year_match_num[i] is not None
            and year_num[i] is not None
            and year_match_num[i] > year_num[i]  # type: ignore[operator]
        ):
            _add_record_note(
                i,
                "The record's title ends in the article's pages, as in records made when older "
                "volumes were put online, which have the year of that work; the year was not compared.",
            )
            year_mismatch[i] = False

        rc_val = container_match[i] or ""
        if (
            container_mismatch[i]
            and bool(_NO_JOURNAL_PUB_RE.search(rc_val))
            and not bool(_JOURNAL_KEEP_RE.search(rc_val))
        ):
            _add_record_note(
                i,
                f'The record names "{rc_val}" where the journal belongs, which is a publisher, '
                "repository or university, so the journal was not compared.",
            )
            container_mismatch[i] = False

    incoherent = [
        tier[i] == "unresolved"
        or (
            tier[i] == "provided"
            and (
                doi_mismatch[i]
                or year_mismatch[i]
                or container_mismatch[i]
                or (int(title_mismatch[i]) + int(author_mismatch[i])) >= min_mismatches
            )
        )
        for i in range(n)
    ]

    no_doi = [tier[i] in ("crossref", "none") for i in range(n)]
    doi_suggested = [False] * n
    for i in range(n):
        sc = scores[i]
        min_sc = suggest_score if (sc is None or sc > 1.0) else suggest_score / 100.0
        doi_suggested[i] = (
            tier[i] == "crossref"
            and sc is not None
            and sc >= min_sc
            and not _blank(doi_match[i])
            and (title_agrees[i] or title_starts_same[i])
        )
    cr_same_title = [
        tier[i] == "crossref"
        and not _blank(doi_match[i])
        and (title_agrees[i] or title_starts_same[i])
        for i in range(n)
    ]
    title_differs = list(title_mismatch)
    for i in range(n):
        if tier[i] == "crossref":
            title_mismatch[i] = False

    article_pair = [
        (bib_type_match[i] is None or bib_type_match[i] in _ARTICLE_SET)
        and (bib_type_orig[i] is None or bib_type_orig[i] in _ARTICLE_SET)
        for i in range(n)
    ]
    near_same = [
        (title_charsim[i] is not None and title_charsim[i] >= 0.9) or tc.same[i]  # type: ignore[operator]
        for i in range(n)
    ]
    misc_match = [
        cr_same_title[i] and journal_cited[i] and bib_type_match[i] in ("misc", "preprint")
        for i in range(n)
    ]
    for i in range(n):
        if misc_match[i]:
            doi_suggested[i] = False

    compared = [
        cr_same_title[i]
        and not misc_match[i]
        and article_pair[i]
        and (doi_suggested[i] or near_same[i])
        for i in range(n)
    ]
    listed_au = [
        any(f is not None and f != "" for f in last_names[i].family)
        and not _blank(authors_for_check[i])
        for i in range(n)
    ]
    authors_compared = [
        cr_same_title[i]
        and not article_pair[i]
        and tc.same[i]
        and listed_au[i]
        and not author_mismatch[i]
        for i in range(n)
    ]
    book_search = [
        cr_same_title[i] and not article_pair[i] and not authors_compared[i] for i in range(n)
    ]
    preprint_pub = [
        (
            (compared[i] or authors_compared[i])
            and cited_preprint[i]
            and bib_type_match[i] in _ARTICLE_SET
        )
        or provided_pub[i]
        for i in range(n)
    ]
    for i in range(n):
        if preprint_pub[i]:
            year_mismatch[i] = False
            container_mismatch[i] = False
        if (compared[i] or authors_compared[i]) and not preprint_pub[i]:
            title_mismatch[i] = title_differs[i]
        if compared[i]:
            nodoi_strong = year_mismatch[i] or container_mismatch[i]
            nodoi_parsing = (int(author_mismatch[i]) + int(title_mismatch[i])) >= min_mismatches
            if nodoi_strong or nodoi_parsing:
                incoherent[i] = True
        other_year = year_mismatch[i]
        if authors_compared[i]:
            year_mismatch[i] = False
            container_mismatch[i] = False
        doi_suggested[i] = (
            (compared[i] or authors_compared[i])
            and not incoherent[i]
            and not (not compared[i] and other_year)
            and not preprint_pub[i]
        )
        if preprint_pub[i] and not incoherent[i]:
            published_doi[i] = doi_match[i]
        if not (tier[i] == "provided" or compared[i]) or preprint_pub[i]:
            note_record[i] = None

    # 12. Title search cascade (Crossref -> DataCite -> Semantic Scholar)
    n_words = [_count_words(t) for t in title_orig]
    unpublished = [
        bool(
            _UNPUBLISHED_RE.search(
                f"{texts[i] or ''} {container_orig[i] or ''} {bib_type_orig[i] or ''}"
            )
        )
        for i in range(n)
    ]
    searched = [
        i
        for i in range(n)
        if not unpublished[i]
        and (
            (
                tier[i] in ("crossref", "none")
                and (not cr_same_title[i] or misc_match[i] or book_search[i])
            )
            or tier[i] == "unresolved"
        )
        and not _blank(title_orig[i])
        and n_words[i] >= 3
        and looked_up[i]
    ]
    not_found = [False] * n
    search_failed = [False] * n
    skipped = [False] * n
    search_named = [False] * n
    record_source: list[str | None] = [
        (services[i] if services[i] is not None else "crossref")
        if tier[i] in ("provided", "crossref")
        else None
        for i in range(n)
    ]
    record_url: list[str | None] = [None] * n
    found_src: list[str | None] = [None] * n
    found_type: list[str | None] = [None] * n
    found_doi: list[str | None] = [None] * n
    found_url: list[str | None] = [None] * n
    found_title: list[str | None] = [None] * n
    found_why: list[str | None] = [None] * n

    if searched:
        q_ref = [str(title_orig[i]) for i in searched]
        q_unique = list(dict.fromkeys(q_ref))
        q_index = {t: idx for idx, t in enumerate(q_unique)}
        qi = [q_index[t] for t in q_ref]
        n_s = len(searched)
        s_text = [texts[i] for i in searched]
        s_cont = [container_orig[i] for i in searched]
        s_year = [_as_int(year_orig_raw[i]) for i in searched]
        s_auth = [authors_for_check[i] for i in searched]
        s_bibr = [bibr[i] for i in searched]
        s_type = [bib_type_orig[i] for i in searched]
        s_journal = [journal_cited[i] for i in searched]
        s_cited_book = [
            s_type[m] is not None and s_type[m] not in _ARTICLE_SET and s_type[m] != "preprint"
            for m in range(n_s)
        ]

        # Candidate list of dicts
        cand: list[dict[str, Any]] = []
        cr_err = [False] * len(q_unique)
        dc_err = [False] * len(q_unique)
        s2_err = [False] * len(q_unique)

        cr_df = crossref_query(
            q_unique,
            min_score=0,
            rows=5,
            select=["DOI", "title", "score", "author", "year", "type", "container-title"],
        )
        if "ref" not in cr_df.columns:
            cr_err = [True] * len(q_unique)
        else:
            cr_refs = cr_df["ref"].tolist()
            cr_dois = cr_df["DOI"].tolist() if "DOI" in cr_df.columns else [None] * len(cr_df)
            cr_titles = cr_df["title"].tolist() if "title" in cr_df.columns else [None] * len(cr_df)
            cr_years = cr_df["year"].tolist() if "year" in cr_df.columns else [None] * len(cr_df)
            cr_types = cr_df["type"].tolist() if "type" in cr_df.columns else [None] * len(cr_df)
            cr_conts = (
                cr_df["container-title"].tolist()
                if "container-title" in cr_df.columns
                else [None] * len(cr_df)
            )
            cr_auths = (
                cr_df["author"].tolist() if "author" in cr_df.columns else [None] * len(cr_df)
            )
            cr_errs = cr_df["error"].tolist() if "error" in cr_df.columns else [None] * len(cr_df)
            for row_i in range(len(cr_df)):
                q_id = q_index.get(str(cr_refs[row_i]))
                if q_id is None:
                    continue
                is_err = not _na(cr_errs[row_i])
                if is_err:
                    cr_err[q_id] = True
                elif not _blank(cr_titles[row_i]):
                    cand.append(
                        {
                            "query": q_id,
                            "doi": None if _na(cr_dois[row_i]) else str(cr_dois[row_i]),
                            "title": str(cr_titles[row_i]),
                            "year": _as_int(cr_years[row_i]),
                            "type": None if _na(cr_types[row_i]) else str(cr_types[row_i]),
                            "container": None if _na(cr_conts[row_i]) else str(cr_conts[row_i]),
                            "authors": _parse_match_authors(cr_auths[row_i]),
                            "source": "crossref",
                            "url": None,
                        }
                    )

        allow_dc = [False] * n_s
        allow_s2 = [False] * n_s
        ref_s2_skipped = [False] * n_s
        src_rank_map = {"crossref": 0, "datacite": 1, "semanticscholar": 2}

        def _select_per_ref() -> tuple[list[int | None], list[bool]]:
            best: list[int | None] = [None] * n_s
            book_matched = [False] * n_s
            if not cand:
                return best, book_matched
            by_q: dict[int, list[int]] = {}
            for ci, c_row in enumerate(cand):
                by_q.setdefault(c_row["query"], []).append(ci)
            pair_m: list[int] = []
            pair_c: list[int] = []
            for m in range(n_s):
                for ci in by_q.get(qi[m], ()):
                    src_c = cand[ci]["source"]
                    if (
                        src_c == "crossref"
                        or (src_c == "datacite" and allow_dc[m])
                        or (src_c == "semanticscholar" and allow_s2[m])
                    ):
                        pair_m.append(m)
                        pair_c.append(ci)
            if not pair_m:
                return best, book_matched
            ok_tc = _title_check(
                [q_ref[m] for m in pair_m],
                [cand[ci]["title"] for ci in pair_c],
                [s_text[m] for m in pair_m],
                title_similarity,
                [s_cont[m] for m in pair_m],
            )
            by_m: dict[int, list[tuple[int, bool]]] = {}
            for k_idx in range(len(pair_m)):
                if ok_tc.agrees[k_idx] or ok_tc.starts_same[k_idx]:
                    by_m.setdefault(pair_m[k_idx], []).append((pair_c[k_idx], ok_tc.same[k_idx]))

            for m, items in by_m.items():
                if len(items) == 1:
                    best[m] = items[0][0]
                else:
                    q_sq = _title_squash(q_ref[m])

                    def _rank_key(
                        item: tuple[int, bool],
                        _m: int = m,
                        _q_sq: str = q_sq,
                    ) -> tuple[Any, ...]:
                        ci = item[0]
                        c_row = cand[ci]
                        au = c_row["authors"]
                        au_listed = any(f is not None and f != "" for f in au.family)
                        if not _blank(s_auth[_m]) and au_listed:
                            an_one = _author_check_one(
                                au, s_auth[_m], s_bibr[_m], s_text[_m], q_ref[_m], max_authors
                            )
                            au_ok = _split_swap([an_one])[0][0] is None
                        else:
                            au_ok = False
                        rc_v = c_row["container"]
                        cont_ok = (
                            not _blank(s_cont[_m])
                            and not _blank(rc_v)
                            and (
                                _journal_coherent(str(s_cont[_m]), str(rc_v), s_text[_m])
                                or successions.succeeds(s_cont[_m], rc_v)
                            )
                        )
                        full_t = _title_squash(c_row["title"]) == _q_sq
                        pre = _is_preprint_rec(c_row["type"], c_row["doi"])
                        is_pub = c_row["type"] in _PUB_TYPES and not pre
                        other_yr = not (c_row["year"] is not None and c_row["year"] == s_year[_m])
                        sr = src_rank_map.get(c_row["source"], 3)
                        if s_journal[_m]:
                            return (
                                not au_ok,
                                not is_pub,
                                not cont_ok,
                                not full_t,
                                other_yr,
                                sr,
                                pre,
                            )
                        return (not au_ok, not cont_ok, not full_t, other_yr, sr, pre)

                    best[m] = min(items, key=_rank_key)[0]

                if s_cited_book[m] and not _blank(s_auth[m]):
                    for ci, is_same in items:
                        if not is_same:
                            continue
                        au = cand[ci]["authors"]
                        if not any(f is not None and f != "" for f in au.family):
                            continue
                        an_b = _author_check_one(
                            au, s_auth[m], s_bibr[m], s_text[m], q_ref[m], max_authors
                        )
                        if _split_swap([an_b])[0][0] is None:
                            book_matched[m] = True
                            break
            return best, book_matched

        def _need_fallback(best: list[int | None], book_matched: list[bool]) -> list[bool]:
            out: list[bool] = []
            for m in range(n_s):
                bi = best[m]
                if bi is None:
                    out.append(True)
                else:
                    is_pre = _is_preprint_rec(cand[bi]["type"], cand[bi]["doi"])
                    out.append(
                        (s_journal[m] and is_pre) or (s_cited_book[m] and not book_matched[m])
                    )
            return out

        sel_best, sel_book = _select_per_ref()
        need_dc = _need_fallback(sel_best, sel_book)
        allow_dc = list(need_dc)
        rest_dc = sorted({qi[m] for m in range(n_s) if need_dc[m]})
        if rest_dc:
            dc_df = datacite_query([q_unique[r] for r in rest_dc])
            for row_i in range(len(dc_df)):
                q_pos = int(dc_df["query"].iloc[row_i]) - 1
                orig_q = rest_dc[q_pos]
                if is_true(dc_df["error"].iloc[row_i]):
                    dc_err[orig_q] = True
                elif not _blank(dc_df["title"].iloc[row_i]):
                    cand.append(
                        {
                            "query": orig_q,
                            "doi": None
                            if _na(dc_df["doi"].iloc[row_i])
                            else str(dc_df["doi"].iloc[row_i]),
                            "title": str(dc_df["title"].iloc[row_i]),
                            "year": _as_int(dc_df["year"].iloc[row_i]),
                            "type": None
                            if _na(dc_df["type"].iloc[row_i])
                            else str(dc_df["type"].iloc[row_i]),
                            "container": None,
                            "authors": _split_semicolon_names(
                                None
                                if _na(dc_df["authors"].iloc[row_i])
                                else str(dc_df["authors"].iloc[row_i])
                            ),
                            "source": "datacite",
                            "url": None,
                        }
                    )
            sel_best, sel_book = _select_per_ref()

        need_s2 = _need_fallback(sel_best, sel_book)
        rest_s2 = sorted({qi[m] for m in range(n_s) if need_s2[m]})
        if rest_s2 and not semantic_scholar:
            ref_s2_skipped = list(need_s2)
            rest_s2 = []
        else:
            allow_s2 = list(need_s2)
        if rest_s2:
            s2_df = semanticscholar_query([q_unique[r] for r in rest_s2])
            for row_i in range(len(s2_df)):
                q_pos = int(s2_df["query"].iloc[row_i]) - 1
                orig_q = rest_s2[q_pos]
                if is_true(s2_df["error"].iloc[row_i]):
                    s2_err[orig_q] = True
                elif not _blank(s2_df["title"].iloc[row_i]):
                    cand.append(
                        {
                            "query": orig_q,
                            "doi": None
                            if _na(s2_df["doi"].iloc[row_i])
                            else str(s2_df["doi"].iloc[row_i]),
                            "title": str(s2_df["title"].iloc[row_i]),
                            "year": _as_int(s2_df["year"].iloc[row_i]),
                            "type": None
                            if _na(s2_df["type"].iloc[row_i])
                            else str(s2_df["type"].iloc[row_i]),
                            "container": None
                            if _na(s2_df["venue"].iloc[row_i])
                            else str(s2_df["venue"].iloc[row_i]),
                            "authors": _split_semicolon_names(
                                None
                                if _na(s2_df["authors"].iloc[row_i])
                                else str(s2_df["authors"].iloc[row_i])
                            ),
                            "source": "semanticscholar",
                            "url": None
                            if _na(s2_df["url"].iloc[row_i])
                            else str(s2_df["url"].iloc[row_i]),
                        }
                    )
            sel_best, sel_book = _select_per_ref()

        # Build per-reference winning records
        recs: list[dict[str, Any]] = []
        for m in range(n_s):
            bi = sel_best[m]
            if bi is not None:
                c_row = cand[bi]
                recs.append(dict(c_row))
            else:
                recs.append(
                    {
                        "source": None,
                        "doi": None,
                        "title": None,
                        "year": None,
                        "type": None,
                        "container": None,
                        "url": None,
                        "authors": _AuthorNames([], []),
                    }
                )

        # Book author refinement
        for m in range(n_s):
            if not s_cited_book[m] or recs[m]["source"] is None or not cand:
                continue
            cur_au = recs[m]["authors"]
            cur_has_au = any(f is not None and f != "" for f in cur_au.family)
            cur_note = _split_swap(
                [_author_check_one(cur_au, s_auth[m], s_bibr[m], s_text[m], q_ref[m], max_authors)]
            )[0][0]
            if cur_has_au and not _blank(s_auth[m]) and cur_note is None:
                continue
            cm_idxs = [
                ci
                for ci, c_row in enumerate(cand)
                if c_row["query"] == qi[m]
                and (
                    c_row["source"] == "crossref"
                    or (c_row["source"] == "datacite" and allow_dc[m])
                    or (c_row["source"] == "semanticscholar" and allow_s2[m])
                )
            ]
            if not cm_idxs:
                continue
            tc_cm = _title_check(
                [q_ref[m]] * len(cm_idxs),
                [cand[ci]["title"] for ci in cm_idxs],
                [s_text[m]] * len(cm_idxs),
                title_similarity,
                [s_cont[m]] * len(cm_idxs),
            )
            cm_idxs = [ci for ci, sm in zip(cm_idxs, tc_cm.same, strict=True) if sm]
            if not cm_idxs:
                continue
            pick_with_au: list[int] = []
            pick_no_au: list[int] = []
            for ci in cm_idxs:
                au = cand[ci]["authors"]
                has_a = any(f is not None and f != "" for f in au.family)
                if has_a:
                    if not _blank(s_auth[m]):
                        nt = _split_swap(
                            [
                                _author_check_one(
                                    au, s_auth[m], s_bibr[m], s_text[m], q_ref[m], max_authors
                                )
                            ]
                        )[0][0]
                        if nt is None:
                            pick_with_au.append(ci)
                else:
                    pick_no_au.append(ci)
            pick_m = pick_with_au if pick_with_au else (pick_no_au if cur_has_au else [])
            if not pick_m:
                continue
            pick_m.sort(key=lambda ci: cand[ci]["year"] != s_year[m])
            recs[m] = dict(cand[pick_m[0]])

        # Populate not_found, search_failed, skipped, pre_unsure, found
        for m in range(n_s):
            idx_i = searched[m]
            r = recs[m]
            has_win = r["source"] is not None
            any_err = (
                cr_err[qi[m]]
                or (allow_dc[m] and dc_err[qi[m]])
                or (allow_s2[m] and s2_err[qi[m]])
                or ref_s2_skipped[m]
            )
            if not has_win and not any_err:
                not_found[idx_i] = True
            if not has_win and any_err:
                search_failed[idx_i] = True
            if not has_win and ref_s2_skipped[m]:
                skipped[idx_i] = True
            r["i"] = idx_i
            r["m"] = m
            r["pre_unsure"] = (
                s_journal[m]
                and has_win
                and _is_preprint_rec(r["type"], r["doi"])
                and (
                    (allow_dc[m] and dc_err[qi[m]])
                    or (allow_s2[m] and s2_err[qi[m]])
                    or ref_s2_skipped[m]
                )
            )
            found_src[idx_i] = r["source"]
            found_type[idx_i] = r["type"]
            found_doi[idx_i] = r["doi"]
            found_url[idx_i] = r["url"]
            found_title[idx_i] = r["title"]

        # Unresolved DOI handling (recover PDF line-break hyphen or show found record)
        rec_hyphen: list[dict[str, Any]] = []
        non_unres_recs: list[dict[str, Any]] = []
        for m in range(n_s):
            idx_i = searched[m]
            r = recs[m]
            if tier[idx_i] != "unresolved":
                non_unres_recs.append(r)
                continue
            search_failed[idx_i] = False
            if not_found[idx_i]:
                incoherent[idx_i] = False
            if r["source"] is None:
                continue
            d_o = _norm_doi(doi_orig[idx_i])
            d_r = _norm_doi(r["doi"])
            is_lb_hyphen = (
                d_o is not None
                and d_r is not None
                and d_r != ""
                and len(d_o) > len(d_r)
                and d_o.replace("-", "") == d_r.replace("-", "")
            )
            if is_lb_hyphen:
                doi_orig[idx_i] = r["doi"]
                tier[idx_i] = "provided"
                no_match[idx_i] = False
                doi_mismatch[idx_i] = False
                incoherent[idx_i] = False
                record_source[idx_i] = r["source"]
                doi_match[idx_i] = r["doi"]
                record_url[idx_i] = r["url"]
                title_match[idx_i] = r["title"]
                year_match_raw[idx_i] = r["year"]
                container_match[idx_i] = r["container"]
                rec_hyphen.append(r)
            else:
                doi_mismatch[idx_i] = True
                record_source[idx_i] = r["source"]
                doi_match[idx_i] = r["doi"]
                record_url[idx_i] = r["url"]
                title_match[idx_i] = r["title"]
                year_match_raw[idx_i] = r["year"]
                container_match[idx_i] = r["container"]

        # Compare recovered line-break-hyphen DOIs on all other fields
        if rec_hyphen:
            ih = [r["i"] for r in rec_hyphen]
            an_h_notes, _ = _split_swap(
                [
                    _author_check_one(
                        r["authors"],
                        authors_for_check[r["i"]],
                        bibr[r["i"]],
                        texts[r["i"]],
                        title_orig[r["i"]],
                        max_authors,
                    )
                    for r in rec_hyphen
                ]
            )
            amis_h = [x is not None for x in an_h_notes]
            tc_h = _title_check(
                [title_orig[i] for i in ih],
                [r["title"] for r in rec_hyphen],
                [texts[i] for i in ih],
                title_similarity,
                [container_orig[i] for i in ih],
            )
            tmis_h = [not ex for ex in tc_h.exact]
            ymis_h: list[bool] = []
            for r in rec_hyphen:
                idx_h = r["i"]
                yn = year_num[idx_h]
                ry = r["year"]
                in_press_h = (paper_ids[idx_h], bib_ids[idx_h]) in in_press_keys
                ymis_h.append(
                    (not in_press_h)
                    and yn is not None
                    and ry is not None
                    and abs(yn - ry) > year_tolerance
                )
            ychk_h = [
                k for k, ym in enumerate(ymis_h) if ym and rec_hyphen[k]["source"] == "crossref"
            ]
            if ychk_h:
                srcs_h, _ = _year_source(
                    [rec_hyphen[k]["doi"] for k in ychk_h],
                    [_as_int(year_orig_raw[ih[k]]) for k in ychk_h],
                    [rec_hyphen[k]["year"] for k in ychk_h],
                    year_tolerance,
                )
                for k, src_v in zip(ychk_h, srcs_h, strict=True):
                    if src_v is not None:
                        ymis_h[k] = False
            for k, r in enumerate(rec_hyphen):
                idx_i = r["i"]
                check_c = (
                    (
                        r["type"] == "journal-article"
                        or (r["source"] == "semanticscholar" and r["type"] != "Preprint")
                    )
                    and not article_number[idx_i]
                    and not cited_preprint[idx_i]
                )
                cmis_k = (
                    check_c
                    and not _blank(container_orig[idx_i])
                    and not _blank(r["container"])
                    and not _journal_coherent(
                        str(container_orig[idx_i]), str(r["container"]), texts[idx_i]
                    )
                    and not _publisher_code_match(container_orig[idx_i], r["container"], r["doi"])
                    and not successions.succeeds(container_orig[idx_i], r["container"])
                    and not _title_spill_in_container(
                        container_orig[idx_i],
                        r["container"],
                        title_orig[idx_i],
                        r["title"],
                        texts[idx_i],
                        successions,
                    )
                )
                if amis_h[k] or tmis_h[k] or ymis_h[k] or cmis_k:
                    author_note[idx_i] = an_h_notes[k]
                    author_mismatch[idx_i] = amis_h[k]
                    title_mismatch[idx_i] = tmis_h[k]
                    year_mismatch[idx_i] = ymis_h[k]
                    container_mismatch[idx_i] = cmis_k
                    incoherent[idx_i] = True

        # Article comparison on title-search hits (no-DOI refs)
        any_rec = [r for r in non_unres_recs if r["source"] is not None]
        art_recs: list[dict[str, Any]] = []
        if any_rec:
            tc_any = _title_check(
                [title_orig[r["i"]] for r in any_rec],
                [r["title"] for r in any_rec],
                [texts[r["i"]] for r in any_rec],
                title_similarity,
                [container_orig[r["i"]] for r in any_rec],
            )
            for k, r in enumerate(any_rec):
                idx_i = r["i"]
                a_nt = _norm_title(title_orig[idx_i]) or ""
                b_nt = _norm_title(r["title"]) or ""
                sim = 1.0 - _adist(a_nt, b_nt) / max(len(a_nt), len(b_nt), 1)
                is_near = sim >= 0.9 or tc_any.same[k]
                ct = bib_type_orig[idx_i]
                if (
                    r["type"] in _RECORD_ARTICLE_TYPES
                    and is_near
                    and (ct is None or ct in _ARTICLE_SET)
                ):
                    art_recs.append(r)

        if art_recs:
            ar_i = [r["i"] for r in art_recs]
            ar_notes, ar_swaps = _split_swap(
                [
                    _author_check_one(
                        r["authors"],
                        authors_for_check[r["i"]],
                        bibr[r["i"]],
                        texts[r["i"]],
                        title_orig[r["i"]],
                        max_authors,
                    )
                    for r in art_recs
                ]
            )
            tc_ar = _title_check(
                [title_orig[i] for i in ar_i],
                [r["title"] for r in art_recs],
                [texts[i] for i in ar_i],
                title_similarity,
                [container_orig[i] for i in ar_i],
            )
            amis_ar: list[bool] = []
            tmis_ar: list[bool] = []
            ymis_ar: list[bool] = []
            rec_pre_ar: list[bool] = []
            pub_of_pre_ar: list[bool] = []
            for k, r in enumerate(art_recs):
                idx_i = r["i"]
                rp = _is_preprint_rec(r["type"], r["doi"])
                rec_pre_ar.append(rp)
                tm_raw = (not tc_ar.exact[k]) and (cited_preprint[idx_i] == rp)
                parsing = (int(ar_notes[k] is not None) + int(tm_raw)) >= min_mismatches
                amis_ar.append(ar_notes[k] is not None and parsing)
                tmis_ar.append(tm_raw and parsing)
                pop = (not cited_preprint[idx_i]) and rp
                pub_of_pre_ar.append(pop)
                yn = year_num[idx_i]
                ry = r["year"]
                in_press_i = (paper_ids[idx_i], bib_ids[idx_i]) in in_press_keys
                if (not in_press_i) and yn is not None and ry is not None:
                    ydiff = abs(yn - ry)
                    later_diff = yn - ry
                    early = pop or r["source"] == "semanticscholar"
                    ymis_k = (
                        ydiff > year_tolerance
                        and not (cited_preprint[idx_i] and not rp)
                        and not (early and 0 < later_diff <= year_tolerance + 1)
                        and not (bool(_TITLE_PAGES_RE.search(r["title"] or "")) and later_diff < 0)
                    )
                else:
                    ymis_k = False
                ymis_ar.append(ymis_k)

            ychk_ar = [
                k for k, ym in enumerate(ymis_ar) if ym and art_recs[k]["source"] == "crossref"
            ]
            if ychk_ar:
                srcs_ar, yrs_ar = _year_source(
                    [art_recs[k]["doi"] for k in ychk_ar],
                    [_as_int(year_orig_raw[ar_i[k]]) for k in ychk_ar],
                    [art_recs[k]["year"] for k in ychk_ar],
                    year_tolerance,
                )
                for k, src_v, yr_v in zip(ychk_ar, srcs_ar, yrs_ar, strict=True):
                    if src_v is not None:
                        ymis_ar[k] = False
                        if src_v != "published":
                            idx_i = ar_i[k]
                            year_note[idx_i] = _year_note_text(src_v, yr_v, art_recs[k]["year"])
                            note_record[idx_i] = art_recs[k]["doi"]

            for k, r in enumerate(art_recs):
                idx_i = r["i"]
                check_c = (
                    (
                        r["type"] == "journal-article"
                        or (r["source"] == "semanticscholar" and r["type"] != "Preprint")
                    )
                    and not article_number[idx_i]
                    and not cited_preprint[idx_i]
                )
                cmis_k = (
                    check_c
                    and not _blank(container_orig[idx_i])
                    and not _blank(r["container"])
                    and not _journal_coherent(
                        str(container_orig[idx_i]), str(r["container"]), texts[idx_i]
                    )
                    and not _publisher_code_match(container_orig[idx_i], r["container"], r["doi"])
                    and not successions.succeeds(container_orig[idx_i], r["container"])
                    and not _title_spill_in_container(
                        container_orig[idx_i],
                        r["container"],
                        title_orig[idx_i],
                        r["title"],
                        texts[idx_i],
                        successions,
                    )
                )
                pmis_k = pub_of_pre_ar[k] and journal_cited[idx_i] and not r["pre_unsure"]
                has_au_info = (not _blank(authors_for_check[idx_i])) and any(
                    f is not None and f != "" for f in r["authors"].family
                )
                has_yr_info = year_num[idx_i] is not None and r["year"] is not None
                has_ct_info = (not _blank(container_orig[idx_i])) and (not _blank(r["container"]))
                zero_corrob = (
                    (not pmis_k)
                    and has_au_info
                    and amis_ar[k]
                    and has_yr_info
                    and ymis_ar[k]
                    and (not has_ct_info or cmis_k)
                )
                flag_k = (
                    amis_ar[k] or tmis_ar[k] or ymis_ar[k] or cmis_k or pmis_k
                ) and not zero_corrob
                if ar_swaps[k] is not None:
                    name_note[idx_i] = ar_swaps[k]
                    search_named[idx_i] = True
                    if note_record[idx_i] is None:
                        note_record[idx_i] = r["doi"]
                    record_url[idx_i] = r["url"]
                if (
                    not flag_k
                    and cited_preprint[idx_i]
                    and not rec_pre_ar[k]
                    and r["doi"] is not None
                ):
                    published_doi[idx_i] = r["doi"]
                if flag_k:
                    tier[idx_i] = "search"
                    no_match[idx_i] = False
                    record_source[idx_i] = r["source"]
                    doi_match[idx_i] = r["doi"]
                    record_url[idx_i] = r["url"]
                    title_match[idx_i] = r["title"]
                    year_match_raw[idx_i] = r["year"]
                    container_match[idx_i] = r["container"]
                    author_note[idx_i] = ar_notes[k]
                    author_mismatch[idx_i] = amis_ar[k]
                    title_mismatch[idx_i] = tmis_ar[k]
                    year_mismatch[idx_i] = ymis_ar[k]
                    container_mismatch[idx_i] = cmis_k or pmis_k
                    preprint_only[idx_i] = pmis_k
                    doi_mismatch[idx_i] = False
                    incoherent[idx_i] = True

        # DOI suggestion from title search for non-flagged, non-published_doi hits
        s_recs = [r for r in any_rec if not incoherent[r["i"]] and published_doi[r["i"]] is None]
        if s_recs:
            sugg_cands = [c for c in cand if not _blank(c["doi"]) and c["year"] is not None]
            pick: list[int | None] = []
            for r in s_recs:
                idx_i = r["i"]
                m_pos = r["m"]
                y_orig_i = _as_int(year_orig_raw[idx_i])
                if y_orig_i is None:
                    pick.append(None)
                    continue
                m_cands = [
                    ci
                    for ci, c_row in enumerate(sugg_cands)
                    if c_row["query"] == qi[m_pos]
                    and c_row["year"] == y_orig_i
                    and (
                        c_row["source"] == "crossref"
                        or (c_row["source"] == "datacite" and allow_dc[m_pos])
                        or (c_row["source"] == "semanticscholar" and allow_s2[m_pos])
                    )
                ]
                if not m_cands:
                    pick.append(None)
                    continue
                tc_m = _title_check(
                    [title_orig[idx_i]] * len(m_cands),
                    [sugg_cands[ci]["title"] for ci in m_cands],
                    [texts[idx_i]] * len(m_cands),
                    title_similarity,
                    [container_orig[idx_i]] * len(m_cands),
                )
                m_cands = [ci for ci, sm in zip(m_cands, tc_m.same, strict=True) if sm]
                seen_d: set[str] = set()
                uniq_c: list[int] = []
                for ci in m_cands:
                    dk = (_doi_clean_one(sugg_cands[ci]["doi"]) or "").lower()
                    if dk not in seen_d:
                        seen_d.add(dk)
                        uniq_c.append(ci)
                if len(uniq_c) == 1:
                    pick.append(uniq_c[0])
                elif len(uniq_c) > 1:
                    pick.append(-len(uniq_c))
                else:
                    pick.append(None)

            c1_list: list[dict[str, Any] | None] = [
                sugg_cands[p] if (p is not None and p >= 0) else None for p in pick
            ]
            s_is_book_list = [s_cited_book[r["m"]] for r in s_recs]
            one_list: list[bool] = []
            has_authors_list: list[bool] = []
            note_s_list: list[str | None] = []
            pre_list: list[bool] = []
            for j, r in enumerate(s_recs):
                idx_i = r["i"]
                c1 = c1_list[j]
                if c1 is None:
                    one_list.append(False)
                    has_authors_list.append(False)
                    note_s_list.append(None)
                    pre_list.append(False)
                    continue
                c1_doi_l = (_doi_clean_one(c1["doi"]) or "").lower()
                s_doi_l = (_doi_clean_one(r["doi"]) or "").lower()
                is_one = bool(c1_doi_l) and c1_doi_l == s_doi_l
                one_list.append(is_one)
                has_a = (
                    any(f is not None for f in c1["authors"].family) or s_is_book_list[j]
                ) and not _blank(authors_for_check[idx_i])
                has_authors_list.append(has_a)
                an_j = _author_check_one(
                    c1["authors"],
                    authors_for_check[idx_i],
                    bibr[idx_i],
                    texts[idx_i],
                    title_orig[idx_i],
                    max_authors,
                )
                note_s_list.append(_split_swap([an_j])[0][0])
                pre_list.append(
                    is_one and _is_preprint_rec(c1["type"], c1["doi"]) and journal_cited[idx_i]
                )

            # Book review guard: a book citation whose match is a journal article not named in text
            review_list = [False] * len(s_recs)
            chk_j = [
                j
                for j in range(len(s_recs))
                if one_list[j]
                and has_authors_list[j]
                and note_s_list[j] is None
                and not pre_list[j]
                and s_is_book_list[j]
                and c1_list[j] is not None
                and not _blank(c1_list[j]["doi"])  # type: ignore[index]
            ]
            if chk_j:
                typ_c = [c1_list[j]["type"] for j in chk_j]  # type: ignore[index]
                jn_c = [c1_list[j]["container"] for j in chk_j]  # type: ignore[index]
                ask_idx = [k for k, j in enumerate(chk_j) if c1_list[j]["source"] != "crossref"]  # type: ignore[index]
                if ask_idx:
                    try:
                        cr_rec = crossref_doi(
                            [c1_list[chk_j[k]]["doi"] for k in ask_idx],  # type: ignore[index]
                            select=["DOI", "type", "container-title"],
                        )
                    except Exception:
                        cr_rec = None
                    if cr_rec is not None and len(cr_rec) == len(ask_idx):
                        for row_k, k in enumerate(ask_idx):
                            if "type" in cr_rec.columns and not _na(cr_rec["type"].iloc[row_k]):
                                typ_c[k] = str(cr_rec["type"].iloc[row_k])
                            if "container-title" in cr_rec.columns and not _na(
                                cr_rec["container-title"].iloc[row_k]
                            ):
                                jn_c[k] = str(cr_rec["container-title"].iloc[row_k])
                for k, j in enumerate(chk_j):
                    idx_i = s_recs[j]["i"]
                    c1 = c1_list[j]
                    assert c1 is not None
                    jn_v = jn_c[k]
                    named_in_text = False
                    if not _blank(jn_v) and texts[idx_i] is not None:
                        tb = _journal_tokens(jn_v)
                        tt_tok = _journal_tokens(_ASCII_HYPHEN_BREAK_RE.sub("", texts[idx_i] or ""))
                        tt_f = list(tt_tok.folded)
                        tt_r = list(tt_tok.raw)
                        for cand_t in (c1["title"], title_orig[idx_i]):
                            if _na(cand_t):
                                continue
                            ti = _journal_tokens(_ASCII_HYPHEN_BREAK_RE.sub("", str(cand_t))).folded
                            if not ti or len(tt_f) < len(ti):
                                continue
                            pos_list = [
                                p
                                for p in range(len(tt_f) - len(ti) + 1)
                                if tuple(tt_f[p : p + len(ti)]) == ti
                            ]
                            if pos_list:
                                p0 = pos_list[0]
                                for mask_i in range(p0, p0 + len(ti)):
                                    tt_f[mask_i] = "\x01"
                                    tt_r[mask_i] = "\x01"
                                break
                        tt_masked = _JournalTokens(tuple(tt_f), tuple(tt_r))
                        if len(tb.folded) > 0 and len(tt_masked.folded) >= len(tb.folded):
                            named_in_text = any(
                                _tokens_at(tb, tt_masked, p)
                                for p in range(len(tt_masked.folded) - len(tb.folded) + 1)
                            )
                    server = not _blank(jn_v) and bool(_PREPRINT_WORDS_RE.search(str(jn_v)))
                    review_list[j] = (
                        typ_c[k] in ("journal-article", "JournalArticle")
                        and not named_in_text
                        and not server
                    )
                    if _blank(c1["container"]) and jn_v is not None:
                        c1["container"] = jn_v

            tc_s_same = _title_check(
                [title_orig[r["i"]] for r in s_recs],
                [r["title"] for r in s_recs],
                [texts[r["i"]] for r in s_recs],
                title_similarity,
                [container_orig[r["i"]] for r in s_recs],
            ).same
            for j, r in enumerate(s_recs):
                idx_i = r["i"]
                c1 = c1_list[j]
                ok_sugg = (
                    one_list[j]
                    and has_authors_list[j]
                    and note_s_list[j] is None
                    and not pre_list[j]
                    and not review_list[j]
                )
                where = _source_name(
                    c1["source"] if (one_list[j] and c1 is not None) else r["source"]
                )
                p_val = pick[j]
                if ok_sugg and c1 is not None:
                    found_why[idx_i] = None
                    doi_suggested[idx_i] = True
                    record_source[idx_i] = c1["source"]
                    doi_match[idx_i] = c1["doi"]
                    record_url[idx_i] = c1["url"]
                    title_match[idx_i] = c1["title"]
                    year_match_raw[idx_i] = c1["year"]
                    container_match[idx_i] = c1["container"]
                    found_src[idx_i] = c1["source"]
                    found_type[idx_i] = c1["type"]
                    found_doi[idx_i] = c1["doi"]
                    found_url[idx_i] = c1["url"]
                    found_title[idx_i] = c1["title"]
                elif p_val is not None and p_val < 0:
                    found_why[idx_i] = (
                        f"The searches found {-p_val:d} records with this title and year "
                        "(such as a book and a review of it), so it is not clear which is the cited work."
                    )
                elif pre_list[j]:
                    found_why[idx_i] = (
                        f"Cited in a journal; the closest record in {where} is a preprint."
                    )
                elif review_list[j]:
                    c_cont = (
                        c1["container"]
                        if (c1 is not None and not _blank(c1["container"]))
                        else "a journal"
                    )
                    found_why[idx_i] = (
                        f"Cited as a book; the closest record in {where} is an article in {c_cont}, "
                        "which the reference does not name: it may be a review of the book."
                    )
                elif one_list[j] and not has_authors_list[j]:
                    found_why[idx_i] = (
                        f"The closest record in {where} may be the cited work, but it or the "
                        "reference lists no authors to confirm it."
                    )
                elif one_list[j]:
                    found_why[idx_i] = f"The closest record in {where} has other authors."
                elif _blank(r["doi"]):
                    found_why[idx_i] = f"The closest record in {where} has no DOI."
                elif not tc_s_same[j]:
                    found_why[idx_i] = (
                        f"The closest record in {where} has a slightly different title."
                    )
                elif r["year"] is not None and not _na(year_orig_raw[idx_i]):
                    found_why[idx_i] = (
                        f"The closest record in {where} has another year ({r['year']}): "
                        "it may be another edition or version."
                    )
                else:
                    found_why[idx_i] = (
                        f"The closest record in {where} may be the cited work, but it or the "
                        "reference gives no year to confirm it."
                    )

    # 13. Final field-mismatch & note masking
    checked_tiers = frozenset({"provided", "crossref", "search"})
    for i in range(n):
        active = incoherent[i] and tier[i] in checked_tiers
        doi_mismatch[i] = doi_mismatch[i] and active
        year_mismatch[i] = year_mismatch[i] and active
        container_mismatch[i] = container_mismatch[i] and active
        title_mismatch[i] = title_mismatch[i] and active
        author_mismatch[i] = author_mismatch[i] and active
        if not author_mismatch[i]:
            author_note[i] = None
        if note_record[i] is None:
            year_note[i] = None
        if not (tier[i] == "provided" or compared[i] or authors_compared[i] or search_named[i]):
            name_note[i] = None

    # Assemble final `table` with exact R column order
    table["doi.orig"] = pd.array(doi_orig, dtype="string")
    table["doi.match"] = pd.array(doi_match, dtype="string")
    table["title.match"] = pd.array(title_match, dtype="string")
    table["container.match"] = pd.array(container_match, dtype="string")
    table["bib_type.match"] = pd.array(bib_type_match, dtype="string")
    table["score"] = pd.array(
        [float("nan") if s is None else float(s) for s in scores], dtype="float64"
    )
    table["service"] = pd.array(services, dtype="string")
    if "text" in table.columns:
        table["text"] = pd.array(texts, dtype="string")
    else:
        table["text"] = pd.array(texts, dtype="string")
    # Update year.match if modified (preserve numeric dtype)
    if all(_na(v) or isinstance(v, int | np.integer) for v in year_match_raw):
        table["year.match"] = pd.array(
            [None if _na(v) else int(v) for v in year_match_raw], dtype="Int64"
        )
    else:
        table["year.match"] = pd.Series(year_match_raw, index=table.index)
    # Update authors.match (object column)
    arr_am = np.empty(n, dtype=object)
    for i, v in enumerate(authors_match):
        arr_am[i] = v
    table["authors.match"] = pd.Series(arr_am, dtype=object).array

    table["doi_exists"] = pd.array(doi_exists, dtype="boolean")
    table["doi_ra"] = pd.array(doi_ra_col, dtype="string")
    table["read_problem"] = pd.array(read_problem, dtype="string")
    table["doi_alias"] = pd.array(doi_alias, dtype="boolean")
    table["doi_mismatch"] = pd.array(doi_mismatch, dtype="boolean")
    table["year_mismatch"] = pd.array(year_mismatch, dtype="boolean")
    table["container_mismatch"] = pd.array(container_mismatch, dtype="boolean")
    table["title_mismatch"] = pd.array(title_mismatch, dtype="boolean")
    table["title_starts_same"] = pd.array(title_starts_same, dtype="boolean")
    table["title_agrees"] = pd.array(title_agrees, dtype="boolean")
    table["year_note"] = pd.array(year_note, dtype="string")
    table["published_doi"] = pd.array(published_doi, dtype="string")
    table["preprint_only"] = pd.array(preprint_only, dtype="boolean")
    table["author_note"] = pd.array(author_note, dtype="string")
    table["name_note"] = pd.array(name_note, dtype="string")
    table["author_mismatch"] = pd.array(author_mismatch, dtype="boolean")
    table["tier"] = pd.array(tier, dtype="string")
    table["no_match"] = pd.array(no_match, dtype="boolean")
    table["record_note"] = pd.array(record_note, dtype="string")
    table["incoherent"] = pd.array(incoherent, dtype="boolean")
    table["no_doi"] = pd.array(no_doi, dtype="boolean")
    table["doi_suggested"] = pd.array(doi_suggested, dtype="boolean")
    table["not_found"] = pd.array(not_found, dtype="boolean")
    table["search_failed"] = pd.array(search_failed, dtype="boolean")
    table["record_source"] = pd.array(record_source, dtype="string")
    table["record_url"] = pd.array(record_url, dtype="string")

    # 14. summary_table
    sum_order: list[str | None] = []
    sum_groups: dict[str | None, list[int]] = {}
    for i, pid in enumerate(paper_ids):
        if pid not in sum_groups:
            sum_order.append(pid)
            sum_groups[pid] = []
        sum_groups[pid].append(i)

    summary_table = pd.DataFrame(
        {
            "paper_id": pd.array(sum_order, dtype="string"),
            "refs_checked": pd.array(
                [
                    sum(1 for i in sum_groups[p] if tier[i] in ("provided", "unresolved"))
                    for p in sum_order
                ],
                dtype="Int64",
            ),
            "incoherent": pd.array(
                [sum(1 for i in sum_groups[p] if incoherent[i]) for p in sum_order],
                dtype="Int64",
            ),
            "no_doi": pd.array(
                [sum(1 for i in sum_groups[p] if no_doi[i]) for p in sum_order],
                dtype="Int64",
            ),
            "doi_suggested": pd.array(
                [sum(1 for i in sum_groups[p] if doi_suggested[i]) for p in sum_order],
                dtype="Int64",
            ),
            "not_found": pd.array(
                [sum(1 for i in sum_groups[p] if not_found[i]) for p in sum_order],
                dtype="Int64",
            ),
            "unreadable": pd.array(
                [sum(1 for i in sum_groups[p] if tier[i] == "unreadable") for p in sum_order],
                dtype="Int64",
            ),
        }
    )

    # 15. summary_text
    n_checked = int(summary_table["refs_checked"].sum())
    n_inc = sum(1 for i in range(n) if incoherent[i] and tier[i] not in ("crossref", "search"))
    n_inc_nodoi = sum(1 for i in range(n) if incoherent[i] and tier[i] in ("crossref", "search"))
    n_nodoi = int(summary_table["no_doi"].sum())
    n_suggest = int(summary_table["doi_suggested"].sum())
    n_unread = int(summary_table["unreadable"].sum())
    n_unlooked = sum(1 for i in range(n) if tier[i] == "not_checked")
    n_reg = sum(1 for i in range(n) if tier[i] == "registered")
    n_unconf = sum(1 for i in range(n) if tier[i] == "unconfirmed")
    n_nf = sum(1 for i in range(n) if not_found[i])
    n_skip = sum(1 for i in range(n) if skipped[i] and search_failed[i])
    n_sfail = sum(1 for i in range(n) if search_failed[i]) - n_skip
    n_pub = sum(1 for i in range(n) if published_doi[i] is not None)
    n_ynote = sum(1 for i in range(n) if year_note[i] is not None)
    n_nnote = sum(1 for i in range(n) if name_note[i] is not None)
    n_refs = n
    n_diff = n_inc + n_inc_nodoi
    n_doi = n_checked + n_reg + n_unconf + n_unlooked
    any_looked_up = any(looked_up)

    st_parts: list[str] = []
    if not any_looked_up:
        st_parts.append(
            "The references were not looked up at Crossref, so their accuracy was not checked."
        )
    else:
        if n_diff > 0:
            diff_str = (
                f"{n_diff:d} differ{'s' if n_diff == 1 else ''} from "
                f"{'its' if n_diff == 1 else 'their'} record "
                f"(possible citation error{'' if n_diff == 1 else 's'})"
            )
        else:
            diff_str = "none differs from its record"
        nf_str = (
            f" and {n_nf:d} {'was' if n_nf == 1 else 'were'} not found in Crossref, DataCite "
            f"or Semantic Scholar (check that {'it exists' if n_nf == 1 else 'they exist'})"
            if n_nf > 0
            else ""
        )
        st_parts.append(f"Of {n_refs:d} reference{plural(n_refs)}, {diff_str}{nf_str}.")

    nodoi_clause = ""
    if n_nodoi > 0:
        sugg_clause = (
            f"; the report suggests a DOI for {n_suggest:d} of these" if n_suggest > 0 else ""
        )
        nodoi_clause = f" and {n_nodoi:d} {'does' if n_nodoi == 1 else 'do'} not{sugg_clause}"
    st_parts.append(f" {n_doi:d} include{'s' if n_doi == 1 else ''} a DOI{nodoi_clause}.")

    if n_sfail > 0:
        st_parts.append(
            f" The title search failed for {n_sfail:d} reference{plural(n_sfail)}, so "
            f"{'it was' if n_sfail == 1 else 'they were'} not checked; run the check again later."
        )
    if n_skip > 0:
        st_parts.append(
            f" {n_skip:d} reference{plural(n_skip)} not found in Crossref or DataCite "
            f"{'was' if n_skip == 1 else 'were'} not checked, because Semantic Scholar was not searched."
        )
    if n_pub > 0:
        st_parts.append(
            f" {n_pub:d} cited preprint{plural(n_pub)} {'has' if n_pub == 1 else 'have'} a published version."
        )
    if n_ynote > 0:
        st_parts.append(
            f" {n_ynote:d} cited year{plural(n_ynote)} {'is' if n_ynote == 1 else 'are'} near the "
            "year of the DOI's creation or the work's acceptance, not its publication."
        )
    if n_nnote > 0:
        st_parts.append(
            f" In {n_nnote:d} reference{plural(n_nnote)}, an author's given and family names are "
            "swapped, in the reference or in the record."
        )
    if n_unread > 0:
        st_parts.append(
            f" {n_unread:d} entr{'y' if n_unread == 1 else 'ies'} could not be read reliably from "
            f"the PDF and {'is' if n_unread == 1 else 'are'} listed in the report."
        )
    if n_reg > 0:
        st_parts.append(
            f" {n_reg:d} cited DOI{plural(n_reg)} {'is' if n_reg == 1 else 'are'} registered, but "
            f"no record was retrieved for {'it' if n_reg == 1 else 'them'}, so "
            f"{'the reference was' if n_reg == 1 else 'the references were'} not checked."
        )
    if n_unconf > 0:
        st_parts.append(
            f" {n_unconf:d} cited DOI{plural(n_unconf)} had no record, and doi.org did not say "
            f"whether {'it exists' if n_unconf == 1 else 'they exist'}, so "
            f"{'the reference was' if n_unconf == 1 else 'the references were'} not checked."
        )
    if n_unlooked > 0 and any_looked_up:
        st_parts.append(
            f" {n_unlooked:d} reference{plural(n_unlooked)} with a DOI "
            f"{'was' if n_unlooked == 1 else 'were'} not checked, because "
            f"{'its' if n_unlooked == 1 else 'their'} paper was not looked up at Crossref."
        )
    summary_text = "".join(st_parts)

    # 16. traffic_light & guidance
    any_compared = n_checked > 0 or any(compared) or any(authors_compared) or any(doi_suggested)
    tl = "yellow" if any(incoherent) else ("na" if not any_compared else "green")

    guidance = (
        "Check each possible citation error against the original source before changing the "
        "reference. A difference may come from a citation mistake, an error in reading the PDF, "
        "an error in the registry's record, a search that found another work, or an AI-generated "
        "reference."
    )
    xml_ids: set[str] = set()
    for p in paper_list:
        info = p.get("info")
        if isinstance(info, pd.DataFrame) and "input_format" in info.columns and len(info) > 0:
            fmt = info["input_format"].iloc[0]
            if not _na(fmt) and str(fmt) in ("jats", "xml") and not _na(p.paper_id):
                xml_ids.add(str(p.paper_id))
    flagged_not_xml = any(incoherent[i] and paper_ids[i] not in xml_ids for i in range(n))
    if flagged_not_xml:
        guidance = (
            f"{guidance} These references were read from a PDF or a Word file, not from the "
            "publisher's XML file. When we checked such flags by hand, about one in three was a "
            "real citation error, against about three in four for papers read from publisher XML."
        )
    if n_diff == 0:
        guidance = ""

    # 17. Report tables & sections
    def _row_dict(i: int) -> dict[str, Any]:
        return {
            "text": texts[i],
            "authors.orig": authors_orig[i],
            "year.orig": year_orig_raw[i],
            "title.orig": title_orig[i],
            "container.orig": container_orig[i],
            "doi.orig": doi_orig[i],
            "doi.match": doi_match[i],
            "title.match": title_match[i],
            "year.match": year_match_raw[i],
            "container.match": container_match[i],
            "bib_type.match": bib_type_match[i],
            "tier": tier[i],
            "doi_exists": doi_exists[i],
            "record_source": record_source[i],
            "title_mismatch": title_mismatch[i],
            "author_mismatch": author_mismatch[i],
            "author_note": author_note[i],
            "preprint_only": preprint_only[i],
            "container_mismatch": container_mismatch[i],
            "year_mismatch": year_mismatch[i],
            "doi_mismatch": doi_mismatch[i],
        }

    def _discrepancies(r: dict[str, Any]) -> str:
        if r["tier"] == "unresolved":
            gone = (
                "is not registered at doi.org" if r["doi_exists"] is False else "could not be found"
            )
            if not _blank(r["doi.match"]):
                return (
                    f"{_correction('DOI', r['doi.orig'], r['doi.match'], words=False)}<br>"
                    f"The cited DOI {gone}; the DOI shown is that of the work found by the cited "
                    f"title in {_source_name(r['record_source'])}."
                )
            d_o = str(r["doi.orig"] or "")
            sici = "(SICI)" in d_o and bool(_SICI_SINGLE_COLON_RE.search(d_o))
            src_part = (
                f"; the work found by the cited title in {_source_name(r['record_source'])} is shown"
                if r["record_source"] is not None
                else ""
            )
            sici_part = (
                '. A DOI of this kind has two colons after the page number ("&lt;375::AID"); '
                "the cited DOI has one, so a colon may be missing"
                if sici
                else ""
            )
            return f"<b>DOI:</b> the cited DOI {_strike(d_o)} {gone}{src_part}{sici_part}"

        parts: list[str] = []
        if r["tier"] in ("crossref", "search"):
            parts.append(
                f"No DOI cited. The work found by its title in {_source_name(r['record_source'])} differs:"
            )
        if r["title_mismatch"]:
            parts.append(_correction("title", r["title.orig"], r["title.match"]))
        if r["author_mismatch"] and r["author_note"]:
            parts.append(f"<b>authors:</b> {_author_diff(str(r['author_note']))}")
        if r["preprint_only"]:
            parts.append(
                f"<b>journal:</b> cited in {_esc(r['container.orig'])}, but only a preprint was found"
            )
        elif r["container_mismatch"]:
            parts.append(_correction("journal", r["container.orig"], r["container.match"]))
        if r["year_mismatch"]:
            parts.append(
                f"<b>year:</b> {_strike(str(r['year.orig']))} {_added(str(r['year.match']))}"
            )
        if r["doi_mismatch"]:
            parts.append(_correction("DOI", r["doi.orig"], r["doi.match"], words=False))
        if r["tier"] == "provided" and (
            _is_preprint_rec(r["bib_type.match"], r["doi.match"])
            or bool(_PREPRINT_NOTE_DOI_RE.match(_doi_clean_one(r["doi.match"]) or ""))
        ):
            parts.append(
                "<i>Note: this is a preprint; its registry record may have been revised since it was cited.</i>"
            )
        return "<br>".join(parts)

    inc_idx = [i for i in range(n) if incoherent[i]]
    incoherent_report: Any = None
    if inc_idx:
        inc_df = pd.DataFrame(
            {
                "Reference as printed": pd.array(
                    [_esc(_ref_text_row(_row_dict(i))) for i in inc_idx], dtype="string"
                ),
                "Printed \u2192 record": pd.array(
                    [_discrepancies(_row_dict(i)) for i in inc_idx], dtype="string"
                ),
                "Record": pd.array(
                    [
                        _record_link(
                            doi_orig[i] if _blank(doi_match[i]) else doi_match[i],
                            record_url[i],
                        )
                        for i in inc_idx
                    ],
                    dtype="string",
                ),
            }
        )
        incoherent_report = scroll_table(inc_df, colwidths=[0.45, 0.4, 0.15], maxrows=5)

    alias_idx = [i for i in range(n) if doi_alias[i]]
    alias_report: Any = None
    if alias_idx:
        alias_df = pd.DataFrame(
            {
                "Reference": pd.array(
                    [_esc(_ref_text_row(_row_dict(i))) for i in alias_idx], dtype="string"
                ),
                "Cited DOI": pd.array([_esc(doi_orig[i]) for i in alias_idx], dtype="string"),
                "Current DOI": pd.array(
                    [link(_doi_href(doi_match[i]), _esc(doi_match[i])) for i in alias_idx],
                    dtype="string",
                ),
            }
        )
        alias_report = scroll_table(alias_df, colwidths=[0.6, 0.2, 0.2], maxrows=5)

    reg_idx_rep = [i for i in range(n) if tier[i] in ("registered", "unconfirmed")]
    reg_report: Any = None
    if reg_idx_rep:
        reg_df = pd.DataFrame(
            {
                "Reference": pd.array(
                    [_esc(_ref_text_row(_row_dict(i))) for i in reg_idx_rep], dtype="string"
                ),
                "DOI": pd.array(
                    [link(_doi_href(doi_orig[i]), _esc(doi_orig[i])) for i in reg_idx_rep],
                    dtype="string",
                ),
                "Registered with": pd.array(
                    [
                        "unknown (no answer from doi.org)"
                        if tier[i] == "unconfirmed"
                        else doi_ra_col[i]
                        for i in reg_idx_rep
                    ],
                    dtype="string",
                ),
            }
        )
        reg_report = scroll_table(reg_df, colwidths=[0.6, 0.25, 0.15], maxrows=5)

    unread_idx = [i for i in range(n) if tier[i] == "unreadable"]
    unread_report: Any = None
    if unread_idx:
        unread_df = pd.DataFrame(
            {
                "Entry": pd.array(
                    [_esc(_ref_text_row(_row_dict(i))) for i in unread_idx], dtype="string"
                ),
                "Problem": pd.array([_esc(read_problem[i]) for i in unread_idx], dtype="string"),
            }
        )
        unread_report = scroll_table(unread_df, colwidths=[0.6, 0.4], maxrows=5)

    nf_idx = [i for i in range(n) if not_found[i]]
    nf_report: Any = None
    if nf_idx:
        nf_df = pd.DataFrame(
            {
                "Reference": pd.array(
                    [
                        _esc(_ref_text_row(_row_dict(i)))
                        + (
                            "<br><i>The cited DOI is not registered at doi.org.</i>"
                            if tier[i] == "unresolved"
                            else ""
                        )
                        for i in nf_idx
                    ],
                    dtype="string",
                )
            }
        )
        nf_report = scroll_table(nf_df, maxrows=5)

    note_idx = [
        i
        for i in range(n)
        if published_doi[i] is not None
        or year_note[i] is not None
        or name_note[i] is not None
        or (record_note[i] is not None and not incoherent[i])
    ]
    notes_report: Any = None
    if note_idx:
        note_texts: list[str] = []
        note_links: list[str] = []
        for i in note_idx:
            parts: list[str] = []
            if published_doi[i] is not None:
                parts.append("Cites a preprint; a published version was found.")
            if year_note[i] is not None:
                parts.append(f"Year: {_esc(year_note[i])}.")
            if name_note[i] is not None:
                parts.append(f"Authors: {_esc(name_note[i])}.")
            if record_note[i] is not None:
                parts.append(f"Record: {_esc(record_note[i])}")
            note_texts.append("<br>".join(parts))
            rec_d = published_doi[i] or note_record[i] or doi_match[i]
            note_links.append(_record_link(rec_d, record_url[i]))
        notes_df = pd.DataFrame(
            {
                "Reference": pd.array(
                    [_esc(_ref_text_row(_row_dict(i))) for i in note_idx], dtype="string"
                ),
                "Note": pd.array(note_texts, dtype="string"),
                "Record": pd.array(note_links, dtype="string"),
            }
        )
        notes_report = scroll_table(notes_df, colwidths=[0.5, 0.3, 0.2], maxrows=5)

    nodoi_idx = [
        i
        for i in range(n)
        if no_doi[i] and not incoherent[i] and not not_found[i] and published_doi[i] is None
    ]
    sugg_idx = [i for i in nodoi_idx if doi_suggested[i]]
    rest_idx = [i for i in nodoi_idx if not doi_suggested[i]]
    suggested_report: Any = None
    other_report: Any = None

    if sugg_idx:
        sugg_cells: list[str] = []
        for i in sugg_idx:
            ym_str = "NA" if _na(year_match_raw[i]) else str(year_match_raw[i])
            rec_desc = f"{_esc(title_match[i])} ({ym_str}). <i>{_esc(container_match[i])}</i>"
            rec_desc = rec_desc.replace(" <i>NA</i>", "").replace(" (NA)", "")
            if found_src[i] is not None:
                rec_desc += f"<br>Found by its title in {_source_name(found_src[i])}."
            lnk = str(link(_doi_href(doi_match[i]), _esc(doi_match[i])) or "")
            sugg_cells.append(f"{lnk}<br>{rec_desc}")
        sugg_df = pd.DataFrame(
            {
                "Reference as printed": pd.array(
                    [_esc(_ref_text_row(_row_dict(i))) for i in sugg_idx], dtype="string"
                ),
                "Suggested DOI": pd.array(sugg_cells, dtype="string"),
            }
        )
        suggested_report = scroll_table(sugg_df, colwidths=[0.6, 0.4], maxrows=5)

    if rest_idx:
        why_list: list[str] = []
        rec_cells: list[str] = []
        for i in rest_idx:
            weak = (
                found_src[i] is None
                and tier[i] == "crossref"
                and not _blank(doi_match[i])
                and (title_agrees[i] or title_starts_same[i])
            )
            if not looked_up[i]:
                why = "Not searched: this paper's references were not looked up in Crossref."
            elif unpublished[i]:
                why = "Cited as unpublished: not searched."
            elif _blank(title_orig[i]) or n_words[i] < 3:
                why = "Not searched: no title was read from the PDF, or it has fewer than three words."
            elif skipped[i]:
                why = (
                    "Not found in Crossref or DataCite; Semantic Scholar was not searched "
                    "(`semantic_scholar = FALSE`)."
                )
            elif search_failed[i]:
                why = "The title search failed: run the module again."
            elif (f_why := found_why[i]) is not None:
                why = f_why
            elif (
                weak
                and year_match_num[i] is not None
                and year_num[i] is not None
                and year_match_num[i] != year_num[i]
            ):
                why = (
                    f"Crossref's closest record has the cited title but another year "
                    f"({year_match_raw[i]}): it may be another edition or version."
                )
            elif weak:
                why = (
                    "Crossref's closest record has the cited title but is a book, chapter or "
                    "report, whose editions share titles, and it is not clear that it is the cited one."
                )
            else:
                why = "No record found that could be checked against the reference."
            why_list.append(why)

            if found_src[i] is not None:
                rec_cells.append(_record_link(found_doi[i], found_url[i]))
            elif weak:
                rec_cells.append(f"{_record_link(doi_match[i], None)} (?)")
            else:
                rec_cells.append("")

        other_df = pd.DataFrame(
            {
                "Reference as printed": pd.array(
                    [_esc(_ref_text_row(_row_dict(i))) for i in rest_idx], dtype="string"
                ),
                "Why not suggested": pd.array(why_list, dtype="string"),
                "Closest record": pd.array(rec_cells, dtype="string"),
            }
        )
        other_report = scroll_table(other_df, colwidths=[0.55, 0.3, 0.15], maxrows=5)

    report: list[Any] = [guidance]
    if incoherent_report is not None:
        report.extend(
            [
                "### Possible citation errors\n",
                (
                    "The details of these references differ from the record of the work. "
                    "For a reference with a DOI, the record is that of its DOI (from Crossref or "
                    "doi.org). For a reference without a DOI, or with a DOI that is not "
                    "registered, it is the work found by the cited title in Crossref, DataCite "
                    "or Semantic Scholar, which may be another work or version: its DOI is "
                    "linked but not suggested. The differences show text that is only in the "
                    'printed reference <del style="color:#c00">struck through in red</del>, and '
                    'text that is only in the record <ins style="color:#1a7f37">underlined in '
                    "green</ins>.\n"
                ),
                incoherent_report,
            ]
        )
    if notes_report is not None:
        report.extend(
            [
                "### Preprints, years and names to check\n",
                (
                    "These notes are not citation errors, and a reference with a note may also be "
                    "listed above. Each note is one of three kinds: a cited preprint that has a "
                    "published version, which may be the better one to cite; a cited year that is "
                    "near the year the DOI was created or the work accepted, not the year it was "
                    "published (check which year to cite); or an author whose given and family "
                    "names are swapped in the reference or in the record (check which order is right).\n"
                ),
                notes_report,
            ]
        )
    if alias_report is not None:
        report.extend(
            [
                "### DOIs with another registered form\n",
                (
                    "The registry lists the cited DOI as an alias of another DOI for the same "
                    "work, for example after the journal moved to a new publisher. The cited DOI "
                    "still leads to the work, so this is not an error; the DOI the registry gives "
                    "is shown, and may be cited instead.\n"
                ),
                alias_report,
            ]
        )
    if reg_report is not None:
        report.extend(
            [
                "### DOIs that could not be checked\n",
                (
                    "No record was retrieved for these cited DOIs, so the references were not "
                    "checked: follow each DOI and compare the reference with the work. Where the "
                    "table names a registration agency, doi.org knows the DOI but did not return "
                    "its record, and running the check again may fix it. Where it says unknown, "
                    "doi.org gave no answer, so it is not known whether the DOI exists: run the "
                    "check again later.\n"
                ),
                reg_report,
            ]
        )
    if unread_report is not None:
        report.extend(
            [
                "### Entries that could not be read reliably\n",
                (
                    "These entries were not read correctly from the PDF, so they were not "
                    "checked: check them by hand against the original source. A reading problem "
                    "is usually a limitation of the PDF reading, not an error in the reference list.\n"
                ),
                unread_report,
            ]
        )
    if nf_report is not None:
        report.extend(
            [
                "### References not found\n",
                (
                    "These references have no DOI, or one that is not registered, and no work "
                    "with the cited title was found in Crossref, DataCite (which includes arXiv, "
                    "Zenodo and OSF) or Semantic Scholar (which includes conference papers "
                    "without DOIs). Books, reports, theses, software and web pages are often "
                    "missing from these sources, and a title misread from the PDF is not found "
                    "either. For a journal article or a preprint, check the title and that the "
                    "work exists.\n"
                ),
                nf_report,
            ]
        )
    if suggested_report is not None:
        report.extend(
            [
                "### Suggested DOIs\n",
                (
                    "These references have no DOI, but a work was found whose details agree with "
                    "the reference: its title, year and authors (a book's record may list no "
                    "authors), and for an article its journal. The source is named when the work "
                    "was found by searching for its title rather than by Crossref's match for the "
                    "reference. Check that the linked record is the cited work and version before "
                    "adding its DOI. The retraction, PubPeer and replication checks do not use "
                    "these suggestions: for every reference without a DOI, they use the DOI of "
                    "Crossref's match, whether or not it is suggested.\n"
                ),
                suggested_report,
            ]
        )
    if other_report is not None:
        report.extend(
            [
                "### Other references without a DOI\n",
                (
                    "These references have no DOI, and no record found for them matches the "
                    "reference closely enough for its DOI to be suggested; the table gives the "
                    "reason. Where the closest record is linked, check whether it is the cited "
                    "work before using its DOI; one marked (?) is Crossref's best guess and is "
                    "more likely to be another work.\n"
                ),
                other_report,
            ]
        )

    enr_notes = _enrichment_notes(paper)
    if enr_notes:
        report.extend(enr_notes)

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
