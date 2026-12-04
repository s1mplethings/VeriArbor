import json
import sys

stock = json.load(sys.stdin)['inputs']['stock']
print(json.dumps({'total': sum(stock.values())}))
