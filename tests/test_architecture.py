"""The dependency rule: a layer may only import itself and layers further inside.

    common, entities      no knowledge of the app's logic
    nodes                 decision logic: no files, no devices, no windows
    workflows             the session; gets engines, storage and devices handed in (entities/ports.py)
    engines, memory, devices   infrastructure, independent of each other
    ui                    windows
    evals, authoring      tools around the app
    bootstrap, main       plug everything together
"""
import ast

import pytest

from gaze_app.common.paths import PROJECT_ROOT

SRC = PROJECT_ROOT / "src" / "gaze_app"
INNER = {"common", "entities", "nodes"}
INFRA = {"engines", "memory", "devices"}
ALLOWED = {
    "common": {"common"},
    "entities": {"common", "entities"},
    "nodes": INNER,
    "workflows": INNER | {"workflows"},
    "engines": INNER | {"engines"},
    "memory": INNER | {"memory"},
    "devices": INNER | {"devices"},
    "ui": INNER | INFRA | {"workflows", "ui"},
    "evals": INNER | INFRA | {"workflows", "ui", "evals", "bootstrap"},
    "authoring": INNER | INFRA | {"authoring"},
}
NO_FILES_OR_WINDOWS = {"entities", "nodes"}       # only data and logic


def imports(path):
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.ImportFrom) and n.module:
            yield n.module
            if n.module == "gaze_app":
                yield from (f"gaze_app.{a.name}" for a in n.names)
        elif isinstance(n, ast.Import):
            yield from (a.name for a in n.names)


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_imports_only_point_inwards(layer):
    wrong = []
    for py in sorted((SRC / layer).rglob("*.py")):
        for mod in imports(py):
            parts = mod.split(".")
            if parts[0] == "gaze_app" and len(parts) > 1 and parts[1] not in ALLOWED[layer]:
                wrong.append(f"{py.relative_to(SRC)} imports {mod}")
            if layer in NO_FILES_OR_WINDOWS and (parts[0] == "PySide6" or mod == "gaze_app.common.files"):
                wrong.append(f"{py.relative_to(SRC)} imports {mod}")
    assert not wrong, "\n".join(wrong)


def test_every_package_has_a_place():
    packages = {p.name for p in SRC.iterdir() if p.is_dir() and p.name != "__pycache__"}
    assert packages == set(ALLOWED)


def test_no_screen_connects_a_lambda_that_holds_itself():
    """PySide 6.12 can crash (heap corruption) when such an object is destroyed; use a method as the slot."""
    bad = [f"{p.relative_to(SRC)}:{n}" for p in SRC.rglob("*.py")
           for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
           if ".connect(lambda" in line and "self" in line]
    assert not bad


def test_no_event_filter_on_the_whole_application():
    """Qt also calls it from the video threads, where Python code crashes the program (seen 2026-12-29)."""
    bad = [str(p.relative_to(SRC)) for p in SRC.rglob("*.py")
           if "instance().installEventFilter" in p.read_text(encoding="utf-8")]
    assert not bad


def test_no_function_is_defined_twice_in_a_class():
    """The second one silently replaces the first (this hid USB camera errors until 2026-12-29)."""
    bad = []
    for py in SRC.rglob("*.py"):
        for c in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            if isinstance(c, (ast.ClassDef, ast.Module)):
                names = [f.name for f in c.body if isinstance(f, ast.FunctionDef) and not any(
                    isinstance(d, ast.Attribute) and d.attr in ("setter", "deleter") for d in f.decorator_list)]
                bad += [f"{py.relative_to(SRC)}: {n}" for n in set(names) if names.count(n) > 1]
    assert not bad
