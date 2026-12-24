"""Writes the deposits in ``fixtures/``: made-up tasks with a table of averages per participant.

Run it from the repository root: ``python tests/datacheck_task_reports/make_fixtures.py``. The numbers
come from a fixed seed, so it writes the same files each time.
"""

from __future__ import annotations

import csv
import random
import statistics
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"
Row = dict[str, Any]


def write_csv(path: Path, rows: list[Row]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def mean(rows: Iterable[Row], column: str = "rt") -> float:
    return round(statistics.fmean(r[column] for r in rows), 6)


def by_participant(rows: list[Row], column: str = "participant") -> dict[Any, list[Row]]:
    out: dict[Any, list[Row]] = {}
    for r in rows:
        out.setdefault(r[column], []).append(r)
    return out


def trials(
    rng: random.Random,
    who: Iterable[Any],
    cells: list[Row],
    effect: Callable[[Row], float],
    repeat: int,
    slow: int = 2,
    noise: float = 60,
) -> list[Row]:
    """``repeat`` trials of each cell per participant, some very slow, some wrong."""
    rows: list[Row] = []
    for p in who:
        own = rng.gauss(500, 50)
        mine = [
            {"participant": p, "trial": k + 1, **cell}
            for k, cell in enumerate(rng.sample(cells * repeat, len(cells) * repeat))
        ]
        late = set(rng.sample(range(len(mine)), slow))
        for k, r in enumerate(mine):
            rt = own + effect(r) + rng.gauss(0, noise)
            r["rt"] = round(rng.uniform(3500, 4500) if k in late else max(rt, 210), 1)
            r["correct"] = int(rng.random() > 0.1)
        rows += mine
    return rows


def stroop() -> None:
    """Averages in several forms, with a script that states the exclusion; participants "s01" in the
    trials are 1 in the averages."""
    rng = random.Random(5)
    cells = [{"congruency": "congruent"}, {"congruency": "incongruent"}]
    rows = trials(
        rng, [f"s{p:02d}" for p in range(1, 21)], cells,
        lambda r: 80 if r["congruency"] == "incongruent" else 0, 20,
    )  # fmt: skip
    write_csv(FIXTURES / "stroop" / "stroop_trials.csv", rows)
    means = []
    for p, mine in by_participant(rows).items():
        con = [r for r in mine if r["congruency"] == "congruent"]
        inc = [r for r in mine if r["congruency"] == "incongruent"]
        means.append(
            {
                "pp": int(p[1:]),
                "rt_congruent": mean(con),
                "rt_incongruent_trimmed": mean(r for r in inc if r["rt"] <= 3000),
                "error_pct": round(100 - 100 * mean(mine, "correct"), 4),
                "accuracy_incongruent": mean(inc, "correct"),
                "n_errors": sum(1 - r["correct"] for r in mine),
                "median_s": round(statistics.median(r["rt"] for r in mine) / 1000, 5),
                "stroop_effect": round(mean(inc) - mean(con), 4),
                "noise": round(rng.uniform(400, 900), 2),
                "group": rng.choice("ab"),
            }
        )
    write_csv(FIXTURES / "stroop" / "participant_means.csv", means)
    (FIXTURES / "stroop" / "analysis.R").write_text(
        'trials <- read.csv("stroop_trials.csv")\n'
        "# very slow responses\n"
        "trials <- subset(trials, rt <= 3000)\n"
        "aggregate(rt ~ participant + congruency, trials, mean)\n"
    )


def correct_trials() -> None:
    """Averages over all and over the correct trials that differ by less than 1% (#915)."""
    rng = random.Random(2)
    cells = [{"congruency": "congruent"}, {"congruency": "incongruent"}]
    rows = trials(
        rng, range(1, 16), cells, lambda r: 60 if r["congruency"] == "incongruent" else 0, 12,
        slow=0, noise=15,
    )  # fmt: skip
    write_csv(FIXTURES / "correct_trials" / "simon_trials.csv", rows)
    write_csv(
        FIXTURES / "correct_trials" / "means.csv",
        [
            {
                "participant": p,
                "rt_all": mean(mine),
                "rt_correct": mean(r for r in mine if r["correct"]),
            }
            for p, mine in by_participant(rows).items()
        ],
    )


def effects() -> None:
    """The effect of each participant, incongruent minus congruent, in seconds and in percent, and the
    share of errors: small numbers, as is the number of trials without a response (none)."""
    rng = random.Random(17)
    cells = [{"congruency": "congruent"}, {"congruency": "incongruent"}]
    rows = trials(
        rng, range(1, 19), cells, lambda r: 70 if r["congruency"] == "incongruent" else 0, 20,
        slow=0,
    )  # fmt: skip
    write_csv(FIXTURES / "effects" / "simon_trials.csv", rows)
    table = []
    for p, mine in by_participant(rows).items():
        con = [r for r in mine if r["congruency"] == "congruent"]
        inc = [r for r in mine if r["congruency"] == "incongruent"]
        table.append(
            {
                "participant": p,
                "effect_s": round((mean(inc) - mean(con)) / 1000, 5),
                "effect_pct_correct": round(100 * (mean(inc, "correct") - mean(con, "correct")), 2),
                "error_rate": round(1 - mean(mine, "correct"), 4),
            }
        )
    write_csv(FIXTURES / "effects" / "effects.csv", table)


def cueing() -> None:
    """Two factors: averages of their cells, and a long table with a row per participant and
    condition. The times are in seconds."""
    rng = random.Random(11)
    cells = [{"validity": v, "soa": s} for v in ("valid", "invalid") for s in (100, 300, 800)]
    rows = trials(
        rng, range(101, 113), cells,
        lambda r: (40 if r["validity"] == "invalid" else 0) + r["soa"] / 20, 8, slow=1,
    )  # fmt: skip
    for r in rows:
        r["rt"] = round(r["rt"] / 1000, 4)
    write_csv(FIXTURES / "cueing" / "cueing_trials.csv", rows)
    wide, long = [], []
    for p, mine in by_participant(rows).items():
        row: Row = {"participant": p}
        for cell in cells:
            of = [r for r in mine if all(r[k] == v for k, v in cell.items())]
            row[f"{cell['validity']}_{cell['soa']}"] = mean(of)
        row["soa_300"] = mean(r for r in mine if r["soa"] == 300)
        wide.append(row)
        for v in ("valid", "invalid"):
            of = [r for r in mine if r["validity"] == v]
            long.append(
                {
                    "participant": p,
                    "cue": v,
                    "n": len(of),
                    "mean_rt": mean(of),
                    "mean_rt_ms": round(1000 * mean(r for r in of if r["rt"] <= 1), 3),
                    "pct_correct": round(100 * mean(of, "correct"), 4),
                }
            )
    write_csv(FIXTURES / "cueing" / "cell_means.csv", wide)
    write_csv(FIXTURES / "cueing" / "long_means.csv", long)
    (FIXTURES / "cueing" / "analysis.R").write_text(
        'd <- read.csv("cueing_trials.csv")\n'
        "d <- subset(d, rt <= 1)\n"
        "aggregate(rt ~ participant + validity, d, mean)\n"
    )


def bounds() -> None:
    """The averages of the cells of two conditions and of the first condition, with a lower and an
    upper bound on the times, both in the script."""
    rng = random.Random(37)
    cells = [{"validity": v, "soa": s} for v in ("valid", "invalid") for s in (100, 800)]
    rows = trials(
        rng, range(1, 11), cells,
        lambda r: (40 if r["validity"] == "invalid" else 0) + r["soa"] / 20, 10,
    )  # fmt: skip
    for k, r in enumerate(rows):
        if k % 17 == 0:
            r["rt"] = 120.0 + k % 50
    write_csv(FIXTURES / "bounds" / "cueing_trials.csv", rows)
    table = []
    for p, mine in by_participant(rows).items():
        kept = [r for r in mine if 200 < r["rt"] < 2000]
        row: Row = {"participant": p}
        for cell in cells:
            of = [r for r in kept if all(r[k] == v for k, v in cell.items())]
            row[f"{cell['validity']}_{cell['soa']}"] = mean(of)
        row["valid"] = mean(r for r in kept if r["validity"] == "valid")
        table.append(row)
    write_csv(FIXTURES / "bounds" / "means.csv", table)
    (FIXTURES / "bounds" / "analysis.R").write_text(
        'd <- read.csv("cueing_trials.csv")\n'
        "d <- subset(d, rt > 200 & rt < 2000)\n"
        "aggregate(rt ~ participant + validity + soa, d, mean)\n"
    )


def long_break() -> None:
    """One trial of a few participants lasted minutes; the script leaves it out by a bound of 100 s."""
    rng = random.Random(31)
    cells = [{"load": "low"}, {"load": "high"}]
    rows = trials(
        rng, range(1, 11), cells, lambda r: 90 if r["load"] == "high" else 0, 10, slow=0
    )  # fmt: skip
    for r in rows:
        if r["trial"] == 7 and r["participant"] % 2:
            r["rt"] = 250_000 + 1000 * r["participant"]
    write_csv(FIXTURES / "long_break" / "search_trials.csv", rows)
    write_csv(
        FIXTURES / "long_break" / "means.csv",
        [
            {"participant": p, "rt_mean": mean(r for r in mine if r["rt"] < 100_000)}
            for p, mine in by_participant(rows).items()
        ],
    )
    (FIXTURES / "long_break" / "analysis.R").write_text("d <- subset(d, rt < 100000)\n")


def blocks() -> None:
    """Averages per block: the response times fall from block to block."""
    rng = random.Random(41)
    cells = [{"load": load, "block": b} for load in ("low", "high") for b in (1, 2, 3)]
    rows = trials(
        rng, range(1, 13), cells,
        lambda r: (50 if r["load"] == "high" else 0) - 60 * r["block"], 6, slow=1,
    )  # fmt: skip
    rows.sort(key=lambda r: (r["participant"], r["block"]))
    for k, r in enumerate(rows):
        r["trial"] = k % 36 + 1
    write_csv(FIXTURES / "blocks" / "search_trials.csv", rows)
    write_csv(
        FIXTURES / "blocks" / "means.csv",
        [
            {
                "participant": p,
                **{f"rt_block{b}": mean(r for r in mine if r["block"] == b) for b in (1, 2, 3)},
                **{
                    f"accuracy_block{b}": mean((r for r in mine if r["block"] == b), "correct")
                    for b in (1, 2, 3)
                },
            }
            for p, mine in by_participant(rows).items()
        ],
    )


def flanker() -> None:
    """A file per participant; averages without the trials beyond 2.5 SD, as the script says; other
    tables name the participants too, or count from 1."""
    rng = random.Random(23)
    cells = [{"flankers": f} for f in ("same", "other")]
    rows = trials(
        rng, range(1, 13), cells, lambda r: 50 if r["flankers"] == "other" else 0, 20, slow=1
    )
    means, survey = [], []
    for p, mine in by_participant(rows).items():
        write_csv(FIXTURES / "flanker" / "raw" / f"flanker_sub-{p:02d}.csv", mine)
        rt = [r["rt"] for r in mine]
        middle, sd = statistics.fmean(rt), statistics.stdev(rt)
        kept = [r for r in mine if abs(r["rt"] - middle) <= 2.5 * sd]
        means.append(
            {
                "file": f"flanker_sub-{p:02d}.csv",
                "participant": f"sub-{p:02d}",
                "rt_same": mean(r for r in kept if r["flankers"] == "same"),
                "rt_other": mean(r for r in kept if r["flankers"] == "other"),
            }
        )
        survey.append({"id": p, "age": rng.randint(18, 60), "bdi": rng.randint(0, 40)})
    write_csv(FIXTURES / "flanker" / "means.csv", means)
    write_csv(FIXTURES / "flanker" / "survey.csv", survey)
    write_csv(
        FIXTURES / "flanker" / "norms.csv",
        [{"word": f"w{k}", "row": k, "frequency": rng.randint(1, 900)} for k in range(1, 61)],
    )
    (FIXTURES / "flanker" / "analysis.R").write_text(
        "d <- d |> group_by(participant) |> filter(abs(scale(rt)) < 2.5)\n"
    )


if __name__ == "__main__":
    stroop()
    correct_trials()
    effects()
    cueing()
    blocks()
    flanker()
    bounds()
    long_break()
