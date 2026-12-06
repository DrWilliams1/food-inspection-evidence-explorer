PRAGMA application_id = 1179209296;
PRAGMA user_version = 1;

CREATE TABLE snapshot (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE establishment_groups (
 group_id TEXT PRIMARY KEY,
 license TEXT NOT NULL,
 address TEXT NOT NULL,
 city TEXT NOT NULL,
 state TEXT NOT NULL,
 zip TEXT NOT NULL,
 identity_method TEXT NOT NULL CHECK(identity_method IN ('license_address','inspection_isolated'))
);
CREATE TABLE inspections (
 inspection_id INTEGER PRIMARY KEY CHECK(inspection_id>0),
 group_id TEXT NOT NULL REFERENCES establishment_groups(group_id),
 inspection_date TEXT NOT NULL,
 dba_name TEXT NOT NULL,
 aka_name TEXT NOT NULL,
 facility_type TEXT NOT NULL,
 risk TEXT NOT NULL,
 inspection_type TEXT NOT NULL,
 result TEXT NOT NULL,
 raw_json TEXT NOT NULL,
 raw_violations TEXT NOT NULL,
 parse_status TEXT NOT NULL CHECK(parse_status IN ('empty','parsed','partial','unparsed'))
);
CREATE TABLE violation_codes (
 code INTEGER PRIMARY KEY CHECK(code BETWEEN 1 AND 999),
 title TEXT NOT NULL
);
CREATE TABLE inspection_violations (
 inspection_id INTEGER NOT NULL REFERENCES inspections(inspection_id),
 ordinal INTEGER NOT NULL CHECK(ordinal>0),
 code INTEGER REFERENCES violation_codes(code),
 heading TEXT NOT NULL,
 comment TEXT NOT NULL,
 raw_segment TEXT NOT NULL,
 parse_status TEXT NOT NULL CHECK(parse_status IN ('parsed','unparsed')),
 PRIMARY KEY(inspection_id,ordinal),
 CHECK((parse_status='parsed' AND code IS NOT NULL) OR (parse_status='unparsed' AND code IS NULL))
);
CREATE INDEX inspection_date_index ON inspections(inspection_date DESC,inspection_id DESC);
CREATE INDEX inspection_group_index ON inspections(group_id,inspection_date DESC,inspection_id DESC);
CREATE INDEX inspection_result_index ON inspections(result,inspection_date);
CREATE INDEX inspection_type_index ON inspections(inspection_type,facility_type);
CREATE INDEX violation_code_index ON inspection_violations(code,inspection_id);
