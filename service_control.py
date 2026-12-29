"""Turn a personal launchd agent on or off, or run it once, only when the user asks for it."""
from pathlib import Path
import os
import plistlib
import time


# Services may take a while to finish; launchd itself ends them after 20 seconds.
STOP_TIMEOUT = 25


class ControlError(Exception):
    """A launchctl step did not succeed; the message is shown to the user."""


def available(row, loaded):
    """Actions that make sense for an agent from the user's own folder in its current state."""
    if row['status'] == 'unknown' or '/' in row['name']:
        return []
    if not loaded:
        return [] if row['missing'] else ['start']
    return ['stop'] if row['missing'] or row['status'] == 'running' else ['stop', 'run']


def perform(command, row, action, own, wait=time.sleep):
    """Run fixed launchctl steps for a service the collector has found itself."""
    if not own or action not in row.get('actions', []):
        raise ControlError('This action is not available for the service right now. Refresh and try again.')
    # The file may have changed since the last check; never load a different service.
    try:
        with Path(row['path']).open('rb') as source:
            label = plistlib.load(source).get('Label')
    except Exception:
        label = None
    if label != row['name']:
        raise ControlError('The service definition has changed. Refresh and try again.')
    domain = f'gui/{os.getuid()}'
    target = f'{domain}/{label}'

    def launchctl(*args, timeout=10):
        return command(['/bin/launchctl', *args], timeout=timeout)[1] == 0

    def loaded():
        return launchctl('print', target)

    if action == 'run':
        # Without -k, a run that has already begun is left alone.
        if not launchctl('kickstart', target):
            raise ControlError('The service could not be started.')
        return

    if action == 'start':
        # A service that was turned off for good must be enabled before it can load.
        if not launchctl('enable', target) or not (launchctl('bootstrap', domain, row['path']) or loaded()):
            if row['status'] == 'disabled':
                launchctl('disable', target)
            raise ControlError('The service could not be turned on.')
        return

    # Unloading alone would last only until the next login.
    launchctl('bootout', target, timeout=STOP_TIMEOUT)
    for _ in range(STOP_TIMEOUT):
        if not loaded():
            break
        wait(1)
    else:
        raise ControlError('The service could not be turned off.')
    if not launchctl('disable', target):
        raise ControlError('The service is off now, but may start again at the next login.')
