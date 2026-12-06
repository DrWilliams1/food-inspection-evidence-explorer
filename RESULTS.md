# Recorded results

This report summarizes the committed [analysis output](results/analysis.json), computed from actual City of Chicago inspection reports captured on December 6, 2026. The date cohort is January 1 through December 31, 2025; observed source dates begin January 2. All source inspection types and outcomes are included. These are descriptive findings from a captured dataset, not simulated activity or estimates of current conditions.

## Outcome accounting

| Source outcome | Records | Included in assessed denominator? |
|---|---:|---|
| Pass | 10,388 | Yes |
| Pass w/ Conditions | 2,281 | Yes |
| Fail | 3,391 | Yes |
| No Entry | 1,415 | No |
| Out of Business | 1,284 | No |
| Not Ready | 444 | No |
| Business Not Located | 2 | No |
| **Total** | **19,205** | **16,060 assessed** |

The recorded failure proportion is **3,391 / 16,060 × 100 = 21.114570%**. The remaining 3,145 reports retain their original outcomes; they are not recoded as passes or failures. Filters recompute both numerator and denominator. A selection with no assessed reports has no failure rate, rather than a reported zero.

Among months in this snapshot, the highest observed proportion was August: **283 / 1,226 = 23.083197%**. The lowest was November: **208 / 1,118 = 18.604651%**. These differences describe the reports observed in those months. Changes in inspection mix or selection can contribute; the comparison does not establish a seasonal effect.

## Why relational counting matters

The import produced **12,202 license-and-location record groups**, **57,012 violation occurrences**, and **59 distinct parsed codes**. Record groups support a bounded historical lookup; they are not independently verified establishments or legal identities.

| Counting method | Result |
|---|---:|
| Source inspection reports | 19,205 |
| Rows after a left join to violation occurrences | 63,198 |
| Distinct inspection IDs after that join | 19,205 |
| Inspections with at least one coded occurrence | 13,019 |
| Repeated occurrences beyond unique inspection/code pairs | 6,695 |

A plain row count after the left join would count **43,993 extra rows** as though they were additional inspection reports. The application uses `EXISTS` for code filtering and distinct inspection counts for code frequencies, preserving every occurrence without inflating event denominators.

The most frequently recorded code was **55**, with source heading **“PHYSICAL FACILITIES INSTALLED, MAINTAINED & CLEAN.”** It appeared in **7,276 distinct inspections** and **10,400 occurrences**. Code 47 appeared in 3,935 inspections and 5,092 occurrences; code 49 appeared in 3,608 inspections and 3,941 occurrences. These are recorded frequencies, not measures of severity or recommendations about enforcement. Code titles are taken from source headings, not an independently maintained regulatory dictionary.

## Data quality findings

| Check or observation | Result |
|---|---:|
| Imported records / source records | 19,205 / 19,205 |
| Missing, zero, or invalid license values isolated by inspection ID | 52 |
| Missing facility type | 84 |
| Missing source risk classification | 6 |
| Blank source violation fields | 6,186 |
| Retained nonblank violation segments | 57,012 |
| Unparsed segments in this snapshot | 0 |
| Possible duplicate-event groups | 9 |
| Foreign-key violations | 0 |

Every captured source record is preserved exactly in the audit layer. All nonblank segments parsed under the documented conservative rules in this snapshot; unsupported segments in other inputs remain retained as unparsed evidence. A blank field does not prove that no violation existed. Duplicate candidates share a record group, date, inspection type, and outcome; this is a review flag, not proof of duplicate visits, so records are not deleted.

Source counts and the dataset's update marker remained unchanged around the ten-page capture. This is a consistency check, not a provider-guaranteed transactional snapshot. See [data provenance](data/README.md) for capture limitations and source terms.

## Validation evidence

The recorded environment was **Python 3.12.16 / Flask 3.1.3**.

| Validation | Observed result | Scope |
|---|---|---|
| Core tests | 23 passed | Denominators, grouping, parsing, repeated codes, filters, read-only queries, import compatibility, and retained evidence |
| HTTP tests | 13 passed | In-process Flask requests, filtering/export consistency, escaping, input validation, errors, headers, and mutation rejection |
| Full-data HTTP smoke check | 10 requests returned 200 | Fresh database from real source; CSV contained 19,205 rows and unique inspection IDs |
| Analysis reconciliation | 20 passed, 0 failed | Independent source counts, monthly totals, source preservation, segments, joins, code frequencies, and database integrity |
| Notebook execution | 7 code cells executed without errors | Sequential in-process IPython execution, checked from the root and notebook directory |

The [test receipt](results/test_report.json) identifies each test and hashes the exercised source files. The [analysis receipt](results/analysis.json) records each reconciliation check. Tests use isolated fixtures to exercise cases that the actual snapshot may not contain; reported business findings use the real captured records. Browser UI automation, live hosting, and a user study were not performed.

Use the [README verification commands](README.md#verify-and-reproduce) to check the published evidence or recompute the analysis. `verify.py` validates stored evidence and checksums; it does not substitute for rerunning the tests.

## Practical conclusion

The project demonstrates a reproducible path from published observations to relational evidence and filtered summaries. The repeated-code results show why the schema and counting method materially affect reporting. Historical names and source attributes remain attached to inspection events, while raw records support inspection of every transformation.

The dataset covers one captured year and operationally selected inspections. It cannot establish current safety, full establishment history, causal effects, future risk, or savings from using this app. Design choices and alternatives are documented in [DESIGN.md](DESIGN.md).
