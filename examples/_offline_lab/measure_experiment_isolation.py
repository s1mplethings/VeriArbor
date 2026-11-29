"""Experiment C: isolation measurement from real run traces + Core static structure.

Uses the real veriarbor.isolation.compute_isolation over the observed change-impact
sets derived from the Experiment B (iso-failure) and Experiment A (iso) event logs.
Also re-measures Core static import blast radius for the current D:/VeriArbor source.
"""
import json
import sys
from pathlib import Path

CORE = Path('D:/VeriArbor')
sys.path.insert(0, str(CORE / 'src'))

from veriarbor.isolation import compute_isolation, summarize

UNIVERSE = {'summary', 'observe-root', 'host.project-agent@1'}

# ---- Change 1: repair of `summary` (internal implementation change; Port unchanged) ----
# Expected affected: the repaired node + its direct dependent (checker observes workspace).
# Actual affected (from iso-failure SUBGRAPH_INVALIDATED + attempt-0002 dispatch):
#   affected=['summary','observe-root']; both re-executed.
repair = compute_isolation(
    'repair-summary-internal-change',
    expected={'summary', 'observe-root'},
    actual={'summary', 'observe-root'},
    universe=UNIVERSE,
    unnecessary_handoffs=0, total_handoffs=3,   # 3 AGENT_DECISION transitions, all necessary
    unnecessary_restarts=0, total_restarts=2,   # summary+observe-root re-executed, both necessary
)

# ---- Change 2: add `observe-root` (new observation node; summary unchanged) ----
# Expected affected: only the new node. Actual: NODE_REUSED summary -> summary NOT re-run.
add_observe = compute_isolation(
    'add-observe-node',
    expected={'observe-root'},
    actual={'observe-root'},
    universe=UNIVERSE,
    unnecessary_handoffs=0, total_handoffs=1,
    unnecessary_restarts=0, total_restarts=0,
)

results = [repair, add_observe]
print('=== runtime isolation (from real run traces) ===')
for r in results:
    print(json.dumps(r.as_dict(), indent=2, ensure_ascii=False))
print('=== summary ===')
print(json.dumps(summarize(results), indent=2, ensure_ascii=False))

# ---- Static Core blast radius (current D:/VeriArbor source) ----
print('\n=== Core static import blast radius ===')
import ast
import os
import collections

pkg = CORE / 'src' / 'veriarbor'
modules = {p.stem: p for p in sorted(pkg.glob('*.py')) if p.name != '__init__.py'}
deps = {}
for name, path in modules.items():
    tree = ast.parse(path.read_text(encoding='utf-8'))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('veriarbor'):
            out.add(node.module.split('.')[-1])
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith('veriarbor'):
                    out.add(a.name.split('.')[-1])
    deps[name] = {d for d in out if d in modules and d != name}

# circular import detection (module-level; approximate via DFS)
def reachable(node):
    seen = set(); stack = [node]
    while stack:
        n = stack.pop()
        for d in deps.get(n, ()):
            if d not in seen:
                seen.add(d); stack.append(d)
    return seen

cycles = [m for m in modules if m in reachable(m)]
blast = {m: len({d for s in modules for d in reachable(s) if m in reachable(s) and m != s}) for m in modules}
# blast radius of a module = number of other modules that (transitively) depend on it
dependents = {m: {s for s in modules if m in reachable(s) and s != m} for m in modules}
blast = {m: len(dependents[m]) for m in modules}
avg = sum(blast.values()) / len(blast)
print('modules:', len(modules))
print('module-level import cycles:', cycles or 'none')
print('average blast radius: %.2f' % avg)
print('worst blast radius (top 5):')
for m in sorted(blast, key=lambda x: -blast[x])[:5]:
    print('  %-24s %d' % (m, blast[m]))
