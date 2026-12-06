# Food Inspection Evidence Explorer: design

This application turns a public inspection file into a searchable relational evidence base. It helps an analyst examine historical inspection outcomes, follow related records at an establishment address, inspect recorded violations, and check how data preparation affects the resulting counts.

The application uses actual City of Chicago inspection records whose inspection dates fall in calendar year 2025. Its cohort is the set returned by the documented source query at retrieval, including non-assessed outcomes. It does not create demonstration inspections or substitute simulated business events. The source can later correct or add historical records, so the committed snapshot is reproducible rather than permanently complete.

The product has a different purpose from the two operational applications:

| Application | Main question | Interaction |
|---|---|---|
| Retail Store Operations | How should a sale or stock movement be recorded? | Transactional checkout and inventory workflows |
| Appliance Service Operations | How should a repair move from intake to invoice? | Scheduling, approval, reservation, and completion commands |
| Food Inspection Evidence Explorer | What do these historical inspection records show, and how trustworthy are the counts? | Read-only filtering, comparison, source inspection, and export |

## From a flat file to related records

The source supplies one row per inspection identifier, with several violations potentially embedded in one text field. Repeating that inspection's name, date, and outcome on every extracted violation row would make it easy to count the same inspection several times.

The analytical model separates the event from its violation occurrences. It also separates an establishment record group from the names, facility types, and risk labels observed during individual inspections.

```mermaid
erDiagram
    direction TB
    ESTABLISHMENT_GROUP ||--o{ INSPECTION : groups
    INSPECTION ||--o{ INSPECTION_VIOLATION : records
    VIOLATION_CODE o|--o{ INSPECTION_VIOLATION : classifies
```

An unparsed occurrence has no violation-code relationship; it remains attached to its inspection. Snapshot metadata records the input fingerprint and build context separately.

| Table | Key | Facts stored there |
|---|---|---|
| `establishment_groups` | Deterministic `group_id` | Grouping license and location values, plus the identity method |
| `inspections` | Source `inspection_id` | Inspection date, observed names, facility type, source risk label, inspection type, and outcome |
| `violation_codes` | Numeric `code` | A representative source heading for that code |
| `inspection_violations` | `inspection_id` + occurrence `ordinal` | Parsed code when available, original heading, comment, source segment, and parse status |
| `snapshot` | Metadata key | Cohort, source hashes, row counts, and schema/build context |

Foreign keys keep each inspection linked to an existing group and each violation occurrence linked to its inspection. Parsed codes must reference the code table. The composite occurrence key preserves order and permits repeated codes within a single inspection without inventing extra inspection events.

The design applies normalization where it supports analysis: each event's outcome belongs to that event, and each occurrence's comment belongs to that occurrence. It does not add separate tables merely to replace every repeated text label with an integer.

## Record groups are an analytical grouping rule

A license number alone is insufficient to establish a stable business identity. The grouping rule requires a positive integer license and combines its normalized decimal representation with address, city, state, and ZIP values. Location fields have whitespace collapsed and letters uppercased; leading zeros in a valid license are removed. The resulting key is a full SHA-256 digest of that documented tuple. The rule does not geocode addresses, infer a shared owner, resolve abbreviations, or merge businesses based on similar names.

Rows with a missing, zero, or otherwise invalid license, or a missing address, receive an inspection-specific group. This deliberately avoids merging unrelated records into one unknown establishment. Such groups may split records that a human could later reconcile; that uncertainty is preferable to silently asserting an unsupported identity match.

Names, facility types, and risk classifications remain on each inspection because they can differ across time. A group's display name comes from its latest record within the selected snapshot. It does not overwrite earlier names or establish that the establishment is currently operating under that name.

The group history page shows records in the fixed cohort. It is not a complete lifetime history, an ownership registry, or a current operating-status check. Location details describe public establishment records, not a verified customer address book.

## Preserve evidence while parsing violations

The parser treats the source violations field as an ordered set of pipe-separated segments. A leading numeric code followed by a period identifies a potential coded occurrence. Where present, the source's comments delimiter separates the heading from the inspection-specific comment.

Every nonblank segment is retained. A segment that does not match the supported structure is marked unparsed and keeps its original text. An inspection can therefore have an empty, parsed, partial, or unparsed violations field. Empty source text means no violation text was supplied in that record; it is not an independent finding that no issue existed.

Different source headings can accompany the same code. The code table uses a deterministic representative heading, while each occurrence retains its own wording. That display heading is not an independently authored regulatory definition. The violation explorer reports heading variation so that normalization does not conceal it.

The normalized fields coexist with the original selected-field source record and raw violations text. This duplication is intentional evidence preservation outside the analytical normalization goal. It supports source comparison and future parser changes. The project does not claim that its raw audit representation is a fully normalized transactional schema.

## Define the unit of analysis before counting

The main unit is an **inspection identifier**, not a violation line, restaurant, or legal business. A record with several violations still contributes one inspection to outcome totals.

Assessed outcomes are exactly these source values:

- `Pass`
- `Pass w/ Conditions`
- `Fail`

The displayed failure share is:

`100 × Fail inspections ÷ (Pass + Pass w/ Conditions + Fail inspections)`

Other outcomes remain visible and contribute to the total record count, but not to that denominator. A zero assessed denominator produces no percentage rather than a misleading zero-percent failure share. `Pass w/ Conditions` is displayed separately and is not counted as `Fail`.

Filtering by a specific outcome changes the denominator just as other filters do. For example, choosing only `Fail` produces a 100% failure share among those assessed rows; it does not describe the unfiltered cohort. The interface keeps the selected filters and counts visible.

A violation filter uses an existence test rather than expanding inspections through a join:

```sql
SELECT i.inspection_id, i.inspection_date, i.result
FROM inspections AS i
WHERE EXISTS (
    SELECT 1
    FROM inspection_violations AS v
    WHERE v.inspection_id = i.inspection_id
      AND v.code = ?
);
```

Violation summaries distinguish **occurrences** from **distinct inspections containing the code**. The latter uses `COUNT(DISTINCT inspection_id)`, so repeated occurrences cannot inflate the number of affected inspection records. A code filter selects inspections containing that code; the violation summary then shows all codes recorded within those selected inspections, including co-occurring codes. It does not restrict the summary to only the selected code. The executed notebook demonstrates why a joined row count and an inspection count can differ.

Monthly summaries preserve months with no matching records. Facility-type and source-risk comparisons apply a minimum assessed-record threshold, with the threshold exposed as a filter. This limits the display of tiny groups; it does not establish statistical significance, remove selection bias, or turn descriptive percentages into predictions.

## Query and storage boundaries

The importer creates a database from a frozen source snapshot. Startup recognizes its source fingerprint and schema version. It does not silently reseed or replace an incompatible existing database. A changed snapshot requires a separate database.

The explorer opens SQLite through read-only connections. The web interface supplies fixed analytical queries, not a SQL console or mutation API. There are no customer accounts, inventory commands, scheduling actions, payments, or role-changing forms.

Filters have explicit bounds and types: valid calendar dates within the cohort, known categorical values, bounded search text, supported violation codes, and bounded pagination. Query values are bound as parameters. Text search escapes SQL wildcard characters so a literal `%` or `_` does not unexpectedly broaden a search.

The CSV export uses the same record filters as the inspection list and exports all matching rows rather than only the displayed page. Text is rendered through escaped templates, and exported spreadsheet text is protected against formula interpretation. The local server and deployment boundaries are described in the [README](README.md).

## Data quality is part of the result

The quality view makes limitations inspectable rather than correcting them invisibly. It reports missing identity and classification fields, blank violation text, parsed and unparsed occurrences, repeated codes, possible duplicate-event groups, and database integrity checks.

Possible duplicate events are flagged using a documented combination of group, date, inspection type, and outcome. They remain separate when the source supplies separate inspection identifiers. The flag suggests records to examine; it does not establish that an inspection was mistakenly duplicated.

Source counts, hashes, and cohort boundaries support reproducibility. Foreign-key and integrity checks assess the database structure. Neither kind of check proves that an inspector's finding was correct or that every inspection conducted in the city appears in the public file.

## Practical use and trade-offs

An analyst can compare like inspection types over a specified period, examine which recorded codes recur, open the underlying source wording, and identify records that require manual data-quality review. A policy or operations discussion can then cite the exact cohort and denominator used.

| Design choice | Benefit | Cost or limitation |
|---|---|---|
| Full fixed-year source query | Reproducible selection without choosing only favorable outcomes | A later source revision requires a separately documented snapshot |
| Conservative establishment grouping | Avoids unsupported identity merges | Address variations and missing licenses can split related records |
| Occurrence bridge with raw text | Supports relational queries while retaining parser evidence | More storage and joins than a single flat table |
| Distinct-event denominators | Prevents violation count from inflating inspection totals | Analysts must choose explicitly between occurrence and event questions |
| Read-only SQLite and server-rendered Flask | Small local application with no paid database or API dependency during use | No live synchronization, shared editing, or multi-user operational workflow |
| Descriptive summaries | Transparent calculations that can be traced to source records | No causal attribution, current-safety assessment, or forecast |

The source risk field is an observed source classification, not a score predicted by this project. Inspections are not a random sample of all establishments or all operating days; inspection types, repeat visits, and source coverage can affect comparisons. Findings describe the recorded inspection time. The application does not recommend restaurants or infer current safety from historical outcomes.

See [data/README.md](data/README.md) for the source, field selection, transformations, retrieval evidence, and City data-use terms. Relational-design concepts are informed by Scott Tilley's *Systems Analysis and Design*, 13th edition (Cengage, 2025); the implementation applies those concepts to this public inspection dataset.
