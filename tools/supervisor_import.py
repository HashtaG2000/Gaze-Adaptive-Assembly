"""Convert the supervisor's instruction files into app files (base set + level ladder).

    .venv\\Scripts\\python -m tools.supervisor_import            # check: compare with the existing files
    .venv\\Scripts\\python -m tools.supervisor_import --write    # write missing files
    .venv\\Scripts\\python -m tools.supervisor_import --write --overwrite

Source: media/Anleitung Studie Statisch.JSON (task A) and media/Anleitung Studie Adaptiv.JSON (task B),
three workflows each ("Level 1" .. "Level 3"). Their media must already be imported into
data/media/study/ (parts/, task_a/, task_b/).

    supervisor Level 1 -> data/instruction_sets/<id>.json   app level 0: pick and place as separate steps
    supervisor Level 2 -> data/ladders/<id>.json  levels[0]  app level 1: pick + place in one step
    supervisor Level 3 -> data/ladders/<id>.json  levels[1]  app level 2: one step per layer

Texts are translated 1:1 from German (participant screens are English). The final "Fertig" step is
left out (not a pick/place step, its image is missing; the app has its own end screen). Media and
expected times are taken from the source; the level-1 version has no video, like the source.

Corrections of errors in the source, each checked against the board photo of that step:
    task B, step 8, Level 1:  columns 3-4 -> 5-6     (Level 2 text and photo: 5-6)
    task B, step 10, Level 1: columns 7-80 -> 7-8    (typo)
    task A, step 9, Level 2:  "gelben" (yellow) -> green  (Level 1 part image and photo: green 2x4)
Layers: the source lists each layer's part numbers as a set (a part used twice is listed once); the
layer's steps are the next bricks in assembly order whose part number is in that set, and together
they must use every listed part (checked against the layer photos: task A layer 1 = bricks 1-6,
task B layer 1 = bricks 1-5).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.loop.ladder import LadderFile, ladder_errors   # noqa: E402
from app.models import InstructionSet                    # noqa: E402
from app.models.instruction import base_structure_errors  # noqa: E402

TASKS = {   # task -> (source file, set id, title, position photo prefix, video prefix)
    "A": ("media/Anleitung Studie Statisch.JSON", "duplo_task_a", "Duplo Task A", "Studie_A", "AV"),
    "B": ("media/Anleitung Studie Adaptiv.JSON", "duplo_task_b", "Duplo Task B", "Studie_B", "Bv"),
}
COLOURS = {"roten": "red", "gelben": "yellow", "blauen": "blue", "grünen": "green"}
POSITION_FIX = {("B", 8): ("5-6", "5-6"), ("B", 10): ("1-4", "7-8")}      # (task, brick no.) -> (rows, cols)
COLOUR_FIX = {("A", 9): "green"}                                           # level-2 text colour
BS = chr(92)


def plain(rtf: str) -> str:
    """Text of the source's RTF snippet (one paragraph, cp1252 escapes)."""
    s = " ".join(re.findall(re.escape(BS) + r"ltrch ([^}]*)\}", rtf or ""))
    return re.sub(re.escape(BS) + r"'([0-9a-f]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252"), s).strip()


def _workflows(src: Path) -> dict[str, list[dict[str, Any]]]:
    data = json.loads(src.read_text(encoding="utf-8-sig"))
    return {w["Level"]: w["Steps"] for w in data["Workflows"]}


def _bricks(steps: list[dict[str, Any]], task: str) -> list[dict[str, Any]]:
    """Level 1: one brick per pick + place pair -> colour, size, part no., rows, cols, media."""
    bricks, cur = [], None
    for s in steps:
        text = plain(s["Text"])
        pick = re.fullmatch(r"Nehme 1 (\w+) (\dx\d) Stein aus der angeleuchteten Box\.", text)
        place = re.fullmatch(r"Platziere den Stein auf Reihe ([\d-]+) und Spalte ([\d-]+)\.", text)
        if pick:
            cur = {"colour": COLOURS[pick.group(1)], "size": pick.group(2), "part_no": s["PartList"],
                   "part_image": f"study/parts/{s['MediaFileA']}", "pick_s": float(s["ExpectedCompletionTime"])}
        elif place and cur is not None:
            n = len(bricks) + 1
            rows, cols = POSITION_FIX.get((task, n), (place.group(1), place.group(2)))
            cur.update(rows=rows, cols=cols, place_s=float(s["ExpectedCompletionTime"]), n=n)
            bricks.append(cur)
            cur = None
        elif not text.startswith("Fertig"):
            raise ValueError(f"task {task} level 1: unexpected step text {text!r}")
    return bricks


def build(task: str) -> tuple[InstructionSet, LadderFile]:
    src, sid, title, photo, video = TASKS[task]
    wf = _workflows(PROJECT_ROOT / src)
    bricks = _bricks(wf["1"], task)
    folder = f"study/task_{task.lower()}"
    pos_img = {b["n"]: f"{folder}/{photo}{b['n']}.png" for b in bricks}

    # app level 0 (supervisor Level 1)
    steps: list[dict[str, Any]] = []
    for b in bricks:
        part = f"{b['colour']}_{b['size']}"
        steps.append(dict(index=len(steps), type="pick", text=f"Take 1 {b['colour']} {b['size']} brick from the lit box.",
                          media=[dict(type="image", path=b["part_image"], role="part")],
                          expected_time_s=b["pick_s"], part_id=part, position_ids=[],
                          reference_image=pos_img.get(b["n"] - 1)))
        steps.append(dict(index=len(steps), type="place", text=f"Place the brick on rows {b['rows']} and columns {b['cols']}.",
                          media=[dict(type="image", path=pos_img[b["n"]], role="position"),
                                 dict(type="video", path=f"{folder}/{video}{b['n']}.mp4", role="method")],
                          expected_time_s=b["place_s"], part_id=part, position_ids=[f"P{b['n']:02d}"],
                          reference_image=pos_img[b["n"]]))
    base = InstructionSet.model_validate(dict(id=sid, title=title, version_level=0, steps=steps))
    errs = base_structure_errors(base)
    if errs:
        raise ValueError(f"task {task}: {errs}")

    # app level 1 (supervisor Level 2): must describe the same bricks as Level 1
    combined = []
    level2 = [s for s in wf["2"] if not plain(s["Text"]).startswith("Fertig")]
    if len(level2) != len(bricks):
        raise ValueError(f"task {task} level 2: {len(level2)} steps for {len(bricks)} bricks")
    for b, s in zip(bricks, level2):
        m = re.fullmatch(r"Nehme 1 (\w+) (\dx\d) Stein und platziere ihn auf Reihe ([\d-]+) und Spalte ([\d-]+)\.",
                         plain(s["Text"]))
        if not m:
            raise ValueError(f"task {task} level 2, brick {b['n']}: unexpected text {plain(s['Text'])!r}")
        colour = COLOUR_FIX.get((task, b["n"]), COLOURS[m.group(1)])
        if (colour, m.group(2), m.group(3), m.group(4), s["PartList"]) != \
                (b["colour"], b["size"], b["rows"], b["cols"], b["part_no"]):
            raise ValueError(f"task {task} level 2, brick {b['n']} differs from level 1: {plain(s['Text'])!r}")
        combined.append(dict(index=len(combined), type="pick_place",
                             text=f"Take 1 {colour} {b['size']} brick and place it on rows {b['rows']} "
                                  f"and columns {b['cols']}.",
                             media=[dict(type="image", path=b["part_image"], role="part"),
                                    dict(type="image", path=pos_img[b["n"]], role="position")],
                             expected_time_s=float(s["ExpectedCompletionTime"]), part_id=f"{colour}_{b['size']}",
                             position_ids=[f"P{b['n']:02d}"], covers=[2 * b["n"] - 2, 2 * b["n"] - 1],
                             reference_image=pos_img[b["n"]]))

    # app level 2 (supervisor Level 3): one step per layer
    layers, used = [], 0
    for s in wf["3"]:
        text = plain(s["Text"])
        if text.startswith("Fertig"):
            continue
        m = re.fullmatch(r"Nehme und platziere die Bausteine der (\d)\.\s*Ebene\.", text)
        if not m:
            raise ValueError(f"task {task} level 3: unexpected text {text!r}")
        want = set(s["PartList"].split(","))
        group: list[dict[str, Any]] = []
        while used < len(bricks) and bricks[used]["part_no"] in want:   # a part may occur twice in a layer
            group.append(bricks[used])
            used += 1
        if {g["part_no"] for g in group} != want:
            raise ValueError(f"task {task} layer {m.group(1)}: parts {sorted(want)} not found in assembly order")
        n = int(m.group(1))
        image = f"{folder}/{photo}_Ebene_{n}.png"
        layers.append(dict(index=len(layers), type="group", text=f"Take and place the bricks of layer {n}.",
                           media=[dict(type="image", path=image, role="position")],
                           expected_time_s=float(s["ExpectedCompletionTime"]), part_id=f"layer_{n}",
                           quantity=len(group), position_ids=[f"P{g['n']:02d}" for g in group],
                           covers=list(range(2 * group[0]["n"] - 2, 2 * group[-1]["n"])), reference_image=image))
    if used != len(bricks):
        raise ValueError(f"task {task}: the layers cover {used} of {len(bricks)} bricks")

    ladder = LadderFile(base_id=sid, source=Path(src).name, levels=[
        InstructionSet.model_validate(dict(id=sid, title=title, version_level=1, steps=combined)),
        InstructionSet.model_validate(dict(id=sid, title=title, version_level=2, steps=layers)),
    ])
    errs = ladder_errors([base] + ladder.levels)
    if errs:
        raise ValueError(f"task {task} ladder: {errs}")
    return base, ladder


def main(argv: list[str]) -> int:
    write, overwrite = "--write" in argv, "--overwrite" in argv
    for task, (_src, sid, *_rest) in TASKS.items():
        base, ladder = build(task)
        targets = [(PROJECT_ROOT / "data/instruction_sets" / f"{sid}.json", base),
                   (PROJECT_ROOT / "data/ladders" / f"{sid}.json", ladder)]
        for path, model in targets:
            text = model.model_dump_json(indent=2)
            # compared by content (a file written before a new optional field existed is still "same")
            state = "missing" if not path.exists() else (
                "same" if type(model).model_validate_json(path.read_text(encoding="utf-8")) == model else "DIFFERENT")
            if write and (state == "missing" or (state == "DIFFERENT" and overwrite)):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text + "\n", encoding="utf-8")
                state += " -> written"
            print(f"task {task}: {path.relative_to(PROJECT_ROOT)}: {state}")
        print(f"   levels (steps): {[base.n_steps] + [v.n_steps for v in ladder.levels]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
