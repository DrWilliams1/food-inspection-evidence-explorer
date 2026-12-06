"""Capture and verify a full-year Chicago food-inspection source snapshot.

The default verifies committed evidence offline. A download always requires a
new empty directory and never silently replaces an application's source data.
Only Python's standard library is required; no key or paid service is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DATASET_ID = "4ijn-s7e5"
BASE_URL = "https://data.cityofchicago.org"
SOURCE_URL = BASE_URL + "/Health-Human-Services/Food-Inspections/" + DATASET_ID
METADATA_URL = BASE_URL + "/api/views/" + DATASET_ID + ".json"
TERMS_URL = "https://www.chicago.gov/city/en/narr/foia/data_disclaimer.html"
CITY_HOSTED_TERMS_URL = "https://webapps1.chicago.gov/ChicagoTif/disclaimer.html"
START = "2025-01-01T00:00:00"
END = "2026-01-01T00:00:00"
WHERE = f"inspection_date >= '{START}' AND inspection_date < '{END}'"
MAX_ROWS = 50_000
PAGE_SIZE = 2_000
FIELDS = ["inspection_id", "dba_name", "aka_name", "license_", "facility_type", "risk",
          "address", "city", "state", "zip", "inspection_date", "inspection_type", "results", "violations"]
NOTICE = (
    "This site provides applications using data that has been modified for use from its original source, "
    "www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims "
    "as to the content, accuracy, timeliness, or completeness of any of the data provided at this site. "
    "The data provided at this site is subject to change at any time. It is understood that the data "
    "provided at this site is being used at one's own risk."
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def api_url(**query: str) -> str:
    return BASE_URL + "/resource/" + DATASET_ID + ".json?" + urllib.parse.urlencode(query)


def request_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": "FoodInspectionEvidenceExplorer/1.0 (public-data research)",
        "Accept": "application/json",
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in (502, 503, 504) or attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def validate_records(rows: object) -> list[dict]:
    """Validate source identity/cohort without rewriting source field values."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty JSON list of inspection records")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - set(FIELDS):
            raise ValueError("Source record is not an object of the selected fields")
        identity = row.get("inspection_id")
        if not isinstance(identity, str) or not identity.isascii() or not identity.isdecimal() or int(identity) <= 0:
            raise ValueError("Inspection IDs must be positive integer source strings")
        if identity in seen:
            raise ValueError(f"Duplicate source inspection ID: {identity}")
        seen.add(identity)
        date = row.get("inspection_date")
        if not isinstance(date, str):
            raise ValueError(f"Missing inspection date: {identity}")
        dt = datetime.fromisoformat(date)
        if dt.tzinfo is not None or not datetime(2025, 1, 1) <= dt < datetime(2026, 1, 1):
            raise ValueError(f"Inspection outside the stated 2025 local-date cohort: {identity}")
        if any(value is not None and not isinstance(value, str) for value in row.values()):
            raise ValueError(f"Unexpected source field type in inspection {identity}")
    if [int(row["inspection_id"]) for row in rows] != sorted(int(row["inspection_id"]) for row in rows):
        raise ValueError("Source snapshot is not in the requested inspection-ID order")
    return rows


def read_source(path: Path | str = DATA_DIR / "inspections.json.gz") -> list[dict]:
    """Read raw source keys from a saved gzip file (or its containing directory)."""
    path = Path(path)
    if path.is_dir():
        path = path / "inspections.json.gz"
    return validate_records(json.loads(gzip.decompress(path.read_bytes())))


def summarize_records(rows: list[dict]) -> dict:
    dates = [row["inspection_date"][:10] for row in rows]
    missing = {field:sum(row.get(field) in (None, "") for row in rows) for field in FIELDS}
    results = Counter(row.get("results") or "(missing)" for row in rows)
    adjudicated = sum(results.get(label, 0) for label in ("Pass", "Pass w/ Conditions", "Fail"))
    return {
        "record_count":len(rows), "unique_inspection_ids":len({r["inspection_id"] for r in rows}),
        "first_inspection_date":min(dates), "last_inspection_date":max(dates),
        "monthly_counts":dict(sorted(Counter(d[:7] for d in dates).items())),
        "result_counts":dict(sorted(results.items())),
        "adjudicated_outcome_count":adjudicated,
        "other_outcome_count":len(rows)-adjudicated,
        "missing_or_blank_fields":missing,
    }


def download_snapshot(destination: Path) -> dict:
    """Download one bounded, ordered full-year cohort and retain its exact bytes."""
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Output directory must be new or empty; existing snapshots are preserved")
    destination.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    metadata_before_bytes = request_bytes(METADATA_URL)
    metadata_before = json.loads(metadata_before_bytes)
    actual_columns = {column["fieldName"] for column in metadata_before["columns"]}
    if not set(FIELDS) <= actual_columns:
        raise ValueError("The source schema changed; review the selected fields")
    if metadata_before.get("licenseId") != "SEE_TERMS_OF_USE":
        raise ValueError("The source license metadata changed; review its current terms")
    count_url = api_url(**{"$select":"count(*)", "$where":WHERE})
    count_before = int(json.loads(request_bytes(count_url))[0]["count"])
    if not 0 < count_before < MAX_ROWS:
        raise ValueError("Cohort is empty or reached the row limit; review the query/pagination")
    pages, records = [], []
    for offset in range(0, count_before, PAGE_SIZE):
        query_url = api_url(**{"$select":",".join(FIELDS), "$where":WHERE,
                              "$order":"inspection_id ASC", "$limit":str(PAGE_SIZE),
                              "$offset":str(offset)})
        page_raw = request_bytes(query_url)
        page_rows = json.loads(page_raw)
        if not isinstance(page_rows, list) or len(page_rows) != min(PAGE_SIZE, count_before-offset):
            raise ValueError("Source page is incomplete")
        pages.append({"query_url":query_url, "offset":offset, "row_count":len(page_rows),
                      "sha256":sha256(page_raw), "bytes":len(page_raw),
                      "body_utf8":page_raw.decode("utf-8")})
        records.extend(page_rows)
        print(f"Captured {len(records):,} / {count_before:,} source records", flush=True)
    validate_records(records)
    raw = json_bytes(records)
    count_after = int(json.loads(request_bytes(count_url))[0]["count"])
    metadata_after = json.loads(request_bytes(METADATA_URL))
    if count_before != len(records) or count_after != len(records):
        raise ValueError("The source cohort count changed or the response was incomplete")
    if metadata_before["rowsUpdatedAt"] != metadata_after["rowsUpdatedAt"]:
        raise ValueError("The source changed during the download; no snapshot was committed")
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    pages_raw = json_bytes({"pages":pages})
    pages_compressed = gzip.compress(pages_raw, compresslevel=9, mtime=0)
    provenance = {
        "schema_version":1, "publisher":"City of Chicago, Department of Public Health",
        "dataset_id":DATASET_ID, "dataset_title":metadata_before["name"],
        "source_url":SOURCE_URL, "metadata_url":METADATA_URL,
        "query_urls":[page["query_url"] for page in pages], "count_query_url":count_url,
        "cohort":{"start_inclusive":START, "end_exclusive":END,
                  "date_interpretation":"Source inspection dates are local floating timestamps; no UTC conversion is applied.",
                  "selection":"Every source record in calendar year 2025, with no result/type/facility sampling.",
                  "order":"inspection_id ASC", "maximum_cohort_rows":MAX_ROWS,
                  "requested_page_size":PAGE_SIZE, "page_count":len(pages)},
        "fields":FIELDS,
        "retrieval_started_at_utc":started, "retrieval_completed_at_utc":utc_now(),
        "source_rows_updated_at_utc":datetime.fromtimestamp(metadata_before["rowsUpdatedAt"], timezone.utc).isoformat(timespec="seconds"),
        "rows_updated_at_before":metadata_before["rowsUpdatedAt"],
        "rows_updated_at_after":metadata_after["rowsUpdatedAt"],
        "count_before":count_before, "count_after":count_after,
        "snapshot_consistency":"Count and dataset rowsUpdatedAt were unchanged around the fetch; this is not a provider-guaranteed transactional snapshot.",
        "files":{
            "inspections.json.gz":{"sha256":sha256(compressed), "bytes":len(compressed),
                                    "decompressed_sha256":sha256(raw), "decompressed_bytes":len(raw),
                                    "meaning":"Canonical JSON concatenation of the source pages; original keys and values preserved; gzip mtime=0"},
            "source_pages.json.gz":{"sha256":sha256(pages_compressed), "bytes":len(pages_compressed),
                                       "decompressed_sha256":sha256(pages_raw),
                                       "decompressed_bytes":len(pages_raw),
                                       "meaning":"Exact selected-field API page response bytes retained as UTF-8 strings, with each page URL/count/hash"},
            "source_metadata.json":{"sha256":sha256(metadata_before_bytes), "bytes":len(metadata_before_bytes),
                                    "meaning":"Exact source metadata response fetched before the data"},
        },
        "source_terms":{
            "metadata_license_id":"SEE_TERMS_OF_USE", "metadata_license_label":"See Terms of Use",
            "portal_terms_url":TERMS_URL, "official_city_terms_copy_url":CITY_HOSTED_TERMS_URL,
            "verification_note":"The portal footer links the City data-disclaimer page. Its canonical page could not be fetched in this environment; the same City-hosted data-use notice and terms were read at the official Chicago TIF disclaimer URL. No ODbL, public-domain, or software-license claim is made for source records.",
            "required_application_notice":NOTICE,
        },
        "summary":summarize_records(records),
        "source_limitations":[
            "Records reflect findings reported at the time of the inspection, not current establishment conditions.",
            "The City warns that duplicate inspection reports may remain; unique inspection IDs do not prove unique real-world visits.",
            "Non-adjudicated outcomes such as Out of Business and No Entry remain included and are not recoded as passes or failures.",
            "The 2025 cohort excludes earlier/later history and all records lacking a date qualifying for the source query.",
            "No customer, service-job, inspection, outcome, or violation values are fabricated.",
        ],
    }
    (destination / "inspections.json.gz").write_bytes(compressed)
    (destination / "source_pages.json.gz").write_bytes(pages_compressed)
    (destination / "source_metadata.json").write_bytes(metadata_before_bytes)
    (destination / "provenance.json").write_bytes(json_bytes(provenance))
    return verify_data(destination)


def verify_data(directory: Path | str = DATA_DIR) -> dict:
    """Verify file identity, source schema/cohort, raw counts, and saved summaries."""
    directory = Path(directory)
    provenance = json.loads((directory / "provenance.json").read_bytes())
    if provenance["dataset_id"] != DATASET_ID or provenance["fields"] != FIELDS:
        raise ValueError("Snapshot refers to a different dataset or field selection")
    if provenance["cohort"]["start_inclusive"] != START or provenance["cohort"]["end_exclusive"] != END:
        raise ValueError("Snapshot cohort differs from the supported 2025 cohort")
    for name, evidence in provenance["files"].items():
        content = (directory / name).read_bytes()
        if sha256(content) != evidence["sha256"] or len(content) != evidence["bytes"]:
            raise ValueError(f"File identity mismatch: {name}")
    compressed = (directory / "inspections.json.gz").read_bytes()
    raw = gzip.decompress(compressed)
    expected = provenance["files"]["inspections.json.gz"]
    if sha256(raw) != expected["decompressed_sha256"] or len(raw) != expected["decompressed_bytes"]:
        raise ValueError("Decompressed source response does not match its receipt")
    rows = validate_records(json.loads(raw))
    pages_raw = gzip.decompress((directory / "source_pages.json.gz").read_bytes())
    pages_expected = provenance["files"]["source_pages.json.gz"]
    if sha256(pages_raw) != pages_expected["decompressed_sha256"] or len(pages_raw) != pages_expected["decompressed_bytes"]:
        raise ValueError("Source-page evidence checksum mismatch")
    pages = json.loads(pages_raw)["pages"]
    if len(pages) != provenance["cohort"]["page_count"] or [p["query_url"] for p in pages] != provenance["query_urls"]:
        raise ValueError("Source-page manifest mismatch")
    rebuilt = []
    for page in pages:
        body = page["body_utf8"].encode("utf-8")
        if sha256(body) != page["sha256"] or len(body) != page["bytes"]:
            raise ValueError("Exact API page response checksum mismatch")
        part = json.loads(body)
        if not isinstance(part,list) or len(part) != page["row_count"] or page["offset"] != len(rebuilt):
            raise ValueError("Source-page ordering or count mismatch")
        rebuilt.extend(part)
    if json_bytes(rebuilt) != raw:
        raise ValueError("Combined records differ from the exact source pages")
    metadata = json.loads((directory / "source_metadata.json").read_bytes())
    if metadata["id"] != DATASET_ID or metadata.get("licenseId") != "SEE_TERMS_OF_USE":
        raise ValueError("Source metadata identity/license mismatch")
    if metadata["rowsUpdatedAt"] != provenance["rows_updated_at_before"] or provenance["rows_updated_at_before"] != provenance["rows_updated_at_after"]:
        raise ValueError("Source update-time consistency mismatch")
    if not len(rows) == provenance["count_before"] == provenance["count_after"]:
        raise ValueError("Source cohort-count consistency mismatch")
    if summarize_records(rows) != provenance["summary"]:
        raise ValueError("Saved record summary differs from raw observations")
    return {"status":"passed", "record_count":len(rows),
            "cohort":"2025-01-01 through 2025-12-31", "source_sha256":sha256(raw),
            "compressed_sha256":sha256(compressed), "result_counts":provenance["summary"]["result_counts"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", help="Download into a new empty --output directory")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-dir", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    if args.download:
        if args.output is None:
            parser.error("--download requires a new --output directory")
        report = download_snapshot(args.output)
    else:
        if args.output is not None:
            parser.error("--output requires --download")
        report = verify_data(args.source_dir)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
