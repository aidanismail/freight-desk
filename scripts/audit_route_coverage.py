"""Audit directed route pairs using the same catalog as the app."""
from collections import Counter
from itertools import permutations
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pilog_cfr_dss.sources.route_distance import distance, port_catalog


def main():
    counts = Counter()
    for origin, destination in permutations(port_catalog(ROOT), 2):
        try:
            distance(origin, destination, catalog=ROOT / "data/catalogs/ports.json")
            counts["calculated"] += 1
        except ValueError as error:
            print(origin[0], destination[0], error)
            counts["manual_required"] += 1
    print(dict(counts))
    return int(bool(counts["manual_required"]))


if __name__ == "__main__":
    sys.exit(main())
