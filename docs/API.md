# The REST API

`pytacheck serve` runs the REST API, a port of metacheck's plumber API. It needs
`pip install "metacheck[api]>=0.4.0a1"`. The routes are listed at `/docs` and in the
docstring of `pytacheck.api.app`.

## Responses

Routes, parameters and status codes are the plumber API's. The bodies are plain
JSON (D79 in [UPSTREAM_ISSUES.md](UPSTREAM_ISSUES.md)):

* A scalar is a JSON scalar: `"status": "ok"`, `"count": 47`.
* A table (info, authors, references, cross-references, search results, a module's
  `table` and `summary_table`) is an array of row objects. Every row has every
  column; a missing cell is `null`. A paper without that table gives `[]`.
* Numbers are JSON numbers at full precision. `NaN` and infinities are `null`.
* A missing value is `null`, for example a module's `summary_text` when it has none.
* An error is `{"error": "<message>"}` with a 4xx or 5xx status. Errors of the R
  engine (see [The R engine](#the-r-engine)), 400 errors of `/package/check` and
  `/package/fetch`, and the 503 of `/package/fetch` on a server without a key also carry a
  machine-readable `code`.

`POST /paper/info` on the demo paper:

```json
[{"paper_id": "to_err_is_human", "title": "To Err is Human: An Empirical Investigation",
  "keywords": null, "doi": "10.32614/10.5281/zenodo.2669586", "description": null}]
```

`POST /paper/check` with `modules=marginal,all_urls` and `report=false`, shortened:

```json
{
  "metacheck_version": "0.3.1",
  "paper_info": [{"paper_id": "to_err_is_human", "title": "To Err is Human: …", "keywords": null, …}],
  "authors": [{"author_id": 1, "given": "Daniel", "family": "Lakens", "corresponding": false, …}],
  "references": […],
  "cross_references": […],
  "modules_run": ["marginal", "all_urls"],
  "results": {
    "marginal": {
      "module": "marginal",
      "title": "Marginal Significance",
      "table": [{"text": "…", "text_id": 3, "page_number": null, …}],
      "summary_table": [{"paper_id": "to_err_is_human", "marginal": 2}],
      "summary_text": "You described 2 effects with terms related to 'marginally significant'.",
      "report": ["You described effects with terms …", [{"Text": "…", "Section Header": "Abstract"}, …], "…"],
      "traffic_light": "red"
    },
    "all_urls": {"module": "all_urls", …, "summary_text": null, "report": "", "traffic_light": "info"}
  },
  "report_html": "",
  "report_style_used": null
}
```

A module's `report` is a string, or a list of blocks: text blocks are strings,
table blocks are arrays of row objects.

A PDF or another document that bibr says it cannot read (damaged, encrypted, a scan without
OCR) is a 400 with the reason: `{"error": "Could not extract paper.pdf: …"}`. When the
extraction fails for another reason, the answer is a 500 and the reason is in the server's log.
When a remote bibr server (`METACHECK_BIBR_URL`) refuses or fails, the answer is a 502 with
what that server said.

### Several requests at once

* At most `METACHECK_API_MAX_CHECKS` checks with the Python engine run at a time. The others
  wait. `GET /health` always answers.
* A client that goes away (closes its connection) gives up its place while its check waits. A
  check that runs ends at its next request to a service, or in the wait it is in.
* A check waits at most 60 seconds in all for the rate limits of one service (OSF, GitHub, an
  LLM provider), when the service says when its limit ends. If that is later, the service is not
  asked again before then, and what it was asked for is missing from the check. The server's
  log names the service and the time. A remote bibr server has its own limits: up to 5 tries,
  with at most 2 minutes between them.
* A request with its own keys (`key_github` and the others) runs alone: it waits for the checks
  that run, and the requests after it wait for it. While an R run is under way, checks with the
  Python engine pass it.

### The R engine

`POST /paper/check` takes `engine`: `r` (the modules of R metacheck itself, the
reference) or `python` (pytacheck's faster port of them: experimental, with
best-effort parity to R, see [UPSTREAM_ISSUES.md](UPSTREAM_ISSUES.md)). A request that
names no engine uses the server's default: `METACHECK_API_ENGINE` (or
`pytacheck serve --engine`), else `python`. Unlike the app, the API does not switch to R
when R is installed: clients that send no engine (the Platform) expect Python's results. With `r` the server runs R metacheck in an
`Rscript` subprocess on the uploaded bibr JSON (a PDF that bibr extracted here is
handed to R as bibr JSON), each module on its own as metacheck's plumber `/check`
does, and answers in the same shape as above. `engine` says which engine ran and
`metacheck_version` is R metacheck's version; `paper_info`, `authors`, `references`
and `cross_references` come from pytacheck's reading of the paper with either engine.
`report_html` is pytacheck's report of R's results by default, so the server needs no Quarto.

`report_style` (`pytacheck` or `checklist`, default `pytacheck`) selects how `report_html`
is rendered when `report=true`. `report_style=checklist` is valid only with `engine=r` and
`report=true` (otherwise 400): `run.R` runs the selected modules once under
`metacheck::report_type("checklist")` (keeping `chain` as requested, `false` by default) and
builds R metacheck's static checklist page from those outputs. The paper's text is never
rendered as R Markdown: `metacheck::report_qmd()` only assembles the page's Markdown, its
tables are made into static HTML tables directly (`metacheck::report_table()`), and Pandoc
on `PATH` (2.15 or later) converts the Markdown to HTML in `--sandbox` mode, with no
template and no image or other file embedded or fetched.
Pandoc gets at most 30 seconds (less when the run's time limit leaves less) and a 512 MiB
heap, and takes no YAML metadata, LaTeX macro definitions or footnotes from the text.
The paper's title and DOI are put into the page's header HTML-escaped. pytacheck then
sanitizes that HTML with a strict allowlist ([nh3](https://pypi.org/project/nh3/), part of the
`api` and `r` extras) before the page is reported: no script, style element, frame, form,
object, SVG, MathML, comment or event-handler attribute; links only to `http`, `https`,
`mailto` and `doi` addresses, the page's own sections and relative addresses; images only as
embedded PNG, JPEG, GIF or WebP data; inline styles only from the few properties metacheck's
tables use. The text the modules write (what a check found and its details, which quote the
paper) is sanitized on its own as well: the template's class names and section ids are taken
out of it, and the sanitized text cannot close the elements of the template around it or add
a check, tag or count of its own. That holds for the sanitized HTML, not for how Pandoc reads
the page before it: Pandoc reads the paper's text and the template's own layout as one
document, so some paper text can still upset that layout (a check can lose its frame, the
template's own Markdown can show as text, and text can end up outside the check it belongs
to) while the answer says `checklist`. Such text still gets none of the template's class
names or ids, runs no script and fetches nothing. Sanitizing gets at most 20 seconds. The page also carries a `Content-Security-Policy` that allows no
script and no request. The HTML is capped at `METACHECK_R_CHECKLIST_MAX_BYTES` (default
8 MiB). If the page cannot be built (for example, Pandoc is missing, too old or fails, Pandoc
or sanitizing takes too long, the template's style sheet is not plain CSS, or the page
exceeds the cap), the check run still succeeds and falls back to pytacheck's layout. A very
large page can fall back for lack of time. Every `/paper/check` response carries
`report_style_used`: `"checklist"` when the checklist page was built, `"pytacheck"`
otherwise or on fallback, and `null` when `report=false` (no page was made).

A client that shows `report_html` decides how to show it (its own Content-Security-Policy, a
sandboxed frame) from `report_style_used`, never from the `report_style` it asked for: a
request for the checklist can come back in pytacheck's layout, also because of what the
paper's text holds.

With `report_style=checklist` the modules run under `metacheck::report_type("checklist")`,
which changes what some modules write in their report, so `results[*].report` can differ
from a run with `report_style=pytacheck`: for example, a module's "Learn More" block is a
`<details>` element instead of a callout. Traffic lights, summary texts and tables are the
same. A client that compares `results` across report styles should leave `report` out.

With `r`, `modules`, `preset` and the default (every module) are R metacheck's
modules: a module R does not have (a pack's, or `author_check`, `figure_table_refs`,
`license_check`) is a 400. `GET /paper/modules?engine=r` lists them.

`chain` (`true` or `false`, default `false`) runs R's modules as R metacheck's
`report()` does (`report_module_run()`: in order, each seeing the earlier outputs, sorted
by section); without it each module runs on its own, as plumber's `/check` does. `chain=true` with the Python engine is a 400. The answer
repeats it: `"chain": false`.

Every `/paper/check` answer names what ran in `engine_build`:

```json
"engine_build": {
  "bridge_version": "0.4.0a3",
  "bridge_commit": "<the commit of this pytacheck build, or null>",
  "r_version": "4.5.0",
  "metacheck_version": "0.5.2.26",
  "metacheck_commit": "3b373fb54c260df2564f190c026584b398870fc1",
  "isolated": true
}
```

`bridge_commit` is `METACHECK_BUILD_COMMIT` (or `PYTACHECK_BUILD_COMMIT`), set by the
deployment. With R, `metacheck_commit` is the `RemoteSha` of R metacheck's DESCRIPTION
(`null` for a package installed from a folder) and `isolated` is `true` when R runs as
a run user ([R_ENGINE.md](R_ENGINE.md#isolation)). The R values are what R said when asked
with no paper (as `GET /engines` shows), never what the run itself wrote; a run that names
another build is a 500 `engine_failed`. With Python, `r_version` is `null`,
`metacheck_version` and `metacheck_commit` are the R metacheck it was ported from
(`parity/UPSTREAM.toml`) and `isolated` is `false`.

An R run has its own limits (each a setting, [ENVIRONMENT.md](ENVIRONMENT.md#the-table)):

* At most `METACHECK_API_MAX_R_RUNS` (default 1) R runs at a time, in slots of their own:
  an R run never takes one of the `METACHECK_API_MAX_CHECKS` slots of Python's checks.
* A request waits for an R slot for at most `METACHECK_R_SLOT_WAIT` seconds (default 300).
* An R run may take `METACHECK_R_TIMEOUT` seconds (default 240); then R and everything it
  started are ended.
* A client that goes away (closes its connection) stops its R run, also while it waits for
  a slot or, for a package, while its archive is being unpacked.
* A server told to stop (SIGTERM or SIGINT) stops its R runs at once, also a request that
  waits for a slot (503 `engine_stopped`), starts no R run after that, answers its other
  requests, then ends what is left of R ([R_ENGINE.md](R_ENGINE.md#limits)).

The R engine's errors have a `code`:

| Status | `code` | When |
|---|---|---|
| 503 | `engine_unavailable` | This server cannot run R metacheck: no R, no metacheck R package, R did not answer its version check within 60 seconds (kept for 60 seconds, or until `GET /engines?refresh=1`), R would run as root without a run user, or another process held every run user when this server started and has not let go of one yet ([R_ENGINE.md](R_ENGINE.md#isolation)). Also on `GET /paper/modules?engine=r`. |
| 503 | `engine_busy` | No R slot came free within `METACHECK_R_SLOT_WAIT` seconds (10 seconds for `GET /engines?refresh=1` and a first look at R), or the run user still has a process that could not be ended. |
| 503 | `engine_stopped` | The run was stopped: the server is stopping, or the client went away. |
| 504 | `engine_timeout` | The run took longer than `METACHECK_R_TIMEOUT` seconds and was ended. |
| 500 | `engine_failed` | R failed: an R error, a crash, a result that was refused (a link, too large), or a run that named another build than R did when asked with no paper. |

A request refused before R runs (an unknown module or preset) is a 400 without a code.

`GET /engines` says which engines this server can run, what they are, and the R limits;
`?refresh=1` checks R again instead of answering what the server found at its last check
(a working R is checked once; an R that failed is kept until a refresh). Asking R takes an R
slot, waited for at most 10 seconds; without one, `r` says `available: false` and
`code: engine_busy`:

```json
{
  "default": "r",
  "engines": {
    "python": {"available": true, "bridge_version": "0.4.0a3", "bridge_commit": null,
               "r_version": null, "metacheck_version": "0.5.2.26",
               "metacheck_commit": "3b373fb5…", "isolated": false},
    "r": {"available": true, "error": null, "code": null,
          "modules": ["all_p_values", "…"], "bridge_version": "0.4.0a3",
          "bridge_commit": null, "r_version": "4.5.0", "metacheck_version": "0.5.2.26",
          "metacheck_commit": "3b373fb5…", "isolated": true}
  },
  "limits": {"max_checks": 8, "max_r_runs": 1, "r_timeout_seconds": 240.0,
             "package_r_timeout_seconds": 300.0, "r_slot_wait_seconds": 300.0}
}
```

Where R cannot run, `engines.r.available` is `false` and `error` and `code` say why.

`pytacheck serve --engine r` (or `METACHECK_API_ENGINE=r`) makes `r` the default for
requests that name no engine; the server does not start where R cannot run metacheck. R
needs the metacheck R package; see [R_ENGINE.md](R_ENGINE.md).

### Data packages (`POST /package/check` and `POST /package/fetch`)

`POST /package/check` takes `file` (a zip or tar archive) or `link` (a public repository on
GitHub, GitLab, OSF or Zenodo), plus optional `engine` (`python` or `r`, always defaulting to
`python`) and `deadline_seconds` (a positive number of seconds). `METACHECK_PACKAGE_LINKS=off`
(or `0`, `false`, `no`) refuses `link` on `/package/check` with 400 `refused_link`: the server
then checks uploaded archives only, for a deployment that downloads links with `/package/fetch`
in another process and uploads the archive it got. Every 200 response carries `name`, `checks` (`check`, `status`, `result`),
`report_html`, `engine` and `engine_build`:

* **`engine=python` (default):** runs pytacheck's `datapackage` checks under the hosted limits
  of `metacheck.app.package.HOSTED` (50 MB download, 1 GB unpacked, 20,000 files, no server
  tokens, rules-only concepts).
* **`engine=r`:** keeps pytacheck's download (for `link`, in one of the checks' slots of
  `METACHECK_API_MAX_CHECKS`, as with Python), unpacking and hosted limits,
  unpacking straight into the R run folder (`METACHECK_R_RUN_DIR`) before handing ownership
  to the run user without following symlinks. Runs R metacheck's repository chain
  (`repo_check`, `code_check`, `data_check`, `codebook_check`) in `repository` mode with
  `local_only = TRUE` and `metacheck::test_paper()` as the stand-in paper, in a shared R slot
  (`METACHECK_API_MAX_R_RUNS`), and stops R if the client disconnects or the server stops; a
  request cancelled while R runs stops R and keeps its R slot until R has ended. The wait for
  the R slot is capped at 60 seconds (or `METACHECK_R_SLOT_WAIT` if lower), and so is the wait
  for a free run user. When `deadline_seconds` is given, download and wait time count against
  it, less than 60 seconds remaining is answered with 503 `engine_busy` before R starts, and
  R's time limit is `min(METACHECK_PACKAGE_R_TIMEOUT, remaining - 15)` (default
  `METACHECK_PACKAGE_R_TIMEOUT` 300 seconds; 504 `engine_timeout` when exceeded). A link's
  download may take what is left less the 60 seconds kept for R (at least 10 seconds, at most
  the hosted download limit), and it is held to that limit as every repository download is
  ([DATAPACKAGE.md](DATAPACKAGE.md#repository-links)): name lookups, connecting, the waits
  before another try, response headers and the body all count, and its connections are shut
  down when the time is up. Behind a configured HTTPS proxy the limit holds less strictly, so
  there a slow host can take some of R's minute, and the answer (503 `engine_busy`, or a 400
  for the slow download) can come after `deadline_seconds`.

With either engine, `report_html` shows the package's file names and what its files say (a
codebook's descriptions, a script's paths) as text: of the markup in them, only the harmless
kinds the checks write themselves are kept (links to web addresses, emphasis, line breaks,
`<span title>`, charts as `data:` images), and only as a tag closed again on the same line
(a table cell ends what is left open in it), so that a tag left open in a name cannot take in
the rest of the page. A markdown image (`![...](...)`) is shown as text, so the page loads
nothing from elsewhere. `checks[].result` is plain text, as the checks wrote it: a client
that shows it as HTML escapes it first. An error names a file of the package as
`package/...`, never a folder of the server.

`POST /package/fetch` downloads from the server's own network, so it is off unless switched on:
`METACHECK_PACKAGE_FETCH=on` adds it beside every other route, and `METACHECK_PACKAGE_FETCH=only`
makes a server that answers `POST /package/fetch` and `GET /health` and nothing else (every
other path is a 404), so the process that downloads can be kept apart from the one that checks
(which can then run with `METACHECK_PACKAGE_LINKS=off`). Off (the default), the route does not
exist (404). It also needs an API key: on a server without one (see [Access](#access)) it
answers 503 with `"code": "no_api_key"` and downloads nothing.

It takes a single form field `link` (same bearer authentication as every
other route except `/health`, bounded by `METACHECK_API_MAX_CHECKS` / `PYTACHECK_API_MAX_CHECKS`,
and stopping on client disconnect). It runs `parse_link` and `fetch_archive_info` under `HOSTED`
limits with `credentials=False` and **never unpacks** the archive. Its scratch copy is removed,
and its slot of `METACHECK_API_MAX_CHECKS` given back, when the answer ends, also when the
client goes away before the answer is sent. On success (200) it streams
the raw archive bytes with the detected archive media type (or `application/octet-stream`) and
source metadata headers:

| Header | Meaning |
|---|---|
| `X-Package-Name` | Package name derived from the repository or archive link |
| `X-Package-Host` | Repository kind (`github`, `gitlab`, `osf`, `zenodo`) |
| `X-Package-Canonical-Link` | Canonical HTTPS link of the repository or archive |
| `X-Package-Ref` | Branch, tag or commit ref when known from the link or redirect (omitted otherwise) |
| `X-Package-Size` | Archive size in bytes |
| `X-Package-Filename` | Archive filename with detected extension (for example `repo.zip`) |
| `X-Package-Truncated-Files` | Set (for example `50`) when Zenodo's per-file fallback capped the record's files (omitted otherwise) |

Every 400 error on both `POST /package/check` and `POST /package/fetch` includes a classified
`code` alongside `error` (`{"error": "...", "code": "..."}`) and never includes the visitor's
link in error text or logs:

| `code` | When |
|---|---|
| `not_found` | The host returned 404/410, or the archive path does not exist |
| `private` | The repository or Zenodo record is private or requires a login (401/403) |
| `too_large` | The download exceeds the hosted download byte cap |
| `not_archive` | The host returned HTML or non-archive bytes, or a body compressed in transit, the uploaded file is not a valid archive, or a Zenodo record has no files |
| `host_limit` | The host's request rate limit is exhausted (429, remaining quota 0, or a 403 with `Retry-After`) |
| `unreachable` | Network/DNS error, redirect loop, download timeout (name lookups, headers and body included), or upstream 5xx |
| `refused_link` | Unsupported or malformed link, redirect outside the host kind's allowlist or to a non-public address, or `METACHECK_PACKAGE_LINKS=off` on `/package/check` |
| `unpack_limit` | Unpacking exceeds hosted unpacked bytes, file count, compression ratio (zip bomb), or free-space limits |
| `invalid_request` | Malformed form fields (on `/package/fetch`: no `link`, or more than one), an invalid `engine`, or an invalid `deadline_seconds` |

### Migrating from metacheck's plumber API

metacheck's plumber API writes JSON with jsonlite's defaults. Clients written for
it need these changes:

| plumber (jsonlite) | pytacheck |
|---|---|
| `"status": ["ok"]`, `"traffic_light": ["red"]`, `"report_html": ["<html>…"]` | `"status": "ok"`, `"traffic_light": "red"`, `"report_html": "<html>…"`: drop the `[0]` |
| a missing table cell is left out of its row object | the key is there with `null` |
| numbers rounded to 4 decimal places | full precision |
| `"NA"`, `"NaN"`, `"Inf"` strings for missing or non-finite numbers | `null` |
| `NULL` as `{}` (`"summary_text": {}`, a paper without references) | `null`, and `[]` for an absent table |

Error bodies were already unboxed and do not change.

## Access

The plumber API has no authentication. pytacheck adds an API key.

Set `PYTACHECK_API_KEY` to a random string of 32 or more characters:

```bash
export PYTACHECK_API_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')
pytacheck serve --host 0.0.0.0
curl -H "Authorization: Bearer $PYTACHECK_API_KEY" -F file=@paper.json http://localhost:8000/paper/info
```

* Every route except `GET /health` needs the header `Authorization: Bearer <key>`.
  That includes `/docs` and `/openapi.json`. A missing or wrong key gets a 401 with
  a short message.
* `POST /package/fetch`, when switched on (`METACHECK_PACKAGE_FETCH`), works only on a server
  with a key: without one it answers 503 `no_api_key`.
* A key shorter than 32 characters stops the server from starting. Spaces around the
  key in the variable are ignored.
* The key is read from the environment only, so it does not show up in the process
  list. It is never logged.

Environment variables and folders: see [ENVIRONMENT.md](ENVIRONMENT.md).

Without a key the API is open, so `pytacheck serve` only binds to a loopback address
(`127.0.0.1`, `::1`, `localhost`). With a key, `--host` can be anything.

If you start it on another host without a key, `serve` refuses and says so. When
something in front of the server already authenticates every request (a reverse
proxy or an API gateway), say that with `--behind-authenticating-proxy`:

```bash
pytacheck serve --host 0.0.0.0 --behind-authenticating-proxy
```

This flag turns off the check and nothing else. The server then trusts every request
it receives, so only use it when the port is not reachable except through that
proxy. A key and the flag can be combined: the key is still required.

The bind check belongs to `pytacheck serve`. Starting the app with
`uvicorn pytacheck.api.app:create_app --factory` enforces the key when one is set,
but does not check the host.

## Docker

`docker-compose.yml` passes `PYTACHECK_API_KEY` to the container and stops with an
error when it is unset. Compose reads the variable for every command, not only `up`,
so `docker compose down` and `docker compose logs` need it too. The simplest way is a
`.env` file next to `docker-compose.yml`, which compose reads by itself and git ignores:

```bash
echo "PYTACHECK_API_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')" > .env
docker compose up
```

Compose also publishes bibr's port on `127.0.0.1` only, since bibr has no key.

With `docker run`, pass the variable with `-e PYTACHECK_API_KEY`.

## Deprecated Python names

This page is about the REST API; the Python API is the top level of `import metacheck`.
38 of its names exist only because the R package exports them, and nothing in metacheck
uses them: no module, check, pack, CLI command, API route or app page. They are
deprecated and go in the next minor release (decided by the maintainer, 2026-10-10).
Reading one from `metacheck` gives one `DeprecationWarning` per process; importing it
from its own submodule does not warn. The list is `_DEPRECATED` in
`src/metacheck/__init__.py`, and `tests/foundation/test_deprecations.py` fails if code
in the package starts to use one of them. The [changelog](../CHANGELOG.md) says what was
kept, and why.

| Name | Evidence (callers in `src/`) | Instead |
|---|---|---|
| `dataverse_file_download` | none; `repo_check` lists Dataverse with `dataverse_info()` and `download_repo_files()` fetches the files | `repo_check`, then `download_repo_files()` |
| `dryad_file_download` | none; `repo_check` lists Dryad with `dryad_info()` | as above |
| `dspace7_file_download` | none; `repo_check` lists DSpace 7 items with the private `_dspace7_file_lists()` | as above |
| `figshare_file_download` | only `researchdata4tu_file_download()`, itself deprecated; `repo_check` uses `figshare_info()` | as above |
| `psycharchives_file_download` | none; `repo_check` uses the private `_psycharchives_file_lists()` | as above |
| `researchdata4tu_file_download` | none; `repo_check` uses `researchdata4tu_info()` | as above |
| `reshare_file_download` | none; `repo_check` uses `reshare_info()` | as above |
| `zenodo_file_download` | none; `repo_check` uses `zenodo_info()` | as above |
| `fsd_info`, `fsd_links` | none; no check looks for Finnish Social Science Data Archive links | – |
| `github_info` | none; `repo_check` lists GitHub with `github_files()` and `github_tree_files()` | – |
| `github_languages`, `github_readme` | only `github_info()` | – |
| `osf_api_check` | none; the OSF checks call `osf_info()` and `osf_get_all_pages()` directly | – |
| `osf_preprint_list` | none; no check lists OSF preprints | – |
| `psycharchives_info` | none; `repo_check` uses `_psycharchives_file_lists()` | – |
| `psycharchives_links` | none; `repo_check` finds PsychArchives links with `dspace_links()` | `dspace_links()` |
| `rbox_info` | none; `repo_check` lists ResearchBox with `rbox_file_download()` | – |
| `zenodo_upload` | none; it uploads a user's folders to Zenodo, outside any check (ROADMAP R-ONLY-FEATURES) | – |
| `check_orcid`, `get_orcid`, `orcid_person` | none; no check looks up ORCIDs | – |
| `credit_roles` | none; it returns the CRediT role table (the paper readers fill the schema field of that name themselves) | – |
| `datacite_doi`, `openalex_doi`, `openalex_query` | none; the reference checks query Crossref through `add_bib_match()` | – |
| `doi_lookup`, `doi_resolves` | none; no check asks doi.org | – |
| `rw` | none; an alias of `retractionwatch()`, and `ref_retraction` reads the database with `rw_rows()` | `retractionwatch()` |
| `papers_available` | only `papers_metadata()`, itself deprecated | – |
| `papers_load`, `papers_metadata`, `papers_remove` | none; they download, describe and delete the scienceverse/papers corpora in a session | – |
| `export_jasp_html`, `export_mplus_html`, `export_omv_html`, `export_spv_html`, `export_stata_smcl_html` | none; the checks read statistics output with the `import_*()` functions (`reproducibility_check`, the data file readers), which stay (ROADMAP D19) | – |
