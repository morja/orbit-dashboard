# Orbit Dashboard

A local developer dashboard for macOS. Keep track of projects, Git work and storage.
DDEV, Docker and a server connection are optional. Requires Python 3.10 or newer,
with no additional Python packages or account. Licensed under MIT.

An AI can set up Orbit using the [setup guide](ai-setup.md). All workspace
settings are editable in the app. See the [technology decision](technology.md)
and [contribution guide](../CONTRIBUTING.md).

English is the default language. Choose German in Settings. Documentation, source
comments and internal messages use English. Project names, custom categories,
paths and personal notes retain their original content.

## Launch

Open **Orbit Dashboard** through Spotlight or `~/Applications/Orbit Dashboard.app`.
The Mac app displays the dashboard in its own WebKit window. It starts the local
backend and stops its process group when the last window closes or you press Cmd+Q.
A parent-process check also stops the owned backend after a forced app termination.
No separate browser is required.

Settings live in `data/settings.json`; notes live in `data/orbit.sqlite3`. An Orbit
backend started independently is reused and remains running after the app closes.
The backend binds only to `127.0.0.1`.

Viewing the dashboard needs no key. Changes such as notes, settings, **Refresh** and
opening a terminal, editor or folder require the key in `data/action.key`, which only
your user account can read. The Mac app passes it to its window. `Orbit.command`
opens the address with the key once, and `python3 server.py` prints that address.
A browser tab opened without the key can view Orbit but not change anything.

### Startup sequence

1. The app checks `http://127.0.0.1:41865/api/health` every 0.25 seconds.
2. An existing Orbit backend is reused. A different service on that port produces
   an error, and the app does not start another backend.
3. If nothing responds, the app launches the Python interpreter chosen at build
   time with `server.py --managed --parent-pid <App-PID>` in the source directory.
   Output goes to `data/orbit.log`.
4. Managed mode creates a separate process group. Closing the app sends SIGTERM
   to the group, including running `du`, Git and SSH calls. If the app disappears,
   the backend stops itself within a second.
5. After 25 seconds without a response, the app offers **Try again**.

The app's `Info.plist` records the source directory and interpreter. An app-owned
backend is available only while the app is running.

Changes take effect as follows:

- HTML, CSS and JavaScript: reload with Cmd+R. Files are served from the source
  directory with `Cache-Control: no-store`.
- Backend code or direct changes to `data/settings.json`: restart the app.
  Changes saved through Settings take effect immediately.
- Swift code: rebuild with `python3 macos/build.py`.

## Build the Mac app

Requires Apple developer tools and Python 3.10 or newer. The build uses the calling
Python interpreter:

```sh
python3 macos/build.py
```

The build installs the app in `~/Applications` and registers it with macOS.
`macos/Orbit.swift` provides the WebKit window and manages the Python backend.
The installed interpreter and source directory remain necessary. Rebuild after
moving the source directory or changing interpreters. This is not a portable
app with an embedded Python runtime.

## Browser mode and optional autostart

Double-click **Orbit.command** in Finder to start a background backend and open
<http://127.0.0.1:41865>. Repeating this opens the existing instance.
To run in the foreground and stop with Ctrl+C:

```sh
python3 server.py
```

For a persistent backend that starts at login:

```sh
python3 install_autostart.py
```

Close the Mac app first. This optional mode continues running when the app closes.
The launch agent is `~/Library/LaunchAgents/one.tearoom.orbit-dashboard.plist`.
To disable it:

```sh
launchctl bootout gui/$(id -u)/one.tearoom.orbit-dashboard
rm ~/Library/LaunchAgents/one.tearoom.orbit-dashboard.plist
```

## Features

- Overview of free Mac space, projects and uncommitted Git changes.
- Project search, categories, groups, filters, sorting and Finder shortcuts.
- Git branches, staged/unstaged/untracked entries, conflicts and local commits
  compared with the last locally known upstream state. Collectors never fetch,
  pull, commit or push.
- The Git column distinguishes repositories without a remote, branches without
  upstream tracking and branches in sync with the last locally known upstream.
  A configured upstream whose difference cannot be read is marked unavailable.
- Registered DDEV projects, running status and local website links. Unavailable
  status is shown as unknown rather than stopped.
- Project status, priority and next-step notes in the local database.
- Optional Moon-compatible server status: services, websites, storage, backups
  and Gasamba. Orbit reads an existing SSH status command and changes no services.
- Project folder sizes and Mac storage history collected from the first launch.
- Last server values remain visible after connection failures and restarts.

## Data and measurement scope

`data/orbit.sqlite3` stores notes, size readings, server status and Mac history.
`data/orbit.log` contains startup output. Both stay local and are excluded from Git.
The dashboard uses no external fonts or APIs.

Default intervals are 30 seconds for Mac storage, one minute for foreground project checks
and DDEV, five minutes for background project checks, two minutes for server status
and Docker, and one hour for folder sizes. Existing saved intervals are preserved.
Docker status and containers follow the Docker interval; storage values (`docker system df`,
free space in the Colima VM and Colima disk usage on the Mac) are measured at most every
ten minutes. Manual Refresh and an unreachable Docker measure them again immediately.
Under Settings → Advanced, disable **Check projects in the background** to pause
project discovery, Git, last-changed and folder-size checks while no authenticated
Orbit window is active. Returning to the foreground checks projects immediately;
checks already running finish normally. The foreground interval and background
interval are independently editable. Manual Refresh still works while paused.

**Tools in the background**, under Settings → Advanced, sets a minimum interval
for Docker, DDEV and local service checks while no authenticated window is active.
It defaults to 300 seconds. Longer configured tool intervals are preserved. Returning
to Orbit immediately starts any tool checks due at their normal foreground intervals;
heartbeats and additional windows do not force duplicate checks. Manual Refresh
still checks tools immediately. Mac storage and SSH server checks keep their own schedules.

Foreground windows report activity every 15 seconds. Closed or disconnected
windows expire after 45 seconds, and each window has its own activity identity.
The native app reports activation, key-window and minimization changes explicitly.
Read-only browser windows cannot activate project checks without the local action key.

On macOS, filesystem notifications mark changed projects for their next scheduled
check. Unchanged projects reuse cached Git and last-changed values without walking
their source folders. Returning to Orbit immediately checks pending changes rather
than rescanning every project. Notifications continue to accumulate in the background
while project scans are paused. Notifications are asynchronous; changes delivered
during a check remain pending for the following check.

Each inspected Git repository uses three read-only Git processes. File changes,
branch, upstream and ahead/behind counts share one status query; commit time and
the remote list are read separately. This also applies to full fallback checks.

Source edits, deletions and renames trigger a source timestamp scan for that project.
Changes confined to Git metadata, logs, hidden folders or configured excluded folders
update Git without walking source files. Source and commit timestamps are cached
separately, so commit-only changes still update last changed. Project discovery runs
again for new/removed project folders and other structural changes. Linked worktrees
also watch their external Git metadata and shared references.

**Full project checks**, under Settings → Advanced, default to 1800 seconds.
Full checks also run on startup, after settings changes, after dropped/coalesced
events, and on manual Refresh. If notifications are unavailable or a watched root
is missing, Orbit falls back to full scans at the normal project interval. The
foreground-only preference still applies to automatic full checks. Folder-size
checks retain their separate hourly interval.

The dashboard window asks for new values every 10 seconds, only while
it is active and visible; this is also configurable. Unchanged values are answered
with `304 Not Modified` and are not redrawn.

The compact live status shows when projects were last checked, rather than the
current clock time. While updating older project values, it keeps their age visible;
overdue values are marked in amber. Staleness allows the configured foreground or
enabled background interval, at least three minutes, plus 30 seconds of scheduling
grace. The Notices panel uses the same rule. Running project checks are polled every second
so their completed results appear promptly when returning to Orbit.

The last project list, Git status, DDEV and Docker values are saved after each check.
After a restart Orbit shows them immediately, with their original check time, and
replaces them as fresh checks finish. Saved projects are ignored when project
folders or discovery rules change. During the first check after a start, and after
**Refresh**, a thin bar below the top bar shows progress; for projects it counts the
checked repositories. Routine background checks only update the status label. Storage history samples every five minutes, retains six months and
displays the last seven days. At most two folder-size scans run concurrently; each
has a 120-second limit. Incomplete measurements are marked.

Project discovery searches configured roots up to the configured depth, six by
default. Git repositories, DDEV configuration and project files such as
`package.json`, `composer.json`, `pyproject.toml`, `Cargo.toml` or `go.mod` identify
projects. A detected project ends discovery in that subtree to avoid counting its
dependencies or nested repositories. Container folders are split into their projects.
Hidden folders, symbolic links and excluded dependency/build folders are skipped.
Direct folders without project markers can also be included.

Last-changed checks use directory entries directly, read each source file's
modification time once, and honor the configured excluded folders. Uncommitted
edits still count. Hidden folders other than `.ddev`, symlinks, `.log` files and
Orbit's own `data/` directory are excluded.

Folder sizes include dependencies and Git files, but exclude separate Docker
volumes and DDEV databases. APFS clones, snapshots and purgeable space may differ
from Finder's figures or cause shared blocks to be counted more than once.

The Moon adapter reads existing DNS/TLS/HTTP checks performed **from Moon**. An
active service does not guarantee a working application. A logged backup success
is not a new restore test. Orbit performs neither restore tests nor server mutations.
Backup and Review-SMB currently reflect the configured Moon command rather than
generic backup or service discovery. Optional PORTS rows are displayed alongside
the legacy Review-SMB check. See the [adapter format and limits](ai-setup.md#server-status-adapter-and-its-current-limits).
The adapter currently expects the Moon status text format, including its original
German protocol identifiers. These identifiers are retained for compatibility.

## Settings

Settings are organized into Appearance, Tools, Servers, Project folders and Advanced
tabs. Navigation and Save/Cancel stay visible while the selected panel scrolls.
Switching tabs keeps unsaved changes; Save applies all sections together. Appearance opens first. Project folders use compact, expandable rows showing their
path, category and group. Search by any of those values; expand a row to edit its details.

Use the gear button in the sidebar or top bar to configure project folders,
categories, groups, archive defaults, DDEV, Docker/Colima, terminal, editor,
language, appearance, server access, discovery depth, excluded folders and intervals.

English is the default; German is optional. Language changes take effect after
saving. Number and date formats follow the selected language. Native menus update
as well. User-authored content is never translated automatically.

Appearance supports **Light**, **Dark** and **Automatic**, which follows the system.
The independent theme selector offers **Orbit** as the original design, **Ocean**,
**Sand**, **Lavender** and **Graphite**, each in light and dark. Appearance previews
immediately; Cancel restores the saved appearance. Save persists it.

The overview uses a single status strip above recent projects, with attention and
server summaries in a side column. When the Mac disk is 85% full or more, the
attention notice offers a **Check** button. It runs `~/Work/Cockpit/bin/disk-check
--quick` through the backend and shows the report in a dialog (monospace, scrollable,
with Copy and Close). The command is a local Cockpit tool that only reads: free
space, local Time Machine snapshots, Time Machine mode, unused Docker data and
suggestions. Orbit never passes `--thin`, never deletes anything and offers no
custom command setting. If the command is missing, the dialog names the expected
path; a failed run shows its stderr and exit code. Service lists expand on demand. On smaller
windows the side column stacks below the project list. The full Projects view
retains paths and next-step columns; long paths stay on one line and shorten in
the middle to fit the available width, with the complete path in the tooltip; project notes stay available from each row.

Appearance also provides **Font size** (80–160%), **Contrast** (100–200%) and
**Overall zoom** (70–200%). Font size changes text independently; zoom scales text,
icons and spacing together. Contrast strengthens text and borders using the
selected palette in either light or dark mode. All three default to 100%, preview
immediately and persist only on Save. Settings keep their normal zoom so the controls
remain reachable during preview. Percentages are selected in 5% steps; existing
intermediate values remain available. **Layout density** switches between **Compact**
and **Comfortable** spacing independently of text size and zoom. The slightly wider
sidebar can collapse to icons; its state is retained locally in the browser or native
window. Every page uses a compact header. Cancel restores saved appearance values. **Reset to
100%** resets the three controls without changing your theme or language.


**Detect environment** lists installed tools and suggests folders with projects
that no project folder covers yet. It looks in conventional folders (`~/Work`,
`~/Projects`, `~/Developer`, `~/Code`, `~/src`, `~/AndroidStudioProjects`) and next
to configured folders, compares with the folders currently in the dialog, and never
suggests a parent of configured folders. Suggestions start unticked and take category
and grouping from neighbouring folders. In the Mac app, **Choose …** beside each path
opens the macOS folder dialog. Detection activates nothing and makes no SSH connection. Fresh copies have no personal
paths or active server checks.

`data/settings.json` uses the schema illustrated by `config.example.json`.
An older `config.json` is migrated once if settings do not yet exist. The original
file remains intact. Existing IDs, categories, groups, archive defaults and notes
are preserved. Missing language settings default to English. SSH uses BatchMode.
The `servers` list supports separate names, SSH aliases, status commands and enabled
states. The Servers page lists enabled connections and shows the selected server’s
services, websites, storage and backups. Direct links retain the selection on reload.
Choose **Show in overview** for each server independently of its checks. A single
selected server shows its name, free disk space and health in the status strip.
Multiple selected servers show a combined count and health, with individual cards
in the side column. Storage focuses on the Mac and local projects. Server disk
values remain on the Servers page and its overview cards. Cards show expandable
services, free space and the last
successful backup. Hidden servers remain available on the Servers page and keep
their checks and attention notices. Each server has its own cached status; a failed
connection retains its own last values. Existing single-server settings migrate
automatically. The original `moon_*` fields remain a compatibility view of the first
enabled server. The status command must be a single executable name or path, without arguments
or shell syntax.

## Custom pages

Custom pages let other tools on this Mac put views into Orbit without Orbit knowing
their content. A tool writes a self-contained HTML file; Orbit shows it as its own
page in the sidebar and can run the tool again with **Refresh**.

Configure pages under Settings → **Custom pages**: add, rename, reorder,
show or hide, and remove them. In `data/settings.json` they are the `custom_pages`
list, in sidebar order:

| Field | Meaning |
| --- | --- |
| `id` | Stable identifier, `a-z`, `0-9` and `-`, up to 40 characters. Orbit derives one from the file path when it is missing and keeps it when the page is renamed or moved. Direct links use it: `#page?id=<id>`. |
| `name` | Sidebar and top-bar name, up to 80 characters. Shown as written, never translated. |
| `file` | Absolute path (or `~/…`) to an `.html` file. |
| `refresh_command` | Optional absolute path (or `~/…`) to a single executable, without arguments or shell syntax, the same rule as the server status command. Empty hides Refresh. |
| `enabled` | `false` keeps the entry in Settings but removes it from the sidebar, the page endpoint and refresh. |

At most 30 pages are supported. Enabled pages appear below the built-in destinations
with a document icon. The page view keeps Orbit's top bar with the page name, the
file's modification time as “Generated …” and the page's own **Refresh** button.
While the file does not exist, the page shows “No page generated yet” instead of an error.
When the file changes on disk, the next dashboard poll reloads the page.

**How the file is served.** `GET /api/custom-pages/<id>` returns the configured file
of an enabled page and nothing else: there is no path parameter and no directory
listing. Unknown, disabled or missing pages answer 404; files larger than 16 MiB are
refused. The response carries this Content-Security-Policy:

```
default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;
font-src data:; frame-ancestors 'self'; sandbox allow-scripts; base-uri 'none'; form-action 'none'
```

Orbit embeds it in an `<iframe sandbox="allow-scripts">`: no same-origin access, top
navigation, forms or popups. The page runs in an opaque origin and cannot read Orbit's
document, its action key, browser storage or the API. The page must therefore be
self-contained: inline CSS and JavaScript, images and fonts as `data:` URLs, no
external requests. Links that navigate away do not work inside the sandbox.

**Refresh.** `POST /api/custom-pages/<id>/refresh` requires the `X-Orbit-Key` header
like every other change. It runs the configured executable as an argument array of
one element, without a shell, with standard input closed, from your home folder and
with a `PATH` that includes Homebrew. Output is captured; the command may run for up
to 180 seconds and stays in Orbit's process group, so closing the Mac app stops it.
Only one refresh per page runs at a time (a second request answers 409). On success
the view reloads the page and shows a short confirmation. On failure it keeps the
last page and shows the exit code with the last lines of stderr (502), a timeout
(504) or a command that is missing or not executable (400).

**Appearance contract.** The frame address carries Orbit's current appearance as
query parameters, and Orbit reloads the frame when the appearance changes:

| Parameter | Values |
| --- | --- |
| `theme` | `light` or `dark`; Automatic is resolved from the system setting. |
| `palette` | `orbit`, `ocean`, `sand`, `lavender` or `graphite`. |
| `scale` | Font scale as a number, for example `1` or `1.2`. |

A page reads them and applies them to its own `<html>`, for example:

```html
<script>
  const query = new URLSearchParams(location.search);
  document.documentElement.dataset.theme = query.get('theme') || 'light';
  document.documentElement.dataset.palette = query.get('palette') || 'orbit';
  document.documentElement.style.fontSize = (Number(query.get('scale')) || 1) * 100 + '%';
</script>
```

To match Orbit, copy the design tokens from `static/css/tokens.css` and, for the
palettes, `static/css/themes.css` into the page. Both key off `data-theme` and
`data-palette` on `<html>`, so the parameters above select the same colors.

## Development and verification

Python standard library and plain HTML, CSS and JavaScript modules, with no
frontend build step. The [frontend structure](frontend.md) describes the files
and conventions. Source text is English; German text lives in
`static/js/locales/de.js` and applies only to source-owned text. Project names,
paths and notes remain untouched.

```sh
python3 -m unittest discover -s tests -v
pnpm run check             # module syntax and missing German translations
python3 tests/native.py   # close the installed Mac app first
```

Tests cover Git edge cases, discovery, status parsers, notes, local APIs and
cross-origin protection. Native tests check startup, normal shutdown, forced app
termination and preservation of an independently started backend.

Both browser tests start their own backend with synthetic projects, settings and
command output. They never read your projects, contact a server or need the Mac app.
Playwright is the only development dependency and is not needed to run Orbit:

```sh
pnpm install
pnpm exec playwright install chromium
pnpm run test:browser
```

An existing Playwright installation works as well:

```sh
ORBIT_PLAYWRIGHT_MODULE=/path/to/node_modules/playwright node tests/browser.cjs
ORBIT_PLAYWRIGHT_MODULE=/path/to/node_modules/playwright node tests/settings-browser.cjs
```

`tests/browser.cjs` covers sorting, filters, the archive switch, the action key,
dialogs, the Docker, server and storage views and a narrow viewport.
`tests/custom-pages-browser.cjs` covers custom pages with a synthetic page and
refresh scripts: sidebar, direct links, the sandbox, theme parameters, refresh
success, failure and busy state, empty states and editing in Settings.
`tests/settings-browser.cjs` covers saving, reopening, validation, detection, both
languages, appearance modes, all themes and a narrow viewport. Screenshots go to
the system's temporary folder as `orbit-*.png`.

## Archive, activity and Git preview

Set **Archived** in a project note and return it to **Active** at any time. Archived
projects are hidden from the project list and Git attention notices by default.
**Show archived** includes them and their archive category. Files are not moved.
Archived projects are no longer actively checked for Git changes, but their sizes
remain included in the storage view.

By default, the newest source-file modification or commit appears first.
Dependencies, Git internals and build folders do not count. Recently copied or
checked-out files may therefore appear recent. Paths are displayed relative to home.

Column headers sort by name, size, Git activity, DDEV, last change and next step.
Click again to reverse direction. Missing values remain at the bottom. Git sorting
prioritizes conflicts, changed entries and local commits.

Clicking an uncommitted Git badge previews up to twelve filenames and statuses.
Larger lists show the remaining count. Untracked folders may appear as one entry.
File contents are not read.

## Terminal and editor

The terminal button opens the configured terminal. Automatic chooses cmux when
available, otherwise Terminal. A selected editor receives its own open button.
cmux reuses a local workspace with exactly the same working directory or creates
one. Its CLI starts the app if needed. Orbit does not execute commands in existing
terminals or perform Git mutations. An accessible cmux CLI is required.

## Docker and Colima

The overview shows free space in Colima's data partition. Details distinguish VM
capacity, physical Colima disk usage on Mac and free Mac space. Docker reports
images, containers, volumes/databases and build cache with estimated reclaimable
space. All registered DDEV projects count, including those outside configured roots.
Unknown values remain explicitly unknown.

Checks do not start containers or delete data. The Docker endpoint is compared
with the Colima profile; different sources are identified. VM data-partition size
is measured directly and may differ from the configured virtual disk size. Mac
usage is based on allocated file blocks.

## Sources and categories

New installations choose their own project folders and categories. Legacy root lists
are converted once into sources. A Work root uses its immediate subfolders as
categories, without customer-specific folder rules. Current settings and manually
assigned category and group names remain unchanged.

Categories, groups, status filters and search can be combined. Archive defaults
apply until a manually saved project state overrides them. Notes survive because
project IDs depend on canonical absolute paths.

A single registered DDEV project under a repository, such as `www`, is associated
with its parent. Multiple sites do not result in a guessed status. Categories can
be selected with buttons or the keyboard.

## Browser app window

Open `http://127.0.0.1:41865/` in Chrome and use its menu to install the page as an app,
named **Orbit Dashboard**. Brave offers a similar option. The shortcut can be opened
through Spotlight. This browser shortcut does not own the backend; configure the
optional launch agent if you want the backend to start at login.

## Open-source preparation

MIT licensing, generic settings and an [AI setup plan](ai-setup-plan.md) are
included. The designed interface remains the product foundation.

Before public release, audit a clean export for personal content and verify AI
setup on a second Mac. The private Git history contains older personal configuration
and must not be published without review. Personal reference tests also need a
release review. Local maintainer rules stay in ignored `AGENTS.local.md`.
A portable, signed app with bundled Python is a separate distribution step.


## Optional SSH collection and project columns

Server settings support explicitly activated automatic SSH queries without installing
anything remotely. Leave the command empty for automatic collection, or keep a custom
command and enable automatic queries to add system and RAM data. Existing servers
keep automatic queries disabled. See [SSH collection](ai-setup.md#opt-in-automatic-ssh-queries)
for permissions, supported systems and retry intervals.

The server view puts system details, storage and backup above services,
websites and ports. Storage includes a usage bar when a numeric percentage is available.
Project tables place Last changed directly after Git status. DDEV appears only when
DDEV checks are configured. Appearance can hide the Next step column; project notes
remain editable using the pencil button.

Appearance → Project columns controls Storage, Last changed, DDEV and Next step.
DDEV still requires a configured integration. Hidden columns do not remove notes or
project data. Last changed displays relative time, such as “2 hours ago”, with the complete local
date and time in its tooltip. It uses the newest file modification or commit, not a record of human
editing. Automatic writes count too; dependency/build folders, Git metadata and `.log` files are excluded.

## Isolated native verification

The build accepts `--output /path/to/Orbit-preview.app` to preserve an installed
Orbit app while testing a clean source export. The native checks accept the same
bundle via `python3 tests/native.py --app /path/to/Orbit-preview.app`. The source
folder and Python interpreter are still referenced by the bundle. Close other
Orbit instances before testing because native instances share port 41865.

## Local background services

Enable **Check local background services** in Settings → Tools. Checks run every
120 seconds by default; change the interval under Advanced. Orbit reads plist
definitions in the standard user, third-party and Apple LaunchAgents/LaunchDaemons
directories, plus `launchctl print` and `print-disabled` for the current GUI user
and system domains. Global agents are shown in the current user's context. User
definitions shadow global agents with the same label. Services without a plist in
these directories, other users' sessions and bundled app helpers are outside this view.

Files without a label define no service and are skipped, as are Apple files Orbit
cannot parse. Any other unreadable definition is named in a notice.

A loaded job with a PID is running. A loaded idle job with a nonzero last exit code
is marked as a failed last run; otherwise it is waiting. Definitions absent from
a readable runtime list are not loaded. Explicit runtime overrides identify disabled
jobs that are not loaded; unavailable runtime data stays unknown. A successful exit code describes the
last reported process result, not application health. No last-run timestamp is inferred.

A definition outside macOS itself whose script or program no longer exists is marked
Script missing or Program missing; it is usually a leftover.

Cron rows come from the current user's `crontab -l` and readable `/etc/crontab`.
Other users' and root crontabs are not queried. Scheduled means a definition exists;
execution results, daemon health and run times are unknown. Only the first command
token is displayed. Launchd arguments and environment values are omitted.

Scheduled tasks of T3 Code appear as a third type when its local database
(`~/.t3/userdata/statev2.sqlite`) exists. Orbit opens it read-only and takes the
title, schedule, next and last run, result and run count; prompts and webhook
credentials are never read. Tasks count as My services and are active, running,
paused, completed or marked as a failed last run. The database belongs to T3 Code:
if its format changes, the view shows a notice and the other services stay visible.

Schedules are shown in words, such as Every hour, Daily 07:05 or Sunday 18:00.
Rules without a safe plain reading, such as `0 9-17 * * 1-5` or a launchd hour
without a minute, stay visible as written.

### Service descriptions

Point at a name, or focus it with the keyboard, to read what the service does; click the
row for Details. The text comes from, in this order: your own
description under Details, then the optional **Service descriptions file** in
Settings → Tools (`service_descriptions_file`, an absolute path to a `.json` file):

```json
{
  "mac": {
    "launchd:com.example.backup": {
      "name": "Example backup",
      "project": "example",
      "short": "Backs up the example project every night",
      "tags": ["Backup"],
      "what": "Longer explanation, shown under Details",
      "source": "`~/scripts/backup.sh`",
      "off": "`launchctl bootout gui/$(id -u)/com.example.backup`"
    },
    "t3-task:Weekly report": { "short": "Writes the weekly report" }
  },
  "system": { "mac": { "launchd:com.vendor.*": "Vendor updater" } }
}
```

Keys under `mac` are `launchd:<label>`, `launchd-system:<label>` for definitions
outside your home folder, `crontab:<command without redirections>` and
`t3-task:<title>`. `name` replaces the script or application name. `project` names the
project the service belongs to; without it, Orbit uses the project folder that contains
the script or program. Click the project to see it under Projects. The tooltip shows `short`, or `what` without it; the
other fields appear under Details. `tags` holds up to three short labels, shown in color
in their own column; click one, or use the Tag filter, to see only those services. T3 Code
tasks get their tag automatically. Services listed under `mac` count as My services.
`system` holds label patterns for software you did not set up; those texts do not
change the origin. Other keys are ignored. A missing or invalid file gives a notice.
The file is read with each service check and never changed.

### Origin and filters

The view opens with My services, and Reset filters returns to them; choose
Origin → All for the complete list. Favorites come first, then services sorted by
their first tag; click Name, Project, Tags or Status to change the order, which Orbit
remembers. Sorting by status puts failures first. Runs as is offered when
Origin is not My services. Origin and execution scope are separate filters. Apple origin follows the system
definition directory. My services includes everything listed in the descriptions
file, T3 Code tasks, the current user's cron entries and
launchd programs or scripts located in the user's home folder outside application
bundles and managed directories such as Library, Applications and package data.
This is a path-based inference, not proof of authorship. Merely running as the user
does not qualify a service. Manual own-service choices override detection in either
direction. Under Details, change that classification, add a description and select Favorite. Favorites
appear on Overview. The table shows readable application, script or service names;
label, scope, process ID, last exit code and full program, script and configuration
paths stay in Details. Names and paths remain searchable. A failed run shows its exit code in the table. These annotations stay in local settings and never alter job
definitions. Checks use no sudo and never load, unload, start or stop services.

### Turn a service on or off

Details of My services has buttons for launchd agents defined in `~/Library/LaunchAgents`:

- **Turn off** asks first, then unloads the agent (`launchctl bootout`) and disables it,
  so it stays off after the next login.
- **Turn on** enables and loads it (`launchctl enable`, `bootstrap`). An agent that runs
  at login starts right away; a scheduled one waits for its next time.
- **Run now** starts one run of an idle agent (`launchctl kickstart`) without changing
  its schedule.

Orbit does this only when you press a button and never edits the definition. System
services, agents of applications in `/Library`, cron jobs and T3 Code tasks have no
buttons. A service whose script is missing cannot be turned on.

