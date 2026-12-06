"""Behavioral checks using small, explicitly synthetic inspection fixtures."""
from copy import deepcopy
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from core import Explorer, NotFoundError, ValidationError, build_database


def fixture_records():
    """Authored fixtures only; none contributes to the published real-data results."""
    def event(i, day, name, license_number, address, result, **updates):
        row = {
            'inspection_id': str(i), 'inspection_date': day + 'T00:00:00.000',
            'dba_name': name, 'aka_name': '', 'license_': str(license_number),
            'address': address, 'city': 'CHICAGO', 'state': 'IL', 'zip': '60601',
            'facility_type': 'Restaurant', 'risk': 'Risk 1 (High)',
            'inspection_type': 'Canvass', 'results': result, 'violations': '',
        }
        row.update(updates)
        return row
    return [
        event(1, '2025-01-05', 'Alpha Cafe', 100, '10 MAIN ST', 'Fail',
              violations='10. HANDWASHING - Comments: Sink A | 10. HANDWASHING - Comments: Sink B | Unmatched source segment'),
        event(2, '2025-02-05', 'Alpha Renamed', 100, '  10   main st ', 'Pass',
              city='chicago', risk='Risk 2 (Medium)', inspection_type='Canvass Re-Inspection',
              violations='10. HANDWASHING - Comments: Corrected fixture observation'),
        event(3, '2025-01-06', 'Other Address', 100, '20 MAIN ST', 'Pass w/ Conditions',
              facility_type='Grocery Store', risk='Risk 2 (Medium)',
              violations='20. FOOD STORAGE - Comments: Fixture observation'),
        event(4, '2025-01-07', 'Zero License A', 0, '30 MAIN ST', 'Not Ready'),
        event(5, '2025-01-08', 'Zero License B', 0, '30 MAIN ST', 'Out of Business',
              inspection_type='Non-Inspection', violations='Free-text source observation'),
        event(6, '2025-03-05', 'Percent 100% Cafe', 200, '40 MAIN ST', 'Pass',
              facility_type='School', risk='Risk 3 (Low)'),
        event(7, '2025-03-05', 'Under_score Cafe', 200, '40 MAIN ST', 'Pass',
              facility_type='School', risk='Risk 3 (Low)',
              violations='20. FOOD STORAGE - Comments: A second actual occurrence in fixture'),
        event(8, '2025-04-01', '<script>alert(1)</script> Cafe', '', '', 'Fail',
              facility_type='', risk='', inspection_type='Complaint',
              violations='30. SANITATION'),
        event(9, '2025-04-02', '=2+3', 300, '50 MAIN ST', 'Pass'),
        event(10, '2025-05-01', 'Different ZIP', 100, '10 MAIN ST', 'Fail', zip='60602'),
        event(11, '2025-06-01', 'Back\\Slash Cafe', 400, '60 MAIN ST', 'Pass'),
        event(12, '2025-07-01', 'Missing License', '', '70 MAIN ST', 'No Entry'),
    ]


def write_source(path, records):
    payload = json.dumps(records, ensure_ascii=False, sort_keys=True).encode()
    Path(path).write_bytes(gzip.compress(payload, mtime=0))


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'fixture.sqlite3'
        self.source = Path(self.tmp.name) / 'inspections.json.gz'
        self.records = fixture_records()
        write_source(self.source, self.records)
        build_database(self.db, self.source, None)
        self.explorer = Explorer(self.db)

    def record(self, inspection_id):
        return next(r for r in self.records if int(r['inspection_id']) == inspection_id)


class CoreBehaviorTests(FixtureCase):
    def test_assessed_denominator_excludes_nonassessment_outcomes(self):
        overview = self.explorer.overview()
        self.assertEqual(12, overview['total'])
        self.assertEqual(9, overview['assessed'])
        self.assertEqual(3, overview['fail'])
        self.assertEqual(5, overview['pass_count'])
        self.assertEqual(1, overview['conditional'])
        self.assertEqual(3, overview['other'])
        self.assertAlmostEqual(100 / 3, overview['fail_rate'], places=5)
        self.assertEqual(12, sum(x['count'] for x in overview['outcomes']))

    def test_nonassessment_and_empty_selections_have_no_failure_rate(self):
        other = self.explorer.overview({'result': 'Out of Business'})
        self.assertEqual((1, 0, 0, 1), (other['total'], other['assessed'], other['fail'], other['other']))
        self.assertIsNone(other['fail_rate'])
        empty = self.explorer.overview({'q': 'No such fixture establishment'})
        self.assertEqual(0, empty['total'])
        self.assertIsNone(empty['fail_rate'])
        self.assertEqual([], empty['top_codes'])

    def test_monthly_counts_include_zero_months_and_correct_denominators(self):
        monthly = {r['month']: r for r in self.explorer.overview()['monthly']}
        self.assertEqual(12, len(monthly))
        self.assertEqual((4, 2, 1), tuple(monthly['2025-01'][k] for k in ('total', 'assessed', 'fail')))
        self.assertEqual(50, monthly['2025-01']['fail_rate'])
        self.assertEqual(0, monthly['2025-08']['total'])
        self.assertIsNone(monthly['2025-08']['fail_rate'])
        self.assertEqual(1, monthly['2025-07']['total'])
        self.assertIsNone(monthly['2025-07']['fail_rate'])
        self.assertEqual(12, sum(r['total'] for r in monthly.values()))

    def test_group_comparisons_require_the_assessed_sample_threshold(self):
        rows = self.explorer.overview({'min_count': 4})['facility_types']
        self.assertEqual(['Restaurant'], [r['label'] for r in rows])
        self.assertEqual((5, 2), (rows[0]['assessed'], rows[0]['fail']))
        self.assertEqual(40, rows[0]['fail_rate'])
        self.assertEqual([], self.explorer.overview()['facility_types'])

    def test_license_address_zip_grouping_preserves_uncertain_identities(self):
        groups = {i: self.explorer.inspection(i)['group_id'] for i in range(1, 13)}
        self.assertEqual(groups[1], groups[2])
        self.assertNotEqual(groups[1], groups[3])
        self.assertNotEqual(groups[1], groups[10])
        self.assertNotEqual(groups[4], groups[5])
        self.assertNotEqual(groups[8], groups[12])
        self.assertEqual(groups[6], groups[7])
        self.assertEqual(10, len(set(groups.values())))

    def test_group_history_keeps_event_time_names_risk_and_source_values(self):
        group_id = self.explorer.inspection(1)['group_id']
        history = self.explorer.group(group_id)
        self.assertEqual(2, history['total'])
        self.assertEqual([2, 1], [r['inspection_id'] for r in history['inspections']])
        self.assertEqual('Alpha Renamed', history['display_name'])
        self.assertEqual('Risk 1 (High)', self.explorer.inspection(1)['risk'])
        self.assertEqual('Risk 2 (Medium)', self.explorer.inspection(2)['risk'])
        self.assertEqual(self.record(2), self.explorer.inspection(2)['source_record'])
        self.assertEqual(50, history['fail_rate'])

    def test_repeated_violation_codes_do_not_multiply_inspection_counts(self):
        result = self.explorer.violations()
        codes = {r['code']: r for r in result['rows']}
        self.assertEqual((2, 3, 1), tuple(codes[10][k] for k in ('inspection_count', 'occurrences', 'fail_inspections')))
        self.assertEqual((2, 2, 0), tuple(codes[20][k] for k in ('inspection_count', 'occurrences', 'fail_inspections')))
        self.assertEqual(5, result['with_coded_violations'])
        self.assertEqual(2, self.explorer.search({'code': 10})['total'])
        self.assertEqual(2, self.explorer.overview({'code': 10})['total'])
        self.assertEqual(50, self.explorer.overview({'code': 10})['fail_rate'])

    def test_unparsed_segments_and_original_raw_text_are_retained(self):
        detail = self.explorer.inspection(1)
        self.assertEqual(self.record(1)['violations'], detail['raw_violations'])
        self.assertEqual('partial', detail['parse_status'])
        self.assertEqual(3, len(detail['violations']))
        self.assertEqual([10, 10, None], [v['code'] for v in detail['violations']])
        self.assertIn('Unmatched source segment', detail['violations'][2]['raw_segment'])
        self.assertEqual('unparsed', self.explorer.inspection(5)['parse_status'])
        self.assertEqual(30, self.explorer.inspection(8)['violations'][0]['code'])
        self.assertEqual('empty', self.explorer.inspection(4)['parse_status'])

    def test_quality_reconciles_rows_segments_missing_identity_and_duplicates(self):
        quality = self.explorer.quality()
        self.assertEqual((12, 12, 10), tuple(quality[k] for k in ('source_rows', 'imported_rows', 'group_count')))
        self.assertEqual(4, quality['isolated_identity_rows'])
        self.assertEqual(4, quality['missing_license_rows'])
        self.assertEqual(1, quality['missing_address_rows'])
        self.assertEqual(1, quality['missing_facility_type_rows'])
        self.assertEqual(1, quality['missing_risk_rows'])
        self.assertEqual((8, 6, 2), tuple(quality[k] for k in ('violation_segments', 'parsed_segments', 'unparsed_segments')))
        self.assertEqual(1, quality['duplicate_code_occurrences'])
        self.assertEqual(1, quality['duplicate_event_candidate_groups'])
        self.assertEqual([], quality['foreign_key_errors'])
        self.assertTrue(quality['integrity_ok'])

    def test_text_search_is_literal_and_does_not_accept_sql_injection(self):
        for query, expected in [('%', [6]), ('_', [7]), ('\\', [11]), ('alpha', [2, 1])]:
            with self.subTest(query=query):
                rows = self.explorer.search({'q': query})['rows']
                self.assertEqual(expected, [r['inspection_id'] for r in rows])
        self.assertEqual(0, self.explorer.search({'q': "' OR 1=1 --"})['total'])
        self.assertEqual(12, self.explorer.overview()['total'])

    def test_filters_intersect_instead_of_leaking_other_rows(self):
        result = self.explorer.search({'start_date': '2025-01-01', 'end_date': '2025-01-31',
                                      'facility_type': 'Restaurant', 'risk': 'Risk 1 (High)',
                                      'result': 'Fail', 'inspection_type': 'Canvass', 'code': 10})
        self.assertEqual([1], [r['inspection_id'] for r in result['rows']])
        overview = self.explorer.overview({'start_date': '2025-04-01', 'end_date': '2025-04-02'})
        self.assertEqual(2, overview['total'])
        self.assertEqual(50, overview['fail_rate'])

    def test_invalid_calendar_ranges_enums_and_numbers_are_rejected(self):
        invalid = [
            {'start_date': '2025-02-30'}, {'start_date': '2025-1-01'},
            {'start_date': '2024-12-31'}, {'end_date': '2026-01-01'},
            {'start_date': '2025-02-01', 'end_date': '2025-01-01'},
            {'result': 'Not a valid outcome'}, {'risk': 'invented'},
            {'facility_type': 'invented'}, {'inspection_type': 'invented'},
            {'code': 0}, {'code': 1000}, {'code': '1 OR 1=1'},
            {'page': 0}, {'page': -1}, {'page': '²'}, {'page': '9'*5000},
            {'page_size': 101}, {'min_count': 0}, {'q': 'x'*101},
        ]
        for filters in invalid:
            with self.subTest(filters=str(filters)[:100]):
                with self.assertRaises(ValidationError):
                    self.explorer.search(filters)

    def test_pagination_is_stable_clamps_last_page_and_export_covers_all_matches(self):
        first = self.explorer.search({'page': 1, 'page_size': 5})
        second = self.explorer.search({'page': 2, 'page_size': 5})
        last = self.explorer.search({'page': 999, 'page_size': 5})
        self.assertEqual((12, 3), (first['total'], first['pages']))
        self.assertEqual([12, 11, 10, 9, 8], [r['inspection_id'] for r in first['rows']])
        self.assertEqual([7, 6, 2, 5, 4], [r['inspection_id'] for r in second['rows']])
        self.assertEqual((3, [3, 1]), (last['page'], [r['inspection_id'] for r in last['rows']]))
        exported = list(self.explorer.export_rows({'page': 2, 'page_size': 1, 'q': 'Alpha'}))
        self.assertEqual([2, 1], [r['inspection_id'] for r in exported])
        empty = self.explorer.search({'q': 'No such fixture', 'page': 99})
        self.assertEqual((1, 1, []), (empty['page'], empty['pages'], empty['rows']))

    def test_unknown_records_raise_not_found_without_disclosing_sql(self):
        for call in (lambda:self.explorer.inspection(999), lambda:self.explorer.group('missing-group')):
            with self.assertRaises(NotFoundError):
                call()

    def test_import_retains_all_original_records_including_duplicate_candidates(self):
        for source in self.records:
            self.assertEqual(source, self.explorer.inspection(int(source['inspection_id']))['source_record'])
        self.assertEqual(2, self.explorer.search({'start_date':'2025-03-05', 'end_date':'2025-03-05'})['total'])

    def test_repeated_build_does_not_reseed_or_modify_existing_database(self):
        before = self.db.read_bytes()
        build_database(self.db, self.source, None)
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(12, Explorer(self.db).overview()['total'])

    def test_changed_source_does_not_overwrite_existing_database(self):
        before = self.db.read_bytes()
        changed = deepcopy(self.records)
        changed[0]['dba_name'] = 'Changed snapshot'
        other_source = Path(self.tmp.name) / 'changed.json.gz'
        write_source(other_source, changed)
        with self.assertRaises(ValueError):
            build_database(self.db, other_source, None)
        self.assertEqual(before, self.db.read_bytes())

    def test_incompatible_existing_database_is_not_overwritten(self):
        other = Path(self.tmp.name) / 'unrelated.sqlite3'
        with closing(sqlite3.connect(other)) as connection, connection:
            connection.execute('CREATE TABLE keep(value TEXT)')
            connection.execute("INSERT INTO keep VALUES ('original')")
        before = other.read_bytes()
        with self.assertRaises(ValueError):
            build_database(other, self.source, None)
        self.assertEqual(before, other.read_bytes())

    def test_duplicate_inspection_ids_fail_atomically(self):
        source = Path(self.tmp.name) / 'duplicates.json.gz'
        duplicate = deepcopy(self.records[0])
        duplicate['dba_name'] = 'Conflicting inspection ID'
        write_source(source, self.records + [duplicate])
        target = Path(self.tmp.name) / 'bad.sqlite3'
        with self.assertRaises(ValueError):
            build_database(target, source, None)
        self.assertFalse(target.exists(), 'Invalid import must not leave a partially built destination')

    def test_out_of_cohort_records_are_rejected_without_partial_database(self):
        records = deepcopy(self.records)
        records[0]['inspection_date'] = '2024-12-31T00:00:00.000'
        source = Path(self.tmp.name) / 'outside.json.gz'
        write_source(source, records)
        target = Path(self.tmp.name) / 'outside.sqlite3'
        with self.assertRaises(ValueError):
            build_database(target, source, None)
        self.assertFalse(target.exists())

    def test_truncated_source_is_rejected_without_partial_database(self):
        source = Path(self.tmp.name) / 'truncated.json.gz'
        source.write_bytes(self.source.read_bytes()[:-15])
        target = Path(self.tmp.name) / 'truncated.sqlite3'
        with self.assertRaises(ValidationError):
            build_database(target, source, None)
        self.assertFalse(target.exists())

    def test_heading_variants_are_preserved_and_do_not_split_a_violation_code(self):
        records = deepcopy(self.records)
        records[6]['violations'] = '20. FOOD STORAGE (SOURCE VARIANT) - Comments: Variant wording'
        source = Path(self.tmp.name) / 'variants.json.gz'
        target = Path(self.tmp.name) / 'variants.sqlite3'
        write_source(source, list(reversed(records)))
        build_database(target, source, None)
        explorer = Explorer(target)
        code = next(r for r in explorer.violations()['rows'] if r['code'] == 20)
        self.assertEqual((2, 2, 2), tuple(code[k] for k in ('inspection_count', 'occurrences', 'heading_variants')))
        self.assertEqual('FOOD STORAGE', code['title'])
        self.assertEqual('FOOD STORAGE (SOURCE VARIANT)', explorer.inspection(7)['violations'][0]['heading'])
        self.assertEqual(self.explorer.inspection(7)['group_id'], explorer.inspection(7)['group_id'])

    def test_explorer_connections_cannot_write_to_the_database(self):
        real_connect = sqlite3.connect
        observed = []
        def checked_connection(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute('CREATE TABLE forbidden_write(value TEXT)')
            except Exception:
                connection.close()
                raise
            observed.append(True)
            return connection
        with mock.patch('core.sqlite3.connect', side_effect=checked_connection):
            self.assertEqual(12, self.explorer.overview()['total'])
        self.assertTrue(observed)


if __name__ == '__main__':
    unittest.main()
