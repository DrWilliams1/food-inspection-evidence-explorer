"""Reproduce descriptive findings and relational checks from the real snapshot.

Each run builds a temporary database. It does not modify the application's
local database, download new records, or create synthetic inspection events.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from core import Explorer, build_database


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "data" / "inspections.json.gz"
PROVENANCE = ROOT / "data" / "provenance.json"
ASSESSED = {"Pass", "Pass w/ Conditions", "Fail"}


def _rate(failures: int, denominator: int) -> float | None:
    return failures / denominator * 100 if denominator else None


def run_analysis(source_path=SOURCE, provenance_path=PROVENANCE):
    """Return a deterministic evidence report using every captured 2025 event."""
    source_path = Path(source_path)
    provenance_path = Path(provenance_path) if provenance_path else None
    compressed = source_path.read_bytes()
    raw_bytes = gzip.decompress(compressed)
    source_rows = json.loads(raw_bytes)
    source_outcomes = Counter(row.get("results", "") for row in source_rows)
    source_months = Counter(row["inspection_date"][:7] for row in source_rows)
    source_assessed = sum(source_outcomes[value] for value in ASSESSED)
    source_segments = sum(bool(segment.strip()) for row in source_rows
                          for segment in (row.get("violations") or "").split("|"))
    source_by_id = {int(row["inspection_id"]): row for row in source_rows}
    checks = []

    def check(name, condition, observed=None):
        entry = {"name": name, "passed": bool(condition)}
        if observed is not None:
            entry["observed"] = observed
        checks.append(entry)
        if not condition:
            raise AssertionError(f"Analysis reconciliation failed: {name}")

    with tempfile.TemporaryDirectory(prefix="inspection_analysis_") as temporary:
        database = Path(temporary) / "inspections.sqlite3"
        build_database(database, source_path, provenance_path)
        explorer = Explorer(database)
        overview = explorer.overview()
        quality = explorer.quality()
        violations = explorer.violations()
        schema = explorer.schema_info()

        check("Every captured source event is imported", overview["total"] == len(source_rows), overview["total"])
        check("Source event identifiers are unique", len({row["inspection_id"] for row in source_rows}) == len(source_rows))
        check("Assessed denominator uses exactly the three stated outcomes", overview["assessed"] == source_assessed, source_assessed)
        check("Failure count matches original source outcomes", overview["fail"] == source_outcomes["Fail"], overview["fail"])
        check("Pass count matches original source outcomes", overview["pass_count"] == source_outcomes["Pass"])
        check("Conditional pass count matches original source outcomes", overview["conditional"] == source_outcomes["Pass w/ Conditions"])
        check("All outcomes reconcile without discarding non-assessed events", overview["total"] == overview["assessed"] + overview["other"])
        expected_rate = _rate(source_outcomes["Fail"], source_assessed)
        check("Reported failure rate uses the assessed denominator", overview["fail_rate"] is None if expected_rate is None else abs(overview["fail_rate"] - expected_rate) < 0.000001)
        check("Monthly event counts reproduce original source dates", {row["month"]: row["total"] for row in overview["monthly"]} == {f"2025-{month:02d}": source_months[f"2025-{month:02d}"] for month in range(1, 13)})
        check("Monthly assessment denominators reconcile with the full cohort", sum(row["assessed"] for row in overview["monthly"]) == overview["assessed"])
        check("Foreign-key and database integrity checks pass", quality["integrity_ok"] and not quality["foreign_key_errors"])
        check("Imported violation segments partition into parsed and unparsed rows", quality["violation_segments"] == quality["parsed_segments"] + quality["unparsed_segments"])
        check("Every nonblank pipe-separated source segment is retained", quality["violation_segments"] == source_segments, source_segments)

        # A read-only connection independently demonstrates the many-to-many
        # counting problem. These fixed queries are not exposed to app users.
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            fanout = dict(connection.execute("""
                SELECT COUNT(*) AS left_join_rows,
                       COUNT(DISTINCT i.inspection_id) AS distinct_inspection_ids
                FROM inspections AS i
                LEFT JOIN inspection_violations AS v
                  ON i.inspection_id = v.inspection_id
            """).fetchone())
            coded = dict(connection.execute("""
                SELECT COUNT(*) AS coded_occurrences,
                       COUNT(DISTINCT inspection_id) AS inspections_with_coded_occurrence
                FROM inspection_violations WHERE code IS NOT NULL
            """).fetchone())
            fanout.update(coded)
            fanout["inspection_events"] = overview["total"]
            fanout["extra_join_rows"] = fanout["left_join_rows"] - overview["total"]
            fanout["join_rows_per_inspection"] = fanout["left_join_rows"] / overview["total"] if overview["total"] else None
            first_id = connection.execute("SELECT MIN(inspection_id) FROM inspections").fetchone()[0]
            by_code = {
                row["code"]: (row["inspection_count"], row["occurrences"])
                for row in connection.execute("""
                    SELECT code, COUNT(DISTINCT inspection_id) AS inspection_count,
                           COUNT(*) AS occurrences
                    FROM inspection_violations WHERE code IS NOT NULL GROUP BY code
                """)
            }
            source_records_preserved = all(
                json.loads(row["raw_json"]) == source_by_id[row["inspection_id"]]
                for row in connection.execute("SELECT inspection_id,raw_json FROM inspections")
            )

        check("Distinct inspection IDs survive the violation join", fanout["distinct_inspection_ids"] == overview["total"])
        check("Every imported event preserves its exact captured source record", source_records_preserved)
        check("Per-code analysis counts distinct inspections and retains occurrences", all(by_code[row["code"]] == (row["inspection_count"], row["occurrences"]) for row in violations["rows"]) and len(by_code) == len(violations["rows"]))
        check("Coded-occurrence counts agree across independent queries", fanout["coded_occurrences"] == quality["parsed_segments"])
        check("Inspections with coded violations agree across independent queries", fanout["inspections_with_coded_occurrence"] == violations["with_coded_violations"])

        sample = explorer.inspection(first_id)
        source_sample = next(row for row in source_rows if int(row["inspection_id"]) == first_id)
        check("An inspection detail retains its exact captured source record", sample["source_record"] == source_sample)
        trace = {
            "selection": "Smallest source inspection ID in the captured cohort; not selected by result",
            "inspection_id": first_id,
            "inspection_date": source_sample["inspection_date"][:10],
            "result": source_sample.get("results", ""),
            "source_url": sample["source_url"],
            "source_record_preserved": sample["source_record"] == source_sample,
            "violation_occurrences": len(sample["violations"]),
            "note": "This historical event is not a statement about current establishment conditions.",
        }
        if violations["rows"]:
            selected = violations["rows"][0]
            filtered = explorer.search({"code": selected["code"], "page_size": 1})
            check("A violation filter returns distinct matching events", filtered["total"] == selected["inspection_count"])

        report = {
            "report_version": 1,
            "analysis_type": "Descriptive analysis of actual recorded inspection events; no synthetic business activity",
            "cohort": {"start_date": "2025-01-01", "end_date": "2025-12-31", "date_field": "inspection_date", "event_count": len(source_rows)},
            "source": {"publisher": "City of Chicago, Department of Public Health", "dataset_id": "4ijn-s7e5", "file": "data/inspections.json.gz", "compressed_sha256": hashlib.sha256(compressed).hexdigest(), "uncompressed_sha256": hashlib.sha256(raw_bytes).hexdigest()},
            "definitions": {
                "assessed_outcomes": sorted(ASSESSED),
                "failure_rate": "Fail / (Pass + Pass w/ Conditions + Fail) * 100; null when the denominator is zero",
                "other_outcomes": "All source outcomes outside the three assessed outcomes remain in event totals and are reported separately",
                "record_group": "Documented license-plus-location grouping for this snapshot; not a verified legal business identity",
                "violation_frequency": "Distinct inspections containing a code, with occurrence counts retained separately",
                "comparison_threshold": "Facility/risk comparison rows require at least 20 assessed events by default",
            },
            "overview": overview,
            "quality": quality,
            "violation_analysis": violations,
            "join_fanout": fanout,
            "source_trace": trace,
            "schema": schema,
            "verification": {"passed": sum(check["passed"] for check in checks), "failed": sum(not check["passed"] for check in checks), "checks": checks},
            "limitations": [
                "Inspection outcomes describe findings at the recorded inspection time, not current conditions or a recommendation to visit an establishment.",
                "Inspections are operational observations, not a randomized sample of every establishment or every day.",
                "Recorded risk classifications are source attributes, not predictions made by this project.",
                "Potential duplicate source reports are flagged and retained; a matching group/date/type/result is not proof of duplication.",
                "Group histories cover only the captured 2025 cohort, and conservative grouping may split records that belong to the same real establishment.",
                "Observed frequencies are descriptive; they do not establish causes, regulatory priority, future outcomes, or program impact.",
            ],
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--provenance", type=Path, default=PROVENANCE)
    parser.add_argument("--output", type=Path, default=ROOT / "results" / "analysis.json")
    args = parser.parse_args()
    report = run_analysis(args.source, args.provenance)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = {"inspection_events": report["overview"]["total"], "assessed_events": report["overview"]["assessed"], "failures": report["overview"]["fail"], "failure_rate_percent": report["overview"]["fail_rate"], "verification": {"passed": report["verification"]["passed"], "failed": report["verification"]["failed"]}, "join_fanout": report["join_fanout"]}
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
