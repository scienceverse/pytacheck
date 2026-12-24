"""Writes the deposits in ``fixtures/``: made-up trials in the forms that experiment programs and
authors save them in.

Run it from the repository root: ``python tests/datacheck_tasks/make_fixtures.py`` and then
``Rscript tests/datacheck_tasks/make_fixtures.R`` (the files that R saves). The numbers come from
fixed seeds, so the text files are the same each time.
"""

from __future__ import annotations

import csv
import json
import random
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

FIXTURES = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "fixtures"
Row = dict[str, Any]


def write_table(
    path: Path, rows: list[Row], sep: str = ",", above: str = "", encoding: str = "utf-8"
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    names = list(dict.fromkeys(name for r in rows for name in r))
    with path.open("w", newline="", encoding=encoding) as f:
        f.write(above)
        out = csv.DictWriter(f, fieldnames=names, lineterminator="\n", delimiter=sep)
        out.writeheader()
        out.writerows(rows)


def trials(
    rng: random.Random,
    n: int,
    levels: Iterable[str] = ("congruent", "incongruent"),
    effect: float = 60,
    share: float = 0.9,
) -> list[tuple[str, float, bool]]:
    """n trials of one participant: the condition, the response time and whether it was right."""
    own = rng.gauss(560, 60)
    levels = list(levels)
    cells = (levels * (n // len(levels) + 1))[:n]
    rng.shuffle(cells)
    slower = {level: k * effect for k, level in enumerate(levels)}
    return [
        (c, round(max(own + slower[c] + rng.gauss(0, 50), 215), 1), rng.random() < share)
        for c in cells
    ]


def jspsych() -> None:
    """One .csv per participant: a page of instructions, 4 practice trials and 40 trials. The third
    participant makes no error."""
    rng = random.Random(1)
    for p in range(1, 13):
        rows: list[Row] = [
            {"rt": 2800 + p, "stimulus": "<p>Welcome</p>", "response": "", "trial_type": "html-button-response",
             "trial_index": 0, "time_elapsed": 2800 + p, "internal_node_id": "0.0-0.0", "phase": "instructions"},
        ]  # fmt: skip
        clock = 2800.0
        for k, (cond, rt, right) in enumerate(trials(rng, 44, share=1 if p == 3 else 0.9), 1):
            clock += rt + 500
            key = "f" if k % 2 else "j"
            rows.append(
                {"rt": rt, "stimulus": f"<p style='color:red'>WORD {k % 4}</p>",
                 "response": key if right else "j" if key == "f" else "f", "trial_type": "html-keyboard-response",
                 "trial_index": k, "time_elapsed": round(clock), "internal_node_id": f"0.0-1.0-0.{k}",
                 "phase": "practice" if k <= 4 else "test", "congruency": cond,
                 "correct": "true" if right else "false"}
            )  # fmt: skip
        write_table(FIXTURES / "jspsych" / f"stroop_{p:03d}.csv", rows)
    write_table(
        FIXTURES / "jspsych" / "demographics.csv", [{"id": p, "age": 20 + p} for p in range(1, 13)]
    )


def inquisit() -> None:
    """All participants in one .iqdat file, and the file of another task with the version lines that
    Inquisit 3 writes between the rows."""
    rng = random.Random(2)
    rows: list[Row] = []
    for p in range(1, 11):
        for k, (cond, rt, right) in enumerate(trials(rng, 30, ("go", "go", "nogo"), 0), 1):
            rows.append(
                {"date": "2024-01-01", "time": "12:00", "subject": p, "blockcode": "practice" if k <= 6 else "test",
                 "blocknum": 1 if k <= 6 else 2, "trialcode": cond, "trialnum": k,
                 "response": 57 if (cond == "go") == right else 0, "correct": int(right), "latency": round(rt),
                 "stimulusitem1": "X" if cond == "go" else "O"}
            )  # fmt: skip
    write_table(FIXTURES / "inquisit" / "gonogo_raw.iqdat", rows, "\t")
    lines = ["date\ttime\tsubject\ttrialcode\tblocknum\ttrialnum\tresponse\tcorrect\tlatency"]
    for p in range(101, 107):
        lines.append("Inq.3.0.2.0")
        lines += [
            f"051710\t12:32\t{p}\t{cond}\t1\t{k}\t{23 if right else 36}\t{int(right)}\t{round(rt)}"
            for k, (cond, rt, right) in enumerate(
                trials(rng, 24, ("compatible", "incompatible")), 1
            )
        ]
    (FIXTURES / "inquisit" / "iat.dat").write_text("\n".join(lines) + "\n", "utf-8")


PSYEXP = """<?xml version="1.0" ?>
<PsychoPy2experiment encoding="utf-8" version="2026.1.1">
<Settings><Param val="gaze" valType="str" updates="None" name="expName"/></Settings>
<Routines/>
<Flow>
<LoopInitiator loopType="TrialHandler" name="trials">
<Param name="conditions" updates="None" val="[{'validity': 'valid', 'corrAns': 'f'}, {'validity': 'invalid', 'corrAns': 'j'}]" valType="str"/>
<Param name="conditionsFile" updates="None" val="conditions.xlsx" valType="file"/>
<Param name="isTrials" updates="None" val="True" valType="bool"/>
<Param name="nReps" updates="None" val="20" valType="num"/>
</LoopInitiator>
</Flow>
</PsychoPy2experiment>
"""  # fmt: skip


def psychopy() -> None:
    """The files of a session per participant with their time stamps: the .csv with every trial and a
    file of the loop; two loops (trials and rating questions) and the program."""
    rng = random.Random(3)
    folder = FIXTURES / "psychopy"
    for p, who in enumerate(("anna", "ben", "cleo", "dev", "eva", "finn"), 1):
        common = {"participant": who, "session": "001", "date": f"2026-03-0{p}_15h07.09.142", "expName": "gaze",
                  "psychopyVersion": "2026.1.1", "frameRate": 60.01}  # fmt: skip
        rows: list[Row] = []
        for k, (cond, rt, right) in enumerate(trials(rng, 40, ("valid", "invalid"))):
            rows.append(
                {"validity": cond, "trials.thisRepN": k // 2, "trials.thisN": k, "trials.thisIndex": k % 2,
                 "key_resp.keys": "f" if right else "j", "key_resp.corr": int(right),
                 "key_resp.rt": round(rt / 1000, 4), "key_resp.started": round(2 + k * 1.7, 3)}
            )  # fmt: skip
        for k in range(10):
            rows.append(
                {"questions.thisRepN": 0, "questions.thisN": k, "questions.thisIndex": k,
                 "slider.response": rng.randint(1, 7), "slider.rt": round(rng.uniform(1.5, 4), 4)}
            )  # fmt: skip
        stem = f"{who}_gaze_2026-03-0{p}_15h07.09.142"
        write_table(folder / "data" / f"{stem}.csv", [{**r, **common} for r in rows])
        write_table(folder / "data" / f"{stem}_trials.csv", [{**r, **common} for r in rows[:40]])
    (folder / "gaze.psyexp").write_text(PSYEXP, "utf-8")


def eprime() -> None:
    """E-Prime text files (one per participant, UTF-16), and the merged table of another experiment as
    E-DataAid writes it (UTF-16, with the name of the file in the line above the names of the
    columns), also saved as .csv below a note."""
    rng = random.Random(4)
    folder = FIXTURES / "eprime"
    folder.mkdir(parents=True, exist_ok=True)
    for p in range(1, 7):
        lines = ["*** Header Start ***", "VersionPersist: 1", "Experiment: Flanker", f"Subject: {p}", "Session: 1",
                 "*** Header End ***"]  # fmt: skip
        for k, (cond, rt, right) in enumerate(trials(rng, 30), 1):
            lines += ["Level: 3", "\t*** LogFrame Start ***", "\tProcedure: TrialProc", f"\tTrialList: {k}",
                      f"\tFlankerType: {cond}", f"\tTarget.ACC: {int(right)}", f"\tTarget.RT: {round(rt)}",
                      f"\tTarget.RESP: {'f' if right else 'j'}", "\t*** LogFrame End ***"]  # fmt: skip
        (folder / f"Flanker-{p}-1.txt").write_text("\r\n".join(lines) + "\r\n", "utf-16")
    rows: list[Row] = [
        {"ExperimentName": "Simon", "Subject": p, "Session": 1, "Trial": k, "Procedure[Trial]": "TrialProc",
         "Side": cond, "Stim.ACC": int(right), "Stim.RESP": "f" if right else "j", "Stim.RT": round(rt)}
        for p in range(1, 9)
        for k, (cond, rt, right) in enumerate(trials(rng, 32, ("same side", "other side")), 1)
    ]  # fmt: skip
    above = "C:\\data\\Simon_merged.emrg2\n"
    write_table(folder / "merged" / "Simon_merged.txt", rows, "\t", above, "utf-16")
    write_table(folder / "note" / "simon.csv", rows, above="All participants\n\n")


def gorilla() -> None:
    """Gorilla writes a row per event of a screen."""
    rng = random.Random(5)
    rows: list[Row] = []
    for p in range(1, 9):
        who = {
            "Participant Public ID": f"BLIND{p}",
            "Participant Private ID": 5000 + p,
            "Task Name": "Dot probe",
        }
        rows.append({**who, "Trial Number": "BEGIN TASK"})
        for k, (cond, rt, right) in enumerate(trials(rng, 32, ("threat", "neutral")), 1):
            screen = {**who, "Trial Number": k, "display": "trial", "cue": cond}
            rows += [
                {**screen, "Zone Type": "fixation", "Reaction Time": 500.1},
                {**screen, "Zone Type": "response_keyboard", "Reaction Time": rt, "Response": "f" if right else "j",
                 "Correct": int(right)},
            ]  # fmt: skip
        rows.append({**who, "Trial Number": "END TASK"})
    write_table(FIXTURES / "gorilla" / "data_exp_1234-v5_task-abcd.csv", rows)


def opensesame() -> None:
    """OpenSesame files in which the participant number was left at its default."""
    rng = random.Random(6)
    for p in range(1, 9):
        rows: list[Row] = [
            {"subject_nr": 1 if p == 1 else 0, "count_trial": k, "practice": "yes" if k < 5 else "no", "Target": cond,
             "correct_keyboard_response": int(right), "response_time_keyboard_response": round(rt),
             "response": "z" if right else "m"}
            for k, (cond, rt, right) in enumerate(trials(rng, 35, ("prime", "control")))
        ]  # fmt: skip
        write_table(FIXTURES / "opensesame" / f"subject-{p}.csv", rows)


def bids() -> None:
    """A folder per participant, with the files of two tasks named as BIDS names them."""
    rng = random.Random(7)
    for p in ("01", "02", "03", "04"):
        for task, levels in (("risk", ("safe", "risky")), ("ambiguity", ("known", "unknown"))):
            rows: list[Row] = [
                {"onset": round(2.5 * k, 1), "duration": 2, "trial_type": cond, "response_time": round(rt / 1000, 3),
                 "accuracy": int(right)}
                for k, (cond, rt, right) in enumerate(trials(rng, 24, levels))
            ]  # fmt: skip
            write_table(
                FIXTURES / "bids" / f"sub-{p}" / "beh" / f"sub-{p}_task-{task}_beh.tsv", rows, "\t"
            )


def own_tables() -> None:
    """Tables the authors made: two tasks one after the other in one table; the same participants in a
    second session; a processed table without slow trials; phases of one task; a folder per task."""
    rng = random.Random(8)

    def table(
        people: Iterable[Any], n: int = 24, levels: Iterable[str] = ("match", "mismatch")
    ) -> list[Row]:
        return [
            {"participant": p, "trial": k, "condition": cond, "rt": rt, "correct": int(right)}
            for p in people
            for k, (cond, rt, right) in enumerate(trials(rng, n, levels), 1)
        ]

    people = [f"p{p:02d}" for p in range(1, 13)]
    two = [{**r, "task": task} for p in people[:8] for task in ("wm", "ltm") for r in table([p])]
    write_table(FIXTURES / "own" / "tasks" / "memory.csv", two)
    write_table(FIXTURES / "own" / "sessions" / "search_session1.csv", table(people))
    write_table(FIXTURES / "own" / "sessions" / "search_session2.csv", table(people))
    raw = table(people)
    write_table(FIXTURES / "own" / "versions" / "raw" / "all.csv", raw)
    kept = [r for r in raw if r["rt"] < 750 and r["participant"] != "p12"]
    write_table(FIXTURES / "own" / "versions" / "processed" / "no_outliers.csv", kept, "\t")
    write_table(FIXTURES / "own" / "versions" / "copy" / "all.tsv", raw, "\t")
    phases = [
        {**r, "phase": "learning" if r["trial"] <= 24 else "test"} for r in table(people[:8], 48)
    ]
    write_table(FIXTURES / "own" / "phases" / "category_learning.csv", phases)
    for task in ("Ospan", "Cspan"):
        for p in range(1, 7):
            rows = [{k: v for k, v in r.items() if k != "participant"} for r in table([p], 20)]
            write_table(FIXTURES / "own" / "folders" / task / "Data" / f"{p}.csv", rows)
    # (as write.table() of R writes it: spaces between the columns and a name of each row)
    lines = ['"subject" "congruency" "RT" "ACC"']
    lines += [
        f'"{k}" {r["participant"][1:]} "{r["condition"]}" {r["rt"]} {r["correct"]}'
        for k, r in enumerate(table(people[:6]), 1)
    ]
    (FIXTURES / "own" / "spaces").mkdir(parents=True, exist_ok=True)
    (FIXTURES / "own" / "spaces" / "eriksen.txt").write_text("\n".join(lines) + "\n", "utf-8")


def jatos() -> None:
    """JATOS saves the trials of a participant as an array on one line, and all in one file."""
    rng = random.Random(9)
    lines = [
        json.dumps(
            [
                {"subject": f"s{p}", "trial_index": k, "rt": rt, "correct": right, "lexicality": cond,
                 "response": {"key": "f" if right else "j", "choices": ["f", "j"]}}
                for k, (cond, rt, right) in enumerate(trials(rng, 20, ("word", "nonword")))
            ]
        )
        for p in range(1, 9)
    ]  # fmt: skip
    folder = FIXTURES / "jatos"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "jatos_results.txt").write_text("\n".join(lines) + "\n", "utf-8")
    (folder / "package.json").write_text('{"name": "study", "version": "1.0"}\n', "utf-8")


def names() -> None:
    """Names of columns and files that hold another word: a table each."""
    rng = random.Random(10)

    def table(who: str, rt: str, error: str = "correct", extra: Row | None = None) -> list[Row]:
        return [
            {who: p, "condition": cond, rt: round(ms), error: int(right) if error == "correct" else int(not right),
             **(extra or {})}
            for p in range(1, 9)
            for cond, ms, right in trials(rng, 24)
        ]  # fmt: skip

    folder = FIXTURES / "names"
    # (the first trials of all respondents, then their second ones)
    by_trial = table("respondent_id", "rt")
    write_table(
        folder / "respondent" / "priming.csv", [r for k in range(24) for r in by_trial[k::24]]
    )
    write_table(folder / "priming" / "semantic.csv", table("participant", "priming_rt"))
    write_table(folder / "errors" / "simon.csv", table("participant", "rt", "isError"))
    write_table(folder / "bias" / "bias.csv", table("participant", "rt"))
    # (the condition is in "sentiment"; which key was the right one is no condition)
    words = [
        {"participant": r["participant"], "sentiment": "positive" if r["condition"] == "congruent" else "negative",
         "side": "left" if rng.random() < 0.5 else "right", "rt": r["rt"], "correct": r["correct"]}
        for r in table("participant", "rt")
    ]  # fmt: skip
    write_table(folder / "sentiment" / "naming.csv", words)
    # (the kinds of trials that Inquisit names)
    cues = [
        {"subject": r["participant"], "trialcode": "endogenous" if r["condition"] == "congruent" else "exogenous",
         "latency": r["rt"], "correct": r["correct"]}
        for r in table("participant", "rt")
    ]  # fmt: skip
    write_table(folder / "endogenous" / "cueing.csv", cues)
    write_table(folder / "fake_news" / "headlines.csv", table("participant", "rt"))
    demo = table("participant", "rt")
    for k, r in enumerate(demo):
        r["phase"] = "constraint" if k % 24 < 12 else "free"
    write_table(folder / "constraint" / "syntax.csv", demo)
    # files of single participants at the top and in a folder: no name but the folder's
    for p in range(1, 7):
        rows = [{k: v for k, v in r.items() if k != "who"} for r in table("who", "rt")[:24]]
        write_table(folder / "top" / f"{p}.csv", rows)
        rows = [{k: v for k, v in r.items() if k != "who"} for r in table("who", "RT")[:24]]
        write_table(folder / "top" / "flanker" / f"{p}.csv", rows)


def accuracy_only() -> None:
    """A file per participant with right and wrong answers and no response times; several participants
    have the same number of right answers."""
    rng = random.Random(11)
    for p in range(1, 13):
        n_right = 14 + p % 3
        right = [1] * n_right + [0] * (20 - n_right)
        rng.shuffle(right)
        rows: list[Row] = [
            {"word": f"word{k}", "old": "old" if k % 2 else "new", "response": rng.choice("yn"), "correct": r}
            for k, r in enumerate(right, 1)
        ]  # fmt: skip
        write_table(FIXTURES / "accuracy_only" / f"recognition_{p:02d}.csv", rows)


def workbook() -> None:
    """A workbook with a sheet per participant, and one with a sheet per phase."""
    from openpyxl import Workbook

    rng = random.Random(12)
    folder = FIXTURES / "workbook"

    def save(path: Path, sheets: dict[str, list[Row]]) -> None:
        book = Workbook()
        book.remove(book.active)
        for name, rows in sheets.items():
            sheet = book.create_sheet(name)
            sheet.append(list(rows[0]))
            for r in rows:
                sheet.append(list(r.values()))
        path.parent.mkdir(parents=True, exist_ok=True)
        book.save(path)

    def rows(n: int, who: Any = None) -> list[Row]:
        return [
            {
                **({} if who is None else {"participant": who}),
                "side": cond,
                "rt": rt,
                "correct": int(right),
            }
            for cond, rt, right in trials(rng, n, ("left", "right"))
        ]

    save(
        folder / "participants" / "eyetracking_pre.xlsx",
        {f"{p:03d}AB": rows(24) for p in range(1, 7)},
    )
    phases = ("learning", "relearning", "test")
    save(
        folder / "phases" / "motor.xlsx",
        {s: [r for p in range(1, 7) for r in rows(16, p)] for s in phases},
    )


def no_tasks() -> None:
    """Tables with a column that sounds like trials and that hold none."""
    rng = random.Random(13)
    folder = FIXTURES / "no_tasks"
    write_table(
        folder / "means.csv",
        [{"mean_rt": round(rng.uniform(400, 800), 1), "group": "ab"[k % 2]} for k in range(60)],
    )
    write_table(
        folder / "per_participant.csv",
        [
            {"participant": p, "rt": round(rng.uniform(400, 800), 1), "acc": p % 2}
            for p in range(60)
        ],
    )
    write_table(
        folder / "survey.csv",
        [
            {
                "StartDate": k,
                "EndDate": k + 1,
                "Duration (in seconds)": 60 + k % 7,
                "Q1_correct": k % 2,
            }
            for k in range(300)
        ],
    )
    write_table(
        folder / "simulated" / "trials.csv",
        [
            {"participant": k // 20, "rt": round(rng.uniform(400, 800)), "correct": k % 2}
            for k in range(200)
        ],
    )


def no_errors() -> None:
    """A folder per participant; the second participant makes no error."""
    rng = random.Random(14)
    for p in range(1, 6):
        rows: list[Row] = [
            {"condition": cond, "rt": rt, "correct": int(right)}
            for cond, rt, right in trials(rng, 24, share=1 if p == 2 else 0.85)
        ]
        write_table(FIXTURES / "no_errors" / f"p{p}" / "simon" / "trials.csv", rows)


def all_right() -> None:
    """Participants who make no error: the third of six with a file each and no response times, and
    the first of six with a sheet each."""
    from openpyxl import Workbook

    rng = random.Random(18)
    folder = FIXTURES / "all_right"
    for p in range(1, 7):
        rows: list[Row] = [
            {"participant": f"P{p:02d}", "probe": cond, "correct": int(right)}
            for cond, _, right in trials(rng, 20, ("old", "new"), share=1 if p == 3 else 0.75)
        ]
        write_table(folder / "files" / f"recognition_{p:02d}.csv", rows)
    book = Workbook()
    book.remove(book.active)
    for p in range(1, 7):
        sheet = book.create_sheet(f"{p:03d}AB")
        sheet.append(["side", "rt", "correct"])
        for cond, rt, right in trials(rng, 24, ("left", "right"), share=1 if p == 1 else 0.8):
            sheet.append([cond, rt, int(right)])
    (folder / "sheets").mkdir(parents=True, exist_ok=True)
    book.save(folder / "sheets" / "pointing.xlsx")


def visits() -> None:
    """Several files per participant: three sessions in folders below the participant's, two runs as
    BIDS names them, and three blocks in the participant's folder."""
    rng = random.Random(19)
    folder = FIXTURES / "visits"

    def rows(**first: Any) -> list[Row]:
        return [
            {**first, "condition": cond, "rt": rt, "correct": int(right and k != 5)}
            for k, (cond, rt, right) in enumerate(trials(rng, 12))
        ]

    for p in range(1, 5):
        for k in (1, 2, 3):
            path = folder / "sessions" / f"S{p}" / f"session{k}" / "simon.csv"
            write_table(path, rows(participant=p))
            write_table(folder / "blocks" / f"P{p:02d}" / f"block{k}.csv", rows())
        for k in (1, 2):
            name = f"sub-{p:02d}_task-nback_run-{k}_events.tsv"
            write_table(folder / "bids" / f"sub-{p:02d}" / "func" / name, rows(), "\t")


def paths() -> None:
    """Files that name no participant: three sessions of a participant, "1001_s1.csv", and two
    experiments whose participants both start at 1, "exp1_s01.csv"."""
    rng = random.Random(18)

    def rows() -> list[Row]:
        return [
            {"trial": k, "condition": cond, "rt": rt, "correct": int(right and k != 5)}
            for k, (cond, rt, right) in enumerate(trials(rng, 12), 1)
        ]

    folder = FIXTURES / "paths"
    for p in range(1, 5):
        for s in (1, 2, 3):
            write_table(folder / "sessions" / f"{1000 + p}_s{s}.csv", rows())
    for e in (1, 2):
        for p in (1, 2, 3):
            write_table(folder / "experiments" / f"exp{e}_s{p:02d}.csv", rows())


def order() -> None:
    """Four participants with 6 of 12 answers right, in another order."""
    for p, right in enumerate(("111111000000", "000000111111", "101010101010", "110011001100"), 1):
        rows: list[Row] = [
            {"trial": k, "condition": ("a", "b")[k % 2], "correct": int(c)}
            for k, c in enumerate(right, 1)
        ]
        write_table(FIXTURES / "order" / f"memory_{p}.csv", rows)


def thousands() -> None:
    """Response times with a comma for the thousands."""
    rng = random.Random(19)
    rows: list[Row] = [
        {"participant": p, "condition": cond, "rt": f"{round(2 * rt):,}", "correct": int(right)}
        for p in range(1, 7)
        for cond, rt, right in trials(rng, 24)
    ]
    write_table(FIXTURES / "thousands" / "simon.csv", rows)


def unnamed() -> None:
    """A column without a name: the row numbers that pandas writes, counted for each participant."""
    rng = random.Random(15)
    rows: list[Row] = [
        {"": k, "participant": p, "condition": cond, "rt": rt, "correct": int(right)}
        for p in range(1, 7)
        for k, (cond, rt, right) in enumerate(trials(rng, 24))
    ]
    write_table(FIXTURES / "unnamed" / "spaces" / "simon.dat", rows, " ")
    (FIXTURES / "unnamed" / "json").mkdir(parents=True, exist_ok=True)
    (FIXTURES / "unnamed" / "json" / "simon.json").write_text(json.dumps(rows))


def copies() -> None:
    """One table under its name, as the browser names a second download, and as .txt."""
    rng = random.Random(16)
    rows: list[Row] = [
        {"participant": p, "condition": cond, "rt": rt, "correct": int(right)}
        for p in range(1, 7)
        for cond, rt, right in trials(rng, 24)
    ]
    write_table(FIXTURES / "copies" / "simon.csv", rows)
    write_table(FIXTURES / "copies" / "simon (1).csv", rows)
    write_table(FIXTURES / "copies" / "simon.txt", rows, "\t")


def infinite() -> None:
    """The time of a trial without an answer is written as Inf; the answers are not scored."""
    rng = random.Random(17)
    rows: list[Row] = [
        {"participant": p, "condition": cond, "rt": "Inf" if k % 8 == 0 else rt}
        for p in range(1, 7)
        for k, (cond, rt, _) in enumerate(trials(rng, 24))
    ]
    write_table(FIXTURES / "infinite" / "simon.csv", rows)


if __name__ == "__main__":
    for make in (jspsych, inquisit, psychopy, eprime, gorilla, opensesame, bids, own_tables, jatos, names,
                 accuracy_only, workbook, no_tasks, no_errors, all_right, visits, paths, order,
                 thousands, unnamed, copies, infinite):  # fmt: skip
        make()
