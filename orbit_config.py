"""Validated local settings, explicit discovery and migration of the personal setup."""
from collections import Counter
from pathlib import Path
import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
from urllib.parse import urlsplit


EXCLUDED = ['node_modules', 'vendor', 'build', 'dist', 'target', 'Pods', 'DerivedData', '__pycache__']
INTERVALS = {'mac': 30, 'projects': 300, 'moon': 120, 'ddev': 60, 'docker': 120, 'sizes': 3600, 'services': 120}
TERMINALS = ['auto', 'cmux', 'Terminal', 'iTerm', 'none']
EDITORS = ['none', 'Visual Studio Code', 'Cursor', 'PyCharm', 'IntelliJ IDEA']
PALETTES = ['orbit', 'ocean', 'sand', 'lavender', 'graphite']
MAX_CUSTOM_PAGES = 30  # Keep the validation message in step.


def defaults():
    return {'version': 1, 'goaccess': {'enabled': False, 'host': '', 'command': ''}, 'sources': [], 'servers': [], 'custom_pages': [], 'category_order': [], 'scan_depth': 6, 'excluded_dirs': EXCLUDED.copy(),
            'moon_enabled': False, 'moon_host': '', 'moon_command': 'moon-status', 'moon_label': 'Server',
            'services_enabled': False, 'service_preferences': {}, 'service_descriptions_file': '', 'ddev_enabled': False, 'docker_enabled': False, 'terminal': 'auto', 'editor': 'none',
            'intervals': INTERVALS.copy(), 'projects_foreground_interval': 60, 'projects_background_enabled': True,
            'project_full_check_interval': 1800, 'tools_background_interval': 300,
            'ui_refresh': 10, 'theme': 'system', 'palette': 'orbit', 'language': 'en',
            'font_size': 100, 'contrast': 100, 'zoom': 100, 'density': 'compact', 'remember_list_preferences': True, 'show_next_step': True, 'show_storage': True, 'show_last_changed': True, 'show_ddev': True}


def text(value, name, maximum=200):
    if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ValueError(f'{name}: invalid text')
    return value.strip()


def validate(data):
    if not isinstance(data, dict) or set(data) - set(defaults()):
        raise ValueError('Unknown settings')
    result = defaults()
    result.update(copy.deepcopy(data))
    if type(result['version']) is not int or result['version'] != 1:
        raise ValueError('Unsupported configuration version')
    integration = result['goaccess']
    if not isinstance(integration, dict) or set(integration) - {'enabled', 'host', 'command'}:
        raise ValueError('Invalid GoAccess settings')
    integration = {'enabled': False, 'host': '', 'command': '', **integration}
    if type(integration['enabled']) is not bool:
        raise ValueError('GoAccess enabled must be a boolean')
    integration['host'] = text(integration['host'], 'SSH alias', 200)
    integration['command'] = text(integration['command'], 'GoAccess export command', 4096)
    if integration['host'] and (not re.fullmatch(r'[a-zA-Z0-9_.-]+', integration['host']) or integration['host'].startswith('-')):
        raise ValueError('Invalid SSH alias')
    if integration['command'] and (not re.fullmatch(r'[a-zA-Z0-9_./-]+', integration['command']) or integration['command'].startswith('-')):
        raise ValueError('GoAccess export command must be a single executable')
    if integration['enabled'] and not all(integration[key] for key in ('host', 'command')):
        raise ValueError('Provide an SSH alias and export command for GoAccess')
    result['goaccess'] = integration

    sources = result['sources']
    if not isinstance(sources, list) or len(sources) > 100:
        raise ValueError('A maximum of 100 project folders is supported')
    normalized = []
    seen = set()
    for source in sources:
        if not isinstance(source, dict) or set(source) - {'path', 'category', 'group', 'archived', 'plain_folders'}:
            raise ValueError('Invalid project folder')
        path = Path(text(source.get('path'), 'Path', 4096)).expanduser()
        if not path.is_absolute():
            raise ValueError('Project paths must be absolute or start with ~/')
        path = str(path.resolve())
        if path in seen:
            raise ValueError('Duplicate project folder')
        seen.add(path)
        archived = source.get('archived', False)
        if type(archived) is not bool:
            raise ValueError('Archived must be a boolean')
        plain = source.get('plain_folders', True)
        if type(plain) is not bool:
            raise ValueError('Folder discovery must be a boolean')
        normalized.append({'path': path, 'category': text(source.get('category', 'Projects'), 'Category', 80) or 'Projects',
                           'group': text(source.get('group', ''), 'Group', 80), 'archived': archived, 'plain_folders': plain})
    result['sources'] = normalized
    order = result['category_order']
    if not isinstance(order, list) or len(order) > 100:
        raise ValueError('Category order must be a list of up to 100 names')
    result['category_order'] = list(dict.fromkeys(text(name, 'Category', 80) for name in order if name))
    if type(result['scan_depth']) is not int or not 1 <= result['scan_depth'] <= 12:
        raise ValueError('Search depth must be between 1 and 12')
    excluded = result['excluded_dirs']
    if not isinstance(excluded, list) or len(excluded) > 100:
        raise ValueError('Invalid excluded folders')
    excluded = [text(name, 'Folder name', 100) for name in excluded]
    result['excluded_dirs'] = list(dict.fromkeys(excluded))
    for name in excluded:
        if not name or '/' in name or name in ('.', '..'):
            raise ValueError('Exclusions must be individual folder names')
    for key in ('services_enabled', 'moon_enabled', 'ddev_enabled', 'docker_enabled', 'remember_list_preferences', 'show_next_step', 'show_storage', 'show_last_changed', 'show_ddev', 'projects_background_enabled'):
        if type(result[key]) is not bool:
            raise ValueError(f'{key} must be a boolean')
    preferences = result['service_preferences']
    if not isinstance(preferences, dict) or len(preferences) > 1500:
        raise ValueError('Invalid service preferences')
    for key, item in preferences.items():
        if not re.fullmatch(r'[a-f0-9]{20}', key) or not isinstance(item, dict) or set(item) - {'favorite', 'own', 'description'}:
            raise ValueError('Invalid service preferences')
        for flag in ('favorite', 'own'):
            if type(item.get(flag, False)) is not bool:
                raise ValueError('Invalid service preferences')
        item['description'] = text(item.get('description', ''), 'Service description', 500)
    descriptions = text(result['service_descriptions_file'], 'Service descriptions file', 4096)
    descriptions = str(Path(descriptions).expanduser()) if descriptions else ''
    if descriptions and (not descriptions.startswith('/') or not descriptions.lower().endswith('.json')):
        raise ValueError('The service descriptions file must be an absolute path to a .json file')
    result['service_descriptions_file'] = descriptions
    host = text(result['moon_host'], 'SSH alias')
    if host and (not re.fullmatch(r'[a-zA-Z0-9_.-]+', host) or host.startswith('-')):
        raise ValueError('Invalid SSH alias')
    result['moon_host'] = host
    remote = text(result['moon_command'], 'Status command', 4096)
    # SSH joins remote arguments into a shell command. Accept a single executable only.
    if not re.fullmatch(r'[a-zA-Z0-9_./-]+', remote) or remote.startswith('-'):
        raise ValueError('Status command must be a single executable name or path')
    result['moon_command'] = remote
    result['moon_label'] = text(result['moon_label'], 'Server name', 80) or 'Server'
    if result['moon_enabled'] and not host:
        raise ValueError('Provide an SSH alias to enable server checks')
    servers = result['servers']
    if not isinstance(servers, list) or len(servers) > 30:
        raise ValueError('A maximum of 30 servers is supported')
    if not servers and result['moon_enabled']:
        servers = [{'label': result['moon_label'], 'host': host, 'command': remote, 'enabled': True}]
    normalized_servers = []
    identities = set()
    for item in servers:
        if not isinstance(item, dict) or set(item) - {'label', 'host', 'command', 'enabled', 'show_in_overview', 'automatic', 'probe_services', 'probe_ports', 'website_links'}:
            raise ValueError('Invalid server')
        alias = text(item.get('host', ''), 'SSH alias')
        executable = text(item.get('command', 'moon-status'), 'Status command', 4096)
        show_in_overview = item.get('show_in_overview', True)
        if type(show_in_overview) is not bool:
            raise ValueError('Server overview visibility must be a boolean')
        enabled = item.get('enabled', False)
        if type(enabled) is not bool:
            raise ValueError('Server enabled must be a boolean')
        if alias and (not re.fullmatch(r'[a-zA-Z0-9_.-]+', alias) or alias.startswith('-')):
            raise ValueError('Invalid SSH alias')
        if enabled and not alias:
            raise ValueError('Provide an SSH alias to enable server checks')
        automatic = item.get('automatic', False)
        probe_services = item.get('probe_services', False)
        probe_ports = item.get('probe_ports', False)
        if any(type(flag) is not bool for flag in (automatic, probe_services, probe_ports)):
            raise ValueError('Automatic SSH options must be booleans')
        if (probe_services or probe_ports) and not automatic:
            raise ValueError('Enable automatic SSH queries before service or port queries')
        if enabled and not executable and not automatic:
            raise ValueError('Enable automatic SSH queries or provide a status command')
        if executable and (not re.fullmatch(r'[a-zA-Z0-9_./-]+', executable) or executable.startswith('-')):
            raise ValueError('Status command must be a single executable name or path')
        identity = (alias, executable)
        if alias and identity in identities:
            raise ValueError('Duplicate server connection')
        identities.add(identity)
        links = item.get('website_links', {})
        if not isinstance(links, dict) or len(links) > 100:
            raise ValueError('A maximum of 100 website links is supported per server')
        clean_links = {}
        for label, url in links.items():
            label = text(label, 'Website label', 200)
            url = text(url, 'Website URL', 4096)
            parsed = urlsplit(url)
            if not label or parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or any(c.isspace() for c in url):
                raise ValueError('Website links must be HTTP or HTTPS URLs without credentials')
            clean_links[label] = url
        normalized_servers.append({'label': text(item.get('label', 'Server'), 'Server name', 80) or 'Server',
                                   'host': alias, 'command': executable, 'enabled': enabled, 'show_in_overview': show_in_overview,
                                   'automatic': automatic, 'probe_services': probe_services, 'probe_ports': probe_ports, 'website_links': clean_links})
    result['servers'] = normalized_servers
    result['custom_pages'] = custom_pages(result['custom_pages'])
    # Keep the original fields as a compatibility view of the first enabled connection.
    first = next((item for item in normalized_servers if item['enabled']), None)
    result['moon_enabled'] = bool(first)
    if first:
        result.update(moon_host=first['host'], moon_command=first['command'] or 'moon-status', moon_label=first['label'])
    if result['language'] not in ('en', 'de'):
        raise ValueError('Unsupported language')
    if result['palette'] not in PALETTES:
        raise ValueError('Unknown theme')
    if result['theme'] not in ('system', 'light', 'dark'):
        raise ValueError('Unknown appearance mode')
    if result['density'] not in ('compact', 'comfortable'):
        raise ValueError('Unknown layout density')
    for key, minimum, maximum in [('font_size', 80, 160), ('contrast', 100, 200), ('zoom', 70, 200)]:
        if type(result[key]) is not int or not minimum <= result[key] <= maximum:
            raise ValueError(f'{key}: Percentage must be between {minimum} and {maximum}')
    if result['terminal'] not in TERMINALS or result['editor'] not in EDITORS:
        raise ValueError('Unknown terminal or editor')
    # How often an active dashboard window asks the backend for new values.
    if type(result['ui_refresh']) is not int or not 5 <= result['ui_refresh'] <= 300:
        raise ValueError('Dashboard refresh must be between 5 and 300 seconds')
    if type(result['projects_foreground_interval']) is not int or not 15 <= result['projects_foreground_interval'] <= 86400:
        raise ValueError('Foreground project checks must be between 15 and 86400 seconds')
    if type(result['project_full_check_interval']) is not int or not 300 <= result['project_full_check_interval'] <= 86400:
        raise ValueError('Full project checks must be between 300 and 86400 seconds')
    if type(result['tools_background_interval']) is not int or not 15 <= result['tools_background_interval'] <= 86400:
        raise ValueError('Background tool checks must be between 15 and 86400 seconds')
    intervals = result['intervals']
    if isinstance(intervals, dict):
        intervals.setdefault('services', INTERVALS['services'])
    if not isinstance(intervals, dict) or set(intervals) != set(INTERVALS):
        raise ValueError('Invalid refresh intervals')
    for key, seconds in intervals.items():
        minimum = 300 if key == 'sizes' else 15
        if type(seconds) is not int or not minimum <= seconds <= 86400:
            raise ValueError(f'{key}: Interval must be between {minimum} and 86400 seconds')
    return result


def custom_pages(pages):
    """Locally generated HTML pages shown in the sidebar, each with an optional refresh executable."""
    if not isinstance(pages, list) or len(pages) > MAX_CUSTOM_PAGES:
        raise ValueError('A maximum of 30 custom pages is supported')
    normalized = []
    ids = set()
    for item in pages:
        if not isinstance(item, dict) or set(item) - {'id', 'name', 'file', 'refresh_command', 'enabled'}:
            raise ValueError('Invalid custom page')
        name = text(item.get('name', ''), 'Page name', 80)
        if not name:
            raise ValueError('Provide a name for each custom page')
        file = text(item.get('file', ''), 'Page file', 4096)
        file = str(Path(file).expanduser()) if file else ''
        if not file.startswith('/') or not file.lower().endswith('.html'):
            raise ValueError('Page files must be absolute paths to .html files')
        refresh = text(item.get('refresh_command', ''), 'Refresh command', 4096)
        refresh = str(Path(refresh).expanduser()) if refresh else ''
        # Same rule as the server status command: one executable, no arguments or shell syntax.
        if refresh and (not refresh.startswith('/') or not re.fullmatch(r'[a-zA-Z0-9_./-]+', refresh)):
            raise ValueError('Refresh command must be an absolute path to a single executable')
        enabled = item.get('enabled', True)
        if type(enabled) is not bool:
            raise ValueError('Custom page enabled must be a boolean')
        # New pages arrive without an ID. Deriving it from the file keeps it stable
        # across restarts, also for entries written by hand; saving stores it.
        page_id = text(item.get('id', ''), 'Page ID', 40) or hashlib.sha1(file.encode()).hexdigest()[:12]
        if not re.fullmatch(r'[a-z0-9-]{1,40}', page_id):
            raise ValueError('Invalid custom page ID')
        if page_id in ids:
            raise ValueError('Duplicate custom page')
        ids.add(page_id)
        normalized.append({'id': page_id, 'name': name, 'file': file, 'refresh_command': refresh, 'enabled': enabled})
    return normalized


def migrate_legacy(data):
    """Translate the old Work layout once; normal discovery has no personal folder rules."""
    if 'sources' in data:
        return validate(data)
    value = defaults()
    sources = {}
    for root_text in data.get('roots', []):
        root = Path(root_text).expanduser()
        folders = [root]
        if root.name == 'Work' and root.is_dir():
            folders = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith('.') and not p.is_symlink())
        for folder in folders:
            sources[str(folder.resolve())] = {'path': str(folder.resolve()), 'category': folder.name,
                                            'group': '', 'archived': folder.name == 'Archive', 'plain_folders': True}
    value['sources'] = list(sources.values())
    if data.get('moon_host'):
        value.update(moon_enabled=True, moon_host=data['moon_host'], moon_label=data.get('moon_label', 'Server'), moon_command=data.get('moon_command', 'moon-status'))
    value.update(ddev_enabled=True, docker_enabled=True, terminal=data.get('terminal', 'auto'))
    return validate(value)


class Settings:
    def __init__(self, path, legacy=None):
        self.path = Path(path)
        if self.path.exists():
            self.value = validate(json.loads(self.path.read_text()))
        elif legacy and Path(legacy).exists():
            self.value = migrate_legacy(json.loads(Path(legacy).read_text()))
            self.save(self.value)
        else:
            self.value = defaults()

    def save(self, data):
        value = validate(data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Replace only after a complete private file has been flushed to disk.
        descriptor, name = tempfile.mkstemp(prefix='.settings-', dir=self.path.parent)
        try:
            with os.fdopen(descriptor, 'w') as handle:
                json.dump(value, handle, ensure_ascii=False, indent=2)
                handle.write('\n')
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        self.value = value
        return copy.deepcopy(value)


DETECT_ROOTS = ['Work', 'Projects', 'Developer', 'Code', 'src', 'AndroidStudioProjects']


def within(path, folder):
    """True when path is folder itself or lies below it."""
    return path == folder or folder in path.parents


def detect(home=None, sources=(), find_projects=None):
    """Suggest folders for projects that no configured folder covers yet.

    Looks only in bounded, conventional locations and next to configured folders;
    never scans the whole home folder or connects over SSH. find_projects(root)
    returns the project paths below root, as discovery would see them.
    """
    home = Path(home or Path.home())
    configured = [dict(source, path=Path(source['path']).expanduser().resolve()) for source in sources if str(source.get('path', '')).strip()]
    folders = [source['path'] for source in configured]

    # Conventional locations plus the parents of configured folders, so siblings
    # of an existing client or project folder are found too.
    candidates = [home / name for name in DETECT_ROOTS]
    candidates += [folder.parent for folder in folders if folder.parent != home and home in folder.parents]
    roots = []
    for root in dict.fromkeys(path.resolve() for path in candidates if not path.is_symlink()):
        if root.is_dir() and not any(within(root, other) for other in roots):
            roots = [other for other in roots if not within(other, root)] + [root]

    suggestions = {}
    for root in roots if find_projects else []:
        for project in find_projects(root):
            project = Path(project).resolve()
            if any(within(project, folder) for folder in folders):
                continue
            # The broadest folder on the way to the project that holds no configured
            # folder; suggesting a parent of existing folders would override them.
            relative = project.relative_to(root).parts
            chain = [root.joinpath(*relative[:index]) for index in range(len(relative) + 1)]
            target = next(path for path in chain if not any(within(folder, path) for folder in folders))
            suggestions.setdefault(target, []).append(project)

    result = []
    for path, projects in sorted(suggestions.items()):
        # Copy category, grouping and archive default from neighbouring folders.
        siblings = [source for source in configured if source['path'].parent == path.parent]

        def common(key, fallback):
            values = Counter(source.get(key, fallback) for source in siblings)
            return values.most_common(1)[0][0] if values else fallback

        grouped = any(source.get('group') for source in siblings)
        result.append({'path': str(path), 'category': common('category', 'Projects'),
                       'group': path.name if grouped else '', 'archived': common('archived', path.name == 'Archive'),
                       'plain_folders': common('plain_folders', False),
                       # A folder that is itself the project needs no list of names.
                       'projects': [] if projects == [path] else sorted(project.name for project in projects)})

    tools = {name: bool(shutil.which(name) or any((Path(folder) / name).is_file() for folder in ('/opt/homebrew/bin', '/usr/local/bin'))) for name in ('git', 'ddev', 'docker', 'colima', 'cmux')}
    apps = [name for name in EDITORS[1:] if any((folder / (name + '.app')).is_dir() for folder in (Path('/Applications'), home / 'Applications'))]
    return {'sources': result, 'tools': tools, 'editors': apps}
