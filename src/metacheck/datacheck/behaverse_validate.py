"""Check a Behaverse ``trial`` document against its schema (port of ``R/behaverse-validate.R``).

The schema of the Behaverse data model for trials is bundled as a file (version 26.0608; see
``resources/schema/behaverse-trial-PROVENANCE.md``). It is read, not run by a JSON Schema
library: :func:`behaverse_validate` checks the required fields and the types that it declares.
"""

from __future__ import annotations

import functools
import numbers
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from metacheck._r import plural
from metacheck._values import is_missing

__all__ = ["BehaverseValidation", "behaverse_validate"]

_SCHEMA_FILE = "behaverse-trial-v26.0608.json"


class BehaverseValidation(dict[str, Any]):
    """The result of :func:`behaverse_validate`: ``valid``, ``issues`` and ``summary``."""

    def __repr__(self) -> str:
        """A short report; an issue that several rows have is listed once."""
        n_errors, n_warnings = self["summary"]["n_errors"], self["summary"]["n_warnings"]
        head = (
            f"{'✓ VALID' if self['valid'] else '✗ INVALID'} Behaverse trial document "
            f"({n_errors} error{plural(n_errors)}, {n_warnings} warning{plural(n_warnings)})"
        )
        marks = {"error": "  [ERROR]  ", "warning": "  [warn]   "}
        lines = [f"{marks[i['severity']]}{i['code']}: {i['reason']}" for i in self["issues"]]
        return "\n".join([head, *dict.fromkeys(lines)])


def behaverse_validate(doc: Mapping[str, Any] | str | os.PathLike[str]) -> BehaverseValidation:
    """Check a Behaverse ``TrialData`` document (port of ``behaverse_validate()``).

    *doc* maps table names to lists of rows, as :func:`~metacheck.convert_behaverse` returns it
    (``{"Instrument": [{...}], "Response": [{...}, ...]}``), or is the path of a JSON file or a
    JSON string. In each table of the schema, every row must have the required fields, and each
    value the type that the schema declares (``None`` where it allows ``null``). Tables and
    fields the schema does not know are ignored.

    Returns a dict that prints as a short report: ``valid``; ``issues``, a list of dicts with
    ``code``, ``severity``, ``reason`` and ``table``; and ``summary``, with ``n_errors``,
    ``n_warnings`` and ``n_tables`` (the number of tables with an issue).
    """
    if isinstance(doc, str | os.PathLike):
        try:
            doc = _read_json(doc)
        except ValueError:
            return _result([_issue("JsonInvalid", "Input is not valid JSON.")])
    if not isinstance(doc, Mapping) or not any(doc):
        reason = "A TrialData document must be a named list of tables (e.g. Response)."
        return _result([_issue("TrialDataInvalid", reason)])

    issues: list[dict[str, Any]] = []
    for table, rows in doc.items():
        if table not in _classes() or rows is None:  # the schema allows null for a table
            continue
        if not isinstance(rows, list | tuple) or not all(isinstance(r, Mapping) for r in rows):
            reason = f'Table "{table}" must be an array of row objects.'
            issues.append(_issue("TableNotArray", reason, table))
            continue
        required = _classes()[table]["required"]
        types = field_types(table)
        for row in rows:
            missing = [f for f in required if row.get(f) is None]
            if missing:
                reason = (
                    f'Table "{table}": row missing required field{plural(len(missing))} '
                    f"{', '.join(missing)}."
                )
                issues.append(_issue("RequiredFieldMissing", reason, table))
            for field, value in row.items():
                expected = types.get(field)
                if expected and not _has_type(value, expected):
                    reason = (
                        f'Table "{table}": field "{field}" has the wrong type '
                        f"(expected {'/'.join(expected)})."
                    )
                    issues.append(_issue("FieldTypeMismatch", reason, table))
    return _result(issues)


@functools.cache
def _classes() -> dict[str, Any]:
    """The tables of a trial document and their fields, from the bundled schema."""
    from metacheck.papers.schema import _read_schema

    definitions = _read_schema(_SCHEMA_FILE)["$defs"]
    return {name: definitions[name] for name in definitions["TrialData"]["properties"]}


@functools.cache
def field_types(table: str) -> dict[str, tuple[str, ...]]:
    """The JSON types that the schema allows for each field of a table (``()``: any)."""
    out = {}
    for field, declared in _classes()[table]["properties"].items():
        types = declared.get("type", ())
        out[field] = (types,) if isinstance(types, str) else tuple(types)
    return out


def _is_number(x: Any) -> bool:
    return isinstance(x, numbers.Real) and not isinstance(x, bool)


_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "string": lambda x: isinstance(x, str),
    "integer": lambda x: _is_number(x) and x % 1 == 0,
    "number": _is_number,
    "boolean": lambda x: isinstance(x, bool),
    "array": lambda x: isinstance(x, list | tuple),
    "object": lambda x: isinstance(x, Mapping),
    "null": lambda _: False,
}


def _has_type(value: Any, types: tuple[str, ...]) -> bool:
    if is_missing(value):
        return "null" in types
    return any(_TYPE_CHECKS[t](value) for t in types)


def _read_json(source: str | os.PathLike[str]) -> Any:
    """The JSON in a file, or in *source* itself when it names no file."""
    from metacheck import _json

    if os.path.isfile(source):
        return _json.loads(Path(source).read_bytes())
    return _json.loads(os.fspath(source))


def _issue(code: str, reason: str, table: str | None = None) -> dict[str, Any]:
    return {"code": code, "severity": "error", "reason": reason, "table": table}


def _result(issues: list[dict[str, Any]]) -> BehaverseValidation:
    return BehaverseValidation(
        valid=not issues,
        issues=issues,
        summary={
            "n_errors": len(issues),
            "n_warnings": 0,
            "n_tables": len({i["table"] for i in issues} - {None}),
        },
    )
