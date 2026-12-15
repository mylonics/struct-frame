#!/usr/bin/env python3
"""Lint the code struct-frame generates, in every language.

Generates every schema in the repository (``examples/``, ``tests/proto/``, the VS Code
examples) for all languages and checks the output with each language's own tools:

* Python      ruff, bug-finding rules (pyflakes, syntax, late-bound loop variables, ...)
* TypeScript  ESLint with the repository config, on the generated ``*.structframe.ts``,
              and ``tsc --noEmit`` on each generated package
* JavaScript  the same, on ``*.structframe.js``
* C           every header (through ``structframe_all.h``) with ``-std=c11`` and
              C_WARNINGS (``-Wall -Wextra -Werror -pedantic`` plus ``-Wconversion
              -Wsign-conversion -Wshadow``); each runtime header on its own; and the
              round-trip test code (``--generate_tests``) compiled with ``-O2``, which
              turns on GCC's flow-based checks (out-of-bounds copies, truncated strings)
* C++         the same through ``structframe_all.hpp`` with ``-std=c++20``, the C++ SDK
              headers included (ASIO itself is compiled as a system header)
* Rust        ``cargo clippy`` with rustc warnings and clippy's default lint groups as
              errors, with and without the ``std`` feature (``--no-default-features``)
* C#          ``dotnet build -warnaserror`` with the .NET analyzers at their Recommended level
              (``-p:AnalysisMode=Recommended``)

``--msvc`` instead checks C and C++ with MSVC (``cl /W4 /WX``, run from a Visual Studio
developer prompt): the umbrella headers and each runtime header, as above.

The hand-written runtimes copied next to the generated code are linted where they live
(``ruff``/``mypy`` for Python, ESLint for TypeScript) by ``.github/workflows/lint.yml``;
here only the C, C++, Rust and C# builds include them, because they compile as one unit.

A language whose tool is missing is skipped, unless ``--require`` lists it:

    python tests/lint_generated.py
    python tests/lint_generated.py --require py,ts,js,c,cpp,rust,csharp     # CI
    python tests/lint_generated.py --msvc                                    # CI, Windows
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
BOILERPLATE = SRC / "struct_frame" / "boilerplate"
LANGS = ("py", "ts", "js", "c", "cpp", "rust", "csharp")

# Bug-finding ruff rules (as in pyproject.toml). F401 is left out: a generated module
# imports every name of a package it imports, on purpose, so tools can trace them.
RUFF_ARGS = ["--isolated", "--target-version", "py39", "--select", "F,E9,B006,B023,PLE",
             "--ignore", "F541,F401"]
# -Wconversion and -Wsign-conversion catch silent narrowing: without them, C++ writing a
# 1-byte length prefix where the wire (and every other runtime) has 2 went unnoticed.
C_WARNINGS = ["-Wall", "-Wextra", "-Werror", "-pedantic", "-Wconversion", "-Wsign-conversion",
              "-Wshadow"]
C_FLAGS = ["-std=c11", *C_WARNINGS]
CXX_FLAGS = ["-std=c++20", *C_WARNINGS]
# MSVC, syntax only (/Zs). /W4 is MSVC's highest level short of /Wall (which also reports
# padding, inlining and the like).
MSVC_C_FLAGS = ["/nologo", "/W4", "/WX", "/Zs", "/std:c11", "/TC"]
MSVC_CXX_FLAGS = ["/nologo", "/W4", "/WX", "/Zs", "/std:c++20", "/EHsc", "/TP"]
CLIPPY_ARGS = ["--", "-D", "warnings"]


def schemas() -> list[Path]:
    found = sorted(REPO.glob("examples/**/*.sf")) + sorted((REPO / "tests" / "proto").glob("*.sf"))
    found += sorted((REPO / "editors" / "vscode" / "examples").glob("*.sf"))
    # Editor fixtures marked `// EXPECT: SFxxxx` are invalid on purpose.
    return [p for p in found if "// EXPECT:" not in p.read_text(encoding="utf-8")]


def run(cmd, cwd=None, env=None, timeout=900) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=timeout)


def which(*names):
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


class Linter:
    def __init__(self, out: Path, required: set):
        self.out = out
        self.required = required
        self.failures: list[str] = []
        self.skipped: dict[str, str] = {}
        self.checked: dict[str, int] = {}

    def tool(self, lang: str, path, why: str):
        if path is None:
            if lang in self.required:
                self.failures.append(f"{lang}: required but {why}")
            else:
                self.skipped[lang] = why
        return path

    def fail(self, lang: str, what: str, proc: subprocess.CompletedProcess):
        text = (proc.stdout + proc.stderr).strip()
        self.failures.append(f"{lang}: {what}\n" + "\n".join("    " + line for line in text.splitlines()[-40:]))

    # ---- generation -----------------------------------------------------------------
    def generate(self, schema: Path, langs=LANGS) -> Path | None:
        dest = self.out / schema.relative_to(REPO).with_suffix("").as_posix().replace("/", "__")
        env = dict(os.environ, PYTHONPATH=str(SRC) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        common = [sys.executable, "-m", "struct_frame", schema, "--out", dest, "--equality", "--sdk",
                  "--force", "-q"]
        # C and C++ again with their round-trip test code, which c_family() compiles too
        # (the other languages' test code is not linted).
        for names, extra in ((",".join(langs), []), ("c,cpp", ["--generate_tests"])):
            r = run([*common, "--lang", names, *extra], env=env)
            if r.returncode != 0:
                self.fail("generate", f"{schema.relative_to(REPO)} ({names} {' '.join(extra)})".rstrip(), r)
                return None
        return dest

    # ---- per language -----------------------------------------------------------------
    def python(self, outs: list[Path]):
        ruff = self.tool("py", which("ruff"), "ruff is not installed (pip install -e '.[lint]')")
        if not ruff:
            return
        runtime = {p.name for p in (BOILERPLATE / "py").glob("*.py")}
        files = [p for d in outs for p in (d / "py" / "structframe").glob("*.py") if p.name not in runtime]
        r = run([ruff, "check", *RUFF_ARGS, *files])
        if r.returncode != 0:
            self.fail("py", "ruff", r)
        self.checked["py"] = len(files)

    def eslint(self, outs: list[Path]):
        bin_dir = REPO / "node_modules" / ".bin"
        exe = ".cmd" if os.name == "nt" else ""
        eslint = bin_dir / f"eslint{exe}"
        tsc = bin_dir / f"tsc{exe}"
        have = eslint if eslint.exists() and tsc.exists() else None
        for lang in ("ts", "js"):
            if not self.tool(lang, have, "ESLint/TypeScript are not installed (npm ci in the repository root)"):
                continue
            files = [p for d in outs for p in (d / lang).glob(f"*.structframe.{lang}")
                     if not p.name.startswith("sf-system.")]
            # The generated files live outside the repository, and ESLint skips files outside
            # its base path (silently, with --no-warn-ignored). Run from the output directory
            # and name the repository's config explicitly so they are really linted.
            # Serializers advance `offset` after every field, the last one included; that
            # trailing bump is what ESLint 10's no-useless-assignment flags, so it is off here
            # (it stays on for the hand-written runtime).
            r = run([eslint, "--config", REPO / "eslint.config.mjs", "--no-warn-ignored",
                     "--rule", "no-useless-assignment: off", *files], cwd=self.out)
            if r.returncode != 0:
                self.fail(lang, "eslint", r)
            self.checked[lang] = len(files)
        if have:
            # ESLint does not type-check: compile each TypeScript package (with its runtime).
            for d in outs:
                ts_dir = d / "ts"
                if not (ts_dir / "index.ts").exists():
                    continue
                sources = sorted(str(p) for p in ts_dir.glob("*.structframe.ts")) + [str(ts_dir / "index.ts")]
                r = run([tsc, "--noEmit", "--target", "es2020", "--module", "commonjs",
                         "--moduleResolution", "node", "--skipLibCheck", "--types", "node",
                         "--typeRoots", REPO / "node_modules" / "@types", *sources])
                if r.returncode != 0:
                    self.fail("ts", f"{d.name}: tsc --noEmit", r)

    def c_family(self, outs: list[Path]):
        for lang, compiler, flags, header in (("c", which(os.environ.get("CC", ""), "gcc", "clang", "cc"), C_FLAGS, "structframe_all.h"),
                                              ("cpp", which(os.environ.get("CXX", ""), "g++", "clang++", "c++"), CXX_FLAGS, "structframe_all.hpp")):
            if not self.tool(lang, compiler, "no compiler found"):
                continue
            ext = ".c" if lang == "c" else ".cpp"
            n = 0
            for i, d in enumerate(outs):
                inc = d / lang
                if not (inc / header).exists():
                    continue
                # Every generated header, through the umbrella header.
                sources = [(f'#include "{header}"\n', [])]
                if i == 0:  # the runtime is the same files for every schema
                    sources += self.runtime_headers(inc, lang)
                for text, extra in sources:
                    src = inc / f"lint_one{ext}"
                    src.write_text(text + "int main(void) { return 0; }\n", encoding="utf-8")
                    r = run([compiler, *flags, "-fsyntax-only", f"-I{inc}", *extra, src])
                    if r.returncode != 0:
                        self.fail(lang, f"{d.name}: {text.strip()} with {' '.join(flags)}", r)
                # The round-trip test code: a full -O2 compile, for the optimizer's checks.
                for src in sorted(inc.glob(f"test_roundtrip_*{ext}")):
                    r = run([compiler, *flags, "-O2", "-c", "-o", os.devnull, f"-I{inc}", src])
                    if r.returncode != 0:
                        self.fail(lang, f"{d.name}: {src.name} with {' '.join(flags)} -O2", r)
                n += 1
            self.checked[lang] = n

    @staticmethod
    def runtime_headers(inc: Path, lang: str) -> list[tuple[str, list[str]]]:
        """(source, extra flags) compiling each runtime header copied next to the generated
        code on its own, so each must include what it uses. A C++ SDK header that pulls in
        ASIO gets ASIO first, from an -isystem path: only the SDK's own code is checked."""
        ext = "h" if lang == "c" else "hpp"
        generated = (f".structframe.{ext}", f".tests.{ext}", f"structframe_all.{ext}")
        out = [(f'#include "{p.name}"\n', []) for p in sorted(inc.glob(f"*.{ext}"))
               if not p.name.endswith(generated)]
        sdk = inc / "struct_frame_sdk"
        if lang == "cpp" and sdk.is_dir():
            for p in sorted(sdk.glob("*.hpp")):
                if p.name == "asio.hpp":
                    continue
                text = f'#include "struct_frame_sdk/{p.name}"\n'
                if "asio.hpp" in p.read_text(encoding="utf-8") or p.name == "sdk.hpp":
                    out.append(("#define ASIO_STANDALONE\n#include <asio.hpp>\n" + text,
                                ["-isystem", str(sdk)]))
                else:
                    out.append((text, []))
        return out

    def msvc(self, outs: list[Path]):
        cl = which("cl")
        if cl is None:
            self.failures.append("msvc: cl is not on PATH (run from a Visual Studio developer prompt)")
            return
        for lang, flags, header in (("c", MSVC_C_FLAGS, "structframe_all.h"),
                                    ("cpp", MSVC_CXX_FLAGS, "structframe_all.hpp")):
            n = 0
            for i, d in enumerate(outs):
                inc = d / lang
                if not (inc / header).exists():
                    continue
                sources = [(f'#include "{header}"\n', [])]
                if i == 0:
                    sources += self.runtime_headers(inc, lang)
                for text, extra in sources:
                    # An -isystem directory (ASIO) becomes an external one, without warnings.
                    ext_flags = ["/external:W0", "/external:I", extra[1]] if extra else []
                    src = inc / ("lint_one.c" if lang == "c" else "lint_one.cpp")
                    src.write_text(text + "int main(void) { return 0; }\n", encoding="utf-8")
                    r = run([cl, *flags, *ext_flags, f"/I{inc}", src])
                    if r.returncode != 0:
                        self.fail(f"msvc {lang}", f"{d.name}: {text.strip()}", r)
                n += 1
            self.checked[f"msvc-{lang}"] = n

    def rust(self, outs: list[Path]):
        cargo = self.tool("rust", which("cargo"), "cargo is not installed")
        if not cargo:
            return
        if run([cargo, "clippy", "--version"]).returncode != 0:
            self.tool("rust", None, "clippy is not installed (rustup component add clippy)")
            return
        env = dict(os.environ, CARGO_TARGET_DIR=str(self.out / "_cargo_target"))
        n = 0
        for d in outs:
            if not (d / "rust" / "Cargo.toml").exists():
                continue
            # The crate is no_std (core + alloc) without its default `std` feature.
            for features in ([], ["--no-default-features"]):
                r = run([cargo, "clippy", "-q", "--message-format", "short", *features, *CLIPPY_ARGS],
                        cwd=d / "rust", env=env)
                if r.returncode != 0:
                    self.fail("rust", f"{d.name}: cargo clippy {' '.join(features)}".rstrip(), r)
            n += 1
        self.checked["rust"] = n

    def csharp(self, outs: list[Path]):
        dotnet = self.tool("csharp", which("dotnet"), "dotnet is not installed")
        if not dotnet:
            return
        n = 0
        for i, d in enumerate(outs):
            proj = d / "csharp" / "StructFrame.csproj"
            if not proj.exists():
                continue
            extra = []
            if i == 0:  # the transports are the same runtime files for every schema
                extra = ["-p:IncludeSerialTransport=true", "-p:IncludeNetCoreServer=true"]
            r = run([dotnet, "build", proj, "-nologo", "-v", "q", "-warnaserror",
                     "-p:AnalysisMode=Recommended", *extra])
            if r.returncode != 0:
                self.fail("csharp", f"{d.name}: dotnet build -warnaserror -p:AnalysisMode=Recommended", r)
            n += 1
        run([dotnet, "build-server", "shutdown"])
        self.checked["csharp"] = n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--require", default="", metavar="LANG[,LANG...]",
                    help="fail instead of skipping when a language's tool is missing")
    ap.add_argument("--keep", metavar="DIR", help="generate into DIR and keep it")
    ap.add_argument("--msvc", action="store_true",
                    help="only check the C and C++ code with MSVC (cl /W4 /WX); run from a "
                         "Visual Studio developer prompt")
    args = ap.parse_args(argv)
    required = {x.strip() for x in args.require.split(",") if x.strip()}
    unknown = required - set(LANGS)
    if unknown:
        ap.error(f"unknown language(s): {', '.join(sorted(unknown))}")

    tmp = None
    if args.keep:
        out = Path(args.keep).resolve()
        out.mkdir(parents=True, exist_ok=True)
    else:
        tmp = tempfile.TemporaryDirectory(prefix="sf-lint-")
        # Resolved: on macOS the temp dir sits behind the /var -> /private/var symlink, and
        # ESLint would treat the unresolved paths as outside its (resolved) working directory.
        out = Path(tmp.name).resolve()
    try:
        lint = Linter(out, required)
        langs = ("c", "cpp") if args.msvc else LANGS
        outs = [d for d in (lint.generate(s, langs) for s in schemas()) if d is not None]
        if args.msvc:
            lint.msvc(outs)
        else:
            lint.python(outs)
            lint.eslint(outs)
            lint.c_family(outs)
            lint.rust(outs)
            lint.csharp(outs)
    finally:
        if tmp is not None:
            tmp.cleanup()

    print(f"generated {len(outs)} schemas")
    for lang in (*LANGS, "msvc-c", "msvc-cpp"):
        if lang in lint.checked:
            print(f"  {lang:7s} checked {lint.checked[lang]}")
        elif lang in lint.skipped:
            print(f"  {lang:7s} SKIPPED: {lint.skipped[lang]}")
    if lint.failures:
        print(f"\n{len(lint.failures)} failure(s):\n")
        print("\n\n".join(lint.failures))
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
