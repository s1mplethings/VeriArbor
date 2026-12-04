import json
import sys


def normalize(rows):
    return {row['bin'].strip().upper(): int(row['quantity']) for row in rows}


if __name__ == '__main__':
    print(json.dumps({'stock': normalize(json.load(sys.stdin)['inputs']['rows'])}))
