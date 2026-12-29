"""Synthetic service definitions and runtime tables; no real Mac services are read."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import plistlib
import unittest
from unittest.mock import patch

import local_services
import service_descriptions
from orbit_config import defaults, validate


class LocalServicesTest(unittest.TestCase):
    def test_runtime_and_definitions_remain_separate(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            entries = [ ('backup', {'StartInterval': 300}), ('failed', {}), ('disabled', {}), ('unloaded', {}), ('running', {}) ]
            for label, details in entries:
                (home / (label + '.plist')).write_bytes(plistlib.dumps({'Label': label, 'ProgramArguments': ['/bin/worker', 'secret-argument'], **details}))
            (home / 'broken.plist').write_text('invalid')
            (home / 'broken-xml.plist').write_text('<?xml version="1.0"?><plist><dict>&invalid;</dict></plist>')
            (home / 'array.plist').write_bytes(plistlib.dumps(['invalid definition']))
            output = 'services = {\n - 0 backup\n - 7 failed\n 123 0 running\n}\n'
            calls = []

            def command(args, timeout=8):
                calls.append(args)
                if args[1] == 'print':
                    return output, 0
                if args[1] == 'print-disabled':
                    return '"disabled" => disabled\n"backup" => enabled', 0
                return '# ignore\nTOKEN=secret\n0 3 * * * /bin/cleanup --token secret\n@reboot /bin/start\n', 0

            result = local_services.collect(command, home, [(home, 'user', 'third_party', 'gui/123')], 'darwin')
            states = {row['name']: row['status'] for row in result['items']}
            self.assertEqual(states, {'backup': 'waiting', 'failed': 'failed', 'disabled': 'disabled', 'unloaded': 'not_loaded', 'running': 'running', 'cleanup': 'scheduled', 'start': 'scheduled'})
            # Only agents in the user's own LaunchAgents folder can be switched.
            self.assertFalse(any(row.get('actions') for row in result['items']))
            self.assertNotIn('secret', str(result))
            self.assertEqual(result['items'][0]['schedule'], [{'type': 'interval', 'seconds': 300}])
            self.assertTrue(result['notices'])
            self.assertTrue(next(row for row in result['items'] if row['name'] == 'cleanup')['is_own'])
            self.assertTrue(all(args[1] in ('print', 'print-disabled', '-l') for args in calls))
            second = local_services.collect(command, home, [(home, 'user', 'third_party', 'gui/123')], 'darwin')
            self.assertEqual([row['id'] for row in result['items']], [row['id'] for row in second['items']])

    def test_custom_script_is_recognized_but_user_app_is_not(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            definitions = {
                'backup': {'ProgramArguments': ['/bin/zsh', str(home / 'Work/scripts/backup.sh')]},
                'app': {'Program': str(home / 'Applications/Example.app/Contents/MacOS/helper')},
                'installed': {'ProgramArguments': ['/opt/homebrew/bin/vendor-helper', str(home / 'Documents/data.json')]},
            }
            for name, details in definitions.items():
                (home / (name + '.plist')).write_bytes(plistlib.dumps({'Label': name, **details}))
            def command(args, timeout=8):
                return ('services = {\n - 0 backup\n - 0 app\n - 0 installed\n}\n', 0) if args[1] == 'print' else ('', 0)
            result = local_services.collect(command, home, [(home, 'user', 'third_party', 'gui/123')], 'darwin')
            own = {row['name']: row['is_own'] for row in result['items']}
            self.assertEqual(own, {'backup': True, 'app': False, 'installed': False})
            backup = next(row for row in result['items'] if row['name'] == 'backup')
            self.assertEqual(backup['display_name'], 'backup.sh')
            self.assertEqual(backup['script'], str(home / 'Work/scripts/backup.sh'))
            self.assertFalse(local_services.program_info(definitions['backup'], home, 'apple')['is_own'])

    def test_interpreter_scripts_without_suffix_are_recognized_and_named_by_label(self):
        home = Path('/Users/example')
        info = local_services.program_info({'Label': 'com.example.nightly-import', 'ProgramArguments': [
            '/usr/bin/python3', '-u', '/Users/example/Work/tool/bin/process', '/Users/example/Work/data']}, home, 'third_party')
        self.assertEqual((info['display_name'], info['script'], info['is_own']),
                         ('nightly-import', '/Users/example/Work/tool/bin/process', True))

    def test_only_unreadable_files_a_person_could_fix_are_reported(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            apple, other = home / 'apple', home / 'other'
            for folder in (apple, other):
                folder.mkdir()
                (folder / 'broken.plist').write_text('invalid')
                (folder / 'leftover.plist').write_bytes(plistlib.dumps({}))
            command = lambda args, timeout=8: ('' if args[1] == '-l' else 'services = {\n}\n', 0)

            def notices(folder, origin):
                return local_services.collect(command, home, [(folder, 'user', origin, 'gui/123')], 'darwin')['notices']

            self.assertEqual(notices(apple, 'apple'), [])
            self.assertEqual(notices(other, 'third_party'), ['Service definitions could not be read: broken.plist'])

    def test_descriptions_file_explains_services_and_marks_own_ones(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            agents = home / 'Library/LaunchAgents'
            agents.mkdir(parents=True)
            for label in ('com.example.packaged', 'com.vendor.updater', 'com.other.tool'):
                (agents / (label + '.plist')).write_bytes(plistlib.dumps({'Label': label, 'Program': '/opt/bin/tool'}))
            file = home / 'descriptions.json'
            file.write_text(json.dumps({
                'mac': {'launchd:com.example.packaged': {'short': 'Short\ntext', 'what': 'Long text', 'off': 'Remove it', 'extra': 1, 'tags': [' Backup ', 'Backup', 5, '', 'x' * 30, 'Three', 'Four']},
                        'crontab:/bin/cleanup --token secret': {'short': 'Cleans up'}, 'launchd:com.other.tool': {'what': 5}},
                'system': {'mac': {'launchd:com.vendor.*': 'Vendor updater'}}}))

            def command(args, timeout=8):
                return ('0 3 * * * /bin/cleanup --token secret > /dev/null 2>&1\n', 0) if args[1] == '-l' else ('services = {\n}\n', 0)

            def collect(path):
                return local_services.collect(command, home, [(agents, 'user', 'third_party', 'gui/123')], 'darwin', str(path))

            result = collect(file)
            rows = {row['name']: row for row in result['items']}
            self.assertEqual(rows['com.example.packaged']['about'], {'short': 'Short text', 'what': 'Long text', 'off': 'Remove it', 'tags': ['Backup', 'x' * 24, 'Three']})
            self.assertTrue(rows['com.example.packaged']['is_own'])
            self.assertEqual(rows['com.vendor.updater']['about'], {'what': 'Vendor updater'})
            self.assertFalse(rows['com.vendor.updater']['is_own'])
            self.assertEqual(rows['com.other.tool']['about'], {})
            self.assertEqual(rows['cleanup']['about'], {'short': 'Cleans up'})
            self.assertNotIn('secret', str(result))
            self.assertEqual(result['notices'], [])

            for content in ('{', '[]', '{}', '{"mac": []}', '{"mac": {}, "system": 3}'):
                file.write_text(content)
                broken = collect(file)
                self.assertEqual((len(broken['items']), broken['notices']), (4, [service_descriptions.UNREADABLE]), content)
            self.assertEqual(collect(home / 'missing.json')['notices'], [service_descriptions.UNREADABLE])
            self.assertEqual(collect('')['notices'], [])

    def test_missing_script_is_named_and_names_come_from_the_descriptions(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            agents = home / 'Library/LaunchAgents'
            agents.mkdir(parents=True)
            present = home / 'present.sh'
            present.touch()
            for label, script in (('present', present), ('gone', home / 'gone.sh')):
                (agents / (label + '.plist')).write_bytes(plistlib.dumps({'Label': label, 'ProgramArguments': ['/bin/sh', str(script)]}))
            file = home / 'descriptions.json'
            file.write_text(json.dumps({'mac': {'launchd:gone': {'name': 'Old worker', 'project': 'gallery'}}}))
            command = lambda args, timeout=8: ('' if args[1] == '-l' else 'services = {\n}\n', 0)
            result = local_services.collect(command, home, [(agents, 'user', 'third_party', 'gui/123')], 'darwin', str(file))
            rows = {row['name']: row for row in result['items']}
            self.assertEqual((rows['present']['missing'], rows['present']['actions']), ('', ['start']))
            self.assertEqual((rows['gone']['missing'], rows['gone']['actions']), (str(home / 'gone.sh'), []))
            self.assertEqual(rows['gone']['about'], {'name': 'Old worker', 'project': 'gallery'})

    def test_zero_runtime_pid_means_no_process(self):
        self.assertIsNone(local_services.launch_state('services = {\n 0 0 backup\n}\n')['backup']['pid'])

    def test_unreadable_runtime_is_unknown(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / 'job.plist').write_bytes(plistlib.dumps({'Label': 'job'}))
            result = local_services.collect(lambda *a, **kw: ('', None), path, [(path, 'system', 'apple', 'system')], 'darwin')
            self.assertEqual(result['items'][0]['status'], 'unknown')
            self.assertTrue(result['notices'])

    def test_non_mac_never_executes_commands(self):
        def command(*args, **kwargs):
            self.fail('Must not execute on other platforms')
        self.assertFalse(local_services.collect(command, platform='linux')['items'])

    def test_descriptions_path_is_validated(self):
        self.assertEqual(validate(defaults())['service_descriptions_file'], '')
        path = validate({**defaults(), 'service_descriptions_file': ' ~/jobs.json '})['service_descriptions_file']
        self.assertEqual(path, str(Path.home() / 'jobs.json'))
        for value in ('jobs.json', '/tmp/jobs.txt', 5, '/tmp/a\nb.json'):
            with self.assertRaises(ValueError):
                validate({**defaults(), 'service_descriptions_file': value})

    def test_settings_upgrade_and_annotation_validation(self):
        old = defaults()
        del old['intervals']['services']
        self.assertEqual(validate(old)['intervals']['services'], 120)
        key = 'a' * 20
        config = {**defaults(), 'service_preferences': {key: {'own': True, 'favorite': True, 'description': 'Personal description'}}}
        self.assertEqual(validate(config)['service_preferences'][key]['description'], 'Personal description')
        for item in [{'own': 'true'}, {'description': 'x' * 501}, {'command': 'anything'}]:
            with self.assertRaises(ValueError):
                validate({**defaults(), 'service_preferences': {key: item}})
        with self.assertRaises(ValueError):
            validate({**defaults(), 'service_preferences': {'invalid': {}}})
