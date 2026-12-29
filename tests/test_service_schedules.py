"""Schedules become structured entries, or stay visible as text when no plain reading is safe."""
import unittest

from service_schedules import cron_schedule, launchd_schedule


def at(hour, minute, **rest):
    return {'type': 'calendar', 'hour': hour, 'minute': minute, **rest}


class ServiceSchedulesTest(unittest.TestCase):
    def test_launchd(self):
        for data, expected in [
            ({'StartInterval': 3600}, [{'type': 'interval', 'seconds': 3600}]),
            ({'StartCalendarInterval': {'Hour': 7, 'Minute': 5}, 'RunAtLoad': True}, [at(7, 5)]),
            ({'StartCalendarInterval': {'Hour': 18, 'Minute': 0, 'Weekday': 7}}, [at(18, 0, weekdays=[0])]),
            ({'StartCalendarInterval': [{'Hour': 9, 'Minute': 0, 'Weekday': day} for day in (3, 1)]}, [at(9, 0, weekdays=[1, 3])]),
            ({'StartCalendarInterval': [{'Hour': 9, 'Minute': 0, 'Weekday': day} for day in range(7)]}, [at(9, 0)]),
            ({'StartCalendarInterval': {'Minute': 30}}, [at(None, 30)]),
            # Launchd starts a job on either match when both day and weekday are set.
            ({'StartCalendarInterval': {'Hour': 3, 'Minute': 0, 'Weekday': 1, 'Day': 1}}, [at(3, 0, weekdays=[1]), at(3, 0, day=1)]),
            # Without a minute the job runs every minute of that hour, so it is not "daily".
            ({'StartCalendarInterval': {'Hour': 12}}, [{'type': 'text', 'value': 'Hour=12'}]),
            ({'StartCalendarInterval': {'Hour': 'x', 'Minute': 0}}, [{'type': 'text', 'value': 'Hour=x Minute=0'}]),
            ({'KeepAlive': True, 'RunAtLoad': True}, [{'type': 'always'}]),
            ({'RunAtLoad': True}, [{'type': 'login'}]),
            ({}, [{'type': 'demand'}]),
        ]:
            self.assertEqual(launchd_schedule(data), expected, data)
        self.assertEqual(launchd_schedule({'RunAtLoad': True}, 'system'), [{'type': 'startup'}])

    def test_cron(self):
        for timing, expected in [
            ('* * * * *', [{'type': 'interval', 'seconds': 60}]),
            ('*/15 * * * *', [{'type': 'interval', 'seconds': 900}]),
            ('0 3 * * *', [at(3, 0)]),
            ('5 * * * *', [at(None, 5)]),
            ('30 4 * * 7', [at(4, 30, weekdays=[0])]),
            ('0 0 1 1 *', [at(0, 0, day=1, month=1)]),
            ('@daily', [at(0, 0)]),
            ('@reboot', [{'type': 'startup'}]),
        ]:
            self.assertEqual(cron_schedule(timing), expected, timing)
        for timing in ('*/7 * * * *', '*/0 * * * *', '0 9-17 * * 1-5', '0 25 * * *', '* 3 * * *', '@unknown', '0 0 * 2 *'):
            self.assertEqual(cron_schedule(timing), [{'type': 'text', 'value': timing}])


if __name__ == '__main__':
    unittest.main()
