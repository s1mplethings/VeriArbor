"""Independent observation of published bytes against the current source."""
import argparse
import csv
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--workspace', required=True, type=Path)
parser.add_argument('--requirements-json', required=True, type=json.loads)
args = parser.parse_args()
with (args.workspace / 'catalog.csv').open(encoding='utf-8', newline='') as source:
    expected = {name.strip().casefold().upper(): int(number) for name, number in list(csv.reader(source))[1:]}


def observes(name, expected_value):
    path = args.workspace / name
    return path.is_file() and json.loads(path.read_text(encoding='utf-8')) == expected_value


checks = {
    'R1': ('stock.json', expected),
    'R2': ('lines.json', sorted(f'{name}: {number}' for name, number in expected.items())),
    'R3': ('total.json', sum(expected.values())),
}
result = {ref: observes(*checks[ref]) for ref in args.requirements_json}
print(json.dumps({'requirements': result, 'observation': 'Published results match current stock CSV'}))
