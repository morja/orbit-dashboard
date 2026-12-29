"""Read the optional JSON file that says what each background service does."""
from fnmatch import fnmatchcase
from pathlib import Path
import json


MAX_SIZE = 1024 * 1024
MAX_TAGS = 3
TAG_LENGTH = 24
LENGTHS = {'name': 80, 'project': 80, 'short': 200, 'what': 2000, 'source': 500, 'off': 500}
UNREADABLE = 'The service descriptions file could not be read. Check its path under Settings → Tools.'


def entry(value):
    value = {'what': value} if isinstance(value, str) else value
    if not isinstance(value, dict):
        return None
    # Control characters have no place in a table row.
    clean = {key: ' '.join(value[key].split())[:maximum] for key, maximum in LENGTHS.items() if isinstance(value.get(key), str)}
    tags = value.get('tags')
    if isinstance(tags, list):
        tags = [' '.join(tag.split())[:TAG_LENGTH] for tag in tags if isinstance(tag, str) and tag.strip()]
        clean['tags'] = list(dict.fromkeys(tags))[:MAX_TAGS]
    return clean if any(clean.get(key) for key in ('name', 'project', 'short', 'what', 'tags')) else None


def load(path):
    """Return (own services by key, other services by pattern, notices)."""
    if not path:
        return {}, {}, []
    try:
        file = Path(path)
        if file.stat().st_size > MAX_SIZE:
            raise ValueError('Oversized file')
        data = json.loads(file.read_text(encoding='utf-8'))
        own = data['mac']
        system = data.get('system', {}).get('mac', {})
        if not isinstance(own, dict) or not isinstance(system, dict):
            raise ValueError('Invalid sections')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}, {}, [UNREADABLE]
    return ({key: item for key, value in own.items() if (item := entry(value))},
            {key: item for key, value in system.items() if (item := entry(value))}, [])


def describe(row, keys, own, system):
    """Attach the matching text. A service described as one's own also counts as own."""
    match = next((own[key] for key in keys if key in own), None)
    if match:
        row['is_own'] = True
        row['listed'] = True
    else:
        match = next((text for pattern, text in system.items() if any(fnmatchcase(key, pattern) for key in keys)), None)
    row['about'] = match or {}
