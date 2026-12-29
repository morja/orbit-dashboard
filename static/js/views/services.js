import { icon } from '../icons.js';
/* Local background services. Only the buttons in Details change launchd; annotations never do. */
import { api } from '../api.js';
import { ago } from '../format.js';
import { escape, markup } from '../html.js';
import { systemMessage, t, tHtml, locale } from '../i18n.js';
import { formatMoment, scheduleLabel } from '../schedule.js';
import { defaultServicesSelection, projectList, store } from '../store.js';
import { notify } from '../toast.js';

const statusLabels = {running: 'Running', active: 'Active', waiting: 'Waiting', failed: 'Last run failed', paused: 'Paused', completed: 'Completed', disabled: 'Disabled', not_loaded: 'Not loaded', unknown: 'Unknown', scheduled: 'Scheduled'};
// Failures first, then what is busy, then what rests.
const statusOrder = ['failed', 'running', 'active', 'waiting', 'scheduled', 'paused', 'completed', 'disabled', 'not_loaded', 'unknown'];
// Usual or resting states stay plain text, so the colored badges stand out.
const badgeColors = {failed: 'red', running: '', active: '', paused: 'gray'};
const originLabels = {own: 'My services', third_party: 'Third party', apple: 'Apple'};
const kindLabels = {launchd: 'launchd', cron: 'Cron', t3: 'T3 Code'};
const preference = row => store.data.config.service_preferences?.[row.id] || {};
const isOwn = row => preference(row).own ?? row.is_own ?? false;
const origin = row => isOwn(row) ? 'own' : row.origin;
const title = row => row.about?.name || row.display_name || row.name;
const definitionType = row => row.kind === 't3' ? t('Scheduled task in T3 Code') : row.kind === 'cron' ? t('Cron job') : row.scope === 'system' ? 'LaunchDaemon' : 'LaunchAgent';

// A personal description wins over the short and the long text of the descriptions file.
const fileDescription = row => row.about?.short || row.about?.what || '';
const description = row => preference(row).description || fileDescription(row);

// The descriptions file may name the project; otherwise the innermost project folder
// around the script or program tells it.
function projectName(row) {
  if (row.about?.project) return row.about.project;
  const file = row.script || row.program;
  if (!file) return '';
  const around = (store.data.projects || []).filter(project => file.startsWith(project.path + '/'));
  return around.sort((a, b) => b.path.length - a.path.length)[0]?.name || '';
}

const projectsNamed = name => store.data.projects.filter(project => project.name === name);

// Only a project Orbit knows can be opened.
function projectMarkup(row) {
  const name = projectName(row);
  if (!name) return '';
  return projectsNamed(name).length
    ? markup`<button type="button" class="service-project" data-service-project="${escape(name)}" aria-label="${escape(t('Show project {name}', {name}))}">${escape(name)}</button>`
    : markup`<span class="service-project">${escape(name)}</span>`;
}

function showProject(name) {
  const list = store.projectLists.projects;
  list.filters = {...projectList().filters, query: name, showArchived: projectsNamed(name).every(project => project.state === 'archived')};
  location.hash = '#projects';
}

const statusMarkup = row => markup`<span class="${row.status in badgeColors ? `badge ${badgeColors[row.status]}` : 'service-resting'}">${escape(t(statusLabels[row.status] || 'Unknown'))}</span>`;

// T3 Code tasks are tagged automatically; all other tags come from the descriptions file.
const rowTags = row => [...new Set([...(row.about?.tags || []), ...(row.kind === 't3' ? [kindLabels.t3] : [])])];
const tagColors = 8;

// Colors follow the alphabet, so up to eight tags never share one.
function serviceTags() {
  return [...new Set((store.data.services?.items || []).flatMap(rowTags))].sort((a, b) => a.localeCompare(b, 'en'));
}

const compareText = (a, b) => a.localeCompare(b, locale(), {numeric: true});
const comparisons = {
  name: (a, b) => compareText(title(a), title(b)),
  project: (a, b) => compareText(projectName(a), projectName(b)),
  tag: (a, b) => compareText(rowTags(a)[0], rowTags(b)[0]),
  status: (a, b) => statusOrder.indexOf(a.status) - statusOrder.indexOf(b.status),
};

const hasSortValue = {project: row => !!projectName(row), tag: row => rowTags(row).length > 0};

// Favorites lead every order; rows without a tag or project come last in both directions.
function compareRows(a, b) {
  const {sort, direction} = store.servicesSelection;
  const favorites = Number(!!preference(b).favorite) - Number(!!preference(a).favorite);
  if (favorites) return favorites;
  const has = hasSortValue[sort] || (() => true);
  const empty = Number(!has(a)) - Number(!has(b));
  if (empty) return empty;
  const order = has(a) ? comparisons[sort](a, b) : 0;
  return (direction === 'desc' ? -order : order) || comparisons.name(a, b);
}

function columnHeader(label, key) {
  const {sort, direction} = store.servicesSelection;
  const active = sort === key;
  const ascending = direction === 'asc';
  return markup`<th aria-sort="${active ? (ascending ? 'ascending' : 'descending') : 'none'}">
    <button class="column-sort" data-service-sort="${key}">${escape(label)}<span aria-hidden="true">${active ? (ascending ? '↑' : '↓') : '↕'}</span></button></th>`;
}

// One place for the default, so opening the view and Reset filters show the same list.
// The sort order is not a filter and stays as chosen.
function selectServices(changes = {}) {
  const {sort, direction} = store.servicesSelection;
  Object.assign(store.servicesSelection, defaultServicesSelection(), {sort, direction}, changes);
}

function select(key, label, options) {
  return markup`<label>${escape(label)} <select data-service-filter="${key}" aria-label="${escape(label)}">
    ${options.map(([value, text]) => markup`<option value="${escape(value)}" ${store.servicesSelection[key] === value ? 'selected' : ''}>${escape(text)}</option>`)}
  </select></label>`;
}

function rowMarkup(row, tags, activeTag, lastFavorite) {
  const personal = preference(row);
  // One line per service: the description is a tooltip here and part of Details.
  // Without one, say at least where the service comes from.
  const identity = [row.origin === 'apple' && t('Part of macOS'), row.name !== title(row) && row.name].filter(Boolean).join(' · ');
  const hint = description(row) || identity;
  return markup`<tr data-service-id="${row.id}" class="${lastFavorite ? 'last-favorite' : ''}">
    <td class="service-star"><button class="icon-button" data-service-favorite="${row.id}" aria-label="${escape(t('Favorite'))}" aria-pressed="${String(!!personal.favorite)}">${personal.favorite ? '★' : '☆'}</button></td>
    <td class="service-name"><button class="service-title" data-service-edit="${row.id}" aria-haspopup="dialog" ${hint ? `data-tooltip="${escape(hint)}"` : ''}><strong>${escape(title(row))}</strong></button>${row.kind === 'cron' && markup`<span class="service-kind">${escape(kindLabels[row.kind])}</span>`}</td>
    <td class="service-project-cell">${projectMarkup(row)}</td>
    <td class="service-tags">${rowTags(row).map(tag => markup`<button class="service-tag" data-service-tag="${escape(tag)}" data-tag-color="${tags.indexOf(tag) % tagColors + 1}" aria-pressed="${String(tag === activeTag)}">${escape(tag)}</button>`)}</td>
    <td class="service-status">${statusMarkup(row)}
      ${row.missing && markup`<small class="service-failed">${escape(missingLabel(row))}</small>`}
      ${row.status === 'failed' && row.exit_code != null && markup`<small class="service-failed">${tHtml('Exit code')} ${row.exit_code}</small>`}
      ${row.status === 'paused' && row.last_status === 'failed' && markup`<small class="service-failed">${tHtml('Last run failed')}</small>`}</td>
    <td class="service-schedule">${escape(scheduleLabel(row.schedule))}</td>
    <td class="service-action" aria-hidden="true">${icon('chevron')}</td>
  </tr>`;
}

// Descriptions may mark commands and paths with backticks, as in Markdown.
const withCode = text => escape(text).replace(/`([^`]+)`/g, '<code>$1</code>');

const homePath = path => path.replace(/^\/Users\/[^/]+\//, '~/');
const missingLabel = row => row.missing === row.script ? t('Script missing') : t('Program missing');

function factList(entries) {
  const facts = entries.filter(([, value]) => value);
  return facts.length > 0 && markup`<dl class="service-facts">${facts.map(([label, value]) => markup`<dt>${tHtml(label)}</dt><dd>${value}</dd>`)}</dl>`;
}

function summaryMarkup(row) {
  const about = row.about || {};
  const text = about.what || about.short;
  return markup`<div class="service-meta">${statusMarkup(row)}${rowTags(row).map(tag => markup`<span class="service-tag" data-tag-color="${serviceTags().indexOf(tag) % tagColors + 1}">${escape(tag)}</span>`)}${projectMarkup(row)}</div>
    ${text && markup`<p class="service-about">${withCode(text)}</p>`}`;
}

// When it runs comes first, where it lives second.
function factsMarkup(row) {
  const about = row.about || {};
  const file = path => path && escape(homePath(path));
  const runs = factList([
    ['Schedule', escape(scheduleLabel(row.schedule))],
    ['Next run', row.next_run && escape(formatMoment(row.next_run))],
    ['Last run', row.last_run ? escape(formatMoment(row.last_run)) : row.kind === 't3' && tHtml('Not run yet')],
    ['Last error', escape(row.last_error)],
    ['Runs', row.run_count > 0 && String(row.run_count)],
    ['Exit code', row.exit_code != null && String(row.exit_code)],
    ['PID', row.pid > 0 && String(row.pid)],
  ]);
  const technical = factList([
    ['Type', escape(definitionType(row)) + (row.scope === 'system' ? ' · ' + tHtml('System-wide') : '')],
    ['Identifier', row.kind === 'launchd' && escape(row.name)],
    ['Script', file(row.script)],
    ['Program', row.program !== row.script && file(row.program)],
    ['Configuration', file(row.path)],
    ['Source', about.source && withCode(about.source)],
    // With a button above, the command would only repeat it.
    ['Turn off', about.off && !controllable(row) && withCode(about.off)],
  ]);
  return markup`${runs && markup`<h3>${tHtml('Execution')}</h3>${runs}`}<h3>${tHtml('Technical details')}</h3>${technical}`;
}

const controllable = row => isOwn(row) && row.actions?.length > 0;

// The question takes the place of the buttons, so the dialog keeps its height.
function controlMarkup(row, {confirming, busy}) {
  if (!controllable(row)) {
    return row.missing && isOwn(row) ? markup`<div class="service-control"><p>${tHtml('{file} no longer exists, so this service cannot run.', {file: `<code>${escape(homePath(row.missing))}</code>`})}</p></div>` : '';
  }
  const button = (action, label, primary) => markup`<button type="button" class="button ${primary ? 'primary' : 'secondary'}" data-service-action="${action}" ${busy ? 'disabled' : ''}>${escape(label)}</button>`;
  const on = row.actions.includes('stop');
  const text = busy ? t('One moment …')
    : confirming ? t('Turn off? It stays off after the next login.')
      : row.missing ? t('The file this service runs no longer exists.')
        : on ? t('This service is on.') : t('This service is off.');
  const buttons = confirming ? [button('cancel', t('Cancel')), button('stop', t('Turn off'), true)]
    : on ? [row.actions.includes('run') && button('run', t('Run now')), button('confirm', t('Turn off'))]
      : [button('start', t('Turn on'), true)];
  return markup`<div class="service-control"><p role="status">${escape(text)}</p><div>${buttons}</div></div>`;
}

export function servicesView() {
  if (!store.data.config.services_enabled) return `<div class="panel">${tHtml('Local service checks are disabled. Enable them in Settings → Tools.')}</div>`;
  const data = store.data.services || {items: [], notices: []};
  const selection = store.servicesSelection;
  const tags = serviceTags();
  // A remembered tag may have left the descriptions file; it must not empty the list.
  const activeTag = tags.includes(selection.tag) ? selection.tag : 'all';
  // Personal services nearly all run as the user; a hidden filter must not apply.
  const showScope = selection.origin !== 'own';
  const rows = data.items.filter(row => {
    const personal = preference(row);
    return (!selection.favorites || personal.favorite) &&
      (selection.origin === 'all' || origin(row) === selection.origin) &&
      (activeTag === 'all' || rowTags(row).includes(activeTag)) &&
      (!showScope || selection.scope === 'all' || row.scope === selection.scope) &&
      (selection.kind === 'all' || row.kind === selection.kind) &&
      (selection.status === 'all' || row.status === selection.status) &&
      [row.name, title(row), row.display_name, projectName(row), row.program, row.script, row.path, personal.description, row.about?.short, row.about?.what, ...rowTags(row)].join(' ').toLocaleLowerCase(locale()).includes(selection.query.toLocaleLowerCase(locale()));
  }).sort(compareRows);
  const favoriteCount = rows.filter(row => preference(row).favorite).length;
  const hiddenPersonal = selection.origin === 'own' && !rows.length ? data.items.filter(isOwn).length : 0;
  const empty = hiddenPersonal
    ? markup`<p>${tHtml('{count} personal services are hidden by the other filters.', {count: hiddenPersonal})}</p><button class="button secondary" id="services-show-own">${tHtml('Show all my services')}</button>`
    : !data.checked_at ? tHtml('Checking')
      : selection.origin !== 'own' ? tHtml('No services match this selection.')
        : markup`<p>${tHtml('No personal services found. Show all services to mark one as yours under Details.')}</p><button class="button secondary" id="services-show-all">${tHtml('Show all services')}</button>`;
  return markup`
    ${(data.notices || []).map(message => markup`<div class="notice">${escape(systemMessage(message))}</div>`)}
    <section class="panel services-panel">
      <div class="section-heading"><h2>${tHtml('Local services')}</h2><span>${escape(ago(data.checked_at))}</span></div>
      <div class="integration-toolbar">
        <label class="search-box"><input id="services-search" value="${escape(selection.query)}" placeholder="${escape(t('Search services …'))}" aria-label="${escape(t('Search services …'))}"></label>
        ${select('origin', t('Origin'), [...Object.entries(originLabels).map(([key, value]) => [key, t(value)]), ['all', t('All')]])}
        ${tags.length > 0 && select('tag', t('Tag'), [['all', t('All')], ...tags.map(tag => [tag, tag])])}
        ${showScope && select('scope', t('Runs as'), [['all', t('All')], ['user', t('Current user')], ['system', t('System-wide')]])}
        ${select('kind', t('Type'), [['all', t('All')], ...Object.entries(kindLabels)])}
        ${select('status', t('Status'), [['all', t('All')], ...Object.entries(statusLabels).map(([key, value]) => [key, t(value)])])}
        <label><input type="checkbox" data-service-filter="favorites" ${selection.favorites ? 'checked' : ''}> ${tHtml('Favorites only')}</label>
        <button class="button secondary" id="services-reset">${tHtml('Reset filters')}</button>
      </div>
      <div class="table-wrap"><table><thead><tr><th aria-label="${escape(t('Favorite'))}">☆</th>${columnHeader(t('Name'), 'name')}${columnHeader(t('Project'), 'project')}${columnHeader(t('Tags'), 'tag')}${columnHeader(t('Status'), 'status')}<th>${tHtml('Schedule')}</th><th aria-hidden="true"></th></tr></thead>
        <tbody>${rows.length ? rows.map((row, index) => rowMarkup(row, tags, activeTag, index === favoriteCount - 1 && index < rows.length - 1)) : markup`<tr><td colspan="7">${empty}</td></tr>`}</tbody>
      </table></div>
      <p class="scope">${tHtml('{shown} of {total} services', {shown: rows.length, total: data.items.length})}</p>
    </section>`;
}

export function servicesSummary() {
  if (!store.data.config.services_enabled) return '';
  const rows = (store.data.services?.items || []).filter(row => preference(row).favorite);
  if (!rows.length) return '';
  return markup`<section class="panel favorite-services"><div class="section-heading"><h2>${icon('services')}<a href="#services">${tHtml('Favorite services')}</a></h2></div>
    ${rows.map(row => markup`<a class="attention-row service-summary ${row.status === 'failed' ? '' : 'info'}" href="#services">
      <span class="attention-icon">${icon('services')}</span>
      <div><strong>${escape(description(row) || title(row))}</strong><p class="${row.status === 'failed' ? 'service-failed' : ''}">${escape(t(statusLabels[row.status] || 'Unknown'))}</p></div>
      <span class="icon-button" aria-hidden="true">${icon('arrow')}</span>
    </a>`)}
  </section>`;
}

// The service in the open dialog. Its form fields are filled once, so a check in
// the background never discards what someone is typing.
let editing = null;
let control = {confirming: false, busy: false};

function setHtml(id, html) {
  const node = document.getElementById(id);
  // Unchanged parts stay in place and keep focus and text selection.
  if (node.renderedHtml === html) return;
  node.renderedHtml = html;
  node.innerHTML = html;
}

/** Bring status, buttons and facts of the open dialog up to date. */
export function updateServiceDialog() {
  if (!document.getElementById('service-dialog').open || !editing) return;
  editing = store.data.services?.items.find(row => row.id === editing.id) || editing;
  document.getElementById('service-dialog-title').textContent = title(editing);
  setHtml('service-summary', summaryMarkup(editing));
  setHtml('service-control', controlMarkup(editing, control));
  setHtml('service-facts', factsMarkup(editing));
}

export function bindServicesEvents(render) {
  const content = document.getElementById('content');
  const dialog = document.getElementById('service-dialog');
  async function save(id, value) {
    store.data.config = await api('/api/services/' + id, value);
    render();
  }
  async function runAction(action) {
    const row = editing;
    control = {confirming: action === 'confirm', busy: !['confirm', 'cancel'].includes(action)};
    updateServiceDialog();
    if (control.busy) {
      try {
        store.data.services = (await api(`/api/services/${row.id}/${action}`, {})).services;
        const name = title(row);
        notify(action === 'start' ? t('{name} is on', {name}) : action === 'stop' ? t('{name} is off', {name}) : t('{name} was started', {name}));
      } catch (error) { notify(error.message); }
      // Another service may have been opened in the meantime.
      if (editing === row || editing?.id === row.id) control = {confirming: false, busy: false};
      render();
      updateServiceDialog();
    }
    // The pressed button is gone; keep keyboard users inside the control.
    if (dialog.open) document.querySelector('#service-control button')?.focus({preventScroll: true});
  }
  dialog.addEventListener('click', event => {
    const action = event.target.closest('[data-service-action]')?.dataset.serviceAction;
    const project = event.target.closest('[data-service-project]')?.dataset.serviceProject;
    if (action) runAction(action);
    if (project) { dialog.close(); showProject(project); }
  });
  content.addEventListener('input', event => {
    if (event.target.id !== 'services-search') return;
    store.servicesSelection.query = event.target.value;
    render();
  });
  content.addEventListener('change', event => {
    const key = event.target.dataset.serviceFilter;
    if (!key) return;
    store.servicesSelection[key] = event.target.type === 'checkbox' ? event.target.checked : event.target.value;
    event.target.blur();
    render();
  });
  content.addEventListener('click', async event => {
    const favorite = event.target.closest('[data-service-favorite]');
    // The whole row opens the details, except its own buttons and selected text.
    const edit = event.target.closest('[data-service-edit]')
      || (!event.target.closest('button') && !String(getSelection()) && event.target.closest('[data-service-id]'));
    const tag = event.target.closest('[data-service-tag]')?.dataset.serviceTag;
    if (tag) {
      // A second click on the active tag shows all tags again.
      store.servicesSelection.tag = store.servicesSelection.tag === tag ? 'all' : tag;
      render();
    }
    const project = event.target.closest('[data-service-project]')?.dataset.serviceProject;
    if (project) showProject(project);
    const column = event.target.closest('[data-service-sort]')?.dataset.serviceSort;
    if (column) {
      const selection = store.servicesSelection;
      selection.direction = selection.sort === column && selection.direction === 'asc' ? 'desc' : 'asc';
      selection.sort = column;
      render();
      content.querySelector(`[data-service-sort="${column}"]`)?.focus({preventScroll: true});
    }
    if (event.target.closest('#services-show-all')) {
      selectServices({origin: 'all'});
      render();
    }
    if (event.target.closest('#services-show-own, #services-reset')) {
      selectServices();
      render();
    }
    if (favorite) {
      const row = store.data.services.items.find(row => row.id === favorite.dataset.serviceFavorite);
      favorite.disabled = true;
      try { await save(row.id, {...preference(row), favorite: !preference(row).favorite}); }
      catch (error) { notify(error.message); favorite.disabled = false; }
    }
    if (edit) {
      editing = store.data.services.items.find(row => row.id === (edit.dataset.serviceEdit || edit.dataset.serviceId));
      control = {confirming: false, busy: false};
      document.getElementById('service-description').value = preference(editing).description || '';
      // The placeholder is the text the row shows while no personal description is set.
      document.getElementById('service-description').placeholder = fileDescription(editing);
      document.getElementById('service-own').checked = !!isOwn(editing);
      document.getElementById('service-ownership-hint').textContent = editing.kind === 't3'
        ? t('Scheduled tasks from T3 Code are yours by default. You can change this classification.')
        : editing.listed ? t('Listed in your service descriptions file. You can change this classification.')
          : editing.is_own ? t('Detected from a program or script in your home folder, or your user crontab. You can change this classification.')
            : t('Mark services you created yourself. Running under your user account alone does not make a service yours.');
      document.getElementById('service-favorite').checked = !!preference(editing).favorite;
      dialog.showModal();
      updateServiceDialog();
      dialog.scrollTop = 0;
    }
  });
  for (const id of ['service-cancel', 'service-close']) document.getElementById(id).addEventListener('click', () => dialog.close());
  document.getElementById('service-form').addEventListener('submit', async event => {
    event.preventDefault();
    const button = document.getElementById('service-save');
    button.disabled = true;
    try {
      await save(editing.id, {description: document.getElementById('service-description').value, own: document.getElementById('service-own').checked, favorite: document.getElementById('service-favorite').checked});
      dialog.close();
    } catch (error) { notify(error.message); }
    finally { button.disabled = false; }
  });
}
