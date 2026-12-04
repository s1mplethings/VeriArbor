import json
import sys

stock = json.load(sys.stdin)['inputs']['stock']
print(json.dumps({'lines': [f'{name}: {stock[name]}' for name in sorted(stock)]}))
