"""Results of the multi-language runner (tests/run_tests.py), one test each.

Collected only with ``pytest --cross-language`` (see tests/conftest.py): the runner runs once
at session start -- clean, generate, compile, the encode/validate/decode matrices for every
profile, variable, negative, envelope, SDK, wire-evolution and round-trip phases -- and each
result it records becomes a test here, marked with its language (``pytest -m rust``). A phase
the runner did not run for a language (no toolchain) is a skip; SF_REQUIRE_LANGS turns a
missing required toolchain into a failure in the runner itself.
"""
from __future__ import annotations

import pytest

from conftest import cross_language_results, result_lang


def pytest_generate_tests(metafunc):
    if "cross_language_result" not in metafunc.fixturenames:
        return
    data = cross_language_results(metafunc.config)
    entries = [] if data is None else data["results"]
    params = []
    for entry in entries:
        marks = [pytest.mark.crosslang]
        lang = result_lang(entry["key"])
        if lang:
            marks.append(getattr(pytest.mark, lang))
        params.append(pytest.param(entry, id=f"{entry['phase']}[{entry['key']}]", marks=marks))
    if data is not None:
        params.append(pytest.param({"phase": "overall", "key": "runner", "status": data["ok"],
                                    "failures": data["failures"]},
                                   id="overall[runner]", marks=[pytest.mark.crosslang]))
    if not params:
        params = [pytest.param(None, id="not-requested",
                               marks=pytest.mark.skip(reason="run with --cross-language"))]
    metafunc.parametrize("cross_language_result", params)


def test_cross_language(cross_language_result):
    entry = cross_language_result
    if entry["status"] is None:
        pytest.skip(f"{entry['phase']} {entry['key']}: not run")
    if entry["phase"] == "overall" and not entry["status"]:
        reasons = "\n".join(f"  {f.get('phase')}: {f.get('language')} {f.get('profile') or ''} "
                            f"{f.get('reason', '')}".rstrip() for f in entry["failures"])
        pytest.fail("the multi-language runner reported failures (its output is above):\n"
                    + (reasons or "  (see the runner summary)"), pytrace=False)
    assert entry["status"], f"{entry['phase']} {entry['key']} failed; see the runner output above"
