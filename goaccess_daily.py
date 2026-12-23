"""Build private daily content statistics by reading existing combined access logs.

The exporter keeps visitor identities only in memory and never updates GoAccess
databases, web server logs, configuration or services. prepare_daily() runs once
per night and saves only the exported counts, so downloads never scan the logs.
"""
from collections import defaultdict
import datetime as dt
import fcntl
import gzip
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from contextlib import nullcontext
from functools import lru_cache
from zoneinfo import ZoneInfo

from goaccess_pages import content_path


LOG_LINE = re.compile(
    r'^(\S+) \S+ \S+ \[(\d{2})/([A-Za-z]{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2}) ([+-]\d{4})\] '
    r'"([A-Z]+) (\S+) HTTP/[^" ]+" (\d{3}) \S+ "(?:\\.|[^"\\])*" "((?:\\.|[^"\\])*)"'
)
MONTHS = {name: index for index, name in enumerate(
    ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'), 1)}


# Crawlers, monitors and scripts that name themselves. "compatible;" is how they
# introduce themselves; browsers stopped sending it with Internet Explorer.
CRAWLER_AGENT = re.compile(
    r'bot|crawl|spider|slurp|fetch|scan|monitor|uptime|preview|headless|lighthouse|python|curl|wget|'
    r'java/|go-http|okhttp|axios|facebookexternalhit|compatible;', re.IGNORECASE)
# Browsers load these to show a page; crawlers posing as a browser usually read only the page.
PAGE_RESOURCE = re.compile(r'\.(?:css|js|mjs|woff2?)$|/favicon[^/]*$', re.IGNORECASE)


def line_date(match, timezone):
    offset = match[8]
    minutes = int(offset[1:3]) * 60 + int(offset[3:5])
    if offset[0] == '-':
        minutes = -minutes
    stamp = dt.datetime(int(match[4]), MONTHS[match[3]], int(match[2]),
                        int(match[5]), int(match[6]), int(match[7]),
                        tzinfo=dt.timezone(dt.timedelta(minutes=minutes)))
    return stamp.astimezone(timezone).date()


def snapshot_lines(source, size=None):
    remaining = size
    while remaining is None or remaining > 0:
        line = source.readline(-1 if remaining is None else remaining)
        if not line:
            break
        if remaining is not None:
            remaining -= len(line)
        yield line.decode('utf-8', errors='replace')


def day_counts(pages, visitors):
    """Count one day's pages for the given visitors only."""
    rows = []
    for path, page in pages.items():
        requests = [count for visitor, count in page['visitors'].items() if visitor in visitors]
        if requests:
            rows.append({'path': path, 'requests': sum(requests), 'visitors': len(requests), 'variants': 1})
    rows.sort(key=lambda row: (-row['requests'], row['path']))
    return {'requests': sum(row['requests'] for row in rows), 'visitors': len(visitors), 'rows': rows}


def daily_statistics(log, *, today=None, timezone='Europe/Berlin', days=30):
    zone = ZoneInfo(timezone)
    today = today or dt.datetime.now(zone).date()
    start = today - dt.timedelta(days=days - 1)
    log = Path(log)
    paths = [log] + sorted(path for path in log.parent.glob(log.name + '.*')
                           if re.fullmatch(re.escape(log.name) + r'\.\d+(?:\.gz)?', path.name))
    identities = set()
    secret = secrets.token_bytes(32)
    visitors = defaultdict(set)
    pages = defaultdict(lambda: defaultdict(lambda: {'visitors': defaultdict(int)}))
    browsers = set()
    first_date = None
    invalid = 0
    parsed = 0
    current_read = False
    dates = {}
    cached_path = lru_cache(maxsize=16384)(content_path)

    # Bound reads to the size at open, so a busy current log cannot grow forever.
    # Inodes also prevent a rotation during inspection from counting a file twice.
    for path in paths:
        with path.open('rb') as source:
            info = os.fstat(source.fileno())
            if path == log:
                current_read = True
            identity = (info.st_dev, info.st_ino)
            if identity in identities:
                continue
            identities.add(identity)
            compressed = path.suffix == '.gz'
            context = gzip.GzipFile(fileobj=source) if compressed else nullcontext(source)
            with context as stream:
                for line in snapshot_lines(stream, None if compressed else info.st_size):
                    # A partially written final record is deferred to the next snapshot.
                    if not line.endswith('\n'):
                        continue
                    match = LOG_LINE.match(line)
                    if not match:
                        invalid += 1
                        continue
                    try:
                        # A calendar day cannot change within a logged minute.
                        # Busy logs repeat each minute thousands of times.
                        date_key = (match[2], match[3], match[4], match[5], match[6], match[8])
                        date = dates.get(date_key)
                        if date is None:
                            date = line_date(match, zone)
                            dates[date_key] = date
                    except (ValueError, KeyError, OverflowError):
                        invalid += 1
                        continue
                    parsed += 1
                    if date > today:
                        continue
                    first_date = min(first_date, date) if first_date else date
                    status = int(match[11])
                    if match[9] != 'GET' or not (200 <= status < 300 or status == 304):
                        continue
                    # Any retained day counts: a returning browser takes its styles from its cache.
                    resource = PAGE_RESOURCE.search(match[10].partition('?')[0])
                    path_value = cached_path(match[10]) if date >= start and status != 304 else None
                    if not resource and path_value is None:
                        continue
                    # No IP address, agent string or stable visitor identifier is exported.
                    visitor = hmac.digest(secret, (match[1] + '\0' + match[12]).encode(), hashlib.sha256)
                    if resource and match[12].strip('- ') and not CRAWLER_AGENT.search(match[12]):
                        browsers.add(visitor)
                    if path_value is None:
                        continue
                    visitors[date].add(visitor)
                    page = pages[date][path_value]
                    page['visitors'][visitor] += 1

    if invalid and not parsed:
        raise ValueError('Unsupported access log format')
    # Missing older logs are unknown, rather than fabricated zero-traffic days.
    available_start = max(start, first_date) if first_date else today
    result = []
    for offset in range((today - available_start).days + 1):
        date = available_start + dt.timedelta(days=offset)
        result.append({'date': date.isoformat(), **day_counts(pages[date], visitors[date]),
                       'withoutCrawlers': day_counts(pages[date], visitors[date] & browsers),
                       'partial': bool(invalid)})
    return {'timezone': timezone, 'scope': 'successful-content-get', 'includesCurrentLog': current_read,
            'generatedAt': dt.datetime.now(dt.timezone.utc).isoformat(), 'days': result}


def prepare_daily(root, data, *, today=None, timezone='Europe/Berlin'):
    """Save each site's statistics through the last complete day for the export."""
    root, data = Path(root), Path(data)
    # The nightly run starts shortly after midnight, so the current day would hold
    # only a few hours. It appears complete after the next run instead.
    today = today or dt.datetime.now(ZoneInfo(timezone)).date() - dt.timedelta(days=1)
    failures = []
    with open(data / '.lock', 'a') as lock:
        # The export holds a shared lock and never sees half of a nightly run.
        fcntl.flock(lock, fcntl.LOCK_EX)
        for site in json.loads((root / 'sites.json').read_text()):
            identifier = site.get('id', '')
            if not site.get('log') or not re.fullmatch(r'[a-z0-9-]{1,80}', identifier):
                continue
            try:
                body = json.dumps(daily_statistics(site['log'], today=today, timezone=timezone)).encode()
            except (OSError, ValueError, EOFError):
                # The previous file stays; its generatedAt shows its age in Orbit.
                failures.append(identifier)
                continue
            folder = data / identifier
            folder.mkdir(exist_ok=True, mode=0o700)
            descriptor, temporary = tempfile.mkstemp(dir=folder, prefix='.daily-')
            try:
                with os.fdopen(descriptor, 'wb') as output:
                    output.write(body)
                os.replace(temporary, folder / 'daily.json')
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
    if failures:
        raise SystemExit('Daily statistics failed for: ' + ', '.join(failures))
