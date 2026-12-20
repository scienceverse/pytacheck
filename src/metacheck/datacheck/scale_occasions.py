"""Measurement occasions of a psychometric scale (port of ``R/scale-occasions.R``).

The same items answered more than once (at waves, time points, rounds, trials,
or for each of several stimuli) appear in a data file as one set of columns
per occasion (``B2I_happy_W1``, ``B2I_happy_W3``). ``codebook_check`` detects
each such set as a scale of its own; :func:`_osd_merge_occasions` merges the
records of one scale's occasions into a single record whose
``_metacheck["occasions"]`` lists each occasion with its own columns and
per-occasion metadata, and :func:`_osd_occasion_views` expands a merged record
back into one view per occasion for RO-Crate output.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from typing import Any

from metacheck._r.base import r_sort_key, trimws
from metacheck._r.regex import gsub
from metacheck._values import as_float, as_str, is_missing

__all__ = [
    "_OCCASION_NUMBER_WORDS",
    "_OCCASION_WORDS",
    "_occasion_marker",
    "_occasion_name_rank",
    "_occasion_number_words",
    "_occasion_pair",
    "_occasion_pieces",
    "_occasion_wording",
    "_occasion_words",
    "_osd_merge_occasions",
    "_osd_occasion_views",
]

# Words that, before a number, say the number counts a time or an occasion
# (W1, T0, Time_2, R8, day3, session2), compared without letter case.
_OCCASION_NUMBER_WORDS: tuple[str, ...] = (
    "w",
    "t",
    "r",
    "wave",
    "time",
    "timepoint",
    "tp",
    "round",
    "day",
    "session",
    "sess",
    "trial",
    "block",
    "visit",
    "phase",
    "occasion",
    "week",
    "month",
    "run",
)
_occasion_number_words = _OCCASION_NUMBER_WORDS

# Words that are an occasion themselves (pre_happy, post_happy).
_OCCASION_WORDS: tuple[str, ...] = (
    "pre",
    "post",
    "baseline",
    "followup",
    "fu",
    "before",
    "after",
)
_occasion_words = _OCCASION_WORDS
_OCCASION_WHEN_ORDER: dict[str, int] = {
    "pre": 1,
    "post": 2,
    "baseline": 1,
    "followup": 3,
    "fu": 3,
    "before": 1,
    "after": 2,
}

_PIECE_RE = re.compile(r"[0-9]+|[A-Za-z]+|[^A-Za-z0-9]+")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_LETTERS_RE = re.compile(r"^[A-Za-z]+$")
_SEP12_RE = re.compile(r"^[^A-Za-z0-9]{1,2}$")

_NAME_RANK_SOURCES: tuple[str, ...] = (
    "dictionary",
    "matched",
    "task_matched",
    "manuscript",
    "topic",
    "self_generated",
    "column_names",
)


def _occasion_pieces(x: str | Sequence[str]) -> list[list[str]]:
    """Split column names into runs of digits, letters, and separators.

    Port of ``R/scale-occasions.R::.occasion_pieces()``.
    """
    seq = [x] if isinstance(x, str) else [str(s) for s in x]
    return [_PIECE_RE.findall(s) for s in seq]


def _occasion_marker(a: Sequence[str] | str, b: Sequence[str] | str) -> dict[str, Any] | None:
    """Where column sets *a* and *b* differ as two occasions of one set of items.

    Port of ``R/scale-occasions.R::.occasion_marker()``. Returns
    ``{"pos": int (1-based), "a": str, "b": str, "word": str}`` or ``None``.
    """
    a_list = [a] if isinstance(a, str) else [str(s) for s in a]
    b_list = [b] if isinstance(b, str) else [str(s) for s in b]
    if len(a_list) < 2 or len(a_list) != len(b_list) or (set(a_list) & set(b_list)):
        return None
    pa = _occasion_pieces(a_list)
    pb = _occasion_pieces(b_list)
    keyb = ["\x01".join(p) for p in pb]
    keyb_set = set(keyb)
    p1 = pa[0]
    len_p1 = len(p1)

    for pj in pb:
        if len(pj) != len_p1:
            continue
        diffs = [idx for idx in range(len_p1) if pj[idx] != p1[idx]]
        if len(diffs) != 1:
            continue
        pos0 = diffs[0]
        va = p1[pos0]
        vb = pj[pos0]
        if not all(len(p) == len_p1 and p[pos0] == va for p in pa):
            continue
        swapped = ["\x01".join([*p[:pos0], vb, *p[pos0 + 1 :]]) for p in pa]
        if len(set(swapped)) != len(swapped) or set(swapped) != keyb_set:
            continue
        word = ""
        if _DIGITS_RE.match(va):
            before = p1[pos0 - 1] if pos0 > 0 else ""
            if not _LETTERS_RE.match(before) and pos0 > 1 and _SEP12_RE.match(before):
                before = p1[pos0 - 2]
            if _LETTERS_RE.match(before):
                word = before
        return {"pos": pos0 + 1, "a": va, "b": vb, "word": word}
    return None


def _occasion_wording(o: Mapping[str, Any], ids: Sequence[str]) -> list[str | None]:
    """Letters-only item wording for *ids* of OSD record *o* (``None`` when absent).

    Port of ``R/scale-occasions.R::.occasion_wording()``.
    """
    translations = o.get("translations")
    tr = translations.get("default") if isinstance(translations, Mapping) else None
    if not isinstance(tr, Mapping):
        tr = {}
    mc = o.get("_metacheck")
    raw_from_name = mc.get("item_text_from_column_name") if isinstance(mc, Mapping) else None
    if isinstance(raw_from_name, str):
        from_name: set[str] = {raw_from_name}
    elif isinstance(raw_from_name, Sequence):
        from_name = {str(x) for x in raw_from_name if not is_missing(x)}
    else:
        from_name = set()

    out: list[str | None] = []
    for item_id in ids:
        t = tr.get(item_id)
        if not isinstance(t, str) or not t or t == item_id or item_id in from_name:
            out.append(None)
            continue
        cleaned = str(trimws(gsub(r"[^\p{L}]+", " ", t, perl=True))).lower()
        out.append(cleaned)
    return out


def _osd_item_ids(o: Mapping[str, Any]) -> list[str]:
    defn = o.get("definition")
    items = defn.get("items") if isinstance(defn, Mapping) else None
    if not isinstance(items, Sequence):
        return []
    return [str(it.get("id") or "") if isinstance(it, Mapping) else "" for it in items]


def _occasion_pair(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any] | None:
    """Whether two OSD records *a* and *b* are occasions of one scale.

    Port of ``R/scale-occasions.R::.occasion_pair()``.
    """
    ia = _osd_item_ids(a)
    ib = _osd_item_ids(b)
    m = _occasion_marker(ia, ib)
    if m is None:
        return None
    word = str(m["word"])
    if word:
        timed = word.lower() in _OCCASION_NUMBER_WORDS
    else:
        timed = str(m["a"]).lower() in _OCCASION_WORDS and str(m["b"]).lower() in _OCCASION_WORDS
    m["timed"] = timed
    if timed:
        return m

    pos0 = int(m["pos"]) - 1
    vb = str(m["b"])

    def _keys(cols: Sequence[str]) -> list[str]:
        return ["\x01".join([*p[:pos0], vb, *p[pos0 + 1 :]]) for p in _occasion_pieces(cols)]

    ka = _keys(ia)
    kb = _keys(ib)
    kb_pos: dict[str, int] = {}
    for idx, k in enumerate(kb):
        kb_pos.setdefault(k, idx)
    ib_aligned = [ib[kb_pos[k]] for k in ka]

    wa = _occasion_wording(a, ia)
    wb = _occasion_wording(b, ib_aligned)
    if any(w is None for w in wa) or any(w is None for w in wb):
        return None
    if len(set(wa)) != len(wa):
        return None
    return m if wa == wb else None


def _occasion_name_rank(o: Mapping[str, Any]) -> int:
    """Rank how well an OSD record is named (1 = dictionary .. 9 = unnamed).

    Port of ``R/scale-occasions.R::.occasion_name_rank()``.
    """
    defn = o.get("definition")
    info = defn.get("scale_info") if isinstance(defn, Mapping) else None
    name = info.get("name") if isinstance(info, Mapping) else None
    name_s = as_str(name)
    if name_s is None or not name_s:
        return 9
    mc = o.get("_metacheck")
    src = as_str(mc.get("scale_source")) if isinstance(mc, Mapping) else None
    if src is not None and src in _NAME_RANK_SOURCES:
        return _NAME_RANK_SOURCES.index(src) + 1
    return 7


def _unwrap_str_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, Sequence):
        out: list[str] = []
        for item in v:
            out.extend(_unwrap_str_list(item))
        return out
    return [str(v)]


def _clone_osd(o: Any) -> Any:
    from metacheck.modules._codebook import OsdDefinition

    if isinstance(o, OsdDefinition):
        cloned = OsdDefinition(o)
        cloned.attrs = dict(o.attrs)
        return cloned
    return dict(o)


def _osd_merge_occasions(osds: Sequence[Any]) -> list[Any]:
    """Merge OSD records representing multiple occasions of one scale into one record.

    Port of ``R/scale-occasions.R::.osd_merge_occasions()``.
    """
    out_osds = list(osds)
    if len(out_osds) < 2:
        return out_osds

    ids = [_osd_item_ids(o) for o in out_osds]
    n_items = [len(x) for x in ids]
    parent = list(range(len(out_osds)))

    def find(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    marks: list[dict[str, Any]] = []
    seen_sizes: list[int] = []
    for sz in n_items:
        if sz >= 2 and sz not in seen_sizes:
            seen_sizes.append(sz)

    for size in seen_sizes:
        at = [idx for idx, sz in enumerate(n_items) if sz == size]
        if len(at) < 2:
            continue
        for x in range(len(at) - 1):
            for y in range(x + 1, len(at)):
                i, j = at[x], at[y]
                m = _occasion_pair(out_osds[i], out_osds[j])
                if m is None:
                    continue
                marks.append({"i": i, "j": j, "pos": int(m["pos"]), "timed": bool(m["timed"])})
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)

    if not marks:
        return out_osds

    root = [find(i) for i in range(len(out_osds))]
    linked: list[int] = []
    linked_set: set[int] = set()
    for mk in marks:
        for idx in (mk["i"], mk["j"]):
            r = root[idx]
            if r not in linked_set:
                linked_set.add(r)
                linked.append(r)

    # a record with the same columns as one of a scale's occasions is that occasion
    colkey = ["\x01".join(sorted(x, key=r_sort_key)) for x in ids]
    for i in range(len(out_osds)):
        if root[i] not in linked_set and n_items[i] >= 2:
            for j in range(len(out_osds)):
                if colkey[j] == colkey[i] and root[j] in linked_set:
                    root[i] = root[j]
                    break

    timed_in: set[int] = set()
    for mk in marks:
        if mk["timed"]:
            timed_in.add(mk["i"])
            timed_in.add(mk["j"])

    def files_of(i: int) -> list[str]:
        mc = out_osds[i].get("_metacheck")
        if not isinstance(mc, Mapping):
            return []
        return _unwrap_str_list(mc.get("source_files"))

    def rel_by_file(mc: Any) -> dict[str, Any]:
        if not isinstance(mc, Mapping):
            return {}
        rbf = mc.get("reliability_by_file")
        if isinstance(rbf, Mapping) and rbf:
            return dict(rbf)
        rel = mc.get("reliability")
        if isinstance(rel, Mapping) and rel.get("file") is not None:
            return {str(rel["file"]): rel}
        return {}

    drop: set[int] = set()
    for g in linked:
        members = [i for i, r in enumerate(root) if r == g]
        members_set = set(members)
        pos = sorted({mk["pos"] for mk in marks if mk["i"] in members_set})
        pos0_list = [q - 1 for q in pos]

        keys: list[list[str]] = []
        for i in members:
            member_keys: list[str] = []
            for p in _occasion_pieces(ids[i]):
                q_pieces = list(p)
                for q0 in pos0_list:
                    if q0 < len(q_pieces):
                        q_pieces[q0] = "\x01"
                member_keys.append("\x02".join(q_pieces))
            keys.append(member_keys)

        main = min(members, key=lambda idx: (_occasion_name_rank(out_osds[idx]), idx))
        k0 = keys[members.index(main)]
        k0_set = set(k0)
        fits = [set(k) == k0_set and len(set(k)) == len(k) for k in keys]
        members = [m for m, ok in zip(members, fits, strict=True) if ok]
        keys = [k for k, ok in zip(keys, fits, strict=True) if ok]

        sets_by_ck: dict[str, list[int]] = {}
        for local_k, m_idx in enumerate(members):
            sets_by_ck.setdefault(colkey[m_idx], []).append(local_k)
        if len(sets_by_ck) < 2:
            continue

        occ: list[dict[str, Any]] = []
        for ck in sorted(sets_by_ck, key=r_sort_key):
            ks = sorted(
                sets_by_ck[ck],
                key=lambda lk: (
                    members[lk] != main,
                    _occasion_name_rank(out_osds[members[lk]]),
                    members[lk],
                ),
            )
            i = members[ks[0]]
            mc = out_osds[i].get("_metacheck")
            mc_map = dict(mc) if isinstance(mc, Mapping) else {}
            rb: dict[str, Any] = {}
            for lk in ks:
                for fn, rv in rel_by_file(out_osds[members[lk]].get("_metacheck")).items():
                    rb.setdefault(fn, rv)
            files_merged = list(dict.fromkeys(f for lk in ks for f in files_of(members[lk])))
            occ.append(
                {
                    "i": i,
                    "key": keys[ks[0]],
                    "all": [members[lk] for lk in ks],
                    "files": files_merged,
                    "mc": mc_map,
                    "rb": rb if len(rb) > 1 else mc_map.get("reliability_by_file"),
                }
            )

        def _label(
            o_item: dict[str, Any], _occ: list[dict[str, Any]] = occ, _pos0: list[int] = pos0_list
        ) -> str:
            other_files = {f for x in _occ if x["i"] != o_item["i"] for f in x["files"]}
            shares = any(f in other_files for f in o_item["files"])
            if not any(idx in timed_in for idx in o_item["all"]) and not shares:
                return ""
            p = _occasion_pieces(ids[o_item["i"]][0])[0]
            pieces: list[str] = []
            for q0 in _pos0:
                if q0 >= len(p):
                    pieces.append("")
                    continue
                if not _DIGITS_RE.match(p[q0]) or q0 < 1:
                    pieces.append(p[q0])
                elif _LETTERS_RE.match(p[q0 - 1]):
                    pieces.append(p[q0 - 1] + p[q0])
                elif q0 > 1 and _SEP12_RE.match(p[q0 - 1]) and _LETTERS_RE.match(p[q0 - 2]):
                    pieces.append(p[q0 - 2] + p[q0 - 1] + p[q0])
                else:
                    pieces.append(p[q0])
            return " ".join(pieces)

        labels = [_label(o_item) for o_item in occ]

        def _sort_key(
            k_idx: int,
            _labels: list[str] = labels,
            _occ: list[dict[str, Any]] = occ,
            _main: int = main,
        ) -> tuple[Any, ...]:
            lb = _labels[k_idx]
            when = _OCCASION_WHEN_ORDER.get(lb.lower(), 4)
            digits = re.sub(r"[^0-9]+", "", lb)
            num_val = as_float(digits) if digits else None
            num_key = (0, num_val) if num_val is not None else (1, 0.0)
            no_digits = re.sub(r"[0-9]+", "", lb)
            return (
                not bool(lb),
                when,
                r_sort_key(no_digits),
                num_key,
                r_sort_key(lb),
                _occ[k_idx]["i"] != _main,
            )

        ord_idx = sorted(range(len(occ)), key=_sort_key)
        occasions: list[dict[str, Any]] = []
        for k_idx in ord_idx:
            o_item = occ[k_idx]
            key_pos: dict[str, int] = {}
            for p_idx, kv in enumerate(o_item["key"]):
                key_pos.setdefault(kv, p_idx)
            aligned_cols = [ids[o_item["i"]][key_pos[kv]] for kv in k0]
            mc_item = o_item["mc"]
            entry_raw: dict[str, Any] = {
                "label": labels[k_idx] if labels[k_idx] else None,
                "columns": aligned_cols,
                "source_files": list(o_item["files"]),
                "reliability": mc_item.get("reliability"),
                "reliability_by_file": o_item["rb"],
                "evidence": mc_item.get("evidence"),
                "rule_p": mc_item.get("rule_p"),
                "rule_sources": mc_item.get("rule_sources"),
            }
            occasions.append({k: v for k, v in entry_raw.items() if v is not None})

        main_rec = _clone_osd(out_osds[main])
        mc_main = dict(main_rec.get("_metacheck") or {})
        mc_main["occasions"] = occasions
        main_rec["_metacheck"] = mc_main
        out_osds[main] = main_rec
        for m_idx in members:
            if m_idx != main:
                drop.add(m_idx)

    if drop:
        return [o for idx, o in enumerate(out_osds) if idx not in drop]
    return out_osds


def _osd_occasion_views(osds: Sequence[Any] | None) -> list[Any]:
    """Expand merged-occasion OSD records into one view per occasion for RO-Crate output.

    Port of ``R/scale-occasions.R::.osd_occasion_views()``. Each expanded view
    is an :class:`~metacheck.modules._codebook.OsdDefinition` whose ``attrs``
    carries ``"occasion"`` (when labelled) and ``"osd"`` (the parent record).
    """
    from metacheck.modules._codebook import OsdDefinition

    out: list[Any] = []
    for o in osds or []:
        mc_orig = o.get("_metacheck") if isinstance(o, Mapping) else None
        occ = mc_orig.get("occasions") if isinstance(mc_orig, Mapping) else None
        if not occ:
            out.append(o)
            continue
        orig_def = o.get("definition") if isinstance(o, Mapping) else {}
        orig_items: Sequence[Any] = (
            (orig_def.get("items") or []) if isinstance(orig_def, Mapping) else []
        )
        for oc in occ:
            v = OsdDefinition(o)
            if isinstance(o, OsdDefinition):
                v.attrs = dict(o.attrs)
            cols = _unwrap_str_list(oc.get("columns"))
            new_items = []
            for k, col in enumerate(cols):
                it = copy.deepcopy(orig_items[k]) if k < len(orig_items) else {}
                if isinstance(it, dict):
                    it["id"] = col
                new_items.append(it)
            new_def = dict(orig_def) if isinstance(orig_def, Mapping) else {}
            new_def["items"] = new_items
            v["definition"] = new_def

            mc = dict(mc_orig) if isinstance(mc_orig, Mapping) else {}
            mc.pop("occasions", None)
            for f in (
                "source_files",
                "reliability",
                "reliability_by_file",
                "evidence",
                "rule_p",
                "rule_sources",
            ):
                if f in oc and oc[f] is not None:
                    mc[f] = oc[f]
                else:
                    mc.pop(f, None)
            v["_metacheck"] = {k: val for k, val in mc.items() if val is not None}
            if oc.get("label") is not None:
                v.attrs["occasion"] = oc["label"]
            else:
                v.attrs.pop("occasion", None)
            v.attrs["osd"] = o
            out.append(v)
    return out
