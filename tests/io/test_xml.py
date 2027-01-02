"""Port of tests/testthat/test-svutils-xml.R, plus the xml2 emulation layer."""

from __future__ import annotations

import pytest

from metacheck.io import xml as px


def test_xml_find_text() -> None:
    with pytest.raises(AttributeError):
        px._xml_find_text("string", "//a")

    doc = px.read_xml("<p>A <b>B1</b> and <b>B2</b></p>")
    assert px._xml_find_text(doc, "//a") == [""]
    assert px._xml_find_text(doc, "//p //b") == ["B1", "B2"]
    assert px._xml_find_text(doc, "//p //b", join="-") == "B1-B2"


def test_xml_find1_text() -> None:
    with pytest.raises(AttributeError):
        px._xml_find1_text("string", "//a")

    doc = px.read_xml("<p>A <b>B1</b> and <b>B2</b></p>")
    assert px._xml_find1_text(doc, "//p //b") == "B1"
    with pytest.raises(TypeError):
        px._xml_find1_text(doc, "//p //b", join="-")  # type: ignore[call-arg]
    assert px._xml_find1_text(doc, "//a") == ""


def test_xml_find_text_trims_and_squeezes() -> None:
    doc = px.read_xml("<p><b>  two   spaces\t</b></p>")
    # trims [[:space:]] and NBSP at the ends, collapses runs of spaces only
    assert px._xml_find_text(doc, "//b") == ["two spaces"]


def test_xml_read_grobid(fixtures_dir) -> None:
    with pytest.raises(FileNotFoundError, match="does not exist"):
        px._xml_read_grobid("bad_arg")

    from metacheck import demofile

    xml = px._xml_read_grobid(demofile("xml"))
    title = px.xml_find_first(xml, "//title")
    assert px.xml_attr(title, "level") == "a"
    # the TEI namespace is stripped, so unprefixed XPath works
    assert px._xml_find1_text(xml, ".//titleStmt/title").startswith("To Err is Human")


def test_xml_read_grobid_fixes(tmp_path) -> None:
    f = tmp_path / "x.xml"
    f.write_text(
        "<TEI><text><body><p>r p 2 = .1, η p 2 = .2, R 2 = .3, BF 10 = 2, "
        "see Fig. 2 and Table. 3, https:// osf.io/x, 1. 5, d z = 1</p></body></text></TEI>",
        encoding="utf-8",
    )
    text = px._xml_find1_text(px._xml_read_grobid(f), "//p")
    # the "<" of "</p>" is not an operator (metacheck: "dz =1"; U16)
    assert text == (
        "rp² = .1, ηp² = .2, R² = .3, BF10 = 2, see Fig 2 and Table 3, https://osf.io/x, 1.5, dz = 1"
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # a number before a tag keeps its space (metacheck glues it: "et al.,2015", U16)
        (
            '(<ref type="bibr">Smith et al., 2015</ref>; <ref type="bibr">Jones 1999</ref>)',
            "(Smith et al., 2015; Jones 1999)",
        ),
        ("in Study 2", "in Study 2"),
        ("t(168) = 1.11, p = .27.", "t(168) = 1.11, p = .27."),
        # stray space before a full stop preceding either an opening or closing tag
        (
            'adsorption capacity exceeding 300 mg g -1 . <ref type="bibr">[53]</ref>',
            "adsorption capacity exceeding 300 mg g -1. [53]",
        ),
        ("in Fig 1 .", "in Fig 1."),
        # a number before a text operator is still glued to it
        ("η G 2 = .20 and t 10 = 2.63", "ηG² = .20 and t10 = 2.63"),
        # omega and Hedges' g_z (metacheck: "\u03C" is "<", "\\g" matches a "g")
        ("ω p 2 = .05, g z = 0.4", "ωp² = .05, gz = 0.4"),
        ("a dgz word", "a dgz word"),
    ],
)
def test_xml_read_grobid_number_fixes(tmp_path, body: str, expected: str) -> None:
    f = tmp_path / "x.xml"
    f.write_text(f"<TEI><text><body><p>{body}</p></body></text></TEI>", encoding="utf-8")
    assert px._xml_find1_text(px._xml_read_grobid(f), "//p") == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # APA's journals until March 2021: signs of a symbol font, read as other characters (U281)
        (
            "F(1, 40) \u03ed 10.5, p \u03fd .01; t(40) \u03ed \u03ea0.5, p \u03fe .05; \u2423 \u03ed .80, 2 \u03eb 2",
            "F(1, 40) = 10.5, p < .01; t(40) = \u22120.5, p > .05; α = .80, 2 × 2",
        ),
        (
            "r \u03ed .25\u0621\u0621, p \u0545 .01, n \u0546 30, M \u03ee SD",
            "r = .25**, p ≤ .01, n ≥ 30, M ± SD",
        ),
        # a star is an Arabic letter for Grobid, with marks of right-to-left text around it
        (
            "\u202b\u0621\u202c p \u03fd .05. \u202b\u0621\u0621\u202c p \u202b\u03ed\u202c .01",
            "* p < .05. ** p = .01",
        ),
        ("\u202b\u0621\u202c p \u202b\u03fd\u202c .05", "* p < .05"),
        # angle brackets have the numbers of the glyphs Alpha and Beta
        ("p \u03fd .01, \u2329a\u232a", "p < .01, \u2329a\u232a"),
        # letters that Grobid leaves out: chi and eta squared
        (
            "fit, 2 (1, N \u03ed 120) \u03ed 4.0, \u232c 2 (2) \u03ed 5.1",
            "fit, χ2 (1, N = 120) = 4.0, Δχ2 (2) = 5.1",
        ),
        ("p \u03fd .001, partial 2 \u03ed .11", "p < .001, partial η² = .11"),
        (
            "p \u03fd .001, p 2 \u03ed .11, and p \u03ed .02, 2 \u03ed .04",
            "p < .001, ηp² = .11, and p = .02, η² = .04",
        ),
        # printed without a comma: the 2 is no digit of the p-value
        ("p \u03ed .001 2 \u03ed .11", "p = .001 η² = .11"),
        # two p-values
        (
            "p 1 \u03ed .002, p 2 \u03ed .004, G 2 \u03ed .04",
            "p1 = .002, p2 = .004, ηG² = .04",
        ),
        ("p 1 \u03ed 1.00, p 2 \u03ed .004", "p1 = 1.00, p2 = .004"),
        ("p 1 \u03ed 1.50, p 2 \u03ed .16", "p1 = 1.50, ηp² = .16"),
        # not where another letter is printed, or chi could be meant
        ("G 2 (1) \u03ed 12.34, t 2 (15) \u03ed 2.9", "G 2 (1) = 12.34, t 2 (15) = 2.9"),
        ("fit, 2 \u03ed .50, p \u03ed .48", "fit,2 = .50, p = .48"),
        # some later articles
        ("t(60) = 5.5, p , .001, and ps . .05", "t(60) = 5.5, p < .001, and ps > .05"),
        ("p # .002, P , 0.05 and P 5 0.035", "p ≤ .002, P < 0.05 and P = 0.035"),
        (
            "p = .02, h p 2 = .16, h 2 p = .25; cis-h 2 p&lt;0.01, cis\u2010h 2 p = 0.03",
            "p = .02, ηp² = .16, ηp² = .25; cis-h 2 p<0.01, cis-h 2 p = 0.03",
        ),
        (
            "t(60) = \u00c05.5, p , .001, h G 2 = .06, h p 2 , .001",
            "t(60) = \u22125.5, p < .001, ηG² = .06, ηp² < .001",
        ),
        (
            "p , .05, F , 1, F(1, 66) , 1.2, ts[20] , 2, 4.2 ,.001",
            "p < .05, F < 1, F(1, 66) < 1.2, ts[20] < 2, 4.2 <.001",
        ),
        # the same characters in a text without the font
        ("Յ and Ն are Armenian, ϭ is Coptic", "Յ and Ն are Armenian, ϭ is Coptic"),
        # the fifth of several participants
        ("P 4 0.12, P 5 0.48", "P 4 0.12, P 5 0.48"),
        # commas that are commas, and a heritability
        ("the value of p, .05 or lower", "the value of p, .05 or lower"),
        (
            "p , .05. By <ref>Cohen (1988)</ref>, .20 is small. Miller F , 2010; F , 2nd; "
            "F , 50.5%, F , 50%",
            "p < .05. By Cohen (1988), .20 is small. Miller F , 2010; F , 2nd; F , 50.5%, F , 50%",
        ),
        (
            "CaCl 2 , 0.5 mol, in 85% N 2 ,10% H 2 (P value , 0.05; 2015 , 2016), h 2 = .45",
            "CaCl 2 , 0.5 mol, in 85% N 2 ,10% H 2 (P value < 0.05; 2015 , 2016), h2 = .45",
        ),
        ("À 18 mois", "À 18 mois"),
    ],
)
def test_xml_read_grobid_signs(tmp_path, body: str, expected: str) -> None:
    f = tmp_path / "x.xml"
    f.write_text(f"<TEI><text><body><p>{body}</p></body></text></TEI>", encoding="utf-8")
    assert px._xml_find1_text(px._xml_read_grobid(f), "//p") == expected


def test_xml_read_grobid_signs_only_from_a_pdf(tmp_path) -> None:
    f = tmp_path / "x.xml"
    f.write_text("<TEI><text><body><p>p \u03fd .001</p></body></text></TEI>", encoding="utf-8")
    assert px._xml_find1_text(px._xml_read_grobid(f, pdf_repairs=False), "//p") == "p \u03fd .001"


def _read_p(tmp_path, body: str, **kwargs) -> str:
    f = tmp_path / "x.xml"
    f.write_text(f"<TEI><text><body><p>{body}</p></body></text></TEI>", encoding="utf-8")
    return px._xml_find1_text(px._xml_read_grobid(f, **kwargs), "//p")


def test_xml_read_grobid_quarter_equals(tmp_path) -> None:
    """Port of test-svutils-xml.R: '=' read as one quarter."""
    from metacheck.text import extract_p_values

    assert (
        _read_p(
            tmp_path,
            "F(1,13) \u00bc 0.06, p \u00bc .811; t(8) \u00bc \u00c04.15, "
            "b\u00bc0.2 (1 \u00bc never, SMG \u00bc gyrus)",
        )
        == "F(1,13) = 0.06, p = .811; t(8) = \u22124.15, b=0.2 (1 = never, SMG = gyrus)"
    )
    # the rules for eta squared see the "="
    assert _read_p(tmp_path, "p \u00bc .02, h p 2 \u00bc .16") == "p = .02, \u03b7p\u00b2 = .16"
    # "6 \u00bc" is an unequal sign
    assert _read_p(tmp_path, "p \u00bc .02, where a 6 \u00bc b") == "p = .02, where a 6 \u00bc b"
    # a real quarter
    quarter = "within \u00bc of the diameter, \u00bc TR, p = .03"
    assert _read_p(tmp_path, quarter) == quarter
    # not in a publisher's XML
    assert _read_p(tmp_path, "p \u00bc .05", pdf_repairs=False) == "p \u00bc .05"

    p = extract_p_values(_read_p(tmp_path, "t(20) \u00bc 2.5, p \u00bc .02"))
    assert p["p_value"].tolist() == [pytest.approx(0.02)]


def test_xml_read_grobid_squared_eta_after_f(tmp_path) -> None:
    """Port of test-svutils-xml.R: eta and omega of a squared effect size after an F-test."""
    from metacheck.text import extract_p_values

    def after_f(name: str) -> str:
        return _read_p(tmp_path, f"F(1, 40) = 10.5, p = .002, {name} = .21, as expected")

    partial = "F(1, 40) = 10.5, p = .002, \u03b7p\u00b2 = .21, as expected"
    for name in (
        "g 2 p",
        "g p 2",
        "Z 2 p",
        "Z p 2",
        "h 2 p",
        "n 2 p",
        "2 p",
        "p 2",
        "\U0001d702 2 p",
        "\U0001d702p2",
        "\u019e p 2",
        "2 p \u03b7",
    ):
        assert after_f(name) == partial, name
    assert after_f("g 2") == "F(1, 40) = 10.5, p = .002, \u03b7\u00b2 = .21, as expected"
    assert after_f("Z 2 G") == "F(1, 40) = 10.5, p = .002, \u03b7G\u00b2 = .21, as expected"
    assert after_f("v 2") == "F(1, 40) = 10.5, p = .002, \u03c92 = .21, as expected"
    # before the p-value, and with the mean squared error
    assert (
        _read_p(tmp_path, "F(1, 40) = 10.5, MSE = 1.2, g 2 p = .21, p &lt; .001")
        == "F(1, 40) = 10.5, MSE = 1.2, \u03b7p\u00b2 = .21, p < .001"
    )
    # the letter in the rest of the file
    assert (
        _read_p(
            tmp_path,
            "F(1, 40) = 10.5, p = .002, g 2 p = .21; the effect was small (g 2 p = .01)",
        )
        == "F(1, 40) = 10.5, p = .002, \u03b7p\u00b2 = .21; the effect was small (\u03b7p\u00b2 = .01)"
    )
    # one p-value, not two
    p = extract_p_values(after_f("g 2 p"))
    assert p["p_value"].tolist() == [pytest.approx(0.002)]

    # a 2 alone, without and with an eta in the file
    assert "\u03b7" not in after_f("2")
    assert "\u03b7\u00b2 = .21" in _read_p(
        tmp_path, "Eta squared: F(1, 40) = 10.5, p = .002, 2 = .21"
    )
    # other statistics, a second p-value, and a file with omega squared
    for same in (
        "F(1, 40) = 10.5, p = .002, R\u00b2 = .21",
        "F(1, 40) = 10.5, p = .002, f\u00b2 = .21",
        "F(1, 40) = 10.5, p = .002, d = .21",
        "Study 2 p = .03",
        "t(40) = 2.5, p = .02, g = .21",
    ):
        assert _read_p(tmp_path, same) == same
    assert "\u03b7" not in _read_p(
        tmp_path, "\u03c9\u00b2 is used. F(1, 40) = 10.5, p = .002, 2 p = .21"
    )


def test_xml_read_grobid_squared_chi(tmp_path) -> None:
    """Port of test-svutils-xml.R: chi of a chi-squared test."""
    from metacheck.text import extract_eq

    for name in ("c 2", "v 2", "x 2", "\U0001d712 2"):
        assert (
            _read_p(tmp_path, f"differed, {name} (1, N = 90) = 4.1, p = .043")
            == "differed, \u03c72 (1, N = 90) = 4.1, p = .043"
        ), name
        assert (
            _read_p(tmp_path, f"differed, {name} = 9.33, p = .002")
            == "differed, \u03c72 = 9.33, p = .002"
        ), name
    assert (
        _read_p(tmp_path, "differed, 2 (1) = 4.1, p = .043")
        == "differed, \u03c72 (1) = 4.1, p = .043"
    )
    for same in (
        "Study 2 (1) = 4.1, p = .043",
        "G 2 (1) = 4.1, p = .043",
        "c2 = 9.33 mm",
    ):
        assert _read_p(tmp_path, same) == same
    assert len(extract_eq(_read_p(tmp_path, "differed, v 2 (1) = 4.1, p = .043"))) == 2


def test_xml_read_grobid_tab_eta(tmp_path) -> None:
    """Port of test-svutils-xml.R: eta read as the symbol for a tab (U+2429)."""

    def after_f(name: str) -> str:
        return _read_p(tmp_path, f"F(1, 40) \u03ed 10.5, p \u03ed .002, {name} \u03ed .21")

    start = "F(1, 40) = 10.5, p = .002, "
    # one eta, not two
    for name in (
        "\u2429 p 2",
        "\u2429 2 p",
        "\u2429p2",
        "\u2429 \u02c6 p 2",
        "\u2429 \u00b4p 2",
        "\u2429 partial 2",
    ):
        assert after_f(name) == f"{start}\u03b7p\u00b2 = .21", name
    assert after_f("\u2429 2") == f"{start}\u03b7\u00b2 = .21"
    assert after_f("\u2429 G 2") == f"{start}\u03b7G\u00b2 = .21"
    assert after_f("\u2429 P 2") == f"{start}\u03b7P2 = .21"
    # without the signs of the font, and not in a statistic
    assert (
        _read_p(tmp_path, "a small effect (\u2429 2 = .01)")
        == "a small effect (\u03b7\u00b2 = .01)"
    )
    assert (
        _read_p(tmp_path, "the learning rate \u2429 was fixed")
        == "the learning rate \u03b7 was fixed"
    )


def test_xml_read_grobid_missing_chi_no_df_brackets(tmp_path) -> None:
    """Port of test-svutils-xml.R: missing chi without degrees of freedom in brackets."""
    assert (
        _read_p(tmp_path, "differed ( 2 \u03ed 0.11, df \u03ed 1, p \u03ed .74)")
        == "differed ( \u03c72 = 0.11, df = 1, p = .74)"
    )
    assert _read_p(tmp_path, "GLMM: 2 = 44, p &lt; .001") == "GLMM: \u03c72 = 44, p < .001"
    # below 1 it can be eta or R squared; a number of something keeps its number
    for same in (
        "the fit, 2 = .50, p = .48",
        "in Study 2 = 4.1, p = .04",
        "G 2 = 3.82, df = 1, p = .05",
        "coded 1 = low, 2 = 5 or more",
    ):
        assert "\u03c7" not in _read_p(tmp_path, same), same


@pytest.mark.parametrize(
    "name",
    [*"pPtTFrRnNdMbBzZ", "SD", "SE", "df", "\u03b1", "\u03c9", "t(20)"],
)
def test_xml_read_grobid_quarter_after_every_statistic(tmp_path, name: str) -> None:
    # the only "\u00bc" next to a number in the file, also before a minus and a decimal point
    for value, read_as in (
        ("0.5", "0.5"),
        ("\u00c00.5", "\u22120.5"),
        ("- .5", "- .5"),
        (":05", ".05" if name in "pP" else ":05"),
    ):
        text = _read_p(tmp_path, f"with {name} \u00bc {value} (1 \u00bc never)")
        assert text == f"with {name} = {read_as} (1 = never)"


@pytest.mark.parametrize(
    "body",
    [
        "a step \u00bc 5 mm higher",  # the p is the end of a word
        "x\u00b2p \u00bc 5",
        "e\u0301p \u00bc 5",
    ],
)
def test_xml_read_grobid_quarter_after_a_word(tmp_path, body: str) -> None:
    assert _read_p(tmp_path, body) == body


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # a decimal point that is read as a colon is put back as well
        (
            "t(28) \u00bc 2:12, p \u00bc 0:042, d \u00bc \u00c00:80",
            "t(28) = 2.12, p = 0.042, d = \u22120.80",
        ),
        ("p \u00bc :042, p &lt; :001 at 10:30", "p = .042, p < .001 at 10:30"),
        ("d \u00bc 0:80 (M \u00bc 19:2)", "d = 0.80 (M = 19.2)"),
        # a ratio or a time in a file without such numbers, and signs of a formula
        (
            "at \u00bc 2:1, p \u00bc .04, time \u00bc 12:30",
            "at = 2:1, p = .04, time = 12:30",
        ),
        ("p \u00bc 0:04, 8 &lt; :9 \u00bc ;", "p = 0.04, 8 < :9 = ;"),
        # after a number that ends in 6, but not where it can be an unequal sign
        (
            "F 1, 106 \u00bc 20.9, p \u00bc .01, t 26 \u00bc \u00c02.4",
            "F 1,106 = 20.9, p = .01, t26 = \u22122.4",
        ),
        (
            "p \u00bc .01, m16\u00bcm2, x i 6 \u00bc 0, a 6 \u00bc b",
            "p = .01, m16\u00bcm2, x i 6 \u00bc 0, a 6 \u00bc b",
        ),
        # a real quarter
        (
            "within \u00bc of the disc, 16 \u00bc of 64, p \u00bc .03",
            "within \u00bc of the disc, 16 \u00bc of 64, p = .03",
        ),
    ],
)
def test_xml_read_grobid_quarter_colon_and_six(tmp_path, body: str, expected: str) -> None:
    assert _read_p(tmp_path, body) == expected


def test_xml_read_grobid_colon_paper(fixtures_dir) -> None:
    """debruine-sex.xml prints "p = 0.92", read as "p \u00bc 0:92"."""
    from metacheck import read
    from metacheck.text import extract_p_values

    paper = read(fixtures_dir / "debruine" / "debruine-sex.xml")
    assert extract_p_values(paper)["text"].tolist() == [
        "p < 0.001",
        "p = 0.92",
        "p = 0.70",
        "p = 0.002",
        "p < 0.001",
        "p = 0.48",
        "p = 0.044",
        "p = 0.0125",
        "p < 0.01",
        "p = 0.006",
        "p < 0.001",
        "p = 0.092",
        "p > 0.15",
        "p = 0.165",
    ]


def test_xml_read_grobid_unequal_without_a_space(tmp_path) -> None:
    assert _read_p(tmp_path, "p \u00bc .02, a 6\u00bc b") == "p = .02, a 6\u00bc b"


def test_xml_read_grobid_comma_at_the_start_of_a_cell(tmp_path) -> None:
    f = tmp_path / "x.xml"
    f.write_text(
        "<TEI><text><body><p>p , .05, d , .2</p><figure><table><row><cell>, .05</cell>"
        '<cell cols="2">,.01</cell><cell>a , .3</cell><cell>, 5</cell></row></table></figure>'
        "<p>q , .4 and <ref>B</ref>, .5</p></body></text></TEI>",
        encoding="utf-8",
    )
    doc = px._xml_read_grobid(f)
    assert px._xml_find_text(doc, "//cell") == ["< .05", "<.01", "a < .3", ", 5"]
    assert px._xml_find_text(doc, "//p") == ["p < .05, d < .2", "q < .4 and B, .5"]


@pytest.mark.parametrize(
    "eta",
    [*"\U0001d6c8\U0001d702\U0001d73c\U0001d776\U0001d7b0\u019e\u0220\u0273\u014b"],
)
def test_xml_read_grobid_every_eta(tmp_path, eta: str) -> None:
    for name in (f"{eta} 2 p", f"{eta} p 2", f"{eta} 2 \U0001d45d"):
        assert _read_p(tmp_path, f"small ({name} = .21)") == "small (\u03b7p\u00b2 = .21)"


@pytest.mark.parametrize("chi", [*"\U0001d6d8\U0001d712\U0001d74c\U0001d786\U0001d7c0"])
def test_xml_read_grobid_every_chi(tmp_path, chi: str) -> None:
    assert _read_p(tmp_path, f"{chi} 2 (1) = 4.1") == "\u03c72 (1) = 4.1"


_F = "F(1, 40) = 10.5, p = .002, "


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (_F + "\u1e90 2 p = .21", _F + "\u03b7p\u00b2 = .21"),
        (_F + "h 2 = .21", _F + "\u03b7\u00b2 = .21"),
        # Z, Z with a hat and v stand for the same letter in the rest of the file
        (
            _F + "Z 2 p = .21; small (Z 2 = .01)",
            _F + "\u03b7p\u00b2 = .21; small (\u03b7\u00b2 = .01)",
        ),
        (
            _F + "\u1e90 2 p = .21; small (\u1e90 2 = .01)",
            _F + "\u03b7p\u00b2 = .21; small (\u03b7\u00b2 = .01)",
        ),
        (_F + "v 2 = .21; small (v 2 = .01)", _F + "\u03c92 = .21; small (\u03c92 = .01)"),
        # n and h do not: the size of a second group, a heritability
        (_F + "n 2 = .21; rest n 2 = .30", _F + "\u03b7\u00b2 = .21; rest n2 = .30"),
        (_F + "h 2 = .21; rest h 2 = .30", _F + "\u03b7\u00b2 = .21; rest h2 = .30"),
        # nor does a g in a word or after a hyphen
        (_F + "g 2 = .21; mg 2 = .3, a-g 2 = .3", _F + "\u03b7\u00b2 = .21; mg2 = .3, a-g2 = .3"),
        # omega squared in words
        ("Omega squared. " + _F + "2 p = .21", "Omega squared. " + _F + "2 p = .21"),
        # an eta in the file, and a beta that is none
        ("\u03b7 is used. " + _F + "2 = .21", "\u03b7 is used. " + _F + "\u03b7\u00b2 = .21"),
        ("Beta squared. " + _F + "2 = .21", "Beta squared. " + _F[:-1] + "2 = .21"),
        # right after F, or without a comma, the 2 can belong to the number before it
        ("F(1, 40) = 10.5, 2 p = .21", "F(1, 40) = 10.5, 2 p = .21"),
        ("F(1, 40) = 10.5, p = .002 2 p = .21", "F(1, 40) = 10.5, p = .002 2 p = .21"),
        # the letter after its marks, but not after another number
        ("up to 1.2 p \u03b7 = .47", "up to 1.2 p \u03b7 = .47"),
        # chi
        ("v 2 (2; n = 1, 200) = 4.1", "\u03c72 (2; n = 1, 200) = 4.1"),
        ("groups, 2 (1) = 4.1 each", "groups, 2 (1) = 4.1 each"),
        ("vitamin-c 2 (1) = 4.1", "vitamin-c 2 (1) = 4.1"),
        ("Index 2 = 4.1, p = .04", "Index2 = 4.1, p = .04"),
    ],
)
def test_xml_read_grobid_squared_limits(tmp_path, body: str, expected: str) -> None:
    assert _read_p(tmp_path, body) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # an F below 1 without its zero
        ("F(1, 134) = .48, p = .49, 2 p = .004", "F(1, 134) = .48, p = .49, \u03b7p\u00b2 = .004"),
        ("F(1, 134) = .48, p = .49, g 2 = .004", "F(1, 134) = .48, p = .49, \u03b7\u00b2 = .004"),
        # "partial", brackets and the mean squared error before the letter
        (_F + "partial g 2 = .21", _F + "partial \u03b7\u00b2 = .21"),
        (_F + "partial 2 p = .21", _F + "partial \u03b7p\u00b2 = .21"),
        (_F[:-2] + " (g 2 p = .21)", _F[:-2] + " (\u03b7p\u00b2 = .21)"),
        (_F[:-2] + " (2 p = .21)", _F[:-2] + " (\u03b7p\u00b2 = .21)"),
        (_F + "MSE = 0.12, g 2 p = .21", _F + "MSE = 0.12, \u03b7p\u00b2 = .21"),
        (_F + "MSE = 0.12, 2 p = .21", _F + "MSE = 0.12, \u03b7p\u00b2 = .21"),
        # degrees of freedom without brackets, and tests by participants and items
        ("F 1,40 = 10.5, p = .002, g 2 p = .21", "F 1,40 = 10.5, p = .002, \u03b7p\u00b2 = .21"),
        (
            "F 1 (1, 23) = 10.5, p = .002, 2 p = .31, F 2 (1, 40) = 5.5, p = .02, g 2 p = .12",
            "F 1 (1, 23) = 10.5, p = .002, \u03b7p\u00b2 = .31, "
            "F 2 (1, 40) = 5.5, p = .02, \u03b7p\u00b2 = .12",
        ),
        # without a letter before the p-value; "2p" alone can be a two-sided p-value
        (
            "F(1, 400) = 14.96, 2 p = .036, p &lt; .001",
            "F(1, 400) = 14.96, \u03b7p\u00b2 = .036, p < .001",
        ),
        (
            "F(1, 40) = 10.5, partial 2 p = .21, MSE = 1.2, p = .002",
            "F(1, 40) = 10.5, partial \u03b7p\u00b2 = .21, MSE = 1.2, p = .002",
        ),
        ("F(1, 400) = 4.41, 2p = .036", "F(1, 400) = 4.41, 2p = .036"),
        ("F(1, 40) = 10 2 p = .21, p = .002", "F(1, 40) = 10 2 p = .21, p = .002"),
        # a mathematical p, also doubled
        *(
            (f"{_F}{name} = .21", _F + "\u03b7p\u00b2 = .21")
            for name in (
                "\U0001d702 \U0001d45d 2",
                "\U0001d702\U0001d702 2 \U0001d45d\U0001d45d",
                "\U0001d702\U0001d702 \U0001d45d\U0001d45d 2",
                "\u03b7 \U0001d45d 2",
            )
        ),
        # eta and chi as characters of the Symbol font
        (
            _F + "\uf068 2 p = .36; \uf063 2 (1) = 4.5, p = .03",
            _F + "\u03b7p\u00b2 = .36; \u03c72 (1) = 4.5, p = .03",
        ),
        # a heritability
        ("Heritability. " + _F + "h 2 = .35", "Heritability. " + _F + "h2 = .35"),
        # the g of two groups
        (
            _F + "g 2 = .21. Hedges g 1 = 0.45 and g 2 = 0.38",
            _F + "\u03b7\u00b2 = .21. Hedges g1 = 0.45 and g2 = 0.38",
        ),
        (
            _F + "g 2 = .21. Hedges g 1 = 0.45, small (g 2 p = .01)",
            _F + "\u03b7\u00b2 = .21. Hedges g1 = 0.45, small (\u03b7p\u00b2 = .01)",
        ),
        # after a t-test the letter can be a second effect size
        ("t(40) = 2.5, p = .02, g 2 p = .21", "t(40) = 2.5, p = .02, g 2 p = .21"),
    ],
)
def test_xml_read_grobid_squared_eta_forms(tmp_path, body: str, expected: str) -> None:
    assert _read_p(tmp_path, body) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # the degrees of freedom after the value
        ("differed (x2 = 1.95, df = 3, p = .58)", "differed (\u03c72 = 1.95, df = 3, p = .58)"),
        ("differed (v 2 = .18, df = 1)", "differed (\u03c72 = .18, df = 1)"),
        ("differed ( 2 = .18, df = 1)", "differed ( \u03c72 = .18, df = 1)"),
        # a value below 1 without its zero, only with degrees of freedom
        ("differed, c 2 (1) = .18, p = .67", "differed, \u03c72 (1) = .18, p = .67"),
        ("differed, 2 (1) = .18, p = .67", "differed, \u03c72 (1) = .18, p = .67"),
        ("the path c 2 = .21, p = .04", "the path c2 = .21, p = .04"),
        # the second of several variables
        ("c1 = 0.35, p = .02, c2 = 0.21, p = .04", "c1 = 0.35, p = .02, c2 = 0.21, p = .04"),
        ("v 2 = 45, p = .008, v 3 = 2", "v2 = 45, p = .008, v3 = 2"),
        ("x 1 (0) = 1, x 2 (0) = 0", "x 1 (0) = 1, x 2 (0) = 0"),
        ("x 1 (5) = 1, x 2 (5) = 3", "x 1 (5) = 1, x 2 (5) = 3"),
        ("the start x 2 (0) = 3", "the start x 2 (0) = 3"),
        # another letter with a number does not matter
        ("c1 = 0.35, v 2 = 4.1, p = .04", "c1 = 0.35, \u03c72 = 4.1, p = .04"),
        ("vitamin-c 1 = 3, c 2 = 4.1, p = .04", "vitamin-c1 = 3, \u03c72 = 4.1, p = .04"),
        # nor does c1 before degrees of freedom
        ("c1 = 0.35, c 2 (1) = 4.1", "c1 = 0.35, \u03c72 (1) = 4.1"),
        # the second item of a list
        ("groups (1 = 12, 2 = 18, p = .40)", "groups (1 = 12,2 = 18, p = .40)"),
        ("stage: 2 = 1.8, p = .03; 3 = 2.4, p = .01", "stage:2 = 1.8, p = .03;3 = 2.4, p = .01"),
        ("GLMM: 2 = 44, p = .03; F = 3", "GLMM: \u03c72 = 44, p = .03; F = 3"),
    ],
)
def test_xml_read_grobid_squared_chi_forms(tmp_path, body: str, expected: str) -> None:
    assert _read_p(tmp_path, body) == expected


def test_xml_read_grobid_apa_starred_note_and_p_values(tmp_path, fixtures_dir) -> None:
    """Port of test-svutils-xml.R: starred APA note and p-values of published.pdf.tei.xml."""
    from metacheck import read
    from metacheck.stats.helpers import _p_not_test
    from metacheck.text import extract_p_values

    note = _read_p(
        tmp_path, "\u202b\u0621\u202c p \u03fd .05, \u202b\u0621\u0621\u202c p \u03fd .01."
    )
    p = extract_p_values(note)
    p["expanded"] = note
    assert _p_not_test(p) == ["marker", "marker"]

    paper = read(fixtures_dir / "formats" / "published.pdf.tei.xml")
    p_pub = extract_p_values(paper)
    assert int((p_pub["p_comp"] == "<").sum()) == 81
    assert int((p_pub["p_comp"] == "=").sum()) == 50


def test_xml_read_grobid_unwraps_sentences(tmp_path) -> None:
    f = tmp_path / "x.xml"
    f.write_text(
        '<TEI xml:space="preserve"><text><body><div><p><s>One.</s><s>Two <ref>[1]</ref>.</s>'
        "</p></div></body></text></TEI>",
        encoding="utf-8",
    )
    xml = px._xml_read_grobid(f)
    assert px.xml_find_all(xml, "//s") == []
    # one space between two sentences, and no indentation in the paragraph (U28)
    assert px.as_character(px.xml_find_first(xml, "//p")) == "<p>One. Two <ref>[1]</ref>.</p>"


def test_as_character_node_and_missing() -> None:
    doc = px.read_xml(
        '<a xmlns="http://x" xmlns:q="http://q"><c><d>t</d><e/></c><f>&amp;&lt;"é</f></a>'
    )
    px._strip_default_namespaces(doc)
    # xmlSaveTree(format): indentation for element-only content, no ancestor xmlns
    assert px.as_character(px.xml_find_first(doc, "//c")) == "<c>\n  <d>t</d>\n  <e/>\n</c>"
    assert px.as_character(px.xml_find_first(doc, "//f")) == '<f>&amp;&lt;"é</f>'
    assert px.as_character(None) is None
    assert px.as_character(doc).startswith('<?xml version="1.0" encoding="UTF-8"?>\n<a xmlns:q')


def test_xml_attr_matches_local_name() -> None:
    doc = px.read_xml('<a><b xml:id="b0"/><c/></a>')
    assert px.xml_attr(px.xml_find_first(doc, "//b"), "id") == "b0"
    assert px.xml_attr(px.xml_find_first(doc, "//c"), "id") is None
    assert px.xml_attr(None, "id") is None


def test_html_text() -> None:
    src = '<p> A <ref type="url" target="x">B &amp; C</ref> <head n="1">T</head> <p>'
    # read_html() defaults drop blank text nodes (NOBLANKS) ...
    assert px.html_text(src, noblanks=True) == " A B & CT "
    # ... the options .process_full_text() uses keep them
    assert px.html_text(src) == " A B & C T "


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # one font: the keys of the signs
        (
            "(P,0.05), P.0.05, P50.032, *P,0.01, P51.000, Pf0.01 and P. 0.05",
            "(P < 0.05), P > 0.05, P = 0.032, *P < 0.01, P = 1.000, P \u2264 0.01 and P > 0.05",
        ),
        ("Pf0.05, Po0.292", "P \u2264 0.05, P \u2265 0.292"),
        # another font: "o" is "<" and "4" is ">"
        ("*Po0.05, **Po0.01, P o 0.001; P40.05", "*P < 0.05, **P < 0.01, P < 0.001; P > 0.05"),
        ("p ! 0.05, P!.2", "p \u2265 0.05, P \u2265 .2"),
        ("95% CI for p [.05, .10]", "95% CI for p [.05, .10]"),
        # "P40.05" and "P50.05" only with other signs of their font
        ("P40.05, P50.05", "P40.05, P50.05"),
        # other statistics: "5" is "=" and "6" is "\u00b1" in the font with the comma for "<"
        (
            "P,0.05 (n530), n510, n 5 12, df 5 24, t(20) 5 2.87, F(1, 20)54.31, r 5 .35, r5.40, "
            "OR51.5",
            "P < 0.05 (n = 30), n = 10, n = 12, df = 24, t(20) = 2.87, F(1, 20) = 4.31, "
            "r = .35, r = .40, OR = 1.5",
        ),
        (
            "P,0.05; mean 6 SD (2.67 6 0.38), 37.268.6 year, 126 6 16 ms, 0 2 4 6 8 10",
            "P < 0.05; mean \u00b1 SD (2.67 \u00b1 0.38), 37.2 \u00b1 8.6 year, 126 \u00b1 16 ms, "
            "0 2 4 6 8 10",
        ),
        # without a sign of the font
        (
            "n530, n 5 12, mean 6 SD (2.67 6 0.38), 37.268.6",
            "n530, n 5 12, mean 6 SD (2.67 6 0.38), 37.268.6",
        ),
        # with the quarter for "=", "6" is "\u00b1", unless the file has that sign
        ("p \u00bc .04, age \u00bc 20.65 6 2.09", "p = .04, age = 20.65 \u00b1 2.09"),
        (
            "p \u00bc .04, 1.2 \u00b1 0.3, (0.11 6 0.02)",
            "p = .04, 1.2 \u00b1 0.3, (0.11 6 0.02)",
        ),
        # a row of a table is no reason to change a 6
        (
            "p \u00bc .04; Spread 4.368 6 0.728 102.48",
            "p = .04; Spread 4.368 6 0.728 102.48",
        ),
        (
            "3 \u00c2 3 mm, 2.0\u00c22.0, 2.8 \u00c2 10 \u00c03, \u00c2ge",
            "3 \u00d7 3 mm, 2.0\u00d72.0, 2.8 \u00d7 10 \u22123, \u00c2ge",
        ),
        # a raised decimal point
        (
            "p = 0\u00c10007, \u00c0 1\u00c165, \u00c1lvarez",
            "p = 0\u00b70007, \u00c0 1\u00b765, \u00c1lvarez",
        ),
        # a colon for the decimal point, and other brackets
        (
            "F\u00f02; 36\u00de \u00bc 7:56, p \u00bc 0:0018, r\u00f034\u00de \u00bc :40, "
            "b \u00bc \u00c02:19, n = 8:8:8, 1:3",
            "F(2, 36) = 7.56, p = 0.0018, r(34) = .40, b = \u22122.19, n = 8:8:8, 1:3",
        ),
        (
            "d = 1:3, \u00de\u00f3r\u00f0ard\u00f3ttir",
            "d = 1:3, \u00de\u00f3r\u00f0ard\u00f3ttir",
        ),
        # the eta after "partial"
        (
            "large (partial Z2 = .576; partial h 2 = 0.38, Partial g p 2 &lt; .01), "
            "partial r 2 = .06, partial R 2 = .08",
            "large (partial \u03b7\u00b2 = .576; partial \u03b7\u00b2 = 0.38, "
            "Partial \u03b7p\u00b2 < .01), partial r\u00b2 = .06, partial R\u00b2 = .08",
        ),
    ],
)
def test_xml_read_grobid_signs_of_other_fonts(tmp_path, body: str, expected: str) -> None:
    """Port of test-svutils-xml.R: signs written against a p, of other statistics, after "partial"."""
    assert _read_p(tmp_path, body) == expected


@pytest.mark.parametrize(
    "text",
    [
        # labels, a time point, a protein and an injection, also in files with the fonts
        "P5 and P4.2, P5.1, P50 of 0.3; at Po.6 m; Cas-P, 0.334; i.p. 0.02 ml; the p, 0.5",
        # the "2" can be a minus; a genome's N50, a strain and a label
        "t 5 22.87, N50 of 1 Mb, strain N5, W50, group 5 6",
    ],
)
def test_xml_read_grobid_labels_are_no_signs(tmp_path, text: str) -> None:
    assert _read_p(tmp_path, text) == text
    assert _read_p(tmp_path, f"P,0.05; {text}") == f"P < 0.05; {text}"
    if "Po" in text:
        assert _read_p(tmp_path, f"Po0.05; {text}") == f"P < 0.05; {text}"


def test_xml_read_grobid_signs_written_against_a_p_are_found(tmp_path) -> None:
    from metacheck.text import extract_p_values

    # not in a publisher's XML
    assert _read_p(tmp_path, "P,0.05, Po0.05", pdf_repairs=False) == "P,0.05, Po0.05"
    p = extract_p_values(_read_p(tmp_path, "(P50.032), (Po0.292), Pf0.01"))
    assert p["p_comp"].tolist() == ["=", "\u2265", "\u2264"]
    assert p["p_value"].tolist() == [0.032, 0.292, 0.01]
    assert extract_p_values(_read_p(tmp_path, "p = 0\u00c10007"))["p_value"].tolist() == [0.0007]


@pytest.mark.parametrize("repairs", [True, False])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # special spaces, signs and hyphens
        (
            "p\u00a0&lt;\u00a0.05, p\u2009=\u2009.03, p\u202f&gt;\u202f.1",
            "p < .05, p = .03, p > .1",
        ),
        (
            "p \uff1c .05, p \u02c2 .01, p \uff1e .1, p \u02c3 .2, p \uff1d .3, p \u2a7d .4, "
            "p \u2267 .5",
            "p < .05, p < .01, p > .1, p > .2, p = .3, p \u2264 .4, p \u2265 .5",
        ),
        (
            "p\u2010value = .03, non\u2011word, signi\u00adficant",
            "p-value = .03, non-word, significant",
        ),
        # italic r, p, F and t, a bold digit, and the italic h among the letterlike symbols
        (
            "\U0001d45f(111) = .17, \U0001d45d = .071, \U0001d439(\U0001d7cf, 20) = 4.1, "
            "\U0001d461 = 2, \u210e",
            "r(111) = .17, p = .071, F(1, 20) = 4.1, t = 2, h",
        ),
        # Greek: italic alpha
        ("\U0001d6fc = .05", "\u03b1 = .05"),
    ],
)
def test_xml_read_grobid_ordinary_characters(
    tmp_path, body: str, expected: str, repairs: bool
) -> None:
    """Port of test-svutils-xml.R: special spaces, signs, letters and digits."""
    assert _read_p(tmp_path, body, pdf_repairs=repairs) == expected


def test_plain_signs_all() -> None:
    got = px._plain_signs_all(
        {"\U0001d45d\u00a0value": ["p\u2009\uff1c\u2009.05", None, 3], "t": ("a\u2010b",)}
    )
    assert got == {"p value": ["p < .05", None, 3], "t": ("a-b",)}


def _jats(body: str) -> str:
    return (
        "<article><front><article-meta><title-group><article-title>A title</article-title>"
        "</title-group></article-meta></front>"
        f"<body><sec><title>Results</title>{body}</sec></body></article>"
    )


def test_p_value_written_with_a_mathematical_letter(tmp_path) -> None:
    """It is found, and a marginal one is red."""
    import metacheck as mc

    f = tmp_path / "x.xml"
    f.write_text(
        _jats(
            "<p>The association was trending towards significance, "
            "\U0001d45f(111) = .17, \U0001d45d = .071.</p>"
        ),
        encoding="utf-8",
    )
    paper = mc.read(f)
    p = mc.extract_p_values(paper)
    assert list(zip(p["p_comp"], p["p_value"], strict=True)) == [("=", 0.071)]
    assert mc.module_run(paper, "marginal").table["flag"].tolist() == ["red"]


def test_p_values_with_special_spaces_in_legends_and_tables(tmp_path) -> None:
    import metacheck as mc

    f = tmp_path / "x.xml"
    f.write_text(
        _jats(
            "<p>An effect, p\u00a0=\u00a0.04.</p>"
            "<fig id='f1'><label>Figure 1</label>"
            "<caption><p>Means. *p\u00a0&lt;\u00a0.05.</p></caption></fig>"
            "<table-wrap id='t1'><label>Table 1</label><caption><p>Tests.</p></caption><table>"
            "<thead><tr><th>Region</th><th>Test</th><th>P\u2010value</th></tr></thead>"
            "<tbody><tr><td>A</td><td>F\u00a0=\u00a083.75, p\u2009&lt;\u2009.001</td>"
            "<td>0.020</td></tr></tbody></table></table-wrap>"
        ),
        encoding="utf-8",
    )
    p = mc.extract_p_values(mc.read(f))
    assert set(zip(p["place"], p["p_comp"], p["p_value"], strict=True)) == {
        ("body", "=", 0.04),
        ("figure_caption", "<", 0.05),
        ("table_cell", "<", 0.001),
        ("table_cell", "=", 0.02),
    }
