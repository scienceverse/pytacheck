"""A reader for R's serialization format (``.rds``, ``.RData``/``.rda``).

metacheck reads ``.rds`` files with ``readRDS()`` and ``.RData`` workspaces
with ``load()`` in a child R process (``.read_rdata_isolated()``). Workspaces
routinely hold fitted models, formulas, closures and byte code next to the
data, which ``pyreadr``/librdata cannot parse, so pytacheck implements R's
unserializer (``src/main/serialize.c``) directly: XDR, native-binary and ASCII
streams, gzip/bzip2/xz compression, reference tables, byte code, ALTREP
compact sequences and wrappers. Nothing is evaluated -- environments and
namespaces are opaque placeholders -- so any object R could restore can be
walked safely.

The walk over the stream is done in C (``_rdata_c``, built when pytacheck is
installed where a C compiler is available) and builds the same objects as the
Python reader here, which is used without it, for ASCII streams, and whenever
the C reader stops (the Python reader then gives the result or R's error).
``METACHECK_RDS_READER=python`` turns the C reader off.

:func:`workspace_largest_data_frame` gives the data frame of a workspace that
``.read_rdata_isolated()`` reads (the one with the most cells);
:func:`workspace_first_data_frame` reproduces ``load()`` into ``new.env()``
followed by ``Filter(is.data.frame, as.list(e))[[1]]``, including the order
in which R's hashed environment lists its bindings.
"""

from __future__ import annotations

import bz2
import contextlib
import datetime as dt
import gc
import gzip
import lzma
import math
import struct
import sysconfig
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from metacheck._env import env_get
from metacheck.datacheck._strings import RAW_STRING

__all__ = [
    "_STANDARD_R_PACKAGES",
    "RObject",
    "_row_names_len",
    "r_frame_to_pandas",
    "read_rdata",
    "read_rds",
    "workspace_first_data_frame",
    "workspace_largest_data_frame",
]

#: R's 14 base + 15 recommended packages (always installed with R), plus the
#: non-package sentinels that never count as a missing package in ``_r_object_info()``.
_STANDARD_R_PACKAGES: frozenset[str] = frozenset(
    {
        # 14 base packages
        "base",
        "compiler",
        "datasets",
        "graphics",
        "grDevices",
        "grid",
        "methods",
        "parallel",
        "splines",
        "stats",
        "stats4",
        "tcltk",
        "tools",
        "utils",
        # 15 recommended packages
        "boot",
        "class",
        "cluster",
        "codetools",
        "foreign",
        "KernSmooth",
        "lattice",
        "MASS",
        "Matrix",
        "mgcv",
        "nlme",
        "nnet",
        "rpart",
        "spatial",
        "survival",
        # sentinels
        ".GlobalEnv",
        "",
    }
)

# SEXPTYPEs
NILSXP, SYMSXP, LISTSXP, CLOSXP, ENVSXP, PROMSXP, LANGSXP = 0, 1, 2, 3, 4, 5, 6
SPECIALSXP, BUILTINSXP, CHARSXP, LGLSXP, INTSXP, REALSXP = 7, 8, 9, 10, 13, 14
CPLXSXP, STRSXP, DOTSXP, VECSXP, EXPRSXP, BCODESXP = 15, 16, 17, 19, 20, 21
EXTPTRSXP, WEAKREFSXP, RAWSXP, OBJSXP = 22, 23, 24, 25
# pseudo-SEXPTYPEs of the serialization format (R's src/main/serialize.c)
REFSXP, NILVALUE_SXP, GLOBALENV_SXP, UNBOUNDVALUE_SXP = 255, 254, 253, 252
MISSINGARG_SXP, BASENAMESPACE_SXP, NAMESPACESXP, PACKAGESXP = 251, 250, 249, 248
PERSISTSXP, CLASSREFSXP, GENERICREFSXP, BCREPDEF, BCREPREF = 247, 246, 245, 244, 243
EMPTYENV_SXP, BASEENV_SXP, ATTRLANGSXP, ATTRLISTSXP, ALTREP_SXP = 242, 241, 240, 239, 238

UTF8_MASK, LATIN1_MASK, BYTES_MASK, ASCII_MASK = 1 << 3, 1 << 2, 1 << 1, 1 << 6
NA_INTEGER = -(2**31)
_NA_REAL_BITS = 0x7FF00000000007A2  # R's NA_real_ (a NaN with payload 1954)


class RSerializationError(ValueError):
    """The stream is not valid R serialization (or uses an unsupported feature)."""


@dataclass(slots=True)
class RObject:
    """A deserialized R value.

    ``value`` holds the payload: a numpy array for logical/integer/double/
    complex vectors (``NA_integer_`` = ``-2**31``), a list of ``str | None`` for
    character vectors, a list of objects for lists, ``bytes`` for raw vectors,
    a list of ``(tag, value)`` pairs for pairlists / calls, and ``None`` for
    environments and other opaque objects.
    """

    type: int
    value: Any = None
    attrs: dict[str, Any] = field(default_factory=dict)
    name: str | None = None  # symbols, namespaces, builtins
    is_s4: bool = False

    def attr(self, name: str) -> Any:
        return self.attrs.get(name)

    @property
    def classes(self) -> list[str]:
        cls = self.attrs.get("class")
        if isinstance(cls, RObject) and cls.type == STRSXP:
            return [c for c in cls.value if c is not None]
        return []

    def __len__(self) -> int:
        v = self.value
        return 0 if v is None else len(v)


NULL = None


class _Stream:
    def __init__(self, data: bytes, offset: int = 0, namespaces: list[str] | None = None) -> None:
        self.data = data
        fmt = data[offset : offset + 2]
        if fmt == b"X\n":
            self.kind = "xdr"
        elif fmt == b"B\n":
            self.kind = "bin"
        elif fmt == b"A\n":
            self.kind = "ascii"
        else:
            raise RSerializationError("unknown input format")
        self.pos = offset + 2
        self.refs: list[Any] = []
        self.namespaces = namespaces

    # -- primitives ----------------------------------------------------------
    def _word(self) -> bytes:
        d, n = self.data, len(self.data)
        p = self.pos
        while p < n and d[p] in b" \t\n\r\f\v":
            p += 1
        start = p
        while p < n and d[p] not in b" \t\n\r\f\v":
            p += 1
        if start == p:
            raise RSerializationError("read error")
        self.pos = p
        return d[start:p]

    def integer(self) -> int:
        if self.kind == "ascii":
            w = self._word()
            return NA_INTEGER if w == b"NA" else int(w)
        p = self.pos
        self.pos += 4
        fmt = ">i" if self.kind == "xdr" else "<i"
        try:
            return int(struct.unpack_from(fmt, self.data, p)[0])
        except struct.error as exc:
            raise RSerializationError("read error") from exc

    def real(self) -> float:
        if self.kind == "ascii":
            w = self._word()
            special = {b"NA": _na_real(), b"NaN": math.nan, b"Inf": math.inf, b"-Inf": -math.inf}
            return special[w] if w in special else float(w)
        p = self.pos
        self.pos += 8
        return float(struct.unpack_from(">d" if self.kind == "xdr" else "<d", self.data, p)[0])

    def ints(self, n: int) -> np.ndarray:
        if self.kind == "ascii":
            return np.array([self.integer() for _ in range(n)], dtype=np.int32)
        p = self.pos
        self.pos += 4 * n
        if self.pos > len(self.data):
            raise RSerializationError("read error")
        dt_ = ">i4" if self.kind == "xdr" else "<i4"
        return np.frombuffer(self.data, dtype=dt_, count=n, offset=p).astype(np.int32)

    def reals(self, n: int) -> np.ndarray:
        if self.kind == "ascii":
            return np.array([self.real() for _ in range(n)], dtype=np.float64)
        p = self.pos
        self.pos += 8 * n
        if self.pos > len(self.data):
            raise RSerializationError("read error")
        dt_ = ">f8" if self.kind == "xdr" else "<f8"
        return np.frombuffer(self.data, dtype=dt_, count=n, offset=p).astype(np.float64)

    def string(self, length: int) -> bytes:
        if self.kind != "ascii":
            p = self.pos
            self.pos += length
            return self.data[p : p + length]
        return self._ascii_string(length)

    def _ascii_string(self, length: int) -> bytes:
        d = self.data
        p = self.pos
        while d[p] in b" \t\n\r\f\v":
            p += 1
        out = bytearray()
        escapes = {
            ord("n"): 10, ord("t"): 9, ord("v"): 11, ord("b"): 8, ord("r"): 13,
            ord("f"): 12, ord("a"): 7, ord("\\"): 92, ord("?"): 63, ord("'"): 39, ord('"'): 34,
        }  # fmt: skip
        while len(out) < length:
            c = d[p]
            p += 1
            if c == 92:
                c = d[p]
                p += 1
                if 48 <= c < 56:
                    v, j = 0, 0
                    while 48 <= c < 56 and j < 3:
                        v = v * 8 + (c - 48)
                        c = d[p]
                        p += 1
                        j += 1
                    p -= 1
                    out.append(v & 0xFF)
                else:
                    out.append(escapes.get(c, c))
            else:
                out.append(c)
        self.pos = p
        return bytes(out)

    def length(self) -> int:
        n = self.integer()
        if n < -1:
            raise RSerializationError("negative serialized length for vector")
        if n == -1:
            hi, lo = self.integer(), self.integer()
            return (hi << 32) + (lo & 0xFFFFFFFF)
        return n

    # -- items -----------------------------------------------------------------
    def item(self) -> Any:
        return self._item(self.integer())

    def _item(self, flags: int) -> Any:
        t = flags & 0xFF
        levs = flags >> 12
        s4 = bool(levs & 0x10) or t == OBJSXP
        has_attr = bool(flags & (1 << 9))
        if t == NILVALUE_SXP:
            return NULL
        if t in (EMPTYENV_SXP, BASEENV_SXP, GLOBALENV_SXP, BASENAMESPACE_SXP):
            return RObject(ENVSXP, name={242: "emptyenv", 241: "baseenv", 253: "globalenv",
                                         250: "base"}[t])  # fmt: skip
        if t in (UNBOUNDVALUE_SXP, MISSINGARG_SXP):
            return RObject(t)
        if t == REFSXP:
            i = flags >> 8
            if i == 0:
                i = self.integer()
            return self.refs[i - 1]
        if t == PERSISTSXP:
            names = self._string_vec()
            persist = RObject(PERSISTSXP, value=names)
            self.refs.append(persist)
            return persist
        if t == ALTREP_SXP:
            info = self.item()
            state = self.item()
            attr = self.item()
            alt = _altrep(info, state, attr)
            if s4 and isinstance(alt, RObject):
                alt.is_s4 = True
            return alt
        if t == SYMSXP:
            pname = self.item()
            sym = RObject(SYMSXP, name=pname if isinstance(pname, str) else "")
            self.refs.append(sym)
            return sym
        if t in (PACKAGESXP, NAMESPACESXP):
            svec = self._string_vec()
            if t == NAMESPACESXP and self.namespaces is not None and svec and svec[0]:
                self.namespaces.append(svec[0])
            ns = RObject(ENVSXP, value=None, name=":".join(v or "" for v in svec))
            self.refs.append(ns)
            return ns
        if t == ENVSXP:
            self.integer()  # locked
            env = RObject(ENVSXP, is_s4=s4)
            self.refs.append(env)
            enclos = self.item()
            frame = self.item()
            hashtab = self.item()
            attrib = self.item()
            env.value = {"enclos": enclos, "frame": frame, "hashtab": hashtab}
            env.attrs = _attrs(attrib)
            return env
        if t in (LISTSXP, LANGSXP, CLOSXP, PROMSXP, DOTSXP):
            return self._pairlist(flags)
        # the remaining types read their attributes after the payload
        obj: Any
        if t == EXTPTRSXP:
            obj = RObject(EXTPTRSXP)
            self.refs.append(obj)
            obj.value = (self.item(), self.item())
        elif t == WEAKREFSXP:
            obj = RObject(WEAKREFSXP)
            self.refs.append(obj)
        elif t in (SPECIALSXP, BUILTINSXP):
            n = self.integer()
            obj = RObject(t, name=self.string(n).decode("latin-1"))
        elif t == CHARSXP:
            n = self.integer()
            if n == -1:
                obj = None
            else:
                obj = _decode_char(self.string(n), levs)
            if has_attr:
                self.item()
            return obj
        elif t in (LGLSXP, INTSXP):
            obj = RObject(t, self.ints(self.length()))
        elif t == REALSXP:
            obj = RObject(t, self.reals(self.length()))
        elif t == CPLXSXP:
            n = self.length()
            obj = RObject(t, self.reals(2 * n).view(np.complex128))
        elif t == STRSXP:
            n = self.length()
            obj = RObject(t, [self._charsxp() for _ in range(n)])
        elif t in (VECSXP, EXPRSXP):
            n = self.length()
            obj = RObject(t, [self.item() for _ in range(n)])
        elif t == BCODESXP:
            nreps = self.integer()
            obj = self._bc1([None] * max(nreps, 0))
        elif t == RAWSXP:
            n = self.length()
            if self.kind == "ascii":
                obj = RObject(t, bytes(int(self._word(), 16) for _ in range(n)))
            else:
                obj = RObject(t, self.string(n))
        elif t == OBJSXP:
            obj = RObject(OBJSXP, is_s4=True)
        elif t in (CLASSREFSXP, GENERICREFSXP):
            raise RSerializationError("this version of R cannot read class references")
        else:
            raise RSerializationError(f"ReadItem: unknown type {t}")
        if has_attr:
            attrib = self.item()
            if isinstance(obj, RObject):
                obj.attrs = _attrs(attrib)
        if s4 and isinstance(obj, RObject):
            obj.is_s4 = True
        return obj

    def _charsxp(self) -> str | None:
        flags = self.integer()
        if flags & 0xFF != CHARSXP:
            v = self._item(flags)
            return v if isinstance(v, str) or v is None else None
        n = self.integer()
        s = None if n == -1 else _decode_char(self.string(n), flags >> 12)
        if flags & (1 << 9):
            self.item()
        return s

    def _string_vec(self) -> list[str | None]:
        if self.integer() != 0:
            raise RSerializationError("names in persistent strings are not supported yet")
        n = self.integer()
        return [self.item() for _ in range(n)]

    def _pairlist(self, flags: int) -> RObject:
        head: RObject | None = None
        items: list[tuple[Any, Any]] = []
        t = flags & 0xFF
        attrs: dict[str, Any] = {}
        while t in (LISTSXP, LANGSXP, CLOSXP, PROMSXP, DOTSXP):
            has_attr = bool(flags & (1 << 9))
            has_tag = bool(flags & (1 << 10))
            a = self.item() if has_attr else NULL
            tag = self.item() if has_tag else NULL
            car = self.item()
            if head is None:
                head = RObject(t, is_s4=bool((flags >> 12) & 0x10))
                attrs = _attrs(a)
            items.append((tag.name if isinstance(tag, RObject) else None, car))
            flags = self.integer()
            t = flags & 0xFF
        tail = self._item(flags)
        assert head is not None
        # a non-NULL tail is a dotted pair (or a closure/promise body)
        head.value = items if tail is None else [*items, (None, tail)]
        head.attrs = attrs
        return head

    def _bc1(self, reps: list[Any]) -> RObject:
        code = self.item()
        n = self.integer()
        consts = []
        for _ in range(n):
            t = self.integer()
            if t == BCODESXP:
                consts.append(self._bc1(reps))
            elif t in (LANGSXP, LISTSXP, BCREPDEF, BCREPREF, ATTRLANGSXP, ATTRLISTSXP):
                consts.append(self._bclang(t, reps))
            else:
                consts.append(self.item())
        return RObject(BCODESXP, value=(code, consts))

    def _bclang(self, t: int, reps: list[Any]) -> Any:
        if t == BCREPREF:
            return reps[self.integer()]
        if t in (BCREPDEF, LANGSXP, LISTSXP, ATTRLANGSXP, ATTRLISTSXP):
            pos = -1
            if t == BCREPDEF:
                pos = self.integer()
                t = self.integer()
            has_attr = t in (ATTRLANGSXP, ATTRLISTSXP)
            t = LANGSXP if t in (ATTRLANGSXP, LANGSXP) else LISTSXP
            ans = RObject(t)
            if pos >= 0:
                reps[pos] = ans
            if has_attr:
                ans.attrs = _attrs(self.item())
            tag = self.item()
            car = self._bclang(self.integer(), reps)
            cdr = self._bclang(self.integer(), reps)
            items = [(tag.name if isinstance(tag, RObject) else None, car)]
            if isinstance(cdr, RObject) and cdr.type in (LISTSXP, LANGSXP) and cdr is not ans:
                items += list(cdr.value or [])
            ans.value = items
            return ans
        return self.item()


def _na_real() -> float:
    return float(struct.unpack("<d", struct.pack("<Q", _NA_REAL_BITS))[0])


class Latin1Str(str):
    """A CHARSXP marked latin1 whose bytes are not valid UTF-8.

    It reads as its Latin-1 text; :func:`_as_bytes_str` gives R's view of the
    raw bytes (``validUTF8()`` is FALSE), which ``.utf8_repair_df()`` repairs
    and counts.
    """

    __slots__ = ("raw",)
    raw: bytes


def _decode_char(raw: bytes, levs: int) -> str:
    if levs & LATIN1_MASK:
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            out = Latin1Str(raw.decode("latin-1"))
            out.raw = raw
            return out
        return raw.decode("latin-1")
    return raw.decode("utf-8", "surrogateescape")


def _as_bytes_str(v: Any) -> Any:
    """R's byte-level view of a string (invalid UTF-8 kept as surrogate escapes)."""
    if isinstance(v, Latin1Str):
        return v.raw.decode("utf-8", "surrogateescape")
    return v


def _attrs(pl: Any) -> dict[str, Any]:
    if not isinstance(pl, RObject) or pl.type != LISTSXP:
        return {}
    return {tag: val for tag, val in (pl.value or []) if tag is not None}


def _altrep(info: Any, state: Any, attr: Any) -> Any:
    """Rebuild the base ALTREP classes (compact sequences, wrappers, deferred strings)."""
    cls = ""
    if isinstance(info, RObject) and info.value:
        first = info.value[0][1]
        if isinstance(first, RObject):
            cls = first.name or ""
    obj: Any
    if cls == "compact_intseq":
        n, n1, inc = (int(v) for v in state.value[:3])
        obj = RObject(INTSXP, np.arange(n1, n1 + inc * n, inc, dtype=np.int32)[:n])
    elif cls == "compact_realseq":
        n, n1, inc = state.value[:3]
        obj = RObject(REALSXP, n1 + inc * np.arange(int(n), dtype=np.float64))
    elif cls.startswith("wrap_"):
        inner = state.value[0] if isinstance(state, RObject) and state.value else None
        obj = RObject(inner.type, inner.value) if isinstance(inner, RObject) else RObject(NILSXP)
    elif cls == "deferred_string":
        arg = state.value[0][1] if isinstance(state, RObject) and state.value else None
        obj = RObject(STRSXP, _coerce_to_string(arg))
    elif isinstance(state, RObject) and state.type in (INTSXP, REALSXP, STRSXP, LGLSXP, VECSXP):
        obj = RObject(state.type, state.value)
    else:
        obj = RObject(NILSXP)
    obj.attrs = _attrs(attr)
    return obj


def _coerce_to_string(arg: Any) -> list[str | None]:
    from metacheck._r.base import as_character

    if not isinstance(arg, RObject):
        return []
    if arg.type == INTSXP:
        return [None if v == NA_INTEGER else str(int(v)) for v in arg.value]
    if arg.type == REALSXP:
        return [None if _is_na_real(v) else as_character(float(v)) for v in arg.value]
    return []


def _is_na_real(v: float) -> bool:
    return math.isnan(v)


def _decompress(raw: bytes) -> bytes:
    if raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if raw[:3] == b"BZh":
        return bz2.decompress(raw)
    if raw[:6] == b"\xfd7zXZ\x00":
        return lzma.decompress(raw)
    return raw


def _unserialize_py(data: bytes, offset: int = 0, namespaces: list[str] | None = None) -> Any:
    st = _Stream(data, offset, namespaces=namespaces)
    version = st.integer()
    st.integer()  # writer version
    st.integer()  # minimal reader version
    if version == 3:
        n = st.integer()
        st.string(n)  # native encoding
    elif version != 2:
        raise RSerializationError(f"cannot read workspace version {version}")
    return st.item()


try:
    from metacheck.datacheck import _rdata_c  # type: ignore[attr-defined]
except ImportError:  # built without a C compiler: the Python reader
    _rdata_c = None
else:
    _rdata_c.setup(
        RObject,
        Latin1Str,
        _altrep,
        np.empty,
        np.dtype(np.int32),
        np.dtype(np.float64),
        np.dtype(np.complex128),
    )


def rds_reader() -> str:
    """The reader of ``.rds``/``.RData`` files: ``"c"``, or ``"python"`` without the C
    reader or with ``METACHECK_RDS_READER=python``."""
    if _rdata_c is None or (env_get("RDS_READER") or "").strip().lower() == "python":
        return "python"
    return "c"


# a free-threaded build walks the whole heap to freeze it
_PROMOTE = not sysconfig.get_config_var("Py_GIL_DISABLED")
# The objects in the permanent generation when this module was loaded. Python
# 3.12 starts with a few hundred tuples there; more than that later means the
# program froze objects itself (before forking workers, say), and
# gc.unfreeze() would undo that.
_frozen_at_import = gc.get_freeze_count()


@contextlib.contextmanager
def _gc_paused() -> Any:
    """The cyclic collector off while a large object is built.

    A fitted model is about a million new lists, tuples and objects, none of
    them garbage. The collector would walk them again and again while they are
    built, and then once per generation as soon as it is back on (half a second
    for one model). So they go straight to the oldest generation instead
    (``gc.freeze()`` and ``gc.unfreeze()``, as mypy does after it has built its
    trees), where only a full collection looks at them, unless the program
    froze objects itself.
    """
    global _frozen_at_import
    was = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if _PROMOTE and gc.get_freeze_count() <= _frozen_at_import:
            gc.freeze()
            gc.unfreeze()
            _frozen_at_import = 0
        if was:
            gc.enable()


def _unserialize(data: bytes, offset: int = 0, namespaces: list[str] | None = None) -> Any:
    with _gc_paused():
        if data[offset : offset + 2] in (b"X\n", b"B\n") and rds_reader() == "c":
            try:
                if namespaces is None:
                    return _rdata_c.unserialize(data, offset)
                return _rdata_c.unserialize(data, offset, namespaces)
            except Exception:  # the Python reader decides, with R's message
                if namespaces is not None:
                    namespaces.clear()
        return _unserialize_py(data, offset, namespaces=namespaces)


def read_rds(path: str | Path, *, namespaces: list[str] | None = None) -> Any:
    """``readRDS(path)``: the deserialized object.

    When *namespaces* (a list) is given, every ``NAMESPACESXP`` package name
    encountered in the stream is appended to it.
    """
    return _unserialize(_decompress(Path(path).read_bytes()), namespaces=namespaces)


def read_rdata(path: str | Path) -> list[tuple[str, Any]]:
    """The ``(name, object)`` pairs of an ``.RData``/``.rda`` file, in saved order."""
    data = _decompress(Path(path).read_bytes())
    magic = data[:5]
    if magic not in (b"RDX2\n", b"RDX3\n", b"RDB2\n", b"RDB3\n", b"RDA2\n", b"RDA3\n"):
        raise RSerializationError("bad restore file magic number (file may be corrupted)")
    obj = _unserialize(data, 5)
    if not isinstance(obj, RObject) or obj.type != LISTSXP:
        return []
    return [(tag or "", val) for tag, val in obj.value or []]


# -----------------------------------------------------------------------------
# load() into new.env() and as.list() of it
# -----------------------------------------------------------------------------


def _pjw_hash(name: str) -> int:
    """R_Newhashpjw() over the symbol's bytes (C ``char`` is signed)."""
    h = 0
    for b in name.encode("utf-8", "surrogateescape"):
        c = b - 256 if b > 127 else b
        h = ((h << 4) + c) & 0xFFFFFFFF
        g = h & 0xF0000000
        if g:
            h ^= g >> 24
            h ^= g
    return h


def env_binding_order(names: list[str], size: int = 29) -> list[str]:
    """The order ``as.list(e)`` lists bindings defined, in order, into ``new.env()``.

    Emulates R's hashed environment: new bindings are consed onto the front of
    their bucket's chain, the table grows by 1.2 once more than 85% of it is
    "used" (HASHPRI counts every new binding) and ``as.list`` walks the buckets
    in index order.
    """
    table: list[list[str]] = [[] for _ in range(size)]
    pri = 0
    for name in names:
        bucket = table[_pjw_hash(name) % len(table)]
        if name in bucket:
            continue
        bucket.insert(0, name)
        pri += 1
        if pri > len(table) * 0.85:
            new_size = 1 + int(len(table) * 1.2)
            new_table: list[list[str]] = [[] for _ in range(new_size)]
            pri = 0
            for chain in table:
                for nm in chain:
                    nb = new_table[_pjw_hash(nm) % new_size]
                    if not nb:
                        pri += 1
                    nb.insert(0, nm)
            table = new_table
    return [nm for chain in table for nm in chain]


def is_data_frame(obj: Any) -> bool:
    return isinstance(obj, RObject) and obj.type == VECSXP and "data.frame" in obj.classes


def workspace_first_data_frame(path: str | Path) -> RObject | None:
    """``Filter(is.data.frame, as.list(e))[[1]]`` after ``load(path, envir = e)``."""
    objects = read_rdata(path)
    values = dict(objects)
    for name in env_binding_order([n for n, _ in objects]):
        if name.startswith("."):
            continue
        obj = values[name]
        if isinstance(obj, RObject) and is_data_frame(obj):
            return obj
    return None


def workspace_largest_data_frame(path: str | Path) -> RObject | None:
    """The data frame with the most cells of an ``.RData`` workspace (of equal ones the
    first by name), as ``.read_rdata_isolated()`` chooses it: the objects of a workspace
    have no fixed order, so the first one could be a two-row codebook beside the data.
    """
    from metacheck._r.base import r_sort_key

    frames = [
        (name, obj)
        for name, obj in read_rdata(path)
        if not name.startswith(".") and isinstance(obj, RObject) and is_data_frame(obj)
    ]
    if not frames:
        return None
    size = {name: float(_nrow(obj)) * len(obj.value or []) for name, obj in frames}
    return min(frames, key=lambda f: (-size[f[0]], r_sort_key(f[0])))[1]


# -----------------------------------------------------------------------------
# data.frame -> pandas
# -----------------------------------------------------------------------------


def _row_names_len(rn: Any) -> int:
    """R's ``length(attr(x, "row.names"))``, decoding compact ``[NA_INTEGER, -N]``."""
    if not isinstance(rn, RObject) or rn.value is None:
        return 0
    if rn.type == INTSXP and len(rn.value) == 2 and int(rn.value[0]) == NA_INTEGER:
        n_val = int(rn.value[1])
        return 0 if n_val == NA_INTEGER else abs(n_val)
    return len(rn.value)


def _nrow(df: RObject) -> int:
    rn = df.attr("row.names")
    if isinstance(rn, RObject):
        return _row_names_len(rn)
    cols = df.value or []
    return len(cols[0]) if cols and isinstance(cols[0], RObject) else 0


def _strvec(obj: Any) -> list[str | None]:
    if isinstance(obj, RObject) and obj.type == STRSXP:
        return list(obj.value)
    return []


def _attr_value(obj: Any, pairs: bool = False) -> Any:
    """A column attribute in plain Python (named vectors become dicts).

    With *pairs* a named vector becomes a list of ``(name, value)`` pairs,
    which keeps repeated names (haven ``labels``: ``c(Missing = -9, Missing = -8)``).
    """
    if not isinstance(obj, RObject):
        return obj
    names = _strvec(obj.attr("names"))
    if obj.type in (INTSXP, LGLSXP):
        vals: list[Any] = [None if v == NA_INTEGER else int(v) for v in obj.value]
        if obj.type == LGLSXP:
            vals = [None if v is None else bool(v) for v in vals]
    elif obj.type == REALSXP:
        vals = [None if _is_r_na(v) else float(v) for v in obj.value]
    elif obj.type == STRSXP:
        vals = list(obj.value)
    else:
        return None
    if names and len(names) == len(vals):
        if pairs:
            return [("" if n is None else n, v) for n, v in zip(names, vals, strict=True)]
        return {("" if n is None else n): v for n, v in zip(names, vals, strict=True)}
    return vals[0] if len(vals) == 1 else vals


def _is_r_na(v: float) -> bool:
    return math.isnan(v)


_KEPT_ATTRS = ("label", "labels", "na_values", "na_range", "format.spss", "format.stata",
               "format.sas", "display_width", "class", "levels", "tzone", "units")  # fmt: skip

# Classes whose ``[`` method is vctrs::vec_slice(), which keeps every attribute.
_VCTRS_CLASSES = frozenset({"vctrs_vctr", "vctrs_rcrd", "vctrs_list_of"})
# Base R ``[`` methods and the attributes each carries over to the subset.
_BASE_SUBSET_KEEPS: dict[str, tuple[str, ...]] = {
    "factor": ("class", "levels"),
    "Date": ("class",),
    "POSIXct": ("class", "tzone"),
    "difftime": ("class", "units"),
    "AsIs": ("class",),
    "noquote": ("class",),
    "numeric_version": ("class",),
    "roman": ("class",),
    "octmode": ("class",),
    "hexmode": ("class",),
}


def _attrs_after_subset(attrs: dict[str, Any], classes: list[str], vctrs: bool) -> dict[str, Any]:
    """The attributes a column keeps through ``[.data.frame`` (``xj[i]``).

    S3 dispatch picks the first class with a ``[`` method; without one the
    default method keeps no attributes at all (so an unclassed column's
    ``label``, or bit64's ``integer64`` class when bit64 is not loaded, is
    lost). *vctrs* says whether the vctrs namespace is loaded in the R session
    (it is once haven, readxl or readODS have been used).
    """
    for cl in classes:
        if vctrs and cl in _VCTRS_CLASSES:
            return dict(attrs)
        keep = _BASE_SUBSET_KEEPS.get(cl)
        if keep is not None:
            return {k: v for k, v in attrs.items() if k in keep}
    return {}


# The classes of a column that data_check reads as they are: base R's factors, dates and
# times, and haven's labelled values (with the classes these build on).
_PLAIN_COLUMN_CLASSES = frozenset({
    "factor", "ordered", "Date", "POSIXct", "POSIXt", "difftime", "hms",
    "haven_labelled", "haven_labelled_spss", "labelled", "vctrs_vctr",
    "double", "integer", "character", "logical", "numeric",
})  # fmt: skip


def _plain_column_attrs(kept: dict[str, Any], classes: list[str]) -> dict[str, Any]:
    """The attributes of a column of an .rds or .RData table as plain values (``.plain_column()``).

    A table from such a file can hold a table made by any R package, with that package's classes
    still attached (loo's model comparison, a data.table date column, a marginaleffects table
    carrying its fitted model: PsyArXiv nm3wd_v1, v2x3b_v4, c3skb_v4), and what data_check does
    later acts on those classes. A column without a class, or with only classes of
    ``_PLAIN_COLUMN_CLASSES``, keeps its attributes. A date or time of another package's class
    becomes R's own (data.table's ``IDate`` a ``Date``), a factor keeps its levels, and any other
    column becomes its plain values; the column's label is kept (metacheck 0.4.4.15).
    """
    if not classes or all(c in _PLAIN_COLUMN_CLASSES for c in classes):
        return kept
    out: dict[str, Any] = {}
    if "POSIXct" in classes or "POSIXlt" in classes:
        out["class"] = ["POSIXct", "POSIXt"]
        if "tzone" in kept:
            out["tzone"] = kept["tzone"]
    elif "Date" in classes:
        out["class"] = ["Date"]
    elif "factor" in classes:
        out["class"] = ["ordered", "factor"] if "ordered" in classes else ["factor"]
    if "label" in kept:
        out["label"] = kept["label"]
    return out


def _is_flattened(col: RObject) -> bool:
    """Columns ``.utf8_repair_df()`` renders as text (data frames, matrices, lists)."""
    if col.type in (VECSXP, EXPRSXP):
        return True
    dim = col.attr("dim")
    return isinstance(dim, RObject) and len(dim.value) == 2


def _masked_ints(v: np.ndarray, na: int) -> pd.arrays.IntegerArray:
    """An ``Int64`` array of R integers, *na* (R's NA) missing."""
    mask = v == na
    values = v.astype(np.int64)
    values[mask] = 1  # what pandas stores under the mask
    return pd.arrays.IntegerArray(values, mask)


# the days since 1970-01-01 a datetime.date can hold (years 1 to 9999)
_DATE_DAYS = (
    (dt.date.min - dt.date(1970, 1, 1)).days,
    (dt.date.max - dt.date(1970, 1, 1)).days,
)


def _r_days(v: np.ndarray, t: int) -> np.ndarray:
    """The days of an R ``Date`` vector as doubles (an integer one's NA as NaN)."""
    if t == INTSXP:
        return np.where(v == NA_INTEGER, np.nan, v.astype(np.float64))
    return v.astype(np.float64)


def _r_dates(days: np.ndarray) -> np.ndarray:
    """R's ``Date`` values as ``datetime.date`` objects (``None`` for NA and infinities)."""
    finite = np.isfinite(days)
    whole = np.floor(days[finite])
    if whole.size and (whole.min() < _DATE_DAYS[0] or whole.max() > _DATE_DAYS[1]):
        # out of datetime.date's range: its error
        return np.array(
            [
                None
                if not math.isfinite(d)
                else dt.date(1970, 1, 1) + dt.timedelta(days=math.floor(d))
                for d in days
            ],
            dtype=object,
        )
    out = np.full(len(days), None, dtype=object)
    out[finite] = whole.astype(np.int64).astype("datetime64[D]").astype(object)
    return out


def _column_to_pandas(col: Any, n: int) -> pd.Series:
    if not isinstance(col, RObject):
        return pd.Series([None] * n, dtype=object)
    classes = col.classes
    v = col.value
    t = col.type
    if t == VECSXP and "data.frame" in classes:
        return pd.Series(_flatten_df_column(col, n), dtype=RAW_STRING)
    dim = col.attr("dim")
    if isinstance(dim, RObject) and len(dim.value) == 2 and t != VECSXP:
        return pd.Series(_flatten_matrix(col), dtype=RAW_STRING)
    if t == INTSXP and "factor" in classes:
        levels = [_as_bytes_str(x) for x in _strvec(col.attr("levels"))]
        cats = list(dict.fromkeys(levels))
        position = {lv: i for i, lv in enumerate(cats)}
        mapping = np.array([position[lv] for lv in levels], dtype=np.int64)
        codes = v.astype(np.int64) - 1  # NA and codes below 1 are missing
        known = codes >= 0
        if known.any() and codes[known].max() >= len(mapping):
            raise IndexError("list index out of range")
        mapped = np.full(len(codes), -1, dtype=np.int64)
        mapped[known] = mapping[codes[known]]
        return pd.Series(
            pd.Categorical.from_codes(
                mapped,
                categories=cats,  # type: ignore[call-overload]
                ordered="ordered" in classes,
            )
        )
    if t in (INTSXP, REALSXP) and "Date" in classes:
        return pd.Series(_r_dates(_r_days(v, t)), dtype=object)
    if t in (INTSXP, REALSXP) and "POSIXct" in classes:
        secs = pd.Series(
            np.where(v == NA_INTEGER, np.nan, v) if t == INTSXP else v, dtype="float64"
        )
        from metacheck.datacheck._files_time import posixct_series

        out = posixct_series(secs)
        tz = _strvec(col.attr("tzone"))
        if tz and tz[0] not in (None, "", "UTC", "GMT"):
            with contextlib.suppress(Exception):  # unknown zones stay in UTC
                out = out.dt.tz_convert(tz[0])
        return out
    if t == REALSXP and "integer64" in classes:
        return pd.Series(_masked_ints(v.view(np.int64), -(2**63)))
    if t == LGLSXP:
        na = v == NA_INTEGER
        values = v != 0
        values[na] = False  # what pandas stores under the mask
        return pd.Series(pd.arrays.BooleanArray(values, na))
    if t == INTSXP:
        return pd.Series(_masked_ints(v, NA_INTEGER))
    if t == REALSXP:
        return pd.Series(np.asarray(v, dtype=np.float64), dtype="float64")
    if t == CPLXSXP:
        return pd.Series(v, dtype=complex)
    if t == STRSXP:
        if Latin1Str in set(map(type, v)):
            v = [_as_bytes_str(x) for x in v]
        return pd.Series(v, dtype=RAW_STRING)
    if t in (VECSXP, EXPRSXP):
        return pd.Series([_flatten_list_cell(e, 20) for e in v], dtype=RAW_STRING)
    if t == RAWSXP:
        return pd.Series([f"{b:02x}" for b in v], dtype="string")
    return pd.Series([None] * n, dtype=object)


def posixct_as_character(ts: Any) -> str | None:
    """R's ``as.character.POSIXt()`` of one time (in its own time zone).

    Midnight is the date alone; otherwise ``H:M:S`` with the seconds rounded to
    6 digits and printed as R prints numbers (``"10:00:00.5"``).
    """
    from metacheck._r.base import as_character, r_round

    if ts is None or ts is pd.NaT or (isinstance(ts, float) and math.isnan(ts)):
        return None
    ts = pd.Timestamp(ts)
    day = f"{ts.year:d}-{ts.month:02d}-{ts.day:02d}"
    sec = ts.second + ts.microsecond / 1e6 + ts.nanosecond / 1e9
    if ts.hour == 0 and ts.minute == 0 and sec == 0:
        return day
    s = float(r_round(sec, 6))
    sch = ("0" if s < 10 else "") + (as_character(s) or "")
    return f"{day} {ts.hour:02d}:{ts.minute:02d}:{sch}"


def _as_character_vec(obj: Any) -> list[str | None]:
    """``as.character()`` of an atomic R vector (factor labels, dates, times, numbers)."""
    from metacheck._r.base import as_character

    if not isinstance(obj, RObject):
        return []
    t, v, classes = obj.type, obj.value, obj.classes
    if t in (INTSXP, REALSXP) and "POSIXct" in classes:
        return [posixct_as_character(x) for x in _column_to_pandas(obj, len(v)).tolist()]
    if t == INTSXP and "factor" in classes:
        levels = _strvec(obj.attr("levels"))
        return [None if x == NA_INTEGER else levels[x - 1] for x in v.tolist()]
    if t in (INTSXP, REALSXP) and "Date" in classes:
        return [None if d is None else d.isoformat() for d in _r_dates(_r_days(v, t))]
    if t == LGLSXP:
        return [None if x == NA_INTEGER else ("TRUE" if x else "FALSE") for x in v.tolist()]
    if t == INTSXP:
        return [None if x == NA_INTEGER else str(x) for x in v.tolist()]
    if t == REALSXP:
        return [None if math.isnan(x) and _is_na_bits(x) else as_character(x) for x in v.tolist()]
    if t == STRSXP:
        return list(v)
    if t == CPLXSXP:
        return [_complex_as_character(complex(x)) for x in v.tolist()]
    return []


def _complex_as_character(z: complex) -> str | None:
    """R's ``as.character()`` of a complex number (``0+1i``)."""
    from metacheck._r.base import as_character

    if math.isnan(z.real) or math.isnan(z.imag):
        return None
    sign = "-" if z.imag < 0 else "+"
    return f"{as_character(z.real)}{sign}{as_character(abs(z.imag))}i"


def _is_na_bits(x: float) -> bool:
    return math.isnan(x)


def _unlist(obj: Any) -> list[str | None]:
    """``unlist(obj)`` coerced to character (as ``paste()`` then sees it)."""
    if obj is None:
        return []
    if isinstance(obj, RObject) and obj.type in (VECSXP, EXPRSXP):
        leaves = [x for x in (obj.value or []) if x is not None]
        types = {x.type for x in leaves if isinstance(x, RObject)}
        # coercion hierarchy: logical < integer < double < character
        if (
            types
            and types <= {LGLSXP, INTSXP, REALSXP}
            and not any("factor" in x.classes for x in leaves if isinstance(x, RObject))
        ):
            top = REALSXP if REALSXP in types else INTSXP if INTSXP in types else LGLSXP
            out: list[str | None] = []
            for x in leaves:
                vals = x.value.tolist()
                for val in vals:
                    if x.type != REALSXP and val == NA_INTEGER:
                        out.append(None)
                    elif top == LGLSXP:
                        out.append("TRUE" if val else "FALSE")
                    else:
                        out.extend(_as_character_vec(RObject(REALSXP if top == REALSXP else INTSXP,
                                                             np.array([val]))))  # fmt: skip
            return out
        res: list[str | None] = []
        for x in leaves:
            res.extend(_unlist(x))
        return res
    return _as_character_vec(obj)


def _flatten_list_cell(e: Any, limit: int) -> str:
    items = _unlist(e)[:limit]
    return "; ".join("NA" if s is None else s for s in items)


def _flatten_df_column(col: RObject, n: int) -> list[str]:
    """.utf8_repair_df()'s text rendering of a data-frame column."""
    names = _strvec(col.attr("names"))
    parts: list[list[str]] = []
    for k, sub in zip(names, col.value or [], strict=False):
        if isinstance(sub, RObject) and sub.type == VECSXP:
            if "data.frame" in sub.classes:
                rows = []
                for i in range(n):
                    leaves: list[str | None] = []
                    for c in sub.value or []:
                        leaves.extend(_unlist(_slice(c, i)))
                    rows.append(",".join("NA" if s is None else s for s in leaves[:10]))
            else:
                rows = [
                    ",".join("NA" if s is None else s for s in _unlist(e)[:10])
                    for e in (sub.value or [])
                ]
        else:
            rows = ["NA" if s is None else s for s in _as_character_vec(sub)]
        parts.append([f"{k}={r}" for r in rows])
    return ["; ".join(p[i] for p in parts) for i in range(n)] if parts else [""] * n


def _slice(obj: Any, i: int) -> Any:
    if isinstance(obj, RObject) and obj.type in (LGLSXP, INTSXP, REALSXP, CPLXSXP, STRSXP):
        return RObject(obj.type, obj.value[i : i + 1], dict(obj.attrs))
    if isinstance(obj, RObject) and obj.type == VECSXP:
        return obj.value[i] if i < len(obj.value) else None
    return obj


def _flatten_matrix(col: RObject) -> list[str]:
    nrow, ncol = (int(x) for x in col.attr("dim").value[:2])
    vals = _as_character_vec(RObject(col.type, col.value, {}))
    out = []
    for i in range(nrow):
        row = [vals[i + j * nrow] for j in range(ncol)]
        out.append("; ".join("NA" if s is None else s for s in row))
    return out


def _s4_class(col: Any) -> tuple[str, str] | None:
    """``(class, package)`` of a column of a formal (S4) class, else ``None``.

    Both the Python and C deserializers preserve the R S4 header flag on
    ``RObject.is_s4`` (matching R's ``isS4()``). The class's ``package``
    attribute is used only to name the package in the warning; it is empty
    where the class names none.
    """
    if not isinstance(col, RObject):
        return None
    if not (col.is_s4 or col.type == OBJSXP):
        return None
    cls = col.attrs.get("class")
    pkg = cls.attrs.get("package") if isinstance(cls, RObject) else None
    names = col.classes
    pk = _strvec(pkg) if pkg is not None else []
    return (names[0] if names else "", (pk[0] or "") if pk else "")


_S4_PLAIN = (LGLSXP, INTSXP, REALSXP, CPLXSXP, STRSXP, RAWSXP)


def _plain_s4_columns(cols: list[Any], names: list[str | None], n: int) -> dict[str, str]:
    """``.plain_s4_columns()``: each S4 column is replaced by its plain stored values.

    A column of a formal class (lubridate's periods and durations) cannot be used without
    the package that defines it. Its values without attributes stay when they are atomic and
    as many as there are rows, else the column is ``NA``. Returns column name -> ``"Period,
    from the R package lubridate"`` for the columns replaced; *cols* is changed in place.
    """
    conv: dict[str, str] = {}
    for j, col in enumerate(cols):
        found = _s4_class(col)
        if found is None:
            continue
        cl, pkg = found
        if col.type in _S4_PLAIN and col.value is not None and len(col.value) == n:
            cols[j] = RObject(col.type, col.value)
        else:
            cols[j] = RObject(LGLSXP, np.full(n, NA_INTEGER, dtype=np.int32))
        nm = names[j] if j < len(names) else None
        conv["" if nm is None else nm] = f"{cl}, from the R package {pkg or 'that defines it'}"
    return conv


def r_frame_to_pandas(
    df: RObject,
    n_rows: float = math.inf,
    subset: bool = True,
    vctrs: bool = True,
    plain: bool = False,
) -> pd.DataFrame:
    """Convert a deserialized data frame to pandas (``head(df, n_rows)``).

    Column attributes that matter downstream (haven labels, formats, classes)
    are kept in ``attrs["col_attrs"]``. With *subset* the columns go through
    ``head()``'s ``[`` as in R, which drops the attributes of classes without a
    ``[`` method (see :func:`_attrs_after_subset`); *vctrs* says whether the
    vctrs methods are available. With *plain* the table is a plain data frame as
    ``.plain_table()`` makes of a table from an .rds or .RData file: a column of another
    package's class loses it (see :func:`_plain_column_attrs`). Data-frame, matrix and list columns are
    flattened to text (as ``.utf8_repair_df()`` does) and keep no attributes.
    """
    n = _nrow(df)
    names = _strvec(df.attr("names"))
    cols = list(df.value or [])
    names = (names + [""] * len(cols))[: len(cols)]
    s4_converted = _plain_s4_columns(cols, names, n)
    keep = n if not math.isfinite(n_rows) else max(0, min(n, int(n_rows)))
    series = []
    per: list[dict[str, Any] | None] = []
    for col in cols:
        s = _column_to_pandas(col, n)
        series.append(s.iloc[:keep].reset_index(drop=True))
        if isinstance(col, RObject) and not _is_flattened(col):
            kept = {
                a: _attr_value(col.attrs[a], pairs=a == "labels")
                for a in _KEPT_ATTRS
                if a in col.attrs
            }
            if subset:
                kept = _attrs_after_subset(kept, col.classes, vctrs)
            kept.pop("levels", None)
            if plain:
                kept = _plain_column_attrs(kept, col.classes)
            per.append(kept)
        else:
            per.append(None)
    out = pd.DataFrame(dict(enumerate(series))) if series else pd.DataFrame(index=range(keep))
    out.columns = pd.Index(["" if nm is None else nm for nm in names], dtype=object)
    from metacheck.datacheck._colattrs import ColAttrs

    # keyed by name (a repeated name: its first column) and by position
    col_attrs = ColAttrs(list(out.columns), per)
    if col_attrs.any():
        out.attrs["col_attrs"] = col_attrs
    if s4_converted:
        out.attrs["s4_converted"] = s4_converted
    return out
