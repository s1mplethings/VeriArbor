"""Anti-regression guards for the library's dependency layering.

These lock in the isolation refactor: the import graph must stay acyclic, the
base boundary types (Port) must not reach up into gate/governance policy, and
the shared immutability primitives must live at the dependency floor.
"""
import ast
import pathlib
import unittest

SRC = pathlib.Path(__file__).resolve().parents[2] / 'src' / 'veriarbor'


def _module_graph():
    modules = sorted(p.stem for p in SRC.glob('*.py') if p.stem != '__init__')
    deps = {m: set() for m in modules}
    for path in SRC.glob('*.py'):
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


def _transitive(deps, start):
    seen = set()
    stack = list(deps.get(start, ()))
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        stack.extend(deps.get(node, ()))
    return seen


class DependencyStructureTests(unittest.TestCase):
    def test_import_graph_is_acyclic(self):
        modules, deps = _module_graph()
        # Detect any cycle via depth-first reachability back to each start.
        for start in modules:
            self.assertNotIn(start, _transitive(deps, start),
                             f'module {start} participates in a dependency cycle')

    def test_port_does_not_reach_gate_or_governance(self):
        _, deps = _module_graph()
        reached = _transitive(deps, 'port')
        for forbidden in ('capability', 'execution_authority', 'governance', 'skills'):
            self.assertNotIn(forbidden, reached,
                             f'Port must not depend on {forbidden}')

    def test_governance_does_not_depend_on_execution_authority(self):
        _, deps = _module_graph()
        self.assertNotIn('execution_authority', deps.get('governance', ()))

    def test_immutability_primitives_live_in_model(self):
        model_source = (SRC / 'model.py').read_text(encoding='utf-8')
        for symbol in ('class ImmutableRecord', 'def freeze', 'class FrozenDict', 'def utc_now'):
            self.assertIn(symbol, model_source)

    def test_no_absolute_self_imports(self):
        for path in SRC.glob('*.py'):
            source = path.read_text(encoding='utf-8')
            self.assertNotIn('import veriarbor', source,
                             f'{path.name} should use relative imports')
            self.assertNotIn('from veriarbor', source,
                             f'{path.name} should use relative imports')


if __name__ == '__main__':
    unittest.main()
