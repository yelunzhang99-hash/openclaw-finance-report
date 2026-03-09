# OpenClaw Finance Report

Generate visual personal finance reports from Sparkasse-style CSV files, with local category suggestions and subscription detection.

## Features
- Parses one or more monthly CSV exports.
- Normalizes transaction fields (`date`, `amount`, `payee`, `purpose`).
- Suggests categories using local keyword and payee rules.
- Supports optional online payee enrichment (DuckDuckGo Instant Answer API, no API key).
- Supports interactive per-transaction confirmation.
- Detects recurring expenses across months as subscription candidates.
- Exports a browser dashboard (`index.html`) and JSON artifacts.

## Requirements
- Python 3.10+
- Dependencies in `scripts/requirements.txt`

Install:

```bash
pip install -r scripts/requirements.txt
```

## Usage

```bash
python scripts/generate_finance_report.py \
  --csv "C:/path/Jan.csv" "C:/path/Feb.csv" \
  --out-dir "skill_output" \
  --state-file "subscription_state.json" \
  --csv-store-dir "csv_data" \
  --web-lookup \
  --interactive
```

## CLI Options
- `--csv`: One or more input CSV files.
- `--out-dir`: Output directory for report artifacts.
- `--state-file`: Persistent state file for memory and subscription status.
- `--csv-store-dir`: Directory used to store monthly CSV snapshots.
- `--web-lookup` / `--no-web-lookup`: Enable/disable online payee enrichment.
- `--interactive` / `--no-interactive`: Enable/disable terminal confirmation prompts.
- `--save-input-csv` / `--no-save-input-csv`: Enable/disable copying uploaded CSV files into storage.
- `--reset-state`: Reset saved memory before processing.

## Output Files
Generated under `--out-dir`:
- `index.html`: Main interactive dashboard.
- `report_data.json`: Full report payload for frontend rendering.
- `subscription_status.json`: Current subscription state snapshot.
- `subscription_survey_log.txt`: Survey decisions log.
- `build_info.json`: Build metadata (HTML path, used months, and used CSV files).

## Classification Logic
- Positive amounts are treated as income (`收入`).
- Expense categories are inferred from:
  - payee/company rules,
  - purpose keywords,
  - optional online payee snippet lookup,
  - learned history (`purpose_memory`, `payee_memory`, `web_memory`).
- Low-confidence cases fall back to `未分类`.

## Subscription Detection
- Recurring expense candidates are detected by cross-month similarity.
- Interactive mode asks whether a candidate is a real subscription.
- Confirmed subscriptions are persisted in the state file.
- If a confirmed subscription is missing in the latest month, a cancellation check is prompted.

## Notes
- No API key is required.
- The script prints the absolute path to `index.html` at the end of a successful run.
- For privacy-sensitive use, prefer `--no-web-lookup` to keep payee data fully local.

## Repository Structure
- `scripts/generate_finance_report.py`: Main processing and dashboard generation script.
- `references/api-contract.md`: Contract/logic notes.
- `sample_output/`: Example report artifacts.
- `agents/openai.yaml`: Agent metadata.

## License
No license file is currently provided in this repository.
