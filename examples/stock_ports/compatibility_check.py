"""Operator-owned finite compatibility battery for the stock example."""
import json
from pathlib import Path
import subprocess
import sys


def test_registered_implementations_agree_with_the_contract():
    root = Path(__file__).resolve().parent
    assert json.loads((root/'stock.json').read_text(encoding='utf-8')) == {'A1': 3, 'B2': 4}
    assert json.loads((root/'alternative-stock.json').read_text(encoding='utf-8')) == {'A1': 3, 'B2': 4}

    fixtures = (
        ([], {}),
        ([{'bin': ' b2 ', 'quantity': '0'}, {'bin': 'a1', 'quantity': '-2'}], {'A1': -2, 'B2': 0}),
        ([{'bin': 'A1', 'quantity': '5'}, {'bin': 'a1 ', 'quantity': '7'}], {'A1': 7}),
        ([{'bin': 'bad', 'quantity': 'invalid'}], None),
    )
    for filename in ('normalize.py','normalize_alt.py'):
        for rows, expected in fixtures:
            result = subprocess.run([sys.executable, '-X', 'utf8', str(root/filename)],
                input=json.dumps({'inputs': {'rows': rows}}), capture_output=True, text=True, timeout=10)
            if expected is None:
                assert result.returncode != 0
            else:
                assert result.returncode == 0, result.stderr
                assert json.loads(result.stdout) == {'stock': expected}
