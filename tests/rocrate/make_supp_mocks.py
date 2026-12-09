"""Write the mocked HTTP answers of the rocrate supplement_files()/figure_files() lookup cases.

Run from the repository root: ``uv run python -m tests.rocrate.make_supp_mocks``. The answers go
to ``tests/rocrate/mocks_supp`` in httptest2's layout (``httptest2::build_mock_url()``), so the
parity cases with ``mock_dir: tests/rocrate/mocks_supp`` replay them on both sides.

The fixture papers (metacheck's tests/testthat/fixtures/formats) have made-up DOIs, so Europe
PMC's real answer for them is empty. The answers below keep the shape of Europe PMC's search
answer (resultType core: ``resultList.result[]`` with ``doi``, ``pmcid``, ``hasSuppl``) and give:

* wiley_cases (10.1111/tst.10101): in PubMed Central with supplementary files, its DOI in upper
  case (the DOI is compared without case);
* jats_cases (10.1234/jtc.2026.001): first another article, then the article itself;
* apa (10.1037/emo0001047): the article, not in PubMed Central and without supplementary files
  there (what Europe PMC really answers for it).

The HEAD answer for apa's supplement DOI (10.1037/emo0001047.supp, a file name without an
extension) is constructed, not recorded: the real DOI leads (by a redirect) to an HTML page without
Content-Disposition. The constructed answer exercises the
``filename*=`` branch: it names the file in Content-Disposition (RFC 5987 form,
percent-encoded) and gives its size. Its ``url`` is the request's own address: the replay in Python cannot follow a redirect,
so a recorded final address would only show in R. The header is written ``Content-Length``:
tests/httpmock.py drops a lowercase ``content-length`` (meant for decoded bodies), and a HEAD
answer's length is the point here.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.httpmock import r_digest

MOCKS = Path(__file__).resolve().parent / "mocks_supp"
SEARCH = "www.ebi.ac.uk/europepmc/webservices/rest/search"


def _query(doi: str) -> str:
    # httr2::req_url_query(query = 'DOI:"<doi>"', format = "json", resultType = "core")
    from urllib.parse import quote

    return "query=" + quote(f'DOI:"{doi}"', safe="") + "&format=json&resultType=core"


def _search(doi: str, results: list[dict[str, str]]) -> None:
    body = {
        "version": "6.9",
        "hitCount": len(results),
        "request": {"queryString": f'DOI:"{doi}"', "resultType": "core"},
        "resultList": {"result": results},
    }
    f = MOCKS / f"{SEARCH}-{r_digest(_query(doi))[:6]}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    _search(
        "10.1111/tst.10101",
        [
            {
                "id": "39000001",
                "source": "MED",
                "pmid": "39000001",
                "pmcid": "PMC9000001",
                "doi": "10.1111/TST.10101",
                "hasSuppl": "Y",
            }
        ],
    )
    _search(
        "10.1234/jtc.2026.001",
        [
            {
                "id": "39000002",
                "source": "MED",
                "pmid": "39000002",
                "pmcid": "PMC9000003",
                "doi": "10.1234/jtc.2026.002",
                "hasSuppl": "Y",
            },
            {
                "id": "39000003",
                "source": "MED",
                "pmid": "39000003",
                "pmcid": "PMC9000002",
                "doi": "10.1234/jtc.2026.001",
                "hasSuppl": "Y",
            },
        ],
    )
    _search(
        "10.1037/emo0001047",
        [
            {
                "id": "34990194",
                "source": "MED",
                "pmid": "34990194",
                "doi": "10.1037/emo0001047",
                "hasSuppl": "N",
            }
        ],
    )
    head = MOCKS / "doi.org" / "10.1037" / "emo0001047.supp-HEAD.R"
    head.parent.mkdir(parents=True, exist_ok=True)
    head.write_text(
        'structure(list(method = "HEAD", url = "https://doi.org/10.1037/emo0001047.supp", '
        'status_code = 200L, headers = structure(list(`Content-Type` = "application/'
        'vnd.openxmlformats-officedocument.wordprocessingml.document", '
        "`Content-Disposition` = \"attachment; filename*=UTF-8''emo0001047%20supp.docx\", "
        '`Content-Length` = "48213"), class = "httr2_headers"), body = raw(0), '
        'cache = new.env(parent = emptyenv())), class = "httr2_response")\n',
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
