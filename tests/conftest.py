# Presence of this file causes pytest to add tests/ to sys.path so that
# test_utils and other shared modules are importable as bare names.
#
# It also makes pytest the one entry point of the whole suite:
#
#   pytest tests                       generator and runtime suites (fast)
#   pytest tests --cross-language      plus the multi-language runner (tests/run_tests.py):
#                                      generation, compilation, encode/decode matrices,
#                                      negative, SDK, wire-evolution and round-trip phases,
#                                      each result reported as a test (test_cross_language.py)
#   pytest tests -m "not csharp"       deselect a language (markers: c cpp py ts js csharp rust)
#   pytest tests -n auto               in parallel with pytest-xdist (the runner itself runs
#                                      once, before the workers start)
#
# `python test_all.py` is `pytest tests --cross-language` with the same options.
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

LANG_IDS = ("c", "cpp", "py", "ts", "js", "csharp", "rust")
LANG_NAMES = {"c": "C", "cpp": "C++", "py": "Python", "ts": "TypeScript", "js": "JavaScript",
              "csharp": "C#", "rust": "Rust"}
# Runner results, written by the session that ran it and read by every collector
# (including pytest-xdist workers, which must all collect the same items).
RESULTS_FILE = Path(__file__).resolve().parent / "build" / "cross_language_results.json"

# Module-name hints for tests that are about one language but not parametrized by it.
_MODULE_LANGS = {
    "test_csharp_": ("csharp",), "test_rust_": ("rust",), "test_cpp_": ("cpp",),
    "test_c_": ("c",), "test_tsjs_": ("ts", "js"), "test_js_": ("js",), "test_py_": ("py",),
}


def pytest_addoption(parser):
    group = parser.getgroup("struct-frame")
    group.addoption("--cross-language", action="store_true",
                    help="also run the multi-language runner (tests/run_tests.py) and report "
                         "each of its results as a test")
    group.addoption("--skip-lang", action="append", default=[], choices=LANG_IDS,
                    help="leave a language out of the runner (repeatable)")
    group.addoption("--require-langs", default=None, metavar="LANG[,LANG...]",
                    help="fail instead of skipping when one of these toolchains is missing "
                         "(sets SF_REQUIRE_LANGS for every test)")
    group.addoption("--no-clean", action="store_true",
                    help="runner: keep earlier generated and built files")


def pytest_configure(config):
    for lang in LANG_IDS:
        config.addinivalue_line("markers", f"{lang}: exercises the {LANG_NAMES[lang]} toolchain or runtime")
    config.addinivalue_line("markers", "crosslang: a result of the multi-language runner")
    if config.getoption("--require-langs"):
        os.environ["SF_REQUIRE_LANGS"] = config.getoption("--require-langs")


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    """Run the multi-language runner once, before collection and before xdist workers."""
    config = session.config
    if not config.getoption("--cross-language") or hasattr(config, "workerinput"):
        return
    from run_tests import TestRunner, ensure_utf8_stdout  # tests/ is on sys.path

    skip = [lang for lang in config.getoption("--skip-lang") if lang != "cpp"]
    require = [x.strip() for x in (config.getoption("--require-langs") or "").split(",") if x.strip()]
    runner = TestRunner()
    if skip:
        runner.skipped_languages = skip
    capture = config.pluginmanager.getplugin("capturemanager")
    with capture.global_and_fixture_disabled():
        ensure_utf8_stdout()  # the real terminal now; the runner prints ✓/✗
        ok = runner.run(skip_clean=config.getoption("--no-clean"), require_langs=require or None,
                        standalone=False)
    results = []
    for category, entries in runner.results.items():
        if not isinstance(entries, dict):
            continue
        for key, status in entries.items():
            if isinstance(status, bool) or status is None:
                results.append({"phase": category, "key": str(key), "status": status})
    RESULTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_FILE.write_text(json.dumps({
        "ok": ok,
        "results": results,
        "failures": [{k: str(v) for k, v in f.items()} for f in runner.failures],
    }, indent=1), encoding="utf-8")


def cross_language_results(config) -> dict | None:
    """What the runner recorded this session (None without --cross-language)."""
    if not config.getoption("--cross-language") or not RESULTS_FILE.exists():
        return None
    return json.loads(RESULTS_FILE.read_text(encoding="utf-8"))


def result_lang(key: str) -> str | None:
    """Language of a runner result key: 'c', 'c_ProfileStandard', 'cpp:serialization_test', ..."""
    for sep in (":", "_Profile"):
        head = key.split(sep, 1)[0]
        if head in LANG_IDS:
            return head
    return key if key in LANG_IDS else None


def pytest_collection_modifyitems(config, items):
    """Mark every test with the languages it exercises, so `-m` can select them."""
    for item in items:
        langs = set()
        callspec = getattr(item, "callspec", None)
        if callspec is not None:
            for value in callspec.params.values():
                values = value if isinstance(value, (tuple, list)) else (value,)
                langs.update(v for v in values if isinstance(v, str) and v in LANG_IDS)
        name = item.module.__name__.rsplit(".", 1)[-1] if getattr(item, "module", None) else ""
        for prefix, mod_langs in _MODULE_LANGS.items():
            if name.startswith(prefix):
                langs.update(mod_langs)
        for lang in langs:
            item.add_marker(getattr(pytest.mark, lang))
