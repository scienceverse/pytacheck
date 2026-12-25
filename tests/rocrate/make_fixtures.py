"""Write the fixture folders of tests/rocrate/fixtures (run once; the files are checked in).

    uv run python tests/rocrate/make_fixtures.py

Each folder stands for one situation of test-repo-file-metadata.R: a path with a space
(``spaces``), files unpacked from a downloaded archive in the cache (``archive_members``),
columns of every shape (``study``), ordered text and a table without column names
(``survey``), spreadsheets with one and with two tables (``sheets``), and the deposit of an
experiment (``experiment``): the trials, the trials after exclusions, the averages per
participant and the script that computes them. ``unnamed_task`` holds trials that nothing in the
files names.
"""

from __future__ import annotations

import random
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent / "fixtures"


def put(rel: str, text: str) -> None:
    p = HERE / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))


def experiment() -> None:
    rng = random.Random(24)
    trials = []
    for p in range(1, 11):
        own = rng.gauss(520, 50)
        cells = ["congruent", "incongruent"] * 20
        rng.shuffle(cells)
        for k, cell in enumerate(cells, 1):
            rt = round(own + 70 * (cell == "incongruent") + rng.gauss(0, 60))
            # a trial in forty is slow, and one in ten is wrong
            rt = rng.randint(1600, 2400) if rng.random() < 1 / 40 else rt
            trials.append((p, k, cell, rt, int(rng.random() > 0.1)))
    head = "participant,trial,congruency,rt,correct\n"

    def table(rows: list[tuple[int, int, str, int, int]]) -> str:
        return head + "".join(",".join(map(str, r)) + "\n" for r in rows)

    kept = [t for t in trials if 200 < t[3] < 1500 and t[4] == 1]
    put("experiment/data/flanker_raw.csv", table(trials))
    put("experiment/data/flanker_clean.csv", table(kept))
    lines = ["participant,rt_congruent,rt_incongruent,age"]
    for p in range(1, 11):
        means = [
            [t[3] for t in kept if t[0] == p and t[2] == cell]
            for cell in ("congruent", "incongruent")
        ]
        lines.append(
            f"{p}," + ",".join(f"{sum(m) / len(m):.2f}" for m in means) + f",{rng.randint(18, 40)}"
        )
    put("experiment/results/participant means.csv", "\n".join(lines) + "\n")
    put(
        "experiment/analysis.R",
        'd <- read.csv("data/flanker_raw.csv")\n'
        "d <- subset(d, rt > 200 & rt < 1500 & correct == 1)\n"
        "m <- tapply(d$rt, list(d$participant, d$congruency), mean)\n"
        'write.csv(m, "results/participant means.csv")\n',
    )
    # files whose names say nothing, of three participants
    for p in range(1, 4):
        put(f"unnamed_task/s{p}.csv", table([t for t in trials if t[0] == p]))
    put("experiment/README.md", "# Data of a flanker experiment\n\nTrials, means and script.\n")


def main() -> None:
    if HERE.exists():
        shutil.rmtree(HERE)
    put("spaces/my data/file one.csv", '"a","b"\n1,"x"\n2,"y"\n3,"z"\n')

    scores = "".join(f"{i},{i if i < 12 else 'NA'}\n" for i in range(1, 13))
    put(
        "archive_members/.archive_members/download-1.contents/project/scores.csv",
        '"id","score"\n' + scores,
    )
    put("archive_members/.archive_members/download-1.contents/project/analysis.R", "x <- 1\n")

    rng = random.Random(2)
    words = ["this", "study", "was", "long", "and", "rather", "interesting", "to", "do"]
    lines = ['"pid","sex","children","score","comment"']
    for i in range(1, 61):
        sex = rng.choices(["female", "male", "other"], weights=[0.5, 0.4, 0.1])[0]
        comment = " ".join(rng.choice(words) for _ in range(12))
        lines.append(
            f'"P{i:03d}","{sex}",{rng.randint(0, 4)},{round(rng.gauss(0, 1), 2)},"{comment}"'
        )
    put("study/data/study.csv", "\n".join(lines) + "\n")

    rng = random.Random(4)
    lines = ['"pid","age_group","agree","colour"']
    for i in range(1, 61):
        lines.append(
            f'"P{i:03d}","{rng.choice(["18-25", "26-35", "36-50", "65+"])}",'
            f'"{rng.choice(["Strongly disagree", "Disagree", "Agree", "Strongly agree", "Prefer not to say"])}",'
            f'"{rng.choice(["red", "green", "blue"])}"'
        )
    put("survey/data/survey.csv", "\n".join(lines) + "\n")
    matrix = "\n".join(
        ",".join(f"{round(rng.gauss(0, 1), 3)}" for _ in range(4)) for _ in range(60)
    )
    put("survey/data/matrix.csv", matrix + "\n")
    experiment()

    import openpyxl

    (HERE / "sheets" / "data").mkdir(parents=True)
    wb = openpyxl.Workbook()
    young = wb.active
    young.title = "young"
    young.append(["id", "score"])
    for r in [(1, 4), (2, 5), (3, 6)]:
        young.append(list(r))
    old = wb.create_sheet("old")
    old.append(["id", "score"])
    for r in [(4, 17), (5, 18), (6, 19), (7, 20)]:
        old.append(list(r))
    wb.save(HERE / "sheets" / "data" / "scores.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet 1"
    ws.append(["rt"])
    ws.append([500])
    ws.append([510])
    wb.save(HERE / "sheets" / "data" / "one.xlsx")


if __name__ == "__main__":
    main()
