"""Tests for opt-in CamelCase component matching, exclusions, and match evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from metacheck.datapackage import open_package
from metacheck.datapackage.docs import _decamel, check_docs


def _catalogue(*, split_camel: bool) -> dict[str, Any]:
    return {
        "name": "Test catalogue",
        "source": "",
        "split_camel": split_camel,
        "components": [
            {
                "id": "raw_data",
                "title": "Raw data",
                "group": "Data",
                "required": "recommended",
                "match": {
                    "names": [r"(?<![a-z])(?:raw|unprocessed)(?![a-z])"],
                    "folders": [r"(?<![a-z])(?:raw|unprocessed)[\s._-]+data(?![a-z])"],
                    "exclude_folders": [r"\bnotes?\b"],
                },
            },
            {
                "id": "processed_data",
                "title": "Processed data",
                "group": "Data",
                "required": "recommended",
                "match": {
                    "names": [r"(?<![a-z])processed(?![a-z])"],
                    "folders": [r"(?<![a-z])processed[\s._-]+data(?![a-z])"],
                },
            },
            {
                "id": "code",
                "title": "Code",
                "group": "Code",
                "required": "recommended",
                "match": {
                    "exts": ["py", "r"],
                    "names": [r"(?<![a-z])(?:code|scripts?)(?![a-z]).*\.(?:zip|tar|tgz|gz|xz)$"],
                    "exclude_names": [r"(?<![a-z])no[\s._-]*code(?![a-z])", r"code[\s._-]*book"],
                    "folders": [r"(?<![a-z])(?:code|scripts?)(?![a-z])"],
                    "exclude_folders": [r"\bcode\s+of\s+conduct\b"],
                },
            },
        ],
    }


def test_decamel_splits_word_boundaries_while_keeping_bound_prefixes() -> None:
    assert _decamel("ProcessedData.csv") == "Processed Data.csv"
    assert _decamel("SpecimIQ-1.0.0-rawData.zip") == "Specim IQ-1.0.0-raw Data.zip"
    assert _decamel("XMLParser.py") == "XML Parser.py"
    # Bound prefixes stay attached so UnProcessed / NonProcessed / PreProcessed never turn into Processed
    assert _decamel("UnProcessedData.csv") == "UnProcessed Data.csv"
    assert _decamel("NonProcessedData.csv") == "NonProcessed Data.csv"
    assert _decamel("PreProcessedData.csv") == "PreProcessed Data.csv"
    assert _decamel("DeIdentifiedData.csv") == "DeIdentified Data.csv"


def test_split_camel_is_opt_in_and_preserves_literal_catalogue_semantics(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir()
    (pkg_dir / "ProcessedData.csv").write_text("a\n1\n", encoding="utf-8")

    with open_package(pkg_dir) as pkg:
        # Default (split_camel=False): literal regex with (?![a-z]) does not match CamelCase
        res_off = check_docs(pkg, components=_catalogue(split_camel=False))
        status_off = res_off.components.set_index("id")["status"].to_dict()
        assert status_off["processed_data"] == "warn"

        # Opt-in (split_camel=True): matches ProcessedData.csv and records exact match reason
        res_on = check_docs(pkg, components=_catalogue(split_camel=True))
        status_on = res_on.components.set_index("id")["status"].to_dict()
        assert status_on["processed_data"] == "pass"
        assert res_on.component_evidence["processed_data"] == {"ProcessedData.csv": ("name",)}


def test_unprocessed_and_excluded_paths_do_not_trigger_false_positives(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "negatives"
    (pkg_dir / "code of conduct").mkdir(parents=True)
    (pkg_dir / "code of conduct" / "policy.pdf").write_bytes(b"%PDF-1.4\n")
    (pkg_dir / "raw data notes").mkdir(parents=True)
    (pkg_dir / "raw data notes" / "description.txt").write_text("notes\n", encoding="utf-8")
    (pkg_dir / "UnProcessedData.csv").write_text("a\n1\n", encoding="utf-8")
    (pkg_dir / "NoCode.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    with open_package(pkg_dir) as pkg:
        res = check_docs(pkg, components=_catalogue(split_camel=True))
        by_id = res.components.set_index("id")
        # UnProcessedData.csv matches raw_data ONLY, NOT processed_data
        assert by_id.loc["raw_data", "files"] == "UnProcessedData.csv"
        assert by_id.loc["processed_data", "n_files"] == 0
        # raw data notes/description.txt excluded by exclude_folders
        assert "description.txt" not in by_id.loc["raw_data", "files"]
        # NoCode.zip and code of conduct/policy.pdf excluded from code
        assert by_id.loc["code", "n_files"] == 0
        assert res.component_evidence["raw_data"] == {"UnProcessedData.csv": ("name",)}


def test_decamel_preserves_uppercase_and_chained_bound_prefixes() -> None:
    assert _decamel("UNProcessedData.csv") == "UNProcessed Data.csv"
    assert _decamel("NONProcessedData.csv") == "NONProcessed Data.csv"
    assert _decamel("UnPROCESSEDData.csv") == "UnPROCESSED Data.csv"
    assert _decamel("UnPreProcessedData.csv") == "UnPreProcessed Data.csv"
    assert _decamel("HTMLParser.py") == "HTML Parser.py"


def test_component_spec_keeps_positional_argument_compatibility() -> None:
    from metacheck.datapackage.docs import ComponentSpec

    spec = ComponentSpec("python", "Python", "", "", "always", (), (), (), frozenset(["py"]))
    assert spec.exts == frozenset(["py"])
    assert spec.exclude_names == ()
    assert spec.split_camel is False


def test_folder_and_data_type_evidence_are_both_recorded(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "code_dir"
    (pkg_dir / "code").mkdir(parents=True)
    (pkg_dir / "code" / "myscript.js").write_text("console.log(1);\n", encoding="utf-8")
    cat = {
        "components": [
            {
                "id": "code",
                "title": "Code",
                "required": "recommended",
                "match": {"data_type": ["code"], "folders": ["^code$"]},
            }
        ]
    }
    with open_package(pkg_dir) as pkg:
        res = check_docs(pkg, components=cat)
        assert set(res.component_evidence["code"]["code/myscript.js"]) == {"folder", "data_type"}
