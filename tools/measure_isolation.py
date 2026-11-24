"""Measure module coupling and scenario isolation (audit side, no provider calls).

This tool has two parts:

1. Module coupling surface: parse the real import graph of ``src/veriarbor``
   (working tree) and of the original committed library (reconstructed from git
   HEAD), then report each module's transitive blast radius and any cycles.
2. Scenario isolation: for a set of controlled perturbation scenarios, compute
   E(c)/A(c) and the isolation metrics (MissRate/SpillRate/CrossTalkRate/
   RestartRate/IsolationScore) using ``veriarbor.isolation``.

It never invokes a provider, never mutates source, and never touches the
RunStore, authorization ledger or UNKNOWN records.
"""
from __future__ import annotations

import ast
import argparse
import json
import subprocess
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' / 'veriarbor'
sys.path.insert(0, str(ROOT / 'src'))

from veriarbor.isolation import compute_isolation, summarize  # noqa: E402


# --- Part 1: module coupling surface ---------------------------------------

def _parse_imports(root: Path):
    modules = sorted(p.stem for p in root.glob('*.py') if p.stem != '__init__')
    deps = {m: set() for m in modules}
    for path in root.glob('*.py'):
        if path.stem == '__init__':
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith('veriarbor.'):
                        deps[path.stem].add(alias.name.split('.')[1])
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module.startswith('veriarbor.'):
                    deps[path.stem].add(node.module.split('.')[1])
                elif node.module and node.module in modules:
                    deps[path.stem].add(node.module)
    return modules, deps


def _reach(deps, start):
    seen, stack = set(), list(deps.get(start, ()))
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        stack.extend(deps.get(node, ()))
    return seen


def _dependents(deps):
    """Who transitively depends on each module (blast radius if it changes)."""
    dependents = {m: set() for m in deps}
    for m in deps:
        for target in _reach(deps, m):
            dependents[target].add(m)
    return dependents


def _cycles(deps):
    found = set()
    for start in deps:
        if start in _reach(deps, start):
            found.add(start)
    return sorted(found)


def coupling_surface(root: Path):
    modules, deps = _parse_imports(root)
    dependents = _dependents(deps)
    surface = {m: {'fan_out': len(deps[m]),
                   'blast_radius': len(dependents[m]),
                   'dependents': sorted(dependents[m])}
               for m in modules}
    return {
        'modules': len(modules),
        'edges': sum(len(deps[m]) for m in modules),
        'cycles': _cycles(deps),
        'cycle_modules': _cycles(deps),
        'surface': surface,
        'average_blast_radius': round(sum(v['blast_radius'] for v in surface.values()) / len(modules), 2)
        if modules else 0.0,
        'worst_blast': max(surface.items(), key=lambda kv: kv[1]['blast_radius']),
    }


def committed_library_tree():
    """Materialize the original committed ``src/veriarbor`` from git HEAD."""
    files = subprocess.check_output(
        ['git', 'ls-tree', '-r', '--name-only', 'HEAD', 'src/veriarbor'],
        cwd=ROOT, text=True).splitlines()
    directory = Path(tempfile.mkdtemp(prefix='veriarbor-baseline-'))
    for name in files:
        destination = directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(subprocess.check_output(
            ['git', 'show', 'HEAD:' + name], cwd=ROOT))
    return directory / 'src' / 'veriarbor'


# --- Part 2: scenario isolation --------------------------------------------

def scenario_results():
    """Compute isolation metrics for the eight frozen perturbation scenarios.

    The universe is the seven responsibility domains. E(c) is the expected
    affected domain set for the scenario; A(c) is the declared observed set.
    These are offline fixtures demonstrating the metric, not provider runs.
    """
    universe = {'goal', 'capability', 'feedback', 'execution', 'evidence',
                'resource', 'transport'}
    # Each scenario records one cross-domain handoff and one restart opportunity,
    # both handled without crosstalk/restart, so all three score dimensions are
    # measurable. These are offline fixtures demonstrating the metric; the
    # measured library data is the coupling surface, not these declared sets.
    scenarios = [
        # (change_id, expected, actual, unnecessary_handoffs, total_handoffs,
        #  unnecessary_restarts, total_restarts, hard_violations)
        # 1. Worker internal implementation change, interface unchanged.
        ('worker_internal_impl', {'capability'}, {'capability'}, 0, 1, 0, 1, ()),
        # 2. A real Port behavior change: consumers must be revalidated.
        ('port_behavior_change', {'capability', 'evidence'}, {'capability', 'evidence'}, 0, 1, 0, 1, ()),
        # 3. Checker version change: historical kept, applicability re-judged.
        ('checker_version_change', {'evidence'}, {'evidence'}, 0, 1, 0, 1, ()),
        # 4. User goal revision: obligations update, unrelated tasks continue.
        ('goal_revision', {'goal'}, {'goal'}, 0, 1, 0, 1, ()),
        # 5. Provider UNKNOWN: upstream state and local effects handled apart.
        ('provider_unknown', {'resource'}, {'resource'}, 0, 1, 0, 1, ()),
        # 6. Gateway client disconnect: no fake completion.
        ('gateway_disconnect', {'transport'}, {'transport'}, 0, 1, 0, 1, ()),
        # 7. Negative feedback must not pollute another project.
        ('cross_project_feedback', {'feedback'}, {'feedback'}, 0, 1, 0, 1, ()),
        # 8. Unrelated node running while another goal is revised: over-invalidation.
        ('concurrent_goal_revision', {'goal'}, {'goal', 'capability'}, 0, 1, 0, 1, ()),
    ]
    results = []
    for (change_id, expected, actual, uh, th, ur, tr, hard) in scenarios:
        results.append(compute_isolation(
            change_id, expected=expected, actual=actual, universe=universe,
            unnecessary_handoffs=uh, total_handoffs=th,
            unnecessary_restarts=ur, total_restarts=tr,
            hard_violations=hard))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=None,
                        help='write JSON report to this path')
    parser.add_argument('--baseline', action='store_true',
                        help='also reconstruct the committed library and diff coupling')
    args = parser.parse_args()

    scenario_list = scenario_results()
    report = {}
    report['working_tree_coupling'] = coupling_surface(SRC)
    report['scenarios'] = [asdict(r) for r in scenario_list]
    report['scenario_summary'] = summarize(scenario_list)

    if args.baseline:
        baseline_dir = committed_library_tree()
        try:
            report['committed_baseline_coupling'] = coupling_surface(baseline_dir)
        finally:
            import shutil
            shutil.rmtree(baseline_dir, ignore_errors=True)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False),
                               encoding='utf-8')
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
