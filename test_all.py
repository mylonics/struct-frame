#!/usr/bin/env python3
"""Run the whole struct-frame test suite: ``pytest tests --cross-language``.

pytest is the one runner. With ``--cross-language`` (tests/conftest.py) it first runs the
multi-language runner in tests/run_tests.py -- generation, compilation and the cross-language
phases for every available toolchain -- and reports each of its results as a test, then runs
the pytest suites, so one session, one exit status and one report (``--junitxml``) cover
everything.

    python test_all.py                                  # everything available here
    python test_all.py --require-langs c,cpp,py,ts,js   # fail instead of skipping a toolchain
    python test_all.py --skip-lang csharp               # leave a language out
    python test_all.py -n auto                          # pytest suites in parallel (pytest-xdist)
    python test_all.py -- -k known_answer -x            # anything after -- goes to pytest

Options that only the runner has (``--only-generate``, ``--only-compile``, ``--check-tools``,
``--profile``, ``--profiling``, ``--no-parallel``, ``--verbose``, ...) run tests/run_tests.py
directly, as before.
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNNER_ONLY = {"--only-generate", "--only-compile", "--check-tools", "--profile", "--profiling",
               "--no-parallel", "--verbose", "-v", "--quiet", "-q", "--dotnet-framework",
               "--no-standalone", "--no-color"}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]

    if any(a.split("=", 1)[0] in RUNNER_ONLY for a in argv):
        sys.path.insert(0, str(ROOT / "tests"))
        from run_tests import main as run_tests_main
        sys.argv = [str(ROOT / "tests" / "run_tests.py"), *argv]
        return run_tests_main()

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--require-langs", metavar="LANG[,LANG...]")
    ap.add_argument("--skip-lang", action="append", default=[], dest="skip_lang")
    ap.add_argument("--no-clean", action="store_true")
    ap.add_argument("-n", dest="workers", help="pytest-xdist worker count (e.g. auto)")
    ap.add_argument("--junitxml", help="write a JUnit XML report")
    args = ap.parse_args(argv)

    cmd = [sys.executable, "-m", "pytest", str(ROOT / "tests"), "--cross-language", "-q",
           "--tb=short", "-rfE"]
    if args.require_langs:
        cmd += ["--require-langs", args.require_langs]
    for lang in args.skip_lang:
        cmd += ["--skip-lang", lang]
    if args.no_clean:
        cmd.append("--no-clean")
    if args.workers:
        cmd += ["-n", args.workers]
    if args.junitxml:
        cmd += ["--junitxml", args.junitxml]
    cmd += extra
    print("+ " + " ".join(cmd), flush=True)
    # UTF-8 I/O for the session and every Python it starts (Windows defaults to a code page).
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return subprocess.call(cmd, cwd=ROOT, env=env)


if __name__ == "__main__":
    sys.exit(main())
