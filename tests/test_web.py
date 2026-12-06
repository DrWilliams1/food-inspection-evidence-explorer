"""HTTP behavior checks with authored fixtures, not browser automation."""
import csv
import hashlib
import io
import unittest

from app import create_app
from test_core import FixtureCase


class WebBehaviorTests(FixtureCase):
    def setUp(self):
        super().setUp()
        self.app = create_app({
            'TESTING': True,
            'DATABASE': str(self.db),
            'SOURCE_PATH': str(self.source),
            'PROVENANCE_PATH': None,
        })
        self.client = self.app.test_client()

    def csv_rows(self, **filters):
        response = self.client.get('/export.csv', query_string=filters)
        self.assertEqual(200, response.status_code)
        self.assertTrue(response.mimetype.startswith('text/csv'))
        return list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))

    def test_public_readonly_pages_render_without_authentication(self):
        group_id = self.explorer.inspection(1)['group_id']
        paths = ('/', '/inspections', '/inspections/1', '/groups/' + group_id,
                 '/violations', '/quality')
        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(200, response.status_code)
                self.assertNotIn('Traceback', response.get_data(as_text=True))

    def test_json_summary_uses_assessed_outcomes_for_failure_denominator(self):
        response = self.client.get('/api/overview')
        self.assertEqual(200, response.status_code)
        data = response.get_json()
        self.assertEqual(12, data['total'])
        self.assertEqual(9, data['assessed'])
        self.assertEqual(3, data['fail'])
        self.assertEqual(3, data['other'])
        self.assertAlmostEqual(100 / 3, data['fail_rate'], places=5)

    def test_one_filter_set_applies_to_summary_listing_and_complete_csv_export(self):
        query = {'q': 'Alpha', 'page_size': '1', 'page': '2'}
        overview = self.client.get('/api/overview', query_string=query)
        self.assertEqual(200, overview.status_code)
        self.assertEqual(2, overview.get_json()['total'])
        listing = self.client.get('/inspections', query_string=query)
        self.assertEqual(200, listing.status_code)
        exported = self.csv_rows(**query)
        self.assertEqual({'1', '2'}, {r['inspection_id'] for r in exported})
        self.assertEqual(2, len(exported), 'Export must not silently export just one UI page')

    def test_date_window_and_result_intersection_matches_source_rows(self):
        query = {'start_date':'2025-01-01', 'end_date':'2025-01-31', 'result':'Fail'}
        expected = {str(r['inspection_id']) for r in self.records
                    if r['inspection_date'][:10] <= '2025-01-31' and r['results'] == 'Fail'}
        rows = self.csv_rows(**query)
        self.assertEqual(expected, {r['inspection_id'] for r in rows})
        summary = self.client.get('/api/overview', query_string=query).get_json()
        self.assertEqual(len(expected), summary['total'])
        self.assertEqual(len(expected), summary['assessed'])

    def test_empty_filtered_results_are_valid_and_have_no_false_zero_rate(self):
        query = {'q':'No such demonstration establishment'}
        response = self.client.get('/api/overview', query_string=query)
        self.assertEqual(200, response.status_code)
        summary = response.get_json()
        self.assertEqual(0, summary['total'])
        self.assertEqual(0, summary['assessed'])
        self.assertIsNone(summary['fail_rate'])
        self.assertEqual([], self.csv_rows(**query))
        self.assertEqual(200, self.client.get('/inspections', query_string=query).status_code)

    def test_sql_metacharacters_are_literal_search_text(self):
        for query, expected in (('%', {'6'}), ('_', {'7'}), ('\\', {'11'}),
                                ("' OR 1=1 --", set())):
            with self.subTest(query=query):
                self.assertEqual(expected, {r['inspection_id'] for r in self.csv_rows(q=query)})
        self.assertEqual(12, self.client.get('/api/overview').get_json()['total'])

    def test_invalid_filters_return_400_without_server_error(self):
        invalid = [
            {'start_date':'2025-02-30'}, {'start_date':'2024-12-31'},
            {'start_date':'2025-03-01','end_date':'2025-02-01'},
            {'end_date':'2025-1-3'}, {'facility_type':'Nonexistent fixture category'},
            {'risk':'Invented predicted risk'}, {'result':'Never inspected'},
            {'inspection_type':'Invented type'}, {'code':'1; DROP TABLE inspections'},
            {'code':'0'}, {'code':'1000'}, {'q':'x' * 101},
            {'page':'0'}, {'page':'-1'}, {'page':'1.5'}, {'page':'²'},
            {'page':'9' * 5000}, {'page_size':'101'}, {'page_size':'0'},
            {'min_count':'0'}, {'min_count':'1001'},
        ]
        for query in invalid:
            with self.subTest(query=str(query)[:120]):
                response = self.client.get('/inspections', query_string=query)
                self.assertEqual(400, response.status_code)
                self.assertNotIn('Traceback', response.get_data(as_text=True))

    def test_unknown_record_group_and_page_return_404(self):
        for path in ('/inspections/999999999', '/groups/' + ('f' * 64), '/missing-page'):
            with self.subTest(path=path):
                self.assertEqual(404, self.client.get(path).status_code)

    def test_source_text_is_html_escaped_in_list_and_detail(self):
        for path in ('/inspections?q=%3Cscript%3E', '/inspections/8'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(200, response.status_code)
                html = response.get_data(as_text=True)
                self.assertNotIn('<script>alert(1)</script>', html)
                self.assertIn('&lt;script&gt;', html)

    def test_csv_neutralizes_formula_leading_source_text(self):
        rows = self.csv_rows(q='=2+3')
        self.assertEqual(1, len(rows))
        self.assertEqual('9', rows[0]['inspection_id'])
        self.assertEqual("'=2+3", rows[0]['dba_name'])
        response = self.client.get('/export.csv')
        self.assertIn('attachment', response.headers.get('Content-Disposition', ''))

    def test_post_requests_do_not_mutate_observed_records(self):
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        for path in ('/', '/inspections', '/inspections/1', '/violations', '/quality', '/export.csv', '/api/overview'):
            with self.subTest(path=path):
                response = self.client.post(path, data={'result':'Pass','inspection_id':'1'})
                self.assertEqual(405, response.status_code)
        self.assertEqual(before, hashlib.sha256(self.db.read_bytes()).hexdigest())
        self.assertEqual(12, self.client.get('/api/overview').get_json()['total'])

    def test_untrusted_host_returns_400_and_normal_responses_have_security_headers(self):
        bad = self.client.get('/', headers={'Host':'untrusted.example'})
        self.assertEqual(400, bad.status_code)
        response = self.client.get('/')
        self.assertEqual('nosniff', response.headers.get('X-Content-Type-Options'))
        self.assertIn("frame-ancestors 'none'", response.headers.get('Content-Security-Policy',''))

    def test_quality_view_identifies_historical_cohort_and_source(self):
        response = self.client.get('/quality')
        self.assertEqual(200, response.status_code)
        text = response.get_data(as_text=True)
        self.assertIn('2025', text)
        self.assertIn('City of Chicago', text)


if __name__ == '__main__':
    unittest.main()
