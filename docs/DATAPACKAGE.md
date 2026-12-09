# Data package checks

A **data package** is the folder of data, code and documentation that a researcher
archives or shares with a paper. The data package checks look at that folder as a
whole before it is archived: are there junk or temporary files, are the files in
formats and with names that last, is the folder tree understandable, is there a
README, are the data columns documented. They are meant for the person who
receives packages (a data steward, a repository curator) and for researchers
checking their own package before they hand it in. Nothing needs a paper.

The checks are modules of the `datapackage` pack, which every installation has.
They are pytacheck's own: metacheck has no counterpart.

## Run it

```bash
metacheck package my_data_folder                   # a folder
metacheck package my_data.zip                      # a zip, or .tar .tar.gz .tgz .tar.bz2 .tar.xz
metacheck package https://github.com/owner/repo    # a public repository, downloaded first
metacheck package my_data.zip -o package.html      # write a report instead of printing
metacheck package my_data.zip -f md                # ... as Markdown, to my_data_report.md
metacheck package my_data.zip -o p.html -t simple   # a static report with no script, to send by email
metacheck package my_data_folder --json            # the results as JSON
metacheck package my_data_folder --record run.json # also write a run record
metacheck package my_data_folder -m package_readme --files-dir drafts   # draft a README into drafts/
```

(`pytacheck package ...` is the same command.) Without `-o` the results are printed,
one line per check, followed by the checklist (see below). With `-o FILE`, or with
`-f html|qmd|md` alone (the file is then `<name>_report.<format>` in the current
folder), the report is written and the results are printed too. A report written
inside the package's own folder is not counted among its files. `-t`/`--report-type`
picks the kind of report: `full` (the default), `simple` (the same as a static page
with no script, which mail clients and scanners accept), `brief` (only the checks
that need attention, as a to-do list) or `simple_brief`.

The exit status is 0 when every check ran, 1 when a check failed to run (the others
still run, and the failure is shown next to it), and 2 when the path cannot be
opened: it does not exist, it is a file that is not a supported archive, an
archive is unreadable or too big (more than 20 GB extracted, or 200,000 files), or a
link cannot be downloaded (see [Repository links](#repository-links)). It is
also 2 when `--files-dir` or `--force` is refused (see
[Files a check hands back](#files-a-check-hands-back)).

Choose the checks like for papers, with `-m`, `--preset` and `-a` (see
[MODULES.md](MODULES.md#choosing-modules-at-run-time)):

```bash
metacheck package my_data_folder -m package_files -m package_docs -m package_pii
metacheck package my_data_folder --preset myoffice::archive
metacheck package my_data_folder -a data_check.concepts=rules   # an argument for one module
metacheck package my_data_folder -a concepts=rules              # ... for every module that takes it
```

With no `-m` and no `--preset`, the preset `datapackage::default` runs, whatever
preset you have configured for papers. It runs, in this order, the four checks
below that give a verdict (`package_files`, `package_structure`, `package_docs` and
`package_pii`; `package_readme` makes a file, so it is not in the preset and is
selected by name) and then two of metacheck's modules that read the data files themselves:
`metacheck::data_check` (classifies the files and describes every column of the
data files, with a data-quality screen) and `metacheck::codebook_check` (whether
each column is documented in a codebook or README).

In Python:

```python
from metacheck.datapackage import check_package, report_package

chain = check_package("my_data.zip")                  # a list of module outputs
for out in chain:
    print(out.title, out.traffic_light, out.summary_text)
chain[0].table                                        # a module's own table
chain.run_record.package                              # {"name": ..., "source": ..., "archive": True}

check_package("my_data_folder", modules=["package_files"])
check_package("my_data_folder", args={"data_check": {"concepts": "rules"}})
check_package("my_data_folder", preset="myoffice::archive", record="run.json")

report_package("my_data.zip", "package.html")         # html, qmd or md; the title is the package's name

chain = check_package("my_data_folder", modules=["package_readme"])
chain.files                                           # {"README.md": "# ...", ...}: files that checks hand back
```

`check_package(path, *, preset=None, modules=None, args=None, record=None)` returns
the outputs in run order (a `ModuleChain`). `report_package(path, output_file=None,
output_format="html", *, preset=None, modules=None, args=None, report_type=None)`
(`report_type` as for `-t`) returns the report's
module outputs, with the file's path in `save_path`. Both results have `.files`, the
files that checks handed back (see [Files a check hands back](#files-a-check-hands-back)). Both raise
`metacheck.datapackage.PackageError` for a path that cannot be opened.
`modules` beats `preset`, which beats the default; `args` maps a module's name to
extra arguments for it, as in `report()`. Both also take `max_bytes` and `max_files`,
which lower the limits on an extracted archive (20 GB and 200,000 files otherwise);
a folder has none.

## Size limits

Every limit on a package is a default that an environment variable can change. The
command line and the library read the variables each time a package is opened, and the app
reads them when it starts, so a process started with one set has it for the local app, the
command line and the library alike. The hosted app has stricter defaults, and an operator
raises them with the same variables.

| Variable | Limit | Local default | Hosted default |
|---|---|---|---|
| `METACHECK_PACKAGE_MAX_DOWNLOAD` | bytes of a link's download | 5 GB | 50 MB |
| `METACHECK_PACKAGE_DOWNLOAD_SECONDS` | seconds a download may take | 900 | 300 |
| `METACHECK_PACKAGE_MAX_UNPACKED` | bytes an archive may unpack to | 5 GB | 1 GB |
| `METACHECK_PACKAGE_MAX_FILES` | files and folders an archive may hold | 100,000 | 20,000 |
| `METACHECK_PACKAGE_MAX_RATIO` | times its own size an archive may expand to (past 256 MB) | 250 | 100 |
| `METACHECK_PACKAGE_MAX_DEPTH` | folders deep | 40 | 20 |

Sizes take a unit (`512MB`, `20 GiB`, powers of 1024). A value that is not a positive
number is ignored with a warning, and the default stays. Each variable is described in
[`ENVIRONMENT.md`](ENVIRONMENT.md). A zip bomb is still refused when a limit is raised: the
ratio and the unpacked size are checked while the archive is read, whatever they are set to.

## Repository links

Instead of a folder or an archive, give the link of a public repository. It is
downloaded to a temporary folder, unpacked under the same limits as an archive, checked,
and removed when the run ends. The links that are understood:

| Repository | Link | Downloaded |
|---|---|---|
| GitHub | `https://github.com/owner/repo`, with `/tree/<branch or tag>`, `/releases/tag/<tag>` or `/commit/<sha>` for another version | the repository's zip at that version |
| GitLab | `https://gitlab.com/group/project` (subgroups too), with `/-/tree/<ref>` for another version | the project's `archive.zip` |
| OSF | `https://osf.io/abcde/` (the project's id), or a file's own link `https://osf.io/download/<id>/` | the project's osfstorage files, as a zip; the file as it is |
| Zenodo | `https://zenodo.org/records/<id>`, `/record/<id>`, or its DOI (`10.5281/zenodo.<id>`, as a link or on its own) | the record's files, as a zip |

A direct link to an archive (`.zip`, `.tar.gz` and so on) on one of these hosts is
downloaded as it is. Pages that are not a repository (an issue, a file view, a search,
a community or a preprint page) are refused with a message that says so. Dryad,
Dataverse, Figshare and 4TU are not understood yet.

What a download may do is limited, whatever the link says:

* Only these hosts are asked, over https on the default port. Every redirect hop is checked
  against a per-kind host allowlist (`github.com`, `api.github.com`, `codeload.github.com`,
  `*.githubusercontent.com` for GitHub; `gitlab.com` for GitLab; `osf.io` and `*.osf.io`
  for OSF, and OSF's own object storage, where a file's download link is sent on to: one host
  per storage region, under OSF's namespace (`ALLOWED_HOSTS["osf"]`); `zenodo.org` and
  `*.zenodo.org` for Zenodo); a redirect to any other host, a
  plain-http address, an IP literal, a local name (`localhost`, `*.local`, `*.internal`), or
  a name that resolves to an address of this computer, of a private network or of a cloud's
  metadata service (an IPv6 address that carries such an IPv4 address, as NAT64's
  `64:ff9b::/96`, the IPv4-translated `::ffff:0:0:0/96` and the IPv4-compatible `::/96` do,
  included) is refused with
  `PackageError(code="refused_link")`. When no HTTPS or ALL proxy is configured, each hop's name
  is looked up once and the connection goes to an address that passed the check (keeping TLS
  SNI and the `Host` header, and checking the certificate for that name), so a second lookup
  cannot send it elsewhere. When the name has
  several addresses, the next one is tried if one cannot be connected to; a lookup that fails
  or takes more than 20 seconds is tried again like a connection that fails. When an HTTPS
  proxy is configured (as urllib reads `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY`), a host it
  is not bypassed for goes through that proxy, named to the client explicitly, and the proxy
  decides where the connection goes; the host allowlist still applies.
* A download is stopped at the download limit (5 GB, or 50 MB on the hosted app) or after its
  time limit (15 minutes, 5 on the hosted app), whatever it is waiting for: name lookups,
  connecting, the waits before another try, response headers and the body all count. No wait
  is set longer than the time left, and the connections are shut down at the deadline. Behind a
  configured HTTPS proxy the deadline holds less strictly: the proxy's answer to `CONNECT`, and
  with an `https://` proxy address the whole tunnelled connection, are not shut down at the
  deadline; each read there has its own limit (60 seconds, or the time left).
  A page that is returned in place of an archive is refused, and so is an answer compressed in
  transit (the download asks for `Accept-Encoding: identity`, so what is counted is what is
  kept). Busy hosts (429 and 5xx answers) are asked again, up to three times, after the
  `Retry-After` they name (at most 30 seconds, and not past the time limit); a 403 that says
  when to try again (GitHub's secondary limit) is the host's limit (`host_limit`), not a private
  repository.
* When Zenodo's `files-archive` endpoint answers 403 (not rate-limited), the fetcher falls
  back to listing `/api/records/<id>/files` (or `/api/records/<id>`), downloading up to 50
  files through the same safe fetcher within the same byte and time limits, and assembling
  them into a `.zip` archive (`FetchedArchive.truncated_files` records when more than 50
  files were present). The files are served by `zenodo.org` itself, so the allowlist needs
  no other Zenodo host.
* Every `PackageError` raised while parsing, fetching or unpacking carries a machine-readable
  `code` (`not_found`, `private`, `too_large`, `not_archive`, `host_limit`, `unreachable`,
  `refused_link`, `unpack_limit`), and link refusal messages never embed the raw link URL.
* On your own computer a token you have set for the host is sent to the host's API
  only: `GITHUB_PAT_GITHUB_COM` (or git's credentials for GitHub), `GITLAB_PAT` and
  `OSF_PAT`. That is how a private repository you can read is checked. A shared
  server never sends a token for a link a visitor gave it.
* `--offline` refuses a link, since it has to be downloaded.

The package's name is the repository's (the name of the repository, the project, or the
archive file). A report's source line names the link, not the local temporary folder.

## In the app

`metacheck-app` has the paper page's one box, with a switch above it: **Paper** or
**Data package**. Drop a paper, an archive of a data package or type the link of a
repository, and the page tells them apart (the switch moves to match). A PDF, a GROBID XML
file or a bibr JSON file is checked as a paper. A zip or tar archive, or a link, is
checked as a data package, with the preset chosen in "Checks for the data package" on the
Data package side. A folder on your computer (typed in the box as its path) is checked as
a data package too. Give one thing at a time. "Try the demo package" checks a small
made-up study with a few problems in it.

The package page is still there, "Check a data package" (`/package`; open the app on it
with `metacheck-app --page package`). Name a folder on your computer, upload a zip (up to
1 GB; for a bigger package give the folder), or give the link of a repository, choose the
checks and press the button. The page shows one row per check, the checklist with one row per requirement
(the status cell is red for `fail`, yellow for `warn` and `manual`, green for `pass`;
the word is always shown) and the report to download. It runs on your machine only and
is not part of the hosted app (`--hosted` has no such page, because a folder is named by
a path on the machine that runs the app).

On a shared server (`--hosted`) the paper page's box takes an archive of up to 50 MB or a
repository link, and not a folder. The package is checked in the run's own process,
under the server's time limit, with lower limits than on your computer: a link downloads
at most 50 MB, an archive unpacks to 1 GB and 20,000 files, and the unpacking may grow the
archive by 100 times at most. No token of the server is used for a link. The concepts of
the data columns come from rules there (no classifier model). The upload and the download
are removed after the run, and the report is sent back as a link that holds it, so no
file of the package stays on the server.

The choice lists the presets that run a `datapackage::` check: `datapackage::default`
and every preset of an installed pack or of your config that runs one (for example one
that `extends` it), found through the pack registry. A preset for papers is not listed.
The box for the local classifier is ticked, because the classifier is the default of
`metacheck package` too: `data_check` names the concept of each data column with it,
which downloads its model (about 840 MB) the first time. Without the `concepts` extra
(the installer does not add it) the page does not fail. It names the concepts by rules
only, says so under the results and gives the command that installs the extra. Untick
the box to use rules only and download nothing. An uploaded archive is unpacked as
described below, with lower limits: 5 GB unpacked and 100,000 files.

A folder you type must be inside your home folder. The path is resolved first (`~` and
`..` are worked out and links are followed), and the folder that results is the one
tested, so a link in your home folder that leads elsewhere is refused. The page quotes
the README in its report, and another program on your computer that holds the app's
token could otherwise ask the page to read any folder you can. The refusal says where
folders may be and why. To allow other folders, set `METACHECK_APP_ROOTS` to them
(separated by `:` on Linux and macOS, `;` on Windows) before you start the app; see
[ENVIRONMENT.md](ENVIRONMENT.md). A zip that you upload can come from anywhere.

## What is checked

Each check is a module that takes the package as `local_path`. The sections below
say in a sentence what a check covers; the options of each are in the module's help.

### `package_files`

Junk and temporary files, file formats and file and folder names. Checklist items:
`junk_files` (`.DS_Store`, `~$` lock files, `__MACOSX`, `.git`, ...), `file_formats`
(files outside the list of preferred archival formats, by default based on the DANS
list; a PDF counts only as PDF/A), `file_names` (spaces, special characters, accents,
too long names or paths) and `naming_convention` (names that separate words
differently from the rest, dates not written as YYYY-MM-DD, numbers without leading
zeros). The format list, the junk rules, the limits and the severity of each rule
are options.

Options: see `metacheck modules datapackage::package_files`.

### `package_structure`

The folder tree. Checklist items: `folder_tree` (a snapshot of the tree, in the
report), `folder_depth` (no more than three levels by default), `folder_layout`
(whether the folders follow a recognised layout: data, code and documentation;
Psych-DS; or one folder per figure) and `empty_folders`. The layouts and the depth
are options.

Options: see `metacheck modules datapackage::package_structure`.

### `package_docs`

The README, and whether the package has the parts it should have. Checklist items:
`readme_present`, `readme_format` (plain text or Markdown), `readme_sections` (a
description, the authors and a contact, the files; methods, how to reproduce, the
licence and the variables if there), `readme_placeholders` (template text such as
`<provide DOI>` left in), `readme_contact` (an e-mail address), `readme_file_list`
(the README names the folders and data files), `licence`, and `components` with one
`component:<id>` row per part: README, data, code, codebook, data management plan,
ethical approval and informed consent. Whether the last two are needed depends on
whether the research involved people: give `human_participants`, or the check looks
at the paper's text if there is one, and otherwise leaves them to a person
(`manual`). The README template and the catalogue of parts are options, so a pack
can supply its institution's own.

A package usually comes without its paper, so that last question is often open. You
can let the check ask the paper's abstract, online and only when you switch it on:
see [Ethics from the paper's abstract](#ethics-from-the-papers-abstract-opt-in).

Options: see `metacheck modules datapackage::package_docs`.

### `package_pii`

Personal data **by value** in the data files. It reads the first rows of every csv,
tsv, Excel, ODS, SPSS, Stata and SAS file and looks at the values of each column.
It is separate from `metacheck::data_check`, which is a port of R and stays as it is:
that check flags e-mail addresses, IPv4 addresses, US social security numbers and
payment cards by value, and column names such as `naam` or `postcode`. This one adds
what is typical for Dutch research data. One checklist item for each kind
(`pii_bsn`, `pii_student_number`, `pii_phone`, `pii_ipv6`, `pii_postcode`,
`pii_name`), and `pii_scan` for whether the files could be read.

| What | How it is recognised |
|---|---|
| Dutch citizen service number (BSN) | 9 digits that pass the 11-check ("elfproef"), also written `123.456.782`; not `000000000`. About one in eleven random 9-digit numbers passes, so a column is flagged only when at least half of its filled cells (and three cells) pass; an ordinary column of 9-digit IDs is not. In a column named `bsn`, `burgerservicenummer` or `sofi...` one cell and 30% are enough, and 8 digits count too (a spreadsheet drops the leading zero). |
| Student number | 7 digits (`s1234567` and `s123456` too), **only in a column whose name says it**: `student`, `studentnummer`, `student_id`, `studentnr`, `s-number`, `snummer`. A bare 7-digit number is never flagged, because every 7-digit ID would be. At least half of the filled cells must match. |
| Phone number | `+` or `00` and a country code with 9 to 15 digits (`+31 6 12345678`, `+44 20 7946 0958`, `0031612345678`), or a Dutch national number: `0` and 10 digits with an area code of 2 to 4 digits and separators (`040-2474747`, `(020) 123 4567`, `06-12345678`), or `06` and 8 digits in one run (`0612345678`). In a column named `telefoon`, `phone`, `mobiel`, `gsm` any `0` and 9 digits count. Timestamps, EANs, dates and other numeric IDs do not (they do not start with `+` or `0`, or have the wrong number of digits); service numbers (`0800`, `0900`) do not. |
| IPv6 address | Parsed with Python's `ipaddress`, so compressed forms (`2001:db8::1`, `fe80::1%eth0`, `[2001:db8::1]`) are found and a time (`12:30:45`), a MAC address (`aa:bb:cc:dd:ee:ff`) and a ratio are not. `::1` and `::` are not personal. |
| Dutch postcode | 4 digits (not starting with 0), a space and 2 capitals: `1234 AB`; not `SA`, `SD`, `SS`, and not a number with a unit or an era (`1000 MB`, `500 BC`). Without a space or in lower case (`1234AB`, `1234 ab`) only in a column named `postcode`, `postcode_home`, `zipcode`. |
| Name column | The column name says it holds names (`naam`, `voornaam`, `achternaam`, `tussenvoegsel`, `first_name`, `surname`, `participant_name`, ...) **and** at least 70% of at least three filled cells read like names: one to five words, capitalised, letters, hyphens, apostrophes and initials with a full stop, a lower-case particle (`van`, `de`, `der`) between them. A column called just `name` or `naam` needs full names (two words or more), so a `name` column of variables (`age`, `reaction_time`), files (`data_01.csv`), single words or labels (`Control group`) is not flagged; a name that says something else (`file_name`, `variable_name`, `condition`, `country`) is not looked at at all. |

How a column is judged: a **cell** counts only when it is the number or name on its
own (`06-12345678`), not when it sits in a sentence (`call me on 06-12345678`) or in a
longer token. A column is flagged when enough of its filled cells count; a column whose
name points the same way needs fewer. Empty cells and `NA` are not counted.

What is reported is the file, the sheet, the column's name and the **number of cells**
that matched, never a value, in the findings (`table`), in the extra `hits` table (one
row for each flagged column: `path`, `sheet`, `column`, `column_index`, `rule`,
`hits`, `checked`, `named`, `rows_read`, `rows_capped`) and in the report. A column
or sheet name that is itself a value (a file without a header row has its first data
row there: an `@`, six digits in a row, more than 40 characters, or something that passes
one of the tests above, such as `5611 ZK` or `Jan de Vries`) is shown as `column 3` or
`sheet 2`.

Limits and options: at most `max_rows` rows of each file (5000) and the first 10 sheets
of a workbook; files over `max_file_size` MB (100) and files beyond the first `max_files`
(500) are not read, and say so on `pii_scan`. Hidden files and codebooks (a `name` column
there holds variable names) are left out. Text files are read as text, so a leading
zero is kept; spreadsheet cells and SPSS numbers are read as the numbers they are, which
means a Dutch phone number stored as a number (`612345678`) has lost its `0` and is not
found. `severity` maps a rule id (`bsn`, `student-number`, `phone`, `ipv6`, `postcode`,
`person-name`, `file-too-large`, `file-unreadable`, `files-not-scanned`) to `problem`,
`suggestion` (the default), `info` or `ignore` (that detector is not run).

**What it does not do.** It does not look inside free text (a comment column with a
phone number in a sentence), in other file types (JSON, XML, PDF, images, R data), in
sheets after the tenth or rows after the first `max_rows`. It does not find e-mail
addresses, IPv4 addresses or payment cards (`data_check` does), other countries'
national numbers (apart from phone numbers with a country code), dates of birth,
coordinates or indirect identifiers (a combination of age, gender and a small place).
A name column that holds single first names under a plain `name` header is missed on
purpose.

**The findings are hints for a person.** A flagged item has the status `manual`, not
`fail`: a 9-digit ID that happens to pass the 11-check, or a column of fictional
names, is a false hit, and a person has to look. Set a rule to `problem` in `severity`
to make that item fail.

#### Reading the findings from a pack's own checklist

A pack that has its own personal-data requirement (a data management check of an
institution, say) can take the result from the output of `package_pii`: the
`checklist` has the six `pii_*` items (status `manual`, `fail`, `pass` or `na`) and
`pii_scan`, and `hits` says in which file and column. In a pack's module, call
`metacheck.datapackage.pii.check_personal_data(pkg, severity=...)` with the opened
package (`package_for(local_path)`) and read `result.checklist`, `result.hits` and
`result.flagged` (columns flagged for each rule id). The pack's item can then be `fail`
when `result.hits` is not empty and its own rules say personal data may not be in the
package, and use `hits` for its detail line: the file, the column and the count, which
is all there is; the values are never kept. The pack's preset can add `package_pii` to
its modules, or leave it out of `datapackage::default` with `exclude`.

### `package_readme`

Drafts a README for the package, filled in by rules, and hands it back as a file.
It is not in `datapackage::default`, because it makes a file and not a verdict; select
it by name:

```bash
metacheck package my_data_folder -m package_readme --files-dir drafts   # writes drafts/README.md
```

There is no LLM and the package is never written to: the draft is a separate output
(see [Files a check hands back](#files-a-check-hands-back)). What goes into it:

| Part of the draft | Where it comes from |
|---|---|
| The author's own text | If the package has a README, the draft **is** that text, character for character (a byte-order mark and the kind of line end aside). A section it lacks is added at the end, in the template's order and in the heading style the README already uses (a plain-text README with `1. NUMBERED` or `CAPITAL` headings gets headings like that, because Markdown headings would make the README check stop seeing the author's own). A heading with nothing under it gets its text inserted. Nothing the author wrote is removed or changed. A README with every section comes back unchanged. |
| File list | A folder tree with the number of files and the size of the package (long folders are summarised), then one line for each top-level folder and file, so that `package_docs` finds the README naming them. |
| File formats | Extension counts (`.csv` (3 files), `.R` (1 file)); the more common spelling when `.R` and `.r` both occur. |
| Naming convention | One or two sentences, only when it is evident: at least five names with several words, at least 80% of them with the same word separator, and names in lower case; dates in names in the form `YYYY-MM-DD`. Otherwise nothing is claimed. |
| Variables | For each tabular data file (csv, tsv, Excel, ODS, SPSS, Stata, SAS): a table of **names, types and number of empty cells**. Files with the same variables share one table. A file with a header and no rows says so. Types are `integer`, `decimal`, `date`, `date-time`, `time`, `logical`, `text`, or `empty` / `not known` when there is nothing to tell. |
| Licence | A `LICENSE` file, named with the licence recognised from its text (the same table `package_docs` uses), or the licence the README names with a request to add the file; with neither, a placeholder. An unrecognised licence file is named, never guessed. |
| Everything else | A **placeholder** such as `<Describe how the data were collected and processed: ...>`. |

**No cell value is ever in the draft**, the report or any other output of the module:
a data file is read for its header, the type of each column and the count of its empty
cells, and the objects that carry that have no place for a value. A column name that is
itself a value (a file without a header row has its first data row there) is shown as
`column 3`, as in `package_pii`; the same goes for sheet names.

**The placeholders are the README check's own syntax.** They are `<help text>` (what
`package_docs` reports as `template-text`; also the form of `[FILENAME]` and `TODO`
when the template's patterns call for it). So running `package_docs` on the package with
the draft saved as its README lists every gap that is left, and
`metacheck package my_data_folder -m package_docs` is how a person works down them.
The wording of a placeholder is the template's `prompt`; a prompt that starts with an
HTML tag name (`a`, `p`, `i`) would hide it from the check, so the draft falls back to
`TODO: ...` and `[...]` in that case. A file name that looks like template text
(`TODO notes.txt`, `[FILENAME].csv`) is written in code spans and never counts as a gap.

**The sections and headings come from the README template data**: the `readme` option,
a dict or the path to a JSON file (default `data/docs_readme_generic.json`), the same
one `package_docs` takes, so a pack can supply its own template and get its own
sections, headings and prompts. Each section may have a `prompt` (what its placeholder
asks for) and a `fill` (`files`, `variables` or `licence`; the section's id by default,
so a section called `files` is filled from the file list). The top-level `prompts` map
has the wording for the title, a folder, a file and the request for a licence file. The
keys are documented in `metacheck.datapackage.docs`.

The module's `table` has one row for each section of the template: whether it was in the
README (`yes`, `empty`, `no`) and what the draft did (`kept`, `filled from the package`,
`added from the package`, `added as a placeholder`, `left as written`, `not needed`), and
how many placeholders are in it. `variables` has one row for each variable listed, `placeholders`
is the number of gaps left, `notes` are things worth knowing (a README that could not be
read, data files that were not read), and `files` is `{"README.md": text}`.

Options: `readme`, `max_rows` (100,000: rows read from each file to count its empty
cells), `max_file_size` (50 MB) and `max_files` (30); see
`metacheck modules datapackage::package_readme`.

**Limits.** Naming conventions are detected conservatively, so a package with few files,
or a mixed convention, gets no note. A column name that looks like a value is hidden
by the rules `package_pii` uses (a postcode, a phone number, an IP address, a long
number, a full name such as `Jan Jansen`); an ordinary capitalised header (`Total Score`)
is shown. A single first name in the first row of a file without a header row cannot be
told from a variable name, so it is shown. Variables are read only from the formats
above, and only the first `max_rows` rows of a file count. The
draft is always Markdown and always called `README.md`; the text of a README in another
format (docx, pdf) is carried over as the plain text that could be extracted from it, and
a note says so. Which sections of the author's README are found is decided by the same
code as the README check, so it is as good as that check.

## Files a check hands back

A check can return a **file** besides its findings (the README draft is one). In a
module's result, `files` maps a plain file name to its content, text or bytes
(see [MODULES.md](MODULES.md#write-a-module)). A name has no folder in it, so a module
can only name a file in the folder the caller chooses. Nothing writes a file unless the
caller asks:

* In Python, `check_package(...).files` (and `report_package(...).files`) is
  `{file name: text or bytes}` for all the checks that ran, and
  `metacheck.module.write_module_files(files, directory)` writes them. The attribute is
  new; nothing that read the result before changes.
* On the command line, `metacheck package PATH --files-dir DIR` writes every returned file
  into `DIR`, which is created, and prints each path. `-o` is still the report, and the
  two can be used together; with `--json` the results are the only thing on standard
  output.
* `DIR` must not be the package folder or lie inside it (a package is never written to;
  this is checked before anything runs, also through a symbolic link, and the exit status
  is 2). If a file with the same name is already in `DIR`, nothing is written and the
  exit status is 2, unless `--force`, which replaces the file (a folder of that name is
  never replaced). `--force` without `--files-dir` is an error.
* When no check that ran hands back a file, a note says so and nothing is created. When
  two checks hand back the same name, the later one's file is stored as
  `<module>_<name>`.

## Ethics from the paper's abstract (opt-in)

The ethical approval and the informed consent form are needed only when the research
involved people, and a package seldom says so. `package_docs` can ask the paper's
**abstract**, and it does so only when you ask it to. Off by default: with no switch
no request is ever made.

**What it does.** With a DOI, the check fetches the paper's abstract (from Crossref,
and from OpenAlex when Crossref has none) and runs on it the same live-data detection
that `ethics_check` uses (sentences about recruiting participants, informed consent,
online recruitment platforms, and the like). When that finds something, the check
decides "the research involved people": the ethical approval and consent rows become
required, and are `fail` when the package does not have them. The row says where the
decision came from, and quotes the one sentence that matched:

```text
Decided from the abstract of 10.1234/abc (Crossref): “Participants were recruited
from a panel (N = 120) and completed a survey.”
```

**What it never does.** It never decides that the research did *not* involve people.
An abstract that does not mention participants proves nothing (a short abstract
leaves out a lot), so those rows stay with a person (`manual`), as they do without the
lookup. The detection is the one `ethics_check` has: it also flags abstracts that
describe animal studies, and it does not read anything but the abstract. The answer
comes from the abstract only when `human_participants` is not given and the paper's own
text (when there is one) did not decide it. The abstract itself is not kept: the result
holds the decision, the name of the service, the DOI and that one sentence.

**What leaves the machine.** Only the DOI: one `GET` for one record, with the DOI in
the URL (`https://api.crossref.org/works/<doi>`, then
`https://api.openalex.org/works/https://doi.org/<doi>`). No file name, README text,
column name or any other content of the package is sent, and the request has no body.
Like every request of this tool it carries the User-Agent, which names the tool and
its version, and the contact e-mail address if you have set one with
`metacheck.email()` (`METACHECK_EMAIL`); the two services are told who is asking so
that they can rate-limit politely. The DOI is checked before it is used (it has to
look like `10.xxxx/...`, with no space, `?`, `#` or `%`), a `https://doi.org/` or `doi:`
prefix is removed, and it is percent-encoded into the path.

**How to switch it on.**

```bash
metacheck package my_data_folder --abstract-lookup                  # the DOI is on the README's line for the publication
metacheck package my_data_folder --paper-doi 10.1234/abc            # a DOI of your own (implies --abstract-lookup)
metacheck package my_data_folder -a package_docs.abstract_lookup=true -a package_docs.paper_doi=10.1234/abc
```

```python
from metacheck.datapackage import check_package

check_package(
    "my_data_folder",
    modules=["package_docs"],
    args={"package_docs": {"abstract_lookup": True, "paper_doi": "10.1234/abc"}},
)
```

There is no environment variable or setting that turns it on for every run; you ask
each time. With no `paper_doi`, the DOI comes from the README, from a line that is
about the publication, such as `DOI of the publication: 10.1234/abc`, `Related paper:
https://doi.org/10.1234/abc` or the `Project or Paper Title : ...` line of a README
template (or the field of your own template that has `"expect": "doi"`). A DOI that
stands in a sentence, in a list of references, or on a line about the data (`Dataset
DOI`) is never taken, because it may be another work's or the package's own. A DOI you
give with `paper_doi` always wins over the README's.

**When it cannot decide.** Nothing here fails the run or waits long. `--offline`
(`offline=True`), no network, a timeout (10 seconds a try, two tries), a service that
answers with an error or with something that is not a record, a record without an
abstract, a bad DOI and a README with no DOI all give the result the package would
have had without the lookup, and one line says why:

```text
Offline: the abstract of 10.1234/abc was not looked up.
No abstract was found for 10.1234/abc (Crossref has no record; OpenAlex has no abstract).
The abstract of 10.1234/abc could not be fetched: Crossref and OpenAlex did not answer.
The abstract of 10.1234/abc (Crossref) does not mention participants, which proves nothing either way.
```

The same line is in the module's `human_participants_note`, next to
`human_participants_source` (`given`, `paper`, `abstract` or `unknown`), in the
`abstract_decision` result and in the detail of the two rows.

**Why `package_docs` does not declare `requires=["network"]`.** `--offline` leaves out
every module that declares it needs the network. `package_docs` works fully offline
and does the same without the switch, so it must stay in an offline run; it reads the
offline setting itself (`metacheck.module.use_setting("offline")`) and does not ask
when it is set. The lookup is in `metacheck.datapackage.abstract`, which also keeps
the network code out of the pack module (`pack check` flags `metacheck.http` imports in
a pack's module files).

## The checklist

A package check does not end with a traffic light. Each check also returns a
**checklist**: one row per requirement, which is what a data steward works down.
The columns are `item` (a stable id such as `junk_files`), `title`, `status` and
`detail` (one sentence on what was found). `status` is one of:

| status | meaning |
|---|---|
| `fail` | the package does not meet this requirement |
| `warn` | it could be better |
| `pass` | it meets it |
| `manual` | a person has to decide (for example, whether the research involved people) |
| `na` | does not apply |

The command prints the checklists of all checks as one table after the results,
and `--json` has them as a `checklist` list on each check that returns one. In
Python it is `out["checklist"]`, a pandas table. A check's traffic light follows
from its checklist: red for any `fail`, yellow for any `warn` or `manual`, green
otherwise. Item ids are stable, so a pack can collect the rows of several checks
into one list in its own order.

Alongside the checklist a check has its **findings**: the details, one row per file
or folder to fix or look at (`path`, `check`, `rule`, `severity`, `detail`). They are
the module's `table`.

## Everything runs on your machine

A data package can hold personal data, so the checks do not upload it.

* A folder is read in place and never changed. A zip or tar archive is extracted to
  a private temporary folder, and the folder is removed when the run ends, also when
  a check fails. Members whose path would leave that folder (`..`, absolute paths),
  links and device files are skipped.
* A repository link is the one thing that goes to the internet, and only to the host
  of the repository, to fetch its archive (see [Repository links](#repository-links)).
  Nothing about the package is sent with it; the checks still run on your computer.
* Every selected module that takes `local_path` and `local_only` gets the package's
  folder and `local_only=True`, so nothing is looked up online. A value you give
  yourself (`-a MODULE.local_only=false`), or that a preset sets, is not overridden.
  The modules run on a stand-in paper with no content, titled with the package's name.
* The one thing that goes online is a request you make: `--abstract-lookup` (or
  `--paper-doi`) fetches the paper's abstract by its DOI, to decide whether the research
  involved people. Nothing but the DOI is sent; see
  [Ethics from the paper's abstract](#ethics-from-the-papers-abstract-opt-in). Without
  the switch there is no request.
* `--offline` leaves out the modules that declare they need the network or an LLM.
  Note that `metacheck::data_check` declares both, so with `--offline` it is
  left out of the list (`codebook_check` still reads the data files itself).
  `package_docs` is not left out: it does not declare the network, and with `--offline`
  its abstract lookup is skipped, with a note.
* No LLM is used unless you have turned it on yourself (`llm_use(True)` in Python).
* One thing does download: `data_check` fills the concept of a data column (age,
  reaction time, ...) with a local classifier when the `concepts` extra is installed
  (`pip install "metacheck[concepts]"`). The first run fetches that model (about 840 MB)
  from the Hugging Face Hub once and keeps it in the cache folder; it then runs
  without a connection, and no file content is sent. To skip it, pass
  `-a concepts=rules` (or set `METACHECK_CONCEPTS=rules`). Without the extra, the
  classifier is not used.
* The run record (`--record`) says which package was checked (`package`: `name`,
  `source`, `archive`), not a paper. A module's `local_path` there is the path you
  gave, not the temporary folder.

## Your own policy: a preset

A repository or a research office has its own rules (which formats are accepted,
how deep folders may be, which files must be there). A pack can supply them as a
preset that selects the checks and sets their options, with no code at all:

```json
{
  "schema": 1,
  "name": "myoffice",
  "version": "1.0.0",
  "presets": {
    "archive": {
      "description": "Our archiving policy for data packages",
      "extends": "datapackage::default",
      "args": {"data_check": {"concepts": "rules"}}
    }
  }
}
```

```bash
metacheck package my_data_folder --preset myoffice::archive
```

A preset can extend `datapackage::default`, leave modules out (`exclude`), add its
own (`modules`) and set arguments for them (`args`, with the option names shown by
`metacheck modules datapackage::package_files` and so on); this one runs the default
checks and keeps `data_check` from downloading its concept model. Modules in a pack can be written against the
package like the built-in checks: they take `local_path`, call
`metacheck.datapackage.package_for(local_path)` for the opened package and its file
listing (`.files()`, `.dirs()`), and return a `checklist` with `checklist_frame()`.
See [MODULES.md](MODULES.md#part-2-writing-modules-and-packs) for writing and sharing a pack.
