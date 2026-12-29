#!/usr/bin/env python3
"""Orbit: local, read-only collectors with a small persistent project notebook."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer as StandardThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import urlparse, parse_qs
import custom_pages
import local_services
import service_control
from goaccess_integration import GoAccessCache, readable_report
import argparse
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import traceback

from orbit_config import Settings, detect, migrate_legacy, validate
from remote_probe import probe_script, parse_probe
from project_changes import ProjectChanges


APP = Path(__file__).resolve().parent
SKIP = {"node_modules", "vendor", "build", "dist", "target", "Pods", "DerivedData", "__pycache__"}
STATES = {"active", "paused", "blocked", "done", "archived"}
PRIORITIES = {"normal", "high", "low"}
# Storage totals change slowly, and docker system df is the most expensive Docker query.
DOCKER_STORAGE_INTERVAL = 600


class ThreadingHTTPServer(StandardThreadingHTTPServer):
    # Browsers request many modules and stylesheets together. The stdlib queue
    # of five can reset these connections before the accept loop catches up.
    request_queue_size = 128

    def server_bind(self):
        # Orbit listens on a numeric local address. Resolving its name can block
        # startup on machines without working reverse DNS and serves no purpose.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def stamp():
    return datetime.now(timezone.utc).isoformat()


def command(args, timeout=8, input=None, error_output=False):
    # Argument arrays and disabled Git index writes keep scans read-only.
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C", GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout, env=env, input=input)
        return result.stdout + (result.stderr if error_output and result.returncode else ""), result.returncode
    except (OSError, subprocess.TimeoutExpired):
        return "", None


def executable(name):
    return shutil.which(name) or next((str(p) for p in [Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name] if p.exists()), name)


def recent_commits(path):
    """Read local HEAD history without fetching or executing project code."""
    args = ["git", "-C", str(path)]
    _, code = command(args + ["rev-parse", "--is-inside-work-tree"])
    if code != 0:
        raise ValueError("Commit history unavailable")
    _, code = command(args + ["rev-parse", "--verify", "HEAD"])
    if code != 0:
        return []
    output, code = command(args + ["log", "-10", "--no-show-signature", "--abbrev=7", "--format=%h%x00%s%x00%ct", "-z", "HEAD", "--"])
    if code != 0:
        raise ValueError("Commit history unavailable")
    fields = output.rstrip("\0").split("\0")
    return [{"id": fields[i], "subject": fields[i + 1], "timestamp": int(fields[i + 2])}
            for i in range(0, len(fields), 3)] if output else []


def project_id(path):
    return hashlib.sha256(str(path).encode()).hexdigest()[:20]


def discover_projects(roots, scan_depth=6, excluded_dirs=None):
    projects = {}
    # Depth of the folder that assigned each project; a deeper folder is more specific.
    depths = {}
    errors = []
    excluded = set(excluded_dirs if excluded_dirs is not None else SKIP)

    def marked(path):
        return (path / ".git").exists() or (path / ".ddev/config.yaml").is_file() or any((path / name).is_file() for name in ("composer.json", "package.json", "pyproject.toml", "Cargo.toml", "go.mod"))

    def children(path):
        try:
            return sorted(p for p in path.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name not in excluded and not p.is_symlink())
        except OSError:
            errors.append(f"Project folder is unavailable: {path}")
            return []

    def visit(path, group, depth):
        if path.is_symlink():
            return []
        if marked(path):
            return [(path, group)]
        if depth >= scan_depth:
            return []
        found = []
        for child in children(path):
            found.extend(visit(child, path.name if depth == 0 else group, depth + 1))
        return found

    for source in roots:
        if isinstance(source, str):
            source = {"path": source, "category": "Projects", "group": "", "archived": False}
        root = Path(source["path"]).expanduser()
        if root.is_symlink():
            continue
        folders = [root] if marked(root) else children(root)
        root_found = []
        for folder in folders:
            found = visit(folder, source.get("group") or "Projects", 0)
            root_found.extend(found or ([(folder, "Projects")] if source.get("plain_folders", True) else []))
        depth = len(root.resolve().parts)
        for path, inferred_group in root_found:
            resolved = path.resolve()
            key = project_id(resolved)
            # Overlapping folders: the more specific one keeps its category and
            # group, whatever the order in Settings. Equal depth: the later wins.
            if depths.get(key, 0) > depth:
                continue
            depths[key] = depth
            projects[key] = {"id": key, "name": path.name, "path": str(resolved),
                             "group": source.get("group") or inferred_group,
                             "category": source.get("category", "Projects"),
                             "default_state": "archived" if source.get("archived") else "active",
                             "has_ddev": (path / ".ddev/config.yaml").is_file()}
    return list(projects.values()), errors


def git_status(path):
    if not (Path(path) / ".git").exists():
        return {"available": False, "status": "none", "changed": 0}

    def git(*args):
        return command(["git", "-C", str(path), *args])

    # Porcelain v2 includes branch/upstream and ahead/behind in the status read.
    # This replaces three extra Git processes for every checked repository.
    output, code = git("status", "--porcelain=v2", "--branch", "--ahead-behind", "-z", "--untracked-files=normal")
    if code != 0:
        return {"available": True, "status": "unknown", "changed": None}
    items = output.split("\0")
    counts = {"changed": 0, "staged": 0, "unstaged": 0, "untracked": 0, "conflicts": 0}
    files = []
    headers = {}
    index = 0
    while index < len(items):
        entry = items[index]
        index += 1
        if not entry:
            continue
        if entry.startswith('# '):
            name, _, value = entry[2:].partition(' ')
            headers[name] = value
            continue
        kind = entry[0]
        if kind == '?':
            xy, name = '??', entry[2:]
        elif kind in ('1', '2', 'u'):
            # Split only the fixed metadata fields; filenames can contain spaces
            # and newlines. Renames have a second NUL field for their old path.
            fields = entry.split(' ', {'1': 8, '2': 9, 'u': 10}[kind])
            xy, name = fields[1].replace('.', ' '), fields[-1]
            if kind == '2':
                index += 1
        else:
            continue
        counts["changed"] += 1
        counts["untracked"] += xy == "??"
        counts["staged"] += xy[0] not in (" ", "?")
        counts["unstaged"] += xy[1] not in (" ", "?")
        counts["conflicts"] += "U" in xy or xy in ("AA", "DD")
        if len(files) < 12:
            files.append({"path": name, "status": xy})
    activity, _ = git("log", "-1", "--format=%h%x00%ct")
    commit, _, timestamp = activity.strip().partition('\0')
    branch = headers.get('branch.head', '')
    if branch == '(detached)':
        branch = commit
    behind = ahead = None
    tracking = re.fullmatch(r'\+(\d+) -(\d+)', headers.get('branch.ab', ''))
    if tracking:
        ahead, behind = map(int, tracking.groups())

    # A remote can exist without tracking; a configured upstream may be missing locally.
    remotes, remote_code = git("remote")
    return {
        "available": True, "status": "dirty" if counts["changed"] else "clean",
        "branch": branch.strip() or "Noch kein Commit",
        "last_commit": int(timestamp) if timestamp.isdigit() else None,
        "ahead": ahead, "behind": behind,
        "has_remote": bool(remotes.strip()) if remote_code == 0 else None,
        "upstream": headers.get('branch.upstream', ''),
        "files": files, "files_remaining": max(0, counts["changed"] - len(files)),
        **counts,
    }


def open_cmux(project):
    """Reuse a matching local cmux workspace, otherwise open the project directory."""
    cmux = executable("cmux")
    if not shutil.which(cmux):
        raise ValueError("cmux is not installed or its CLI is unavailable")
    output, code = command([cmux, "--json", "workspace", "list"])
    workspaces = []
    if code == 0:
        try:
            workspaces = json.loads(output).get("workspaces", [])
        except (ValueError, AttributeError):
            pass
    match = next((w for w in workspaces if isinstance(w, dict)
                  and w.get("current_directory") == project["path"]
                  and w.get("id") and not (w.get("remote") or {}).get("enabled")), None)
    if match:
        _, code = command([cmux, "select-workspace", "--workspace", match["id"]])
    else:
        # This CLI form also launches cmux when it isn't already running.
        _, code = command([cmux, project["path"]], timeout=30)
    if code != 0:
        raise ValueError("cmux could not open the project workspace")
    _, code = command(["open", "-a", "cmux"])
    if code != 0:
        raise ValueError("cmux workspace opened, but its window could not be activated")


def latest_change(path, last_commit=None, excluded_dirs=None):
    """Newest source-file modification or commit; generated dependencies do not count."""
    latest = last_commit or 0
    excluded = set(SKIP if excluded_dirs is None else excluded_dirs)
    root_path = os.fspath(path)
    pending = [root_path]
    while pending:
        directory = pending.pop()
        try:
            # DirEntry reuses directory metadata. Only source files need a stat,
            # rather than rebuilding Path objects and checking each file twice.
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name in excluded or (entry.name.startswith('.') and entry.name != '.ddev'):
                                continue
                            if root_path == str(APP) and directory == root_path and entry.name == 'data':
                                continue
                            pending.append(entry.path)
                        elif entry.name != '.DS_Store' and not entry.name.lower().endswith('.log'):
                            latest = max(latest, entry.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        continue  # Files can disappear while an editor or build is writing.
        except OSError:
            continue
    return latest or None


def parse_moon(text):
    if not text.lstrip().startswith("MOON STATUS"):
        raise ValueError("Invalid Moon status output")
    sections = {}
    section = None
    warnings = []
    for line in text.splitlines()[1:]:
        if line and not line.startswith(" ") and line.strip().isupper():
            section = line.strip()
            sections[section] = []
        elif line.startswith("  HINWEIS:"):
            warnings.append(line.split("HINWEIS:", 1)[1].strip())
        elif line.startswith("  ") and section:
            if line.strip().startswith("Prüfumfang:"):
                continue
            fields = re.split(r"\s+" if section == "WEBSEITEN" else r"\s{2,}", line.strip(), maxsplit=1)
            if len(fields) == 2:
                sections[section].append({"label": fields[0], "value": fields[1]})
    # A partial result is not an all-clear, even if the command exits zero.
    if not all(sections.get(name) for name in ["DIENSTE", "SPEICHER", "BACKUP"]):
        raise ValueError("Moon status is incomplete")
    if not sections.get("WEBSEITEN"):
        warnings.append("Websites: no usable check results")
    return {"sections": sections, "warnings": warnings, "checked_at": stamp(), "error": None}


def open_terminal(project, config):
    terminal = config["terminal"]
    if terminal == "auto":
        terminal = "cmux" if shutil.which(executable("cmux")) else "Terminal"
    if terminal == "cmux":
        return open_cmux(project)
    if terminal == "none":
        raise ValueError("Terminal is disabled in Settings")
    _, code = command(["open", "-a", terminal, project["path"]])
    if code != 0:
        raise ValueError("Could not open the terminal")


# The disk report is a Cockpit command in the home folder. Orbit runs only its
# read-only form: it never thins snapshots or deletes anything.
def disk_check_executable():
    return Path.home() / "Work/Cockpit/bin/disk-check"


DISK_CHECK_LOCK = threading.Lock()


def run_disk_check():
    """Run `disk-check --quick` and return its output, stderr and exit code."""
    executable = disk_check_executable()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise FileNotFoundError(f"disk-check was not found at {executable}")
    if not DISK_CHECK_LOCK.acquire(blocking=False):
        raise ValueError("The disk check is already running")
    try:
        env = dict(os.environ, PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
        started = time.monotonic()
        try:
            result = subprocess.run([str(executable), "--quick"], capture_output=True, text=True, errors="replace",
                                    timeout=90, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise TimeoutError("The disk check did not finish within 90 seconds")
        return {"output": result.stdout, "errors": result.stderr, "exit_code": result.returncode,
                "seconds": round(time.monotonic() - started, 1), "checked_at": stamp()}
    finally:
        DISK_CHECK_LOCK.release()


def parse_ddev(text):
    # DDEV may emit more than one JSON log record. Never treat failed output as stopped.
    records = []
    try:
        records.append(json.loads(text))
    except ValueError:
        for line in text.splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    for record in reversed(records):
        data = record.get("raw") if isinstance(record, dict) else record
        if isinstance(data, dict):
            data = data.get("projects")
        if isinstance(data, list) and all(isinstance(p, dict) and ("approot" in p or "root" in p) for p in data):
            return data
    raise ValueError("DDEV returned no usable project list")


def ddev_for_project(project_path, registered):
    root = Path(project_path).resolve()
    candidates = [(p, Path(p.get("approot", p.get("root", ""))).resolve()) for p in registered]
    exact = next((p for p, path in candidates if path == root), None)
    if exact:
        return exact
    # Some repositories keep their only DDEV website in a www subfolder.
    nested = [p for p, path in candidates if root in path.parents]
    return nested[0] if len(nested) == 1 else None


def json_records(text):
    try:
        value = json.loads(text)
        return value if isinstance(value, list) else [value]
    except ValueError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def docker_bytes(text):
    match = re.fullmatch(r"([0-9.]+)\s*(B|kB|KB|MB|GB|TB)(?:\s*\(.*\))?", str(text))
    if not match:
        raise ValueError("Unknown Docker size")
    return int(float(match[1]) * 1000 ** {"B": 0, "kB": 1, "KB": 1, "MB": 2, "GB": 3, "TB": 4}[match[2]])


def parse_docker_usage(text):
    rows = json_records(text)
    if {row.get("Type") for row in rows} != {"Images", "Containers", "Local Volumes", "Build Cache"}:
        raise ValueError("Incomplete Docker storage values")
    return [{"type": row["Type"], "count": int(row["TotalCount"]), "active": int(row["Active"]),
             "bytes": docker_bytes(row["Size"]), "reclaimable": docker_bytes(row["Reclaimable"])} for row in rows]


def parse_docker_containers(output):
    rows = json_records(output) if output.strip() else []
    result = []
    for row in rows[:250]:
        if not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ('name', 'image', 'state', 'status', 'ports', 'ddev', 'project')):
            raise ValueError('Invalid Docker container list')
        result.append({key: row[key][:2000] for key in ('name', 'image', 'state', 'status', 'ports', 'project')} | {'is_ddev': row['ddev'] == 'ddev'})
    return result, len(rows) > 250


def parse_vm_disk(text):
    fields = text.strip().splitlines()[-1].split()
    total, used, free = [int(value) * 1024 for value in fields[1:4]]
    if total <= 0 or min(used, free) < 0:
        raise ValueError("Invalid VM storage")
    return {"total": total, "used": used, "free": free, "percent": round(used / (used + free) * 100, 1)}


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / "orbit.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS notes (id TEXT PRIMARY KEY, next_step TEXT, state TEXT, priority TEXT);
                CREATE TABLE IF NOT EXISTS sizes (id TEXT PRIMARY KEY, bytes INTEGER, checked REAL);
                CREATE TABLE IF NOT EXISTS samples (time REAL PRIMARY KEY, used INTEGER, free INTEGER, total INTEGER);
                CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT);
            """)

    def action_key(self):
        """Secret for state-changing requests. Only this user can read the file."""
        path = self.directory / "action.key"
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return path.read_text().strip()
        with os.fdopen(descriptor, "w") as handle:
            handle.write(secrets.token_hex(32) + "\n")
        return path.read_text().strip()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.database, timeout=15)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def notes(self):
        with self.connect() as db:
            return {r[0]: {"next_step": r[1], "state": r[2], "priority": r[3]} for r in db.execute("SELECT * FROM notes")}

    def save_note(self, key, data):
        if not isinstance(data, dict) or not isinstance(data.get("next_step", ""), str):
            raise ValueError("Invalid project note")
        note = data.get("next_step", "").strip()
        state, priority = data.get("state", "active"), data.get("priority", "normal")
        if len(note) > 2000 or state not in STATES or priority not in PRIORITIES:
            raise ValueError("Invalid project note")
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO notes VALUES (?, ?, ?, ?)", (key, note, state, priority))

    def cached(self, key):
        with self.connect() as db:
            row = db.execute("SELECT value FROM cache WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache(self, key, value):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO cache VALUES (?, ?)", (key, json.dumps(value)))


class Dashboard:
    def __init__(self, store, config, settings=None, changes=None):
        self.store = store
        self.settings = settings or Settings(store.directory / "settings.json")
        self.config = migrate_legacy(config) if "roots" in config else validate(config)
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=5)
        self.active = set()
        self.last = {}
        self.foreground_clients = {}
        self.errors = {}
        self.projects = []
        self.mac = None
        self.moon = store.cached("moon:" + self.config["moon_host"] + ":" + self.config["moon_command"]) or (store.cached("moon") if self.config["moon_label"] == "Moon" else None)
        self.probe_attempts = {}
        self.goaccess = GoAccessCache(store.directory)
        self.servers = {self.server_key(item): store.cached(self.server_key(item)) for item in self.config['servers']}
        self.ddev = {"projects": [], "checked_at": None, "error": None}
        self.docker = {"checked_at": None, "status": "unknown", "colima_status": "unknown", "errors": [], "usage": []}
        self.docker_storage = None
        self.docker_storage_at = 0
        self.services = {"items": [], "notices": [], "checked_at": None}
        # A check that began before a service was switched must not report its old state.
        self.services_lock = threading.Lock()
        self.sizes = {}
        with store.connect() as db:
            self.sizes = {r[0]: {"bytes": r[1], "checked_at": datetime.fromtimestamp(r[2], timezone.utc).isoformat()} for r in db.execute("SELECT * FROM sizes")}
        self.started_at = stamp()
        self.action_key = store.action_key()
        self.progress = {}
        # Production supplies native events. Fixtures can keep conservative scans
        # or inject a deterministic event source without watching user folders.
        self.project_changes = changes
        self.projects_full_checked = None
        self.restore()
        self.stop = threading.Event()

    @staticmethod
    def server_key(item):
        return 'moon:' + item['host'] + ':' + item['command']

    def project_scope(self):
        # Cached projects are only valid for the folders and discovery rules that produced them.
        return json.dumps([self.config["sources"], self.config["scan_depth"], self.config["excluded_dirs"]], sort_keys=True)

    def restore(self):
        """Show the last saved state at once; collectors replace it when their first check finishes."""
        cached = self.store.cached("projects")
        if cached and cached.get("scope") == self.project_scope():
            self.projects = cached["projects"]
            self.project_errors = cached.get("errors", [])
            self.projects_checked = cached.get("checked_at")
        if self.config["ddev_enabled"]:
            self.ddev = self.store.cached("ddev") or self.ddev
        if self.config["docker_enabled"]:
            self.docker = self.store.cached("docker") or self.docker

    def project_checks_active(self):
        with self.lock:
            now = time.monotonic()
            self.foreground_clients = {client: until for client, until in self.foreground_clients.items() if until > now}
            return bool(self.foreground_clients) or self.config['projects_background_enabled']

    def set_activity(self, client, active):
        with self.lock:
            self.project_checks_active()  # Expire windows that closed without a final message.
            returning = active and client not in self.foreground_clients
            if active:
                if len(self.foreground_clients) >= 64 and client not in self.foreground_clients:
                    raise ValueError('Too many active windows')
                self.foreground_clients[client] = time.monotonic() + 45
            else:
                self.foreground_clients.pop(client, None)
            if returning:
                # Heartbeats keep the foreground interval; a returning window refreshes now.
                self.schedule('projects', self.collect_projects, True)
                # Tool values can be older after a background interval. Catch up
                # only when due; multiple windows and heartbeats must not force work.
                for name in ('ddev', 'docker', 'services'):
                    if self.config[name + '_enabled']:
                        self.schedule(name, getattr(self, 'collect_' + name))

    def schedule(self, name, fn, force=False):
        with self.lock:
            if name in ('projects', 'sizes') and not force and not self.project_checks_active():
                return
            interval = self.config['intervals'][name]
            if name in ('ddev', 'docker', 'services'):
                self.project_checks_active()  # Expire disconnected foreground leases.
                if not self.foreground_clients:
                    interval = max(interval, self.config['tools_background_interval'])
            if name == 'projects' and self.foreground_clients:
                interval = self.config['projects_foreground_interval']
            if name == 'projects':
                interval = min(interval, self.config['project_full_check_interval'])
            if name in self.active or (not force and time.time() - self.last.get(name, 0) < interval):
                return
            self.active.add(name)
        self.pool.submit(self._run, name, fn)

    def _run(self, name, fn):
        config = self.config
        try:
            fn()
            with self.lock:
                self.errors.pop(name, None)
        except Exception:
            with self.lock:
                self.errors[name] = "Check failed. Refresh to try again."
        finally:
            with self.lock:
                self.active.discard(name)
                self.progress.pop(name, None)
                self.last[name] = time.time() if self.config is config else 0

    def detect(self, sources):
        """Suggest folders for projects outside the given folders, found as discovery would."""
        depth, excluded = self.config['scan_depth'], self.config['excluded_dirs']

        def find_projects(root):
            found, _ = discover_projects([{'path': str(root), 'plain_folders': False}], depth, excluded)
            return [item['path'] for item in found]

        return detect(sources=sources, find_projects=find_projects)

    def update_config(self, data):
        with self.lock:
            previous = self.config
            previous_scope = self.project_scope()
            self.config = self.settings.save(data)
            if self.project_scope() != previous_scope:
                # Warnings from the old folder list no longer describe this configuration.
                self.project_errors = []
            if (previous["moon_host"], previous["moon_command"]) != (self.config["moon_host"], self.config["moon_command"]):
                self.moon = self.store.cached("moon:" + self.config["moon_host"] + ":" + self.config["moon_command"])
            self.servers = {self.server_key(item): self.servers.get(self.server_key(item)) or self.store.cached(self.server_key(item)) for item in self.config['servers']}
            self.last.clear()
        self.refresh(True)
        return copy.deepcopy(self.config)

    def refresh(self, force=False):
        if force and self.project_changes:
            self.project_changes.invalidate()
        if force:
            self.docker_storage_at = 0  # Manual Refresh also measures Docker storage.
        for name in ["mac", "projects", "moon", "ddev", "docker", "sizes", "services"]:
            if name in ("moon", "ddev", "docker", "services") and not self.config[name + "_enabled"]:
                continue
            self.schedule(name, getattr(self, "collect_" + name), force)

    def loop(self):
        while not self.stop.is_set():
            self.refresh()
            self.stop.wait(5)

    def collect_services(self):
        config = self.config
        if not config['services_enabled']:
            return

        def read(args, timeout=8):
            return command(args, timeout=timeout, error_output=True)

        with self.services_lock:
            value = {**local_services.collect(read, descriptions_file=config['service_descriptions_file']), 'checked_at': stamp()}
            with self.lock:
                if self.config is config:
                    self.services = value

    def control_service(self, service_id, action):
        """Switch one personal launchd agent and return the services as they are afterwards."""
        with self.services_lock:
            with self.lock:
                row = next((dict(item) for item in self.services['items'] if item['id'] == service_id), None)
                preference = self.config['service_preferences'].get(service_id, {})
            if row is None:
                return None
            try:
                service_control.perform(command, row, action, preference.get('own', row.get('is_own', False)))
            finally:
                # A short run may end right after this answer, so the next loop checks again.
                self.last['services'] = 0
        self.collect_services()
        with self.lock:
            return copy.deepcopy(self.services)

    def collect_mac(self):
        disk = shutil.disk_usage(str(Path.home()))
        now = time.time()
        with self.store.connect() as db:
            # Keep six months of five-minute points, instead of writing on every poll.
            latest = db.execute("SELECT MAX(time) FROM samples").fetchone()[0]
            if latest is None or now - latest >= 300:
                db.execute("INSERT INTO samples VALUES (?, ?, ?, ?)", (now, disk.used, disk.free, disk.total))
            db.execute("DELETE FROM samples WHERE time < ?", (now - 180 * 86400,))
            history = [{"time": r[0], "used": r[1], "free": r[2], "total": r[3]} for r in db.execute("SELECT * FROM samples WHERE time > ? ORDER BY time", (now - 7 * 86400,))]
        with self.lock:
            self.mac = {"hostname": socket.gethostname().removesuffix(".local"), "total": disk.total, "used": disk.used, "free": disk.free, "percent": round(disk.used / disk.total * 100, 1), "history": history, "checked_at": stamp()}

    def collect_projects(self):
        config = self.config
        with self.lock:
            cached = copy.deepcopy(self.projects)
            previous = {p['id']: p for p in cached}
            errors = list(getattr(self, 'project_errors', []))
        changes = self.project_changes
        batch = None
        if changes:
            changes.configure(config['sources'], cached, config['excluded_dirs'])
            batch = changes.snapshot()
        full = (batch is None or batch.full or self.projects_full_checked is None
                or time.monotonic() - self.projects_full_checked >= config['project_full_check_interval'])
        if full or batch.discovery:
            discovered, errors = discover_projects(config['sources'], config['scan_depth'], config['excluded_dirs'])
            if changes:
                changes.configure(config['sources'], discovered, config['excluded_dirs'], rebuild=True)
        else:
            discovered = cached
        notes = self.store.notes()
        with self.lock:
            self.progress["projects"] = {"done": 0, "total": len(discovered)}

        def inspect(project):
            try:
                if notes.get(project["id"], {}).get("state", project.get("default_state", "active")) == "archived":
                    # Archived projects keep their space in storage, without active Git checks.
                    return {"git": {"available": False, "status": "archived", "changed": 0},
                            "last_modified": previous.get(project["id"], {}).get("last_modified"),
                            'source_modified': previous.get(project['id'], {}).get('source_modified')}
                old = previous.get(project['id'], {})
                needs_check = (full or project['id'] in batch.dirty or not old.get('git')
                               or old['git'].get('status') in ('archived', 'unknown'))
                if not needs_check:
                    return {'git': old['git'], 'last_modified': old.get('last_modified'),
                            'source_modified': old.get('source_modified')}
                git = git_status(project['path'])
                scan_source = full or project['id'] in batch.source_dirty or not old or old.get('git', {}).get('status') == 'archived'
                # Keep source and commit times separate: changing HEAD/index alone
                # can update Git and the displayed timestamp without walking files.
                source_modified = (latest_change(project['path'], excluded_dirs=config['excluded_dirs'])
                                   if scan_source else old.get('source_modified'))
                modified = max(source_modified or 0, git.get('last_commit') or 0) or None
                project['has_ddev'] = (Path(project['path']) / '.ddev/config.yaml').is_file()
                return {'git': git, 'last_modified': modified, 'source_modified': source_modified}
            finally:
                with self.lock:
                    self.progress["projects"]["done"] += 1

        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(inspect, discovered))
        for project, result in zip(discovered, results):
            project.update(result)
            try:
                project["display_path"] = "~/" + str(Path(project["path"]).relative_to(Path.home()))
            except ValueError:
                project["display_path"] = project["path"]
        with self.lock:
            if self.config is not config:
                return
            self.projects = discovered
            self.project_errors = errors
            self.projects_checked = stamp()
            if full:
                self.projects_full_checked = time.monotonic()
            saved = {"scope": self.project_scope(), "projects": discovered, "errors": errors, "checked_at": self.projects_checked}
        self.store.cache("projects", saved)
        if changes:
            # Only acknowledge the events present before discovery/inspection.
            # Events delivered while collectors ran remain dirty for the next check.
            changes.acknowledge(batch.generation)
        # Start sizing as soon as discovery finishes, including the first scan.
        if self.project_checks_active():
            self.schedule("sizes", self.collect_sizes, True)

    def collect_sizes(self):
        with self.lock:
            projects = copy.deepcopy(self.projects)
        def measure(project):
            key = project["id"]
            with self.lock:
                previous = self.sizes.get(key)
            if previous and time.time() - datetime.fromisoformat(previous["checked_at"]).timestamp() < self.config["intervals"]["sizes"]:
                return
            output, code = command(["du", "-sk", project["path"]], timeout=120)
            if code != 0 or not output.split() or not output.split()[0].isdigit():
                with self.lock:
                    self.sizes[key] = {**(previous or {}), "error": "Size could not be measured completely"}
                return
            size = int(output.split()[0]) * 1024
            with self.store.connect() as db:
                db.execute("INSERT OR REPLACE INTO sizes VALUES (?, ?, ?)", (key, size, time.time()))
            with self.lock:
                self.sizes[key] = {"bytes": size, "checked_at": stamp()}
        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(measure, projects))

    def collect_moon(self):
        config = self.config
        if not config["moon_enabled"]:
            return
        enabled = [item for item in config['servers'] if item['enabled']]

        def check(item):
            key = self.server_key(item)
            automatic = item.get('automatic', False)
            options = (item['command'], automatic, item.get('probe_services'), item.get('probe_ports'))
            attempt_key = (key, options)
            previous_attempt, failures = self.probe_attempts.get(attempt_key, (0, 0))
            # Automatic collection has its own minimum and exponential failure backoff.
            if automatic and time.time() - previous_attempt < max(300, config['intervals']['moon']) * 2**min(failures, 4):
                return
            ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=6',
                   '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2', item['host']]
            if automatic:
                # The validated optional executable runs in this same connection.
                custom = (item['command'] + " </dev/null\nprintf '__ORBIT_CUSTOM_EXIT__%s\\n' \"$?\"\n") if item['command'] else ''
                output, code = command(ssh + ['sh -s'], input=custom + probe_script(item), timeout=45)
            else:
                output, code = command(ssh + [item['command']], timeout=45)
            try:
                if code not in (0, 1):
                    raise ValueError('SSH failed')
                if item['command']:
                    custom_output = output.split('__ORBIT_CUSTOM_EXIT__', 1)[0] if automatic else output
                    value = parse_moon(custom_output)
                    custom_code = output.split('__ORBIT_CUSTOM_EXIT__', 1)[1].splitlines()[0] if automatic else str(code)
                    if custom_code not in ('0', '1'):
                        raise ValueError('Status command failed')
                    if custom_code == '1' and not value['warnings']:
                        value['warnings'].append('Server reported a notice without a usable description')
                else:
                    value = {'sections': {}, 'warnings': [], 'checked_at': stamp(), 'error': None}
                if automatic:
                    probe = parse_probe(output)
                    # The custom adapter remains authoritative for its existing sections.
                    for section, rows in probe['sections'].items():
                        if section == 'SYSTEM' or not value['sections'].get(section):
                            value['sections'][section] = rows
                        elif section == 'PORTS':
                            value['sections'][section] += rows
                    value['memory'] = probe['memory']
                    if not item['command']:
                        value['disk'] = probe['disk']
                    value['warnings'] += probe['warnings']
                    self.probe_attempts[attempt_key] = (time.time(), 0)
            except (ValueError, IndexError):
                if automatic:
                    self.probe_attempts[attempt_key] = (time.time(), failures + 1)
                with self.lock:
                    previous = self.servers.get(key) or (self.moon if item is enabled[0] and item['command'] == config['moon_command'] else None)
                    value = copy.deepcopy(previous) or {'sections': {}, 'warnings': [], 'checked_at': None}
                value['error'] = item['label'] + ' is currently unavailable or its status cannot be read. Last values remain visible.'
            value['attempted_at'] = stamp()
            with self.lock:
                if self.config is not config:
                    return
                if not value.get('error'):
                    self.store.cache(key, value)
                self.servers[key] = value
                if item is enabled[0]:
                    self.moon = value

        # Independent failures retain only that connection's last successful values.
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(check, enabled))

    def collect_ddev(self):
        config = self.config
        if not config["ddev_enabled"]:
            return
        output, code = command([executable("ddev"), "list", "--json-output"], timeout=20)
        try:
            if code != 0:
                raise ValueError("DDEV unavailable")
            projects = parse_ddev(output)
            value = {"projects": projects, "checked_at": stamp(), "error": None}
            self.store.cache("ddev", value)
        except ValueError:
            with self.lock:
                value = copy.deepcopy(self.ddev)
            value["error"] = "DDEV is unavailable. Docker may be stopped or unreachable."
        with self.lock:
            if self.config is config:
                self.ddev = value

    def collect_docker(self):
        config = self.config
        if not config["docker_enabled"]:
            return
        value = {"checked_at": stamp(), "status": "unreachable", "colima_status": "unknown", "errors": [], "usage": []}
        colima = executable("colima")
        output, code = command([colima, "list", "--json"])
        try:
            if code != 0:
                raise ValueError()
            profiles = json_records(output)
            value["colima_status"] = "not_installed" if not profiles else "stopped"
        except (ValueError, TypeError):
            profiles = []
            value["errors"].append("Colima status is unavailable.")

        # Storage values are measured at most every DOCKER_STORAGE_INTERVAL; status and
        # containers stay at the normal Docker interval.
        with self.lock:
            storage = None if time.time() - self.docker_storage_at >= DOCKER_STORAGE_INTERVAL else copy.deepcopy(self.docker_storage)
        measured = storage is None
        if measured:
            storage = {"usage": [], "errors": []}

        # Match the socket rather than the context name (the default context may point at Colima).
        output, code = command([executable("docker"), "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
        endpoint = output.strip() if code == 0 else ""
        profile = next((p for p in profiles if endpoint == "unix://" + str(Path.home() / ".colima" / p["name"] / "docker.sock")), None)
        if profile is None and profiles:
            profile = next((p for p in profiles if p["name"] == "default"), profiles[0])
        if profile:
            value["profile"] = profile["name"]
            value["colima_status"] = str(profile.get("status", "unknown")).lower()
            value["docker_on_colima"] = endpoint == "unix://" + str(Path.home() / ".colima" / profile["name"] / "docker.sock")
            if measured and value["colima_status"] == "running" and profile.get("runtime") == "docker":
                output, code = command([colima, "ssh", "--profile", profile["name"], "--", "df", "-Pk", "/var/lib/docker"], timeout=15)
                try:
                    if code != 0:
                        raise ValueError()
                    storage["vm_disk"] = parse_vm_disk(output)
                except (ValueError, IndexError):
                    storage["errors"].append("Free space in the Colima VM could not be measured.")

        # du reports allocated blocks, unlike the much larger logical VM image size.
        paths = [str(p) for p in [Path.home() / ".colima", Path.home() / ".local/share/colima"] if p.is_dir() and not p.is_symlink()]
        if measured and paths:
            output, code = command(["du", "-sk", *paths], timeout=20)
            try:
                if code != 0:
                    raise ValueError()
                storage["host_bytes"] = sum(int(line.split()[0]) * 1024 for line in output.splitlines())
            except (ValueError, IndexError):
                storage["errors"].append("Colima disk usage on Mac could not be measured.")

        if measured:
            output, code = command([executable("docker"), "system", "df", "--format", "{{json .}}"], timeout=20)
            try:
                if code != 0:
                    raise ValueError()
                storage["usage"] = parse_docker_usage(output)
                storage["reachable"] = True
            except (ValueError, TypeError, KeyError):
                storage["errors"].append("Docker is unavailable or its storage values cannot be read.")

        # One read-only list query; request only display fields and the DDEV marker.
        template = '{"name":{{json .Names}},"image":{{json .Image}},"state":{{json .State}},"status":{{json .Status}},"ports":{{json .Ports}},"ddev":{{json (.Label "com.ddev.platform")}},"project":{{json (.Label "com.docker.compose.project")}}}'
        output, code = command([executable("docker"), "ps", "--all", "--format", template], timeout=20)
        value['containers'] = []
        value['containers_error'] = None
        try:
            if code != 0:
                raise ValueError('Container query failed')
            value['containers'], value['containers_truncated'] = parse_docker_containers(output)
        except (ValueError, TypeError, KeyError):
            value['containers_error'] = 'Docker container list is unavailable.'

        # Kept storage values are only valid while Docker still answers.
        if not measured and value['containers_error']:
            measured, storage = True, {"usage": [], "errors": ["Docker is unavailable or its storage values cannot be read."]}
        value["status"] = "running" if storage.get("reachable") else "unreachable"
        value.update({key: storage[key] for key in ("vm_disk", "host_bytes", "usage") if key in storage})
        value["errors"] += storage["errors"]
        with self.lock:
            if self.config is not config:
                return
            self.docker = value
            self.docker_storage = storage
            if measured:
                self.docker_storage_at = time.time() if storage.get("reachable") else 0
        self.store.cache("docker", value)

    def snapshot(self):
        notes = self.store.notes()
        with self.lock:
            projects = copy.deepcopy(self.projects)
            ddev = copy.deepcopy(self.ddev) if self.config["ddev_enabled"] else {"projects": [], "checked_at": None, "error": "DDEV disabled"}
            for project in projects:
                project.update(notes.get(project["id"], {"next_step": "", "state": project.get("default_state", "active"), "priority": "normal"}))
                project["size"] = copy.deepcopy(self.sizes.get(project["id"], {}))
                match = ddev_for_project(project["path"], ddev["projects"])
                project["ddev"] = {"status": "unknown" if ddev["error"] else "unregistered", "url": None} if project["has_ddev"] or match else {"status": "none", "url": None}
                if match:
                    status = str(match.get("status", "unknown")).lower()
                    project["ddev"]["status"] = "unknown" if ddev["error"] else ("running" if status == "running" else "stopped" if status in ("stopped", "paused", "exited") else status)
                    url = match.get("primary_url") or match.get("httpurl")
                    if isinstance(url, str) and urlparse(url).scheme in ("http", "https"):
                        project["ddev"]["url"] = url
            return {"services": copy.deepcopy(self.services) if self.config["services_enabled"] else {"items": [], "notices": [], "checked_at": None}, "servers": [{**item, "status": copy.deepcopy(self.servers.get(self.server_key(item)))} for item in self.config['servers'] if item['enabled']], "app": "Orbit", "mac": copy.deepcopy(self.mac), "moon": copy.deepcopy(self.moon) if self.config["moon_enabled"] else None, "projects": projects, "docker": copy.deepcopy(self.docker) if self.config["docker_enabled"] else {"status": "disabled", "errors": [], "usage": []}, "ddev": {"checked_at": ddev["checked_at"], "error": ddev["error"], "running": None if ddev["error"] or not ddev["checked_at"] else sum(str(p.get("status", "")).lower() == "running" for p in ddev["projects"]), "projects": [{"name": p.get("name", ""), "path": p.get("approot", p.get("root", "")), "status": "unknown" if ddev["error"] else str(p.get("status", "unknown")).lower()} for p in ddev["projects"]]}, "checking": sorted(self.active), "errors": dict(self.errors), "project_errors": getattr(self, "project_errors", []), "projects_checked_at": getattr(self, "projects_checked", None), "started_at": self.started_at, "progress": copy.deepcopy(self.progress), "roots": [source["path"] for source in self.config["sources"]], "custom_pages": custom_pages.status(self.config), "config": copy.deepcopy(self.config), "server_time": stamp()}


STATIC = APP / "static"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}


def static_file(path):
    """Resolve a URL path to a file in static/, or None. Hidden files and other folders stay unreachable."""
    relative = "index.html" if path == "/" else path.lstrip("/")
    parts = relative.split("/")
    if any(not part or part.startswith(".") for part in parts):
        return None
    file = (STATIC / relative).resolve()
    if not file.is_relative_to(STATIC.resolve()) or file.suffix not in STATIC_TYPES or not file.is_file():
        return None
    return file


class Handler(BaseHTTPRequestHandler):
    server_version = "Orbit/1.0"

    def log_message(self, fmt, *args):
        if args and str(args[1] if len(args) > 1 else "") not in ("200", "304"):
            super().log_message(fmt, *args)

    def allowed(self):
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {"http://" + host for host in hosts}

    def send(self, data, code=200, mime="application/json; charset=utf-8", headers=None):
        body = b"" if code == 304 else json.dumps(data, ensure_ascii=False).encode() if mime.startswith("application/json") else data
        self.send_response(code)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if "Content-Security-Policy" not in (headers or {}):
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed():
            return self.send({"error": "Access is restricted to this computer"}, 403)
        path = urlparse(self.path).path
        if path == "/api/goaccess":
            return self.send(self.server.dashboard.goaccess.overview())
        pages = re.fullmatch(r"/api/goaccess/pages/([a-z0-9-]+)", path)
        if pages:
            query = parse_qs(urlparse(self.path).query)
            return self.send(self.server.dashboard.goaccess.pages(pages[1], query.get('period', ['all'])[0], query.get('date', [None])[0],
                                                              crawlers=query.get('crawlers', ['1'])[0] != '0'))
        report = re.fullmatch(r"/api/goaccess/reports/([a-z0-9-]+)", path)
        if report:
            query = parse_qs(urlparse(self.path).query)
            body = self.server.dashboard.goaccess.report(report[1], query.get('period', ['all'])[0])
            if body is None:
                return self.send({'error': 'Report not found'}, 404)
            # GoAccess compiles its own templates. Evaluation is permitted only
            # in this sandboxed report, never in Orbit's document.
            body = readable_report(body, query.get('theme', ['light'])[0])
            return self.send(body, mime='text/html; charset=utf-8', headers={
                'Content-Security-Policy': "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; img-src data:; font-src data:; frame-ancestors 'self'; sandbox allow-scripts; base-uri 'none'; form-action 'none'"})
        page = re.fullmatch(r"/api/custom-pages/([a-z0-9-]{1,40})", path)
        if page:
            # Only the configured file of a configured page; the query only informs the page itself.
            item = custom_pages.find(self.server.dashboard.config, page[1])
            try:
                body = custom_pages.read(item) if item else None
            except ValueError as error:
                return self.send({"error": str(error)}, 413)
            if body is None:
                return self.send({"error": "Page not found"}, 404)
            return self.send(body, mime="text/html; charset=utf-8", headers={"Content-Security-Policy": custom_pages.PAGE_POLICY})
        if path == "/api/state":
            # The dashboard asks with its last ETag and redraws only when the state changed.
            snapshot = self.server.dashboard.snapshot()
            server_time = snapshot.pop("server_time")
            etag = '"' + hashlib.sha1(json.dumps(snapshot, sort_keys=True).encode()).hexdigest() + '"'
            if self.headers.get("If-None-Match") == etag:
                return self.send(None, 304, headers={"ETag": etag})
            snapshot["server_time"] = server_time
            return self.send(snapshot, headers={"ETag": etag})
        match = re.fullmatch(r"/api/projects/([a-f0-9]{20})/commits", path)
        if match:
            dashboard = self.server.dashboard
            with dashboard.lock:
                project = next((dict(p) for p in dashboard.projects if p["id"] == match[1]), None)
            if project is None:
                return self.send({"error": "Project not found"}, 404)
            try:
                return self.send({"commits": recent_commits(project["path"])})
            except ValueError:
                return self.send({"error": "Commit history unavailable"}, 503)
        if path == "/api/settings":
            return self.send(copy.deepcopy(self.server.dashboard.config))
        if path == "/api/detect":
            return self.send(self.server.dashboard.detect(self.server.dashboard.config['sources']))
        if path == "/api/health":
            return self.send({"app": "Orbit", "version": 1})
        file = static_file(path)
        if file is None:
            return self.send({"error": "Not found"}, 404)
        return self.send(file.read_bytes(), mime=STATIC_TYPES[file.suffix])

    def do_POST(self):
        if not self.allowed() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.send({"error": "Request not allowed"}, 403)
        # Reading stays open on 127.0.0.1; changes need the key from the private data folder.
        if not hmac.compare_digest(self.headers.get("X-Orbit-Key", "").encode(), self.server.dashboard.action_key.encode()):
            return self.send({"error": "This window can only view Orbit. Open it from the Mac app or Orbit.command to make changes."}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            limit = 512000 if urlparse(self.path).path in ("/api/settings", "/api/detect") else 12000
            if not 0 <= length <= limit:
                raise ValueError("Request too large")
            data = json.loads(self.rfile.read(length))
            path = urlparse(self.path).path
            dashboard = self.server.dashboard
            if path == '/api/activity':
                if (not isinstance(data, dict) or set(data) != {'client', 'active'}
                        or not isinstance(data['client'], str) or not re.fullmatch(r'[a-f0-9]{32}', data['client'])
                        or type(data['active']) is not bool):
                    raise ValueError('Invalid window activity')
                dashboard.set_activity(data['client'], data['active'])
                return self.send({'ok': True})
            if path == "/api/goaccess/refresh":
                try:
                    return self.send(dashboard.goaccess.refresh(copy.deepcopy(dashboard.config['goaccess'])))
                except ValueError as error:
                    return self.send({'error': str(error)}, 503)
                except Exception:
                    # An unexpected failure (for example a stdlib module missing after a Python
                    # upgrade under the running process) keeps the previous local copy as well.
                    self.log_error("Report download failed for %s\n%s", path, traceback.format_exc().rstrip())
                    return self.send({'error': 'GoAccess download failed unexpectedly; the previous local copy is preserved'}, 503)
            if path == "/api/settings":
                return self.send(dashboard.update_config(data))
            if path == "/api/detect":
                # Detection compares with the folders in the open Settings dialog, saved or not.
                sources = data.get('sources') if isinstance(data, dict) else None
                if not isinstance(sources, list) or not all(isinstance(item, dict) and isinstance(item.get('path', ''), str) for item in sources):
                    raise ValueError('Invalid project folder')
                return self.send(dashboard.detect(sources))
            match_service = re.fullmatch(r"/api/services/([a-f0-9]{20})", path)
            if match_service:
                with dashboard.lock:
                    if not any(item['id'] == match_service[1] for item in dashboard.services['items']):
                        return self.send({'error': 'Service not found'}, 404)
                    config = copy.deepcopy(dashboard.config)
                    config['service_preferences'][match_service[1]] = data
                    # Saving a description changes no service or collection schedule.
                    dashboard.config = dashboard.settings.save(config)
                    return self.send(copy.deepcopy(dashboard.config))
            service_action = re.fullmatch(r"/api/services/([a-f0-9]{20})/(start|stop|run)", path)
            if service_action:
                if data != {}:
                    raise ValueError('Invalid service action')
                try:
                    services = dashboard.control_service(service_action[1], service_action[2])
                except service_control.ControlError as error:
                    return self.send({'error': str(error)}, 409)
                if services is None:
                    return self.send({'error': 'Service not found'}, 404)
                return self.send({'services': services})
            if path == "/api/refresh":
                with dashboard.lock:
                    if time.time() - getattr(dashboard, "manual_refresh", 0) < 5:
                        return self.send({"ok": True})
                    dashboard.manual_refresh = time.time()
                dashboard.refresh(True)
                return self.send({"ok": True})
            refresh_page = re.fullmatch(r"/api/custom-pages/([a-z0-9-]{1,40})/refresh", path)
            if refresh_page:
                item = custom_pages.find(dashboard.config, refresh_page[1])
                if item is None:
                    return self.send({"error": "Page not found"}, 404)
                try:
                    return self.send(custom_pages.refresh(item))
                except custom_pages.RefreshBusy as error:
                    return self.send({"error": str(error)}, 409)
                except custom_pages.RefreshFailed as error:
                    return self.send({"error": str(error)}, 502)
                except TimeoutError as error:
                    return self.send({"error": str(error)}, 504)
            if path == "/api/disk-check":
                try:
                    return self.send(run_disk_check())
                except FileNotFoundError as error:
                    return self.send({"error": str(error)}, 404)
                except ValueError as error:
                    return self.send({"error": str(error)}, 409)
                except TimeoutError as error:
                    return self.send({"error": str(error)}, 504)
            match = re.fullmatch(r"/api/projects/([a-f0-9]{20})(/open|/terminal|/editor)?", path)
            if not match:
                return self.send({"error": "Not found"}, 404)
            with dashboard.lock:
                project = next((p for p in dashboard.projects if p["id"] == match[1]), None)
            if not project:
                return self.send({"error": "Project not found"}, 404)
            if match[2] == "/terminal":
                try:
                    open_terminal(project, dashboard.config)
                except ValueError as error:
                    return self.send({"error": str(error)}, 400)
            elif match[2] == "/editor":
                editor = dashboard.config["editor"]
                if editor == "none":
                    raise ValueError("Choose an editor in Settings first")
                _, code = command(["open", "-a", editor, project["path"]])
                if code != 0:
                    raise ValueError("Could not open the editor")
            elif match[2] == "/open":
                _, code = command(["open", project["path"]])
                if code != 0:
                    return self.send({"error": "Could not open the folder"}, 500)
            else:
                dashboard.store.save_note(project["id"], data)
                dashboard.schedule("projects", dashboard.collect_projects, True)
            return self.send({"ok": True})
        except (ValueError, TypeError) as error:
            return self.send({"error": str(error) if isinstance(error, ValueError) else "Invalid input"}, 400)
        except Exception:
            # The client only learns that the change failed; the cause goes to the log.
            self.log_error("Unhandled error for POST %s\n%s", urlparse(self.path).path, traceback.format_exc().rstrip())
            return self.send({"error": "Save failed"}, 500)


def load_config(data_dir=None):
    return Settings((data_dir or APP / "data") / "settings.json", APP / "config.json").value


def main():
    parser = argparse.ArgumentParser(description="Orbit, your local project dashboard")
    parser.add_argument("--port", type=int, default=41865)
    parser.add_argument("--data-dir", type=Path, default=APP / "data")
    parser.add_argument("--managed", action="store_true", help="Isolate collectors for the native app lifecycle")
    parser.add_argument("--parent-pid", type=int, help="Native app process to watch")
    args = parser.parse_args()
    if args.managed:
        # The native app terminates this group, including running collector commands.
        if os.getpgrp() != os.getpid():
            os.setsid()
    os.umask(0o077)
    settings = Settings(args.data_dir / "settings.json", APP / "config.json")
    changes = ProjectChanges(APP)
    dashboard = Dashboard(Store(args.data_dir), settings.value, settings, changes=changes)
    if args.managed:
        parent_pid = args.parent_pid or os.getppid()

        def watch_parent():
            # Also clean up collectors if macOS force-quits the native app.
            while not dashboard.stop.wait(1):
                if os.getppid() != parent_pid:
                    os.killpg(os.getpid(), signal.SIGTERM)

        threading.Thread(target=watch_parent, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.dashboard = dashboard
    threading.Thread(target=dashboard.loop, daemon=True).start()
    # The managed app passes the key directly; browser mode opens this address once.
    print(f"Orbit is running at http://127.0.0.1:{args.port}" + ("" if args.managed else f"/#key={dashboard.action_key}"), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        dashboard.stop.set()
        server.server_close()
        dashboard.pool.shutdown(wait=True)
        changes.close()


if __name__ == "__main__":
    main()
