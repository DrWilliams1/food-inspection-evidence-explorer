# Chicago food-inspection observations

This project uses **actual inspection records from calendar year 2025** published by the **City of Chicago, Department of Public Health**. It does not generate inspection outcomes, establishment names, dates, violations, or comments.

Source: [Food Inspections, dataset `4ijn-s7e5`](https://data.cityofchicago.org/Health-Human-Services/Food-Inspections/4ijn-s7e5). The [provenance receipt](provenance.json) contains the exact queries, source update time, retrieval times, source counts, file hashes, and outcome totals.

## Cohort and capture

The query includes every source record with an inspection date from **2025-01-01 inclusive through 2026-01-01 exclusive**. All inspection types, source risk classifications, facility types, and outcomes are retained. It is a full-year date cohort, not a sample selected for passes, failures, or particular establishments. The year is entirely after the City's July 2018 change to inspection procedures.

Records are fetched in numeric inspection-ID order using pages of 2,000. The complete cohort has **19,205 source inspection records**. The count is checked before and after the download, and the dataset's `rowsUpdatedAt` value must remain unchanged. These checks reduce partial-update risk; the API does not provide a transactional snapshot across page requests.

The capture completed on **December 6, 2026 at 20:29:42 UTC**; the dataset's recorded update time was **December 6, 2026 at 10:14:46 UTC**. The observed inspection dates run from January 2 through December 31, 2025. Ten exact API responses support this snapshot.

| Recorded outcome | Source records |
|---|---:|
| Pass | 10,388 |
| Pass w/ Conditions | 2,281 |
| Fail | 3,391 |
| No Entry | 1,415 |
| Out of Business | 1,284 |
| Not Ready | 444 |
| Business Not Located | 2 |
| **Total** | **19,205** |

The three-outcome denominator is **16,060**; the remaining **3,145** records retain their other outcome labels. The source omits or leaves blank violation text for **6,186** records. These are data-coverage counts, not estimates of unobserved inspection results.

Source inspection dates are floating local timestamps. The pipeline does not relabel them as UTC or shift calendar dates. The source's last-update timestamp and the actual retrieval timestamps are recorded separately in UTC. Updated source URLs may later show revisions or deletions; the committed files retain the captured evidence.

## Retained files

| File | Contents |
|---|---|
| `inspections.json.gz` | Canonical concatenation of all source pages as a JSON list, retaining original keys and values |
| `source_pages.json.gz` | Each exact API page response as a UTF-8 string, together with its URL, offset, row count, byte count, and SHA-256 hash |
| `source_metadata.json` | Exact metadata response fetched before the page requests |
| `provenance.json` | Cohort definition, capture checks, source terms, summaries, and compressed/decompressed hashes |

Both gzip files use a zero modification timestamp. The combined JSON list can be rebuilt byte-for-byte from the retained page bodies. Missing optional fields remain absent or null in the source snapshot; they are not filled with invented values. The application can display a blank or an explicit missing-value label without changing the source evidence.

Only the 14 fields below are selected. Coordinates and the portal's composite location field are omitted because the application does not need them. No private API credentials, contact records, or separate business-owner datasets are used.

| Source key | Meaning |
|---|---|
| `inspection_id` | Source identifier for an inspection report |
| `dba_name`, `aka_name` | Establishment names as recorded on that inspection |
| `license_` | Source license value; not a guaranteed stable establishment identity |
| `facility_type` | Facility type recorded for the inspection |
| `risk` | Source classification, not a prediction made by this application |
| `address`, `city`, `state`, `zip` | Establishment location fields recorded for the inspection |
| `inspection_date` | Local floating timestamp of the reported inspection |
| `inspection_type` | Source inspection type, including reinspections and non-inspection records |
| `results` | Outcome exactly as supplied by the City |
| `violations` | Original combined violation headings and inspector comments |

## Interpretation

An inspection ID identifies a source report. The City explicitly warns that duplicate inspection reports may remain. Therefore, unique IDs do not prove that every row is a distinct physical visit. The project preserves records and flags possible duplicates rather than silently deleting observations.

The reported findings apply to the inspection time. They do not establish current operating conditions, current licensing, whether a business is safe now, or a recommendation to visit or avoid an establishment. This date-bounded dataset is not an establishment's full lifetime inspection history.

`Pass`, `Pass w/ Conditions`, and `Fail` are the three adjudicated outcome labels used for descriptive failure proportions. Other source outcomes remain visible and are excluded from that denominator; an `Out of Business`, `No Entry`, or `Not Ready` record is not recoded as a pass or fail. Inspection type and facility mix can affect comparisons. Source risk categories are not generated model scores.

Blank violation text means no violation text was supplied in the exported field. It does not independently prove that no issue existed. Parsing into relational violation records is an application transformation; the complete source text remains available for inspection and for checking unparsed segments. Repeated violation occurrences must not multiply the count of inspection reports in a rate denominator.

## Verify or obtain a later snapshot

The default check is entirely offline and uses only Python's standard library:

```bash
python prepare_data.py
```

It checks compressed and decompressed hashes, exact page-response hashes, ID uniqueness/order, date-cohort membership, count consistency, metadata identity, and equality between the combined records and the retained API pages.

To download the same full-year cohort again into a separate empty directory:

```bash
python prepare_data.py --download --output refreshed_data
```

The script refuses to replace a nonempty output directory. Public API availability, schema, and historical observations can change. A later snapshot may therefore differ; its own receipt must accompany it. No paid account or API token is required.

## Source terms and attribution

The authoritative dataset metadata labels its license **“See Terms of Use”** (`SEE_TERMS_OF_USE`). The source records are **not relicensed under this project's software license**, and this repository makes no ODbL or public-domain assertion for them.

The data portal footer links the [City Data Terms of Use](https://www.chicago.gov/city/en/narr/foia/data_disclaimer.html). The linked canonical page could not be retrieved in the build environment. The standard City data-use terms and derivative-application notice were inspected at an [official City-hosted copy](https://webapps1.chicago.gov/ChicagoTif/disclaimer.html). These terms address attribution/disclaimer requirements, data supplied without warranties, the City's reserved rights, and termination of data use. The source dataset's own limitations also apply.

The following City-prescribed application notice is retained verbatim:

> This site provides applications using data that has been modified for use from its original source, www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this site is subject to change at any time. It is understood that the data provided at this site is being used at one's own risk.

This is an independent portfolio application. It does not claim City endorsement, official status, or a right to sublicense the underlying source records.
