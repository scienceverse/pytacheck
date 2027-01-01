"""Changes of metacheck 0.6.1.24 to 0.6.2.30 in stats() (``test-stats.R``)."""

from __future__ import annotations

from metacheck.stats.core import _decimal_points, stats
from metacheck.text.extract import extract_p_values


def test_an_exponent_with_a_true_minus_sign() -> None:
    res = stats(
        "An effect, F(1,41) = 5.95, p = 0.019, and a difference, t(41) = 2.98, "
        "p = 6.46e\u22123, d = 0.46."
    )
    assert res["raw"].tolist() == ["F(1,41) = 5.95, p = 0.019", "t(41) = 2.98, p = 6.46e\u22123"]
    assert res["reported_p"].tolist() == [0.019, 0.00646]


def test_numbers_are_read_as_extract_p_values_does() -> None:
    # decimal commas, raised points and powers of ten
    s = [
        "A gain, t(29) = 2,13, p = 0.042.",
        "A gain, t(29) = 2,13, p = 0,042, and a loss, t(89) = \u22122,35, p = 0,021.",
        "A gain, t(29,5) = 2,13, p = 0,042.",
        "A gain, t(40) = 2,134, p = 0,039.",
        "A gain, t(29) = 2\u00b713, p = 0\u00b7042.",
        "A gain, t(40) = 10.62, p = 3.3 \u00d7 10\u221213.",
        "A gain, t(40) = 10.62, p = 3,3e-13.",
    ]
    res = stats(s)
    assert res["test_value"].tolist() == [2.13, 2.13, -2.35, 2.13, 2.134, 2.13, 10.62, 10.62]
    assert res["df2"].iloc[3] == 29.5
    assert res["reported_p"].tolist() == [
        0.042,
        0.042,
        0.021,
        0.042,
        0.039,
        0.042,
        3.3e-13,
        3.3e-13,
    ]
    assert res["reported_p"].tolist() == extract_p_values(s)["p_value"].tolist()
    assert not res["error"].any()
    assert res["text"].iloc[0] == s[0]  # the sentence itself stays as written


def test_thousands_degrees_of_freedom_and_lists_stay_as_they_are() -> None:
    same = [
        "A gain, t(1,47) = 1.11, p = .273.",
        "An effect, F(1, 29) = 1,234, p < .001.",
        "An effect, F(1,29) = 1,234.56, p < .001.",
        "An effect, F(1,29) = 4.10, p = .052.",
        "The items p = 0,1,2 were left out.",
    ]
    assert [_decimal_points(s) for s in same] == same
    assert stats(same)["test_value"].tolist() == [1234, 1234.56, 4.10]


def test_a_p_with_an_exponent_is_judged_by_its_own_rounding() -> None:
    res = stats(
        [
            "An effect, F(1, 76.74) = 31.84, p = 2.686e-7.",
            "An effect, t(33) = 10.9, p = 1.9e-12.",
            "An effect, F(2, 16) = 24.21, p = 1.4e-5.",
            "An effect, z = 4.26, p = 2.06e-5.",
            "An effect, F(3, 25) = 32.12, p = 1.8e-13.",
            "An effect, t(40) = 2.50, p = 2.0e-13.",
        ]
    )
    assert res["error"].tolist() == [False, False, False, False, True, True]
