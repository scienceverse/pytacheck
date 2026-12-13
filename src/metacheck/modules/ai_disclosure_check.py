"""AI Disclosure Check: declared or mentioned use of generative AI / LLMs.

A pytacheck module (metacheck has no counterpart). Reads bibr's
``info.ai_statement`` first, then dedicated AI-disclosure sections (e.g.
"Use of AI", "Declaration of Generative AI"), and finally running text for
generative AI disclosure statements or tool mentions (ChatGPT, GPT-4, Claude,
Gemini, Copilot, etc.).
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from metacheck.module import module
from metacheck.papers.model import Paper

__all__ = ["ai_disclosure_check"]

_AI_SECTION_HEADING = re.compile(
    r"(?:use\s+of\s+(?:generative\s+)?(?:ai|artificial\s+intelligence|llms?)|"
    r"(?:generative\s+)?ai\s+(?:disclosure|statement|declaration|use|usage|assistance|tools?)|"
    r"declaration\s+of\s+(?:generative\s+)?(?:ai|artificial\s+intelligence)|"
    r"artificial\s+intelligence\s+(?:disclosure|statement|declaration|use))",
    re.IGNORECASE,
)

# Specific generative AI tools / families commonly disclosed in manuscripts
_TOOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ChatGPT", re.compile(r"\bChatGPT\b", re.IGNORECASE)),
    ("GPT-4", re.compile(r"\bGPT[- ]?4(?:o|-turbo|-mini)?\b", re.IGNORECASE)),
    ("GPT-3.5", re.compile(r"\bGPT[- ]?3\.5\b", re.IGNORECASE)),
    ("OpenAI", re.compile(r"\bOpenAI\b", re.IGNORECASE)),
    ("Claude", re.compile(r"\bClaude(?:\s+(?:2|3(?:\.5)?|4|Sonnet|Opus|Haiku))?\b")),
    ("Gemini", re.compile(r"\b(?:Google\s+)?Gemini\b")),
    ("Copilot", re.compile(r"\b(?:GitHub\s+|Microsoft\s+)?Copilot\b", re.IGNORECASE)),
    ("Llama", re.compile(r"\bLlama[- ]?(?:2|3(?:\.[123])?)\b", re.IGNORECASE)),
    ("Midjourney", re.compile(r"\bMidjourney\b", re.IGNORECASE)),
    ("DALL-E", re.compile(r"\bDALL[·\- ]?E\b", re.IGNORECASE)),
    ("DeepSeek", re.compile(r"\bDeepSeek\b", re.IGNORECASE)),
    ("Grammarly", re.compile(r"\bGrammarly\b", re.IGNORECASE)),
    ("DeepL", re.compile(r"\bDeepL(?:\s+Write)?\b")),
    ("Writefull", re.compile(r"\bWritefull\b", re.IGNORECASE)),
)

# Sentences expressing an explicit AI disclosure (either use or non-use)
_DISCLOSURE_NO_USE = re.compile(
    r"\b(?:no\s+(?:generative\s+)?(?:ai|artificial\s+intelligence|llms?|large\s+language\s+models?)\s+"
    r"(?:tools?\s+)?(?:was|were)\s+used|"
    r"(?:did\s+not|have\s+not|never)\s+use\s+(?:any\s+)?(?:generative\s+)?(?:ai|artificial\s+intelligence|llms?|large\s+language\s+models?|chatgpt)|"
    r"without\s+(?:the\s+)?(?:use|assistance|help)\s+of\s+(?:generative\s+)?(?:ai|artificial\s+intelligence|llms?)|"
    r"not\s+assisted\s+by\s+(?:generative\s+)?(?:ai|artificial\s+intelligence))\b",
    re.IGNORECASE,
)

_DISCLOSURE_USE = re.compile(
    r"\b(?:(?:used|utilized|employed|assisted\s+by|helped\s+by|drafted\s+with|edited\s+with|proofread\s+(?:with|using)|"
    r"prepared\s+(?:with|using)|generated\s+(?:with|using|by)|translated\s+(?:with|using))\s+"
    r"(?:[\w\s,/-]{0,40}?)"
    r"(?:generative\s+ai|ai[- ]assisted|large\s+language\s+models?|llms?|chatgpt|gpt[- ]?[34]|claude|gemini|copilot|grammarly|deepl|writefull)|"
    r"(?:chatgpt|gpt[- ]?[34]|claude|gemini|copilot|generative\s+ai|large\s+language\s+models?)\s+"
    r"(?:was|were)\s+(?:used|utilized|employed)\s+(?:to|for|in)\s+"
    r"(?:edit|proofread|improve|refine|polish|draft|write|translate|format|check|assist|generate|code|debug|manuscript|language|grammar|readability))\b",
    re.IGNORECASE,
)

_BROAD_AI_CUE = re.compile(
    r"\b(?:ChatGPT|GPT[- ]?3\.5|GPT[- ]?4(?:o|-turbo|-mini)?|Claude\s+(?:2|3|4|Sonnet|Opus|Haiku)|"
    r"Google\s+Gemini|(?:GitHub|Microsoft)\s+Copilot|Midjourney|DALL[·\- ]?E|DeepSeek|Writefull|"
    r"generative\s+AI|AI[- ]assisted\s+(?:writing|editing|technolog)|"
    r"(?:large\s+language\s+models?|LLMs?|artificial\s+intelligence)\b.{0,60}\b(?:manuscript|proofread|copyedit|language\s+editing|writing\s+process))\b",
    re.IGNORECASE,
)


def _extract_tools(text: str) -> list[str]:
    found: list[str] = []
    for name, rx in _TOOL_PATTERNS:
        if rx.search(text) and name not in found:
            found.append(name)
    return found


def _classify_statement(text: str, *, declared: bool) -> str:
    if _DISCLOSURE_NO_USE.search(text):
        return "none"
    if declared or _DISCLOSURE_USE.search(text):
        return "used"
    return "mentioned"


def _info_ai_statement(paper: Paper) -> str | None:
    info = paper.get("info")
    if not isinstance(info, pd.DataFrame) or "ai_statement" not in info.columns or not len(info):
        return None
    val = info["ai_statement"].iloc[0]
    return " ".join(val.split()) if isinstance(val, str) and val.strip() else None


def _section_ai_statement(paper: Paper) -> tuple[str, int | None] | None:
    sec = paper.get("section")
    tx = paper.get("text")
    if (
        not isinstance(sec, pd.DataFrame)
        or not isinstance(tx, pd.DataFrame)
        or not len(sec)
        or not len(tx)
        or "section_id" not in sec.columns
        or not {"section_id", "text"} <= set(tx.columns)
    ):
        return None
    headers = sec["header"].tolist() if "header" in sec.columns else [None] * len(sec)
    stypes = sec["section_type"].tolist() if "section_type" in sec.columns else [None] * len(sec)
    sids: set[Any] = set()
    for sid, hdr, st in zip(sec["section_id"].tolist(), headers, stypes, strict=True):
        if (isinstance(st, str) and st.lower() in ("ai_disclosure", "ai_statement")) or (
            isinstance(hdr, str) and _AI_SECTION_HEADING.search(hdr)
        ):
            sids.add(sid)
    if not sids:
        return None
    hit = tx.loc[tx["section_id"].isin(sids).fillna(False).to_numpy(dtype=bool)]
    if not len(hit):
        return None
    parts = [str(t).strip() for t in hit["text"].tolist() if isinstance(t, str) and t.strip()]
    if not parts:
        return None
    pn: int | None = None
    if "page_number" in hit.columns:
        for v in hit["page_number"].tolist():
            if v is not None and not pd.isna(v):
                pn = int(v)
                break
    return " ".join(parts), pn


def _paper_row(paper: Paper) -> dict[str, Any] | None:
    from metacheck.papers.locations import page_number_map
    from metacheck.text.search import text_search

    # 1. bibr 12.6+ info.ai_statement
    stmt = _info_ai_statement(paper)
    if stmt is not None:
        tools = _extract_tools(stmt)
        return {
            "ai_use": _classify_statement(stmt, declared=True),
            "tools": ", ".join(tools) if tools else None,
            "statement": stmt,
            "found_by": "bibr",
            "page_number": None,
        }

    # 2. Dedicated AI disclosure section
    sec_hit = _section_ai_statement(paper)
    if sec_hit is not None:
        sec_text, pn = sec_hit
        tools = _extract_tools(sec_text)
        return {
            "ai_use": _classify_statement(sec_text, declared=True),
            "tools": ", ".join(tools) if tools else None,
            "statement": sec_text,
            "found_by": "section",
            "page_number": pn,
        }

    # 3. Running text cascade (references excluded via text_search)
    searched = text_search(paper)
    if (
        not isinstance(searched, pd.DataFrame)
        or not len(searched)
        or "text" not in searched.columns
    ):
        return None
    p_map = page_number_map(paper)
    pid = str(paper.paper_id)
    tids = searched["text_id"].tolist() if "text_id" in searched.columns else [None] * len(searched)

    first_mention: tuple[str, list[str], int | None] | None = None
    for tid, raw in zip(tids, searched["text"].tolist(), strict=True):
        if not isinstance(raw, str) or not raw.strip():
            continue
        pn = p_map.get((pid, int(tid))) if tid is not None and not pd.isna(tid) else None
        if _DISCLOSURE_NO_USE.search(raw):
            tools = _extract_tools(raw)
            return {
                "ai_use": "none",
                "tools": ", ".join(tools) if tools else None,
                "statement": " ".join(raw.split()),
                "found_by": "text",
                "page_number": pn,
            }
        if _DISCLOSURE_USE.search(raw):
            tools = _extract_tools(raw)
            return {
                "ai_use": "used",
                "tools": ", ".join(tools) if tools else None,
                "statement": " ".join(raw.split()),
                "found_by": "text",
                "page_number": pn,
            }
        if first_mention is None and _BROAD_AI_CUE.search(raw):
            first_mention = (" ".join(raw.split()), _extract_tools(raw), pn)

    if first_mention is not None:
        s_txt, tools, pn = first_mention
        return {
            "ai_use": "mentioned",
            "tools": ", ".join(tools) if tools else None,
            "statement": s_txt,
            "found_by": "text",
            "page_number": pn,
        }
    return None


@module(
    title="AI Disclosure",
    description="Identify declared or mentioned use of generative AI tools in the manuscript.",
    details="""
        Reads the AI-use statement bibr extracted from the document
        (`info.ai_statement`), then checks for a dedicated AI-disclosure section
        (such as "Use of AI" or "Declaration of Generative AI"), and finally
        searches body sentences (references excluded) for generative AI
        disclosures or tool mentions (ChatGPT, GPT-4, Claude, Gemini, Copilot,
        etc.).

        An explicit disclosure statement (declaring either AI use or non-use) is
        green; a passing mention of generative AI tools without a formal
        disclosure statement is info; no disclosure or mention is na.
    """,
    keywords=["general"],
    author=["Jakub Werner"],
    params={"paper": "a paper object or paperlist object"},
)
def ai_disclosure_check(paper: Any) -> dict[str, Any]:
    """Check *paper* (a paper or paper list) for generative AI disclosures or tool mentions."""
    from metacheck.papers.model import PaperList

    papers = list(paper) if isinstance(paper, PaperList) else [paper]
    rows: list[dict[str, Any]] = []
    summary_rows: list[dict[str, Any]] = []

    for p in papers:
        hit = _paper_row(p)
        if hit is not None:
            rows.append({**hit, "paper_id": p.paper_id})
            disclosed = hit["found_by"] in ("bibr", "section") or hit["ai_use"] in ("used", "none")
            summary_rows.append(
                {
                    "paper_id": p.paper_id,
                    "ai_disclosed": disclosed,
                    "ai_use": hit["ai_use"],
                    "ai_tools": hit["tools"],
                }
            )
        else:
            summary_rows.append(
                {
                    "paper_id": p.paper_id,
                    "ai_disclosed": False,
                    "ai_use": None,
                    "ai_tools": None,
                }
            )

    cols = ["paper_id", "ai_use", "tools", "statement", "found_by", "page_number"]
    table = pd.DataFrame(rows, columns=cols)
    table = table.astype(
        {
            "paper_id": "string",
            "ai_use": "string",
            "tools": "string",
            "statement": "string",
            "found_by": "string",
            "page_number": "Int64",
        }
    )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in summary_rows], dtype="string"),
            "ai_disclosed": pd.Series([r["ai_disclosed"] for r in summary_rows], dtype="boolean"),
            "ai_use": pd.Series([r["ai_use"] for r in summary_rows], dtype="string"),
            "ai_tools": pd.Series([r["ai_tools"] for r in summary_rows], dtype="string"),
        }
    )

    report: Any = ""
    if len(papers) > 1:
        n_disc = int(summary_table["ai_disclosed"].fillna(False).sum())
        n_ment = int((summary_table["ai_use"] == "mentioned").fillna(False).sum())
        tl = "info" if (n_disc or n_ment) else "na"
        summary_text = f"{n_disc} of {len(papers)} papers include an AI disclosure statement" + (
            f" ({n_ment} additional paper(s) mention generative AI tools)." if n_ment else "."
        )
    elif not len(table):
        tl = "na"
        summary_text = "No generative AI disclosure statement or tool mention was found."
    else:
        r0 = table.iloc[0]
        use = str(r0["ai_use"])
        tools_str = None if pd.isna(r0["tools"]) else str(r0["tools"])
        stmt_str = str(r0["statement"])
        if use == "none":
            tl = "green"
            summary_text = "The paper declares that no generative AI tools were used."
            report = f"{summary_text}\n\n> {stmt_str}"
        elif use == "used":
            tl = "green"
            named = f" ({tools_str})" if tools_str else ""
            summary_text = f"The paper discloses use of generative AI{named}."
            report = f"{summary_text}\n\n> {stmt_str}"
        else:
            tl = "info"
            named = f" ({tools_str})" if tools_str else ""
            summary_text = (
                f"Generative AI tools{named} are mentioned in the text without an explicit "
                "disclosure statement."
            )
            report = f"{summary_text}\n\n> {stmt_str}"

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {"ai_disclosed": False},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
