---
name: csv-analysis
domain: data-analysis
description: Inspect, validate, group-aggregate, and summarize tabular CSV datasets without mutating raw files.
use_cases: csv analysis, tabular statistics, experimental sample comparison, column aggregation, data cleaning
required_tools: list_files, read_file, run_python, write_file
---

# CSV Analysis Skill

## Workflow
1. Always inspect the CSV header and first 10 rows with `read_file` before writing any script.
2. Never overwrite or mutate the original raw CSV input file unless explicitly requested.
3. Detect delimiter quirks (comma, semicolon, tab) and missing/non-numeric values explicitly.
4. Compute group-level metrics (count, mean, median, stdev, min, max) using Python `csv` and `statistics`.
5. Save derived tables or reports to a new output file (e.g. `summary.md` or `summary.json`) and cite exact numbers.

## Optional Script
- `scripts/summarize_csv.py`: Reusable script to inspect schema and compute numeric column statistics for a CSV file.
