"""Cleanup inventory and limited, recorded cache removal.

Never deletes authoritative history, receipts, ledgers, UNKNOWN records, media,
source identity, or anything referenced by configuration/evidence. It only
removes regenerable Python bytecode/test caches (``__pycache__`` and
``.pytest_cache``) under the project's own code directories, and produces a
KEEP / ARCHIVE / DELETE_CANDIDATE classification for the rest.

Run ``--apply`` after reviewing the dry-run list. No recursive emptying of
``reports/`` or any store directory is performed.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Only these project-owned code roots are eligible for cache removal.
CODE_ROOTS = ('src', 'tests', 'tools', 'apps')

# Authoritative roots: never removed, always kept in place.
KEEP_ROOTS = {
    'src': 'authoritative library source and package identity',
    'tests': 'authoritative test suite',
    'tools': 'offline verification and migration tools',
    'docs': 'frozen governance, architecture and capability contracts',
    'reports': 'historical evidence, receipts and completion reports',
    '.agents': 'skills and agent instructions (boundary-closure skill)',
    '.git': 'version history',
    'governance': 'checks, receipts and authority records (if present)',
    'MIGRATION_RECEIPT.json': 'migration authority receipt',
    'REGRESSION.json': 'regression evidence',
    'FINAL_REPORT.md': 'completion report',
    'MIGRATION_ACCEPTANCE_P11_20261106.json': 'P11 migration acceptance',
    'pyproject.toml': 'build/packaging identity',
    'README.md': 'project documentation',
    'LICENSE': 'license',
    'THIRD_PARTY_NOTICES.md': 'third-party notices',
}

ARCHIVE_ROOTS = {
    '_legacy_pre_opencode_20261116-235542':
        'pre-opencode historical snapshot (source/reports/evidence preserved; '
        'its .venv/build/dist are regenerable but kept intact for traceability)',
}


def scan_caches():
    entries = []
    for root_name in CODE_ROOTS:
        root = ROOT / root_name
        if not root.exists():
            continue
        for pattern in ('__pycache__', '.pytest_cache'):
            for directory in root.rglob(pattern):
                if not directory.is_dir():
                    continue
                size = sum(f.stat().st_size for f in directory.rglob('*') if f.is_file())
                entries.append({'path': str(directory.relative_to(ROOT)),
                                'bytes': size, 'kind': pattern})
    return sorted(entries, key=lambda e: e['path'])


def build_inventory():
    caches = scan_caches()
    return {
        'KEEP': [{'path': path, 'reason': reason} for path, reason in sorted(KEEP_ROOTS.items())],
        'ARCHIVE': [{'path': path, 'reason': reason} for path, reason in sorted(ARCHIVE_ROOTS.items())],
        'DELETE_CANDIDATE': caches,
        'delete_candidate_bytes': sum(e['bytes'] for e in caches),
        'delete_candidate_count': len(caches),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true',
                        help='actually delete DELETE_CANDIDATE caches')
    parser.add_argument('--output', type=Path, default=None,
                        help='write the inventory JSON here')
    args = parser.parse_args()

    inventory = build_inventory()
    removed = []
    if args.apply:
        for entry in inventory['DELETE_CANDIDATE']:
            path = ROOT / entry['path']
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
                removed.append({'path': entry['path'], 'removed': not path.exists()})

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(inventory, removed=removed, applied=args.apply)
        args.output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps({'inventory': inventory, 'removed': removed, 'applied': args.apply},
                     indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
