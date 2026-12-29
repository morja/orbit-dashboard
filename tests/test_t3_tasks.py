"""Synthetic T3 Code databases; the user's own tasks are never read."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import unittest

import local_services
import t3_tasks


class T3TasksTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.path = self.home / t3_tasks.DATABASE

    def write(self, rows, columns=t3_tasks.COLUMNS):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f"CREATE TABLE scheduled_tasks ({columns}, prompt, webhook_token, webhook_secret)")
            marks = ','.join('?' * (len(columns.split(',')) + 3))
            db.executemany(f'INSERT INTO scheduled_tasks VALUES ({marks})', [(*row, 'private prompt', 'private token', 'private secret') for row in rows])

    def test_missing_installation_stays_silent(self):
        self.assertEqual(t3_tasks.collect(self.home), ([], []))

    def test_tasks_are_own_services_without_private_fields(self):
        day = '2027-01-26T11:20:38.144Z'
        weekly = json.dumps({'type': 'fixed_time', 'timeOfDay': '18:00', 'weekdays': [0]})
        self.write([
            ('1', 'Active', 1, json.dumps({'type': 'interval', 'everyMs': 2419200000}), day, None, 'never', None, 0),
            ('2', 'Broken', 1, weekly, day, day, 'failed', 'No connection', 3),
            ('3', 'Paused', 0, weekly, day, day, 'failed', 'No connection', 1),
            ('4', 'Done', 1, json.dumps({'type': 'once', 'runAt': day}), None, day, 'succeeded', None, 1),
            ('5', 'Hook', 1, json.dumps({'type': 'webhook'}), None, day, 'running', None, 1),
        ])
        before = self.path.read_bytes()
        file = self.home / 'jobs.json'
        file.write_text(json.dumps({'mac': {'t3-task:Active': {'short': 'Updates the catalog'}}}))
        result = local_services.collect(lambda *args, **kwargs: ('services = {\n}\n', 0), self.home, [], 'darwin', str(file))

        rows = {row['name']: row for row in result['items'] if row['kind'] == 't3'}
        self.assertEqual({name: row['status'] for name, row in rows.items()},
                         {'Active': 'active', 'Broken': 'failed', 'Paused': 'paused', 'Done': 'completed', 'Hook': 'running'})
        self.assertTrue(all(row['is_own'] for row in rows.values()))
        self.assertEqual(rows['Active']['about'], {'short': 'Updates the catalog'})
        self.assertEqual(rows['Active']['schedule'], [{'type': 'interval', 'seconds': 28 * 86400}])
        self.assertEqual(rows['Broken']['schedule'], [{'type': 'calendar', 'hour': 18, 'minute': 0, 'weekdays': [0]}])
        self.assertEqual((rows['Active']['next_run'], rows['Paused']['next_run']), (day, None))
        self.assertEqual(rows['Broken']['last_error'], 'No connection')
        self.assertRegex(rows['Active']['id'], r'^[a-f0-9]{20}$')
        self.assertNotIn('private', str(result))
        self.assertEqual(self.path.read_bytes(), before)

    def test_changed_formats_give_a_notice_and_keep_readable_tasks(self):
        good = json.dumps({'type': 'webhook'})
        plans = ['not json', '[]', '{"type": "lunar"}', '{"type": "interval", "everyMs": "1"}', '{"type": "fixed_time", "timeOfDay": "25:00"}', good]
        self.write([(str(i), f'Task {i}', 1, plan, None, None, 'never', None, 0) for i, plan in enumerate(plans)])
        tasks, notices = t3_tasks.collect(self.home)
        self.assertEqual(([task['name'] for task in tasks], notices), (['Task 5'], [t3_tasks.UNREADABLE]))

    def test_changed_table_or_damaged_file_gives_a_notice(self):
        self.write([], columns='task_id, title')
        self.assertEqual(t3_tasks.collect(self.home), ([], [t3_tasks.UNREADABLE]))
        self.path.write_bytes(b'no database' * 100)
        self.assertEqual(t3_tasks.collect(self.home), ([], [t3_tasks.UNREADABLE]))


if __name__ == '__main__':
    unittest.main()
