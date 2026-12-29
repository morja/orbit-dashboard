import { icon } from '../icons.js';
/* Local background services. Personal annotations never change launchd or cron. */
import { api } from '../api.js';
import { ago } from '../format.js';
import { escape, markup } from '../html.js';
import { systemMessage, t, tHtml, locale } from '../i18n.js';
import { formatMoment, scheduleLabel } from '../schedule.js';
import { defaultServicesSelection, store } from '../store.js';
import { notify } from '../toast.js';

const statusLabels = {running: 'Running', active: 'Active', waiting: 'Waiting for next start', failed: 'Last run failed', paused: 'Paused', completed: 'Completed', disabled: 'Disabled', not_loaded: 'Not loaded', unknown: 'Unknown', scheduled: 'Scheduled'};
const originLabels = {own: 'My services', third_party: 'Third party', apple: 'Apple'};
const kindLabels = {launchd: 'launchd', cron: 'Cron', t3: 'T3 Code'};
const preference = row => store.data.config.service_preferences?.[row.id] || {};
const isOwn = row => preference(row).own ?? row.is_own ?? false;
const origin = row => isOwn(row) ? 'own' : row.origin;
const title = row => row.display_name || row.name;
const definitionType = row => row.kind === 't3' ? t('Scheduled task in T3 Code') : row.kind === 'cron' ? t('Cron job') : row.scope === 'system' ? 'LaunchDaemon' : 'LaunchAgent';

// A personal description wins over the short and the long text of the descriptions file.
const fileDescription = row => row.about?.short || row.about?.what || '';
const description = row => preference(row).description || fileDescription(row);

// T3 Code tasks are tagged automatically; all other tags come from the descriptions file.
const rowTags = row => [...new Set([...(row.about?.tags || []), ...(row.kind === 't3' ? [kindLabels.t3] : [])])];
const tagColors = 8;

// Colors follow the alphabet, so up to eight tags never share one.
function serviceTags() {
  return [...new Set((store.data.services?.items || []).flatMap(rowTags))].sort((a, b) => a.localeCompare(b, 'en'));
}

function runTimes(row) {
  if (row.kind !== 't3') return '';
  return markup`${row.next_run && markup`<small>${tHtml('Next: {time}', {time: escape(formatMoment(row.next_run))})}</small>`}
    <small>${row.last_run ? tHtml('Last: {time}', {time: escape(formatMoment(row.last_run))}) : tHtml('Not run yet')}</small>`;
}

// One place for the default, so opening the view and Reset filters show the same list.
function selectServices(changes = {}) {
  Object.assign(store.servicesSelection, defaultServicesSelection(), changes);
}

function select(key, label, options) {
  return markup`<label>${escape(label)} <select data-service-filter="${key}" aria-label="${escape(label)}">
    ${options.map(([value, text]) => markup`<option value="${escape(value)}" ${store.servicesSelection[key] === value ? 'selected' : ''}>${escape(text)}</option>`)}
  </select></label>`;
}

function rowMarkup(row, tags, activeTag) {
  const personal = preference(row);
  const about = description(row);
  // Without a description, say at least where the service comes from.
  const identity = [row.origin === 'apple' && t('Part of macOS'), row.name !== title(row) && row.name].filter(Boolean).join(' · ');
  return markup`<tr data-service-id="${row.id}">
    <td class="service-star"><button class="icon-button" data-service-favorite="${row.id}" aria-label="${escape(t('Favorite'))}" aria-pressed="${String(!!personal.favorite)}">${personal.favorite ? '★' : '☆'}</button></td>
    <td class="service-name">
      <strong>${escape(title(row))}</strong>${row.kind === 'cron' && markup`<span class="service-kind">${escape(kindLabels[row.kind])}</span>`}
      ${rowTags(row).map(tag => markup`<button class="service-tag" data-service-tag="${escape(tag)}" data-tag-color="${tags.indexOf(tag) % tagColors + 1}" aria-pressed="${String(tag === activeTag)}">${escape(tag)}</button>`)}
      ${about ? markup`<p>${escape(about)}</p>` : identity && markup`<small>${escape(identity)}</small>`}
    </td>
    <td class="service-status"><span class="badge ${row.status === 'failed' ? 'red' : ['running', 'active'].includes(row.status) ? '' : 'gray'}">${escape(t(statusLabels[row.status] || 'Unknown'))}</span>
      ${row.status === 'failed' && row.exit_code != null && markup`<small class="service-failed">${tHtml('Exit code')} ${row.exit_code}</small>`}
      ${row.status === 'paused' && row.last_status === 'failed' && markup`<small class="service-failed">${tHtml('Last run failed')}</small>`}</td>
    <td class="service-schedule">${escape(scheduleLabel(row.schedule))}${runTimes(row)}</td>
    <td class="service-action"><button class="button secondary" data-service-edit="${row.id}">${tHtml('Details')}</button></td>
  </tr>`;
}

// Descriptions may mark commands and paths with backticks, as in Markdown.
const withCode = text => escape(text).replace(/`([^`]+)`/g, '<code>$1</code>');

function factsMarkup(row) {
  const about = row.about || {};
  const facts = [
    ['Type', definitionType(row)],
    ['Identifier', row.kind === 'launchd' && row.name],
    ['Runs as', t(row.scope === 'user' ? 'Current user' : 'System-wide')],
    ['Tags', rowTags(row).join(', ')],
    ['Status', t(statusLabels[row.status] || 'Unknown')],
    ['Schedule', scheduleLabel(row.schedule)],
    ['Next run', row.next_run && formatMoment(row.next_run)],
    ['Last run', row.last_run ? formatMoment(row.last_run) : row.kind === 't3' && t('Not run yet')],
    ['Last error', row.last_error],
    ['Runs', row.run_count > 0 && String(row.run_count)],
    ['PID', row.pid > 0 && String(row.pid)],
    ['Exit code', row.exit_code != null && String(row.exit_code)],
    ['Program', row.program],
    ['Script', row.script],
    ['Configuration', row.path],
  ].filter(([, value]) => value).map(([label, value]) => markup`<dt>${tHtml(label)}</dt><dd>${escape(value)}</dd>`);
  const notes = [['Source', about.source], ['Turn off', about.off]]
    .filter(([, value]) => value).map(([label, value]) => markup`<dt>${tHtml(label)}</dt><dd>${withCode(value)}</dd>`);
  return markup`${about.what && markup`<p class="service-about">${withCode(about.what)}</p>`}
    <dl class="service-facts">${facts}${notes}</dl>`;
}

export function servicesView() {
  if (!store.data.config.services_enabled) return `<div class="panel">${tHtml('Local service checks are disabled. Enable them in Settings → Tools.')}</div>`;
  const data = store.data.services || {items: [], notices: []};
  const selection = store.servicesSelection;
  const tags = serviceTags();
  // A remembered tag may have left the descriptions file; it must not empty the list.
  const activeTag = tags.includes(selection.tag) ? selection.tag : 'all';
  const rows = data.items.filter(row => {
    const personal = preference(row);
    return (!selection.favorites || personal.favorite) &&
      (selection.origin === 'all' || origin(row) === selection.origin) &&
      (activeTag === 'all' || rowTags(row).includes(activeTag)) &&
      (selection.scope === 'all' || row.scope === selection.scope) &&
      (selection.kind === 'all' || row.kind === selection.kind) &&
      (selection.status === 'all' || row.status === selection.status) &&
      [row.name, row.display_name, row.program, row.script, row.path, personal.description, row.about?.short, row.about?.what, ...rowTags(row)].join(' ').toLocaleLowerCase(locale()).includes(selection.query.toLocaleLowerCase(locale()));
  }).sort((a, b) => title(a).localeCompare(title(b), locale(), {numeric: true}));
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
        ${select('scope', t('Runs as'), [['all', t('All')], ['user', t('Current user')], ['system', t('System-wide')]])}
        ${select('kind', t('Type'), [['all', t('All')], ...Object.entries(kindLabels)])}
        ${select('status', t('Status'), [['all', t('All')], ...Object.entries(statusLabels).map(([key, value]) => [key, t(value)])])}
        <label><input type="checkbox" data-service-filter="favorites" ${selection.favorites ? 'checked' : ''}> ${tHtml('Favorites only')}</label>
        <button class="button secondary" id="services-reset">${tHtml('Reset filters')}</button>
      </div>
      <div class="table-wrap"><table><thead><tr><th aria-label="${escape(t('Favorite'))}">☆</th><th>${tHtml('Name')}</th><th>${tHtml('Status')}</th><th>${tHtml('Schedule')}</th><th>${tHtml('Details')}</th></tr></thead>
        <tbody>${rows.length ? rows.map(row => rowMarkup(row, tags, activeTag)) : markup`<tr><td colspan="5">${empty}</td></tr>`}</tbody>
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

export function bindServicesEvents(render) {
  const content = document.getElementById('content');
  const dialog = document.getElementById('service-dialog');
  let editing;
  async function save(id, value) {
    store.data.config = await api('/api/services/' + id, value);
    render();
  }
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
    const edit = event.target.closest('[data-service-edit]');
    const tag = event.target.closest('[data-service-tag]')?.dataset.serviceTag;
    if (tag) {
      // A second click on the active tag shows all tags again.
      store.servicesSelection.tag = store.servicesSelection.tag === tag ? 'all' : tag;
      render();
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
      editing = store.data.services.items.find(row => row.id === edit.dataset.serviceEdit);
      document.getElementById('service-label').textContent = title(editing);
      document.getElementById('service-description').value = preference(editing).description || '';
      // The placeholder is the text the row shows while no personal description is set.
      document.getElementById('service-description').placeholder = fileDescription(editing);
      document.getElementById('service-own').checked = !!isOwn(editing);
      document.getElementById('service-facts').innerHTML = factsMarkup(editing);
      document.getElementById('service-ownership-hint').textContent = editing.kind === 't3'
        ? t('Scheduled tasks from T3 Code are yours by default. You can change this classification.')
        : editing.listed ? t('Listed in your service descriptions file. You can change this classification.')
          : editing.is_own ? t('Detected from a program or script in your home folder, or your user crontab. You can change this classification.')
            : t('Mark services you created yourself. Running under your user account alone does not make a service yours.');
      document.getElementById('service-favorite').checked = !!preference(editing).favorite;
      dialog.showModal();
    }
  });
  document.getElementById('service-cancel').addEventListener('click', () => dialog.close());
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
