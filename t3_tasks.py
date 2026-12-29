"""Read the scheduled tasks of T3 Code from its local database, without changing them."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3

from service_schedules import t3_schedule


DATABASE = '.t3/userdata/statev2.sqlite'
UNREADABLE = 'Scheduled tasks from T3 Code could not be read. Its data format may have changed.'
# Prompts and webhook credentials live in the same table and are deliberately never selected.
COLUMNS = 'task_id, title, enabled, schedule_json, next_run_at, last_run_at, last_run_status, last_run_error, run_count'


def moment(value):
    if value is None:
        return None
    datetime.fromisoformat(value.replace('Z', '+00:00'))  # Python 3.10 knows no "Z"
    return value


def task_status(enabled, kind, next_run, last_status):
    if last_status == 'running':
        return 'running'
    if not enabled:
        return 'paused'
    if last_status == 'failed':
        return 'failed'
    return 'completed' if kind == 'once' and last_status == 'succeeded' and not next_run else 'active'


def collect(home, limit=1500):
    """Return (tasks, notices). A Mac without T3 Code yields neither."""
    path = home / DATABASE
    if not path.is_file():
        return [], []
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
            rows = db.execute(f'SELECT {COLUMNS} FROM scheduled_tasks ORDER BY title LIMIT ?', (limit,)).fetchall()
    except sqlite3.Error:
        return [], [UNREADABLE]
    tasks, notices = [], []
    for task_id, title, enabled, plan, next_run, last_run, last_status, error, runs in rows:
        try:
            plan = json.loads(plan)
            if not isinstance(task_id, str) or not isinstance(title, str) or not title:
                raise ValueError('Invalid task')
            schedule = t3_schedule(plan)
            next_run, last_run = moment(next_run), moment(last_run)
            last_status = last_status if last_status in ('succeeded', 'failed', 'running') else ''
            tasks.append({'task_id': task_id, 'name': title[:500], 'schedule': schedule,
                          'status': task_status(enabled, plan['type'], next_run, last_status),
                          # Paused tasks may keep an old date that will not be used.
                          'next_run': next_run if enabled else None, 'last_run': last_run, 'last_status': last_status,
                          'last_error': str(error)[:500] if error and last_status == 'failed' else '',
                          'run_count': runs if type(runs) is int else 0})
        except (KeyError, TypeError, ValueError, AttributeError):
            notices = [UNREADABLE]
    return tasks, notices
