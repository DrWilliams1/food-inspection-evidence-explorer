"""Lossless-source import and read-only analytics for Chicago inspections.

Establishment groups are conservative analytical keys, not verified business
identities. Historical observations remain on inspection events. No inspection
outcome is inferred from another event or from the source risk classification.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import urlencode

APP_ID = 1179209296
SCHEMA_VERSION = 1
COHORT_START = '2025-01-01'
COHORT_END = '2025-12-31'
ASSESSED = ('Pass', 'Pass w/ Conditions', 'Fail')
SOURCE_BASE = 'https://data.cityofchicago.org/resource/4ijn-s7e5.json'
TABLES = ('snapshot', 'establishment_groups', 'inspections', 'violation_codes', 'inspection_violations')
SOURCE_FIELDS = ('inspection_id', 'dba_name', 'aka_name', 'license_', 'facility_type', 'risk',
                 'address', 'city', 'state', 'zip', 'inspection_date', 'inspection_type', 'results', 'violations')
FILTER_KEYS = {'start_date','end_date','facility_type','risk','inspection_type','result',
               'q','code','page','page_size','min_count'}


class ValidationError(ValueError):
    """Invalid input or an incompatible source/database."""


class NotFoundError(ValueError):
    """The requested historical record does not exist in this snapshot."""


def _string(value):
    return '' if value is None else str(value)


def _canonical(value):
    return ' '.join(_string(value).split()).upper()


def _int(value, name, low=1, high=1_000_000_000):
    if isinstance(value, bool):
        raise ValidationError(f'{name} must be a whole number.')
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,10}', value):
        value = int(value)
    if not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f'{name} must be between {low} and {high}.')
    return value


def _day(value, name):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ValidationError(f'{name} must use YYYY-MM-DD.')
    try:
        result = date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(f'{name} is not a valid calendar date.') from exc
    if not COHORT_START <= result.isoformat() <= COHORT_END:
        raise ValidationError(f'{name} must fall within the 2025 snapshot.')
    return result.isoformat()


def _source_day(value):
    if not isinstance(value, str):
        raise ValidationError('Every source inspection requires a date.')
    # The publisher uses floating local timestamps, not UTC timestamps.
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError('A source inspection has an invalid date.') from exc
    if parsed.tzinfo is not None:
        raise ValidationError('Source inspection dates must be floating local timestamps.')
    return _day(parsed.date().isoformat(), 'Source inspection date')


def source_url(inspection_id):
    identity = _int(inspection_id, 'Inspection ID')
    return SOURCE_BASE + '?' + urlencode({'inspection_id':str(identity)})


def _group_record(row, inspection_id):
    raw_license = _canonical(row.get('license_'))
    valid_license = bool(re.fullmatch(r'[0-9]+', raw_license)) and int(raw_license) > 0
    license_value = str(int(raw_license)) if valid_license else raw_license
    fields = {key:_canonical(row.get(key)) for key in ('address','city','state','zip')}
    usable = valid_license and bool(fields['address'])
    method = 'license_address' if usable else 'inspection_isolated'
    identity = [method, license_value, *fields.values()] if usable else [method, inspection_id]
    group_id = hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',',':')).encode()).hexdigest()
    return {'group_id':group_id,'license':license_value,**fields,'identity_method':method}, not valid_license


def _parse_violations(text):
    """Preserve every nonblank pipe-delimited occurrence, including failures."""
    occurrences = []
    if not text.strip():
        return occurrences, 'empty'
    for ordinal, segment in enumerate(text.split('|'), 1):
        if not segment.strip():
            continue
        match = re.match(r'^\s*([0-9]{1,3})\.\s*(.+?)\s*$', segment, re.DOTALL)
        code, heading, comment = None, '', ''
        if match and 1 <= int(match.group(1)) <= 999:
            parts = re.split(r'\s+-\s*Comments:\s*', match.group(2), maxsplit=1)
            heading = parts[0].strip()
            comment = parts[1].strip() if len(parts) > 1 else ''
            if heading:
                code = int(match.group(1))
        occurrences.append({'ordinal':ordinal,'code':code,'heading':heading,'comment':comment,
                            'raw_segment':segment,'parse_status':'parsed' if code is not None else 'unparsed'})
    parsed = sum(o['code'] is not None for o in occurrences)
    status = 'parsed' if parsed == len(occurrences) and parsed else 'partial' if parsed else 'unparsed'
    return occurrences, status


def _read_source(path):
    try:
        compressed = Path(path).read_bytes()
    except OSError as exc:
        raise ValidationError('The source snapshot is missing or unreadable. Restore data/inspections.json.gz.') from exc
    try:
        raw = gzip.decompress(compressed) if compressed.startswith(b'\x1f\x8b') else compressed
        rows = json.loads(raw)
    except (OSError, EOFError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError('Source must contain a valid JSON list, optionally gzip-compressed.') from exc
    if not isinstance(rows, list) or not rows:
        raise ValidationError('The source must contain at least one inspection record.')
    return rows, hashlib.sha256(compressed).hexdigest(), hashlib.sha256(raw).hexdigest()


def _readonly(db_path):
    path = Path(db_path).resolve()
    if not path.is_file():
        raise ValidationError('The inspection database is missing. Build it first.')
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA query_only=ON')
    return db


def _validate_existing(path, source_hash, row_count):
    db = None
    try:
        db = _readonly(path)
        db.execute('BEGIN')
        if db.execute('PRAGMA application_id').fetchone()[0] != APP_ID or db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
            raise ValidationError('Existing database is incompatible; it was not changed.')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(TABLES) <= tables:
            raise ValidationError('Existing database is incomplete; it was not changed.')
        metadata = dict(db.execute('SELECT key,value FROM snapshot'))
        if metadata.get('source_sha256') != source_hash or metadata.get('source_rows') != str(row_count):
            raise ValidationError('Existing database belongs to a different source snapshot; use a new database path.')
        if db.execute('SELECT COUNT(*) FROM inspections').fetchone()[0] != row_count:
            raise ValidationError('Existing database has an unexpected inspection count.')
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValidationError('Existing database failed its integrity checks.')
    except sqlite3.DatabaseError as exc:
        raise ValidationError('Existing file is not a compatible inspection database; it was not changed.') from exc
    finally:
        if db is not None:
            db.close()


def build_database(db_path, source_path, provenance_path=None):
    """Build once without replacing existing files; atomically publish the result.

    A temporary SQLite file is fully committed and checked before a same-folder
    hard link publishes it. The exclusive link prevents a concurrent builder
    from overwriting a database created after the initial existence check.
    """
    db_path, source_path = Path(db_path), Path(source_path)
    rows, source_hash, raw_hash = _read_source(source_path)
    if db_path.exists():
        _validate_existing(db_path, source_hash, len(rows))
        return {'created':False,'source_rows':len(rows),'source_sha256':source_hash}
    groups, events, all_occurrences, headings, identities = {}, [], [], defaultdict(Counter), set()
    missing_license = missing_address = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValidationError('Every source row must be a JSON object.')
        identity = _int(row.get('inspection_id'), 'Source inspection ID')
        if identity in identities:
            raise ValidationError(f'Duplicate source inspection ID: {identity}; import stopped without deleting records.')
        identities.add(identity)
        inspection_date = _source_day(row.get('inspection_date'))
        for key in SOURCE_FIELDS:
            if isinstance(row.get(key), (dict,list,bool)):
                raise ValidationError(f'Source field {key} must be a scalar text/number value.')
        group, invalid_license = _group_record(row, identity)
        missing_license += invalid_license
        missing_address += not bool(group['address'])
        if group['group_id'] in groups and groups[group['group_id']] != group:
            raise ValidationError('An analytical group-key collision was detected.')
        groups[group['group_id']] = group
        raw_violations = _string(row.get('violations'))
        occurrences, status = _parse_violations(raw_violations)
        for occurrence in occurrences:
            if occurrence['code'] is not None:
                headings[occurrence['code']][occurrence['heading']] += 1
            all_occurrences.append((identity, *[occurrence[key] for key in ('ordinal','code','heading','comment','raw_segment','parse_status')]))
        events.append((identity,group['group_id'],inspection_date,
                       *[_string(row.get(key)) for key in ('dba_name','aka_name','facility_type','risk','inspection_type','results')],
                       json.dumps(row,ensure_ascii=False,sort_keys=True,separators=(',',':')),raw_violations,status))
    titles = {code:sorted(counts, key=lambda title:(-counts[title],title))[0] for code,counts in headings.items()}
    metadata = {
        'source_sha256':source_hash,'source_uncompressed_sha256':raw_hash,'source_rows':str(len(rows)),
        'schema_version':str(SCHEMA_VERSION),'cohort_start':COHORT_START,'cohort_end':COHORT_END,
        'missing_license_rows':str(missing_license),'missing_address_rows':str(missing_address),
        'group_rule':'Positive integer license plus whitespace-collapsed uppercase address/city/state/ZIP; otherwise isolate by inspection ID.',
    }
    if provenance_path is not None and Path(provenance_path).is_file():
        metadata['provenance_sha256'] = hashlib.sha256(Path(provenance_path).read_bytes()).hexdigest()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix='.inspection-build-', suffix='.sqlite3', dir=db_path.parent)
    os.close(handle)
    temp_path = Path(temp_name)
    db = None
    try:
        db = sqlite3.connect(temp_path, isolation_level=None)
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript('BEGIN IMMEDIATE;\n' + Path(__file__).with_name('schema.sql').read_text())
        db.executemany('INSERT INTO snapshot VALUES (?,?)', sorted(metadata.items()))
        db.executemany('INSERT INTO establishment_groups VALUES (?,?,?,?,?,?,?)',
                       [tuple(g[key] for key in ('group_id','license','address','city','state','zip','identity_method')) for g in groups.values()])
        db.executemany('INSERT INTO inspections VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', events)
        db.executemany('INSERT INTO violation_codes VALUES (?,?)', sorted(titles.items()))
        db.executemany('INSERT INTO inspection_violations VALUES (?,?,?,?,?,?,?)', all_occurrences)
        if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ValidationError('Built database has a broken foreign key.')
        db.commit()
        db.close()
        db = None
        _validate_existing(temp_path, source_hash, len(rows))
        try:
            os.link(temp_path, db_path)
            created = True
        except FileExistsError:
            _validate_existing(db_path, source_hash, len(rows))
            created = False
        return {'created':created,'source_rows':len(rows),'source_sha256':source_hash,
                'groups':len(groups),'violation_segments':len(all_occurrences)}
    except sqlite3.DatabaseError as exc:
        raise ValidationError('Database import failed; no existing database was replaced.') from exc
    finally:
        if db is not None:
            db.close()
        temp_path.unlink(missing_ok=True)


class Explorer:
    """Fixed, parameterized analytical queries over the published cohort."""
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        with self._connection() as db:
            if db.execute('PRAGMA application_id').fetchone()[0] != APP_ID or db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
                raise ValidationError('This is not a supported inspection database.')

    @contextmanager
    def _connection(self):
        db = _readonly(self.db_path)
        try:
            db.execute('BEGIN')
            yield db
        finally:
            db.rollback()
            db.close()

    @staticmethod
    def _options(db):
        values = {}
        for key,column in [('facility_types','facility_type'),('risks','risk'),('inspection_types','inspection_type'),('results','result')]:
            values[key] = [r[0] for r in db.execute(f"SELECT DISTINCT {column} FROM inspections WHERE {column}!='' ORDER BY {column}")]
        values['violation_codes'] = [dict(r) for r in db.execute('SELECT code,title FROM violation_codes ORDER BY code')]
        values['min_date'],values['max_date'] = db.execute('SELECT MIN(inspection_date),MAX(inspection_date) FROM inspections').fetchone()
        return values

    def options(self):
        with self._connection() as db:
            return self._options(db)

    @staticmethod
    def _filters(db, filters):
        if filters is None:
            filters = {}
        if not isinstance(filters, dict):
            raise ValidationError('Filters must be a dictionary.')
        if set(filters) - FILTER_KEYS:
            raise ValidationError('Unsupported filter field.')
        result = {'start_date':_day(filters.get('start_date') or COHORT_START,'Start date'),
                  'end_date':_day(filters.get('end_date') or COHORT_END,'End date')}
        if result['end_date'] < result['start_date']:
            raise ValidationError('End date must be on or after start date.')
        options = Explorer._options(db)
        for key,option in [('facility_type','facility_types'),('risk','risks'),('inspection_type','inspection_types'),('result','results')]:
            value = filters.get(key, '')
            if value is None:
                value = ''
            if not isinstance(value,str) or (value and value not in options[option]):
                raise ValidationError(f'Choose a recorded {key.replace("_"," ")} value.')
            result[key] = value
        query = filters.get('q', '')
        if query is None:
            query = ''
        if not isinstance(query,str) or len(query)>100 or '\x00' in query:
            raise ValidationError('Search text must be at most 100 characters without null bytes.')
        result['q'] = query.strip()
        value = filters.get('code')
        result['code'] = None if value in (None,'') else _int(value,'Violation code',1,999)
        for key,default,maximum in [('page',1,100000),('page_size',25,100),('min_count',20,1000)]:
            value = filters.get(key,default)
            result[key] = _int(default if value in ('',None) else value,key.replace('_',' ').capitalize(),1,maximum)
        return result

    @staticmethod
    def _where(filters):
        clauses = ['i.inspection_date>=?','i.inspection_date<=?']
        params = [filters['start_date'],filters['end_date']]
        for field in ('facility_type','risk','inspection_type','result'):
            if filters[field]:
                clauses.append(f'i.{field}=?')
                params.append(filters[field])
        if filters['q']:
            escaped = filters['q'].replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            term = '%' + escaped + '%'
            clauses.append("(i.dba_name LIKE ? ESCAPE '\\' OR i.aka_name LIKE ? ESCAPE '\\' OR g.address LIKE ? ESCAPE '\\')")
            params.extend([term,term,term])
        if filters['code'] is not None:
            clauses.append('EXISTS (SELECT 1 FROM inspection_violations cv WHERE cv.inspection_id=i.inspection_id AND cv.code=?)')
            params.append(filters['code'])
        return ' AND '.join(clauses), params

    @staticmethod
    def _base(filters):
        where,params = Explorer._where(filters)
        return 'FROM inspections i JOIN establishment_groups g ON g.group_id=i.group_id WHERE '+where,params

    @staticmethod
    def _rate(fail,assessed):
        return round(fail*100/assessed,6) if assessed else None

    @staticmethod
    def _summary(db,base,params):
        row = db.execute("""SELECT COUNT(*) total,
             COALESCE(SUM(i.result IN ('Pass','Pass w/ Conditions','Fail')),0) assessed,
             COALESCE(SUM(i.result='Fail'),0) fail,
             COALESCE(SUM(i.result='Pass'),0) pass_count,
             COALESCE(SUM(i.result='Pass w/ Conditions'),0) conditional,
             COUNT(DISTINCT i.group_id) group_count,
             COALESCE(SUM(i.parse_status!='empty'),0) with_violations """+base,params).fetchone()
        result = dict(row)
        result['other'] = result['total']-result['assessed']
        result['fail_rate'] = Explorer._rate(result['fail'],result['assessed'])
        return result

    @staticmethod
    def _comparison(db,base,params,column,threshold):
        rows = [dict(r) for r in db.execute(f"""SELECT i.{column} label,COUNT(*) total,
            SUM(i.result IN ('Pass','Pass w/ Conditions','Fail')) assessed,
            SUM(i.result='Fail') fail {base} GROUP BY i.{column}
            HAVING SUM(i.result IN ('Pass','Pass w/ Conditions','Fail'))>=?
            ORDER BY total DESC,label""",[*params,threshold])]
        for row in rows:
            row['fail_rate'] = Explorer._rate(row['fail'],row['assessed'])
        return rows

    @staticmethod
    def _codes(db,base,params):
        # The matching-event CTE includes each inspection once. Occurrences are
        # joined only for code counts; all event denominators stay outside it.
        sql = f"""WITH matching AS (SELECT i.inspection_id,i.result {base})
            SELECT v.code,c.title,COUNT(DISTINCT m.inspection_id) inspection_count,
                   COUNT(*) occurrences,
                   COUNT(DISTINCT CASE WHEN m.result='Fail' THEN m.inspection_id END) fail_inspections,
                   COUNT(DISTINCT v.heading) heading_variants
            FROM matching m JOIN inspection_violations v ON v.inspection_id=m.inspection_id
            JOIN violation_codes c ON c.code=v.code
            GROUP BY v.code,c.title ORDER BY inspection_count DESC,v.code"""
        return [dict(row) for row in db.execute(sql,params)]

    def overview(self,filters=None):
        with self._connection() as db:
            normalized = self._filters(db,filters)
            base,params = self._base(normalized)
            result = self._summary(db,base,params)
            result['outcomes'] = [dict(r) for r in db.execute('SELECT i.result,COUNT(*) count '+base+' GROUP BY i.result ORDER BY count DESC,i.result',params)]
            observed = {r['month']:dict(r) for r in db.execute("""SELECT substr(i.inspection_date,1,7) month,COUNT(*) total,
                         SUM(i.result IN ('Pass','Pass w/ Conditions','Fail')) assessed,
                         SUM(i.result='Fail') fail """+base+' GROUP BY month ORDER BY month',params)}
            result['monthly'] = []
            for month in range(int(normalized['start_date'][5:7]),int(normalized['end_date'][5:7])+1):
                label = f'2025-{month:02d}'
                row = observed.get(label,{'month':label,'total':0,'assessed':0,'fail':0})
                row['fail_rate'] = self._rate(row['fail'],row['assessed'])
                result['monthly'].append(row)
            result['comparison_min_count'] = normalized['min_count']
            result['facility_types'] = self._comparison(db,base,params,'facility_type',normalized['min_count'])
            result['risks'] = self._comparison(db,base,params,'risk',normalized['min_count'])
            result['top_codes'] = self._codes(db,base,params)[:10]
            result['filters'] = normalized
            return result

    @staticmethod
    def _listing_sql(base):
        return """SELECT i.inspection_id,i.group_id,i.inspection_date,i.dba_name,i.aka_name,
                  i.facility_type,i.risk,i.inspection_type,i.result,i.parse_status,
                  g.license,g.address,g.city,g.state,g.zip,g.identity_method,
                  (SELECT COUNT(*) FROM inspection_violations v WHERE v.inspection_id=i.inspection_id AND v.code IS NOT NULL) violation_count """+base

    @staticmethod
    def _decorate(rows):
        results = []
        for source in rows:
            row = dict(source)
            row['source_url'] = source_url(row['inspection_id'])
            row['date'] = row['inspection_date']
            results.append(row)
        return results

    def search(self,filters=None):
        with self._connection() as db:
            normalized = self._filters(db,filters)
            base,params = self._base(normalized)
            count = db.execute('SELECT COUNT(*) '+base,params).fetchone()[0]
            pages = max(1,math.ceil(count/normalized['page_size']))
            page = min(normalized['page'],pages)
            rows = db.execute(self._listing_sql(base)+' ORDER BY i.inspection_date DESC,i.inspection_id DESC LIMIT ? OFFSET ?',
                              [*params,normalized['page_size'],(page-1)*normalized['page_size']])
            return {'rows':self._decorate(rows),'total':count,'page':page,'page_size':normalized['page_size'],'pages':pages,'filters':normalized}

    def export_rows(self,filters=None):
        with self._connection() as db:
            normalized = self._filters(db,filters)
            base,params = self._base(normalized)
            return self._decorate(db.execute(self._listing_sql(base)+' ORDER BY i.inspection_date DESC,i.inspection_id DESC',params))

    def inspection(self,inspection_id):
        identity = _int(inspection_id,'Inspection ID')
        with self._connection() as db:
            base = 'FROM inspections i JOIN establishment_groups g ON g.group_id=i.group_id WHERE i.inspection_id=?'
            rows = self._decorate(db.execute(self._listing_sql(base),(identity,)))
            if not rows:
                raise NotFoundError('This inspection is not in the 2025 snapshot.')
            result = rows[0]
            raw = db.execute('SELECT raw_json,raw_violations FROM inspections WHERE inspection_id=?',(identity,)).fetchone()
            result['source_record'] = json.loads(raw['raw_json'])
            result['raw_violations'] = raw['raw_violations']
            result['violations'] = [dict(r) for r in db.execute('''SELECT v.*,c.title FROM inspection_violations v
                LEFT JOIN violation_codes c ON c.code=v.code WHERE v.inspection_id=? ORDER BY v.ordinal''',(identity,))]
            return result

    def group(self,group_id):
        if not isinstance(group_id,str) or not re.fullmatch(r'[0-9a-f]{64}',group_id):
            raise NotFoundError('This establishment record group was not found.')
        with self._connection() as db:
            row = db.execute('SELECT * FROM establishment_groups WHERE group_id=?',(group_id,)).fetchone()
            if row is None:
                raise NotFoundError('This establishment record group was not found.')
            base = 'FROM inspections i JOIN establishment_groups g ON g.group_id=i.group_id WHERE i.group_id=?'
            events = self._decorate(db.execute(self._listing_sql(base)+' ORDER BY i.inspection_date DESC,i.inspection_id DESC',(group_id,)))
            summary = self._summary(db,base,(group_id,))
            return {'group':dict(row),'display_name':events[0]['dba_name'] if events else '',
                    'inspections':events,**summary,'cohort_start':COHORT_START,'cohort_end':COHORT_END}

    def violations(self,filters=None):
        with self._connection() as db:
            normalized = self._filters(db,filters)
            base,params = self._base(normalized)
            counts = db.execute('''SELECT COUNT(*) total_inspections,
                COALESCE(SUM(EXISTS(SELECT 1 FROM inspection_violations v WHERE v.inspection_id=i.inspection_id AND v.code IS NOT NULL)),0) with_coded_violations,
                COALESCE(SUM((SELECT COUNT(*) FROM inspection_violations v WHERE v.inspection_id=i.inspection_id AND v.parse_status='unparsed')),0) unparsed_segments '''+base,params).fetchone()
            return {'rows':self._codes(db,base,params),**dict(counts),'filters':normalized}

    def quality(self):
        with self._connection() as db:
            metadata = dict(db.execute('SELECT key,value FROM snapshot'))
            scalar = lambda sql:db.execute(sql).fetchone()[0]
            result = {
                'source_rows':int(metadata['source_rows']),
                'imported_rows':scalar('SELECT COUNT(*) FROM inspections'),
                'group_count':scalar('SELECT COUNT(*) FROM establishment_groups'),
                'isolated_identity_rows':scalar("SELECT COUNT(*) FROM inspections i JOIN establishment_groups g ON g.group_id=i.group_id WHERE g.identity_method='inspection_isolated'"),
                'missing_license_rows':int(metadata['missing_license_rows']),
                'missing_address_rows':int(metadata['missing_address_rows']),
                'missing_facility_type_rows':scalar("SELECT COUNT(*) FROM inspections WHERE TRIM(facility_type)=''"),
                'missing_risk_rows':scalar("SELECT COUNT(*) FROM inspections WHERE TRIM(risk)=''"),
                'blank_violation_rows':scalar("SELECT COUNT(*) FROM inspections WHERE parse_status='empty'"),
                'violation_segments':scalar('SELECT COUNT(*) FROM inspection_violations'),
                'parsed_segments':scalar("SELECT COUNT(*) FROM inspection_violations WHERE parse_status='parsed'"),
                'unparsed_segments':scalar("SELECT COUNT(*) FROM inspection_violations WHERE parse_status='unparsed'"),
                'duplicate_code_occurrences':scalar('''SELECT COALESCE(SUM(n-1),0) FROM
                    (SELECT COUNT(*) n FROM inspection_violations WHERE code IS NOT NULL GROUP BY inspection_id,code HAVING COUNT(*)>1)'''),
                'duplicate_event_candidate_groups':scalar('''SELECT COUNT(*) FROM
                    (SELECT 1 FROM inspections GROUP BY group_id,inspection_date,inspection_type,result HAVING COUNT(*)>1)'''),
                'source_sha256':metadata['source_sha256'],
                'source_uncompressed_sha256':metadata['source_uncompressed_sha256'],
                'cohort_start':metadata['cohort_start'],'cohort_end':metadata['cohort_end'],
                'foreign_key_errors':[list(row) for row in db.execute('PRAGMA foreign_key_check')],
                'integrity_ok':scalar('PRAGMA integrity_check')=='ok',
                'group_rule':metadata['group_rule'],
                'parse_status_counts':[dict(r) for r in db.execute('SELECT parse_status,COUNT(*) count FROM inspections GROUP BY parse_status ORDER BY parse_status')],
                'violation_code_count':scalar('SELECT COUNT(*) FROM violation_codes'),
            }
            return result

    def schema_info(self):
        with self._connection() as db:
            return [{'name':name,'count':db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0],
                     'columns':[dict(row) for row in db.execute(f'PRAGMA table_info({name})')],
                     'foreign_keys':[dict(row) for row in db.execute(f'PRAGMA foreign_key_list({name})')]}
                    for name in TABLES]
