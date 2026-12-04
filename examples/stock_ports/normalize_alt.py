"""Alternate stock normalizer used by the existing lifecycle demonstration."""
import json
import sys


def main():
    rows = json.load(sys.stdin)['inputs']['rows']
    stock = {}
    for row in reversed(rows):
        stock.setdefault(row['bin'].strip().upper(), int(row['quantity']))
    json.dump({'stock': dict(sorted(stock.items()))}, sys.stdout)


if __name__ == '__main__':
    main()
