#!/usr/bin/env python3
"""Shared schema corpus for the Python front end and the editor's TypeScript port.

For every ``*.sf`` file under ``valid/`` and ``invalid/`` this script writes, next to it:

* ``NAME.ast.json``  -- the syntax tree from ``struct_frame.schema.parser.parse_text``;
* ``NAME.diag.json`` -- every diagnostic: the parser's, then (when the file has no syntax
  errors, as in the compiler) the ones lowering reports (``struct_frame.schema.lower``).

The Python front end is the reference. ``editors/vscode/server/src/__tests__/sfparse.test.ts``
runs the TypeScript parser over the same files and compares the output exactly; which
diagnostic codes the TypeScript side reports is listed in ``editors/vscode/server/src/sfparse/README.md``.

``valid/repo/`` holds copies of every schema in the repository (``REPO_SCHEMAS``), at their
repository paths so their imports keep working. ``--write`` refreshes the copies;
``--check`` fails when a copy is stale or an expected file is out of date.

    PYTHONPATH=src python tests/schema_corpus/generate.py --write
    PYTHONPATH=src python tests/schema_corpus/generate.py --check

``legacy/`` belongs to ``struct-frame migrate`` and is not touched here.
"""

import argparse
import contextlib
import dataclasses
import io
import json
import math
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from struct_frame import generate as gen  # noqa: E402
from struct_frame.schema import ast  # noqa: E402
from struct_frame.schema.diagnostics import Position  # noqa: E402
from struct_frame.schema.lexer import Token  # noqa: E402
from struct_frame.schema.lower import lower_file  # noqa: E402
from struct_frame.schema.parser import parse_text  # noqa: E402

VALID = HERE / "valid"
INVALID = HERE / "invalid"
REPO_COPIES = VALID / "repo"

# Every schema in the repository that the compiler accepts (globs relative to the root).
REPO_SCHEMAS = [
    "examples/**/*.sf",
    "tests/proto/*.sf",
    "tests/benchmarks/schema/*.sf",
    "tests/docs/schemas/*.sf",
    "src/struct_frame/builtin/*.sf",
    "editors/vscode/examples/example.sf",
    "editors/vscode/examples/fixture-imports.sf",
]


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def _float(value):
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    return value


def to_json(obj):
    """The syntax tree as plain JSON data: every node carries its class name in ``node``."""
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, Position):
        return {"line": obj.line, "col": obj.col}
    if isinstance(obj, Token):
        return {"text": obj.text, "pos": to_json(obj.pos), "doc": obj.doc, "inline": obj.inline,
                "end_line": obj.end_line, "ir_text": obj.ir_text}
    if isinstance(obj, list):
        return [to_json(x) for x in obj]
    if isinstance(obj, float):
        return _float(obj)
    if isinstance(obj, int):
        return obj
    if dataclasses.is_dataclass(obj):
        out = {}
        if not isinstance(obj, ast.Comments):
            out["node"] = type(obj).__name__
        for f in dataclasses.fields(obj):
            value = getattr(obj, f.name)
            if isinstance(obj, ast.IntLit) and f.name == "value":
                out[f.name] = str(value)    # exact, also beyond 2**53
            else:
                out[f.name] = to_json(value)
        # Set by the parser for the formatter (blank line before a declaration).
        for extra in ("blank_before", "ext_blank_before"):
            if hasattr(obj, extra):
                out[extra] = bool(getattr(obj, extra))
        return out
    raise TypeError(f"cannot serialize {type(obj).__name__}")


def _diag(d, stage):
    return {"stage": stage, "code": d.code, "severity": d.severity, "message": d.message,
            "line": d.line, "col": d.col, "length": d.length, "hint": d.hint}


def analyse(path):
    """(ast json, diagnostics json) for one schema file."""
    text = path.read_text(encoding="utf-8")
    tree, sink = parse_text(text, None)
    diags = [_diag(d, "parse") for d in sink.diagnostics]
    if not sink.errors and tree.package is not None:
        parsed = len(sink.diagnostics)
        abs_path = str(path.resolve())
        gen.reset_parse_state()
        gen.processed_file.append(abs_path)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                lower_file(tree, sink, str(path), abs_path, os.path.dirname(abs_path), None, gen)
        finally:
            gen.reset_parse_state()
        diags += [_diag(d, "lower") for d in sink.diagnostics[parsed:]]
    return to_json(tree), diags


def render(data):
    return json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------------------
# The corpus
# ---------------------------------------------------------------------------

def repo_sources():
    found = set()
    for pattern in REPO_SCHEMAS:
        found.update(p for p in REPO_ROOT.glob(pattern) if p.is_file())
    return sorted(found)


def expected_files():
    """{path: text} of every file this script owns (repo copies and json outputs)."""
    out = {}
    for src in repo_sources():
        rel = src.relative_to(REPO_ROOT)
        out[REPO_COPIES / rel] = src.read_text(encoding="utf-8")
    sources = set(out)
    for base in (VALID, INVALID):
        if base.is_dir():
            sources.update(p for p in base.rglob("*.sf") if not p.is_relative_to(REPO_COPIES))
    return out, sorted(sources)


def build(sources, copies):
    """Outputs for *sources*; repo copies are analysed from their (expected) text."""
    out = {}
    problems = []
    for sf in sources:
        if sf in copies and (not sf.exists() or sf.read_text(encoding="utf-8") != copies[sf]):
            # Analyse the source the copy is made from (the copy may be stale).
            src = REPO_ROOT / sf.relative_to(REPO_COPIES)
            tree, diags = analyse(src)
        else:
            tree, diags = analyse(sf)
        errors = [d for d in diags if d["severity"] == "error"]
        valid = sf.is_relative_to(VALID)
        if valid and errors:
            problems.append(f"{sf.relative_to(HERE)}: a valid case has errors: "
                            + "; ".join(f"{d['code']} {d['message']}" for d in errors))
        if not valid and not diags:
            problems.append(f"{sf.relative_to(HERE)}: an invalid case has no diagnostics")
        stem = sf.with_suffix("")
        out[stem.with_name(stem.name + ".ast.json")] = render(tree)
        out[stem.with_name(stem.name + ".diag.json")] = render(diags)
    return out, problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="refresh copies and expected files")
    mode.add_argument("--check", action="store_true", help="exit 1 if anything is out of date")
    args = ap.parse_args(argv)

    copies, sources = expected_files()
    outputs, problems = build(sources, copies)
    wanted = {**copies, **outputs}

    # Files under valid/repo that no longer correspond to a repository schema.
    stale = []
    if REPO_COPIES.is_dir():
        for p in REPO_COPIES.rglob("*"):
            if p.is_file() and p not in wanted:
                stale.append(p)
    for base in (VALID, INVALID):
        if base.is_dir():
            for p in base.rglob("*.json"):
                if p not in wanted:
                    stale.append(p)

    if args.write:
        for p in stale:
            p.unlink()
        for p, text in sorted(wanted.items()):
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists() or p.read_text(encoding="utf-8") != text:
                with open(p, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)
        for msg in problems:
            print(f"error: {msg}", file=sys.stderr)
        print(f"schema corpus: {len(sources)} schemas")
        return 1 if problems else 0

    bad = [f"{p.relative_to(HERE)} is stale" for p in stale]
    for p, text in sorted(wanted.items()):
        if not p.exists():
            bad.append(f"{p.relative_to(HERE)} is missing")
        elif p.read_text(encoding="utf-8") != text:
            bad.append(f"{p.relative_to(HERE)} is out of date")
    for msg in bad + problems:
        print(f"error: {msg}", file=sys.stderr)
    if bad or problems:
        print("Run: PYTHONPATH=src python tests/schema_corpus/generate.py --write", file=sys.stderr)
        return 1
    print(f"schema corpus is up to date ({len(sources)} schemas)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
