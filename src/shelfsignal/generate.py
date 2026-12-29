"""CLI: python -m shelfsignal.generate --events 1000000 --seed 42 --out data/run-1m"""
from __future__ import annotations

import argparse
import json

from .generator import GeneratorConfig, generate


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate synthetic ShelfSignal retail events")
    parser.add_argument("--events", type=int, default=100_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", required=True, help="output directory")
    parser.add_argument("--chunk-size", type=int, default=50_000)
    parser.add_argument("--stores", type=int, default=5_000)
    parser.add_argument("--skus", type=int, default=100_000)
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--layout", choices=("event_type", "ingest_day"),
                        default="event_type")
    args = parser.parse_args(argv)
    config = GeneratorConfig(events=args.events, seed=args.seed,
                             chunk_size=args.chunk_size, stores=args.stores,
                             skus=args.skus, days=args.days, layout=args.layout)
    summary = generate(config, args.out)
    printable = {k: v for k, v in summary.items() if k != "files"}
    printable["file_count"] = len(summary["files"])
    print(json.dumps(printable, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
