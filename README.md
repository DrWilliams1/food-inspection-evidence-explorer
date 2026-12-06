# Food Inspection Evidence Explorer

A local, read-only web application for exploring **19,205 actual Chicago food-inspection records from 2025**. It turns public inspection reports and repeated violation narratives into a relational SQLite database, then connects descriptive summaries to the source evidence behind them.

The business problem is evidence review: an analyst needs to compare recorded outcomes, investigate recurring findings, and check the records behind a number. The application supports that workflow through filters, inspection details, limited-year establishment histories, and complete filtered CSV exports. It demonstrates analytical database design and traceable reporting; it has no sales, inventory, customer-service, or repair-job workflow.

**Python 3.11+ · Flask · SQLite · bundled public data · no paid service or account required.** After installing dependencies, the app and all baseline checks run offline. No Databricks workspace is needed.

## What you can explore

| View | Practical question |
|---|---|
| Overview | How many reports and assessed outcomes are in this selection? How do recorded failure proportions vary by month, facility type, and source risk category? |
| Inspection records | Which reports match a date range, source category, text query, or violation code? |
| Inspection detail | What did the source actually record, and how was its violation text parsed? |
| Record-group history | Which captured 2025 reports share the documented license-and-location grouping? |
| Violations | How many distinct inspections contain each code, and how many occurrences were recorded? |
| Data quality | Are records, parsing, keys, source hashes, and possible duplicates accounted for? |

A violation-code filter selects inspections containing that code. The violation view then shows **all codes recorded in those matching inspections**, including co-occurring codes. Exports include every matching inspection, not only the current page.

## Recorded results

| Measure | Bundled snapshot |
|---|---:|
| Source inspection records | 19,205 |
| Assessed outcomes: Pass, Pass w/ Conditions, or Fail | 16,060 |
| Recorded Fail outcomes | 3,391 |
| Fail / assessed outcomes | 21.114570% |
| Other outcomes retained separately | 3,145 |
| License-and-location record groups | 12,202 |
| Retained violation occurrences | 57,012 |
| Distinct parsed violation codes | 59 |

These are historical report counts, not estimates of current food safety. A record group is an analytical grouping, not a verified legal business identity. Full findings and limitations are in [RESULTS.md](RESULTS.md); relational decisions and trade-offs are in [DESIGN.md](DESIGN.md).

## Run locally

Download the **whole repository** using GitHub's **Code → Download ZIP**, extract it, and open a terminal inside the extracted folder. Alternatively:

```bash
git clone https://github.com/DrWilliams1/food-inspection-evidence-explorer.git
cd food-inspection-evidence-explorer
```

Keep `data/`, `templates/`, `static/`, `schema.sql`, and the Python files together. Downloading only the notebook or `app.py` will leave required project files missing.

Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

macOS or Linux:

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python app.py
```

Open **http://127.0.0.1:5000**. Stop the local server with **Ctrl+C**. First startup builds an approximately **85 MiB** SQLite database at `.local/inspections.sqlite3`; later starts reuse it if its schema and source identity are compatible. This generated database is ignored by Git. An incompatible database is rejected instead of overwritten. Application queries open it read-only.

The supplied server is for local use. This repository contains a runnable app, not a hosted deployment. The recorded execution used Python **3.12.16** and Flask **3.1.3**; Windows and macOS commands are provided, but those operating systems were not separately tested.

## Verify and reproduce

Run these commands from the repository root. Here, `python` means the environment interpreter used above: `.\.venv\Scripts\python.exe` on Windows or `./.venv/bin/python` on macOS/Linux.

```bash
python prepare_data.py
python verify.py
python -m unittest discover -s tests -v
python analyze.py --output .local/reproduced-analysis.json
```

`prepare_data.py` verifies the bundled source, retained API pages, hashes, dates, and counts offline. `verify.py` checks the published file manifest and recorded evidence; it does not rerun tests. The last two commands rerun the test suite and recompute analysis in a temporary database, writing a separate result file so the published baseline remains intact.

Recorded validation: **36 tests passed** (23 core and 13 in-process Flask HTTP tests), **20 source-reconciliation checks passed**, and **7 notebook code cells executed**. A separate full-data HTTP smoke check covered ten requests and an export containing all 19,205 unique source IDs. No browser UI automation or live-hosting validation is claimed. See [test evidence](results/test_report.json) and [analysis evidence](results/analysis.json).

The [executed notebook](notebooks/Inspection_Data_Design_Walkthrough.ipynb) explains the schema, denominator, repeated-code issue, and source trace. GitHub can display its saved outputs. To edit or rerun it locally, optional dependencies are:

```bash
python -m pip install notebook ipykernel
python -m notebook
```

Use the project's Python environment as the notebook kernel. The runtime dependencies are pinned in [requirements.txt](requirements.txt); the optional notebook environment is not fully pinned. Saved notebook execution used sequential in-process IPython, from both the repository root and `notebooks/`, rather than a browser-driven Jupyter session.

## Dataset, download, and attribution

Source: **City of Chicago, Department of Public Health**, [Food Inspections (`4ijn-s7e5`)](https://data.cityofchicago.org/Health-Human-Services/Food-Inspections/4ijn-s7e5). The bundled [inspection snapshot](data/inspections.json.gz) includes every source report dated within calendar 2025 at capture, with all source outcome labels retained. It was retrieved on **December 6, 2026**. The [data documentation](data/README.md) and [provenance receipt](data/provenance.json) record the exact query, fields, API pages, source update time, hashes, and capture checks.

**City-required application notice:**

> This site provides applications using data that has been modified for use from its original source, www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this site is subject to change at any time. It is understood that the data provided at this site is being used at one's own risk.

The dataset metadata says **“See Terms of Use.”** Source records remain subject to the [City Data Terms of Use](https://www.chicago.gov/city/en/narr/foia/data_disclaimer.html); the project does not relicense them under MIT. The [data documentation](data/README.md#source-terms-and-attribution) explains the official City-hosted terms copy used during preparation. This independent project does not claim City endorsement.

An optional online refresh downloads the same date cohort into a **new, empty directory**:

```bash
python prepare_data.py --download --output refreshed_data
python prepare_data.py --source-dir refreshed_data
```

This does not replace or switch the app's committed baseline. Later source revisions may change counts; the new snapshot has its own receipt. The downloader refuses to replace a nonempty directory.

## Interpretation and design

Failure proportions use exactly `Fail / (Pass + Pass w/ Conditions + Fail)`. `No Entry`, `Out of Business`, `Not Ready`, and `Business Not Located` stay visible outside that denominator. Repeated violation occurrences are retained, while event-level counts use distinct inspection IDs. Possible duplicate reports are flagged and retained. Missing violation text is not treated as proof that no issues existed.

These operational observations are not a randomized sample. Inspection type, establishment mix, and incomplete history limit comparisons. The app does not predict future outcomes, assign regulatory priorities, establish causes, measure business savings, or certify present conditions.

The source code is available under the [MIT License](LICENSE), copyright **2026 Joe B. Williams**. Source-data terms are separate.
