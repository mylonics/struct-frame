#!/usr/bin/env python3
"""Check NuGet package public API stability against a baseline snapshot.

If no baseline exists, the test is skipped. If a baseline exists, the
generated C# source files are scanned for ``public`` declarations and
compared to the baseline.  Removed items cause a failure; new items
are reported as non-breaking additions.
"""
import argparse
from pathlib import Path
import re, sys

ROOT = Path(__file__).resolve().parents[2]  # tests/
GENERATED_DIR = ROOT / 'generated' / 'csharp'
BASELINE = Path(__file__).with_name('PublicAPI.Shipped.txt')

PUB_RE = re.compile(
    r'public\s+'
    # Modifiers (any count, any order) -- must be skipped before the type,
    # not captured as the type/name themselves (see below).
    r'(?:(?:static|readonly|sealed|abstract|partial|virtual|override|async|unsafe|new|extern)\s+)*'
    r'(?:const\s+)?'
    # `delegate` declares `delegate <ReturnType> <Name>(...)` -- unlike
    # class/struct/enum/interface/record, the name is NOT the token right
    # after the keyword, so consume it as a prefix and let the ordinary
    # return-type + name matching below do the rest.
    r'(?:delegate\s+)?'
    r'(?:'
    # Type-declaration keywords, captured directly as the declared name is
    # the identifier that follows them.
    r'class|struct|enum|interface|record|const|'
    # Simple built-in return/field types.
    r'void|int|uint|long|ulong|short|ushort|byte|sbyte|'
    r'float|double|decimal|bool|string|char|object|dynamic|var|'
    # Anything else: a (possibly generic, possibly array/nullable) type
    # name used as a return/field type, e.g. `Task<T>`, `IEnumerable<X>`,
    # `MessageEntry`, `int[]`, `string?`.
    # (optionally alias-qualified: `global::System.IO.Ports.Parity`).
    r'(?:global::)?[A-Za-z_][\w.]*(?:<[^>]*>)?(?:\[\])?\??'
    r')'
    r'\s+(\w+)'
)

def collect_public_items() -> list[str]:
    items = []
    if not GENERATED_DIR.exists():
        print(f'Generated directory not found: {GENERATED_DIR}', file=sys.stderr)
        sys.exit(1)
    for f in sorted(GENERATED_DIR.rglob('*.cs')):
        rel = f.relative_to(GENERATED_DIR).as_posix()
        for line in f.read_text(errors='replace').splitlines():
            m = PUB_RE.match(line.strip())
            if m:
                items.append(f'{rel}:{m.group(1)}')
    return sorted(items)

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--allow-missing-baseline', action='store_true',
                    help='warn and skip when baseline file is missing')
    ap.add_argument('--update', action='store_true',
                    help='refresh PublicAPI.Shipped.txt from current generated output')
    args = ap.parse_args()

    if not BASELINE.exists():
        msg = 'NuGet API stability: missing PublicAPI.Shipped.txt baseline.'
        if args.allow_missing_baseline:
            print(msg + ' (allowed; skipping)')
            return 0
        print(msg, file=sys.stderr)
        print('Create tests/api_stability/nuget/PublicAPI.Shipped.txt or run with --allow-missing-baseline.', file=sys.stderr)
        return 1

    current = collect_public_items()

    if args.update:
        BASELINE.write_text('\n'.join(current) + '\n', encoding='utf-8')
        print(f'NuGet API stability: updated baseline {BASELINE} ({len(current)} items).')
        return 0

    expected = []
    for raw in BASELINE.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        # Allow baseline entries produced on either Windows or POSIX hosts.
        expected.append(line.replace('\\', '/'))

    removed = [e for e in expected if e not in current]
    added = [c for c in current if c not in expected]

    if removed:
        print('NuGet API stability: BREAKING CHANGES detected:', file=sys.stderr)
        for r in removed:
            print(f'  REMOVED: {r}', file=sys.stderr)
        return 1

    if added:
        print('NuGet API stability: new items added (non-breaking):')
        for a in added:
            print(f'  ADDED: {a}')

    print(f'NuGet API stability: compatible ({len(current)} items checked).')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
