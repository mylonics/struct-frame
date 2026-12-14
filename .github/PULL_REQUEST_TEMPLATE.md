<!-- The PR title becomes the squash-commit subject and the changelog entry: use a
     conventional-commit type, e.g. "fix(csharp): ...", "feat: ...", "feat!: ..." (breaking). -->

## What and why

## How it was tested

<!-- e.g. python test_all.py --require-langs c,cpp,py,ts,js; a new regression test; CI only -->

## Checklist

- [ ] A test that fails without this change (generator: `tests/test_generator_regressions.py` or a focused `tests/test_*.py`)
- [ ] Wire changes: known-answer vectors (`tests/test_known_answer.py`) and the Conformance page updated, in every runtime
- [ ] Intended changes to generated output: `python tests/ir_golden/ir_oracle.py --update` and the diff reviewed
- [ ] New CLI options: `tests/coverage_spec.py` row and the CLI reference
- [ ] Docs under `docs/src/content/docs/` updated for user-visible changes
