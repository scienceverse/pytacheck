"""Generate porting/symbols.json: the canonical Python home of every R function.

Every function defined in upstream/metacheck/R/*.R and inst/modules/*.R is
assigned a Python module and name up front, so code ported in parallel (or by
the upstream-sync agent) imports cross-area helpers from predictable places.

    uv run python scripts/porting_symbols.py

Rules: exported `foo.bar` -> `foo_bar`; internal `.foo` -> `_foo`; the module
comes from FILE_MODULES (line ranges split very large files). Entries from
porting/map/*.toml ([functions]) override the defaults once code exists.
"""

from __future__ import annotations

import json
import keyword
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UP = ROOT / "upstream" / "metacheck"

FILE_MODULES: dict[str, str | list[tuple[int, str]]] = {
    "R/api-keys.R": "metacheck.archives.api_keys",
    "R/app.R": "metacheck.report.app",
    "R/archive-4tu.R": "metacheck.archives.fourtu",
    "R/archive-aspredicted.R": "metacheck.archives.aspredicted",
    "R/archive-ckan.R": "metacheck.archives.ckan",
    "R/archive-cran.R": "metacheck.archives.cran",
    "R/archive-dataone.R": "metacheck.archives.dataone",
    "R/archive-dataverse.R": "metacheck.archives.dataverse",
    "R/archive-dryad.R": "metacheck.archives.dryad",
    "R/archive-dspace7.R": "metacheck.archives.dspace7",
    "R/archive-figshare.R": "metacheck.archives.figshare",
    "R/archive-fsd.R": "metacheck.archives.fsd",
    "R/archive-github.R": "metacheck.archives.github",
    "R/archive-gitlab.R": "metacheck.archives.gitlab",
    "R/archive-icpsr.R": "metacheck.archives.icpsr",
    "R/archive-ldbase.R": "metacheck.archives.ldbase",
    "R/archive-local.R": "metacheck.archives.local",
    "R/archive-mendeley.R": "metacheck.archives.mendeley",
    "R/archive-osf-all.R": "metacheck.archives.osf_all",
    "R/archive-osf-helpers.R": "metacheck.archives.osf_helpers",
    "R/archive-osf-metadata.R": "metacheck.archives.osf_metadata",
    "R/archive-osf.R": "metacheck.archives.osf",
    "R/archive-psycharchives.R": "metacheck.archives.psycharchives",
    "R/archive-registry.R": "metacheck.archives.registry",
    "R/archive-researchbox.R": "metacheck.archives.researchbox",
    "R/archive-reshare.R": "metacheck.archives.reshare",
    "R/archive-seq.R": "metacheck.archives.seq",
    "R/archive-zenodo-upload.R": "metacheck.archives.zenodo_upload",
    "R/archive-zenodo.R": "metacheck.archives.zenodo",
    "R/behaverse-convert.R": "metacheck.datacheck.behaverse",
    "R/behaverse-validate.R": "metacheck.datacheck.behaverse_validate",
    "R/cache.R": "metacheck.archives.cache",
    "R/cap-prompt.R": "metacheck.llm.cap_prompt",
    "R/code_check.R": "metacheck.codecheck.core",
    "R/data-codebooks.R": "metacheck.datacheck._columns_codebook",
    "R/data-columns.R": "metacheck.datacheck.columns",
    "R/data-facets.R": "metacheck.datacheck.columns",
    "R/data-files-classify.R": "metacheck.datacheck.files",
    "R/data-formats-heuristics.R": "metacheck.datacheck.files",
    "R/data-quality.R": "metacheck.datacheck.checks",
    "R/data-read.R": "metacheck.datacheck.files",
    "R/data-study-grouping.R": "metacheck.datacheck.checks",
    "R/data-survey-defs.R": "metacheck.datacheck.columns",
    "R/data_read_file.R": "metacheck.datacheck._read_file",
    "R/data_validate_helpers.R": "metacheck.modules._data_check",
    "R/db-crossref.R": "metacheck.db.crossref",
    "R/db-journals.R": "metacheck.db.journals",
    "R/db-online.R": "metacheck.db.online",
    "R/db-pps.R": "metacheck.db.pps",
    "R/db-pubpeer.R": "metacheck.db.pubpeer",
    "R/db-regcheck.R": "metacheck.db.regcheck",
    "R/db-replications.R": "metacheck.db.replications",
    "R/db-retractionwatch.R": "metacheck.db.retractionwatch",
    "R/db-scienceverse.R": "metacheck.db.scienceverse",
    "R/db-semanticscholar.R": "metacheck.db.semanticscholar",
    "R/doi.R": "metacheck.db.doi",
    "R/emojis.R": "metacheck.report.emojis",
    "R/ethics-statements.R": "metacheck.modules._ethics_statements",
    "R/export-bibr.R": "metacheck.papers.citations",
    "R/extract-tests.R": "metacheck.text.extract_tests",
    "R/fair-repo-metadata.R": "metacheck.fair.metadata",
    "R/fair-repo.R": "metacheck.fair.repo",
    "R/file-naming.R": "metacheck.fileinfo.naming",
    "R/file-share.R": "metacheck.archives.file_share",
    "R/data-source.R": "metacheck.modules._data_source",
    "R/file-tree.R": "metacheck.report.file_tree",
    "R/file_category.R": "metacheck.fileinfo.category",
    "R/file_types.R": "metacheck.fileinfo.types",
    "R/handle-links.R": "metacheck.archives.handle",
    "R/html-output.R": "metacheck.report.html_output",
    "R/http.R": "metacheck.http",
    "R/import-add-xml.R": "metacheck.io.add_xml",
    "R/import-bibr.R": "metacheck.io.bibr_convert",
    "R/import-bibr-corpus.R": "metacheck.io.bibr_corpus",
    "R/import-bibr10.R": "metacheck.io.bibr10",
    "R/import-bibr12.R": "metacheck.io.bibr12",
    "R/import-bits.R": "metacheck.io.xml_formats",
    "R/import-docbook.R": "metacheck.io.xml_formats",
    "R/import-docx-equations.R": "metacheck.io.docx",
    "R/import-docx-footnotes.R": "metacheck.io.docx",
    "R/import-docx-headings.R": "metacheck.io.docx",
    "R/import-docx-refs-citavi.R": "metacheck.io.docx",
    "R/import-docx-refs-endnote.R": "metacheck.io.docx",
    "R/import-docx-refs-extract.R": "metacheck.io.docx",
    "R/import-docx-refs-fallback.R": "metacheck.io.docx",
    "R/import-docx-refs-fields.R": "metacheck.io.docx",
    "R/import-docx-refs-mendeley.R": "metacheck.io.docx",
    "R/import-docx-refs-paperpile.R": "metacheck.io.docx",
    "R/import-docx-refs-word-native.R": "metacheck.io.docx",
    "R/import-docx-refs-zotero.R": "metacheck.io.docx",
    "R/import-docx-refs.R": "metacheck.io.docx",
    "R/import-docx-sections.R": "metacheck.io.docx",
    "R/import-docx-unzip.R": "metacheck.io.docx",
    "R/import-docx-xref.R": "metacheck.io.docx",
    "R/import-docx.R": "metacheck.io.docx",
    "R/import-elsevier.R": "metacheck.io.elsevier",
    "R/import-grobid-bibr12.R": "metacheck.io.grobid_bibr12",
    "R/import-convert.R": "metacheck.io.convert",
    "R/import-grobid.R": "metacheck.io.grobid",
    "R/import-html.R": "metacheck.io.xml_formats",
    "R/import-jats-extras.R": "metacheck.io.jats_extras",
    "R/import-jats.R": "metacheck.io.jats",
    "R/import-office.R": "metacheck.io.docx",
    "R/import-ojs.R": "metacheck.io.xml_formats",
    "R/import-papers.R": "metacheck.io.corpus",
    "R/import-read.R": "metacheck.io.read",
    "R/import-wiley.R": "metacheck.io.wiley",
    "R/import-xml-blocks.R": "metacheck.io.xml_blocks",
    "R/import-xml-generic.R": "metacheck.io.xml_formats",
    "R/import-xml-records.R": "metacheck.io.xml_records",
    "R/import-xml-text.R": "metacheck.io.xml_text",
    "R/iqx.R": "metacheck.datacheck.iqx",
    "R/jasp.R": "metacheck.statout.jasp",
    "R/json-text.R": "metacheck.fair.metadata",
    "R/keys.R": "metacheck.keys",
    "R/llm-cache.R": "metacheck.llm.cache",
    "R/llm.R": "metacheck.llm.core",
    "R/match-reported.R": "metacheck.statout.match_reported",
    "R/match-table.R": "metacheck.statout.match_table",
    "R/mcp.R": "metacheck.mcp",
    "R/memory_guard.R": "metacheck.datacheck._memory_guard",
    "R/metacheck-package.R": "metacheck.config",
    "R/metadata-cache.R": "metacheck.archives.metadata_cache",
    "R/mod-all_urls.R": "metacheck.modules.all_urls",
    "R/mod-bibr-extras.R": "metacheck.modules.author_check",
    "R/mod-codebook_check.R": "metacheck.modules._codebook",
    "R/mod-coi_check.R": "metacheck.modules.coi_check",
    "R/mod-ethics_check.R": "metacheck.modules._ethics_llm",
    "R/mod-funding_check.R": "metacheck.modules._funding",
    "R/mod-marginal.R": "metacheck.modules._marginal",
    "R/mod-open_practices.R": "metacheck.modules.open_practices",
    "R/mod-peer_review.R": "metacheck.modules.peer_review",
    "R/mod-power.R": "metacheck.modules._power",
    "R/mod-prereg_check.R": "metacheck.modules._prereg",
    "R/mod-stat_p_nonsig.R": "metacheck.modules.stat_p_nonsig",
    "R/module-install.R": "metacheck.packs.install",
    "R/module.R": "metacheck.module",
    "R/mplus.R": "metacheck.statout.mplus",
    "R/omv.R": "metacheck.statout.omv",
    "R/paper-extraction.R": "metacheck.papers.extraction",
    "R/paper-type.R": "metacheck.modules._paper_type",
    "R/paper.R": "metacheck.papers",
    "R/peer-review.R": "metacheck.db.peer_review",
    "R/prereg-aea.R": "metacheck.prereg.aea",
    "R/prereg-asr.R": "metacheck.prereg.asr",
    "R/prereg-ctgov.R": "metacheck.prereg.ctgov",
    "R/prereg-ctis.R": "metacheck.prereg.ctis",
    "R/prereg-drks.R": "metacheck.prereg.drks",
    "R/prereg-euctr.R": "metacheck.prereg.euctr",
    "R/prereg-ictrp.R": "metacheck.prereg.ictrp",
    "R/prereg-inplasy.R": "metacheck.prereg.inplasy",
    "R/prereg-isrctn.R": "metacheck.prereg.isrctn",
    "R/prereg-pcte.R": "metacheck.prereg.pcte",
    "R/prereg-prospero.R": "metacheck.prereg.prospero",
    "R/prereg-readers.R": "metacheck.prereg.readers",
    "R/prereg-registries.R": "metacheck.prereg.registries",
    "R/provenance.R": "metacheck.repro.provenance",
    "R/psychds-file-plan.R": "metacheck.datacheck.psychds",
    "R/publisher-supplements.R": "metacheck.archives.supplements",
    "R/r-capture.R": "metacheck.statout.r_capture",
    "R/r-output.R": "metacheck.statout.r_output",
    "R/randomization.R": "metacheck.text.randomization",
    "R/regcheck-local.R": "metacheck.db.regcheck_local",
    "R/repo-archive.R": "metacheck.archives.archive_pack",
    "R/repo-datacite.R": "metacheck.archives.datacite",
    "R/repo-download.R": "metacheck.archives.download",
    "R/repo-file-metadata.R": "metacheck.fair.repo_file_metadata",
    "R/repo-files.R": "metacheck.modules._repo_check",
    "R/repo-info-cache.R": "metacheck.archives.info_cache",
    "R/repo-kind.R": "metacheck.archives.repo_kind",
    "R/repo-link-versions.R": "metacheck.archives.link_versions",
    "R/repo-ownership.R": "metacheck.archives.ownership",
    "R/repo-store.R": "metacheck.archives.store",
    "R/repo-tables.R": "metacheck.archives._repo_tables",
    "R/report-checklist.R": "metacheck.report.checklist",
    "R/report-helpers.R": "metacheck.report.blocks",
    "R/report.R": "metacheck.report.report",
    "R/repository-links.R": "metacheck.modules._repo_check",
    "R/repro-batch.R": "metacheck.modules.reproducibility_check",
    "R/repro-dependencies.R": "metacheck.repro.core",
    "R/repro-execute.R": "metacheck.repro.core",
    "R/repro-graph.R": "metacheck.repro.core",
    "R/repro-layout.R": "metacheck.repro.layout",
    "R/repro-outcomes.R": "metacheck.repro.outcomes",
    "R/repro-paths.R": "metacheck.repro.core",
    "R/reproducibility_check_docker.R": "metacheck.repro.docker",
    "R/reproducibility_check_python.R": "metacheck.repro.python",
    "R/reproducibility_check_python_docker.R": "metacheck.repro.docker",
    "R/reproducibility_check_section.R": "metacheck.repro.section",
    "R/reproducibility_check_shared.R": "metacheck.modules.reproducibility_check",
    "R/reproducibility_check_software.R": "metacheck.repro.software",
    "R/rocrate-parts.R": "metacheck.fair.rocrate_parts",
    "R/rocrate.R": "metacheck.fair.rocrate",
    "R/scale-candidates.R": "metacheck.datacheck.scale_candidates",
    "R/scale-check.R": "metacheck.modules._scale_check",
    "R/scale-evidence.R": "metacheck.datacheck.scale_evidence",
    "R/scale-names.R": "metacheck.datacheck.scale_names",
    "R/scale-occasions.R": "metacheck.datacheck.scale_occasions",
    "R/scale-reliability.R": "metacheck.datacheck.scale_reliability",
    "R/scale-rule-weights.R": "metacheck.datacheck.scale_rule_weights",
    "R/scale_items.R": "metacheck.datacheck.scale_items",
    "R/scales.R": "metacheck.datacheck.scales",
    "R/session.R": "metacheck.archives._memo",
    "R/similar-files.R": "metacheck.archives.similar_files",
    "R/spreadsheet_blocks.R": "metacheck.datacheck._spreadsheet_blocks",
    "R/spv.R": "metacheck.statout.spv",
    "R/stat-output.R": "metacheck.statout.stat_output",
    "R/stat-tables.R": "metacheck.statout.stat_tables",
    "R/stat_helpers.R": "metacheck.stats.helpers",
    "R/stata.R": "metacheck.statout.stata",
    "R/stato-map.R": "metacheck.statout.stato_map",
    "R/stats.R": "metacheck.stats.core",
    "R/study-sections.R": "metacheck.text.study_sections",
    "R/svutils-message.R": "metacheck.utils",
    "R/svutils-orcid.R": "metacheck.db.orcid",
    "R/svutils-pb.R": "metacheck.utils",
    "R/svutils-utils.R": "metacheck.utils",
    "R/svutils-xml.R": "metacheck.io.xml",
    "R/table-text.R": "metacheck.text.table_text",
    "R/tar-peek.R": "metacheck.archives.tar_peek",
    "R/task-check.R": "metacheck.datacheck.task_check",
    "R/task-paper.R": "metacheck.datacheck.task_paper",
    "R/task-stats.R": "metacheck.datacheck._task_stats",
    "R/task-summaries.R": "metacheck.datacheck.task_summaries",
    "R/tasks.R": "metacheck.datacheck.tasks",
    "R/text-extractors.R": "metacheck.text.extract",
    "R/text-json_expand.R": "metacheck.text.json_expand",
    "R/text_expand.R": "metacheck.text.expand",
    "R/text_search.R": "metacheck.text.search",
    "R/utils-logging.R": "metacheck.log",
    "R/utils.R": "metacheck.utils",
    "R/validate.R": "metacheck.validate",
    "R/zip-peek-cache.R": "metacheck.archives.zip_peek_cache",
    "R/zip-peek.R": "metacheck.archives.zip_peek",
    "R/zzz.R": "metacheck.config",
}

DEF = re.compile(r"^\s*`?([A-Za-z0-9._]+)`?\s*(?:<-|=)\s*function\b")


def py_name(r_name: str) -> str:
    internal = r_name.startswith(".")
    name = re.sub(r"[^A-Za-z0-9_]", "_", r_name.lstrip("."))
    if internal:
        name = "_" + name
    if keyword.iskeyword(name) or name in (
        "print",
        "format",
        "type",
        "id",
        "input",
        "open",
        "filter",
    ):
        name += "_"
    return name


def module_for(rel: str, line: int) -> str:
    target = FILE_MODULES.get(rel)
    if target is None:
        raise SystemExit(f"no module mapping for {rel}")
    if isinstance(target, str):
        return target
    for last_line, mod in target:
        if line <= last_line:
            return mod
    raise AssertionError


def main() -> None:
    symbols: dict[str, dict[str, str | int]] = {}
    for path in sorted((UP / "R").glob("*.R")):
        rel = f"R/{path.name}"
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            m = DEF.match(line)
            if m and line[: len(line) - len(line.lstrip())] == "":  # top-level only
                name = m.group(1)
                symbols.setdefault(
                    name,
                    {"file": rel, "line": i, "python": f"{module_for(rel, i)}:{py_name(name)}"},
                )
    for path in sorted((UP / "inst" / "modules").glob("*.R")):
        stem = path.stem
        symbols[f"module:{stem}"] = {
            "file": f"inst/modules/{path.name}",
            "line": 1,
            "python": f"metacheck.modules.{stem}:{stem}",
        }
    for toml in sorted((ROOT / "porting" / "map").glob("*.toml")):
        data = tomllib.loads(toml.read_text(encoding="utf-8"))
        for r_name, target in data.get("functions", {}).items():
            entry = symbols.setdefault(r_name, {"file": "", "line": 0})
            entry["python"] = target
            entry["ported"] = True
    out = ROOT / "porting" / "symbols.json"
    out.write_text(json.dumps(symbols, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(symbols)} symbols -> {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
