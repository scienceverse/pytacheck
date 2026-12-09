"""Write the fixture folders of tests/rocrate/fixtures (run once; the files are checked in).

    uv run python tests/rocrate/make_fixtures.py

Each folder stands for one situation of test-repo-file-metadata.R: a path with a space
(``spaces``), files unpacked from a downloaded archive in the cache (``archive_members``),
columns of every shape (``study``), ordered text and a table without column names
(``survey``), and spreadsheets with one and with two tables (``sheets``).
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
