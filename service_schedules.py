"""Turn launchd, cron and T3 Code schedules into one structure the page can translate.

A schedule is a list of entries, each with a type:
  interval  seconds
  calendar  hour (None = every hour), minute, optional weekdays (0 = Sunday), day, month
  once      at (ISO time)
  text      value, for rules without a safe plain reading
  always, startup, login, webhook, demand
"""

CRON_NAMES = {'@hourly': '0 * * * *', '@daily': '0 0 * * *', '@midnight': '0 0 * * *', '@weekly': '0 0 * * 0',
              '@monthly': '0 0 1 * *', '@yearly': '0 0 1 1 *', '@annually': '0 0 1 1 *'}
LIMITS = {'Minute': (0, 59), 'Hour': (0, 23), 'Weekday': (0, 7), 'Day': (1, 31), 'Month': (1, 12)}
MAX_TEXT = 1000


def whole(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def raw_entry(entry):
    return [{'type': 'text', 'value': ' '.join(f'{key}={value}' for key, value in entry.items())[:MAX_TEXT]}]


def calendar_entries(entry):
    """Read one launchd calendar dictionary. Missing fields are wildcards."""
    fields = {key: value for key, value in entry.items() if key != 'Second'}
    if any(key not in LIMITS or not whole(value, *LIMITS[key]) for key, value in fields.items()):
        return raw_entry(entry)
    # Without a minute, launchd starts the job every minute; that has no short reading.
    # A month only reads well together with a day.
    if 'Minute' not in fields or ('Month' in fields and ('Day' not in fields or 'Weekday' in fields)):
        return raw_entry(entry)
    base = {'type': 'calendar', 'hour': fields.get('Hour'), 'minute': fields['Minute']}
    result = []
    # Day and weekday together mean either one, for launchd as well as cron.
    if 'Weekday' in fields:
        result.append({**base, 'weekdays': [fields['Weekday'] % 7]})
    if 'Day' in fields:
        result.append({**base, 'day': fields['Day'], **({'month': fields['Month']} if 'Month' in fields else {})})
    return result or [base]


def merge_weekdays(entries):
    """Join entries that differ only in their weekday; all seven days are simply daily."""
    result = []
    for entry in entries:
        same = next((other for other in result if entry.get('weekdays') and other.get('weekdays')
                     and (other['hour'], other['minute']) == (entry['hour'], entry['minute'])), None)
        if same:
            same['weekdays'] = sorted(set(same['weekdays'] + entry['weekdays']))
        elif entry not in result:
            result.append(dict(entry))
    for entry in result:
        if len(entry.get('weekdays', [])) == 7:
            del entry['weekdays']
    return result


def launchd_schedule(data, scope='user'):
    result = []
    if whole(data.get('StartInterval'), 1, 10 ** 9):
        result.append({'type': 'interval', 'seconds': data['StartInterval']})
    if 'StartCalendarInterval' in data:
        entries = data['StartCalendarInterval']
        entries = entries if isinstance(entries, list) else [entries]
        result += merge_weekdays([item for entry in entries[:100] if isinstance(entry, dict) for item in calendar_entries(entry)])
    if result:
        return result
    if data.get('KeepAlive'):
        return [{'type': 'always'}]
    if data.get('RunAtLoad'):
        return [{'type': 'startup' if scope == 'system' else 'login'}]
    return [{'type': 'demand'}]


def cron_schedule(timing):
    text = [{'type': 'text', 'value': timing[:MAX_TEXT]}]
    if timing == '@reboot':
        return [{'type': 'startup'}]
    fields = CRON_NAMES.get(timing, timing).split()
    if len(fields) != 5:
        return text
    minute, rest = fields[0], fields[1:]
    if rest == ['*'] * 4:
        step = 1 if minute == '*' else int(minute[2:]) if minute.startswith('*/') and minute[2:].isdecimal() else 0
        # Uneven steps restart each hour and are therefore not a steady interval.
        if step and 60 % step == 0:
            return [{'type': 'interval', 'seconds': step * 60}]
    entry = {}
    for key, value in zip(('Minute', 'Hour', 'Day', 'Month', 'Weekday'), fields):
        if value == '*':
            continue
        if not value.isdecimal() or not whole(int(value), *LIMITS[key]):
            return text
        entry[key] = int(value)
    entries = calendar_entries(entry)
    return text if entries[0]['type'] == 'text' else entries


def t3_schedule(plan):
    """Raises for unknown shapes, because T3 Code may change its format at any time."""
    kind = plan['type']
    if kind == 'interval' and whole(plan['everyMs'], 1000, 10 ** 13):
        return [{'type': 'interval', 'seconds': plan['everyMs'] // 1000}]
    if kind == 'fixed_time':
        hour, minute = (int(part) for part in plan['timeOfDay'].split(':')[:2])
        weekdays = sorted(set(plan.get('weekdays') or []))
        if whole(hour, 0, 23) and whole(minute, 0, 59) and all(whole(day, 0, 6) for day in weekdays):
            return merge_weekdays([{'type': 'calendar', 'hour': hour, 'minute': minute, **({'weekdays': weekdays} if weekdays else {})}])
    if kind == 'once' and isinstance(plan['runAt'], str):
        return [{'type': 'once', 'at': plan['runAt'][:40]}]
    if kind == 'webhook':
        return [{'type': 'webhook'}]
    raise ValueError('Unknown schedule')
