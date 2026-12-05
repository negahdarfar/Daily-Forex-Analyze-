"""Evaluate stored Laplace target forecasts against completed hourly closes."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.analysis.laplace_validation import evaluate_laplace_walk_forward


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signals", required=True, help="CSV: signal_time,entry,target,direction")
    parser.add_argument("--hourly-close", required=True, help="CSV: timestamp,Close for completed 1H candles")
    parser.add_argument("--output", help="Optional path to save the JSON metrics")
    parser.add_argument("--min-history", type=int, default=100)
    parser.add_argument("--min-forecasts", type=int, default=30)
    args = parser.parse_args()

    signals = pd.read_csv(args.signals)
    hourly = pd.read_csv(args.hourly_close)
    if "timestamp" not in hourly.columns or "Close" not in hourly.columns:
        parser.error("--hourly-close requires timestamp and Close columns")
    hourly["timestamp"] = pd.to_datetime(hourly["timestamp"], utc=True, errors="coerce")
    hourly_close = pd.Series(pd.to_numeric(hourly["Close"], errors="coerce").to_numpy(), index=hourly["timestamp"])
    result = evaluate_laplace_walk_forward(
        signals,
        hourly_close,
        min_history=args.min_history,
        min_forecasts=args.min_forecasts,
    )
    rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if result.get("status") in ("evaluated", "insufficient_sample") else 1


if __name__ == "__main__":
    raise SystemExit(main())
