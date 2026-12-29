/* Shared dashboard state. Modules read and change it through this object. */

export function projectList() {
  return {
    filters: {status: 'all', query: '', category: 'all', group: 'all', showArchived: false},
    sort: {key: 'activity', direction: 'desc'},
  };
}

// Open with the services that concern the user; every other service stays one filter away.
export const defaultServicesSelection = () => ({query: '', origin: 'own', tag: 'all', scope: 'all', status: 'all', kind: 'all', favorites: false, sort: 'tag', direction: 'asc'});

export const store = {
  // Last snapshot from /api/state, or null before the first answer.
  data: null,
  view: 'overview',
  servicesSelection: defaultServicesSelection(),
  expandedServices: new Set(),
  selectedServer: null,
  // ID of the custom page shown by the #page route.
  selectedPage: null,
  trafficSelection: {report: null, period: '30', date: '', mode: 'pages', query: '', sort: 'requests', merged: false, crawlers: true, page: 1},
  integrationLists: {
    ddev: {query: '', status: 'all', sort: 'name', direction: 'asc'},
    containers: {query: '', status: 'all', scope: 'all', sort: 'name', direction: 'asc'},
  },
  // Overview and Projects keep independent selections, including session searches.
  projectLists: {overview: projectList(), projects: projectList()},
  get filters() { return this.projectLists[this.view === 'overview' ? 'overview' : 'projects'].filters; },
  get sort() { return this.projectLists[this.view === 'overview' ? 'overview' : 'projects'].sort; },
  set sort(value) { this.projectLists[this.view === 'overview' ? 'overview' : 'projects'].sort = value; },
};
