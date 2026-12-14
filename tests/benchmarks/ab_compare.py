#!/usr/bin/env python3
"""Compare the benchmarks of two revisions on one machine (the CI regression gate).

    git worktree add ../base origin/develop
    python tests/benchmarks/ab_compare.py --base-src ../base/src

Shared CI runners differ by tens of percent from one job to the next, so numbers recorded
on one runner are no baseline for another. This script instead generates the benchmark code
with the base revision's generator and with this checkout's, runs both on the same machine
with the same benchmark programs, alternating base and head ``--repeats`` times, and keeps
each scenario's best run (highest throughput, lowest p99): the run least disturbed by the
machine. It fails when the head is slower than the base by more than the ``ab`` thresholds in
``thresholds.json``, in the first measurements and again after re-measuring that language.

A language whose base revision cannot be generated or built with these benchmark programs
(for example after a breaking API change) is reported and skipped.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parents[1]
LANGS = ['python', 'c', 'cpp', 'ts', 'js', 'csharp', 'rust']


def run_side(src: Path, out: Path, iterations: int, langs: list[str]) -> None:
    shutil.rmtree(out, ignore_errors=True)
    cmd = [sys.executable, str(BENCH / 'run_all.py'), '--src', str(src), '--results', str(out),
           '--iterations', str(iterations)]
    for lang in langs:
        cmd += ['--lang', lang]
    # A failing language is reported by run_all and is simply missing from `out`.
    subprocess.run(cmd, cwd=ROOT, stdout=subprocess.DEVNULL)


def best_of(dirs: list[Path], lang: str) -> dict | None:
    best: dict = {}
    for d in dirs:
        path = d / f'{lang}.json'
        if not path.exists():
            continue
        for s in json.loads(path.read_text())['scenarios']:
            cur = best.get(s['name'])
            if cur is None:
                best[s['name']] = {'msg_per_sec': s['msg_per_sec'], 'mb_per_sec': s['mb_per_sec'],
                                   'p99': s['latency_ns']['p99']}
            else:
                cur['msg_per_sec'] = max(cur['msg_per_sec'], s['msg_per_sec'])
                cur['mb_per_sec'] = max(cur['mb_per_sec'], s['mb_per_sec'])
                cur['p99'] = min(cur['p99'], s['latency_ns']['p99'])
    return best or None


def pct(old: float, new: float) -> float:
    return (new - old) / old * 100 if old else 0.0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--base-src', type=Path, required=True,
                    help="the base revision's src/ directory (a git worktree)")
    ap.add_argument('--repeats', type=int, default=3)
    ap.add_argument('--iterations', type=int, default=20000)
    ap.add_argument('--lang', action='append', choices=LANGS)
    ap.add_argument('--work', type=Path, default=BENCH / 'results' / 'ab')
    ap.add_argument('--summary', type=Path, help='also write the markdown table here')
    args = ap.parse_args(argv)
    langs = args.lang or LANGS
    thresholds = json.loads((BENCH / 'thresholds.json').read_text())['ab']

    base_dirs: dict = {lang: [] for lang in langs}
    head_dirs: dict = {lang: [] for lang in langs}

    def measure(which: list, rounds: int, tag: str) -> None:
        for i in range(rounds):
            # Alternate, so slow periods of the machine hit both sides alike.
            for side, src, dirs in (('base', args.base_src.resolve(), base_dirs),
                                    ('head', ROOT / 'src', head_dirs)):
                out = args.work / f'{tag}-{side}-{i}'
                print(f'[{tag} {side} {i + 1}/{rounds}] {" ".join(which)}', flush=True)
                run_side(src, out, args.iterations, which)
                for lang in which:
                    dirs[lang].append(out)

    def compare(lang):
        """(rows, failures, skip reason) for one language from all runs so far."""
        base, head = best_of(base_dirs[lang], lang), best_of(head_dirs[lang], lang)
        if base is None or head is None:
            missing = 'base' if base is None else 'head'
            return [], ([f'{lang}: the head revision did not run'] if head is None else []), \
                f'{lang} ({missing} did not run)'
        rows, failures = [], []
        for name, h in sorted(head.items()):
            b = base.get(name)
            if b is None:
                continue
            drop = -pct(b['msg_per_sec'], h['msg_per_sec'])
            rise = pct(b['p99'], h['p99']) if b['p99'] >= thresholds['p99_floor_ns'] else 0.0
            bad = []
            if drop > thresholds['throughput_drop_pct']:
                bad.append(f"msg/s -{drop:.1f}%")
            if rise > thresholds['p99_increase_pct']:
                bad.append(f"p99 +{rise:.1f}%")
            rows.append(f"| {lang} | {name} | {b['msg_per_sec']:.0f} | {h['msg_per_sec']:.0f} | "
                        f"{-drop:+.1f}% | {b['p99']} | {h['p99']} | {'; '.join(bad) or 'ok'} |")
            if bad:
                failures.append(f"{lang}/{name}: {', '.join(bad)}")
        return rows, failures, None

    measure(langs, args.repeats, 'run')
    # A regression must survive a second round of measurements: noise rarely repeats.
    suspects = [lang for lang in langs if compare(lang)[1]]
    if suspects:
        print(f'Re-measuring {", ".join(suspects)} to confirm', flush=True)
        measure(suspects, args.repeats, 'confirm')

    rows, failures, skipped = [], [], []
    for lang in langs:
        r, f, skip = compare(lang)
        rows += r
        failures += f
        if skip:
            skipped.append(skip)

    table = ['| language | scenario | base msg/s | head msg/s | change | base p99 ns | head p99 ns | |',
             '|---|---|---:|---:|---:|---:|---:|---|', *rows]
    text = '\n'.join(table) + '\n'
    if skipped:
        text += '\nSkipped: ' + ', '.join(skipped) + '\n'
    print(text)
    if args.summary:
        args.summary.write_text(text)
    if failures:
        print(f"{len(failures)} regression(s) beyond the thresholds "
              f"(msg/s -{thresholds['throughput_drop_pct']}%, p99 +{thresholds['p99_increase_pct']}%):")
        for f in failures:
            print('  ' + f)
        return 1
    print('No benchmark regressions.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
