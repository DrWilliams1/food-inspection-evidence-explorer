"""Read-only local explorer for historical Chicago food inspection evidence."""
from pathlib import Path
import csv
import io
import json
import re

from flask import Flask, Response, abort, jsonify, render_template, request, url_for
from werkzeug.exceptions import SecurityError
from core import Explorer, NotFoundError, ValidationError, build_database

ROOT = Path(__file__).resolve().parent
SOURCE_URL = 'https://data.cityofchicago.org/Health-Human-Services/Food-Inspections/4ijn-s7e5'
CITY_NOTICE = "This site provides applications using data that has been modified for use from its original source, www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this site is subject to change at any time. It is understood that the data provided at this site is being used at one's own risk."
FILTER_NAMES = {'start_date','end_date','facility_type','risk','inspection_type','result','q','code','page','page_size','min_count'}


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(DATABASE=ROOT/'.local'/'inspections.sqlite3',
                            SOURCE_PATH=ROOT/'data'/'inspections.json.gz',
                            PROVENANCE_PATH=ROOT/'data'/'provenance.json',
                            MAX_CONTENT_LENGTH=16*1024,
                            TRUSTED_HOSTS=['localhost','127.0.0.1','[::1]'])
    if config:
        app.config.update(config)
    build_database(app.config['DATABASE'],app.config['SOURCE_PATH'],app.config['PROVENANCE_PATH'])
    explorer = Explorer(app.config['DATABASE'])
    app.extensions['explorer'] = explorer
    provenance_path = app.config.get('PROVENANCE_PATH')
    provenance = json.loads(Path(provenance_path).read_text()) if provenance_path and Path(provenance_path).is_file() else {}

    @app.after_request
    def headers(response):
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.template_filter('number')
    def number(value):
        return f'{int(value or 0):,}'

    @app.template_filter('percent')
    def percent(value):
        return '—' if value is None else f'{value:.1f}%'

    def filters():
        unknown = set(request.args)-FILTER_NAMES
        if unknown:
            raise ValidationError('Unknown filter: '+', '.join(sorted(unknown)))
        result = {}
        for name in FILTER_NAMES:
            if name not in request.args:
                continue
            if len(request.args.getlist(name)) != 1:
                raise ValidationError(f'Choose one value for {name}.')
            value = request.args[name]
            if name in {'page','page_size','code','min_count'}:
                if value == '' and name == 'code':
                    continue
                if not re.fullmatch(r'[0-9]{1,6}',value):
                    raise ValidationError(f'{name} must be a whole number within the supported range.')
                value = int(value)
            result[name] = value
        return result

    def link(endpoint, **updates):
        values = {key:request.args[key] for key in FILTER_NAMES if request.args.get(key)}
        values.pop('page',None)
        for key,value in updates.items():
            if value is None:
                values.pop(key,None)
            else:
                values[key] = value
        return url_for(endpoint,**values)

    @app.context_processor
    def shared():
        return {'source_url':SOURCE_URL,'city_notice':CITY_NOTICE,'filter_link':link}

    def context(view,selected=None):
        f = selected if selected is not None else filters()
        defaults = {'start_date':'2025-01-01','end_date':'2025-12-31','min_count':20,'page_size':25}
        defaults.update(f)
        return {'view':view,'selected':defaults,'options':explorer.options(),'provenance':provenance}

    @app.get('/')
    def overview():
        f = filters()
        summary = explorer.overview(f)
        chart = []
        maximum = max([r['assessed'] for r in summary['monthly']] or [1]) or 1
        rows = summary['monthly']
        width = 840/max(1,len(rows))
        for index,row in enumerate(rows):
            chart.append({**row,'x':round(60+index*width,2),'width':round(min(44,width*.62),2),
                          'assessed_height':round(150*row['assessed']/maximum,2),
                          'fail_height':round(150*row['fail']/maximum,2),
                          'label':row['month'][-2:]})
        return render_template('overview.html',**context('overview',f),summary=summary,chart=chart,chart_maximum=maximum)

    @app.get('/inspections')
    def inspections():
        f = filters()
        return render_template('records.html',**context('inspections',f),results=explorer.search(f))

    @app.get('/inspections/<int:inspection_id>')
    def inspection_detail(inspection_id):
        return render_template('detail.html',view='inspections',inspection=explorer.inspection(inspection_id))

    @app.get('/groups/<group_id>')
    def group_detail(group_id):
        return render_template('group.html',view='inspections',history=explorer.group(group_id))

    @app.get('/violations')
    def violations():
        f = filters()
        return render_template('violations.html',**context('violations',f),evidence=explorer.violations(f))

    @app.get('/quality')
    def quality():
        return render_template('quality.html',view='quality',quality=explorer.quality(),
                               schema=explorer.schema_info(),provenance=provenance)

    @app.get('/api/overview')
    def api_overview():
        return jsonify(explorer.overview(filters()))

    @app.get('/export.csv')
    def export():
        rows = explorer.export_rows(filters())
        fields = ['inspection_id','inspection_date','dba_name','address','facility_type','risk',
                  'inspection_type','result','group_id','violation_count','source_url']
        output = io.StringIO(newline='')
        writer = csv.DictWriter(output,fieldnames=fields)
        writer.writeheader()
        for row in rows:
            safe = {}
            for key in fields:
                value = row.get(key,'')
                if isinstance(value,str) and (value[:1] in ('\t','\r','\n') or value.lstrip().startswith(('=','+','-','@'))):
                    value = "'"+value
                safe[key] = value
            writer.writerow(safe)
        return Response(output.getvalue(),mimetype='text/csv',
                        headers={'Content-Disposition':'attachment; filename=chicago_2025_inspection_records.csv'})

    @app.errorhandler(ValidationError)
    def invalid_filter(error):
        if request.path.startswith('/api/'):
            return jsonify({'error':str(error)}),400
        return render_template('error.html',message=str(error)),400

    @app.errorhandler(NotFoundError)
    def missing_record(error):
        return render_template('error.html',message=str(error)),404

    @app.errorhandler(SecurityError)
    def invalid_host(error):
        return Response('Untrusted host. Open http://127.0.0.1:5000 locally.',status=400,mimetype='text/plain')

    @app.errorhandler(404)
    def not_found(error):
        return render_template('error.html',message='That page or record was not found in this snapshot.'),404

    return app


if __name__ == '__main__':
    create_app().run(host='127.0.0.1',port=5000,debug=False)
