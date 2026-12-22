"""Reusable helper script for the csv-analysis skill."""

from __future__ import annotations

import csv
import json
import statistics
import sys
from pathlib import Path


def summarize_csv(csv_path: Path) -> dict:
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        columns = reader.fieldnames or []

    numeric_stats: dict[str, dict[str, float]] = {}
    for col in columns:
        vals: list[float] = []
        for row in rows:
            raw = (row.get(col) or "").strip()
            try:
                vals.append(float(raw))
            except ValueError:
                pass
        if vals:
            numeric_stats[col] = {
                "count": len(vals),
                "mean": round(statistics.mean(vals), 4),
                "min": min(vals),
                "max": max(vals),
            }
    return {"file": str(csv_path), "rows": len(rows), "columns": columns, "numeric_stats": numeric_stats}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python summarize_csv.py <path.csv>", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(summarize_csv(Path(sys.argv[1])), ensure_ascii=False, indent=2))
