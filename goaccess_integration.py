"""Optional, read-only SSH import of prepared GoAccess reports."""
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from zoneinfo import ZoneInfo

from goaccess_pages import content_path, daily_totals, page_requests


# The export can scan large access logs on servers without prepared daily statistics.
DOWNLOAD_TIMEOUT = 120


class GoAccessCache:
    def __init__(self, directory):
        self.directory = Path(directory) / 'goaccess'
        self.lock = threading.Lock()

    def read(self):
        try:
            return json.loads((self.directory / 'summary.json').read_text())
        except (OSError, ValueError):
            return {'reports': [], 'downloadedAt': None}

    def overview(self):
        data = self.read()
        for report in data['reports']:
            if not report.get('daily'):
                report['daily'] = daily_totals(self.report(report['id'], 'all'))
        return data

    def report(self, identifier, period="all"):
        if period not in ("all", "30", "7"):
            return None
        if not re.fullmatch(r'[a-z0-9-]{1,80}', identifier):
            return None
        metadata = next((item for item in self.read()['reports'] if item['id'] == identifier), None)
        if metadata and metadata.get('periods'):
            metadata = metadata['periods'].get(period)
        elif period != 'all':
            return None
        if not metadata or not metadata.get('file'):
            return None
        try:
            return (self.directory / metadata['file']).read_bytes()
        except OSError:
            return None

    def pages(self, identifier, period='all', date=None, crawlers=True):
        # Read only the saved report. Opening the page overview never uses SSH.
        unavailable = {'available': False, 'rows': [], 'requests': 0, 'partial': False}
        if date is not None:
            if not isinstance(date, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
                return unavailable
            day = next((day for day in self.days(identifier) if day['date'] == date), None)
            if day and not crawlers:
                counts = pages_without_crawlers([day])
                return {'available': True, 'partial': day['partial'], **counts} if counts else unavailable
            return {'available': True, **day} if day else unavailable
        if not crawlers:
            # GoAccess reports cannot tell crawlers apart; the daily statistics can.
            days = self.days(identifier)[-int(period):] if period in ('7', '30') else []
            counts = pages_without_crawlers(days)
            return {'available': True, 'partial': any(day['partial'] for day in days), **counts} if counts else unavailable
        return page_requests(self.report(identifier, period))

    def days(self, identifier):
        report = next((item for item in self.read()['reports'] if item['id'] == identifier), {})
        filename = report.get('dailyFile', '')
        if not re.fullmatch(r'[a-f0-9]{64}\.json', filename):
            return []
        try:
            return json.loads((self.directory / filename).read_text())['days']
        except (OSError, ValueError, KeyError):
            return []

    def refresh(self, config):
        if not config['enabled']:
            raise ValueError('GoAccess integration is disabled')
        if not self.lock.acquire(blocking=False):
            raise ValueError('A report download is already running')
        try:
            source = config['host'] + ':' + config['command']
            # Configuration validation accepts one executable, no shell arguments.
            result = subprocess.run(['ssh', '-C', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ConnectTimeout=10', config['host'], config['command']],
                capture_output=True, timeout=DOWNLOAD_TIMEOUT)
            if result.returncode or len(result.stdout) > 40_000_000:
                raise ValueError('GoAccess SSH download failed')
            payload = json.loads(result.stdout)
            if payload.get('schemaVersion') != 1 or not isinstance(payload.get('reports'), list) or len(payload['reports']) > 100:
                raise ValueError('Unsupported GoAccess export')
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            reports = []
            identifiers = set()
            for item in payload['reports']:
                identifier = item.get('id', '')
                if not re.fullmatch(r'[a-z0-9-]{1,80}', identifier) or identifier in identifiers:
                    raise ValueError('Invalid report identifier')
                identifiers.add(identifier)
                label = item.get('label')
                if not isinstance(label, str) or len(label) > 200:
                    raise ValueError('Invalid report label')
                hostname = item.get('hostname', '')
                if not isinstance(hostname, str) or len(hostname) > 253:
                    raise ValueError('Invalid report hostname')
                summary = item.get('summary', {})
                if not isinstance(summary, dict):
                    raise ValueError('Invalid report summary')
                values = {key: summary.get(key, 0) for key in ('requests', 'visitors', 'bandwidth')}
                if any(type(value) is not int or value < 0 for value in values.values()):
                    raise ValueError('Invalid report values')
                metadata = {'id': identifier, 'label': label, 'hostname': hostname, 'summary': values,
                            'generatedAt': item.get('generatedAt'), 'status': item.get('status', 'ready')}
                if item.get('daily') is not None:
                    daily = validate_daily(item['daily'])
                    body = json.dumps(daily).encode()
                    name = hashlib.sha256(body).hexdigest() + '.json'
                    self._write(name, body)
                    metadata['dailyFile'] = name
                    metadata['daily'] = {**daily, 'days': [without_rows(day) for day in daily['days']]}
                if item.get('html'):
                    html = base64.b64decode(item['html'], validate=True)
                    if len(html) > 10_000_000:
                        raise ValueError('Report too large')
                    name = hashlib.sha256(html).hexdigest() + '.html'
                    self._write(name, html)
                    metadata['file'] = name
                periods = item.get('periods', {})
                if not isinstance(periods, dict) or set(periods) - {'7', '30', 'all'}:
                    raise ValueError('Invalid report periods')
                if periods:
                    metadata['periods'] = {}
                for period, value in periods.items():
                    if not isinstance(value, dict) or not isinstance(value.get('summary'), dict):
                        raise ValueError('Invalid period summary')
                    numbers = {key: value['summary'].get(key, 0) for key in ('requests', 'visitors', 'bandwidth')}
                    if any(type(number) is not int or number < 0 for number in numbers.values()):
                        raise ValueError('Invalid period values')
                    window = {'summary': numbers}
                    for key in ('startDate', 'endDate', 'dataStart', 'dataEnd'):
                        date = value.get(key)
                        if date is not None:
                            if not isinstance(date, str) or len(date) != 10:
                                raise ValueError('Invalid period date')
                            datetime.date.fromisoformat(date)
                        window[key] = date
                    if value.get('html'):
                        html = base64.b64decode(value['html'], validate=True)
                        if len(html) > 10_000_000:
                            raise ValueError('Report too large')
                        name = hashlib.sha256(html).hexdigest() + '.html'
                        self._write(name, html)
                        window['file'] = name
                    metadata['periods'][period] = window
                reports.append(metadata)
            data = {'reports': reports, 'source': source, 'downloadedAt': datetime.datetime.now(datetime.timezone.utc).isoformat()}
            self._write('summary.json', json.dumps(data).encode())
            # Old report versions are removed only after the new manifest commits.
            active = {item.get('file') for item in reports}
            active.update(window.get('file') for item in reports for window in item.get('periods', {}).values())
            active.update(item.get('dailyFile') for item in reports)
            for path in self.directory.iterdir():
                if re.fullmatch(r'[a-f0-9]{64}\.(?:html|json)', path.name) and path.name not in active:
                    path.unlink()
            return data
        except subprocess.TimeoutExpired as error:
            # Name the cause: a slow export needs a different fix than a broken connection.
            raise ValueError('GoAccess export took longer than 120 seconds; the previous local copy is preserved') from error
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise ValueError('GoAccess download unavailable; the previous local copy is preserved') from error
        finally:
            self.lock.release()

    def _write(self, name, data):
        descriptor, temporary = tempfile.mkstemp(dir=self.directory, prefix='.download-')
        try:
            with os.fdopen(descriptor, 'wb') as output:
                output.write(data)
            os.replace(temporary, self.directory / name)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def validate_day_counts(day):
    """Accept one consistent set of day and page counts."""
    if not isinstance(day, dict):
        raise ValueError('Invalid daily report counts')
    counts = [day.get('requests'), day.get('visitors')]
    if any(type(number) is not int or not 0 <= number <= 9_007_199_254_740_991 for number in counts):
        raise ValueError('Invalid daily report counts')
    if counts[1] > counts[0]:
        raise ValueError('Invalid daily report counts')
    rows = day.get('rows')
    if not isinstance(rows, list) or len(rows) > 100_000:
        raise ValueError('Invalid daily report pages')
    paths = set()
    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid daily page')
        path = row.get('path')
        if content_path(path) != path or path is None or path in paths:
            raise ValueError('Invalid daily page path')
        paths.add(path)
        hits, visitors = row.get('requests'), row.get('visitors')
        if any(type(number) is not int or not 0 <= number <= 9_007_199_254_740_991 for number in (hits, visitors)) or visitors > hits:
            raise ValueError('Invalid daily page counts')
        normalized.append({'path': path, 'requests': hits, 'visitors': visitors, 'variants': 1})
    if (sum(row['requests'] for row in normalized) != counts[0]
            or any(row['visitors'] > counts[1] for row in normalized)
            or counts[1] > sum(row['visitors'] for row in normalized)):
        raise ValueError('Inconsistent daily report counts')
    return {'requests': counts[0], 'visitors': counts[1], 'rows': normalized}


def without_rows(day):
    """The day's totals for the overview; page rows stay in the cached daily file."""
    return {key: without_rows(value) if key == 'withoutCrawlers' else value
            for key, value in day.items() if key != 'rows'}


def pages_without_crawlers(days):
    """Add up page counts over days. Visitors are daily estimates, so a returning one counts again."""
    days = [day['withoutCrawlers'] for day in days if day.get('withoutCrawlers')]
    if not days:
        return None
    pages = {}
    for row in (row for day in days for row in day['rows']):
        page = pages.setdefault(row['path'], {'path': row['path'], 'requests': 0, 'visitors': 0, 'variants': 1})
        page['requests'] += row['requests']
        page['visitors'] += row['visitors']
    return {'requests': sum(day['requests'] for day in days), 'visitors': sum(day['visitors'] for day in days),
            'rows': sorted(pages.values(), key=lambda page: (-page['requests'], page['path']))}


def validate_daily(value):
    if not isinstance(value, dict) or value.get('scope') != 'successful-content-get':
        raise ValueError('Invalid daily report')
    if type(value.get('includesCurrentLog')) is not bool:
        raise ValueError('Invalid daily report coverage')
    timezone = value.get('timezone')
    if not isinstance(timezone, str) or len(timezone) > 100:
        raise ValueError('Invalid daily report timezone')
    try:
        ZoneInfo(timezone)
    except (ValueError, KeyError) as error:
        raise ValueError('Invalid daily report timezone') from error
    generated = value.get('generatedAt')
    if not isinstance(generated, str) or len(generated) > 50:
        raise ValueError('Invalid daily report date')
    stamp = datetime.datetime.fromisoformat(generated.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Invalid daily report date')
    days = value.get('days')
    if not isinstance(days, list) or len(days) > 366:
        raise ValueError('Invalid daily report dates')
    seen = set()
    clean = []
    for day in days:
        if not isinstance(day, dict):
            raise ValueError('Invalid daily report day')
        date = day.get('date')
        if not isinstance(date, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date) or date in seen:
            raise ValueError('Invalid daily report date')
        datetime.date.fromisoformat(date)
        seen.add(date)
        if type(day.get('partial', False)) is not bool:
            raise ValueError('Invalid daily report counts')
        entry = {'date': date, **validate_day_counts(day), 'partial': day.get('partial', False), 'pagesAvailable': True}
        # Optional: exports prepared before crawlers were told apart do not have it.
        if day.get('withoutCrawlers') is not None:
            entry['withoutCrawlers'] = validate_day_counts(day['withoutCrawlers'])
            if any(entry['withoutCrawlers'][key] > entry[key] for key in ('requests', 'visitors')):
                raise ValueError('Inconsistent daily report counts')
        clean.append(entry)
    return {'scope': 'successful-content-get', 'timezone': timezone, 'includesCurrentLog': value['includesCurrentLog'],
            'generatedAt': generated, 'days': sorted(clean, key=lambda day: day['date'])}


def readable_report(body, theme='light'):
    """Style only the isolated report; keep GoAccess controls and data intact."""
    css = (Path(__file__).parent / 'static/css/goaccess-report.css').read_text()
    selected_theme = 'darkGray' if theme == 'dark' else 'bright'
    script = """<script>window.addEventListener('load', function () {
      if (!window.GoAccess || !GoAccess.Nav) return;
      GoAccess.Nav.setTheme('%s');
      GoAccess.AppPrefs.showTables = true;
      GoAccess.AppPrefs.autoHideTables = false;
      GoAccess.AppPrefs.perPage = 10;
      GoAccess.Nav.setLayout('vertical');
    });</script>""" % selected_theme
    html = body.decode('utf-8', errors='replace')
    html = html.replace('</head>', '<style>' + css + '</style></head>', 1)
    return html.replace('</body>', script + '</body>', 1).encode()
