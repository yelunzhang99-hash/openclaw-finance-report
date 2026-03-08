---
name: openclaw-finance-report
description: Generate visual personal finance reports from Sparkasse CSV files, classify transactions locally with payee-first + purpose-assisted logic, and run subscription survey checks across months.
---

# OpenClaw Finance Report

## Overview
Use this skill when the user uploads one or more monthly bank CSV files and wants an automated report with AI-like local category classification using `payee` (counterparty) first, then `purpose` as fallback.
The skill first scans `csv_data/` and uses all stored monthly CSV files to build one combined report.
Uploaded CSV files are persisted in the skill folder and renamed to `YYYY-MM.csv` based on transaction dates (same month upload overwrites prior file).

## Workflow
1. Run `scripts/generate_finance_report.py` with one or more CSV files (new uploads will be stored in `csv_data/`).
2. The script parses Sparkasse-style CSVs and gives AI suggestion categories using payee/company first, then purpose text.
3. It performs online payee lookup (DuckDuckGo Instant Answer API, no key) and caches lookup results in state for later runs.
4. It performs per-transaction confirmation for all records: each row is shown with suggested category, and user confirms or changes it.
5. It generates JSON + interactive web dashboard (KPI cards, tabs, charts, transaction datagrid).
6. The dashboard supports month selection for focused viewing and language switching (`中文 / English / Deutsch`).
7. It detects same-payee/same-purpose/same-amount recurring expenses across months as subscription candidates.
8. Candidates are shown in Subscription tab for user judgment (pending / subscription / non-subscription), with browser-side save.
9. It stores confirmed subscriptions in JSON state and asks cancellation questions if a confirmed subscription is missing in the latest month.

## Command
```bash
python scripts/generate_finance_report.py \
  --csv "C:/path/Jan.CSV" "C:/path/Feb.CSV" \
  --out-dir "skill_output" \
  --state-file "subscription_state.json" \
  --csv-store-dir "csv_data" \
  --web-lookup \
  --interactive
```

## API Key Behavior
No API key is needed for this skill.

## Outputs
- `index.html` (main page)
- `report_data.json` (frontend JSON data)
- `subscription_status.json`
- `subscription_survey_log.txt`
- `build_info.json` (html path + used months + used csv files)

## Response Format
- The script stdout prints one line only: absolute path to `index.html`.
- In chat responses, always include:
  - clickable page link
  - which months were used for this html build (read from `build_info.json`)

## Survey Rules
- New recurring candidate (>=2 months): ask if it is a subscription.
- Confirmed subscription missing in latest month: ask if canceled.
- Answers are persisted in `subscription_state.json`.

## Notes
- AI categorization sends no amount to any remote API.
- Classification uses payee/company rules + purpose keyword/similarity + web payee lookup + historical memory (`web_memory` + `payee_memory` + `purpose_memory`) across runs.
- If confidence is low, category falls back to `未分类`.
