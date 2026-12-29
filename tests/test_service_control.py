"""Switching services against a stand-in for launchctl; no real Mac service is touched."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import plistlib
import unittest

import service_control
from service_control import ControlError


class FakeLaunchctl:
    def __init__(self, loaded=False, fail=(), stop_after=0):
        self.loaded, self.fail, self.stop_after, self.calls = loaded, fail, stop_after, []

    def __call__(self, args, timeout=8):
        verb = args[1]
        if verb == 'print':
            if self.stop_after:
                self.stop_after -= 1
                return '', 0
            return '', 0 if self.loaded else 113
        self.calls.append(args[1:])
        if verb in self.fail:
            return '', 5
        if verb in ('bootstrap', 'bootout'):
            self.loaded = verb == 'bootstrap'
        return '', 0


class ServiceControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'job.plist'
        self.path.write_bytes(plistlib.dumps({'Label': 'com.example.job', 'Program': '/usr/bin/true'}))
        self.domain = f'gui/{os.getuid()}'
        self.target = self.domain + '/com.example.job'

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, status, loaded, missing=''):
        row = {'name': 'com.example.job', 'path': str(self.path), 'status': status, 'missing': missing}
        return {**row, 'actions': service_control.available(row, loaded)}

    def perform(self, fake, row, action, own=True):
        service_control.perform(fake, row, action, own, wait=lambda seconds: None)

    def test_actions_follow_the_state(self):
        for status, loaded, missing, expected in [
            ('disabled', False, '', ['start']), ('not_loaded', False, '', ['start']), ('not_loaded', False, '/gone', []),
            ('waiting', True, '', ['stop', 'run']), ('failed', True, '', ['stop', 'run']), ('running', True, '', ['stop']),
            ('failed', True, '/gone', ['stop']), ('unknown', False, '', []),
        ]:
            self.assertEqual(self.row(status, loaded, missing)['actions'], expected, (status, missing))

    def test_start_enables_before_loading(self):
        fake = FakeLaunchctl()
        self.perform(fake, self.row('disabled', False), 'start')
        self.assertEqual(fake.calls, [['enable', self.target], ['bootstrap', self.domain, str(self.path)]])

    def test_failed_start_restores_the_disabled_state(self):
        fake = FakeLaunchctl(fail=('bootstrap',))
        with self.assertRaises(ControlError):
            self.perform(fake, self.row('disabled', False), 'start')
        self.assertEqual(fake.calls[-1], ['disable', self.target])

    def test_stop_waits_for_the_process_and_lasts_beyond_the_login(self):
        fake = FakeLaunchctl(loaded=True, stop_after=3)
        self.perform(fake, self.row('running', True), 'stop')
        self.assertEqual(fake.calls, [['bootout', self.target], ['disable', self.target]])

    def test_failed_stop_leaves_the_service_enabled(self):
        fake = FakeLaunchctl(loaded=True, fail=('bootout',))
        with self.assertRaises(ControlError):
            self.perform(fake, self.row('waiting', True), 'stop')
        self.assertEqual(fake.calls, [['bootout', self.target]])

    def test_run_never_kills_a_running_job(self):
        fake = FakeLaunchctl(loaded=True)
        self.perform(fake, self.row('waiting', True), 'run')
        self.assertEqual(fake.calls, [['kickstart', self.target]])

    def test_foreign_unavailable_or_changed_services_are_refused(self):
        fake = FakeLaunchctl(loaded=True)
        waiting = self.row('waiting', True)
        for row, action, own in [(waiting, 'stop', False), (waiting, 'start', True), ({**waiting, 'actions': []}, 'stop', True)]:
            with self.assertRaises(ControlError):
                self.perform(fake, row, action, own)
        self.path.write_bytes(plistlib.dumps({'Label': 'com.example.other'}))
        with self.assertRaises(ControlError):
            self.perform(fake, waiting, 'stop')
        self.assertEqual(fake.calls, [])


if __name__ == '__main__':
    unittest.main()
