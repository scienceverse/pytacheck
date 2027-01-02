# Changelog

This is the Python version of metacheck. It has its own version line, starting
at 0.4.0 (0.4.0a1 is the first release); the version does not follow the R
package's. The R commit each release is compared against is in
`parity/UPSTREAM.toml` and in the notes of the release.

## Unreleased

- **Fixed (reports):** with markdown-it-py 4.3 or later, a plain `<` in a text took everything up to the next tag of the paragraph with it: `small (p < .05) and <em>large</em>` became `small (p <em>large</em>`. With 4.4 or later the library's own rules for tags are used again.
- **Fixed (`concepts` extra):** `pip install "metacheck[concepts]"` no longer installs tokenizers 1.0, which removed the functions the local concept classifier calls. With it, `data_check` could not load the classifier, said so once, and used the rules or the LLM for column concepts instead.

### Upstream sync: metacheck 0.6.1.24 → 0.6.2.30 (`dev` at 96d834fd)

The parity checks now compare with metacheck 0.6.2.30. Four changes alter what an existing script gets:

- **Changed:** `report()` and `module_report()` write the checklist report by default, as metacheck does: the details of each check are folded, and the tables are static. `report_type("full")` gives the report of before.
- **Changed:** `text_search()` also searches the cells of a paper's tables, and so does every check. Each row is one line of text, in which a value below a heading that names a statistic is written as in a sentence. Tests and effect sizes that stand only in a table are found now, so `stat_check`, `stat_effect_size` and the p-value checks list more. `text_search(tables=False)` leaves them out. On 150 labelled papers, recall rises from 0.90 to 0.94 for p-values in tables and from 0.77 to 0.87 for the tests `stat_check` checks. In sentences, `stat_effect_size` finds 84% of the *t*- and *F*-tests (64% before), and it now lists the tests in tables too. The fit of a model ("Adj. R²" below a column "t") is not read as a test, which metacheck does (U382).
- **Changed:** `power` reports only the paragraphs in which the authors set out a power analysis for their own study. Most values are read from the text by rules, and a language model is asked twice: what the paragraph is about, and for the values. On 150 labelled papers, F1 rises from 0.52 to 0.78: no false alarm (23 before), 5 of 14 analyses missed (1 before).
- **Changed:** `ethics_check` says what kind of statement a paper has, what kind of data it uses, and how sure it is (`ethics_kind`, `data_source`, `ethics_flag`). With a language model the light can be red. On the same papers, F1 for "needs a statement" rises from 0.79 to 0.93.

Statistics and text:

- **Added:** `study_sections()` and `study_paragraphs()` say which study or experiment each section and paragraph belongs to.
- **Changed:** `marginal` knows more ways to call a p-value marginal and leaves out sentences that do not (F1 0.33 to 1.0, on 5 cases).
- **Changed:** `stats()` and `stat_check` read numbers as `extract_p_values()` does: decimal commas, raised points and powers of ten. `stat_check` says when a flagged p-value can be one that was corrected for several comparisons.
- **Added:** "n.s." directly after a test statistic is read as a p-value without a value, letters of Unicode's mathematical alphabets are read as ordinary letters, and formulas in Elsevier's XML are read as printed.
- **Fixed:** the subscript t of another symbol ("R t = 1.35") is no t-test.
- **Changed:** `stat_p_nonsig` has more flags and its advice follows the sentence. One model call that fails no longer makes the whole check count as failed.
- **Added:** the tables of Taylor & Francis's XML (OASIS model) are read with their cells, and every author note of a publisher's XML is kept as a footnote.

References, repositories and data:

- **Added:** `ref_pubpeer` gives the date of the last comment and PubPeer's notices. `ref_retraction`, `ref_pubpeer`, `ref_replication` and `ref_miscitation` say for how many references the search for a DOI failed.
- **Added:** `repo_check(resolve_unknown_dois=True)` and `repo_check(datacite_reverse=True)` find deposits through DOIs of unknown repositories and through DataCite (`unknown_doi_links()`, `datacite_related_deposits()`).
- **Changed:** a repository, DOI or registration is reported as one that does not exist only when the archive says so. A refusal or an error is named as such. A service that asks for a wait of more than 5 minutes is left out, with a message (`metacheck.max_retry_wait`).
- **Changed:** in a repository larger than the download limit, code, readmes and codebooks are downloaded first. All repositories of a paper together get at most twice the time limit of one, and many files of a GitHub or GitLab repository are fetched with git when it is installed.
- **Fixed:** tar archives with many files or special file names are unpacked, and a link to a file outside the archive is not followed.
- **Changed:** `data_check` and `codebook_check` no longer run for hours on a text file with one very long line, the metadata of very large repositories are made faster, and a report shows the first 20 rows of each data file.
- **Changed:** `reproducibility_check` downloads the files that the code names, keeps the log of each program, and does not prepare a run for which too little time is left.
- **Fixed:** `reg_check` works with the current RegCheck server. Do not use earlier results of `client="ollama"`: the local server gave the model the code of a PDF file instead of the text. `"groq"` is no longer a client, and comparisons that failed are counted as failed.

R engine:

- **Fixed:** the R engine runs the checks of metacheck 0.6.1.37 and later. They ask for longer table cells (`scroll_table(maxchars = )`), a setting the engine did not know, so `power`, `marginal`, `stat_check`, `funding_check` and five more modules failed. A setting that a later metacheck adds no longer makes a check fail.

Kept from metacheck's branch `shadow/audit-2-metacheck` (Jakub Werner's corrections, which `dev` does not have; `docs/UPSTREAM_ISSUES.md`, D182 to D197):

- **Changed:** the texts of all checks say what was counted and what the check could not know.
- **Fixed:** `ref_consistency` looks for the other half of a lost link before it reports a reference as not cited, `add_bib_match()` keeps earlier matches when a lookup fails, and an effect size belongs to the test it stands next to.
- **Fixed:** more statements are found and fewer other sentences are taken for one (conflicts of interest, funding, ethics, licences, shared data). A mention of where the disclosure forms are is no longer taken for a statement of interests (D189).
- **Fixed:** values of columns with personal information are left out of the description of a data file, and a table with more than 5,000 columns is described in outline.
- **Added:** `all_urls(scope=)`, and `use_bibr=True` by default in `all_urls`, `coi_check`, `ethics_check`, `funding_check` and `open_practices`.

Faults of metacheck 0.6.2.30 that pytacheck does not have: `d_rm` is 1.41 times too high (`U386`), spaces get lost between elements of a publisher's XML (`U381`), and table rows count in the test for a paper's language (`U383`).

## 0.4.0a3

Third pre-release on PyPI. Compared against the R package at commit
`d3f3679` (metacheck 0.6.1.24, `parity/UPSTREAM.toml`), plus the OSF 403
`User-Agent` hotfix from metacheck `#951` (0.6.1.33) and web service, API, MCP
and HTML report security hardening. Deliberate differences are listed in
`docs/UPSTREAM_ISSUES.md` (D87 to D181). Two changes alter existing scripts:
`report()` now also runs `data_check`, `codebook_check` and `scale_check` by
default, and `papers_load("joc")` loads the publisher's XML version unless
`version="grobid"` is passed.

### Fixed: the REST API, the demo site and the MCP server

- **Fixed (OSF and ResearchBox keys):** what the OSF answered for one sender's key is no longer given to another sender, or the other way round. An OSF refusal is kept for 5 minutes (`metacheck.osf.cache_ttl`), not until the server restarts, so a project that was made public is found. The file list and box info of a ResearchBox opened with its passcode are scoped by passcode hash both in memory and in the on-disk cache (`cache=True`), so they are never given for a link without that passcode.
- **Fixed (archives):** a `.zip` or `.tar` that could not be listed because its host was busy is listed by the next check. A server left it out until it restarted.
- **Fixed (spreadsheets):** a small `.xlsx`, `.ods` or `.fods` file that claims a huge sheet (or expands `<text:s>` spaces past 32,767 characters per cell or repeats blank cells/text excessively) is refused unconditionally at the row, column, cell, and text limits, and the report says why (`D180`). Blank rows with multiple empty cells no longer cause CPU spin in the streaming OpenDocument reader.
- **Fixed (data files on the site):** a job of `pytacheck site` and of the hosted app reads a data file of 50 MB or more in the watched second process, as elsewhere. It was reported as unreadable.
- **Fixed (rate limits):** a limit that was reached without a key, or with another key, no longer holds up requests with a key of their own — including across distinct LLM provider API keys on the same host. Concurrent threads sharing a check's wait budget synchronise updates under a lock.
- **Fixed (SSRF protection):** publisher supplement URLs and `http.safe_request()` block loopback, private, link-local / cloud-metadata, multicast, unspecified, reserved IP addresses, and `localhost`/`.local`/`.internal` hostnames both on initial lookup (after DNS resolution) and across every redirect hop, without affecting explicit local `bibr`, GROBID, or local LLM endpoints.
- **Fixed (REST API, waiting):** a check whose client went away gives up its place or ends its wait, and cancellation of an in-flight Python check signals stop and holds the slot until its worker thread finishes. A check with the Python engine waits at most 60 seconds in all for one service's rate limits (`D181`). Requests with their own keys acquire `_KeyGate` before taking a check slot so waiting behind an R run never starves Python checks. `GET /health` answers however many checks run, also while R is asked for its version.
- **Fixed (REST API, uploads):** an upload over the limit is rejected early by `Content-Length` and incrementally while streaming before full `/tmp` spooling, and parsed forms are always closed in `finally:`. A document that bibr says it cannot read is a 400 with the reason, on every route. Any other failure of the extraction is a 500 in JSON, and its text is in the server's log only. A `.tar.gz` with Latin-1 file names is checked.
- **Fixed (demo site):** a server that stops ends its running jobs within seconds, refuses new submissions once stopping, and deletes the folders of all its jobs, also with `--jobs-dir`. The folder for the jobs is recreated safely under lock when removed, and `--jobs-dir` refuses symlinks or directories owned by another user. A one-call route ends its job when the client goes away.
- **Fixed (MCP server):** it no longer ends on half an emoji (including in mapping keys and stringified values), or when its pipes are not UTF-8.
- **Fixed (all HTML reports):** the text and metadata (title, DOI, extraction notes) of a paper are shown as text. Until now a paper that holds `<script>`, `<img onerror=...>`, or crafted title/DOI/warning metadata could run script in its own report, and so hide a warning. Every HTML report (full, brief, simple, simple_brief and checklist) now keeps only the tags that the checks write themselves, sanitises YAML/header/DOI/extraction-banner/highlight metadata and brief-mode table cells, as the pages for data packages did before. The pages of other papers stay the same.
- **Fixed (checks that never ended):** one crafted line in a paper or a data file could keep a check busy for hours: a long list of words behind "Figure" (`figure_table_refs`), a run of carriage returns behind a word such as "amplitude" (the search for keys), and an unfinished tag with many no-break spaces (every report). All three are read at once now, with the same results for ordinary text.

### Fixed: OSF 403 block on `User-Agent: metacheck` (metacheck #951)

- **Fixed:** requests to the OSF (`_osf_headers()`, `_osf_pat_validate()`, `_osf_file_server_url()`) and the shared API-key check (`key_check_request()`) no longer send `User-Agent: metacheck`. Since 24 December 2026 the OSF refuses (HTTP 403) every request whose `User-Agent` contains `"metacheck"`, causing `repo_check`, `prereg_check` and the other checks to find no files or preregistrations on the OSF. They now use the HTTP client's default `User-Agent`; requests to other services still name `metacheck`.
- **Fixed:** a request that the OSF blocks is no longer reported as a private repository or registration. `_osf_blocked()` distinguishes an OSF client block (`{"code": "403", "message": "Forbidden", ...}`, without `"errors"`) from an API refusal for a private item (`{"errors": [{"detail": ...}]}`): `_osf_parse_response()` reports it as `"the OSF API did not answer"` (type `"error"`, so it is not cached and can be retried later), `osf_user_projects()` does not mark the project private, and `osf_get_all_pages()` / `_osf_fetch_guid_combined()` mark a blocked listing or lookup as `"request_failed"` rather than `"forbidden"`.

### Upstream sync: metacheck 0.6.1.2 → 0.6.1.24 (`dev` at d3f3679f)

The parity checks now compare with metacheck 0.6.1.24. Two changes alter what an existing script gets:

- **Changed:** `report()` and the preset `metacheck::default` now also run `data_check`, `codebook_check` and `scale_check`, as in metacheck. A report of a paper with shared data therefore downloads its data files (up to `max_file_size` and `max_download_size`) and takes longer. To leave them out, name the modules you want. The preset `metacheck::validated` has `scale_check` as well. `/paper/check` of the API runs the same modules as before when none are named, and with metacheck's own presets; `codebook_check` and `scale_check` run there when they are named.
- **Changed:** `papers_load("joc")` loads the version of a corpus that was read from the publisher's XML when there is one. The XML holds the text as the publisher wrote it, but it can hold fewer papers. Add `version="grobid"` to keep the papers from the PDFs, as before. A message says which version was loaded and how many papers it has. With `cache=True`, a cached version from the PDFs is used only when there is no XML version or GitHub cannot be reached. `papers_remove("joc")` deletes all cached versions of a corpus. `papers_available()` and `papers_load()` see all releases of a repository, no longer only the newest 30.

Experimental tasks in shared data:

- **Added:** pytacheck finds the files with one row per trial in a repository and describes the experimental task in them: its name, the program that wrote the files, the participants, the trials per participant, the columns with the response time, the right answers and the condition, the means and SDs over participants, and a split-half reliability. It reads files of jsPsych, PsychoPy, E-Prime, Inquisit, Gorilla, OpenSesame, lab.js and JATOS, tables that the authors made (text, Excel, R, JSON), and MATLAB files up to version 7. The files of one task are put together, and copies and cleaned versions of the same trials are not counted twice.
- **Added:** `scale_check` reports these tasks under the scales, says which files do not name their task, and names the tasks that the paper describes but the data do not show. Files that do not name their task, or that only their names keep apart, make the result yellow. When the data hold neither a scale nor a task, it gives general advice. `codebook_check` has the argument `extract_tasks`. When it runs before `scale_check`, the data files are read once for both.
- **Added:** `repo_file_metadata(folder, tasks=True)` describes the tasks in the RO-Crate, with the columns of other tables that hold the participants' averages and the lines of the authors' scripts that say which trials were left out. The tasks can be added to a description that was made without them.
- **Changed:** `tasks()` has 895 tasks (62 more) and a new column `source`.
- **Added:** `convert_behaverse()` turns a file of trials from Inquisit, E-Prime or jsPsych, or a table with Behaverse's own columns, into documents of the Behaverse data model (version 26.0608). `behaverse_validate()` checks such a document. `read_iqx()` reads the title, the description, the texts of the items and the name of the data file from an Inquisit script.

Repositories, data and code:

- **Added:** `repo_files_to_store(folder)` says which files of a folder of downloads to keep, so that the checks can run again without a download, and why each of the others can go.
- **Changed:** `code_check` and `data_check` no longer download the files of installed software, such as a `node_modules` folder in a repository (metacheck #920). A package list in such a folder no longer counts as the authors' own (`U357`).
- **Changed:** of more than 50 data files on disk with the same columns and a similar size, or when such files have more than 50 MB together, `data_check` reads 3 in full. The report says how many files were not read in full. metacheck does this from 10 files on, however small they are (`U376`). To read every file, use `from metacheck.utils import options; options({"metacheck.sample_similar": False})`.
- **Changed:** `reproducibility_check` no longer downloads an image, a sound or another media file before the run when the code only saves a file of that name. A file that the code reads is still fetched, also in some cases where metacheck leaves it out (`U358`, `U359`). The search for the files that the code names is faster: 4 MB of code took about a minute and now takes less than a second.
- **Changed:** `repo_check` takes a deposit that is linked only below the heading of the reference list for a cited one, also when the conversion found no reference list, and takes Zenodo's copy of a GitHub release by others for others' code.
- **Changed:** the RO-Crate writes a licence once that two platforms spell differently ("MIT" and "mit-license"; also the long names of the OSF, `U367`).
- **Fixed:** `repo_file_metadata()` describes a folder with a link to a file that is not there, such as a clone made by DataLad, instead of stopping.
- **Fixed:** a text file with a byte of 0 further down, as a program that broke off leaves it, is read (`U380`).
- **Fixed:** with `--offline`, `codebook_check` says that it did not look for data files.
- **Fixed:** `zenodo_upload()` gives an OSF project with the licence CC BY-SA 4.0 or CC BY-NC-ND 4.0 that licence (`U369`). These projects were uploaded as CC BY 4.0, or under the licence in the argument `license`. metacheck still does this.

Registrations:

- **Changed:** a PROSPERO review whose record does not show when it was first submitted, as in most records of 2011 to 2017, gets the day of publication as `date_registered`. The traffic light of `prereg_check` can change with it.
- **Fixed:** a PROSPERO review is found in the online snapshot by its CRD number. No review was ever found there, and PROSPERO was asked for each one.
- **Added:** the snapshot of a registry on your own computer can be a Parquet file, of which only the records you ask for are read (needs pyarrow). Without it the `.rds` file is read as before.

Papers, references and statistics:

- **Fixed:** a table with several header rows no longer loses its first row of values when the text recognition left out a `<tr>`. The header is now found by the schema version of the export, as in metacheck.
- **Fixed:** "References Cited", "List of references" and "References:" name the reference list too, so the p-values in the titles of cited articles are not counted with the paper's own (`U351`). An appendix, supplementary analyses, a further study or figure captions after the reference list are no longer taken for a part of it, so their p-values are found (`U377`).
- **Fixed:** "ω² p = 0.46", partial omega squared, is no p-value (`U378`).
- **Fixed:** `stat_effect_size` keeps each effect size with its own test in papers from bibr when a number stands twice in the sentence, and no longer lists a confidence interval of d as an effect size.
- **Fixed:** a reference keeps the DOI in the reference list when the record matched to it has none (`U363`). Before, a retraction could be missed. A reference with records from two services counts once (`U364`).
- **Changed:** `ref_replication` also looks for a replication that the paper already cites among the references without text.
- metacheck now makes most of pytacheck's corrections for the signs that Grobid misreads (`U281`; pytacheck still puts back more, see below) and the same ones for references that are not linked to the text (`U282`), and its p-value modules now say that they read tables (`U275`). 71 marks of known differences are gone for this reason.

Faults of metacheck 0.6.1.24 that pytacheck does not copy are `U294` to `U380` in docs/UPSTREAM_ISSUES.md (`U349` lists points that stay as in metacheck). For example, pytacheck finds the trials of a file with a title above the names of its columns, does not take `isError` for right answers, does not count the sessions, runs or blocks of a participant (`1001_s1.csv`, `1001_s2.csv`) as several participants, writes the times in Behaverse documents in seconds, as the schema asks, and keeps the numbers of several papers apart.

### Fixed: analysed data taken for shared code

- **Fixed:** `open_practices` no longer takes "The datasets analysed during the current study are available on request", the standard sentence of BioMed Central and other publishers, for shared code, nor the accession code of a database (`U286`). Every word that starts with "analy" stood for code; now only "analysis", "analyses", "analytic" and "analytics" do. "Syntax", "do-file", "notebook" and "codes used" now stand for code themselves, so that "the syntax used to analyse the data" is still found. In 1,000 papers of *BMC Oral Health*, metacheck's `code_sharing` is wrong for this reason in 437.

### Fixed: ethics and conflict-of-interest statements

- **Fixed:** `ethics_check` counts "Not applicable" as the first sentence below a heading that names the ethics approval, statement or review, as it did with heading and answer in one sentence (`U288`).
- **Fixed:** `coi_check` shows "The authors report no relevant disclosures" below the heading "Disclosure", the statement of *Neurology* and its sister journals, instead of another sentence with the word "disclosure" (`U287`). Sections that Grobid or bibr marks as a conflict of interest but that have another heading, such as "Consent to participate", "Abbreviations" or "Financial Disclosure", are no longer shown as the statement; one that bibr marks still is when nothing else is found and its text is about interests. In 112 recent papers this gave another statement than metacheck in 51 results.
- **Fixed:** `coi_check` finds the statement below "Conficts of Interest", whose "fl" was read as "f", and below headings such as "Statement of Interest" and "Author Disclosures" (`U287`). It no longer ends a statement at "patent No.", and shows the whole paragraph that Grobid marks when this paragraph starts with "Competing interests" (`U293`).

### Fixed: chi-squared tests, eta squared and effect sizes

- **Fixed:** `stats()` finds chi-squared tests that are printed with the sign "²" (`χ²(1) = 5.24, p = .022`), and a partial eta squared with the 2 before the p (`η2 p = .11`) no longer lowers the `apa_factor` of the test before it (`U285`). In 447 papers of the *Journal of Cognition*, R finds 30 more chi-squared tests with the same change, and the `apa_factor` is below 1 for 15 tests instead of 404. In papers read by bibr, `stats()` and `stat_check` show the sentence as the paper prints it, no longer with signs of their own such as `d_z`.
- **Fixed:** `stats()` and `stat_check` find tests whose minus has a space after it (`t(28) = − 2.20, p = .036`; `U292`).
- **Fixed:** `extract_eq()` reads negative numbers printed with an en dash (`t(92) = –5.33`), as the *Journal of Cognition* prints them (`U290`). They were lost in papers read by bibr, which keeps the printed sign: 48 statistics in 8 of 112 recent papers.
- **Fixed:** `stat_effect_size` lists an effect size once when bibr gives it in the text and as a structured result in two spellings (`ηp²` and `η2 p`, or `1.0` and `1.0 × 107`), and keeps "adjusted" before R², also before a negative value printed with a dash (`adjusted R² = –.02`), and "partial" before η².
- **Fixed:** the p-value directly after a statistic with a square, such as `χ² P = 0.0037`, is read when the text has the sign "²", as in papers from bibr (`U291`). It was taken for an eta squared that had lost its letter. The p of an effect size (`ω²p = .11`, `R²p = .11`) is still not read as a p-value.

### Fixed: sections taken for the reference list

- **Fixed:** in papers read from Grobid's files or a publisher's XML, a heading such as "Leadership style preferences", "Reference group" or "Reference genome" no longer makes its section, and the sections after it, the reference list (`U289`). The modules leave the reference list out, so they missed the statistics in this text: in one of 112 recent papers, 9 of 20 p-values. The same change is in metacheck (#939), without the names "References cited", "Notes and references", "List of references", "Selected references" and "Bibliographic references", which pytacheck also knows.

### Fixed: links and full stops in papers read by Grobid

- **Fixed:** a printed link that was divided at the end of a line ("Sup- plementary") is replaced by its address once; until now both were in the text. So is a link that writes a sign of the printed address in another way (`%26` for `&`). A space between a word and its full stop is removed also when a citation follows.

### Fixed: more signs and Greek letters that Grobid misreads

- **Fixed:** statistics are read when Grobid reads `=` as the fraction one quarter (`F(1,13) ¼ 0.06, p ¼ .811`), mostly in Elsevier's journals (`U281`). A real quarter stays in files where `=` is read correctly, and "¼ of" stays in every file. `6 ¼` stays as well, as that is how `≠` is read, unless the 6 ends a longer number and another number follows (`F 1, 106 ¼ 20.9`). When the decimal point of such a file is read as a colon (`p ¼ 0:042`), it is put back in numbers after a comparison.
- **Fixed:** eta, omega and chi squared are read when Grobid reads the Greek letter as another letter (`g 2 p = .21`, `Z 2 p = .21`, `v 2 = .21`, `c 2 (1) = 4.1`, `␩ 2 = .23`, mathematical letters, characters of the Symbol font) or leaves it out (`2 p = .21`, `2 (1) = 4.1, p = .043`, `GLMM: 2 = 44, p < .001`) (`U281`). `stat_effect_size` finds these effect sizes again, and `all_p_values` no longer takes a partial eta squared such as `g 2 p = .21` for a p-value. `g`, `Z` and `v` are read as eta or omega after an F-test, for a value below 1, and then also in the rest of the file. A missing eta is put back only next to the p-value of an F-test (in APA's journals, see below, also in other places). In a file without such an F-test, `g 2 p = .21` after a t-test still counts as a p-value. Papers saved after reading have to be read again from their TEI file to gain the signs. metacheck has most of these repairs since 0.6.1.18–0.6.1.20; `U281` lists what pytacheck adds.

### Fixed: tables with "P-value" as a title over several columns

- **Fixed:** the p-values of a table are read when "P-value" is printed once, over several columns such as the contrasts "Cut", "Linear" and "Quad". What a column holds was read from the last part of its header ("P-value / Linear"), so these columns counted as unknown and their values were lost. A title that is nothing but the name of a p-value ("P-value", "p", "Sig.") now decides for a column whose own name is no statistic. In 420 papers read by bibr, `extract_p_values()` finds 3,588 p-values in tables instead of 3,572. The same change is in metacheck.

### Fixed: deposits by an institute below the authors' university

- **Fixed:** `repo_check` recognises a deposit by an institute, hospital or lab below the authors' university in papers read with bibr. When bibr fills the `institution` of an affiliation ("Radboud University"), only that name was compared with the organisation that made the deposit, and "Donders Institute", which bibr keeps in `department`, was taken for someone else's. The department is now compared as well. Of 482 such institutes in 1,783 affiliations, 468 are found instead of 15. bibr fills the institution in its XL mode today, and will in its Standard mode.

### Fixed: signs that Grobid misreads in APA's journals

- **Fixed:** `=`, `<`, `>`, minus, significance stars and Greek letters are put back when Grobid read them as other characters, as it does in APA's journals until March 2021, and `p , .001`, `p # .002` and `P 5 0.04` are read as `p < .001`, `p ≤ .002` and `P = 0.04` in some later articles, also of other journals (`U281`). Until now `all_p_values`, `stat_p_exact`, `stat_p_nonsig`, `stat_check` and `stat_effect_size` missed most results in these articles. metacheck repairs these signs too since 0.6.1.18.

### Added: self-hosted models

- The Python API now accepts a [self-hosted model](docs/ENVIRONMENT.md#self-hosted-models)
  without a cloud key. Set `METACHECK_LLM_MODEL` to a model under `ollama/`,
  `lmstudio/` or `vllm/`. When one of these servers reports that structured
  output reached the token limit, Python skips repeated attempts at the same limit.
  Check existing model and endpoint settings before upgrading. An existing
  local model setting can enable processing of uploaded papers on startup.
- `serve` stops with a message, before it changes anything, when `METACHECK_LLM_MODEL` has no model
  after the slash or `METACHECK_LLM_MAX_CALLS` is not a whole number of 1 or more.
- `VLLM_BASE_URL` works everywhere, as `OLLAMA_BASE_URL` and `LMSTUDIO_BASE_URL` do. A blank
  address counts as unset.

### Upstream sync: metacheck 0.5.2.39 → 0.6.1.2 (`dev` at 163b0a4)

- **Changed:** the parity checks compare metacheck with upstream `dev` at `163b0a4f` (0.6.1.2) instead of `017a89a` (0.5.2.39). Every parity golden, accuracy golden, and the R reference image were regenerated, and `FLoRA`, `retractionwatch`, `miscite`, `scales` (1,601 instruments), `journal_names`, `journal_successions`, `spelling_variants`, `repo_registry.tsv`, `prereg_registries.tsv`, `prereg_registry_fields.tsv`, `_report.qmd`, `paper-bibr12.json`, and `key_patterns.COPYRIGHT` were refreshed.
- **Added:** per-module `llm` argument (`llm=True/False`, defaulting to `llm_use()`) and `ModuleOutput.llm` across all built-in modules (`#894`), scoped thread-safely for parallel runs; `metacheck.mcp` (`metacheck_mcp_server()`, `metacheck_mcp_tools()`); `extraction_quality()` (`metacheck.papers.extraction`); R-parity corpus aliases `read_bibr_corpus()`, `list_bibr_corpus()`, `write_bibr_jsonl()`.
- **Added:** `scale_check` built-in module (`metacheck.modules.scale_check`), longitudinal scale occasion merging (`metacheck.datacheck.scale_occasions`), and incremental RO-Crate parts persistence (`metacheck.fair.rocrate_parts`) with `metacheck:scoredAs`/`occasion`/`totalOnly` and download/read status metadata in `repo_file_metadata()`.
- **Added:** `metacheck.prereg` package with `registration_ids()` and 11 trial/preregistration registry readers (`ctgov_info`, `prospero_info`, `isrctn_info`, `drks_info`, `euctr_info`, `ctis_info`, `aea_info`, `pcte_info`, `asr_info`, `inplasy_info`, `ictrp_info`), online Parquet snapshot failover (EOSC → GitHub via `metacheck.db.online`), OSF snapshot lookup and zero-request `license_id` resolution, `sample_size` / `sample_size_text` split (`#889`), and full integration into `prereg_check`.
- **Added:** `metacheck.db.online` shared snapshot/daily-update layer across `FLoRA`, `retractionwatch`, `pps`, and new `metacheck.db.journals`; `metacheck.db.scienceverse` (`scienceverse_search`, `scienceverse_table`, `scienceverse_sql`); `metacheck.db.semanticscholar` (`semanticscholar_query`); `doi_ra`, `doi_csl`, and `datacite_query`.
- **Changed:** full `ref_accuracy` rewrite (`requires=["network"]`, 10 mismatch tiers, HTML `<del>`/`<ins>` diffs, spelling variants, journal lists, `doi_ra`/`doi_csl` fallback, Crossref date lookup, Crossref → DataCite → Semantic Scholar title cascade, `semantic_scholar=True`, `min_mismatches` deprecated); removed `ref_accuracy` from the offline accuracy matrix; updated `ref_summary` tier labels and added `_ref_checked_text()` across `ref_miscitation`, `ref_pubpeer`, `ref_replication`, `ref_retraction`.
- **Changed:** `repo_check` removes `osf_license` (using zero-request `license_id`), adds `check_ownership=True` with standalone wording, `group_by_repo`, and similar-zip sampling (`metacheck.archives.similar_files`); `download.py` and `zip_peek.py` add per-run download/read time limits, priority chunking, and sequential timed throttling; `data_check` adds `.rds`/`.RData` non-tabular object summaries (Python + C readers, without invoking R), similar-file/zip/gz sampling, `max_read_time`, `memory_guard_min_gb` (default 1 GB), and overhauled `data_study_roster`; `report_qmd()`/`checklist_qmd()` defang knitr code and Quarto shortcodes (`#854`) and `scroll_table()` adds key-centred and HTML-aware cell truncation (`#846`).
- **Changed:** merged bibr v13 `text.kind` and `bib_author`/`equation`/`stat` tables into `BIBR12_COLS`/`BIBR12_TABLES` (stripping on v12 write) matching upstream `10bea4ce`; ported DOCX `#858` `?`/`!` reference split, GROBID DOI-strip/raw-reference filter, 4TU UUID repair, `funding_check` `funder`/`funder_doi` fallback, and JASP/OMV reliability/CFA/SEM item sets.
- **Changed:** upstream adopted 27 previously marked divergences (`D90`, `D173`, `D174`, `D175`, `U12`, `D81`, `U119`, `U271`); their stale marks were removed. Re-marked `U265` and `U269` (reverted upstream in 0.6.1.2) and recorded `U276`–`U280` and `D179`.

### Fixed: references without a row in the text are checked too

- **Fixed:** `ref_table()` left out each reference without a row in the paper's text, which is what a bibr export has when bibr could not match a reference to the text. `ref_retraction`, `ref_replication`, `ref_pubpeer` and `ref_miscitation` never checked the DOI of such a reference, `ref_summary` did not list it, and `ref_consistency` reported its citations as missing from the bibliography. `ref_table()` now has every reference, with a missing `text` for these. In 420 bibr exports of open papers they are 126 of 23,124 references (in 86 papers), 59 of them with a DOI, and all 189 citations that were reported as missing cited one of them. metacheck keeps them too since 0.6.1.16 (U282).
- **Changed:** the reports of the reference checks show such a reference by what the reference list has of its authors, year, title, journal and DOI. `ref_accuracy`, which did check it, wrote "NA" for a detail the list does not have.

### Upstream sync: metacheck 0.5.2.26 → 0.5.2.39 (`dev` at 017a89a)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at `017a89a` (0.5.2.39) instead of `3b373fb` (0.5.2.26). Every golden (including accuracy goldens) and the R reference image were regenerated, and `retractionwatch`, `scale_meta`, `scale_items`, `scale_scoring`, and `en_us_words` resources were updated.
- **Added:** `tortured_phrases` module and `pps_tortured()`, `pps_date()`, `pps_update()` (`metacheck.db.pps`), screening papers against the Problematic Paper Screener tortured-phrases database (with automatic fallback to the weekly GitHub backup). `author_check`, `figure_table_refs`, and `license_check` are now upstream metacheck modules in `pack.json` with parity coverage.
- **Added:** rule-based scale detection (`scale_candidates`, `scale_evidence`, `scale_names`, `scale_reliability`, `scale_rule_weights`, `scale_items`) wired into `codebook_check(scale_method=...)`, OSD 1.1.0 output (`scale_unassigned`, `column_names` provenance), and `repo_file_metadata(..., scales=True)` / `licence` in RO-Crate output.
- **Added:** Grobid `published_date` extraction (`_grobid_published_date`); Retraction Watch `retraction_date` column and `notice_after_paper` in `ref_retraction`; `published_date` + 1-year filter in `ref_replication`.
- **Changed:** `.docx` reference extraction adds Paperpile, Citavi, EndNote `EN.JS.CITE`, footnote/endnote citations, tag-crossing xref wrapping, reference-list end detection, and reference deduplication.
- **Changed:** `funding_check` strips CRediT `"Funding acquisition"` role phrases before matching, recognises funding-named section headings (including mixed headings), reads `info.funding_statement` (`_funding_declared_statement`), expands `get_common_6` / adds `get_common_7`, and tightens `overinclusive=True`. Per maintainer decision, pytacheck keeps `use_bibr=True` by default on `all_urls`, `funding_check`, `ethics_check`, `open_practices`, and `coi_check`.
- **Changed:** `data_check` defaults `careless=False`, vectorises `longstring()`, adds block-wise streaming readers for large `.xlsx`/`.ods`/`.fods` workbooks (`_spreadsheet_blocks`), adds memory-guard subprocess protection (`METACHECK_MEMORY_GUARDED`, `_memory_guard`), shared file read cache (`_read_file`), answer ordering (`_col_answer_order`), and recoded/reversed copy detection (`copy_of`, `copy_how`).
- **Changed:** JASP ≥0.17 `Column_<id>_DBL` + `Labels.originalValueJson` and jamovi `.omv` byte-offset string/xdata readers; `llm()` list-valued field unnesting on 1-row results; `reproducibility_check` renders script output in escaped `<pre class="repro-output">` blocks (matching upstream `#814`), adds sysreqs fetching/splitting, `RETICULATE_PYTHON_FALLBACK`, capture isolation, `"uv bootstrap failed"` classification, and non-UTF-8 escape safety; `repo_ownership` README cut-trim + Latin-1 fallback; `metacheck.api` defaults to `report()`'s default modules (minus package-only modules) and accepts `modules=all`.
- **Changed:** upstream adopted 56 previously tracked pytacheck fixes/behaviours (`U15`, `U131`, `U244`, `U252`–`U254`, `U259`–`U262`, `U264`–`U266`, `U268`–`U273`, `D62`, `D67`, `D75`, `D84`, `D90`); their stale parity marks were removed.

### Changed: the R engine behind the REST API is limited, isolated and says what ran

- **Changed:** an R run of `/paper/check` has a time limit (`METACHECK_R_TIMEOUT`, 240 seconds; then a 504 with `"code": "engine_timeout"`), runs in an R slot of its own (`METACHECK_API_MAX_R_RUNS`, 1; it no longer takes a slot of Python's checks), waits for one at most `METACHECK_R_SLOT_WAIT` seconds (300; then a 503 `engine_busy`), and stops when the client goes away, or at once when the server is told to stop (SIGTERM or SIGINT: a 503 `engine_stopped`, also for a request waiting for an R slot, and no R run starts after that). `GET /engines?refresh=1` and a first look at R take an R slot too (10 seconds at most), and keep it until R has answered. A server where R cannot run metacheck answers `engine=r` with a 503 `engine_unavailable` (it was a 400), also when R does not answer its version check within 60 seconds (kept for 60 seconds, then R is asked again); R failing is a 500 `engine_failed`. The R engine's errors have a `code`. See docs/API.md.
- **Added:** isolation (docs/R_ENGINE.md, Isolation): `METACHECK_R_RUN_USER` and `METACHECK_R_RUN_DIR` make a server that runs as root hand each run's folder to an unprivileged run user and start a wrapper `Rscript` that drops to it, with only the locale, `PATH` and `R_*` variables. pytacheck running as root without a run user refuses the R engine everywhere (the API, the app, `pytacheck r-engine`). Run users are told apart by uid (two names of one user, one in root's group, the system's shared `nobody`, or one in its group, 65534, are refused), and the folders above the run folder must be root's. R refuses to run unless it runs as the run user, with the run user's group and no group of root's (`run.R` checks R's user and group ids before it reads the paper, and the result names its user), so a wrapper that does not drop to the run user and its group fails every run. A run user belongs to one process at a time: a server takes a lock for each run user when it starts (`run-user-<uid>.lock` in `METACHECK_R_RUN_DIR`, `flock`) and keeps it while it runs; it runs R as, ends the processes of and removes the run folders of only the run users it holds, skips one another process holds (with an error in the log) until that process lets go of it, and answers `engine=r` with a 503 `engine_unavailable` while it holds none, while Python's checks run. Outside a server each run takes the lock of a free run user for its own length. Every run has a folder of its own with R's `TMPDIR` in it and the paper in `paper/` under its own name; a server that starts removes the run folders a killed server left. R never gets the server's own keys (the API's bearer key, the hosted app's tokens), isolated or not.
- **Changed:** when an R run ends, every process it started is ended before its result is read, also those in a session of their own (processx children); with run users, every process of the run user, all at once (`kill(-1)` as the run user, so a process that keeps changing its pid cannot slip past), before and after each run and when the server starts and stops; when a process of the run user stops the helper that sends that signal (it runs with the run user's uid), the user's processes are stopped and killed from root, pass after pass, and the helper is tried again. The helper runs in a group of its own (65534, with no other group), so the run user's processes can stop or kill it but cannot trace it or change what it does. A run user counts as having no process left only once that signal has gone through (the helper says so by its exit status; one that failed, such as a `setpriv` that refuses its options, is logged); until then a run on it is answered with a 503 `engine_busy`, so a process that keeps changing its pid and stops the helper keeps the run user from being used rather than meeting the next run. A run does not start while its run user has a process left. R's process group is ended also when R ended by itself. R's result is read without following a link, only as a plain file of the run user's, at most 16 MiB; R's error output is read from a pipe, of which only the last 64 KiB are kept.
- **Added:** `engine_build` on every `/paper/check` answer (`bridge_version`, `bridge_commit` from `METACHECK_BUILD_COMMIT` or `PYTACHECK_BUILD_COMMIT`, `r_version`, `metacheck_version`, `metacheck_commit`, `isolated`), `GET /engines` (`?refresh=1` checks R again) and the `chain` field of `/paper/check` (default `false`; R only). `metacheck.rengine.info()` and runs name R metacheck's commit (`RemoteSha`); `engine_build` is what R said when asked with no paper, and a run that names another build is a 500 `engine_failed`.
- **Added:** the r-engine CI job: Debian 13's R with R metacheck at a pinned commit (`ci/r-engine/`), `pytest -m r` and, as root with a run user, `-m "r or r_root"`, with `METACHECK_REQUIRE_R=1` (a skipped real-R test fails). New marker `r_root`.
- **Added:** `engine` (`python` | `r`, default `python`) and `deadline_seconds` on `POST /package/check`, and `engine` + `engine_build` on every `/package/check` response. With `engine=r`, archives (uploaded, or downloaded from `link` under `HOSTED` limits in one of the checks' slots, as with Python) unpack straight into `METACHECK_R_RUN_DIR`, ownership is handed recursively via `lchown` without following symlinks, and `run.R` runs R metacheck's repository chain (`repo_check`, `code_check`, `data_check`, `codebook_check`) via `report_module_run()` with `local_only = TRUE` and `metacheck::test_paper()` (`metacheck.rengine.run_repository()`). Package R runs share the R slot, wait at most 60 seconds for it and as long for a free run user, refuse with 503 `engine_busy` before starting R when fewer than 60 seconds of `deadline_seconds` remain, give a link's download what the deadline leaves less those 60 seconds (at least 10 seconds, at most the hosted download limit, and held to it as every repository download is; behind a configured HTTPS proxy it holds less strictly, so there a slow host can take some of that minute and the answer can come after `deadline_seconds`), bound R's run time to `min(METACHECK_PACKAGE_R_TIMEOUT, remaining - 15)` (default `METACHECK_PACKAGE_R_TIMEOUT` 300 seconds, reported in `GET /engines`), and stop R on client disconnect; a request cancelled while R runs stops R and keeps its R slot until R has ended. `ci/r-engine/` installs the repository modules' Suggests binaries for real-R package tests.
- **Fixed:** `POST /package/check` (either engine) shows a package's file names and what its files say (a codebook's descriptions, a script's paths) as text in `report_html`: of the markup in them, only the harmless kinds the checks write themselves are kept (links to web addresses, emphasis, line breaks, a `<span title>`, a chart as a `data:` image, a style that colours or sizes but does not move anything), and only as a tag closed again on the same line (a table cell ends what is left open in it), so that a tag left open in a name (`<b>x.csv`) cannot take in the rest of the page; a markdown image is shown as text, so the page loads nothing from elsewhere; a name in a code block is shown as it is (`metacheck.report.inert.inert_report_html`). `checks[].result` stays plain text, as the checks wrote it. In every report, a bracketed span (`[text]{key=value}`) writes an attribute other than `title`, `lang`, `dir`, `role`, `data-*` and `aria-*` as a `data-` attribute, a callout's classes are escaped in its `class`, and text that looks like the mark of a report's table no longer empties the report.
- **Changed:** an `engine=r` package check also stops while its archive is being unpacked, when the client goes away, the server stops or fewer than 60 seconds of `deadline_seconds` are left (503 `engine_stopped` or `engine_busy`), not only once it is unpacked. `metacheck.datapackage._open.unpack_package()` takes a `check` callable for this, called as it unpacks.
- **Fixed:** the error text of an `engine=r` package check names the files R read within the package (`package/...`), not the run's folder on the server.
- **Added:** `POST /package/fetch` (off unless `METACHECK_PACKAGE_FETCH` is `on`, or `only` for a server that answers this route and `/health` and nothing else; a server without an API key answers it with a 503 `no_api_key`; concurrency-bounded by `METACHECK_API_MAX_CHECKS`, its slot held until the answer has been sent; stopping on client disconnect) fetches a repository `link` under `HOSTED` limits with `credentials=False` without unpacking it, streaming the raw archive bytes with `X-Package-Name`, `X-Package-Host`, `X-Package-Canonical-Link`, `X-Package-Ref`, `X-Package-Size`, `X-Package-Filename` and `X-Package-Truncated-Files` headers.
- **Added:** `METACHECK_PACKAGE_LINKS=off` (default `on`) disables `link` submissions on `POST /package/check` (400 `refused_link`), accepting uploaded archives only; it does not switch `/package/fetch` on or off.
- **Changed:** repository links are fetched more carefully (`metacheck.datapackage._remote`): every redirect must stay on its host kind's allowlist (`ALLOWED_HOSTS`, else `refused_link`); without an HTTPS or ALL proxy, each connection goes to an address that passed the check, keeping the `Host` header and TLS SNI, trying the name's next address when one cannot be connected to and looking a name up again when its lookup fails; certificates follow `SSL_CERT_FILE` and `SSL_CERT_DIR` as the shared client's do. When Zenodo answers `files-archive` with 403 (as it now does for open records), the record's files are listed (`/api/records/<id>/files`, else `/api/records/<id>`) and downloaded one by one, at most 50 (`ZENODO_MAX_FILES`) within the same byte and time limits, into a `.zip`. `PackageError` has a `code` (`not_found`, `private`, `too_large`, `not_archive`, `host_limit`, `unreachable`, `refused_link`, `unpack_limit`; `PACKAGE_ERROR_CODES`), which every 400 answer of `/package/check` and `/package/fetch` carries (with `invalid_request` for a malformed form), and refusal texts no longer contain the link. `fetch_archive_info()` returns a `FetchedArchive` (path, canonical link, size, ref, `truncated_files`). A download is read as it arrives, not in pieces of a MiB, so a stop (on `/package/fetch`, the client going away) or the time limit takes effect at once; the time limit also covers name lookups (each at most 20 seconds, `LOOKUP_SECONDS`), connecting, the waits before another try (a `Retry-After` included) and response headers: no wait is set longer than the time left, and the download's connections are shut down at its deadline (behind a configured proxy, the proxy's answer to `CONNECT`, and with an `https://` proxy the whole tunnelled connection, are limited per read only). Every request asks for `Accept-Encoding: identity`, and an answer compressed in transit is refused (`not_archive`). With an HTTPS proxy, a host the proxy is not bypassed for (as urllib reads `NO_PROXY`) goes through it, named to the client explicitly, and no other host does. A file's own OSF link (`osf.io/download/<id>`) is followed to OSF's object storage (its hosts are on the OSF allowlist). An IPv6 address carrying a private IPv4 address (NAT64's `64:ff9b::/96`, IPv4-translated `::ffff:0:0:0/96`, IPv4-compatible `::/96`) and site-local `fec0::/10` are refused like private addresses. The PsyArXiv download no longer asks a file host whose name its address check could not look up (in 20 seconds): it stops with "PsyArXiv did not send the file". A 403 with `Retry-After` (GitHub's secondary limit) is `host_limit`, not `private`, and is not worked round with Zenodo's per-file listing.
- **Added:** `report_style` (`pytacheck` | `checklist`, default `pytacheck`) on `POST /paper/check`, and `report_style_used` on every `/paper/check` response (`null` when `report=false`). `report_style=checklist` requires `engine=r` and `report=true` (otherwise 400): `run.R` runs the modules once under `metacheck::report_type("checklist")` (preserving `chain` as requested), shapes those outputs like `report_module_run()` and builds R metacheck's static checklist page from them. Paper text is never rendered as R Markdown: `metacheck::report_qmd()` only assembles the page's Markdown, its tables become static HTML tables through `metacheck::report_table()`, and Pandoc on `PATH` (2.15 or later) converts it with `--sandbox`, no template and nothing embedded or fetched, for at most 30 seconds (less when the run's time limit leaves less) and with a 512 MiB heap, taking no YAML metadata, LaTeX macro definitions or footnotes from the text; the paper's title and DOI are HTML-escaped. The modules' text is sanitized on its own, without the template's class names and section ids, so the sanitized text cannot close the template's elements or add a check of its own; Pandoc reads the paper's text and the template's layout as one document, so some paper text can still upset that layout while the answer says `checklist` (that text still gets none of the template's classes or ids); sanitizing runs in a process of its own for at most 20 seconds. A client chooses how to show `report_html` from `report_style_used`, not from the style it asked for. pytacheck sanitizes the page with an allowlist (nh3, new in the `api` and `r` extras) and adds a Content-Security-Policy that allows no script and no request before it reports `report_style_used: "checklist"`. The page is capped at `METACHECK_R_CHECKLIST_MAX_BYTES` (default 8 MiB); if it cannot be built, is unsafe or exceeds the cap, the check run still succeeds and falls back to pytacheck's layout with `report_style_used: "pytacheck"`. With the checklist, `results[*].report` holds the modules' reports as written for it (a "Learn More" block is a `<details>` element, not a callout); lights, summaries and tables are unchanged. `ci/r-engine/Dockerfile` pins Debian 13 `pandoc` (`3.1.11.1+ds-2`, `--no-install-recommends`, zero compilers) for real-R checklist tests.
- **Fixed:** a request cancelled through an anyio cancel scope while R runs (as when an app runs the API inside a time limit of its own) no longer keeps the event loop busy until R has ended, which could also make stopping R take minutes: it stops R at once and waits, idle, until R has ended, still keeping its R slot (`/paper/check`, `/package/check`; `GET /engines` waits for R's version check the same way).

### Added: the demo site (`pytacheck site`)

- **Added:** `pytacheck site` serves a one-page website and a web interface under `/api`, the Python version of the Metacheck demo site on SURF Research Cloud (`metacheck.web`, needs only the `api` extra). A paper (PDF, bibr JSON or GROBID XML), a `.zip` of a data and code folder, a repository link or a PsyArXiv preprint goes in; an HTML report (or JSON) comes out. The routes, fields, status codes and limits follow that site: `POST /api/jobs` (202), `GET /api/jobs/{id}` and `/result` (409 before the end, 422 if it failed), the one-call routes `/api/report`, `/api/check`, `/api/convert` and `/api/repocheck`, `/api/modules` and `/api/health`. 2 jobs run and 20 wait (503 beyond), each in a process of its own, for at most 30 minutes; a result is deleted 60 minutes after it ends. See docs/SITE.md.
- **Added:** the website: a paper tool with the list of checks, a repository tool that packs a dropped folder into a `.zip` in the browser (JSZip 3.10.1, MIT) after checking its size and file count, a status box with the place in the queue, the step and a progress bar, and pages for ResearchBox and PsyArXiv. It loads nothing from another site (Cabin font, SIL OFL, and the script are served from the package) and works from a phone's width.
- **Added:** `METACHECK_PSYARXIV_API` (docs/ENVIRONMENT.md).
- **Added:** NOTICE credits the demo site's own pages, style and script, which the website is ported from (Daniel Lakens, GNU AGPL-3.0).
- **Added:** the site makes the checklist report (`report_type=checklist`, which the website always asks for), checks a ResearchBox box from its number or peer-review link (listed through ResearchBox's API first, so a box over the limits is not downloaded; it needs the visitor's or the server's ResearchBox key), uses every `key_<service>` through `api_keys_use()`, `key_researchbox` and `key_openalex` too, and lists the server's refused or used-up keys in `/api/health` (`key_problems`).
- **Changed:** the download of a GitHub link (`metacheck.datapackage.open_link()`) takes the token set for the session (`github_pat()`, `api_keys_use()`) before this computer's.
- **Not done yet:** `run_code` is off unless `--run-code` is given and Docker runs; `crossref` only reaches GROBID.
- **Fixed:** the site's job queue woke its clean-up thread instead of a worker when a job arrived, so a job could wait until the next one came.

### Added: a weekly report of the metacheck commits past the pin

- **Added:** the Upstream watch workflow (`.github/workflows/upstream-watch.yml`, weekly and by hand) runs `scripts/upstream_watch.py`, which reports the metacheck `dev` commits that the pin in `parity/UPSTREAM.toml` does not have yet, with the files they change: module files (`inst/modules/`) and R helpers (`R/`) first, each with its Python files from `porting/map/` (or from `porting/symbols.json` for a file the map does not list). Files GitHub's comparison gave no line count are shown without one, not as unchanged. When the pin is not on `dev`, the report also says how many files differ between the pin and the `dev` head, so a rewritten `dev` is told apart from new work. The report goes to the run's summary. When the repository variable `UPSTREAM_WATCH_ISSUE` is `true` (or a run by hand asks for it), it also goes to one issue labelled `upstream-watch`, which is opened while the pin is behind, refreshed when metacheck moves again and closed once a port has caught up; a closed issue is reopened only when metacheck has moved since, so an issue someone closes stays closed until then. It only reports: it changes no file, ports nothing and uses no secret, only the job's own token.

### Upstream sync: metacheck 0.4.4.40 → 0.5.2.26 (`dev` at 3b373fb)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 3b373fb (0.5.2.26) instead of 5cdb9d3 (0.4.4.40). Every golden, including the accuracy goldens, was made again with R; the demos, the bibr 12.x paper schema, FLoRA and the file-type table were converted again.

#### Reading papers

- **Changed:** every reader gives a paper in bibr export schema 12.x form, as metacheck 0.5 does. A stored paper in metacheck's older form (bibr 10.x JSON) is brought to 12.x when read; other older layouts are refused. `grobid_to_bibr()` always converts Grobid TEI to 12.x (its older conversion is gone), and `paper()` and `test_paper()` make 12.x papers (D163: they name pytacheck as `extraction.producer`).
- **Added:** bibr export schema 12.6: the publisher fields (tables `subject`, `related`, `contributor`, `supplement`, `review`, `review_text`; new metadata, affiliation, funding, bib, figure and table columns). A paper read from a publisher's XML is written as 12.6; a Grobid conversion or a bibr 12.0 export is written as 12.0. Every affiliation of an author is kept.
- **Changed:** `read()` of a folder finds `.json`, `.xml` and `.docx` in any letter case, warns about the documents it does not read, and says "No JSON, XML or DOCX files found." when there are none. `convert_grobid()` on a folder reads only `.pdf` names, returns nothing for an empty folder and passes the page and consolidation arguments to every file.
- **Changed:** Grobid TEI clean-up sets web addresses aside while it repairs statistics; `.xml_read_grobid()` has `pdf_repairs=`; `text_search()` works with three or more patterns and `exclude=True`; `validate()` uses one test paper per paper_id; `accuracy()` gives sensitivity and specificity as proportions of the counts (U201, fixed upstream).
- **Fixed:** a 12.x paper saved as a paper object (`paper_write(schema_version=None)`) reads back unchanged, where metacheck converts it again as its older form and loses cross-reference targets, footnotes, the abstract, affiliations, the 12.6 rows and the captions (U259). `convert_grobid(save_path=None)` records the PDF as the paper's source, not the deleted temporary TEI (U260). In a paper of the older form, a figure or table without a section no longer gets every unsectioned text row as its caption (U261).

#### New readers

- **Added:** `read()` reads JATS and Europe PMC, publisher XML from Elsevier, Wiley and BITS, DocBook, OJS, SciELO, Acrobat tagged PDF, PubMed and Crossref records, poppler's pdf2xml and other page descriptions, HTML with citation meta tags, OpenDocument and Word XML, and Word `.docx` (sections, hand-made headings, footnotes, MathML equations, tables with merged cells, references from Zotero, Mendeley, EndNote and Word's own sources, citations as cross-references). Server error pages and files that are not XML are refused with a clear error.
- **Added:** `add_xml(paper, xml)` fills a paper's (or paper list's) empty values (reference DOIs and PMIDs, ORCID iDs, licence, funders, supplements) from another XML version of the same article and records what it filled in a `complement` table.
- **Changed:** the app's messages name "an article's XML (from GROBID or a publisher, such as JATS)" among the files it takes. It still takes only `.pdf`, `.xml` and `.json`.

#### Archives and downloads

- **Added:** `registry_links()` finds deposits in about 1,700 repositories registered at re3data.org, by link or by name (#755). `metacheck_cache_info()` lists the metadata cache.
- **Changed:** archive members are unpacked under names every system allows and listed under their own names (#752); installed software (`node_modules`, `site-packages`, `renv/library`, ...) and other people's code are neither unpacked nor listed (#756, #763); a leading "/" is stripped; an empty zip has no files.
- **Changed:** a GitHub or GitLab repository is downloaded as one archive only when enough of its files are wanted (or the archive is at most 5 MB and 2 or more files are wanted); a member missing from its archive is a failed file; a Dryad dataset is downloaded whole under any of its addresses; characters a web address may not hold are encoded; data_check and code_check name the repositories whose host could not list every file.
- **Changed:** the Zenodo, Dataverse, Figshare, Dryad and ReShare downloads share one zip-member fetch and one download check (Dataverse and ReShare files are checked against their SHA-256); the `*_info()` functions look up every link and always have an `error` column; `rbox_info()`, `fsd_info()` and `aspredicted_info()` add `title`; `dataverse_file_download()` keys files by their path; `osf_info()` has `template` and `osf_links()` finds preprints; `github_tree_files()` keeps `ext` and `gitlab_tree_files()` lists symbolic links; `path_sanitize()` escapes its replacement. Smaller fixes for OSF listings, CKAN, CRAN, ICPSR, LDbase (`files_incomplete`), sequence archives, Zenodo uploads and 4TU.ResearchData.

#### data_check, codebook_check, psychds_check

- **Changed:** data_check describes each column by its shape, measurement level (with `level_source` and its evidence), design and identifier roles, codes paired with a text column, scale scores and the table's unit; it has `max_previews_size` (with `previews_partial`, #733; D164: the size is measured with pandas) and `describe_only`. Trial-level files get the checks of other data; header rows below titles and headers of two or three rows, thousands separators, UTF-16 without a byte order mark and the largest table of an `.RData` workspace are read; JSON saved as `.csv` is not read as a table; a table with names but no rows is set aside (#756); straightliners without an id are named by their row (#758).
- **Added:** `parse_lss()` reads LimeSurvey `.lss` files as codebooks. New file types (survey, experiment, reference, typesetting); `filetype()` gives NA for an unknown extension; zero-padding is compared within one folder.
- **Changed:** codebook_check sends only unlabelled columns to the LLM and no longer counts a declared missing code outside the scale as part of it; psychds_check returns `psychds_file_plan()`'s table and keeps `dataset_description.json` and `renv.lock` at the top (a subfolder's CHANGES goes under documentation/).
- **Fixed:** a column of whole numbers beyond R's integers counts as numeric (U262); a file with neither name nor path no longer hides a missing `dataset_description.json` (U263), and its path uses slashes (U264).

#### code_check, reproducibility_check

- **Changed:** code_check reads `library(package = "x")`, `p_load()` over several lines, `groundhog.library()` text and Python's `import a; import b`; ignores calls inside strings and argument values such as `na.strings = "N.A"`; keeps a line with a `/* */` comment after code (SAS, SPSS, Stata); reads Stata and Mplus file names in full. A zip given as `local_path` is unpacked.
- **Changed:** reproducibility_check follows 0.5.2.26: write calls over several lines are found and rewritten, writes to `output/` are listed as `write_redirected`, run order keeps long numbers, a deposit's whole requested path is copied beside the script, and `module_run(None, "reproducibility_check", local_path=...)` works. With recorded versions every package is installed from Posit's CRAN snapshot of one date (#652; `repro_install_deps(snapshot_date=)`), the report names the date, the moved packages and the unmet requirements, and in Docker an image with the system libraries the packages need is built first. Install failures are classified `system_library`, `source_unknown` and `other` as in metacheck.
- **Fixed:** a list of papers is checked one paper at a time, each with its own code and data tables (U265).
- **Changed:** a deposit's Python scripts (and their `pip install`) run with the user's Python, not with pytacheck's own virtual environment, which `uv run` puts first on `PATH` (D172): a script importing `google.colab`, numpy or pandas was judged against pytacheck's own packages. Awaits the maintainer's OK.

#### Statistical output

- **Changed:** one table of statistic names (`.STAT_VOCAB`) gives each name its key, label and family (SPSS's "Sig. (2-tailed)" is p, "Unstandardized Coefficients / B" is b, a Mann-Whitney U is W). Decimal commas and dash or minus signs are read; "p < .001" matches a cell "< .001"; a sentence goes to the analysis where most of its statistics fit. `stat_output_json()` holds the rows of `stat_results_long()`, with result ids and table titles. Fixes to the Stata, Mplus, jamovi, SPSS and R readers (`summary(lm)` gets a "Model" row).
- **Fixed:** a minus sign before a decimal comma ("−0,5") is -0.5, where metacheck reads -5 (U266); the capture helpers no longer use a script's own redefinitions of base functions (U267).

#### Text modules

- **Changed:** `extract_p_values()` reads exponents written with dashes or superscripts, decimal commas and letters that look like eta, lists the p-values in table cells, and has the new column `place` (body, table_note, figure_caption, table_cell; #647, #736, #748). `all_p_values` lists p-values written with a minus; `stat_p_exact` reads "p ≤ .001" as "p < .001".
- **Changed:** stat_effect_size checks an F test's R² (an adjusted one is "indeterminate"), reads "42% of the variance", np2 and n2p, keeps "partial"/"adjusted", reads F with a thousands separator and no longer reads "t = 0" as a test (#748). stat_check and stat_effect_size give every paper without tests counts of 0.
- **Added:** `randomization_sentences()`.
- **Fixed:** a decimal-comma p-value inside a sentence is read (U268); stat_check and stat_effect_size on a text table without tests give "na" and counts of 0 where metacheck stops (U269).
- **Fixed:** a single paper's text search repairs the names of known sites broken at a line end ("aspre-dicted.org") as the paper list's search does (`metacheck.core.known_hosts`).

#### open_practices, coi_check, funding_check, ethics_check, prereg_check, peer_review

- **Changed:** open_practices follows 0.5.2: each sentence has a `sharing` kind; the summary adds `data_sharing`, `code_sharing`, `materials_sharing`, `supplement_data_file`, the data availability statement and its kind (`data_statement`, `data_statement_kind`, `data_statement_reason`, `data_on_request`; #750, #751), the publisher's badges, the licence and declared contributions, and `notice`; data available only on request is red; a repository is also found by repo_check's finders. pytacheck's own `no_data` column is gone (D83 superseded: metacheck reads the statement itself). It also no longer builds a raw paper's text table or a second sentence index for its subset papers (faster, same results).
- **Changed:** `coi_check()` and `funding_check()` take `overinclusive=True` instead of the removed modules `coi_check_oi` and `funding_check_oi`. coi_check and ethics_check read the statements the metadata declares (`coi_source`, `ethics_source`); funding_check lists the declared funders (`funders` table, `funding_source`, `funder_n`, `award_n`) and finds standard no-funding sentences (#768); a correction, addendum, retraction or expression of concern is "na" (`notice`). D84: bibr's funding statement is used only for a paper that declares no funders.
- **Changed:** prereg_check asks the OSF once per id, reads the registrations of a linked project, and reports `project_without_registration`, `open_ended_not_counted` (#324), `not_preregistered` and `registered_report`.
- **Added:** the module `peer_review` (in the default modules) and `crossref_peer_reviews()`: whether an article's peer review is public and where (publisher XML, Crossref, Europe PMC, a sentence of the paper), with PubPeer comments; `lookup=False` uses only the paper.

#### References and links

- **Changed:** FLoRA comes from the latest Zenodo release (columns `title_r`, `alt_identifier_r`, its `version` and `doi`); `FLoRA_update()` checks its md5. ref_replication counts a replication as cited through any of its DOIs or its title and first author, has new summary texts and no Type column. `crossref_doi`, `datacite_doi`, `openalex_doi` and `crossref_query` ask once per distinct DOI or reference; `doi_lookup` keeps the asked DOI on failure; `pubpeer_comments` retries; `llm()` gives missing answers when every text is missing; ref_accuracy compares cleaned DOIs; ref_consistency and ref_miscitation read 12.x citations.
- **Changed:** all_urls lists a link a PDF reader cut in two before a hyphen once, whole, and leaves out a duplicate with text glued after an unopened bracket.

#### repo_check, ownership, report, API

- **Added:** repo_check says whose deposit each link is: the ownership engine (`archives/ownership.py`, R/repo-ownership.R: #634, #682, #710, #747) is connected to `repo_check()`, with the `references` argument, the `ownership`, `table_not_checked` and `archive_deposits` outputs, the description columns of `repo_metadata`, the summary columns `repo_own`, `repo_others`, `ref_others`, `archive_own_n`, `cran_own_n`, `icpsr_own_n` and `ref_own`, and the report blocks for whose deposits, deposits not checked, sequence archives, CRAN, ICPSR, registered repositories and preregistrations. code_check, data_check and reproducibility_check do not check the deposits it sets aside. D141, D142, D148, D152, D156 and D158 are superseded.
- **Changed:** repo_check finds repositories registered at re3data.org, leaves out file-sharing links that stand only in the reference list, lists the publisher's supplementary files apart (`supplement_files`, `supplement_n`; a paper with them and an archive or registry link no longer gets the no-repository result, metacheck E-11), names incompletely listed Dryad and LDbase deposits, keeps GitLab symlinks, lists Dataverse folders, credits a registration's source project, counts READMEs inside zips, and a paper without repositories has the same summary columns.
- **Fixed:** repo_check's no-repository result reads the OSF records it read, so an OSF preprint is labelled a publication, not the authors' deposit (U272).
- **Changed:** the report's checklist links each one-line check to its details; the default modules include peer_review; subtitles escape backslashes; a failed `output_file` check leaves no empty file. `report_table()` accepts a plain vector, an escaped table keeps its column names, and the table caps follow `metacheck.report_max_rows` and `metacheck.report_max_file_tabs`.
- **Changed:** the API's `/paper/module` runs through `module_run`; `/paper/check` runs every module in one chain in R's order (repo_check, code_check, data_check, codebook_check first, ethics_check last), keyed by the module names asked for.

#### FAIR_repo, RO-Crate, metadata cache, repository archives, supplements

- **Added:** `repo_file_metadata()` writes an RO-Crate 1.3 `ro-crate-metadata.json` of a repository folder with DDI-Lifecycle terms: every file (size, SHA-256, class, rows and variables), every variable, sheets and tables, and the paper, its authors, funding and cited works when a paper is given; `psychds=True` also writes `dataset_description.json`. `FAIR_repo()` writes its crate through the same writer, has `psychds`, completes a repository's own `dataset_description.json`, and its `variableMeasured` gains `levelEvidence`, shape, statistics, `categoryStatistics` and `valuePattern`.
- **Added:** the metadata cache: with `cache=True` (or `metacheck.metadata`), repo_check, data_check and codebook_check keep a description of each repository in `.metacheck_metadata/<repo>/`; `metadata_cache_dir()` says where. Its parts are typed JSON, `parts.json` (D170).
- **Added:** `repo_archive_pack()`, `repo_archive_unpack()` and `repo_cache_archive()` keep the repository cache in compressed blocks with `contents.tsv`, verified by SHA-256: xz blocks readable by R, zstd only with the optional `zstandard` package (D169); archives unpacked, gzip and `.mat` contents stored uncompressed, junk, installed software and media left out.
- **Added:** `supplement_links()`, `supplement_files()` and `figure_files()` list the files a publisher hosts with an article (Europe PMC asked once per open-access paper).
- **Fixed:** a folder without variables gets no `variableMeasured`, where metacheck refers to an undescribed '#variable-' (U271); a file with an empty named list keeps the usual JSON layout, where metacheck falls back to another (U270); a variable without a name in a repository's own `dataset_description.json` is kept as the authors wrote it, where metacheck gives it the fields of its own first variable without a name and drops that one (U273).

#### Removed (as in metacheck 0.5.2)

- **Removed:** the modules `causal_claims`, `coi_check_oi` and `funding_check_oi` (use `coi_check(overinclusive=True)` and `funding_check(overinclusive=True)`; the accuracy report keeps both modes on its 21 papers as the variants `coi_check_oi` and `funding_check_oi`, now that `parity/accuracy/matrix.toml` can run a module with other arguments) and the function `causal_relations()`, with `.coerce_bib_authors()`, `.parse_author_string()` and the packaged `golden_bibr_10_2.json` demo.
- **Not ported:** GeoTIFF re-wrapping, which needs GDAL (D167), and unpacking 7-Zip and RAR, which needs the 'archive' package (D168), both awaiting the maintainer's OK; `repo_archive_pack()`'s check for a SHA-256 backend, which Python always has (D171); the Shiny launcher `.run_app()`; readxl's crash workaround for `.xlsx` (pytacheck's reader reads such cells as empty); speed and name-decoding helpers Python does itself (D147, D151, D160).

### Compared with metacheck 0.4.4.40 (`dev` at 5cdb9d3)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 5cdb9d3 (0.4.4.40) instead of 991f766 (0.4.4.35): five commits, 0.4.4.36 to 0.4.4.40. The goldens, including the accuracy goldens, were made again with R.
- **Changed:** ethics_check decides from where the paper's data came from (`data_source`; #695 point 18): the authors' own data from people or animals, records about individual people obtained for the study, existing data of an unclear source, an open resource, none, uncertain, or no text. A statement is expected for the first three, and a paper without one is yellow, not red. The summary table has `data_source`, `needs_ethics`, `data_source_signs` and `data_source_statements` instead of `live_data_statements` and `states_no_participants`. The decision weighs where a sentence stands (title, abstract, Participants or Method headings), leaves out other people's studies and review, commentary, tutorial and simulation papers, and reads the results of power, stat_p_exact, stat_check, repo_check, data_check and prereg_check when they ran first, so the app and the site now run ethics_check last.
- **Changed:** more committee names (plural committees, "Ethics Commission", "Ethikkommission", review authorities, "did not require further ethical review") count as ethics statements; template lines ("[Add ethics approval ... here.]") and "IEC" followed by a number do not. ethics_check gives "na" for an empty paper list again.
- **Changed:** a report shows at most 100 rows and 100 columns of a table, and cuts text cells longer than 300 characters (a cell holding a link is left whole), with a line under the table saying what is left out; the settings are `metacheck.report_max_rows`, `metacheck.report_max_cols` and `metacheck.report_max_cell_chars`. Only the report changes: the modules' output keeps everything, and the brief report's to-do list reads at most 100 rows per table.
- **Fixed:** a Windows path written with a double slash ("C://folder/data.csv") is a path again, not a web address (`_is_web_address()`; #723): code_check counts such a file as missing from the deposit, the reproducibility check keeps it in its prediction, a local zip file and a local folder's name in the file tree are told from web addresses with the same test.
- **Fixed:** reproducibility_check no longer runs a JAGS or BUGS model saved as `.R` as an R script: a file code_check left unchecked is looked at too, and a model found there is marked `jags_model`.
- **Changed:** D162: `_detect_live_data()` stays as a private helper of the data package (R removed it and `.detect_no_participants()`). D84, D85 and U102 reworded.
- **Not ported:** the quieter warning in `.own_reference_links()` (R only changed `$` to `[[ ]]`); nothing else of the range is left out.

### Compared with metacheck 0.4.4.35 (`dev` at 991f766)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 991f766 (0.4.4.35) instead of 4150b31 (0.4.4.29): six commits, 0.4.4.30 to 0.4.4.35. The goldens, including the accuracy goldens, were made again with R.
- **Changed:** the default for `max_files_per_repo` is 100,000 in data_check, code_check and the reproducibility check. A repository over it is named in a "not checked" note (`count_refused`, shared in `_count_refused.py`) and gives a yellow light, not a red one.
- **Added:** Git LFS pointers are told apart from files: a file kept in Git LFS is named with its real size in data_check, code_check and the reproducibility check ("Files kept in Git LFS"), and is no longer read as a file that could not be opened. Nested zips (up to three levels) are opened; an archive that cannot be opened is named.
- **Added:** code_check refuses files over `max_code_size`, non-text files and JAGS models saved as `.R`, and lists them in "Code files not checked"; it knows more package-loading functions and strings in `for` loops over literals.
- **Added:** repo_check leaves the symbolic links of a GitHub repository out of the files and reports them (`symlinks`, with the broken ones marked; D159). A project and its registration on the OSF are listed once; a Figshare answer without title, DOI or files is an `empty_response` and is not cached; `aspredicted_links()` also reads links from the text.
- **Added:** `check_file_naming()` flags names that differ only in case ("case-clash") within a repository; a path-traversal member of an archive is named among the files left out; the file tree is cut at 2,000 lines; trailing blank columns of a data file are dropped (D161). codebook_check and psychds_check mention what was not checked; psychds_check requires a `data/` folder.
- **Added:** the reproducibility check places files that failed to write by their longest matching path tail, installs the deposit's own packages first and tries R-Forge before R-universe, installs a package named in an error once and runs the script again, and stops a later script for downloading only while it is downloading (more than 64 KB). SPSS and Stata files read by the deposit's own code are reported separately. Scripts that stopped at a missing argument are told apart from real errors.
- **Added:** coi_check reads the statement under a conflict-of-interest, competing-interests or disclosure heading, and the report shows at most 5 sentences or 1,000 characters (the table keeps the whole statement). stat_effect_size checks Hedges' g_z and g_s (D87 narrowed, U126), reads "partial eta squared" written in words and ignores "t = 1, ..., T" counters. marginal wants "significant" close to the trigger word. stat_check counts one-sided p-values as consistent in a paper that says its tests are one-sided, reads "<" and ">" statistics as bounds, accepts a variance F-test's two-sided p, leaves out equivalence tests, and has the columns `one_sided_fit` and `bound_or_variance_fit`.
- **Changed:** ref_consistency, ethics_check, open_practices, power and codebook_check give a yellow light where they gave a red one (#695 point 2). ref_pubpeer leaves PubPeer's Statcheck comments out of the count and the list of commenters (column "Commenters").
- **Changed:** the names of known sites broken by a hyphen at the end of a line ("aspre-dicted.org") are joined in the text table.
- **Fixed:** `match_reported_output()` returns an empty result when every test lacks a `text_id` (U255 fixed upstream, U142 reworded).
- **Not ported:** the ownership engine of #710 (D158, as D141), the speed-only parts of #702 (D160), and R's recount of `n_no_local` after a manifest (U258).
- **Fixed (macOS, Windows, CI):** the two tests of the path limit made it relative to the temp folder, so a long temp folder no longer pushes paths past a fixed 250 characters.

### Compared with metacheck 0.4.4.29 (`dev` at 4150b31)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 4150b31 (0.4.4.29) instead of 50f3c0c (0.4.4.28): the rest of #699. The goldens were made again with R.
- **Changed:** each repository's files are chosen once, from its full listing: the kinds of files the checks download, smallest first, none over `max_file_size`, up to `max_download_size`. Every call makes the same choice, so data_check, code_check and the reproducibility check keep one repository within one budget, in any order and however often they ask. What the repository's folder already holds counts first, archive copies and the files unpacked from them included.
- **Changed:** code_check's zips are fetched through `download_repo_files()`, within the repository's budget, `max_file_size` and `max_files_per_repo`; each zip was allowed the whole budget.
- **Changed:** data_check unpacks a downloaded zip, tar or .gz only within what is left of its repository's budget, smallest files first, and names the repository among those over their budget. Archives in an renv folder are left alone.
- **Changed:** a long path is shortened only below its repository's folder, so the files of a repository's archives no longer go to a second folder the budget did not count. A file cached at such a shortened place is downloaded once more.
- **Changed:** a repository refused for `max_files_per_repo` has no files fetched from its archives either.
- **Changed:** `zenodo_file_download()`, `dryad_file_download()`, `figshare_file_download()`, `dataverse_file_download()`, `reshare_file_download()` and `researchdata4tu_file_download()` default to 100 MB per file and 500 MB in total, as `download_repo_files()` does.
- **Fixed (Windows, CI):** the goldens of the reproducibility checks no longer hold the size and hash of a PDF a script draws, and a test no longer assumes a `/tmp` folder.

### Compared with metacheck 0.4.4.28 (`dev` at 50f3c0c)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 50f3c0c (0.4.4.28) instead of 08c7171 (0.4.4.27): download limits, the first part of #699. The goldens of the cases whose R result changed were made again with R.
- **Changed:** the limits `max_file_size` and `max_download_size` hold everywhere a deposit is read: ResearchBox boxes are downloaded within them (a box over the budget is named, not fetched; with an API key only the files that fit are fetched), archives downloaded whole are held to `max_file_size`, and a tar member or archive of unknown size is bounded by what is left of the budget. `repo_check()`, `code_check()`, `data_check()` and the reproducibility check pass both limits on.
- **Changed:** `download_repo_files()` says why each file was not downloaded (`limit_refused` attribute: over `max_file_size`, the budget spent, too many files in the repository), and `code_check()` does not read such a file from its web address; it names the limit. A file inside an archive that was not downloaded (`download = FALSE`) is listed as not read.
- **Changed:** the largest file over the limit is given rounded up to a tenth of a MB, so the figure never reads as under the limit.
- **Changed:** `seq_archive_info()` says "unreachable" (not "unfound") for a GEO, ENA or ArrayExpress record the archive did not answer for.
- **Changed:** the internal `_download_capped()` takes a prepared request (method, headers, body; D157).
- **Fixed (Windows):** the tests of zip unpacking, the repository budget, provenance names and the replay of recorded runs no longer assume a folder named "...." can be made, that paths compare as strings, that every name can be decoded, or that a script is written with Unix line ends; the goldens of the reproducibility checks no longer hold the machine's R version, platform, system or Python.

### Compared with metacheck 0.4.4.27 (`dev` at 08c7171)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 08c7171 (0.4.4.27) instead of 8b1d22a (0.4.4.18): 13 commits, 0.4.4.19 to 0.4.4.27 (#404, #541, #679 to #685, #695, #698). The goldens of the cases whose R result changed were made again with R.
- **Added:** `reproducibility_check()` keeps what a TRACE Research Object needs (#404): start, end and exit status per script, the SHA-256, size and type of every file as downloaded, before the run and after it, the hashes of changed scripts, and the system that ran the code (`artifacts`, `environment`, `sha256_before`/`sha256_after` in `modifications`). Only when code is run. The `environment` names pytacheck and Python, not metacheck and R (D153).
- **Changed:** a file read from a web address is not reported as missing in `code_check()` or in the reproducibility check's list of files the deposit should hold; the result stored for a failed batch run is named `reproducibility_check`, not `module_1` (#695). Removing keys from a result (#685) needed no change in Python (D155); a table that holds a key word keeps its attributes.
- **Changed:** an OSF listing the OSF refused in part is asked for again after a wait and reported when it still fails; code_check and data_check name the repositories not listed in full and are at least yellow then (#681). `osf_info()` gives `contributor_families` and `n_contributors` and asks for the full list of contributors when the OSF named only the first 10 (#682); the family-name matching that uses them is part of the ownership engine and not ported (D156). `osf_type()` says "unreachable" for a link the OSF did not answer for, and prereg_check no longer calls such a link private or withdrawn (#541).
- **Added:** PsychArchives deposits given only as a DOI are looked up and listed (#695).
- **Changed:** a zip with a member that cannot be unpacked (password-protected, or compressed with a method that cannot be read) no longer stops the others: the member is named in a message and in data_check's report ("Files that could not be unpacked"), and a member whose path would leave the folder is named and not written, wherever zips are unpacked (repository zips, ResearchBox, Zenodo, OSF; #680). Python also unpacks LZMA members (D154) and keeps a member whose name holds a backslash (U257).
- **Changed:** `max_download_size` is one budget per repository: archive members, files with their own address, cached files and kept copies of archives count together (#698). Files marked restricted are not downloaded. Files of an OSF project's GitHub storage and its OSF Storage under the same path no longer replace each other in the cache. An OSF storage's zip is fetched only when the storage was listed in full (a link to single files no longer counts as a storage) and gets 0.4 s per file of time (#679).
- **Changed:** a report shows at most 20 files with their own table in data_check's data previews and descriptives and in codebook_check's column documentation, with the line "Showing the first 20 of N files" (option `metacheck.report_max_file_tabs`); the module's output still holds every file.
- **Added:** `stat_check()` reads a test as one-sided when its own sentence says so ("one-tailed", "one-sided", "directional"), as statcheck's `OneTailedTxt`; `extract_p_values()` reads a p with the sides of its test ("p one-sided = .014", "p (two-tailed) = .048") and `extract_eq()` takes "p one-sided" as the p (#695). `ref_replication()` no longer suggests that a paper cite itself.
- **Fixed (macOS):** a tar member with a Latin-1 name is unpacked under its readable name, not its stored one, which macOS refuses as a file name (D151).
- **Not ported:** the ownership parts of the contributor changes (D156, follows D141), `bit64` as a suggested package (D150 already makes the column plain whatever is installed).

### Compared with metacheck 0.4.4.18 (`dev` at 8b1d22a)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 8b1d22a (0.4.4.18) instead of 7dda146 (0.4.4.6): 18 commits, 0.4.4.7 to 0.4.4.18 (#580, #648, #660, #667, #672, #673, #675). The goldens of the cases whose R result changed were made again with R.
- **Changed:** reproducibility_check sorts every script into one of five groups (ran, did not reproduce, a package or program was not available, did not finish in time, could not be checked automatically; #580). The headline, the traffic light, the summary sentence "Of the others, ..." and the per-paper counts (`repro_<group>_n`) follow the groups. A script that needs a key or token, a module of another platform (Google Colab, Kaggle, pywin32, OpenSAFELY), a relative import, or code recovered from a knitted report is "could not be checked" and not counted against the code.
- **Added:** reproducibility_check replaces the calls that need a screen (`dev.print()`, `dev.copy2pdf()`, `savePlot()`, `windows()`, `x11()`, `View()` and similar) with what a run without a screen can do and lists them in the modifications; a wildcard name keeps its pattern when a path is rewritten; the data-path text names the paths to files the repository does not hold; contradicting texts about a cycle or an ambiguous order are fixed; lines of authors' files that are not UTF-8 are read as Latin-1 (#648, #667); a Python script that failed on a name that is not defined gets Python-specific advice (`undefined_py`).
- **Changed:** code_check leaves out code by others that a deposit bundles (Stata packages in `extra_ados/`, `.min.js`, a release folder such as `pkg-1.2/`), no longer reads a web route or a value named `*_prefix`/`*_url` as a path on the authors' computer, and gives R advice only for R code (other languages get a note on their software version; #648).
- **Added:** code_check does not count as missing the files that the code of the same paper may make by a download or an unpacking it does not name (`osf_download()`, `unzip()`, `extractall()`): they are listed in `loaded_files_fetched_names` and the text says so. "All files were present" is limited to the files that were read ("of the 3 of 5 code files we could read"; #648, #660).
- **Changed:** data_check classifies shell scripts as code, treats a web page or Markdown file as a document whatever its name says, and calls `LICENSE_code_MIT.txt` a licence. Code in a folder named after a release (`jspsych-6.3.1/`) is material by others only when the repository also holds code outside it; `data_classify_files()` gains `group`. A package alone in a subfolder is kept (#505); README files do not count as code or data in that decision.
- **Changed:** a study number in a path ends where the number ends (`study104`, `study03032026`, `STUDY-20-00338` are no studies), and "Pilot Study 1A" is pilot 1A. A personal-data column name is confirmed by its values (a phone number, an IP address, a date of birth in any form), and a time or a browser version is no IP address.
- **Added:** a model answer that is cut off is asked again with four times the length limit, then in halves; what is still unanswered is counted in the report and in `llm_cols_unanswered` / `llm_files_unanswered` of the data_check summary table (#673).
- **Changed:** tables read from .rds and .RData files are plain: a column of another package's class keeps only its values and label (D150). Variable and value labels (and Markdown, RTF and plain codebooks) in an older encoding are read as Latin-1.
- **Added:** `repo_check()` finds links to GEO, SRA, ENA, DDBJ, ArrayExpress, CRAN, ICPSR / openICPSR and Handles (`seq_archive_links()`, `cran_links()`, `icpsr_links()`, `handle_links()`, with `*_info()` readers; #660). Like metacheck it sets them aside, so the light is "na" when only such deposits are found; unlike it, it does not list the authors' own deposits (D152, follows D141).
- **Added:** a link to Google Drive, Dropbox, OneDrive, Box, WeTransfer, MEGA, iCloud Drive, Baidu Netdisk or SURFdrive is a warning in `repo_check()` (`file_share_links()`, `file_share_n`, yellow light); an archived copy on the Internet Archive is not.
- **Changed:** `repo_check()` counts files by `file_kind` (README by name, archives by name), advises on archives from it, and reports unknown file types as information only (no yellow light); `.Rapp.history` ("R history") and `.RDataTmp*` ("temporary files") are useless files, also hidden ones in a local folder; its file table has `osf_node`, `storage_size` and `storage_n` for OSF files. An OSF project is one repository however its link is written (`osf.io/abcde`, `doi.org/10.17605/OSF.IO/ABCDE`, a file in it).
- **Changed:** files in GitHub and GitLab repositories whose path holds a space are downloaded (#667), and files that could not be downloaded are named in the data_check and code_check reports and counted (`files_failed`, `code_files_failed`) with the most common reasons; a failed download without a reason says "no reason given" (U256). The Python request needs no encoding step of its own (D149).
- **Changed:** OSF Storage and GitHub repositories linked to an OSF project are downloaded as one archive when that fetches fewer files than one by one; the skip message gives the archive's size (#675). OSF links to a single file are found again, and an OSF error that refuses an embed is named (#672).
- **Changed:** a tar archive with Latin-1 file names is unpacked under readable names (zip names in CP437 already were; D151).
- **Changed:** the output reader and `stat_results_long()` store no value under a column without a header (`V3`) or with a number as its header (`0.61`, `<2e-16`) unless the header names a statistic, and a numbered listing of more than 20 rows that names no statistic is data, not results (#648). `gc()`, `dev.off()`, `graphics.off()`, `system.time()`, `proc.time()`, `sessionInfo()`, `Sys.time()`, `set.seed()` and `packageVersion()` are no result calls, with any package prefix. An Mplus output with lines that are not UTF-8 reads them as Latin-1.
- **Not ported:** the authors' own seq, CRAN and ICPSR deposits and the deposits cited only in the reference list (D152, follows D141), the `.xlsx` crash fix (the Python reader reads empty text cells as NA), the zip and tar name helpers as functions (D151).

### Compared with metacheck 0.4.4.6 (`dev` at 7dda146)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 7dda146 (0.4.4.6) instead of 958ad78 (0.4.4.3). The goldens of the cases whose R result changed (p-values and their modules, the output reader and matcher, `repo_check`, `code_check`, `data_check`, `codebook_check`, `reproducibility_check`, the archive listings) are regenerated.
- **Added:** `stat_p_exact` lists impossible p-values, below 0 or above 1 (metacheck #351): `p = -.13` after `t(134) = -2.32`, `Z = 3.091, P = 3.091`. They are listed apart, not also as imprecise, with the new summary column `n_impossible`; a value above 1 counts only after a test statistic in its clause and not when the power of ten of a number in scientific notation was lost. Each p-value has its own row, also when the same one is written twice in a sentence. `extract_p_values()` no longer reads a `p` that is the subscript of another symbol (`r p = .64`, `²p = .02`, `Δp = .33`) or a value outside 0 to 1 with a unit, a logarithm or in a ratio (`P = 2.9 µm`, `-log10 P`, `Ca/P`); chi-squared is read with a space before its 2 (`χ 2 (10) = 9.61`).
- **Added:** a raised dot between two digits is a decimal point (The Lancet's `p = 0·0079`) in `extract_p_values()` and `extract_eq()`, in every paper of a paper list (#648). `extract_eq()` reads degrees of freedom one character at a time, so a bracket full of numbers is no longer slow (#645).
- **Added:** a manuscript's line numbers are removed from the text when a paper is read (`io.read`, `_paper_repair_text`; #648): only in a paper with a sure sign (a run of 5 or more numbers adding one from 30 up, or a chain of stand-alone numbers rising at the pace of a printed line), the runs, the chain and every stand-alone number that fits the line numbers around it, across sentences; amounts and table rows stay.
- **Added:** the reader of the code's output reads `knitr::kable()` tables (pipe and simple), metafor's marked columns (`pval¹`) and `tval`/`zval`, and lavaan's fit-measure blocks and parameter tables with group lines; the one-line reader takes a statistic's name only as a whole, so code settings (`size`, `width`, `res`, `seed`) are no longer stored as statistics, and a column of row numbers under a default name (`V1 = 1, 2, 3`) is not stored (#648).
- **Changed:** `match_reported_output()` has `evidence = "informative"` (the default) and `"any"`: a reported test is found only on values that are evidence of it (exact values with 2 significant digits or 3 decimals, a precise test statistic with another value, or a full match); single values only when precise, reported once and matching one output number; t and z are compared without sign, a standard error only with its estimate; counts and significance levels are no evidence; a test none of whose values is evidence takes no part. The table has the new column `n_sites` (#648).
- **Changed:** reproducibility_check follows metacheck 0.4.4.4 to 0.4.4.6 (#648, #649): a path is rewritten at each place it occurs and not where it is a piece of a path the code builds, a regular expression or a comment; the files of an archive are put where unpacking it in its folder puts them; the new reason `settings` for environment variables and keys; install advice that fits the language and the cause; a time-out, a gap in the run or no script run to the end gives yellow; the summary counts the scripts run and says when a run used the recorded R version; scripts are written as `<name>.<ext>`, `.here` is set up only when the code uses `here`, and `commandArgs()` gives the script's own path.
- **Changed:** code_check leaves out text that is not a place on the authors' computer (pieces the code joins to a folder, regular expressions, web routes, devices, placeholders for the reader's folder), finds the files a script writes or downloads in R, Python, MATLAB, Stata and SAS and does not report them missing, compares names with placeholders as patterns, and has the new column `files_written`; pip/conda commands are removed from notebook and Quarto Python cells and a knitted `.html` with its `.Rmd` in the deposit gives no second copy of the code (#648).
- **Changed:** local archives list their members under the archive's own path: files from a zip, tar or compressed file carry `archive_file_path` and `archive_file_location` (metacheck 10c6b0a). `data_check` sets aside the sheets of notes or a codebook in a spreadsheet that also holds data (`doc_sheets`), `codebook_check` reads them, and a local folder without a paper gets a codebook check (#651). Codelists are not card numbers, a person who appears again with the same answers is counted once in the careless-responding check, free text needs 1 value in 10 written in the first person, and study labels such as `Shift_E1A` and `S2_data` count as studies when the paper names them (#648).
- **Changed:** repo_check follows metacheck 0.4.4.4 (#648, #650): an unknown file type is no file-naming problem; archives and hidden settings files (`.gitattributes`) are not "unclassified"; build files, notices, Stata help files and single compressed files get a file type; one repository address written in two ways is one repository; the OSF view-only key is kept in OSF links; a plain link to a view-only registration is not "private" and its source project is found; a local folder checked without a paper counts its naming problems.
- **Not ported:** `text_search()`'s step-limit handling (D147: Python's `re` has no step limit), the deposits of others set aside by `repo_check` (`table_not_checked`, D148: it rests on the ownership engine, D141), and metacheck's website, help pages and NEWS entries.
- **Fixed:** when every test is left out as no evidence, `match_reported_output()` returns the empty result with its summary, where R stops with "invalid argument type" (U255).

### Compared with metacheck 0.4.4.3 (`dev` at 958ad78)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 958ad78 (0.4.4.3) instead of c821573 (0.4.4.1). The goldens of the cases whose R result changed (p-values, the OSF records with their contributors, the OSF file-server addresses, `repo_check`) are regenerated. The cases that differ from R only in the ownership output and the description columns of `repo_metadata` are marked (D141, D142); no other mark was added.
- **Changed:** one reader of written p-values serves `extract_p_values()`, `extract_eq()`, the reproducibility matcher and the statistics modules (metacheck #642, #21): p-values without a decimal point (`p < 05`), `p` with a correction or test name (`p_bonferroni`, `p_Holm`) and numbers in scientific notation are read; an exponent is never zero; the `p_name` column holds the name. `stat_p_exact` sets aside a named p-value that comes without a statistic, and `stat_p_nonsig` leaves table notes and figure legends out (GROBID's asterisks and markers in brackets are no longer read as p-values; #604). Validation figures of both modules are from the rerun with 0.4.4.3.
- **Added:** links split by a space or a hyphen at a line break are repaired when a paper is read (`io.read`, `_paper_repair_links`; metacheck #411, #458), full GitHub and GitLab links are found in the text, website names split at a dot are joined, and reference DOIs split by spaces are read (#459). `repo_check` tries a link without its hyphen or with its lines joined when the first form does not exist (`metacheck.archives.link_versions`; tests in `tests/archives_d1/test_link_versions.py`).
- **Added:** OSF records have `contributors`, `contributor_orcids`, `date_created`, `date_modified` (projects), `description`, `date_created`, `date_registered` (registrations) and contributors (preprints); records cached without them are asked again, and a project that is private is never cached. OSF files are downloaded from the file server that holds them directly (the address is remembered per file), and `osf_info()` and `repo_check()` take `osf_max_requests` (default 50): a listing that reaches the limit is returned as far as it got, with a `listing_cut` column, a "Partly Listed Repositories" block in the report and the `partial_repos` output, and `code_check` and `data_check` tell their language-model prompt about it. The progress of a cut listing is kept and the next run goes on from there (D143, D144, D145).
- **Not ported:** metacheck's ownership engine (whose deposit each link is: the `ownership` table, `references = TRUE`, the `repo_own`, `repo_others` and `ref_others` columns of `summary_table` and the "Whose Deposits" block of the report) and the description columns of `repo_metadata` (D141, D142); its website, help pages and NEWS entries need nothing.

### Compared with metacheck 0.4.4.1 (`dev` at c821573)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at c821573 (0.4.4.1) instead of f0e5c95 (0.4.3.28). The goldens of the cases whose R result changed (the host and prefix lists, `.dspace7_info`, `.psycharchives_info`, `.reshare_info` and `.zenodo_info` with their new `record_type` / `resource_type` columns, the "no repositories" message of `repo_check`, and the sizes of the files of the metacheck submodule) are regenerated; 41 new cases (`archives_repo_tables`) and 2 for `repo_check` (`zenodo.publications`, `zenodo.only_publication`) agree with R. No mark was added or removed, and no new divergence was found.
- **Changed:** `repo_check` reads deposits in 557 repository installations, up from 250 (metacheck #635, #636, #637). The hand-written host lists keep their entries; the survey's hosts and DOI prefixes are generated into `metacheck/archives/_repo_tables.py` from metacheck's `R/repo-tables.R` by `scripts/convert_repo_tables.py` (`--check` fails when they differ), so a later metacheck survey is a one-command port. DSpace 7+: 100 more hosts, DSpace legacy (PsychArchives and the others): 9 more, Dataverse: 48 more hosts and 87 new host-prefix pairs (a survey prefix of a host the hand-written table writes with `www.` goes under that entry). `dspace7_links()` now looks up online only DOIs under the 254 prefixes with DOIs on a DSpace 7+ host, instead of every DOI no other detector handles; a prefix a Dataverse and a DSpace host share is looked up by both.
- **Added:** `eprints_links()` (EPrints repositories: ReShare and 68 others, such as LSHTM Data Compass and the research data repositories of Glasgow, Bath and Reading), `invenio_links()` (Invenio installations: Zenodo and 39 others, such as Caltech's, CERN's, TU Wien's and Hamburg's) and `ckan_links()` / `ckan_info()` (43 CKAN data portals, such as EnviDat, the Natural History Museum's and Canada's open data portal). A deposit on ReShare or Zenodo keeps its plain id; one on another host is `<host>/<id>`. `reshare_info()` and `zenodo_info()` ask the record's own host (a record is read in Zenodo's, InvenioRDM's or an older Invenio's format); Zenodo's token is only sent to zenodo.org. A CKAN dataset's files are the resources the portal holds itself; a resource that only links to another website is not listed. `repo_check` finds and lists all three.
- **Changed:** a paper, book or thesis in a repository that also holds them is not a deposit, and `repo_check` ignores it (metacheck #636, #637; `metacheck.archives.repo_kind`). DataCite's record of a DOI gives its address and its resource type in one request, so a DOI DataCite calls a publication (Text, JournalArticle, Dissertation, ...) is not looked up further (a DOI DataCite does not have is asked of the handle service as before). After reading, a DSpace, EPrints or Invenio record (Zenodo's included) whose own type says it is a publication and that holds no data or code file (data, code, a statistics file or an archive) is left out with its files; a record without a type is left out only when it lists files and none is data or code. The message for a paper without repositories names EPrints, Invenio and CKAN, and GitLab.
- **Not ported:** metacheck's survey scripts (`data-raw/repo_survey/`, `data-raw/repo_tables.R`) and its help pages and website entries for the new functions need nothing.

### Compared with metacheck 0.4.3.28 (`dev` at f0e5c95)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at f0e5c95 (0.4.3.28) instead of 4a61888 (0.4.3.7). Every R golden and the accuracy report's R outputs are regenerated with the R reference image (`parity/r/docker`), which now has a `python3` on its PATH as the Parity workflow has.
- **Added:** data_check warns when a repository holds a key (an API key, an access token, a private key), as metacheck does (#607). The rules are the high- and medium-confidence rules of the secret scanner betterleaks (MIT, see NOTICE), in `metacheck.keys`; the files the authors wrote are searched whole, and of a data table only its column names and first 3 rows. A key turns the light red, the report shows each key's files, lines, type and only its first characters, and the result has a `keys` table and a `key_n` column. A key is never tested with its provider.
- **Added:** `module_run()` replaces any key in a module's result by "[key removed]", in its report, tables and names.
- **Changed:** reproducibility_check follows metacheck 0.4.3.28:
  - A clock time as `total_timeout` is kept before the scripts run too; with less than 15 minutes left (the option `metacheck.repro_min_time`, in seconds) nothing is copied, installed or run, and every script is `skipped_time_limit`. Copying the repository stops when the time is up, and no package is installed with less than a minute left.
  - A script that cannot be read is `not_read` (yellow, not run) instead of an empty script that "reproduces"; an empty file is `empty` and not counted (#620).
  - The table has an `error_message` column: each failed script's error, at most 300 characters (#615).
  - An install address is taken only from code that is not a comment, and a failed install from GitHub or a web address falls back to CRAN or Bioconductor (#598).
  - A `lib.loc =` pointing to the authors' computer is removed (`lib_loc_removed`, #594), and a folder a script's write stopped on is made and the script run again (`folder_made`, #591).
  - Files the code writes are not files to place for a script.
- **Changed:** `stat_p_exact` does not report table notes, figure legends and stated thresholds as imprecise p-values (the new column `not_a_test`), and its report says where its threshold words can be wrong (#604). Partial eta squared written with its subscript after it ("η² p = .06", "ƞ²p = .95") is no longer a p-value in `extract_p_values()` and so in `all_p_values`, `stat_p_exact` and `stat_p_nonsig`; `extract_eq()` gives it as one statistic (#336).
- **Changed:** `ethics_check` expects no ethics statement from a paper that states that no human or animal subjects took part, quotes that statement, and has the summary column `states_no_participants`.
- **Changed:** code_check no longer reports a file that the code writes (Python's `open()` with `w`, `a` or `x`, MATLAB's `fopen()` with `w` or `a`, Mplus's `SAVEDATA`) as a missing file, and finds the files SAS, SPSS and Mplus code reads however it is capitalised.
- **Changed:** repo_check names a private OSF project linked through a view-only link once and checks it through that link, and advises on private ResearchBox boxes (#621): the result has a `view_only` table and the summary column `repo_view_only`, and the light is yellow. `osf_type()` puts a view-only key at the end of the address, so `prereg_check` reads a registration behind a view-only link.
- **Added:** `papers_available()`, `papers_load()` and `papers_metadata()` read corpora in private GitHub repositories with the token `github_pat()` finds (#369).
- **Changed:** `rw_update()` falls back to Crossref's copy of the Retraction Watch data on GitLab, and a download without the Retraction Watch columns counts as failed (#305).
- **Changed:** the checklist report calls a yellow result "To check" instead of "To improve"; a table with more rows than it shows has a menu for 10, 25, 50 or all rows per page (#408); a module that failed shows its whole error message.
- **Changed:** a module that needs a Python package that is missing, or installed but not importable, says which and why (D140; metacheck's `@import owner/pkg` for R packages has no Python counterpart).
- **Changed:** the bundled RegCheck app is rebuilt from metacheck f0e5c95 (Python packages without known security faults), and the descriptions of `ref_pubpeer`, `ref_replication` and `ref_retraction` are corrected.
- **Deliberate:** when a script cannot be read, pytacheck's message does not name R packages that cannot be loaded, as it reads scripts with Python (D139).

### Compared with metacheck 0.4.3.7 (`dev` at 4a61888)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 4a61888 (0.4.3.7) instead of 98105f6 (0.3.3.2). Every R golden and the accuracy report's R outputs are regenerated by the Parity workflow.
- **Fixed:** the R side of the parity harness writes bytes that are not UTF-8 as R writes them in messages (`caf<82>.csv`) instead of stopping the R session, and a result it cannot write stops only its own case. The Parity workflow regenerates the accuracy report's R outputs also when a golden session failed, and `parity generate` reads `git status` unquoted, so a golden with a space in its name is no longer reported as a file changed outside the goldens.
- **Added:** visitors' own API keys, as in metacheck: `api_keys_use()` sets keys for one job, `api_key_status()` says which keys work, and `github_pat()`, `openalex_key()` and `rbox_token()` find them. A key a host refuses or that reached its limit is recorded in `key_status.json` in the pytacheck state folder (`METACHECK_STATE_DIR` or the option `metacheck.state.dir`), so every process of the user sees it; no key is ever written there, to a message or to a cache name. Keys go only to the host they belong to.
- **Added:** ResearchBox is read through its API (`rbox_files()`, `rbox_search()`, checked downloads), and AsPredicted preregistrations through ResearchBox's API. LDbase links and records (`ldbase_links()`, `ldbase_info()`), and the members of tar archives are listed without downloading them whole.
- **Added:** Dryad sharing links are followed, a Dataverse download that needs a guestbook says so, OSF registrations give their licence, and repository downloads for a run take the files the run needs. Files of unknown size are downloaded up to a limit, a listed empty file is written even when the host refuses it, Dataverse's converted files are fetched in their original format, members of an archive already extracted are reused, and a stopped extraction leaves no half-written folder.
- **Fixed:** a licence that GitHub, GitLab or Mendeley give as plain text instead of an object is read (it was left empty), an empty member of a zip archive is written as an empty file instead of being left out, and a firewall's browser check on a size request gives no size and one warning per host, as in metacheck.
- **Changed:** Crossref list fields are joined with a semicolon and empty fields left out, an empty OpenAlex abstract index adds no abstract, and PubPeer is always sent an array of DOIs. `repo_info_cache()` is no longer exported (metacheck exports only `repo_info_cache_clear()`).
- **Changed:** `regcheck_start_local(method = "docker")` passes the port to Docker Compose in `REGCHECK_PORT`, which the bundled RegCheck app (rebuilt from metacheck 4a61888) publishes; it used to write an override file.
- **Added:** `report_type = "checklist"` for `report()` and `report_repository()`: every check of every module as one list sorted by result (fix, improve, decide, information, fine), with the files of a repository as a tree. `checklist_html()` renders it from module outputs without Pandoc (D133). A module can return two new optional fields, `checks` (one row per check) and `checklist_section` (Markdown); a module that returns neither gives the same output as before. A module's output is the same under every report type; the checklist report folds its callouts when it renders (D132).
- **Changed:** module reports follow metacheck 0.4.3.7: `...` as the summary of a module without summary text, the heading spacing and the report ending, an empty subtitle for a paper without a title, and a brief report with no flagged modules.
- **Added:** reproducibility_check follows metacheck 0.4.x. The new outcomes are `needs_a_person`, `not_analysis` (a deposit with no analysis code), `docker_failed` and `download_too_large`. `total_timeout` is the time for running all scripts together, R and Python (default one hour); once it has run out, no further script starts. A script that stopped because of the order of the scripts, a missing `library()` line, a file another script writes later or an R default that has changed since it was written is run again with that fixed, and the second run runs only what the fix changes. The versions of the packages a run installed are recorded, `install_missing` installs only what the run needs, Python 2 scripts run in a Python 2 image, paths in the scripts are rewritten to the sandbox, `internet = TRUE` lets a run reach the network, and the install shows its progress. The module returns a `checklist_section` for the checklist report. New options: `metacheck.docker_image`, `metacheck.docker_image_py`, `metacheck.repro_internet` and `metacheck.repro_output_max_lines`.
- **Changed:** the sandbox stays pytacheck's own. The sandbox is opened for the host user only and the R library is a folder in it (D135), the library stays read-only while the scripts run (D136), and `metacheck.docker_user` is not read: the containers run as the host user (D137).
- **Changed:** `convert()`, `convert_bibr()`, `convert_grobid()`, `grobid_to_bibr()` and `paper_write()` have no default `save_path` any more, as in metacheck 0.4.3.7: call them with the folder to write to (they used to write to the working directory). `convert()` tries metacheck's server on SURF first, then the TU/e Grobid server, a Grobid on this computer and the servers of the online list, and with `keep_xml = False` it converts in a temporary folder. `read()` gives papers that share an id their own ids (`id~2`, as metacheck does).
- **Added:** `demopaper("stroop_effect")` and `demofile("repo")`, metacheck's small demo paper with its repository (code, data, codebook and `renv.lock`).
- **Changed:** `extract_eq()` numbers its groups by the sentence's place in its paper and gives text input the text ids 1, 2, ...; `json_expand()` turns the nested objects of an array of objects into columns `a.b`; `paper_id()` is each paper's own id, falling back to the info tables only for an invalid one; `stats()` searches a character vector as a text table with a `text_id` column; stat_p_exact trims the p-value text it matched; `causal_relations()` leaves missing sentences out instead of stopping on them. All as in metacheck 0.4.3.7.
- **Changed:** the statistical-output readers follow metacheck 0.4.3.7: short rows of an HTML table are padded with empty cells, R output is labelled "R output", recovered code goes to a temporary folder, a reported value matches the output within half a unit of its last decimal, a site named `""` gets a name of its own, the STATO map has new entries and a chart that cannot be drawn is replaced by a note. The R-output capture asks for `methods()` only of S3 generics, has metacheck's stand-ins for functions a script cannot use in a capture (`View()`, `windowsFonts()`, file choosers) and echoes safely while a `sink()` is open.
- **Changed:** data_check, codebook_check, repo_check and psychds_check follow metacheck 0.4.3.7. Data files: the extension registry, GeoTIFF and R-package service files, ODS sheets and notes sheets, `.rds` files written with `save()`, space-separated `.csv` files, a retry of an SPSS file in CP1252, and names that are not UTF-8 classified as Latin-1. Columns: repeated collision names, the exact `label` attribute and codebook rows without a label. codebook_check infers a scale's values only from a documented range. repo_check covers LDbase, tar archives, repositories it could not check, useless files and an error per link; file-naming messages give lengths in words. psychds_check plans relative paths, keeps folders below the shared ones, writes a README per folder and portable names, and checks each paper of a list on its own.
- **Changed:** code_check follows metacheck 0.4.3.7: compressed and binary files give no code lines, notebook and Quarto languages come from the kernel, renv's own files are left out, `sessionInfo()` and pin dates are recorded, the pin report lists Python packages, calls over several lines are read whole, and when the code will run, its first download also fetches what the run needs (with data_check).
- **Added:** `FAIR_repo(path, output_dir)`, metacheck 0.4.3.7's reorganised copy of a folder of research files for sharing. Nothing is downloaded and the folder is not changed: it is copied, the repository checks run on the copy (no code runs unless `execute = True`), and every file goes where the Psych-DS layout puts it, with a CSV next to each other data file, scripts pointed to the new paths, `setwd()` lines neutralised and each change listed in `CHANGES.md`. Next to the files it writes a `dataset_description.json` per study, an RO-Crate `ro-crate-metadata.json`, a `README.md` where the folder has none, a `requirements.txt` and `logs/`. The check results go to `logs/<folder>.json`, where metacheck writes an R data file (D138).
- **Added:** a column of a formal R class (S4, such as a lubridate period) in an `.rds` or `.RData` file is read as its plain values, and data_check names the class and its package, as metacheck 0.4.3.7 does.
- **Fixed:** repo_check looked up an OSF licence by the first character of the repository's URL instead of its id.
- **Changed:** RTF codebooks are read with metacheck 0.4.3.7's own steps (lines kept, escapes decoded, font and colour tables dropped; D134), so the `data` extra no longer installs `striprtf`.
- **Changed:** LLM answers are kept only for the session by default, in its temporary folder, as in metacheck 0.4.3.7: `llm_cache(True)` keeps them between sessions in `.metacheck_llm_cache` as before, and `llm_cache(False)` turns the cache off. Structured calls to Qwen 3 models on Ollama's `/v1` endpoint also send `reasoning_effort = "none"`, which that endpoint honours, so the model no longer reasons until the answer is cut off.
- **Changed:** an empty paper or paper list gives "na" ("There was no text to check.") in every text and reference module, and `marginal`, `stat_p_nonsig`, `causal_claims` and `ref_miscitation` give "na" instead of green when they find nothing to check. `paper_table()` of an empty paper list returns the typed, empty tables of an empty paper, as in metacheck 0.4.3.7 (it returned tables without columns).
- **Changed:** the text and reference modules follow metacheck 0.4.3.7: power maps the model's free-text answers onto the known values (no enum in the schema a provider could reject) and reports the paragraphs it did not check, prereg_check has the new AsPredicted columns and names a link it could not read, funding_check reads a title with the sentence after it, stat_p_exact trims the p-value text and reads `==` as `=`, open_practices gives every paper of a list a row, and the reference modules report a reference they could not look up as "na".
- **Added:** `POST /paper/module` of the web API takes the sender's own keys (`key_github`, `key_osf`, `key_dryad`, `key_researchbox`, `key_gitlab`, `key_openalex`) for that request only, as metacheck's web API does. A request with keys runs alone, because the keys are set for the whole process while it runs, so they never reach another request.
- **Changed:** `dspace7_links()` no longer looks up DOIs under LDbase's prefix 10.33009; `ldbase_links()` finds them.
- **Changed:** `ref_accuracy` left the `default` and `validated` presets, and the app no longer offers it, as metacheck 0.4.1.5 left it out of its apps: on PDF conversions most of what it flags are reading errors. `module_run()` still runs it. The validation table names metacheck 0.4.3.7 as the version the validated modules were checked against.
- **Added:** U243 (`validate()` makes a test paper per row of `gt`, so a repeated paper id gives two papers with one id), U244 (`report_qmd()` takes a `%s` in a title for a template placeholder), U245 (metacheck's unzip and untar stop at the first member with a name R warns about), U246 and U247 (psychds_check: a `.tsv` file with a valid Psych-DS name is planned for conversion, and a structure without `file_name` stops the module), U248 (the checklist headline said "could not run on our server" twice), U249 (metacheck refuses a bibr export whose `paper_id` is a number) U250 (`FAIR_repo()` lists a column of a Latin-1 CSV twice in `dataset_description.json`) and U251 to U253 (`llm()` stops when every text is missing, funding_check stops on a title whose next line is missing, and ref_miscitation stops on a database whose DOIs are a factor) in docs/UPSTREAM_ISSUES.md. The U-entries metacheck fixed in 0.4.x, in whole or in part, say so (U3, U4, U6 to U10, U14, U16 to U20, U22, U23, U25 to U28, U30, U79, U80, U83, U84, U103 to U111, U115, U117, U118, U120, U125, U126, U128 to U130, U132 to U148, U150, U151, U157, U158, U204 to U206 and U238), and the marks they made stale are removed.

### Compared with metacheck 0.3.3.2 (`dev` at 98105f6)

- **Changed:** the parity checks compare pytacheck with metacheck `dev` at 98105f6 (0.3.3.2) instead of f1062b4 (0.3.1, `dev` plus pull request #423). The pull request is merged, so the pin no longer names it. The R goldens are regenerated, and the marks and lock entries are settled against them: the marks that R's changes made stale (261 cases that now match R) are removed, the substitutions that no longer change R's text are dropped, and the marks that still hold are locked again.
- **Fixed:** data_check's summary of trial-level files ends "... not listed as separate datasets. Nothing is deleted." as metacheck's does; the sentence about `convert_psychds()` is gone.
- **Changed:** the Repository Check module's "How It Works" text carries metacheck's paragraph on API keys and its validation notice.
- **Added:** D131 (the module-manual link of a module that is not one of metacheck's own) and U242 (metacheck 0.3.3.2 stops `reproducibility_check()` on a code table without a `file_name` column) in docs/UPSTREAM_ISSUES.md. U241 notes that metacheck fixed the same bug in the same commit.
- The test helpers pass `report()`'s `args` by name (metacheck 0.3.3.1 inserted `report_type` before it), `rv_serve` forgets the hosts a case found to ignore Range requests, the Crossref recordings are read from `api.crossref.org/works/`, and the replay fallback to the old `api.labs.crossref.org` folder is removed.
- The prereg_check and reg_check goldens (138 cases), the dataone_info table-collisions golden and the accuracy report's R outputs are regenerated too, by the Parity workflow. Eight report marks of these cases are removed (metacheck 0.3.3.2 links the module's manual chapter and drops the inner `<div>` itself, D115), three are locked again, and four entries of `parity/accuracy/expected.yaml` that no longer explain anything are removed (D117, D118, U218, U241: metacheck now does the same).
- **Added:** the Parity workflow uploads the goldens it regenerates as a patch (artifact `regenerated-goldens`), so a machine without the R reference can take them over with `git apply --binary`.

### Fixed: extract_eq() hung on a long list of numbers in parentheses

- **Fixed:** a sentence with a parenthesised list of numbers that is not a df ("Items (1, 4, 7, 10, 13, 16, 19, 22) were reverse-scored, alpha = .85.") made `extract_eq()`, and so every read of a paper, backtrack for a time that grew 16-fold with each number: 3 s for seven numbers, 54 s for eight. It now takes milliseconds, with the same statistics. metacheck stops at PCRE2's match limit on such a sentence and finds none of its statistics (D130).

### Security: dependency updates for published advisories

- **Changed:** `uv.lock` and `install/constraints-app.txt` take the releases that fix the 78 advisories `pip-audit` reports against the locked versions: aiohttp 3.14.5, brotli 1.2.1, certifi 2026.10.23, filelock 4.2.4, msgpack 1.2.4, pillow 13.0.0 and pypdf 6.21.4.
- **Changed:** `uv.lock` and `install/constraints-app.txt` take pyasn1 0.6.5, for 4 advisories published after those updates.
- **Changed:** the app needs gradio 6.32.0 or later. It fixes an authentication bypass (CVE-2026-134825) that only works with gradio's server-side rendering on; the app turns that off. It also accepts pillow 13, so `pip install "metacheck[app]"` gets pillow 13 as well.
- **Changed:** `install.sh`, `install.ps1` and the Hugging Face Space's `Dockerfile` pass the constraints file with `--overrides` too, because gradio 6.31 and earlier cap pillow below 13.
- **Changed:** CI's dependency audit reads the exported lock as it stands (`pip-audit --no-deps --disable-pip`). It used to resolve the export again with pip, which failed on gradio's cap.
- **Known:** pillow 13.0.0 has one advisory without a fix (CVE-2026-137940): `ImageMath` crashes when it divides a 32-bit integer image by -1. metacheck does not use `ImageMath`. The audit accepts it until 10 January 2027 (`ci/vulnerability-exceptions.toml`).

### Performance: a C reader of `.rds` and `.RData` files

- **Added:** R's serialization format, which `data_read_head()` and `data_check` read `.rds` and `.RData` files with, is read by a small C extension (`metacheck.datacheck._rdata_c`). It builds the same Python objects as the Python reader, which stays as the fallback (an ASCII stream, `saveRDS(ascii = TRUE)`, is still read by it). An 8 MB rstanarm model (22 MB uncompressed) is parsed in 0.2 s, where the Python reader took 2.4 to 3.9 s; R's `readRDS()` takes 0.24 s.
- **Added:** the wheels for Linux (x86-64 and ARM), macOS (ARM and Intel) and Windows include the extension, built once per platform for every supported Python. An install from source compiles it when a C compiler is found and otherwise installs the Python reader, as before; `METACHECK_PURE_PYTHON=1` skips the compiler. `METACHECK_RDS_READER=python` picks the Python reader at run time (docs/ENVIRONMENT.md). The Docker images build it.
- **Changed:** both readers pause Python's garbage collector while they build an object and then move what they built to its oldest generation, so the collector does not walk a fitted model's million objects right after the read (half a second per model). Together with the C reader, `data_read_head()` of model fits and workspaces of 8 to 38 MB went from 2.7 to 3.0 s to 0.28 to 0.57 s (R: 0.24 to 0.46 s).
- **Changed:** data frame columns from `.rds` and `.RData` files are converted to pandas with numpy instead of value by value (integers, logicals, factors, dates, `integer64`, text): 200,000 rows and 8 columns in 0.05 s instead of 0.63 s. The values and types are the same.
- **Fixed:** an `.rds` or `.RData` file that holds R's base namespace, a package environment or an environment saved by name (as lazy-load databases and `refhook` write it) was reported as unreadable ("names in persistent strings are not supported yet", "unknown type 0"): four type codes of R's format were swapped.
- **Fixed:** an integer `Date` column (data.table's `IDate`) with a missing value made its file unreadable ("days=-2147483648; must have magnitude <= 999999999"); the value is now NA, as R shows it.
- **Fixed:** complex numbers with an infinite part are read exactly (`1+Inf i` had become `NaN+Inf i`, and `-0+1i` lost its sign), and without numpy warnings.
- **Changed:** an object nested deeper than Python's recursion limit allows (about 330 levels, for example a formula of 400 terms) is read by the C reader, as R reads it, instead of being reported as unreadable.

### Faster: data_check, from an audit of its slow spots

- **Faster:** a column of doubles is written out (`as.character()`) with C's `%.15g` wherever that is R's own text, and only the other values (scientific notation, trailing zeros) go through the R formatting; logical and date-time columns are written out with numpy. The text is the same (checked on 400,000 random doubles).
- **Faster:** a column's sample values write out only its first five non-missing cells instead of the whole column.
- **Faster:** the delimited-file reader counts each line's separators and finds blank lines with numpy searches instead of sums over every byte, and looks for a quoted `"NA"` only in a file that has one.
- **Faster:** an xlsx sheet read for a preview is parsed only up to the last row it keeps, as readxl stops there; plain numbers and cell references take a fast path.
- **Faster:** the careless-responding screen reuses the scale blocks found while classifying the file's columns instead of looking for them again, and a text column's distinct values are parsed as numbers once each.
- **Faster:** the file-manifest search stops writing out a column once too few of its cells are left to name the repository's files.
- **Fixed:** writing out a date-time column with a missing value (`as.character()` in the column checks, and a row through such a column) failed with "Unknown format code 'd'"; the missing value is NA, as in R.
- On the fivethirtyeight/data repository, `data_check` takes 207 s instead of 303 s (R metacheck: 342 s). On generated packages it takes 26 s instead of 57 s for a 45 MB CSV (200,000 rows), 7 s instead of 19 s for a 20,000-row xlsx file and 7 s instead of 13 s for a 50,000-row SPSS file. The results are the same in each.

### Added: an R engine (R metacheck's own checks, shown with pytacheck's report)

- **Added:** `metacheck.rengine` runs R metacheck's modules in an `Rscript` subprocess, one per run, and turns their outputs into `ModuleOutput` objects with the parity tooling's encoder (`canonical.R`), so pytacheck's report shows them as it shows its own. R reads the same paper file as pytacheck. A run ends R, and everything R started, at its time limit, when it is stopped, and when its process is ended. `pip install "metacheck[r]"` names the choice (it adds no Python package); R and the metacheck R package are installed separately, and `pytacheck r-engine` says whether they work. See [docs/R_ENGINE.md](docs/R_ENGINE.md).
- **Changed:** where R can run metacheck, R is the default engine of the app; Python (pytacheck's own modules) is the experimental port, faster and with best-effort parity to R. Where R cannot run metacheck (no R, or no metacheck R package), nothing changes: Python runs, as before. The REST API stays on Python unless started with `--engine r`, so clients that send no engine keep Python's results.
- **Added:** `engine=r` / `engine=python` on the REST API's `POST /paper/check`, `GET /paper/modules?engine=r`, and `pytacheck serve --engine` (`METACHECK_API_ENGINE`) to fix a server's default. The response has the same shape, with `engine` added and R metacheck's `metacheck_version`. See [docs/API.md](docs/API.md#the-r-engine).
- **Added:** "Run checks with: R metacheck / Python (experimental)" in the app, under "Read PDFs with", where R runs metacheck (on a shared server only with `METACHECK_APP_R_ENGINE=on`), with R chosen. With R, the page offers only R metacheck's checks, checks papers only, runs the data check in R too, and the report and the results line name R metacheck's version.
- **Added:** where the page offers both engines, each one names its version: the choice reads "R metacheck 0.3.3.2" and "Python 0.4.0a2 (experimental)", the page's title names both, and the results line says which one ran ("Ran 5 checks with R metacheck 0.3.3.2 on ..."). The hint under the choice calls Python an experimental, optimized port with best-effort parity to R.
- How the R engine shows R's results is D129 in docs/UPSTREAM_ISSUES.md.

### Ported from metacheck: the R changes up to 98105f6 (0.3.3.2, 14 October)

These port the changes metacheck made between `f1062b4` (the pinned commit, which does not move) and `98105f6`: the data check and repository changes and the other fixes. The R Shiny apps are not ported (pytacheck's app is its own). Each change that differs from the pinned R is in docs/UPSTREAM_ISSUES.md (D87 to D128, U218 to U241).

#### Data checks: one file type per extension, file naming and new extensions

- **Changed:** File types follow metacheck's one-type-per-extension table: `.json`, `.rds`, `.por` and `.jasp` files are data; shell scripts, JavaScript/TypeScript and PHP files are code; `.html`/`.htm` are web pages (documentation). `file_category()` now classifies `.json`/`.rds` files as data instead of leaving them undecided, and data_check, repo_check and the data-package checks count a `.json` file as data (was code) and an `.html` file as documentation (D89).
- **Changed:** Psych-DS's `dataset_description.json` is classified as documentation, like `ro-crate-metadata.json`, so psychds_check keeps it at the dataset root (D90).
- **Changed:** `check_file_naming()` no longer reports runs of 8 digits that are not valid YYYYMMDD dates, which flagged IDs and accession numbers. repo_check's naming table shows "Required"/"Suggestion" instead of "bad"/"suggestion" (D91).
- **Changed:** in the data package checks (`datapackage::default` and the TU/e preset `datapackage::tue`), a `.json` file now counts as data and an `.html` file as documentation, so a rendered report no longer stands in for code (D89). The TU/e preset's own file-name date suggestion is unchanged.
- **Added:** `.rdat`, `.str` (STRUCTURE) and `.dtg` (DTAG) files are recognised as data, and NetLogo (`.nlogo`) and Julia (`.jl`) files as code (D92).
- **Fixed:** with LLM use off, data_check's study-group step sends nothing to a model and groups the files by its rules alone. Before, every such run said "The study-group step did not get an answer for N files (the model request failed)" (U241).
- **Fixed:** data_check downloads and opens archives (`.tar.gz`, a zip it could not peek into, ...) under the default `download = "data"`; before, they were never fetched (U220).

#### Dryad: complete listings, SHA-256 checks and a note on the API key

- **Changed:** `dryad_info()` lists a dataset's files 100 a page (one request for up to 100 files) and returns `storage_size`, `files_total` and `files_incomplete`; `repo_check` gives each Dryad file `repo_size`, the dataset's own size, which `download_repo_files()` uses to decide whether the dataset's zip fits the download budget (D93).
- **Added:** the first Dryad lookup without an API key says once that Dryad needs a key to download file contents, even from a public dataset; a Dryad download refused with HTTP 401 for that reason now says so in the failure report, and `dryad_file_download()` lists why each file failed in `attrs["failed"]` (D94).
- **Fixed:** a Dryad file listing that stops early now warns and is marked `files_incomplete`, and is not cached (U221).
- **Fixed:** Dryad files published with a SHA-256 checksum are verified after download (U222).
- **Fixed:** a Dryad dataset cited under another Dryad DOI prefix or as a bare DOI is downloaded as one archive, like other Dryad datasets (U223).

#### OSF, GitHub and GitLab: far fewer requests

- **Changed:** listing an OSF project (`osf_info(recursive=True)`, used by `repo_check` and `osf_file_download()`) asks for the whole component tree, with each component's storage providers, in one request per 100 components instead of two requests per component; `osf_file_download(mode="all")` finds its components the same way. When this listing cannot be used, components are listed one by one as before. A private component that your OSF token can see without you being a contributor to it is no longer listed (D95).
- **Changed:** a GitHub repository linked to an OSF project is listed through GitHub (2 requests, with file sizes) instead of folder by folder through the OSF, and its files are downloaded from GitHub; the OSF listing is still used when GitHub cannot list it, for example a private repository (D97).
- **Changed:** `github_tree_files()`, `gitlab_tree_files()` and `download_repo_files()` no longer send a request to a GitHub or GitLab repository's web page before using the API; a repository the API does not find (404) is reported as invalid or inaccessible. They take one repository at a time (D96).
- **Changed:** checking the OSF token allows 15 seconds and one retry, so a slow OSF no longer makes a valid token look unverifiable (D98).
- **Changed:** repository lookups no longer wait 0.5 s after their last request (D99).
- **Changed:** the bundled bibr 10.5 paper schema names itself `https://scienceverse.org/schema/paper-v10.5.json`, where scienceverse.org now keeps it (D100).
- **Fixed:** a bibr server that refuses the API key (HTTP 401 or 403) is reported as "the API key is not valid", not as a server that is not running (U224).
- **Fixed:** `mendeley_info()` reports a dataset that does not exist as `unfound` also when Mendeley answers HTTP 200 with only an error; it came back as a dataset with every field empty (U225).

#### Other repositories: DSpace, PsychArchives, 4TU, Dataverse, DataONE, Zenodo and Figshare

- **Added:** more repositories are recognised: Figshare's VTechData, USDA Ag Data Commons and University of Adelaide instances and the UCL, VTechData, USDA and Adelaide DOI prefixes; DSpace 7's eCommons (Cornell) and Apollo (Cambridge); legacy DSpace's DataSTORRE (Stirling). dspace.ut.ee is read through its DSpace 7 API only (D101).
- **Added:** Figshare DOIs that do not contain the article id (VTechData, USDA Ag Data Commons, older Adelaide records) are resolved through Figshare's DOI lookup (D109).
- **Changed:** `dspace7_links()` no longer looks up the paper's own DOI or DOIs of repositories other detectors handle. It looks each DOI up once per session in doi.org's handle API, and it recognises items cited under a repository's former address (D102).
- **Changed:** fewer requests to repositories. A DSpace 7 item takes 1–2 requests, a PsychArchives/legacy DSpace item 1, and a DataONE package's missing file sizes 1 Solr query. A 4TU `uuid:` DOI or a shared-prefix Dataverse DOI takes one handle-API lookup, remembered for the session. Zenodo's files-archive endpoint is not tried again after it answers 404 (D103, D104, D105, D106, D107, D108).
- **Added:** `psycharchives_info()` returns `PA_rights`, the item's access status. DSpace 5 installations are supported (D104).
- **Fixed:** a DSpace 7 bundle with more than 20 files is listed in full, with a warning when the host lists fewer files than it reports (U226).
- **Fixed:** the licence of a PsychArchives/legacy DSpace item, and in repo_check, is the item's licence, not its access status ("restrictedAccess"). Thumbnails and other derived bitstreams are no longer listed as files, and DSpace 5 file links work (U227).
- **Fixed:** `zenodo_file_download()` no longer says "Downloaded as one archive" when the archive could not be downloaded (U228).
- **Fixed:** a Figshare institutional DOI whose suffix is not an article id no longer yields a wrong id, and UCL's `10.5522/04/<id>` DOIs give the right one (U229).
- **Fixed:** Figshare files kept in folders keep their folder in `figshare_info()`, in downloads and in repo_check, so same-named files no longer overwrite each other. An article listing fewer files than its size accounts for is listed in full (U230).

#### Zip archives: fewer requests, local copies and whole downloads

- **Changed:** a zip's listing no longer starts with a HEAD request when the repository's own listing gives the zip's size (Zenodo, Figshare, Dataverse, Dryad, ReShare and the zip peeks of `repo_check`, `data_check` and `code_check`); `zip_peek()` and `zip_decision()` take `size` (D110).
- **Fixed:** a zip inside a ResearchBox is listed and read from its unpacked copy; it used to be asked for at the box's web page, which refused it (D110). `repo_check`'s rows for a zip's entries have a new column, `archive_size`.
- **Fixed:** a host that sends the whole file to a range request is no longer read whole when the file is large (over 2 MB): the answer is closed unread (U231). Once a kind of URL has done this, later peeks and member fetches of it in the session give up at once; a whole answer of up to 2 MB is used for every member of the zip (D111).
- **Changed:** members of a remote zip that lie close together are fetched with one range request (D112).
- **Added:** when many members of a zip within the download budget are wanted, `download_repo_files()` and `code_check` download the zip once and extract them, and keep it for the next run; on Dryad, which limits requests per day, whenever the zip fits the budget (D113).

#### Text and papers: subscripted effect sizes, Grobid line wraps, Crossref

- **Fixed:** `extract_eq()` keeps a subscripted statistic that Grobid wrote as two words: "Hedges' g av = 1.76" has `lhs` "Hedges' g av" (it was "av"), and "g av = 0.43" and "d Z = 0.89" have "g av" and "d Z" (they were "av" and "Z", a z statistic). `stat_effect_size` therefore counts these effect sizes and checks them, and also reads values written with an underscore ("g_av = 0.56", "d_z = 0.5"); `extract_tests()` and `match_reported_output()` no longer take such a d_z for a z-test (U218).
- **Changed:** `stat_effect_size` reports a subscripted Hedges' g (g av, g_av, gs, gav, ...) that matches none of the formulas it tests as `indeterminate`, not `no_match`: g_av depends on the condition SDs and their correlation, which t(df) does not give. A plain g and Cohen's d are checked as before (D87).
- **Fixed:** reading Grobid TEI removes the space a PDF line wrap leaves in a DOI or repository link ("https ://doi. org/10.5061/ dryad. m20hf10", "10.5281/ zenodo.5810881", "osf. io/ abc12"), so these links are found in the text and `all_urls` lists them whole ("http://dx.doi.org/10.1098/rspb.2004.3003", not "http://dx.doi") (U219).
- **Changed:** `crossref_doi()` (and `add_bib_match()` through it) asks Crossref's production API (`api.crossref.org`) instead of the experimental `api.labs.crossref.org` mirror (D88).
- **Changed:** `read()` of a directory or a list of files warns when it skips a file it cannot read, with the file's name and the reason ("Could not read v11.json: bibr export schema 11.0 is not supported ..."); it was only logged (D6).

#### Reports: a static and a brief report type

- **Added:** `report_type()` and a `report_type` argument of `report()`, `report_repository()` and `report_package()`, and `-t/--report-type` of `metacheck report` and `metacheck package`: `simple` writes a static page with no script, safe to send by email; `brief` and `simple_brief` write a to-do list of only the modules that need attention, with what to fix and how each module was validated (D114).
- **Added:** the app offers each report as a static page for email too (D114).
- **Added:** `psychds_file_plan()`, the Psych-DS file plan of data_check's structure; psychds_check reports it and reproducibility_check uses it when psychds_check has not run (D116).
- **Changed:** the report's summary is a list of linked rows, a module's details have no extra box, and "How It Works" links the module's chapter of the metacheck manual (D115).
- **Changed:** codebook_check identifies scales and tasks only with `extract_scales=True` (experimental, unvalidated), and its summary no longer counts documented variables missing from the data (D117).
- **Changed:** code_check's summary names the files without comments and the files that load libraries in several places, and mentions setwd()/install.packages() only when found (D118).
- **Changed:** in a brief report, data_check's summary no longer says how the files were grouped into studies, whether the study-group step got an answer, or which demographic columns were found; the full report keeps them (D128).
- **Fixed:** a module whose title has punctuation (e.g. "Funding Check (Overinclusive)") gets a valid heading id, so its heading shows no stray `{#...}` and the summary links to it (U232).

#### Reproducibility: Python code

- **Added:** `reproducibility_check` assesses Python code (`.py` files and Jupyter notebooks) alongside R: dependencies (from imports, pinned by the repository's `requirements.txt` or `pyproject.toml`), data-path rewrites, run order and missing inputs, and with `execute = TRUE` it runs each script with `python` under the same sandbox as R code (a locked-down Docker container by default; on this machine only with `sandbox = "process"`). What a script prints is matched against the statistics the paper reports (D119, D122, D123, D124, D125, D126, D127).
- **Added:** `metacheck.repro` exports `repro_dependencies_py()`, `repro_install_deps_py()`, `repro_run_scripts_py()`, `repro_install_deps_py_docker()` and `repro_run_scripts_py_docker()` (D119).
- **Changed:** the default Docker image for R code is `ghcr.io/scienceverse/metacheck_r_large:latest`, and Python code runs in `ghcr.io/scienceverse/metacheck_py_small:latest` (D120).
- **Changed:** `code_file_refs(include_writes = TRUE)` also finds Python write calls (pandas' `to_csv()` and the like, `savefig()`, `np.save()`, `pickle.dump()`), but not conversions such as `pd.to_datetime()` (D121).
- **Fixed:** in a Docker run, a write the module redirects into the sandbox's `output/` folder now names the folder as the container sees it, so the write no longer fails (U239).
- **Fixed:** the module's no-code and other-code notes name Python, and the reported-vs- reproduced match, the SPSS/Stata sections and the self-reproducible output section are kept for a paper with only Python code (U233, U234, U238).
- **Fixed:** for Python code, a file a script writes with `open(path, "w")` is not taken for a missing input, `open()` counts as a write only by its mode, an `os.chdir()` alone in a block no longer breaks the script, and `pyproject.toml` pins are read as TOML (U235, U236, U237, U240).

### Faster: data_check on large data files

- **Faster:** `data_check` no longer writes out every cell of a numeric, logical or date column when it looks for a file manifest (a table that lists the repository's files). Such a column can only list files when a file in the repository is named like a number, so it is skipped otherwise.
- **Faster:** the careless-responding screen computes each respondent's IRV only for the respondents it flags, as only theirs is reported.
- **Faster:** an integer column is written out as its digits and read back as numbers without going through the text value by value.
- On a package with a 100,000-row CSV, a 300 x 400 survey and an xlsx file, `data_check` takes 11 s instead of 21 s (metacheck 0.3.3.1: 9.5 s). Its results are unchanged.
- **Added:** `benchmarks/repo_bench.py` times repo_check, code_check and data_check on repository links in metacheck and pytacheck, each run cold, with the requests made per host.

## 0.4.0a2

Second pre-release on PyPI. Compared against the R package at commit
`f1062b4` (metacheck 0.3.1, `parity/UPSTREAM.toml`). Parity with the R package
is no longer a goal in itself: the changes below replace reproductions of R
with Python libraries, read what bibr extracts, and add modules of pytacheck's
own (`figure_table_refs`, `author_check`, `license_check`). The changes that
alter results are listed in docs/UPSTREAM_ISSUES.md (D74 to D86).

### Changed: bibr is the PDF reader where it is set up, with a hint on the trade-off

- **Changed:** the paper page lists bibr first in "Read PDFs with", and a line under the choice says that bibr is more accurate but slower and GROBID is faster but less accurate. The choice stays open either way.
- **Changed:** the page starts on bibr where bibr is set up here (a key in `SCIVRS_API_KEY`, or a key saved or a local bibr chosen by the setup). Where it is not, the page starts on GROBID, and the hint says so: "bibr is not set up on this computer (on this server on a shared server), so GROBID is used. Enter a bibr key to read PDFs with bibr." A bibr service that cannot be reached at run time still stops that run with a message that names GROBID as the way forward.

### Changed: the app draws the steps of a run, and has a switch for a paper or a data package

- **Changed:** while a check runs, the app lists its steps under the buttons, in place of Gradio's bar over the results (which were hidden, so the bar was rarely seen): read the PDF, extract the text with bibr or GROBID, run the checks, write the report and, when it is ticked, check the shared data files; for a data package, download the repository or open the archive, run the package checks and write the report. Each step is ticked when it is done, with the time it took. The running step says what it is doing ("3 of 19: StatCheck", "2.1 MB downloaded", "Waiting in its queue") and has a bar that fills only with a known fraction; while bibr or GROBID extract, which report no fraction, it has a moving bar and says why. A run that fails marks the step it stopped in and says why. The page scrolls to the steps when a button is pressed, shows "Starting" until the server starts the run, and on a shared server says when a run waits for a free place. The "Check a data package" page draws the same steps.
- **Added:** a switch at the top of the paper page, **Paper** or **Data package**. Each side has its own box text, options and demo button. Dropping a data package while the switch is on Paper (or a paper while it is on Data package) moves the switch, and a line under the box says how what it holds will be checked; moving the switch by hand takes out what the other side's box held. A data package preset (`--preset`) starts the page on Data package.
- **Added:** "Try the demo package" checks a small made-up study (`metacheck/resources/demos/sleep_study`) that has a few problems on purpose: a junk file, names and email addresses in a data file, and no licence.
- **Added:** `METACHECK_APP_PRESET` (and `metacheck-app --hosted --preset NAME`) starts a shared server's page on a preset, for example `datapackage::tue`, so that a group gets a link that opens on their checks. A shared server takes only presets made of built-in checks and does not start with another. See [deploy/space/DEPLOY.md](deploy/space/DEPLOY.md#a-link-for-one-group).
- **Changed:** `datapackage::tue` no longer adds `metacheck::license_check`. That check reads a paper's licence, so for a package with a LICENSE file it said "No license was found" next to the documentation check's "Licence file: LICENSE".
- **Fixed:** a repository link typed without `https://` (`github.com/owner/repo`) or a bare Zenodo DOI in the paper page's box was checked as an upload that had gone ("Your upload is no longer on the server"). It is now fetched like a full link.
- **Changed:** a shared server ends a run's process when the person leaves the page, and never runs more than two processes at a time, also when people leave runs that are still going.

### Added: a TU/e data-manager preset and one-line commands

- **Added:** `datapackage::tue`, a preset for TU/e data managers. It is the data package checks (`datapackage::default`); the licence is checked by the documentation check (a LICENSE file, or a licence the README names). It is listed on the "Check a data package" page, so it needs no install step of its own. The check list is one `pack.json` entry, so it is easy to change.
- **Changed:** the installers' pinned commit (`REF` in `install.sh` and `$Ref` in `install.ps1`) moved to current `main`, so the default one-line install gets the code of the last merges.
- **Added:** TU/e data managers install and open the app on that preset with one line (`--steward --preset datapackage::tue` on a Mac or Linux, `METACHECK_STEWARD` and `METACHECK_APP_PRESET` on Windows). The commands are in [docs/TRY.md](docs/TRY.md#for-tue-data-managers).

### Added: the app says what it is doing while it checks

- **Added:** the paper page and the data package page of `metacheck-app` name the stage while a run goes on: reading the PDF, extracting it ("Extracting with bibr" or "Extracting with GROBID"), "Running check 3 of 19: <the check's title>", and building the report. For a repository link they also show the download (how much has arrived) and the unpacking. A shared server shows the same.
- **Added:** the bar counts only what is known. Its fraction is the checks finished of the checks to run, or the share of an announced download; while bibr or GROBID extract, which they do not report, it stays at 0 and the stage text and the clock of the page say what is going on. With bibr's job API the text also says whether the job is "waiting in its queue" or "running", the only status bibr reports (no stage, no fraction); bibr in-process can report stages through a progress tracker, which the app does not use. No percentage is made up.
- **Added:** `convert_bibr(on_status=...)` (the `"bibr"` backend) calls a function with the job's status each time it changes. `metacheck.core.scope.module_progress()` lets a caller hear `(done, total, label)` as `report_module_run()` (and so `report()`) starts each module.
- **Changed:** the bar of the data package page no longer jumps to 0.5 when a host does not announce the size of a download, nor stops at 0.9 when it does; the data check of a shared server no longer holds the bar at 0.95.

### Performance: repository fetching and reference checks

- OSF projects are listed concurrently in input order, and duplicate metadata requests share their in-flight work during a listing. Requests have shared origin-host limits across nested pools (four to api.osf.io, eight to other hosts); retries, rate-limit handling and cancellation still apply, including when a queued request learns that the host's quota is exhausted. Unknown file sizes are probed concurrently once per distinct URL; repositories refused by the file-count cap need no probes.
- With `cache=True`, complete public recursive OSF listings survive a process restart for five minutes (`metacheck.osf.cache_ttl` sets the lifetime in seconds; zero disables tree reuse). Failed and incomplete listings are not reused, and private or view-only trees are not persisted. Already extracted ZIP members are checked against the listing's size and CRC before reuse; corrupt or partial files are fetched again.
- Reference checks reuse the reference table within a trusted run, returning copy-on-write views. Table replacement, paper-ID changes and later runs invalidate it; direct calls outside a run always rebuild. The CI mutation check covers bibliography tables too.
- RapidFuzz is now a core dependency: reference matching always uses native edit distance, and its quadratic Python fallback is removed. Reference-check results are unchanged.
- The OSF listing cache key (`_osf_cache_key`) is a SHA-256 of the input, endpoint and authentication identity instead of R's readable `url::recursive=...` string; the three parity cases that compared it are marked `deliberate` (D86), which turns the committed-goldens parity job on main green again.

### Added: a data package in the paper box, from an archive or a repository link

- **Added:** the app's paper page has one box for everything. Drop a paper (PDF, GROBID XML or bibr JSON) and it is checked as before; drop a zip or tar archive of a data package, or type the link of a public repository (GitHub, GitLab, OSF or Zenodo), and it is checked as a data package with the preset chosen under "Choose the checks" (the new "For a data package" choice). A folder on this computer can be typed in the box too. The page tells the three apart, and says in plain words what it cannot check.
- **Added:** `metacheck package LINK` (and `pytacheck package LINK`) checks a repository link: the repository's archive is downloaded to a temporary folder, unpacked under the archive limits, checked and removed. `--offline` refuses a link. The GitHub, GitLab, OSF and Zenodo links that are understood are listed in [docs/DATAPACKAGE.md](docs/DATAPACKAGE.md#repository-links); Dryad, Dataverse, Figshare and 4TU are not yet.
- **Added:** archives are checked against zip bombs as they are unpacked, not only by their declared sizes: the bytes that are really written are counted against the limit, a member that expands past 256 MB and by more than 250 times its packed size is refused, and so are folders deeper than 40 levels, paths and names of more than 1024 and 255 characters, duplicate names, encrypted members, a tar that is streamed and not trusted to its headers, and a zip inside an archive (an .xlsx, .docx or .ods, or a zip) that would expand past 1 GB. The unpacked package must also fit the free disk space.
- **Added:** a repository link is downloaded only from the hosts it names, over https on the default port, and to public addresses only (a redirect to another host, a plain-http address, this computer, a private network or a cloud's metadata service is refused). A download is stopped at 5 GB or after 15 minutes, and a web page in place of an archive is refused. A token set on this computer (`GITHUB_PAT_GITHUB_COM`, `GITLAB_PAT`, `OSF_PAT`) is sent to the host's API only, and never on a shared server.
- **Added:** on a shared server a package is checked in the run's own process under the time limit, with lower limits (50 MB downloaded, 1 GB unpacked, 20,000 files, a ratio of 100), with the concepts named by rules (no classifier model), and the upload and everything the run made removed afterwards. The report comes back as a link that holds it.
- **Added:** `POST /package/check` on the API checks a data package sent as a `file` (a zip or tar) or as a `link` (a repository), under the shared-server limits, and answers with each check and the HTML report.
- **Changed:** `check_package` and `report_package` take a link, `download_timeout`, `credentials` and `progress`; `open_package` takes `max_ratio` and `max_depth`. A package that is not a link or a path is read as before.

### Added: a guided setup after the install

- **Added:** `metacheck-setup`, a short wizard that the installers run after installing. It asks what you want to check (data packages only, or papers too), how papers are read when you pick papers (a bibr key, bibr on this computer after a warning about several GB of models and about GPU or Apple Silicon, or later) and an email address for open APIs such as OSF, Crossref and OpenAlex. Answers are saved in `app-settings.json` next to the saved bibr key; `metacheck-app` applies the email and, for bibr on this computer, starts `bibr serve` on port 8000 and needs no key for it. The paper page starts on bibr when a key was saved or bibr runs here.
- **Added:** installer options `--setup` / `-Setup` (ask again; otherwise it asks once), `--no-setup` / `-NoSetup` or `METACHECK_NO_SETUP=1` (never ask) and `--with-bibr` / `-WithBibr` (install bibr into the same environment; the wizard asks for it only when bibr on this computer is chosen). With `--steward` the paper questions are skipped. Without a terminal the setup is skipped.
- **Added:** browser sign-in to bibr in the setup wizard (OAuth device flow): it shows a short code, opens the browser, waits for you to approve and saves the token it receives like a pasted one. When the hosted service has no sign-in yet, or cannot be reached, the wizard says so and asks for a pasted token as before.

### Added: choose the checks in the app

- **Added:** the paper page of the app has "Choose the checks": a list of every check it can run, ticked as before, so a person can run more or fewer. Checks that take minutes or need a key (code_check, repo_check, codebook_check, psychds_check, reproducibility_check, reg_check, causal_claims) are not offered, and what the browser sends is checked against the list, on a shared server as well.
- **Added:** "Start from" lists the paper presets of installed packs and of the config (not a shared server's packs), so a pack can give a group its own set of checks; choosing one ticks its checks and passes its arguments.
- **Added:** `metacheck-app --preset NAME` starts the app with that preset chosen; a data package preset opens the package page. The installers take `--preset NAME` (`-Preset NAME`, or `METACHECK_APP_PRESET`), also with `--steward`, and pass it on only to an app that knows the option.
- **Changed:** the app runs figure_table_refs, author_check and license_check by default (they take well under a second on the demo paper), so it runs 19 checks instead of 16.

### Changed: ethics_check and open_practices skip papers bibr classifies as not applicable

- **Changed:** ethics_check no longer asks a review, meta-analysis, commentary, correction or retraction for an ethics approval statement, and open_practices no longer flags a commentary, correction or retraction for not sharing data or code, when bibr classifies the paper so (`info.paper_type`, with a confidence of at least 0.7 when one is given). Such a paper is `na` with a sentence that says why (D85).

### Added: license_check, the license the paper is published under

- **Added:** the module `license_check` (pytacheck's own; metacheck has none). It reads the license bibr extracted (its SPDX identifier, link or statement) and, when there is none, looks for a Creative Commons license named in the text ("CC BY 4.0", a creativecommons.org link, "Creative Commons Attribution License"). CC BY, CC BY-SA and CC0 are green; a license that forbids commercial reuse or derivatives, or "all rights reserved", is yellow; no license found is `na`.

### Changed: the COI, funding and ethics checks fall back to bibr's statements

- **Changed:** coi_check, coi_check_oi, funding_check, funding_check_oi and ethics_check still search the text with their regular expressions first; a paper they find nothing in now gets the statement bibr extracted from the document's structure (`info.coi_statement`, `info.funding_statement`, `info.ethics_statement`), so a statement kept in a back-matter note is no longer missed (D84).

### Changed: open_practices reads bibr's data availability statement

- **Changed:** open_practices reads the data availability statement bibr extracts. A sentence of the statement that names neither code nor materials is a data statement without the word "data" (`They can be found at https://osf.io/abc.`), and a statement bibr kept outside the text (`info.data_availability`, from a JATS back-matter note) is searched too, as rows without a `text_id` (D83).
- **Added:** the summary table's `no_data` column: the statement says there are no data to share ("not applicable", "no new data were created or analyzed", "did not generate any data"). Without shared data such a paper is no longer red: "No shared code detected; the paper states it has no data to share." is yellow, and green when code is shared; the data report says the statement reports no data. A paper list's summary text adds the number of papers that state they have no data.

### Added: author_check, a check of the authors' ORCIDs, affiliations and corresponding author

- **Added:** the module `author_check` (pytacheck's own). It lists each author bibr extracted with their ORCID and whether its ISO 7064 check digit is valid, whether they are the corresponding author, their e-mail address, their affiliations (and how many bibr matched to ROR) and their number of CRediT roles. The light is yellow when a person has no ORCID or no affiliation, an ORCID has an invalid check digit, or no corresponding author is marked; a group author ("The Europe PMC Consortium") needs no ORCID, and affiliations that name no author (older exports) are not judged.

### Added: figure_table_refs, a check that every figure and table is referred to

- **Added:** the module `figure_table_refs` (pytacheck's own; metacheck has none). It lists each figure and table with the number of sentences that refer to it, read from bibr's cross-references to it and, when there are none, from a search of the text for its label ("Figure 2", "Fig. 2a", "Tables 1 and 2") outside the captions. A figure or table never referred to turns the light yellow; all referred to is green; a paper without figures or tables, or whose figures have neither labels nor linked references (older exports), is `na`.
- **Changed:** the built-in pack lists pytacheck's own modules under `pytacheck_modules` in `pack.json`; they have no parity cases (there is no R result to compare with) and a provisional status entry like the other built-ins.

### Changed: all_urls lists bibr's links

- **Changed:** all_urls reads the paper's `url` table, the links bibr (or the TEI and JATS readers) extracted with their visible text, and adds the URLs written as plain text that are not links. A link whose text is not its URL ("the data", "Supplemental Material") is listed, and a URL cut by a line break inside it (`https://github.com/Lak-`) is listed whole (D82).
- **Changed:** dotted names that are not URLs are no longer listed: a bare host name must end in a top-level domain (the ICANN section of the Public Suffix List, shipped as `resources/data/tlds.txt`) and not be called as a function, so `pwr.t.test`, `is.na(x)`, `data.csv`, `Soc.Lond` and `publishers.This` go; so do a bare IPv4-shaped number (`1.9.12.31`, a version number; an address with a scheme or a path stays) and the end of a DOI (`xyz.abc` of `doi:10.5555/xyz.abc`). A URL is cut at a closing bracket it did not open (`https://osf.io/abc).foot_2`), and an `ftp://` scheme or a non-ASCII first letter (`naïve.org`) is kept.
- **Added:** the table's `link_text` (a link's visible text), `url` (the link: `https://` added when the text has no scheme), `domain` (its host, without `www.`) and `source` (`"link"` or `"text"`) columns. Rows are in document order.
- **Unchanged:** `extract_urls()`, the summary table and the traffic light.

### Changed: JSON fields and table columns are read by their exact name

- **Changed:** fields of API replies (Crossref, DataCite, doi.org, PubPeer, RegCheck, OSF, Zenodo, GitHub, GitLab, Dataverse, Dryad, Figshare, ReShare and the other repositories), of JASP, jamovi, Qualtrics `.qsf` and bibr files, notebooks, `renv.lock` and stat_output documents, of LLM parameters, the `view_only` key of an OSF link and the columns `file_category()` and `crossref_query()` read are matched by their exact name. metacheck reads them with R's `$`, which falls back to a unique prefix (a ReShare file with `hash_type` but no `hash` got the checksum `"SHA1"`, a Qualtrics choice with only `DisplayLogic` got its label from the display logic) (D81).
- **Changed:** a string or number where a JSON object belongs has no fields, so a bibr export, notebook, `.qsf` file or OSF metadata file of that shape is read instead of stopping with "$ operator is invalid for atomic vectors" (`stat_output_validate()` still fails on such an entry, as metacheck does).
- **Unchanged:** results on real data: no API or file format relies on a prefix match. The parity cases that change were built to show the prefix match or the scalar error. A Crossref reply without a `status` reports its message-type as the error instead of stopping.
- **Internal:** the private `_dollar`, `_dollars`, `_dollar_key`, `_dollar_atomic`, `r_dollar` and `_r_dollar` copies are gone; their callers use `metacheck._values.field` or plain key and column lookups. Two small exact lookups stay where `field` does not fit: `_member` for `.qsf` objects (pairs that keep duplicate names) and statout's `_field_found`, which tells a `null` member from an absent one.

### Changed: R code is read from R Markdown and Quarto chunks without R

- **Changed:** `code_extract_r()` (and `code_parse_r()`, code_check and reproducibility_check on `.Rmd`/`.qmd` files) reads the chunks statically instead of reproducing `knitr::purl()` and evaluating chunk options with a small R evaluator (D80). Chunk delimiters, `#|` options and `<<label>>` references work as before.
- **Changed:** chunk options are used only when they are literal (`eval = FALSE`, `purl = FALSE`, `error = TRUE`, `engine = "python"`, `#| eval: false`). An option that is an R expression (`eval = params$run`, `eval = !knitr::is_latex_output()`) is not evaluated and counts as not given, so the chunk is extracted as R code; knitr dropped a chunk whose `eval` it could not evaluate (also a typo such as `eval=False`). `child` documents are not read.
- **Fixed with it:** malformed chunk options, a `NA` first code line, `engine = NA` and similar input no longer make the extraction fail; an empty chunk of another engine no longer gives a `## NA` line; a document that mentions `\Sexpr{}` is still read as R Markdown when it has R Markdown chunks.
- **Changed:** YAML `params` are written as `params <-` and one `list(...)` line, with `!r` values as their R source (knitr evaluated them and wrote `dput()`'s wrapped lines).
- **Unchanged:** the extracted code of every R Markdown/Quarto file in the test and parity inputs, except a test fixture whose `eval=False` chunk is now extracted, and the accuracy report.
- **Removed:** `metacheck.codecheck._purl` and `metacheck.codecheck._reval` (1,748 lines); the extractor, `metacheck.codecheck._chunks`, is 511.

### Changed (breaking for API clients): the REST API returns plain JSON

- **Breaking:** the REST API (`pytacheck serve`) no longer copies the JSON encoding of metacheck's plumber API (jsonlite's defaults). Responses are plain JSON (D79):
  - scalars are not wrapped in arrays: `"status": "ok"`, `"count": 47`, `"traffic_light": "red"`, `"report_html": "<!DOCTYPE html>…"` (were `["ok"]`, `[47]`, `["red"]`, `["<!DOCTYPE html>…"]`);
  - a table is an array of row objects that holds every column, with `null` for a missing cell (missing cells were left out);
  - numbers keep full precision (were rounded to 4 decimal places), and `NaN` and infinities are `null` (were the strings `"NA"`, `"NaN"`, `"Inf"`);
  - a missing value is `null` (`"summary_text": null`, was `{}`), and an absent paper table is `[]` (was `{}`).
- **Unchanged:** routes, parameters, status codes, and error bodies (`{"error": "…"}`, already unboxed).
- **Migrating a client:** drop the `[0]` that unwrapped scalars, read a missing table cell as `null` rather than an absent key, and stop parsing `"NA"`/`"NaN"`/`"Inf"` strings. [docs/API.md](docs/API.md#responses) shows the shapes.
- **Removed:** `metacheck.api.jsonlite` (`to_json`, `format_number`).

### Changed: statcheck runs on plain Python values and scipy

- **Changed:** the statcheck port behind `stats()` and stat_check computes with plain Python values (`None` is missing) and `scipy.special`, not with a port of R's runtime (three-valued `NA` logic, R's warnings and errors) and of R's nmath library (`metacheck.stats._rmath` is removed) (D78). The t and F p-values use the same reductions to the incomplete beta function as R's `pt()` and `pf()`, so on the 21 papers of the accuracy report every result of `stats()` and stat_check is unchanged, to the last digit of each p-value.
- **Fixed with it:** a result whose p-value cannot be computed (zero degrees of freedom in a t, r or F test) or whose consistency cannot be decided is left out, never reported as consistent. statcheck reported such a result as having no error when the statistic and the p-value were given with `<` or `>` (`t(0) < 2.1, p > .05`), which could make stat_check green.
- **Changed:** infinite degrees of freedom (a number too large for a float) follow scipy: a t test or correlation uses the normal distribution, a chi-square or Q test gets p = 1, and an F test cannot be checked and is left out (R uses the chi-square limit for F, and failed on a small chi-square statistic).
- **Changed:** statcheck's flags (`OneTailedTests`, `pEqualAlphaSig`, `pZeroError`, `OneTailedTxt`, `AllPValues`, `messages`) must be `True` or `False` (or 1 or 0); another value such as 2 raises `ValueError` (R treated 2 as `FALSE`). `stats()` takes statcheck's settings as ordinary keyword or positional arguments (`stats(paper, stat="t", alpha=0.01)`): an abbreviated name (`alp=`) or `texts=` raises `TypeError` instead of being matched as R matches `...`. Calling `statcheck()` no longer emits R's warnings (`NAs introduced by coercion`).
- **Smaller:** the statcheck port and `stats()` are 1,105 lines, down from 1,711.

### Internal: data_check helpers read column kinds from pandas dtypes

- **Changed:** `datacheck/_checks_rvec.py`, a 621-line model of R's atomic vectors (`RVec`, `rvec()`, `chr()`, `num()`, `quantile7()`, `tolower()`, ...), is gone. The data_check and codebook helpers read a column's kind (numeric, logical, text, categorical, date-time) from its pandas dtype through the small `datacheck/_kinds.py` and use plain pandas, numpy and Python string operations (D77). `as.character()` keeps R's number formatting where users see it (messages, sample values).
- **Unchanged:** every traffic light, count and reported number on real data files; the parity cases of the data areas and the accuracy gate give the same results.
- **Edge cases (D77):** a list mixing `True` with numbers is text, `as.numeric()` of a date-time is `NA`, a whole number beyond 2^31 is written in full in a message, lower- and upper-casing are Python's, and `data_check_constant()` counts the text `"NaN"` like any other value (R's `table()` drops it, and fails on a column of only `"NaN"`).

### Changed: json_expand reads plain JSON

- **Changed:** `json_expand()` parses each reply with `metacheck._json.loads()` and flattens it, instead of reproducing jsonlite's R value model, R's deparser and `utils::type.convert()` (D76). A JSON null stays missing, also in text columns (metacheck gives `""` there). A nested array or object is the text of its values joined by `";"` (`["E", "F"]` is still `"E;F"`; `{"b": [1, 3]}` is `"1;3"`, not `c(1, 3)`). Column types are still guessed from the values: `true`, `"TRUE"` and `"F"` make a logical column, `"1"` an integer, `"2.5"` a number; anything else is text.
- **Changed:** JSON is read strictly: a reply with comments is a `"parsing error"`. `{"$date": ...}` is an ordinary object, not a date, and no column is complex. A repeated key keeps its last value, an empty key is a column, and an array that mixes objects with other values is `"not a list"`: metacheck stopped with an error on all three.
- **Unchanged:** the values extracted from every recorded LLM reply, including the `power` module's prompt-based fallback; the `error` column (`"parsing error"`, `"not a list"`); the Markdown fence handling; the suffixes on clashing names.
- **Removed:** `metacheck.text.json_expand.as_numeric` and `type_convert`; use `metacheck._values.as_float` for R's `as.numeric()` of one value. `causal_relations()` reads the Space's replies as plain dicts and lists.
- **Smaller:** `text/json_expand.py` is 199 lines, down from 1,235.

### Changed: code files are decoded with chardet, not a port of readr's ICU and vroom pipeline

- **Changed:** `code_read()` (and so `code_check()`, `reproducibility_check()` and the other readers of code files) decodes a file's bytes in `codecheck/_decode.py`: a byte order mark picks UTF-8, UTF-16 or UTF-32; valid UTF-8 is read as UTF-8; anything else is read in the encoding chardet names when it is fairly sure (confidence 0.2), else as Windows-1252, and bytes that fit neither show as `<xx>`. Lines end at LF, CRLF or CR (D74).
- **Removed:** the ports of ICU's charset detector, vroom's line indexer, glibc's iconv tables and base `readLines()` (3,864 lines), with the R-fidelity corpus that pinned them.
- **Result changes to watch:** UTF-8 and ASCII scripts read exactly as before. Hebrew (ISO-8859-8, Windows-1255) and UTF-32 files are now read as their text where R showed `<xx>` bytes; files mixing CR with CRLF line ends keep every line; a binary file gives lines of text instead of an error.
- **Dependency:** chardet (0BSD, pure Python) is a core dependency. The `charset` extra stays as an empty alias so `metacheck[charset]` still installs.

### Changed: a .qmd report holds its tables as HTML

- **Changed:** `report(output_format="qmd")`, `report_qmd()`, `module_report()` and `scroll_table_qmd()` write each table as a raw HTML block (the table `report_table()` renders: the same cells, column widths, page size and `column` layout), not as metacheck's R chunk that rebuilds the table as R code and calls `metacheck::report_table()` (D75). A `.qmd` report with tables ends with one HTML block of their styles and pagination script, so Quarto renders it without R or metacheck. `report_qmd()`'s `tables` argument takes only `"html"` (the default); `"r"` is an error.
- **Changed:** a module report that contains a table always folds under "View detailed feedback" in the HTML and `.qmd` reports. metacheck measured the table's R code against its 300-character limit, so the smallest tables stayed open; on the 151 outputs with a table in the accuracy corpus nothing changes.
- **Removed:** `metacheck.report.render.deparse()`, the port of R's `deparse()` (with its Unicode tables) that wrote the chunks. Its parity cases go with it; the `scroll_table` cases are marked `deliberate` (D75). The "unused argument" messages and RegCheck's list cells, which quoted values with it, use a one-line R literal (`metacheck._r.base.r_literal`) and read as before.

### Internal: one `as.character()`, `as.numeric()`, `as.integer()` and `trimws()`

- **Changed:** private copies of R's coercions whose rules matched the shared helpers are gone: 9 `as.character()` copies (`_chr`, `_chr1`, `_cell_chr`) use `metacheck._values.as_str`; 7 `as.numeric()` copies (`_r_as_numeric` in `datacheck.files` and `statout.r_output`, `_as_numeric` in `statout.spv` and `repro.core`, `_num` in `archives.github`, the bodies of `datacheck`'s `as_numeric_str` and `archives.download`'s `_num`) use `as_float`; 3 `as.integer()` copies (`_as_int`, `_int`) use `as_int`; 3 `trimws()` copies (`_trim`, `_trimws`) and 2 `paste(collapse =)` copies use `metacheck._r.trimws` and `paste`. The copies left are the ones whose rules differ: R's 32-bit integer range, `NA` as NaN or as `"NA"`, a warning on coercion, list unwrapping, `str()` instead of R's number formatting, dates and times, other whitespace sets.
- **Unchanged:** results on real inputs. The shared helpers read a few malformed values differently: a hexadecimal number without digits (`"0x."`) is `NA`, an infinite GitHub rate-limit header or R-output line number, and a Grobid year that is not a number, are `NA` instead of an error, a decimal string is truncated as `as.integer()` does, and a container is `NA` rather than its Python text.

### Internal: one missing-value test and one `isTRUE()`

- **Changed:** the 25 private copies of `_is_na`/`_is_missing`/`_isna` and the 4 copies of `_is_true` that matched the shared helpers are gone; their callers use `metacheck._values.is_missing` and `is_true`. Code that imported `is_na` from `metacheck._r` uses `is_missing` from `metacheck._values` under its own name (`metacheck._r.is_na` stays as an alias). The copies left are the ones whose rules differ (R's `%in% TRUE`, `x$name` partial matching, a `None` that is `NULL` and not `NA`).
- **Unchanged:** results. The only values the shared test reads differently are a numpy NaN of a narrower float type, `NaT` and `pd.NA` in the few copies that missed them, which now count as missing as they do everywhere else.

### Deprecated: top-level names that only mirror metacheck's R exports

- **Deprecated:** 38 top-level names that exist only because the R package exports them, and that no module, check, pack, CLI command, API route or app page uses (decided by the maintainer, 2026-10-10). They go in the next minor release. Together with the helpers only they use, they are about 5,000 lines.
  - Repository downloads: `dataverse_file_download()`, `dryad_file_download()`, `dspace7_file_download()`, `figshare_file_download()`, `psycharchives_file_download()`, `researchdata4tu_file_download()`, `reshare_file_download()`, `zenodo_file_download()`. Use the `repo_check` module, then `download_repo_files()` on its file table.
  - Repository listings: `fsd_info()`, `fsd_links()`, `github_info()`, `github_languages()`, `github_readme()`, `osf_api_check()`, `osf_preprint_list()`, `psycharchives_info()`, `psycharchives_links()` (use `dspace_links()`), `rbox_info()`.
  - Zenodo upload: `zenodo_upload()`.
  - Database queries: `check_orcid()`, `credit_roles()`, `datacite_doi()`, `doi_lookup()`, `doi_resolves()`, `get_orcid()`, `openalex_doi()`, `openalex_query()`, `orcid_person()`, `rw()` (use `retractionwatch()`).
  - Paper corpora: `papers_available()`, `papers_load()`, `papers_metadata()`, `papers_remove()`.
  - HTML exports: `export_jasp_html()`, `export_mplus_html()`, `export_omv_html()`, `export_spv_html()`, `export_stata_smcl_html()`.
- **How it warns:** the first read of one of these names from `metacheck` (or `pytacheck`), as `pc.name` or `from metacheck import name`, gives one `DeprecationWarning` that names the release it goes in and the replacement, if there is one. The name keeps working. Importing it from the submodule that defines it (`from metacheck.archives.zenodo_upload import zenodo_upload`) does not warn. The names stay in `__all__` until they are removed, so `from metacheck import *` warns for each of them.
- **Not deprecated:** the token and credential settings (`*_pat()`, `dryad_auth()`), which the checks read; the cache controls (`repo_cache_*()`, `repo_info_cache*()`, `osf_cache_clear()`, `zip_peek_cache_clear()`, `llm_cache_clear()`, `metacheck_cache_info()`), which manage what the checks write and which module help and messages point to; `retractionwatch()`, `rw_update()`, `rw_date()`, `FLoRA_update()` and `FLoRA_date()`, the databases that `ref_retraction` and `ref_replication` read and whose help points to them; the local RegCheck server (`regcheck_*_local()`), which `reg_check`'s error message points to; `llm_reasoning()`, an LLM setting; and functions of the checks themselves that no module happens to call (`data_col_stats()`, `data_check_constant()`, `data_check_design_name()`, `data_check_outliers()`, `data_promote_header_row()`, `code_parse_r()`, `import_spv()` and the other statout importers, `stat_output_validate()`, `rep_if()`, `format_bib_authors()`). The evidence for each deprecated name is in [docs/API.md](docs/API.md#deprecated-python-names).

### Changed: the bibr extra requires bibr 0.6.0

- **Changed:** `metacheck[bibr]` (and so `metacheck[all]`) requires bibr 0.6.0 or later, the first bibr release on PyPI that writes export schema 12.x (it writes 12.1). It allowed bibr 0.5.1, which writes 11.0, so `pc.read("paper.pdf")` stopped with the error that names the schema.
- **Comes with it:** bibr 0.6.0 depends on pyarrow, so the extra now installs it, and with pyarrow pandas keeps text in Arrow by default. Arrow cannot hold the lone surrogates that stand for the bytes of a file name that is not valid UTF-8, so `check_file_naming()`, `file_category()` (and `data_classify_files()` through it), the file listing of the data package checks and `llm()` given bytes raised `UnicodeEncodeError` on such names when pyarrow was installed. Those columns are now Python-backed strings, as data_check's raw text already was. Without pyarrow nothing changes.

### Changed: LLM calls go through the official provider SDKs

- **Changed:** `llm()` sends its requests with the official SDKs of the providers (`openai`, `anthropic` and `google-genai`), not with a hand-written port of ellmer (D73). The SDKs are the optional extra `metacheck[llm]` (also in `metacheck[all]`; the one-command installer installs it) and are imported when a model is first called, so `import metacheck` loads none of them. Without them a call gives an error row that says how to install them. OpenAI-compatible providers (Groq, DeepSeek, Mistral, OpenRouter, Hugging Face, Perplexity, Portkey, Cloudflare, Azure OpenAI, Ollama, LM Studio, vLLM) go through the `openai` SDK's chat completions, `openai/...` models through its Responses API.
- **Unchanged:** the arguments of `llm()` (without `capture_reasoning`), the options and their defaults (temperature 0, `max_tokens` 4096, five attempts on a structured reply that is not valid JSON, `llm_max_calls` 30, `llm_timeout` 180 s), the result columns, the `.error` and `.error_msg` columns, the warnings, the fallback of `power`, and the reasoning-effort settings.
- **Result changes to watch:** request bodies are the SDKs', no longer ellmer's byte for byte, so a model can answer differently from before; `power` on Gemini still sends its schema in `responseSchema`, as ellmer does (through the request body the SDK merges in, because the SDK's typed `response_schema` refuses a `null` among the values of an enum; `responseJsonSchema` made `power` return an extra all-null row and was not used). `scripts/llm_power_before_after.py` and `scripts/llm_power_compare.py` measure it on a set of papers.
- **Removed:** `llm_model_list()` and the model listings, the bundled price table, the Ollama-native chat path (Ollama works through its OpenAI-compatible `/v1` endpoint), and reasoning capture (`capture_reasoning`, the `.reasoning` column). A parameter an SDK does not take is dropped with a warning (`seed` on Anthropic and on OpenAI's Responses API).
- **Cache:** the LLM cache is a folder `json` of JSON files named by a SHA-256 of what was asked. R's `.rds` entries in the cache folder are not read, written or deleted, so a cache filled by metacheck is not used.
- **Fixed with it:** `GOOGLE_API_KEY` and `GEMINI_API_KEY` both mean Gemini: either one picks Gemini as the default model and either one is sent as its key (`GOOGLE_API_KEY` first, as in the Google SDK).
- **Smaller:** `src/metacheck/llm/` is 2,621 lines of Python, down from 6,315 (and the 1,027-line price table is gone).

### Changed: remote zips are read with zipfile, and downloads share one retry stack

- **Changed:** `zip_peek()` and the member fetches of `download_repo_files()` read a remote zip with Python's `zipfile` over HTTP range requests. metacheck's own reader of the zip format (the byte parsing, the inflating and the CRC code, with their tests and parity cases) is removed. Archives that could not be listed now are: Zip64, a central directory beyond the first 128 KB, a host that answers HEAD without a length. bzip2 and lzma members are fetched. In 30 real Zenodo zips (one after the other, cache on) 30 are listed instead of 23, with 65 requests instead of 69; the 23 that were listed before cost the same and list the same files (D65). A member costs one range request, none when the archive came whole with its listing (D67).
- **Changed:** a local archive is extracted with `zipfile`. A member it cannot read is skipped with the usual warning and the rest is still extracted; R's `unzip()` stops at the first such member and drops the rest (D66).
- **Changed:** every storage request goes through `metacheck.http.request()`: file downloads, whole-archive downloads (OSF, Zenodo, GitHub, GitLab, Dryad), the zip probes and the Zenodo uploads. The copies of the retry, redirect and rate-limit loop in `archives/download.py`, `osf.py`, `zenodo.py` and `zenodo_upload.py` are gone. Downloads and probes get 5 tries instead of 3 (the Zenodo upload keeps the 3 tries of its own policy), with a random backoff of 1 to 2^n seconds (at most 60) instead of 2^n (at most 30). A host's rate-limit reset is waited for (and said so, from 5 s) for every request to it; with `skip_on_api_limit` any 429 ends the request at once (a plain 429 used to be retried), and a file asked for after the host's limit is known is not requested (D68). A whole-archive download retries a 429 or a 5xx (it retried one confirmed 429).
- **Unchanged:** the OSF and Zenodo token goes on to the storage host a redirect leads to, and no other host's token does (tested both ways); downloads are written to a temporary file and moved into place; progress messages. The disk cache of zip listings is version 2: a listing of an archive that could not be read before is made again.
- **Not changed yet:** the single-try streaming downloads of Dataverse and ResearchBox do not retry, as in metacheck.

### Changed: reproducibility_check runs the paper's code in Docker by default

- **Changed:** `reproducibility_check(execute=True)` now runs the paper's R code in a Docker container: `sandbox` defaults to `"docker"` (metacheck's default is `"process"`, which runs the code on your own machine, D62). In the run phase the container has no network, a read-only root file system, a throwaway sandbox directory, a non-root user and no capabilities. Without Docker, `execute=True` stops with an error that says why and how to go on, and nothing is run; it never falls back to your machine.
- **To run on your machine:** pass `sandbox="process"`. It works as before, and each run warns (`PytacheckWarning`) that nothing is isolated, so use it only for code you trust. A caller that passes metacheck's own default `c("process", "docker")` now gets a `ValueError`: name the sandbox you want.
- **Fixed with it:** the sandbox directory is writable from the container, so the paper's code could leave a symbolic link in it that named a file on your machine, and the host followed that link when it wrote the next runner script (the file was overwritten) or read the next script (its text went into the report). After every container, links that leave the sandbox directory, and named pipes, are now removed. This applies to `sandbox="docker"` only; with `sandbox="process"` the code runs as you anyway. The report also shows the code's output in a fence that its own output cannot close (a longer fence is used when the output holds a run of four or more backticks), so output cannot add a `{r}` chunk that Quarto would run when the report is rendered.
- **Fixed after the first merge:** the container ran as a fixed user 1000:1000, which cannot enter the private sandbox directory of a Linux host user with another uid (a GitHub runner is 1001), so every script failed with "Permission denied". On Linux the container now runs as your own uid and gid; a root host and Docker Desktop use 1000:1000, and for root the sandbox is handed to that user first. Rootless Docker is not verified.
- **Unchanged:** the static phase (`execute=False`) needs no Docker and runs nothing. The install phase (only with `install_missing=True`) still has network access, by design, and sees only the install script and the package library.

### Changed: delimited files are read with pandas, not with a port of fread

- **Changed:** the maintainer decided (2026-10-04) to stop reproducing R libraries by hand where Python libraries do the job. The 1,937 lines that ported `data.table::fread()` and the `read.table()` tokenizer are gone. `.csv`, `.tsv` and `.txt` files are read with pandas' C parser (`datacheck/_files_delim.py`, about 540 lines), which splits the fields; a small layer keeps what data_check relies on: finding the table (the first run of two or more lines with the same field count, a single column otherwise), the blanks around unquoted fields, `NA` strings, the type ladder (logical, integer, 64-bit integer, double, date, timestamp, text) and the head-only reads with their size limits. The sniffers for the separator and the header, the encoding handling and `data_read_head()` keep their rules, except that the separator sniffer now counts candidates outside quoted text. The strtod helpers the column checks use moved to `datacheck/_files_strtod.py`.
- **Same result on 364 of the 382 delimited files** in the repository (fixtures, parity inputs and the upstream test files): the same columns, types, missing and unique counts, traffic light and message from data_check. A 100,000-row CSV is read in 0.36 s instead of 0.83 s and a head read of it in 6 ms instead of 31 ms; a small file takes about 0.6 ms longer (the 382 files take 0.78 s instead of 0.54 s).
- **Fixed:** a doubled quote inside a quoted field is one quote (`"he said ""hi"""` is `he said "hi"`), where fread keeps both (U216). A UTF-16 file (E-Prime exports and other Windows files) is decoded, for the separator and header sniffers as well as the reader, where R reads its bytes and finds no rows; a tab-separated UTF-16 `.txt` is now classified as data (U217).
- **Differs on purpose:** quotes that are not CSV quoting are read by a local rule, and R's four whole-file quote rules are not reproduced (D69): a quote opens a quoted field only at the start of a field, and one that is followed by text before the separator (`"a"b`, JSON text saved as `.csv`), or never closes, is an ordinary character, so one bad quote no longer changes how the rest of the file is read; where such a quote would end the table, the quoted part is also tried closed (as pandas reads it) and kept if it reads more rows at the same width. A file of blanks is empty, and a file with no run of lines of the same width is one column (D70); a tab that follows a separator in a text column is stripped like a space (D71); a `.tsv` file with no tab outside quoted text in its first 100 lines, which another separator splits evenly, is read with that separator, where R reads every `.tsv` with a tab (D72). The parity cases that show it are marked and locked.
- **Removed with it:** the fread fuzz tests and the tests that pinned the internals of the two modules. The behaviour is kept by tests that compare the reader with recorded fread output (`tests/datacheck_files/test_delim.py`) and by `tests/datacheck_files/test_delim_reader.py`.

### Upstream sync: metacheck dev 49f97ec5 (metacheck #424-#452)

The R reference is metacheck `dev` at 49f97ec5 merged into pull request #423 (the bibr export schema 12.0 work this version already follows). Ported:

- **Zip archives and downloads:**
  - `zip_peek()` lists zips on hosts that refuse HEAD (S3-backed storage) with ranged requests, and `zip_peek(cache = TRUE)` keeps listings on disk; new `zip_peek_cache_clear()`. A failed peek that may pass later is not cached (U210).
  - `download_repo_files()` downloads OSF, Zenodo and Dataverse repositories file by file. GitHub, GitLab and Dryad archives need listed sizes and are cut at twice `max_download_size`. Archive members that fail to download are reported with the reason, in `attr(, "failed")` of the `*_file_download()` functions too.
  - `osf_file_download(mode = "zip")` keeps the whole project within `max_download_size`: an archive is taken only while its listed files fit, its download stops past the budget, and the rest is downloaded file by file, smallest first; files left out are `attempted = FALSE` (metacheck stops on this path: U209).
- **data_check:** `peek_zips` is on by default: a downloaded zip is unpacked and its files are classified and listed as their own rows. `cache` and `skip_on_api_limit` are passed on to `repo_check` and to the zip peek. GIS (`.shp .dbf .shx .prj .sbn .sbx .cpg .gpkg`), phylogenetic (`.nex .nwk .tre .phy`), mass-spectrometry (`.mzxml .mztab`) and `.ply` files are data by their extension; `.tab` and `.table` are readable plain-text tables.
- **stat_effect_size:** Hedges' g (`g`, `Hedges' g`, `gs`) is checked for coherence like Cohen's d. `gav`, `gz` and `grm` count as reported effect sizes (U212).
- **code_check:** R package-list variables (`pkgs <- c(...)`, loop variables, `character.only`, `lapply(pkgs, library)`, `p_load(char = )`) are resolved to the names they hold or dropped; their own names are no longer reported or installed as packages. Empty code files are checked like any other file. `cache` and `skip_on_api_limit` reach the zip peek, and `skip_on_api_limit` reaches `repo_check`.
- **reproducibility_check:** a package CRAN cannot find is reported as unavailable, with `install.packages()`'s own warning, instead of "installed but not loadable"; a 404 on the CRAN Archive listing is "package not found in the CRAN Archive" and no longer counts as a network failure (the Docker install script does the same). `peek_zips` defaults to TRUE.
- **repo_check:** new `skip_on_api_limit`; `cache` and `skip_on_api_limit` also apply to zip peeking. A DSpace 7 repository gets its doi and licence row in `repo_metadata`.
- **Repository hosts:**
  - 4TU.ResearchData: articles cited by a uuid DOI are looked up, and downloaded, by the numeric id the DOI resolves to.
  - Dataverse: phys-techsciences.datastations.nl is added; a DOI prefix shared by several installations (10.17026, the DANS Data Stations) is resolved through doi.org by the resolved host name (U211).
  - DSpace 7: `dspace7_links()` finds DOI mentions that resolve to a DSpace 7 repository; `dspace7_file_download()` carries the item's doi and licence and returns an empty listing for an item without files.
  - DataONE: KNB `#view/` and `catalog/view/` URLs and bare `knb.<n>.<rev>` package ids are recognised; files listed without a `<physical>` description are included, with their size from the member node.
  - Figshare: collections (URL or `10.6084/m9.figshare.c.` DOI) expand into their articles; institutional DOIs with two sub-prefix segments give their article id.
  - OSF: the token check at start-up gives up after 5 seconds.
- `cap_report()` keeps its name although metacheck made it internal (D61).
- Metacheck fixed bugs that this version had marked: Dataverse DOI routing (U32) and empty code files (U67, U87); those cases match R again.
- Fixed while porting (metacheck has these too):
  - Files unpacked from an archive take their own extension's type (`data`, `code`, `text`) instead of the archive's (U213).
  - An archive in `local_path` is no longer unpacked into the user's folder: metacheck writes `<archive>.contents/` next to it, and the next run lists every unpacked file twice. pytacheck unpacks it to `metacheck-archives/` in the temporary folder (U214).
- `download_repo_files()` no longer fails when a file table read as text has a missing `repo_url` and a GitHub, GitLab or Dryad archive is still to be downloaded.
- A zip whose HEAD request failed for a passing reason (429, 5xx, no connection) is not cached on disk as unlistable (U210), and zip-listing cache entries are written under unique temporary names, so two threads cannot interleave one.

### Parity tooling

- `python -m parity generate --jobs N` runs the case files' R sessions side by side (`0`: one per CPU). A full regeneration took about 6 minutes instead of about 45; the parity and upstream-sync workflows use it. `generate` warns when the R sessions leave files in the checkout outside the goldens.

### Fixed

- The default LLM model (the first provider whose API key is set) is now set when metacheck loads, as R's `.onLoad()` does, not when the LLM code is first imported. Before, a module run before and after that import used different session-cache keys.

### Added: data package checks

- The `datapackage` pack, in every install, checks the folder or archive of data, code and documentation that comes with a paper: `datapackage::package_files`, `datapackage::package_structure` and `datapackage::package_docs` (and `package_pii`, below), and the preset `datapackage::default`, which adds `metacheck::data_check` and `metacheck::codebook_check`. Each check also returns a checklist (item, title, status `fail`, `warn`, `manual`, `pass` or `na`, detail) for a data steward to work down. A pack can supply its own policy as a preset.
- `datapackage::package_pii` looks for personal data by value in the data files of a package (csv, tsv, Excel, ODS, SPSS, Stata, SAS; the first 5000 rows of each): Dutch citizen service numbers (BSN, with the 11-check), student numbers (only in a column named like one), phone numbers (Dutch and international), IPv6 addresses, Dutch postcodes and columns of people's names (the column name says so and the values read like names). It is in `datapackage::default`, has one checklist item for each kind (`pii_bsn`, `pii_student_number`, `pii_phone`, `pii_ipv6`, `pii_postcode`, `pii_name`) and `pii_scan` for files that were not read, and an extra `hits` table. It reports files, columns and counts, never a value, and a hit is a hint for a person (status `manual`). It does not change `metacheck::data_check`, the port of R's checks. Details and limits: docs/DATAPACKAGE.md.
- `metacheck package PATH` (also `pytacheck package`) runs them on a folder, or on a zip or tar archive extracted to a temporary folder that is removed afterwards, without a paper. It takes `-m`, `--preset`, `-a`, `--offline`, `--record` and `--json` like `run`, and `-o FILE` (or `-f html|qmd|md`) writes a report titled with the package's name. A path that cannot be opened exits with status 2.
- In Python: `metacheck.datapackage.check_package()` and `report_package()`. Modules that take `local_path` and `local_only` are given the package's folder and `local_only=True`, so nothing is looked up online; the run record has a new `package` key (name, source, archive) in place of a paper. Everything runs on your machine; the one download is `data_check`'s concept model (see "a local concept classifier" below), which `-a concepts=rules` skips. Guide: docs/DATAPACKAGE.md.
- `datapackage::package_readme` drafts a README for a package, by rules and without an LLM, and hands it back as a file. It keeps the author's README text character for character and adds only what is missing: a section the README lacks (in the template's order, in the heading style the README uses), the text under an empty heading, the file list (a folder tree, one line for each top-level folder and file, the formats with counts, the naming convention when it is evident), the variables of the tabular data files (names, types and number of empty cells, never a value) and the licence. What only a person knows is a `<Describe ...>` placeholder in the syntax `package_docs` already flags, so running that check on the finished draft lists every gap. The sections and headings come from the README template data (the `readme` option; sections may have a `prompt` and a `fill`, and the template a `prompts` map). It is not in `datapackage::default`: select it with `-m datapackage::package_readme`. The package is never written to. Details and limits: docs/DATAPACKAGE.md.
- **A module can hand back files.** A module result's `files` key (file name to `str` or `bytes`, a plain name with no folder) is collected by `module_files()`, exposed as `.files` on the result of `check_package()`, `report_package()` and `run_modules()`, and written by `write_module_files()` (`metacheck.module`). `metacheck package --files-dir DIR` writes every returned file into `DIR`, which is created; it refuses a folder that is the package or inside it, and an existing file unless `--force` is given (exit status 2). `-o` still means the report. A `files` result that is not a dict (a table, say) is left alone; a dict whose names or contents are not usable fails that module with a message that says why. Guide: docs/MODULES.md and docs/DATAPACKAGE.md.
- `datapackage::package_docs` can decide "the research involved people" from the paper's abstract, **opt-in** (`abstract_lookup`, `paper_doi`; on the command, `metacheck package --abstract-lookup` and `--paper-doi DOI`). With a DOI (given, or the DOI on the README's line for the publication) it fetches the abstract and nothing else, from Crossref or else OpenAlex, runs the live-data detection of `ethics_check` on it, and on a hit sets `human_participants` so the ethical approval and informed consent rows become required. It never decides "no": an abstract without participants, a record without an abstract, a bad DOI, no network, a timeout and `--offline` all leave the rows to a person (`manual`) as before, with one line that says why (`human_participants_note`, `human_participants_source`, `abstract_decision`, and the row's detail). The result keeps the decision and the one sentence that matched, not the abstract. Off by default: with no switch no request is made. Only the DOI leaves the machine (and the User-Agent every request carries); no file name or README text is sent. The module does not declare `requires=["network"]`, so `--offline` keeps it and skips only the lookup. Details: docs/DATAPACKAGE.md.

- The local app has a second page, "Check a data package" (`/package`; `metacheck-app --page package` opens it, also in an app that is already running). Name a folder or upload a zip (up to 1 GB), choose a preset and run: it shows one row per check and the checklist, coloured by traffic light, and offers the report to download. The presets listed are the ones that run a `datapackage::` check, found through the pack registry, so a pack's own policy preset appears once the pack is installed and the app is started again. Everything runs on the computer that runs the app. An uploaded archive is unpacked with the guards of `check_package()` and lower limits (5 GB, 100,000 files). The page reads the folder you type, which the paper page never does (it reads only uploads), so it reads only inside your home folder: the path is resolved first, links are followed, and the folder that results must be inside home, or inside a folder of the new setting `METACHECK_APP_ROOTS` (separated like a `PATH`). Otherwise anything that can reach the local app with its token could make it read any folder you can. The hosted app (`--hosted`) has no such page.
- On that page the local classifier for the concepts of data columns is on by default, as in `metacheck package`. Without the `concepts` extra, which the installer does not add, the page uses rules only and says so under the results, with the command to install the extra; untick the box to download nothing. `check_package_source()` in `metacheck.app.package` takes `local_classifier=True` by default.
- `check_package()` and `report_package()` take `max_bytes` and `max_files` to lower the limits on an extracted archive.
- The installers take `--steward` (`-Steward` on Windows, or `METACHECK_STEWARD=1`): the same install, and the app opens on the data package page. It does so only if the installed app knows `--page`; the pinned commit is not moved by this change, so until it is, a steward install opens the paper page.

### The import package is metacheck

- **Changed:** the import package is now `metacheck` (`src/metacheck`). `import pytacheck` and the `pytacheck` command keep working: every `pytacheck.<sub>` is the same module object as `metacheck.<sub>`, and type checkers see the public names through stubs. Packs may declare `requires.metacheck`; use `>=0.4.0a2.dev0` if the pack does `import metacheck`, because 0.4.0a1 has no `metacheck` import package. `requires.pytacheck` is still read, and `pack check` warns if both are given. The pack scanner treats `pytacheck.*` and `metacheck.*` alike. Saved tables and the repo-info cache keep their format, so files move between this version and 0.4.0a1 both ways (until the change below). Not renamed yet: the store id, the logger names (records still carry `pytacheck`), the install record and pack module names, the command's help name and the version line (the folders keep their name; see below).
- **Things that do change:** warnings now come from `metacheck.*` modules, so a warning filter that matches `module="pytacheck..."` needs `metacheck` instead. `importlib.resources.files("pytacheck")`, `pytacheck.__file__` and `pytacheck.__path__` point at the small alias folder; use `files("metacheck")` or a subpackage such as `files("pytacheck.resources")`. Messages that name a module or a file of the package name it under `metacheck` (for example `metacheck.pack_install()`, `metacheck/resources/...` in `status --check`, and `module 'metacheck.io' has no attribute ...`).
- **Upgrading an old git install:** run `pip uninstall pytacheck` first. An install from before the distribution was renamed owns the same `pytacheck/` folder. **In a git checkout** that has been on an older commit, run `git clean -fdX src/pytacheck` once to remove the old bytecode folders.

### Settings and saved files use the metacheck name

- **Environment variables:** every `PYTACHECK_*` variable now has a `METACHECK_*` name, which is read first; the `PYTACHECK_*` names keep working unchanged. If both are set to different values, one line says which is used (the value is never shown). Two exceptions: `PYTACHECK_LLM_CACHE_DIR` still comes before `METACHECK_LLM_CACHE_DIR`, which is R metacheck's name for the same shared cache; `METACHECK_LLM_MODEL` and `METACHECK_LLM_MAX_CALLS` keep their meaning. **Changed:** `METACHECK_EMAIL` is now read before `PYTACHECK_EMAIL`. A variable set to spaces only now counts as unset; this changes the setting for `*_CACHE_DIR`, `*_DATA_DIR`, `*_LOG`, `*_RSCRIPT` and `*_LLM_CACHE_DIR`, `*_NO_SLEEP` (sleeps stay on), `*_EMAIL`, `*_STORE_URL`, `*_R_PARSER`, `*_R_SERIALIZE_VERSION` (which raised an error before) and `METACHECK_LLM_MODEL`/`METACHECK_LLM_MAX_CALLS` (the default is used). The `PYTACHECK_*` names are deprecated but stay until an end date is published in advance, except `PYTACHECK_LLM_CACHE_DIR`, which is the only way to give this package an LLM cache of its own and is not deprecated. The full list and order: docs/ENVIRONMENT.md.
- **Folders:** unchanged. Settings, the saved bibr key, trusted folders, installed packs, store indexes, refreshed databases, caches and the log stay in the `pytacheck` folders (for example `~/.config/pytacheck` and `~/.local/share/pytacheck` on Linux), which this version and 0.4.0a1 both use. They are separate from R metacheck's folders. `METACHECK_CONFIG`, `METACHECK_DATA_DIR`, `METACHECK_CACHE_DIR` and `METACHECK_LOG` now override them, ahead of the `PYTACHECK_*` names, which work as before.
- **Project file:** `metacheck.json` is read as the project file; an existing `pytacheck.json` still works and is edited in place. If a folder has both, `metacheck.json` is used. A `metacheck.json` that is not a settings file (for example saved `--json` results) is passed over with a warning, and an empty one (as a shell redirect creates it) is passed over silently. The same safety rules apply to both: a project file cannot add stores, and the local code it names runs only once you trust it. Older versions do not read `metacheck.json`.
- **Run records** are now `metacheck.run/2`, with the keys `version` (this package's version) and `r_reference` (the R commit it is compared against) in place of `pytacheck` and `metacheck`. Records written by earlier versions still open and replay, and a record written again carries the new schema. Older versions cannot read the new records. Code that checks `schema == RUN_SCHEMA` should use `schema in RUN_SCHEMAS`, which also holds the old id. In Python, `RunRecord.version` and `RunRecord.r_reference` are the new fields; `.pytacheck` and `.metacheck` still read them, but a `RunRecord` can no longer be built with the keywords `pytacheck=` or `metacheck=`.
- **Saved module tables and repo-info cache entries** are written under `metacheck.*` format ids and still read under the old ones. Older versions treat the new files as not saved: they compute those papers again, fetch those repository listings again, and their `collect_module_tables()` leaves those papers out. (This replaces the note above that these files move both ways between this version and 0.4.0a1.)
- **Options:** `metacheck.careless`, `metacheck.r_serialize_version` and `metacheck.llm.workers`; the `pytacheck.*` spellings are the same options.
- **Logging:** handlers on the `metacheck` logger now receive the package's records; the records are still named `pytacheck` and `pytacheck.api`, so existing logging setups keep working.
- **Kept:** the `pytacheck` folder names; installed packs keep their `.pytacheck-install.json` record, and pack modules keep their internal `pytacheck_packs` names, so packs installed by either version stay valid in the other.

### Added: a local concept classifier for data_check

- `data_check` fills the column concepts its rules leave blank with a local,
  multilingual classifier (XLM-RoBERTa-large fine-tuned on 108k LLM-labelled
  columns, ONNX with 8-bit weights, ~840 MB, downloaded once from the Hugging
  Face Hub), instead of leaving them to the LLM tier (D33). It runs offline in
  ~0.1 s per column on eight CPU threads and ~2 GB of memory; held out, it scores
  F1 0.795 on ResearchBox and 0.736-0.761 on OSF/GitHub/Zenodo repositories,
  against 0.784 / 0.740 for Muse Spark 1.3 on metacheck's prompt. Install it with
  `pip install "metacheck[concepts]"` (also in `[all]`); without it `data_check` behaves as metacheck.
- `concepts=` (option `metacheck.concepts`, `METACHECK_CONCEPTS`) picks the tier:
  `"classifier"` (default), `"cascade"` (the columns the classifier is least
  sure of go to the LLM under `llm_use(TRUE)`; threshold
  `metacheck.concepts.threshold` / `METACHECK_CONCEPT_THRESHOLD`, default 0.92),
  `"llm"` (metacheck's behaviour) or `"rules"`. `metacheck.concepts.model` /
  `METACHECK_CONCEPT_MODEL` loads another model (a directory or `repo@revision`), and
  `METACHECK_CONCEPT_THREADS` sets its threads. These are new, so they have only
  `METACHECK_*` names, and the options have no `pytacheck.*` spelling.

### bibr server client

- `convert_bibr(backend="bibr")` and `convert()` (with `BIBR_URL` and `BIBR_API_KEY`) use bibr serve's job API and the hosted service in front of it: submit to `/papers/jobs`, poll, fetch the result, honour `Retry-After` on a 429 (bounded), read a 409 on the result as not ready, explain 401/403/413/415, and never send the token over plain http except to localhost or across a redirect. `"selfhosted"` now sends the token and waits out a 429; the readiness check accepts an anonymous bibr serve (docs/BIBR.md section 3, docs/UPSTREAM_ISSUES.md D59).

### Faster pattern scans: required literals

- `metacheck._r.regex.required_literals(pattern, perl, icase)` reads a TRE or PCRE pattern and returns the words every match must contain (in casefolded text); `detect_many(patterns, text)` folds the text once, skips the patterns whose words are not in it, compiles only the others, and gives the same truth values as `grepl()` pattern by pattern. A pattern the reader does not fully understand has no required words and always runs, so results do not change. The dictionary scans of the codebook modules (791 scale and 833 task patterns per paper) use it: on a 94,000-character text about a third faster once the patterns are compiled. `METACHECK_LITERALS=off` (or `PYTACHECK_LITERALS=off`) turns the new filter off, to rule it out when a match seems to be missing. `grepl()`'s own filter is unchanged. Tests: every match in the recorded regex calls (92,767) has its required words; a generated-pattern test (TRE and PCRE, case on and off, tricky characters such as the Kelvin sign, the long s and no-break space) finds no violation; 229 of the 273 built-in patterns get at least one required word.
- `detect_many(patterns, text, ..., literals="auto")` looks the words up in an index of the text's distinct words when it has 64 patterns or more (a few patterns still scan the text, since building the index costs about 2 ms on a 94,000-character paper); `literals="scan"` and `literals="index"` choose either way. The answers are exactly the scan's: a word of printable ASCII without a space can only sit inside one whitespace-separated word of the text, so searching the joined distinct words finds it wherever it lies in a word (`ann` in `planning`, `ab.cd`), and any other string is looked up in the text itself. On the codebook scan (scales and tasks, 1,624 patterns, a 94,000-character paper) the index makes `detect_many` about 20-27% faster than the scan (best of 15 runs 92 ms against 114 ms, median 110 ms against 150 ms; a first call in a fresh process 234 ms against 279 ms). `METACHECK_LITERALS=off` turns off both.

### Text search on an indexed paper

- `text_search()` (every `return_` mode, lists of patterns, `exclude`, `search_header`), `extract_eq()`, `extract_urls()`, `extract_p_values()`, `text_expand()` and the one-paper `paper_table()` now work on an index of the paper's sentences (`metacheck.core`), built once per paper and kept on it: each pattern is tested on each sentence at most once, however many searches ask, and a sentence whose text lacks a word the pattern needs (`required_literals`) is skipped without running the regex. The results do not change; the code before is kept in `tests/_legacy/`, and the tests compare against it (search chains generated at random, every return mode, paper lists, tables and strings, and every built-in pattern on the accuracy papers against the regex itself).
- A paper read from Grobid XML or JSON keeps its tables as JSON records, and its index is reused for as long as it does. Once a table is a DataFrame, it may have been edited in place, so the index is built again for each search, except inside `run_modules()` and `report_module_run()`, which build it once per paper per run. `run_session()` is unchanged: it keeps module results, not indexes. `read()` builds the index while it reads the XML and finds the paper's equations with it. `paper_table()` of one paper no longer turns the paper's JSON records into a DataFrame.
- **Checking that modules do not edit papers:** with `METACHECK_CHECK_MUTATION=1` (set in CI), `run_modules()` and `report()` raise `StaleDocumentError` before the next module when a module edited a paper's text or section table in place, naming the module; without it nothing changes. Modules must copy a paper before changing it (docs/MODULES.md).
- The funding module takes the words a pattern needs from `required_literals()` instead of its own pattern reader, and `ethics_check` no longer filters sentences with its own list of words first: its 63 patterns are filtered by their own literals, and its two searches share one index of the paper. `text_search()` accepts such an index as its first argument. Results are unchanged. The hand-kept word filters of the `*_links()` functions of the archives stay, since a scan for each of their many words over a whole paper list was slower than they are.

### Changed: papers that share an ID, and a paragraph repeated word for word

- **Changed: papers with the same ID in one list are checked as separate papers.** metacheck leaves a repeated `paper_id` to each function, with different results on the same list: some modules stop, some pool the papers' sentences or references into one, and the summary repeats rows. Now the first paper keeps its ID, a later one is renamed `ID~2`, `ID~3`, ... (a copy; your papers keep their IDs), and one warning (`PytacheckWarning`) names them. Every module, `paper_table()`, `text_search()`, `module_run()` and `report()` then see distinct papers: a module gives the same numbers as running the papers one by one, and `report()` of such a list writes one file per paper. On the 21 accuracy papers read as one list (three IDs are shared by six papers), for example: `ethics_check` says "6 of 21 papers" where it said "6 of 18", `stat_p_exact` finds 469 p-values where it found 477, `stat_effect_size` 428 rows where it found 446, and `ref_consistency` returns a table where it stopped. A single paper, and a list with distinct IDs, give the same results as before. Register entry: U208 in `docs/UPSTREAM_ISSUES.md`.
- **Changed: a paragraph repeated word for word counts once.** The p-value search (`extract_p_values()`, so `all_p_values`, `stat_p_exact` and `stat_p_nonsig`) counted a sentence that appears twice in a paper, with every cell equal, twice; every other search already returned it once, as metacheck's `unique()` does. Now it counts once. Only an exact repeat counts: a different text id or paragraph, different whitespace, punctuation or case make a different row, and a match repeated inside one sentence still counts each time. A table or strings given to `text_search()` are searched as they are. None of the 21 accuracy papers repeats a sentence, so their results do not change. `stat_p_exact` and `stat_p_nonsig` are validated checks: this change and the one above wait for the maintainer's OK on the pull request (D60 and U208 in `docs/UPSTREAM_ISSUES.md`).
- `validate()` makes one test paper for each distinct ID of its ground truth (metacheck made identical papers for a repeated ID).

### The app

- The page has a header with the version and links to ScienceVerse and the Metacheck, Pytacheck and bibr repositories on GitHub, repeated under the credit line. The online and data options sit above the buttons they apply to, the bibr key field is hidden where the server supplies the key (that key wins over a typed one), and result cells are coloured by their traffic light (the word stays, so colour is never the only signal).
- The page starts on the bibr reader where the server supplies the bibr key (`SCIVRS_API_KEY`), as a hosted server does, and on GROBID otherwise, since GROBID needs no key.
- The bibr option talks to bibr serve and the hosted bibr service in front of it: it sends a PDF to `/papers/jobs`. Before, it sent every PDF to the Scienceverse platform's `/jobs`, which those services answer with 404, so the page said the bibr service could not be found. `PYTACHECK_BIBR_BACKEND=scivrs` says that the address in `PYTACHECK_BIBR_URL` is the platform. For an address from metacheck's public server list, the entry's `protocol` decides; without one, an entry whose `api_key` is `SCIVRS_API_KEY` is the platform, and any other entry is bibr serve. A hosted server does not start with a `PYTACHECK_BIBR_BACKEND` other than `bibr` or `scivrs`, or with a `PYTACHECK_BIBR_URL` that cannot work, such as plain http to another machine for bibr (deploy/space/DEPLOY.md).

### Fixed: GitHub and GitLab links of 12.x papers

- `github_links()` and `gitlab_links()`, and so `repo_check`, find the GitHub and GitLab links of papers in the 12.x format: bibr 12.x JSON, and Grobid TEI, which is read as 12.x by default. They searched the url table's first column, which in a 12.x paper is the number `url_id`, so no such repository was found; they now search `href`, as the other repository finders do. metacheck has the same bug (docs/UPSTREAM_ISSUES.md U196). On 450 Psychological Science papers read from Grobid TEI, 9 papers now give 9 GitHub and 1 GitLab repositories, against none before. More repositories found means more calls to api.github.com, which allows 60 an hour without a token.

### Fixed: open_practices on papers from older bibr exports

- `open_practices` stopped with "cannot use 'tuple' as a dict key" on papers read from an older (pre-12) bibr JSON export, whose text table has a list column (`_bbox_2d`): 36 of the first 40 papers of a bibr validation set. The list is now compared by its elements, as dplyr does when it joins on a list column. Results on papers without a list column, and on 12.x papers, do not change.
### Fixed: p-values and statistics that were not read

These change the results of validated checks (`all_p_values`, `stat_p_exact`, `stat_p_nonsig`, `stat_effect_size`); metacheck has the same bugs (docs/UPSTREAM_ISSUES.md U204, U205).

- `extract_p_values()` reads p written as "ps", "p's" or "p-values": "ps < .05", the usual way to report several p-values at once, was not a p-value. In 450 Psychological Science papers read from Grobid TEI it occurs 216 times in 70 papers. `stat_p_exact` counts "ps < .05" as an imprecise p-value, so it turns red on 3 of the 21 papers of the realistic corpus.
- Scientific notation may use "×", leave out "^" and use the Unicode minus: "p = 1.8 × 10 -6" was read as p = 1.8 and is now 1.8e-06.
- `extract_eq()` and `extract_p_values()` read the Unicode minus sign (U+2212), which text from PDFs often has (bibr keeps it, Grobid writes "-"): "t(28) = −2.15" and "d = −0.80" were not found, so `stat_effect_size` saw no t-test in such a sentence. `rhs` and `p_value` now have "-"; the matched `text` is kept as written.

### Fixed: e-mail addresses are not URLs

- `all_urls` and `extract_urls()` no longer list the parts of an e-mail address as URLs: for `k.aristovich@ucl.ac.uk` metacheck lists `k.aristovich` and `ucl.ac.uk`, and `gmail.com` for every address at gmail.com. A URL that has an `@` after its host (`twitter.com/@user`) is still listed. On 120 papers read from bibr 12.x, 274 of 575 rows were such fragments (214 of 835 in 86 older bibr papers, 12 of 2,584 in 450 Grobid TEI papers); a paper whose only matches were e-mail addresses had the traffic light `info` and now has `na` (22 of the 120). This changes the result of a validated module; metacheck has the same bug (docs/UPSTREAM_ISSUES.md U206).

### Fixed: ref_consistency on papers from older bibr exports

- `ref_consistency` counts the citations of an older bibr JSON export (bibr 0.3.0 and the v10 format), which marks them `bib` instead of Grobid's `bibr`. Before, such a paper had no citations: every reference was reported as not cited and the light was red. On 120 platform papers 4,973 of 4,973 references were reported, now 922, and 20 papers are green instead of none (86 older bibr papers: 3,700 to 375, 11 green). A 12.x export and Grobid TEI are unchanged. What the module still reports is mostly bibr's own noise (citations it did not link, author-year styles). metacheck has the same bug (docs/UPSTREAM_ISSUES.md U207).

### Changed: five copies of R library code are replaced by standard tools

The maintainer decided (2026-10-04) to stop maintaining hand-written copies of R libraries. These are the small ones; no module result changes.

- **SPSS fitted lines:** the text of a fit in a `.spv` chart is read with Python's `ast` module and drawn only when it is arithmetic in `x` (numbers, `x`, `+ - * /`, `^`, `exp()`, `log()`, `sqrt()`); nothing is run with `eval`. The 950-line copy of R's expression parser and evaluator is gone. A fit that is not arithmetic in `x` (`TRUE`, `a * x`, `if (x > 0) 1 else 2`, `x %% 2`) used to be listed in the chart's legend, and drawn when R could evaluate it; it is now left out (D63). SPSS writes plain arithmetic: the fits and drawn lines of every `.spv` fixture that stands for a real file are the same as before.
- **Progress bars:** `pb()` draws with `rich.progress` instead of a copy of R's `progress` package. `tick()`, `update()`, `message()` and `terminate()` work as before and the bar is still drawn only on a terminal with `verbose()` on. The layout words of the format (`:bar`, `:eta`, `:elapsedfull`, ...) are not read: a bar with a known total shows a bar, the count and the elapsed time, and one without a total a spinner. Bars open at the same time share one display; ticking a finished bar does nothing.
- **bibr 12.0 files:** `paper_write(schema_version = "12.0")` and `grobid_to_bibr(schema_version = "12.0")` write the file with `orjson` instead of a copy of jsonlite's pretty printer. The text is two-space indented JSON with one array value per line, a double keeps its decimal point or exponent (`100000.0`, `1e-5`), and `</` is not escaped (jsonlite: inline arrays, `100000`, `1e-05`, `<\/`). Every value reads back equal; the one difference is that a double with a whole value (in the paper's `extraction` block: page width and height, timings, diagnostic scores) reads back as a float (`1.0`) where it read back as an integer (`1`). No table column changes type. An integer wider than 64 bits is an error (D64).
- **Corpus files:** `papers_load()` reads `.rds` files with the unserializer of the data checks instead of its own copy. The 8 corpus fixtures read identically, and native-binary and ASCII streams now read too.
- **causal_relations():** the requests send the package's shared `User-Agent` (as every other client does, with the contact e-mail when one is set) instead of `causal_relations/0.1 (R curl/jsonlite)`.

### Changed: code checks read JSON and the parser tables with standard tools

- Jupyter notebooks and `renv.lock` files are read with `metacheck._json.loads`, the one JSON parser, instead of a reader that copied jsonlite's yajl parser. Results are the same on valid JSON, which every real notebook and lock file is. The text yajl accepts but no JSON writer produces is no longer read: `/* */` and `//` comments, vertical-tab and form-feed white space (such a notebook has no cells, as with any other invalid JSON), a `\u0000` escape (the NUL stays in the string) and a lone surrogate escape (it becomes U+FFFD, not `?`); a repeated key keeps its last value, not the first. Of the 39 notebooks and lock files in the repository, 35 give identical results; the 4 that differ were written to hold these quirks. The 13 parity cases of the quirks (`codecheck_review`, tier 2) are marked `c_quirk` and locked.
- The tables of R's parser (the 2,250-line `_rparse_tables.py`) are one compressed file, `_rparse_tables.json.gz`, loaded when the parser first runs; `scripts/gen_rparse_tables.py` rebuilds it from R's `gram.c`. The tables are identical, so `code_parse_r()` messages are unchanged.

### Changed: the data checks use libraries where they used reproductions of R's

- **RTF codebooks are read with `striprtf`** (U215; the `data` extra). Before, four regular expressions stripped the control words, so an RTF codebook reached the LLM as one line that began with the font table's text, with no paragraph breaks and without the characters written as `\'e9`, `\u233` or `\{`. Now paragraphs and tabs stay, the font table and other destination groups are skipped, and the escapes are decoded. Text that is not valid UTF-8 is still an error, as in R. Without the package the codebook is read as raw lines, as any file whose text cannot be extracted is. Only `parse_codebook()` of `.rtf` files changes; no data_check, codebook_check or psychds_check result on the parity cases or fixtures differs.
- **`python-calamine` is no longer a core dependency.** Nothing imported it (the spreadsheet readers use their own `.xlsx` walker and xlrd). `uv.lock` and `install/constraints-app.txt` are regenerated.
- The manifest writer of `manifest_merge()` and the value-label and missing-code writers use `json.dumps`, and the manifest is read with `json.loads` (a UTF-8 byte-order mark in an existing manifest is skipped instead of discarding the manifest). The bytes written are the same as before. The one-line vector writer (`RVector`), which only a test used, is gone.
- `median()` in the data check helpers is `statistics.median`.

### Documentation

- docs/CODEMAP.md maps every metacheck check, exported R function and R package dependency to its Python location, with the parity areas, status labels and register entries (docs/UPSTREAM_ISSUES.md) that apply. `scripts/codemap.py` generates its tables, and `scripts/codemap.py --check` (run by the test suite) fails when they are out of date.

## 0.4.0a1 (first release on PyPI)

First release on PyPI, as `metacheck` (`pip install "metacheck>=0.4.0a1"`). It is a
pre-release. The import name is still `pytacheck` and so is one of the
commands; `metacheck` is the same command, and `python -m pytacheck` works.
Compared against the R package at commit `b239264` (metacheck 0.3.1 at `85c8c87`
plus scienceverse/metacheck#423, which the port targets ahead of its merge).

- The app and the installer: `metacheck-app` and `metacheck[app]`; a one-line
  installer for people who do not use Python (docs/TRY.md).
- Packs that require `pytacheck` find the installed `metacheck`.
- Upgrading: if you installed `pytacheck` from GitHub, run `pip uninstall pytacheck`
  before installing `metacheck` (both install the same files). Pack authors: a
  workflow that installs `pytacheck @ git+...` must install `metacheck @ git+...`
  (or `metacheck>=0.4.0a1` from PyPI) instead.
- `pyyaml` is now a core dependency (codecheck reads YAML).
- NOTICE and CITATION.cff credit the R package and its authors.

Complete rebuild as a parity-tested Python port of metacheck `dev`
(`85c8c87`, metacheck 0.3.1) plus scienceverse/metacheck#423 (`b239264`,
bibr export schema 12.0), which pytacheck targets ahead of its merge.

- R-faithful regular expressions (TRE leftmost-longest and PCRE semantics),
  number formatting, collation and dplyr idioms (`pytacheck._r`).
- bibr-schema `Paper`/`PaperList` with lazily materialised tables; reading
  bibr JSON directly or in-process from bibr (`metacheck[bibr]`).
- Module system compatible with metacheck's (`module_run`, chaining,
  `get_prev_outputs`, `module_list`), plugin modules via entry points.
- Parity harness running metacheck in R; goldens regenerated in CI.
- Shared HTTP layer with httr2's retry/rate-limit behaviour; replay of
  metacheck's recorded API fixtures in tests.
- CLI (`pytacheck`), Docker images (with and without bibr), and a scheduled
  upstream-sync workflow that ports new metacheck commits automatically.

### App

- `metacheck-app` (also `pytacheck app`, extra `metacheck[app]`): a local Gradio page
  that checks a PDF, GROBID XML or bibr JSON file and shows the results table and the
  report. It listens on 127.0.0.1 only, behind a per-launch token, and a second start
  reuses the running app. `--self-test` checks the demo paper without a server.
  A browser sends its cookie for 127.0.0.1 to every local port, so another program
  that you visit in the same browser can see the token. The app therefore refuses
  requests that other local pages start, reads only files uploaded through the page,
  and shows the report in a sandboxed frame that cannot load anything.

### Parity harness

- Accuracy contract (docs/PORTING.md section 1): pytacheck is checked against
  metacheck on every change and must be at least as accurate on realistic
  inputs; metacheck's bugs are fixed, not reproduced; R's error texts and C
  library quirks are not emulated.
- Tiers: cases on realistic inputs (`parity/corpus.toml`) are tier 1 and must
  agree with R apart from documented bug fixes; synthetic edge cases are tier
  2. `python -m parity check --tier`, pytest marks `tier1`/`tier2`.
- Divergence marks are validated against `docs/UPSTREAM_ISSUES.md` (which now
  has a status column) and the Python output of every marked case is pinned
  in `parity/lock/<area>.json`: a changed value (`py_changed`), a changed R
  golden (`r_changed`) or an upstream fix (`xpass`) is reported.
- Errors: when R fails, only Python failing too is checked; R's messages are
  never compared (`$catch` constructor, `presence` compare option).
- `--jobs N` (full check in about 3 minutes on 4 CPUs instead of 10),
  per-run reports, a network guard inside cases, case loading 0.9 s (8.3 s).
- Shared helpers `pytacheck._json`, `pytacheck._values` and
  `pytacheck.http.resp_json`; `python-calamine` joins the core dependencies
  and `chardet` is the optional `charset` extra.
- A `known_divergence` can carry `r_text` substitutions applied to R's golden
  before the comparison, so a case whose only difference is text pytacheck
  corrects (typos, plurals, a full stop) is still compared with R for
  everything else; 160 cases use it (`parity/divergences/prose.yaml` and
  inline marks). A substitution that no longer matters fails as stale.
- Parity keeps the Python side's caches in a throwaway `PYTACHECK_CACHE_DIR`;
  parity and pytest fail when a run leaves a new file in the repository root.
- Network-dependent causal_claims cases are replaced by offline variants; the
  2-second `reproducibility_check.exec_timeout` case by `exec_timeout_10s`.
- `python -m parity accuracy [--generate] [--gate]`: every offline paper
  module on 21 real papers and every repository module on 10 repositories
  (439 outputs), scored against R field by field (traffic light, summary
  table, table rows, summary text and report, numbers inside prose) with a
  whitespace/wording/values level per difference. Every difference must be
  explained by an entry in `parity/accuracy/expected.yaml` that cites a
  U- or D-entry; unexplained or stale entries fail the gate. Today: traffic
  lights agree on 421 of 434 outputs, 188 differences, all explained.
- The reference R reads each paper once per session (`run_cases.R --out`);
  `careless` is installed in a separate library that only the accuracy run
  uses, so parity goldens do not change.
- CI runs unit tests plus tier 1 on every Python version, the whole harness
  and the accuracy gate once, and tier 1 with pyarrow. The upstream sync runs
  the accuracy report before and after porting and opens a draft PR labelled
  `needs-human-review` when tier-1 marks, a tier-1 case's tier,
  `parity/corpus.toml`, `expected.yaml` or D-entries change.

### Changed: regular expressions

- R's regex dialects (TRE for `grepl`/`gsub`, PCRE with `perl = TRUE`) are
  translated onto the `regex` module instead of being emulated: the
  hand-written TRE matcher, the PCRE translator and the glibc character
  tables are gone (`_r` went from 4,971 to 1,100 lines). A replay of 32,902
  recorded realistic calls gives the same results as before; compiling the
  2,591 realistic patterns takes 1.7 s instead of 8.4 s, and 13 modules on a
  paper run in 1.2 s instead of 2.7 s.
- Case-insensitive matching uses Unicode case folding, so `İ`, `ı`, `ſ` and
  the Kelvin sign match like their ASCII letters (D29): for example
  'CONFLİCT OF İNTEREST' is now found. glibc-only class members (NBSP in
  `[[:punct:]]`, U+2028 in `[[:cntrl:]]`) are not reproduced.
- Fixed: the literal prefilter in front of `grepl` could drop true matches of
  dotted or dotless i.

### Performance

The Python side of the accuracy run (439 outputs) takes 16.9 s instead of
34.7 s, its modules 13.6 s instead of 30.6 s (the minimum of 5 interleaved
runs each), with every output byte-identical (docs/design/PERF_REPORT.md).

- `text_search()` builds one table per call (strings, case-folded strings,
  row positions) and matches every pattern of a list against it, building a
  data frame for the result rows only; it used to run a full search per
  pattern. One paper's sentences get their section headers by a lookup
  instead of a merge. ethics_check and open_practices run about 6x
  faster, funding_check_oi 7.7x.
- `paper_table()` of one paper returns the paper's own table as a
  copy-on-write view, and `paper_id()` counts `info` rows instead of building
  the table.
- codebook_check folds a paper's text once for its dictionary scans and
  compiles a dictionary pattern only when one of its literals is in the text;
  the dictionaries' acronym indexes are built once.
- RetractionWatch is cleaned and indexed by DOI once per database file, not
  on every call.
- `bind_rows()` skips its column alignment when every part already has the
  output's columns and types; `casefold()` no longer uses `str.translate`
  (about 5x faster on non-ASCII text).
- data_check builds its column statistics as rows, one frame per file;
  repo_check skips the 13 platform listings when a paper has no repository
  links; bibr 12 column typing skips R's coercion for plain values.
- `grepl()`, `text_search()` and the codebook scans share one matcher with
  the literal prefilter (`pytacheck._r.regex.detector()`), replacing three
  copies of it; the hand-written prefilters of open_practices and of the
  live-data search are gone.
- Fixed: inside `run_session()` (the CLI and the API), a paper building one
  of its tables from its JSON records changed its memo key, so a later run of
  the same module on it (a nested repo_check, say) was computed again.
- The accuracy harness runs every module of an input on one shared paper,
  as `report()` does, instead of a copy per output, and flags a module that
  changes it: through the Paper API (per output), or anywhere in its content,
  a list inside a cell or a nested `extra` entry included (at the end).

### Fixed: metacheck bugs pytacheck no longer reproduces

See `docs/UPSTREAM_ISSUES.md`; every affected parity case is a documented
`known_divergence`.

- Reading papers (U16-U18, U21, U22, U24-U28, U158): Grobid TEI conversion
  keeps the space before numbers (`Hamilton 1964`, `p = .27`) and joins
  reference DOIs split by line breaks; tables without rows, references
  without text, one-ended page ranges, nested and back-matter divs, the paper
  DOI (header only) and figure/table rows are handled correctly; URL hrefs are
  printed once, where their link is, without dropping link words; Grobid
  `<s>` tags are unwrapped. bibr 12.x keys match exactly, array values in
  scalar fields are read row by row, `df` arrays keep both degrees of
  freedom, doubles keep full precision and date-times four-digit years.
  `extract_urls()` no longer takes "et al.Word" for a host name.
- Archives (U31-U54, U69-U76, U152, U155, U156): Dataverse hosts are matched
  per URL and Figshare DOIs are no longer Dataverse links; files left out by
  the size caps stay in the `*_file_download()` tables; zero-byte files,
  string licences, NA URLs and CP437 zip names no longer abort a call; Dryad
  file listings follow their pages; DataONE, 4TU, OSF and GitHub id and host
  detection fixed (`osf.io/prereg` is not an OSF id); exact CRCs, whole-member
  inflation and real decompressed sizes in the repository download code.
- data_check, codebook_check, psychds_check and the data-file helpers (U55-U64,
  U78, U91-U93, U98-U100, U112, U113, U154): blank column-name collisions are
  reported; outliers with infinite quartiles and fractional scale ranges no
  longer fail; 1e5 is no longer a "typo of 5"; `V1-V10` codebook ranges are
  expanded; `.rds`/`.RData` keep column labels; manifests keep nulls and full
  precision; Latin-1 files are read; data_check returns a full result when
  nothing is readable and counts extracted files correctly; codebook_check
  de-duplicates definitions per paper and matches acronyms literally;
  psychds_check keeps valid Psych-DS names and root files in place, gives each
  paper of a list its own summary row and accepts `paper = NULL`.
- code_check, repo_check, reg_check, the reproducibility checks and the
  statistical-output readers (U66-U68, U78, U86-U89, U120-U123, U132-U148,
  U153): `.qmd`/`.ipynb` languages are read from the local copy; empty code
  files are analysed; files are de-duplicated per file, not per name; local
  archives count as archives; `code_check(paper = NULL)` runs on a local
  folder; SPSS template cells, SMCL hex characters and HTML `<meta charset>`
  are honoured; `match_reported_output()` keeps scientific-notation precision.
- Text modules (U23, U30, U82-U85, U95, U97, U101-U111, U114-U119,
  U124-U127): paper lists are summarised per paper (open_practices,
  causal_claims, ethics_check, the ref_* modules); failed lookups and odd
  inputs no longer stop modules (ref_pubpeer, coi_check, funding_check,
  prereg_check, stat_effect_size); false positives and negatives removed
  (lowercase r as R code, acknowledgment sections, randomisation spelling and
  negation, star notes in p-value checks, beta as eta-squared, "partial"
  applied to every value of a sentence); ref_miscitation no longer quotes
  "NA" for references without an in-text citation; typos and plurals in
  module text are fixed.
- Empty inputs (U79): every module now runs on an empty paper list and on
  `paper()`, giving its empty or "na" result instead of metacheck's errors
  (ethics_check, power, prereg_check, reg_check, repo_check and the modules
  that run it, the ref_* modules); `ref_table()` and the `*_links()` functions
  return typed empty tables.
- ref_retraction matches RetractionWatch DOIs whatever their case (U157):
  13,123 of 61,376 RetractionWatch DOIs have capitals, e.g. the retracted
  Wakefield et al. (1998) Lancet paper, which a lower-case citation now flags.
  ref_replication (FLoRA) and ref_miscitation ignore DOI case too.
- marginal cites "Olsson-Collentine A, van Assen MALM, Hartgerink CHJ (2019)"
  instead of metacheck's mangled author string (U3); reg_check's light is
  "fail" instead of "error" when every RegCheck comparison fails (U30).
- repo_check reports an unfound DSpace or PsychArchives item as a failed
  repository (U43); code_check and data_check use the singular for a count of
  one ("In 1 code file", "1 distinct respondent was flagged") (U82).
- Core (U2, U4-U10, U12-U15, U19, U20, U77, U79, U80, U128-U131, U149-U151):
  the API's `/paper/search` `section` filter works; `stats()` keeps checkable
  results next to unparseable ones, rejects invalid arguments and reads the Q
  subtype correctly; `extract_eq()`/`extract_tests()` treat each paper of a
  list separately; DOI, Crossref, OpenAlex and PubPeer lookups return one row
  per input and DataCite titles are read correctly; RetractionWatch rows
  without a DOI no longer match every reference; `llm()` keeps the answers of
  sanitised and partly failing texts; `text_search(return = "section")` keeps
  section headers; reports keep the headings, callouts and authors metacheck
  dropped.
