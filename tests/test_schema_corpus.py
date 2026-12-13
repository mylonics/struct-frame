"""The schema corpus shared with the VS Code extension's TypeScript parser.

``tests/schema_corpus/generate.py`` records the syntax tree and diagnostics of the Python
front end for every case in ``tests/schema_corpus/{valid,invalid}``; the extension's
``sfparse.test.ts`` compares its own output against those files. These tests keep the
recorded files in step with the Python front end and the repository's schemas.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS = REPO_ROOT / "tests" / "schema_corpus"
SCHEMA_DIR = REPO_ROOT / "src" / "struct_frame" / "schema"

# Codes the corpus cannot record portably: SF0360's hint names absolute directories.
NOT_IN_CORPUS = {"SF0360"}


def test_corpus_is_up_to_date():
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT / "src"))
    r = subprocess.run([sys.executable, str(CORPUS / "generate.py"), "--check"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr


def test_every_front_end_code_has_an_invalid_case():
    codes = set()
    for name in ("lexer.py", "parser.py", "lower.py"):
        codes.update(re.findall(r'"(SF0\d{3})"', (SCHEMA_DIR / name).read_text(encoding="utf-8")))
    seen = set()
    for diag_file in (CORPUS / "invalid").glob("*.diag.json"):
        seen.update(d["code"] for d in json.loads(diag_file.read_text(encoding="utf-8")))
    missing = sorted(codes - seen - NOT_IN_CORPUS)
    assert not missing, f"no case in tests/schema_corpus/invalid reports {missing}"


def test_valid_cases_have_no_errors():
    for diag_file in (CORPUS / "valid").rglob("*.diag.json"):
        errors = [d for d in json.loads(diag_file.read_text(encoding="utf-8")) if d["severity"] == "error"]
        assert not errors, f"{diag_file.relative_to(CORPUS)}: {errors}"
