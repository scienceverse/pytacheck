# Environment variables and folders

This page is the one place that lists every environment variable the package reads,
in the order it reads them, and the folders it uses.

Each setting has a `METACHECK_` name, which is read first. Where the setting existed
before, the old `PYTACHECK_` name keeps working. The package reads its variables
through one table (`metacheck._env.ENV_VARS`); the table below is that table, and a
test keeps the two in step.

## Rules

1. **The first name that is not blank wins.** Names are tried in the order the table
   gives. Values from different names are never merged. A setting is decided by the
   first name that is set, even when that value then turns out to be unusable: if a
   `METACHECK_RSCRIPT` path does not exist, the search goes on to `Rscript` on the
   `PATH`, not to `PYTACHECK_RSCRIPT`.
2. **A blank value means unset.** Blank means empty or only spaces. An empty value
   already meant unset almost everywhere. What changed is a value of only spaces,
   which these settings used as given before: `CACHE_DIR`, `DATA_DIR`, `LOG`,
   `RSCRIPT` and `LLM_CACHE_DIR` (used as a path), `NO_SLEEP` (sleeps stay on),
   `EMAIL`, `STORE_URL`, `R_PARSER` and `LLM_MODEL` (the default is used)
   and `LLM_MAX_CALLS` (`serve` stopped).
   The other settings strip or parse the value, so spaces already gave the default.
3. **Each setting resolves on its own.** `METACHECK_BIBR_URL` next to
   `PYTACHECK_BIBR_BACKEND` is used as given: the URL comes from the first, the
   backend from the second.
4. **A clash is logged, never hidden.** If both names of a setting are set to
   different values, the `METACHECK_` value is used and one line per process says
   which variable is ignored (for example `METACHECK_CACHE_DIR is set, so
   PYTACHECK_CACHE_DIR is ignored`). The line names the variables and never shows a
   value. It goes to the `pytacheck` logger at WARNING, so it is not a Python warning
   and `-W error` is not affected. `LLM_CACHE_DIR` logs at DEBUG (see below).
5. **Messages name the variable that was read.** A record or an error that names a
   variable names the one that was actually set. With an old name the text is what
   it was before. Advice texts ("set X") still name the old variables and stay true,
   because the old names are still read.

## The table

The names of each setting are listed in lookup order, first name first. "Secret"
means the value is a key or token, which the package never logs.

| Setting | Names, in lookup order | Default | Notes |
|---|---|---|---|
| `API_KEY` | `METACHECK_API_KEY`, `PYTACHECK_API_KEY` | none: `serve` binds only to a loopback address unless `--behind-authenticating-proxy` | secret. Stripped. A key under 32 characters is an error that names the variable read, even when the other name holds a valid key (fail closed). See [API.md](API.md). |
| `API_MAX_CHECKS` | `METACHECK_API_MAX_CHECKS`, `PYTACHECK_API_MAX_CHECKS` | the number of CPUs | How many uploads the API checks at once. Zero, a negative number or a value that is not an integer gives the default. |
| `BIBR_BACKEND` | `METACHECK_BIBR_BACKEND`, `PYTACHECK_BIBR_BACKEND` | `bibr` | Stripped and lower-cased. Any value but `bibr` or `scivrs` is an error. See [BIBR.md](BIBR.md). |
| `BIBR_URL` | `METACHECK_BIBR_URL`, `PYTACHECK_BIBR_URL` | the public server list | The address of the bibr server the app uses. Stripped, a trailing `/` is dropped. |
| `CACHE_DIR` | `METACHECK_CACHE_DIR`, `PYTACHECK_CACHE_DIR` | see below | It has two meanings, as before. For `cache_dir()` and the app's cache, it replaces the platform cache folder. For the `.metacheck_*` caches, the option `metacheck.cache.dir` comes first, then this variable, then the working directory. |
| `CHECK_MUTATION` | `METACHECK_CHECK_MUTATION`, `PYTACHECK_CHECK_MUTATION` | off | `1`, `true`, `yes` or `on` (any case) turns on the mutation check for CI and tests: `run_modules()` and `report()` fingerprint the text and section tables of every paper they index, and raise `StaleDocumentError` when a module edited one in place (a module must copy a paper before changing it). Costs a hash of the tables at each search, so leave it off in normal use. |
| `CONFIG` | `METACHECK_CONFIG`, `PYTACHECK_CONFIG` | the user file plus the project file | Stripped. `none` (any case) means no config files at all. A path means only that file. A file named this way may hold `stores`. |
| `DATA_DIR` | `METACHECK_DATA_DIR`, `PYTACHECK_DATA_DIR` | the platform data folders | Installed packs, store indexes, `trusted.json`, refreshed databases and `regcheck/`. It does not move the log (see `LOG`). |
| `EMAIL` | `METACHECK_EMAIL`, `PYTACHECK_EMAIL` | none (callers use the built-in address) | `email(address)` in code comes first. **The order changed:** `METACHECK_EMAIL` is now read before `PYTACHECK_EMAIL`. R does not read `METACHECK_EMAIL`. |
| `GITHUB_TOKEN` | `METACHECK_GITHUB_TOKEN`, `PYTACHECK_GITHUB_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN` | none | secret. Stripped. Sent only to GitHub hosts. Redaction covers all four names. `GH_TOKEN` and `GITHUB_TOKEN` are other tools' variables: the first one set wins, with no log line. |
| `GROBID_URL` | `METACHECK_GROBID_URL`, `PYTACHECK_GROBID_URL` | the built-in list | A comma-separated list replaces the built-in list of Grobid servers. |
| `LITERALS` | `METACHECK_LITERALS`, `PYTACHECK_LITERALS` | on | `off`, `0`, `false` or `no` (any case) turns off the required-literal prefilter (`required_literals()`, `detect_many()`), so a suspected missed match can be ruled out. Results are the same either way. `grepl()`'s own prefilter is not affected. |
| `LLM_CACHE_DIR` | `PYTACHECK_LLM_CACHE_DIR`, `METACHECK_LLM_CACHE_DIR` | `.metacheck_llm_cache` under the cache root | shared with R as a folder name; this package keeps its replies as JSON files in the subfolder `json` and neither reads, writes nor deletes R's `.rds` entries beside it. **The old name ranks first.** `METACHECK_LLM_CACHE_DIR` is R metacheck's name for its own cache, so it ranks last, and a setting meant for this package wins. If the two differ, only a DEBUG line is logged, because that is expected. `CACHE_DIR` feeds only the default cache root, below both names. |
| `LLM_MAX_CALLS` | `METACHECK_LLM_MAX_CALLS` | 200 | shared with R, which has the same name and meaning. No old name. Read by `serve` when an LLM is enabled. Applies per call to `llm()`. Anything but a whole number of 1 or more stops `serve` with a message. R treats a value that is not a number as missing. |
| `LLM_MODEL` | `METACHECK_LLM_MODEL` | `google_gemini/gemini-3.1-flash-lite-preview` | shared with R. No old name. Read by `serve`. An explicit [self-hosted model](#self-hosted-models) enables LLMs without a cloud key. A server's prefix without a model name, such as `ollama/`, stops `serve` with a message. Otherwise the server requires `GEMINI_API_KEY` or `GOOGLE_API_KEY`. |
| `LLM_WORKERS` | `METACHECK_LLM_WORKERS`, `PYTACHECK_LLM_WORKERS` | 1 | The option `metacheck.llm.workers` comes first (the old spelling `pytacheck.llm.workers` is the same option). Accepts a positive integer or `auto` (16 for `vllm`, 4 for `ollama`/`lmstudio`, 8 for cloud providers). Any other value gives 1. |
| `LOG` | `METACHECK_LOG`, `PYTACHECK_LOG` | `log/pytacheck.log.jsonl` in the platform data folder | A file path, used as given. |
| `MEMORY_GUARDED` | `METACHECK_MEMORY_GUARDED` | unset | Internal flag (`1`) set inside a memory-guarded child process (`_run_memory_guarded`) so it does not spawn a second guard (shared with R, `R/memory_guard.R`). No old name. |
| `NO_SLEEP` | `METACHECK_NO_SLEEP`, `PYTACHECK_NO_SLEEP` | off | **Any** value that is not blank turns courtesy delays and backoff sleeps off, `0` included. |
| `PACK_CHECK_TESTS` | `METACHECK_PACK_CHECK_TESTS` | unset | Internal flag (the pack's folder) set for the pytest run of a pack's own tests, so that a pack test which calls `pack_check()` does not start that run again. New, so it has no old name. |
| `PDFTOTEXT` | `METACHECK_PDFTOTEXT`, `PYTACHECK_PDFTOTEXT` | `pdftotext` on the `PATH`, then next to the reference R | Used only if the path exists. |
| `PRESET` | `METACHECK_PRESET`, `PYTACHECK_PRESET` | the config preset, then `metacheck::default` | `use(preset=)` in code comes first. Command line and API only. The preset's source names the variable read. |
| `R_PARSER` | `METACHECK_R_PARSER`, `PYTACHECK_R_PARSER` | `r` if the reference R exists, else `python` | The `engine` argument comes first. |
| `RSCRIPT` | `METACHECK_RSCRIPT`, `PYTACHECK_RSCRIPT` | `Rscript` on the `PATH` | The `rscript` argument comes first where a function has one. Some places use the path only if the file exists. |
| `STATE_DIR` | `METACHECK_STATE_DIR` | the platform state folder | The folder for what processes of one user share: the record of API keys that were refused or reached their limit (`key_status.json`; no key is ever written to it) and ResearchBox's count of requests for boxes that could not be found. The option `metacheck.state.dir` comes first. R reads this name too (shared with R). No old name. |
| `STORE_URL` | `METACHECK_STORE_URL`, `PYTACHECK_STORE_URL` | the built-in store URL | A mirror for the built-in store. The config records which variable set it. |
| `VERBOSE` | `METACHECK_VERBOSE`, `PYTACHECK_VERBOSE` | on | `verbose(value)` in code comes first. `0`, `false` and `no` (any case) mean off. |
| `APP_AUTH` | `METACHECK_APP_AUTH` | `tokens` | Hosted app: `tokens` or `proxy`. New since 0.4.0a1, so it has no old name. |
| `APP_COMMIT` | `METACHECK_APP_COMMIT` | none | Hosted app: the commit of the running version, for the source link. |
| `APP_HOSTS` | `METACHECK_APP_HOSTS` | a host name set by the hosting environment | Hosted app: the host names it is served under, separated by commas. |
| `APP_JOB_TIMEOUT` | `METACHECK_APP_JOB_TIMEOUT` | 900 seconds | Hosted app: how long one check may run. |
| `APP_PRESET` | `METACHECK_APP_PRESET` | none | Hosted app: the preset the page starts with, as `--preset` does (a data package preset opens it on Data package), for example `datapackage::tue`. People can still choose another. The installers read the same name for the local app. New, so it has no old name. |
| `APP_ROOTS` | `METACHECK_APP_ROOTS` | none | Local app, "Check a data package" page: folders it may read besides your home folder, separated by `:` (Linux, macOS) or `;` (Windows). A folder you type must be inside one of them (links are followed first). Zip uploads are not affected. New, so it has no old name. |
| `APP_TOKENS` | `METACHECK_APP_TOKENS` | none | secret. Hosted app: access tokens of 32 or more characters, separated by commas. |
| `APP_USER_HEADER` | `METACHECK_APP_USER_HEADER` | none | Hosted app, proxy mode only: the header that names the signed-in user. |
| `PACKAGE_MAX_DOWNLOAD` | `METACHECK_PACKAGE_MAX_DOWNLOAD` | 5 GB locally, 50 MB on the hosted app | Data packages: most bytes of a repository or archive link that is downloaded. A size: bytes, or a number with a unit (`512MB`, `20 GiB`; units are powers of 1024). A value that is not a positive size gives the default and a warning. New, so it has no old name. |
| `PACKAGE_DOWNLOAD_SECONDS` | `METACHECK_PACKAGE_DOWNLOAD_SECONDS` | 900 seconds locally, 300 on the hosted app | Data packages: how long one link's download may take. A number of seconds. |
| `PACKAGE_MAX_UNPACKED` | `METACHECK_PACKAGE_MAX_UNPACKED` | 5 GB locally, 1 GB on the hosted app | Data packages: most bytes an archive may unpack to (what is written is counted, not only what the archive says). A size, as `PACKAGE_MAX_DOWNLOAD`. Also the library's default for `open_package`, which is 20 GB when this is not set. |
| `PACKAGE_MAX_FILES` | `METACHECK_PACKAGE_MAX_FILES` | 100,000 locally, 20,000 on the hosted app | Data packages: most files and folders an archive may hold. A whole number. |
| `PACKAGE_MAX_RATIO` | `METACHECK_PACKAGE_MAX_RATIO` | 250 locally, 100 on the hosted app | Data packages: how many times its own size an archive may expand to, once it expands past 256 MB (the zip bomb limit). A number; the floor of 256 MB stays fixed. |
| `PACKAGE_MAX_DEPTH` | `METACHECK_PACKAGE_MAX_DEPTH` | 40 locally, 20 on the hosted app | Data packages: how many folders deep an archive's members may go; deeper ones are skipped. A whole number. |
| `PACKAGE_LINKS` | `METACHECK_PACKAGE_LINKS` | on | The REST API: whether `POST /package/check` accepts repository `link` fields. `off`, `0`, `false` or `no` (any case) refuses links with 400 `refused_link`, leaving `POST /package/check` to accept uploaded archives only (for a deployment where another process downloads links with `POST /package/fetch`). It does not switch `POST /package/fetch` on or off: `PACKAGE_FETCH` does. New, so it has no old name. See [API.md](API.md). |
| `PACKAGE_FETCH` | `METACHECK_PACKAGE_FETCH` | off | The REST API: whether the server has `POST /package/fetch`, which downloads a repository link from this server's network. `off` (the default; also `0`, `false`, `no`): the route does not exist (404). `on` (also `1`, `true`, `yes`): it is there beside every other route. `only`: the server answers `POST /package/fetch` and `GET /health` and nothing else (404), for a process that only downloads, kept apart from the one that checks. Any case, spaces ignored; any other value is `off`, with a warning. The route also needs an API key (`API_KEY`): without one it answers 503 `no_api_key`. New, so it has no old name. See [API.md](API.md). |
| `CONCEPTS` | `METACHECK_CONCEPTS` | `classifier` | `data_check`'s concept tier: `classifier`, `cascade`, `llm` or `rules`. The `concepts` argument comes first, then the option `metacheck.concepts`. Stripped and lower-cased; any other value is an error. New, so it has no old name. |
| `CONCEPT_MODEL` | `METACHECK_CONCEPT_MODEL` | `scienceverse/datacheck-concepts@v1` | The classifier's model: a local folder or `repo@revision` on the Hugging Face Hub. The option `metacheck.concepts.model` comes first. |
| `CONCEPT_THREADS` | `METACHECK_CONCEPT_THREADS` | onnxruntime's default | How many threads the classifier uses. A value that is not an integer is an error when the model loads. |
| `CONCEPT_THRESHOLD` | `METACHECK_CONCEPT_THRESHOLD` | 0.92 | Under `cascade`, columns the classifier is less sure of go to the LLM. The option `metacheck.concepts.threshold` comes first. A value that is not a number gives the default. |
| `CONCEPT_DEVICE` | `METACHECK_CONCEPT_DEVICE` | `auto` | Execution device for the local concept classifier: `auto` (uses `CUDAExecutionProvider` when onnxruntime reports CUDA, else CPU), `cpu`, or `cuda`. The option `metacheck.concepts.device` comes first. Stripped and lower-cased; any other value is an error. New, so it has no old name. |
| `RDS_READER` | `METACHECK_RDS_READER` | `c` where the C reader was built, else `python` | How `.rds` and `.RData` files are read. `python` (any case, stripped) uses the pure-Python reader even where the C reader was built; any other value uses the C reader when it is there. Both build the same objects. New, so it has no old name. |
| `SCANNER` | `METACHECK_SCANNER` | `c` where the C scanner was built, else `python` | Multi-pattern literal prefilter backend (`_scan_c`). `python`, `pure-python`, `off`, `0` or `false` (any case, stripped) forces the pure-Python fallback even where the C scanner was built; any other value uses the C scanner when it is there. Results are identical either way. New, so it has no old name. |
| `R_ENGINE_RSCRIPT` | `METACHECK_R_ENGINE_RSCRIPT` | `RSCRIPT`, then `Rscript` on the `PATH` | The R engine (`metacheck.rengine`): the `Rscript` of the R that has the metacheck R package. `pytacheck r-engine` says which one is used and whether it works. New, so it has no old name. |
| `API_ENGINE` | `METACHECK_API_ENGINE` | `python` (also where R is installed) | The REST API: the engine of a `/paper/check` that names none, `r` or `python` (`pytacheck serve --engine` sets it). Any other value, or `r` where R cannot run metacheck, stops the server from starting. New, so it has no old name. |
| `APP_R_ENGINE` | `METACHECK_APP_R_ENGINE` | on where R runs metacheck; off on the hosted app | The app's "Run checks with: R metacheck / Python (experimental)" choice, which starts on R. `off` (or `0`, `false`, `no`) hides it and runs Python; on the hosted app it is shown only with `on` (or `1`, `true`, `yes`) and where R runs metacheck. New, so it has no old name. |
| `R_TIMEOUT` | `METACHECK_R_TIMEOUT` | 240 | The REST API: seconds an R run of `/paper/check` may take before R and everything it started are ended (a 504 `engine_timeout`). Not a positive number: the default, with a warning. New, so it has no old name. See [R_ENGINE.md](R_ENGINE.md#limits). |
| `PACKAGE_R_TIMEOUT` | `METACHECK_PACKAGE_R_TIMEOUT` | 300 | The REST API: seconds an R run of `/package/check` may take before R and everything it started are ended (a 504 `engine_timeout`), also bounded by `deadline_seconds - 15` when a deadline is given. Not a positive number: the default, with a warning. New, so it has no old name. See [R_ENGINE.md](R_ENGINE.md#limits). |
| `R_SLOT_WAIT` | `METACHECK_R_SLOT_WAIT` | 300 | The REST API: seconds a request with `engine=r` waits for an R slot (`API_MAX_R_RUNS`) before it is answered with a 503 `engine_busy`; 0 answers at once. Not a number of seconds: the default, with a warning. New, so it has no old name. |
| `R_CHECKLIST_MAX_BYTES` | `METACHECK_R_CHECKLIST_MAX_BYTES` | 8388608 (8 MiB) | The R engine: maximum UTF-8 byte size of R metacheck's checklist page (`report_style=checklist`), as Pandoc made it and after it is sanitized. An oversized report falls back to pytacheck's report layout (`report_style_used: "pytacheck"`). Not a positive integer: the default, with a warning. New, so it has no old name. |
| `API_MAX_R_RUNS` | `METACHECK_API_MAX_R_RUNS` | 1 | The REST API: R runs at a time, in slots of their own (an R run takes none of `API_MAX_CHECKS`'s). Not a positive integer: 1. With run users, at most their number (names of one uid count once), else the server does not start. New, so it has no old name. |
| `R_RUN_USER` | `METACHECK_R_RUN_USER` | unset (R runs as the server's user) | The R engine's isolation: the unprivileged users R runs as, separated by commas, one for each R run at a time. Needs Linux, a server running as root, `R_RUN_DIR` and an `R_ENGINE_RSCRIPT` that drops to the user. Each a user of its own (not root, not in root's group, not `nobody`, no two names of one uid): every process of a run user is ended before and after each run. A server holds each run user's lock while it runs; another server that shares the run folder skips a run user the first one holds until the first lets go of it, and with none R is unavailable there meanwhile. A server running as root without it refuses to run R. New, so it has no old name. See [R_ENGINE.md](R_ENGINE.md#isolation). |
| `R_RUN_DIR` | `METACHECK_R_RUN_DIR` | the temporary folder | Where each R run gets a folder of its own (the request, a copy of the paper, the runner, R's `TMPDIR`), removed after the run. With `R_RUN_USER`: required, an absolute path to a folder of root's that only root may write to and others may pass (mode 0711; made if missing), inside folders only root may change; it holds each run user's lock (`run-user-<uid>.lock`), and a server that starts removes the run folders a killed server left in it, for the run users it holds. New, so it has no old name. |
| `R_RUN_ID` | `METACHECK_R_RUN_ID` | (set for R) | Not a setting: the R engine sets it in each R run's environment, a new value per run, to find the processes the run started. Never read from pytacheck's own environment. New, so it has no old name. |
| `BUILD_COMMIT` | `METACHECK_BUILD_COMMIT`, `PYTACHECK_BUILD_COMMIT` | unset (`null`) | The commit of the running pytacheck build, set by the deployment (the Platform sets `PYTACHECK_BUILD_COMMIT`): `bridge_commit` in the REST API's `engine_build` and `GET /engines`. Stripped. |
| `PSYARXIV_API` | `METACHECK_PSYARXIV_API` | `https://next.psyarxiv.org/api/v1` | `pytacheck site`: the PsyArXiv API it fetches a preprint's record and PDF from (`psyarxiv` field of a job). Stripped. A file address on another site is never followed. New, so it has no old name. See [SITE.md](SITE.md). |
| `RESOLVER_URL` | `METACHECK_RESOLVER_URL` | none (disabled) | Base URL of a local or internal `bibr-resolver` service used before public Crossref and `doi.org` lookups (`crossref_doi`, `crossref_query`, `add_bib_match`, `doi_resolves`, `doi_lookup`). The option `metacheck.resolver.url` comes first. Stripped, a trailing `/` is dropped. New, so it has no old name. |

The hosted-app names are read through the same table. The hosted app gets them in a
mapping it is given (its `env=` argument), so tests can pass its settings without
touching the process environment.

### Direct reads

Every read of a name in the table goes through the table, with three exceptions.
All three use names taken from the table.

* `app/hosted.py` reads the `APP_*` names from the `env=` mapping it is given.
* `packs.auth._secrets()` reads every name of `GITHUB_TOKEN`, so that a token set under
  any of the four names is hidden in messages and logs. It does not use the table's
  `secret` column: API keys and app tokens are not added to that redaction.
* `config.config_stamp()` stamps the raw value of every name in the config settings
  (`CONFIG`, `DATA_DIR`, `STORE_URL` and `PRESET`, both names of each). It is a
  fingerprint for cache invalidation, not a lookup.

A test stops any other module from spelling a variable name as a string.

### Names that are not in the table

These are shared with R or with other tools, and they are read as before:

* `SCIVRS_API_KEY`, `BIBR_URL`, `BIBR_API_URL`, `BIBR_API_KEY`, `SCIENCEVERSE_API_URL` and
  `SEMANTIC_SCHOLAR_API_KEY` (the bibr, Scienceverse and Semantic Scholar clients);
* the LLM provider keys, read by the provider SDKs' back end (`metacheck[llm]`): `GROQ_API_KEY`,
  `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` or `GOOGLE_API_KEY` (either one means
  Gemini, and `GOOGLE_API_KEY` ranks first, as in the Google SDK), `MISTRAL_API_KEY`,
  `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, `HUGGINGFACE_API_KEY`, `PERPLEXITY_API_KEY`,
  `PORTKEY_API_KEY`, `CLOUDFLARE_API_KEY` with `CLOUDFLARE_ACCOUNT_ID`, `AZURE_OPENAI_API_KEY` with
  `AZURE_OPENAI_ENDPOINT`, and for local servers `VLLM_API_KEY`, `LMSTUDIO_API_KEY` and
  `OLLAMA_API_KEY` (none of them needs a key), with `OLLAMA_BASE_URL`, `LMSTUDIO_BASE_URL`,
  `VLLM_BASE_URL` and `ANTHROPIC_BASE_URL` to move a server. The option
  `metacheck.llm.vllm.base_url` comes before `VLLM_BASE_URL`;
* `GITHUB_PAT_GITHUB_COM`, `NETRC` and the personal access tokens for the other
  archive hosts;
* `REGCHECK_*`, `GRADIO_*`, `PORT`, `TZ`, `TESTTHAT` and `PYTEST_CURRENT_TEST`;
* `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME` and `XDG_STATE_HOME`, which
  the platform-folder library reads as it always did.

### Self-hosted models

Install `metacheck[api,llm]` and set `METACHECK_LLM_MODEL` in the environment
of `pytacheck serve`. This configures its Python engine. Use the full
provider and model name, for example `ollama/qwen3.5:2b`. Setting a base URL
alone does not enable generation. An explicit local model takes precedence
over the Gemini default, even when the local server fails.
The 2B example tests connectivity. See the [power probes](design/LOCAL_MODELS_PILOT.md#accuracy-on-known-answers)
before interpreting a model-generated result.

| Model prefix | Server setting | Default |
| --- | --- | --- |
| `ollama/` | `OLLAMA_BASE_URL` | `http://localhost:11434` |
| `lmstudio/` | `LMSTUDIO_BASE_URL` | `http://localhost:1234` |
| `vllm/` | `VLLM_BASE_URL` including `/v1` | Set this or the option `metacheck.llm.vllm.base_url` |

These are operator settings. Use a server you trust with paper text and
repository data. The provider name does not restrict where the URL points.
When running in a container, loopback refers to that container.

Use a fresh server process after changing configuration. Removing the
environment variable in a running process can leave its previous model
active. `METACHECK_LLM_MAX_CALLS` limits one invocation of `llm()`. For
comparisons, disable the response cache or give each model build a separate
cache. Record the model weights, server, reasoning settings and request limits.
The [review of local models](design/LOCAL_MODELS_REVIEW.md#model-settings-reach-several-checks)
says which checks use the model and what happens to a reply that is cut off.

### Reserved names

The package never reads these with another meaning.

* The installer's: `METACHECK_HOME`, `METACHECK_NO_LAUNCH`, `METACHECK_UNINSTALL`,
  `METACHECK_REF`, `METACHECK_SPEC` and `METACHECK_CONSTRAINTS`.
* R metacheck's: `METACHECK_USAGE_DIR` (its Shiny apps), and `METACHECK_API_URL` and
  `METACHECK_BIBR12_EXPORTS` (used only in its tests).

### Names shared with R

R metacheck reads `METACHECK_LLM_CACHE_DIR`, `METACHECK_LLM_MODEL`,
`METACHECK_LLM_MAX_CALLS` and `METACHECK_STATE_DIR`, with the same meaning as here. It reads none of the other
`METACHECK_` names of the table. Two of them, `METACHECK_EMAIL` and
`METACHECK_LLM_CACHE_DIR`, were already read by this package before the table. A
test checks the list of shared names against R's source.

## Deprecation

The `PYTACHECK_*` names still work and are deprecated. No notice is printed when you
use one. They stay until an end date is agreed with the people who run deployments
that use them, and that date is published in advance.

One name is not deprecated: `PYTACHECK_LLM_CACHE_DIR`. It ranks first, and it is the
only way to give this package an LLM cache of its own, because
`METACHECK_LLM_CACHE_DIR` is R's shared setting.

## Folders

The folders keep the name `pytacheck`, and nothing moves. They are already separate
from R metacheck's folder, which is named `metacheck`. This version and 0.4.0a1 use
the same folders, so a setting, a key or a pack saved by one is found by the other.

| Used by | Linux | macOS | Windows |
|---|---|---|---|
| Config (`config.json`), the saved bibr key (`app-keys.json`) | `~/.config/pytacheck` | `~/Library/Application Support/pytacheck` | `%LOCALAPPDATA%\pytacheck\pytacheck` |
| Packs, `stores/`, `trusted.json` | `~/.local/share/pytacheck` | `~/Library/Application Support/pytacheck` | `%LOCALAPPDATA%\pytacheck\pytacheck` |
| Refreshed databases, `regcheck/`, the log | `~/.local/share/pytacheck` | `~/Library/Application Support/pytacheck` | `%LOCALAPPDATA%\scienceverse\pytacheck` |
| `cache_dir()` | `~/.cache/pytacheck` | `~/Library/Caches/pytacheck` | `%LOCALAPPDATA%\scienceverse\pytacheck\Cache` |
| The app's cache: downloaded data files and, through the option `metacheck.cache.dir`, its `.metacheck_*` caches | `~/.cache/pytacheck` | `~/Library/Caches/pytacheck` | `%LOCALAPPDATA%\pytacheck\pytacheck\Cache` |
| The app's state (`app.json`, `open.html`) | `~/.local/state/pytacheck` | `~/Library/Application Support/pytacheck` | `%LOCALAPPDATA%\pytacheck\pytacheck` |

The `XDG_*_HOME` variables are honoured wherever the platform-folder library honours
them. The Windows split between `pytacheck\pytacheck` and `scienceverse\pytacheck`
stays as it was, because ending it would move files.

### Overrides

Each override reads its `METACHECK_` name first, then its `PYTACHECK_` name.

* **Config:** `CONFIG` (`none`, or one file).
* **Data root** (packs, stores, trust, databases, `regcheck/`): `DATA_DIR`, else the
  platform data folders.
* **Cache:** `cache_dir()` and the app cache use `CACHE_DIR`, else the platform cache
  folders. The `.metacheck_*` caches use the option `metacheck.cache.dir`, then
  `CACHE_DIR`, then the working directory.
* **Log:** `LOG`, else `log/pytacheck.log.jsonl` in the platform data folder. It does
  not follow `DATA_DIR`.
* **LLM cache:** `LLM_CACHE_DIR` (old name first).
* **App state:** no variable.

A deployment that sets only `PYTACHECK_*` names resolves every folder as it did
before.

### Folders shared with 0.4.0a1

What each version finds in the shared folders:

* `config.json`, `app-keys.json`, `trusted.json`, `stores/`, the databases and the
  log have the same format in both, so each version reads what the other wrote.
* Installed packs: the install record is still written as `.pytacheck-install.json`,
  and the pack modules keep their internal `pytacheck_packs` names, so a pack
  installed by one version is valid in the other.
* The repo-info cache `.metacheck_repo_info_cache` sits under the cache root
  (the option `metacheck.repo_info_cache.dir`, else the option `metacheck.cache.dir`,
  else `CACHE_DIR`, else the working directory). It is in a platform cache folder only
  for the app. Where both versions use the same cache root, entries written by this
  version are misses for 0.4.0a1, which costs one fetch, and entries written by
  0.4.0a1 are hits here.
* `app.json` describes the running app. Only one app runs at a time, whichever
  version it is.

Run records and saved tables are written where you save results, not in these folders.

### Folders shared with R, and one that is not the package's

* **Shared with R on purpose:** the corpus cache `papers/` under
  `user_data_dir("metacheck", "scienceverse")`, which is R's folder, so a corpus cached
  by either package is reused. This is the one exception to "the folders are separate
  from R's". The `.metacheck_*` caches in the working folder are shared with R too.
* **Not the package's folder:** the installer's default home on Linux,
  `~/.local/share/metacheck` (`METACHECK_HOME` in `install.sh`), is R's data folder. It
  holds the installer's own Python and tool environment, not package data. It is a
  known exception, and the installer owns it.

## Logging

The package logs under `pytacheck` and `pytacheck.api`, and those names do not change.
Both loggers have a parent named `metacheck`, so a handler or a level set on
`metacheck` also applies to the package's records. Existing handlers on `pytacheck`
keep working, and `%(name)s` still shows `pytacheck`.

One caveat. `logging.config.dictConfig` disables existing loggers by default. A
configuration that names only `metacheck` therefore disables the `pytacheck` loggers,
because they are not name-children of `metacheck`. Set `disable_existing_loggers` to
`false` in such a configuration, or name `pytacheck` as well.

## Running in a container

Defaults baked into an image use the `PYTACHECK_` name (for example
`PYTACHECK_CACHE_DIR=/cache`), because a default on the `METACHECK_` name would beat
the old name you set yourself. Your own settings may use either name. The bundled
`docker-compose.yml` passes only the `PYTACHECK_` names, and requires
`PYTACHECK_API_KEY`, until a later release renames them. If you set
`METACHECK_CACHE_DIR` next to the image's `PYTACHECK_CACHE_DIR`, the clash line is
logged once at start-up, and your value is used.

## Known gaps

* Two developer tools read only the old names: `PYTACHECK_R_IMAGE` in the R image
  scripts `parity/r/docker/Rscript` and `parity/r/docker/build.sh`, and `PYTACHECK_RSCRIPT` in
  `benchmarks/compare_r.py`. With only `METACHECK_RSCRIPT` set, `compare_r.py` takes
  the `Rscript` on the `PATH` while the package takes the twin. The parity harness
  itself folds any `METACHECK_*` twin into its `PYTACHECK_*` name at start-up
  ([PARITY.md](PARITY.md)).
