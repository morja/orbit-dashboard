const { chromium } = require(process.env.ORBIT_PLAYWRIGHT_MODULE || 'playwright');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');

// Dashboard checks against a synthetic workspace; they never read the user's projects or server.
const shot = (name) => path.join(os.tmpdir(), `orbit-${name}.png`);

(async () => {
  const fixture = spawn(process.env.ORBIT_TEST_PYTHON || 'python3', [path.join(__dirname, 'serve_dashboard_fixture.py')]);
  fixture.stderr.on('data', (data) => process.stderr.write(data));
  let browser;
  let page;
  const errors = [];
  try {
    const lines = readline.createInterface({ input: fixture.stdout });
    const ready = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Fixture did not start')), 15000);
      lines.once('line', (line) => { clearTimeout(timer); resolve(JSON.parse(line)); });
      fixture.once('exit', (code) => { clearTimeout(timer); reject(new Error('Fixture exited: ' + code)); });
    });
    browser = await chromium.launch({ executablePath: process.env.ORBIT_BROWSER_EXECUTABLE || undefined, headless: true });
    page = await browser.newPage({ viewport: { width: 1440, height: 1100 }, deviceScaleFactor: 1 });
    page.setDefaultTimeout(15000);
    page.on('requestfailed', request => {
      const failure = request.failure()?.errorText;
      // Reloads deliberately cancel the previous page's in-flight polling.
      if (failure !== 'net::ERR_ABORTED') errors.push(`${new URL(request.url()).pathname}: ${failure}`);
    });
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (msg) => { if (msg.type() === 'error') errors.push(msg.text()); });
    const names = () => page.locator('#project-table .name-button strong').allTextContents();
    const paths = () => page.locator('.project-path').evaluateAll(items => items.map(node=>node.dataset.fullPath));

    await page.goto(ready.url + '/#key=' + ready.key);
    await page.waitForSelector('#project-table tbody tr');
    // Native foreground notifications must send authenticated, ordered transitions.
    for (const active of [false, true, true, false, true]) {
      const sent = page.waitForRequest(request => request.url().endsWith('/api/activity') && request.postDataJSON()?.active === active);
      await page.evaluate(active => {
        window.orbitWindowActive = active;
        window.dispatchEvent(new Event('orbit-activity'));
      }, active);
      const request = await sent;
      assert.match(request.postDataJSON().client, /^[a-f0-9]{32}$/);
      assert.equal((await request.response()).status(), 200);
    }
    await page.evaluate(() => { delete window.orbitWindowActive; });
    // Both Git previews use click-operated dialogs; polling must not replace history.
    let historyRequests = 0;
    page.on('request', request => { if (request.url().endsWith('/commits')) historyRequests++; });
    const historyButton = page.locator('.branch-history').first();
    await historyButton.hover();
    await page.waitForSelector('#git-mini-preview:not([hidden])');
    assert.equal(await page.locator('#git-mini-preview p').count(), 1);
    assert.equal(await page.locator('#git-mini-preview script').count(), 0);
    assert.match(await page.locator('#git-mini-preview small').innerText(), /ago/);
    await historyButton.click();
    assert(await page.locator('#git-mini-preview').isHidden());
    await page.waitForSelector('#git-dialog .git-history > div');
    assert.equal(await page.locator('#git-dialog .git-history > div').count(), 10);
    assert.equal(await page.locator('#git-dialog script').count(), 0);
    const stable = await page.evaluate(async () => {
      const dialog = document.getElementById('git-dialog');
      const html = dialog.innerHTML;
      for (let i = 0; i < 3; i++) (await import('/js/render.js')).render();
      return dialog.open && dialog.innerHTML === html;
    });
    assert(stable, 'History dialog must remain unchanged during polling redraws');
    assert.equal(historyRequests, 1);
    await page.keyboard.press('Escape');
    await historyButton.focus();
    await page.keyboard.press('Enter');
    await page.waitForSelector('#git-dialog[open] .git-history');
    assert.equal(historyRequests, 1, 'Repeated openings use cached history');
    const historyFrame = await page.locator('#git-dialog').boundingBox();
    await page.locator('[data-git-tab="files"]').click();
    assert.deepEqual(await page.locator('#git-dialog').boundingBox(), historyFrame, 'Switching Git tabs must keep the dialog frame unchanged');
    assert.equal(await page.locator('[data-git-tab="files"]').getAttribute('aria-selected'), 'true');
    assert(await page.locator('.git-status-summary').innerText());
    await page.keyboard.press('ArrowRight');
    await page.waitForSelector('#git-dialog .git-history');
    assert.equal(historyRequests, 1, 'Tabs share the history cache');

    for (const theme of ['light', 'dark']) {
      await page.setViewportSize({width:390,height:780});
      await page.evaluate(theme => { document.documentElement.dataset.theme = theme; document.documentElement.style.setProperty('--ui-zoom','1.5'); }, theme);
      const bounds = await page.locator('#git-dialog').boundingBox();
      assert(bounds.x >= 0 && bounds.x + bounds.width <= 391);
    }
    await page.locator('.close-git').click();
    await page.setViewportSize({width:1440,height:1100});
    await page.evaluate(() => { document.documentElement.dataset.theme='light'; document.documentElement.style.setProperty('--ui-zoom','1'); });
    // Service annotations persist on the backend; filters separate origin and scope.
    await page.locator('nav [data-view="services"]').click();
    const serviceRows = page.locator('[data-service-id]');
    await page.waitForSelector('[data-service-id]');
    // The view opens with personal services, including tasks from T3 Code.
    assert.equal(await page.locator('[data-service-filter="origin"]').inputValue(), 'own');
    assert.deepEqual(await serviceRows.locator('.service-name strong').allTextContents(), ['backup.sh', 'Monthly catalog check', 'Paused digest', 'Weekly report']);
    const serviceRow = name => serviceRows.filter({hasText: name});
    assert.doesNotMatch(await serviceRow('backup.sh').innerText(), /Copies the example project/, 'The row stays on one line');
    const tooltip = page.locator('#tooltip');
    await serviceRow('backup.sh').locator('.service-title').hover();
    assert.equal(await tooltip.innerText(), 'Copies the example project to a second disk');
    assert.equal(await serviceRow('backup.sh').locator('.service-title').getAttribute('aria-describedby'), 'tooltip');
    await page.mouse.move(0, 0);
    assert.equal(await tooltip.isVisible(), false);
    await page.locator('[data-service-sort="status"]').focus();
    for (let i = 0; i < 2; i++) await page.keyboard.press('Tab');
    assert.equal(await tooltip.isVisible(), true, 'Keyboard focus shows the description, too');
    await page.keyboard.press('Escape');
    assert.equal(await tooltip.isVisible(), false);
    assert.match(await serviceRow('backup.sh').locator('.service-schedule').innerText(), /^Every hour$/);
    assert.doesNotMatch(await serviceRow('backup.sh').innerText(), /LaunchAgent|Exit code|Current user|custom-backup/, 'Technical details belong in the dialog');
    assert.match(await serviceRow('Monthly catalog check').innerText(), /T3 Code[\s\S]*Active[\s\S]*Every 28 days\s*$/);
    assert.match(await serviceRow('Weekly report').locator('.service-schedule').innerText(), /^Sunday 18:00$/);
    assert.equal(await serviceRow('Weekly report').locator('.badge.red').innerText(), 'Last run failed');
    assert.match(await serviceRow('Paused digest').innerText(), /Paused[\s\S]*Last run failed[\s\S]*Mon, Wed 07:05/);
    assert(await serviceRows.evaluateAll(rows => new Set(rows.filter(row => !row.querySelector('small')).map(row => row.offsetHeight)).size === 1), 'Rows without a problem share one height');
    assert.equal(await page.locator('.services-panel [title]').count(), 0, 'Browser tooltips are not used here');
    // Tags give each row a readable, distinct color and work as a filter.
    assert.deepEqual(await serviceRow('backup.sh').locator('.service-tag').allTextContents(), ['Backup', 'Archive <b>']);
    assert.deepEqual(await serviceRow('Weekly report').locator('.service-tag').allTextContents(), ['T3 Code']);
    for (const theme of ['light', 'dark']) {
      const colors = await page.evaluate(theme => {
        document.documentElement.dataset.theme = theme;
        const context = Object.assign(document.createElement('canvas'), {width: 1, height: 1}).getContext('2d', {willReadFrequently: true});
        const luminance = color => {
          context.fillStyle = color;
          context.fillRect(0, 0, 1, 1);
          const [r, g, b] = [...context.getImageData(0, 0, 1, 1).data].map(v => v / 255 <= .04045 ? v / 255 / 12.92 : ((v / 255 + .055) / 1.055) ** 2.4);
          return .2126 * r + .7152 * g + .0722 * b;
        };
        const sample = document.querySelector('.service-tag').cloneNode(true);
        document.querySelector('.service-name').append(sample);
        const result = Array.from({length: 8}, (_, index) => {
          sample.dataset.tagColor = index + 1;
          const {color, backgroundColor} = getComputedStyle(sample);
          const [low, high] = [luminance(color), luminance(backgroundColor)].sort((a, b) => a - b);
          return {backgroundColor, contrast: (high + .05) / (low + .05)};
        });
        sample.remove();
        return result;
      }, theme);
      assert(colors.every(({contrast}) => contrast >= 4.5), `Tag text needs AA contrast in ${theme}: ${JSON.stringify(colors)}`);
      assert.equal(new Set(colors.map(({backgroundColor}) => backgroundColor)).size, 8);
    }
    await page.evaluate(() => { document.documentElement.dataset.theme = 'light'; });
    await serviceRow('backup.sh').locator('[data-service-tag="Archive <b>"]').click();
    assert.equal(await serviceRows.count(), 1);
    assert.equal(await page.locator('[data-service-filter="tag"]').inputValue(), 'Archive <b>');
    await page.locator('[data-service-tag="Archive <b>"]').click();
    assert.equal(await serviceRows.count(), 4);
    await page.locator('[data-service-filter="tag"]').selectOption('T3 Code');
    assert.equal(await serviceRows.count(), 3);
    await page.locator('#services-reset').click();
    assert.equal(await page.locator('[data-service-filter="tag"]').inputValue(), 'all');
    const order = () => serviceRows.locator('.service-name strong').allTextContents();
    const sortBy = async (key, direction) => {
      await page.locator(`[data-service-sort="${key}"]`).click();
      assert.equal(await page.locator('.services-panel th').filter({has: page.locator(`[data-service-sort="${key}"]`)}).getAttribute('aria-sort'), direction);
    };
    assert.equal(await page.locator('.services-panel th[aria-sort="ascending"] [data-service-sort]').getAttribute('data-service-sort'), 'tag');
    await sortBy('tag', 'descending');
    assert.deepEqual(await order(), ['Monthly catalog check', 'Paused digest', 'Weekly report', 'backup.sh']);
    await sortBy('status', 'ascending');
    assert.deepEqual(await order(), ['Weekly report', 'Monthly catalog check', 'backup.sh', 'Paused digest'], 'Failures lead the status order');
    await page.reload();
    await page.waitForSelector('[data-service-id]');
    assert.equal((await order())[0], 'Weekly report', 'The chosen order survives a reload');
    // A favorite stays on top of every order, separated by a line.
    await serviceRow('Paused digest').locator('[data-service-favorite]').click();
    await page.waitForSelector('tr.last-favorite');
    assert.deepEqual(await order(), ['Paused digest', 'Weekly report', 'Monthly catalog check', 'backup.sh']);
    await sortBy('project', 'ascending');
    assert.equal((await order())[1], 'backup.sh', 'Services with a project come before those without');
    await sortBy('name', 'ascending');
    await sortBy('name', 'descending');
    assert.deepEqual(await order(), ['Paused digest', 'Weekly report', 'Monthly catalog check', 'backup.sh']);
    await serviceRow('Paused digest').locator('[data-service-favorite]').click();
    await page.waitForSelector('tr.last-favorite', {state: 'detached'});
    await page.locator('#services-reset').click();
    assert.equal((await order())[0], 'Weekly report', 'Resetting filters keeps the order');
    await sortBy('tag', 'ascending');
    // Usual states are plain text; badges are left for what needs a look.
    assert.equal(await serviceRow('backup.sh').locator('.badge').count(), 0);
    assert.equal(await serviceRow('backup.sh').locator('.service-status').innerText(), 'Waiting');
    // Runs as belongs to the complete list and does nothing while hidden.
    assert.equal(await page.locator('[data-service-filter="scope"]').count(), 0);
    await page.locator('[data-service-filter="origin"]').selectOption('all');
    assert.equal((await order()).at(-1), 'nightly-cleanup', 'Services without a tag come last');
    await page.locator('[data-service-filter="scope"]').selectOption('system');
    assert.equal(await serviceRows.count(), 2);
    await page.locator('[data-service-filter="origin"]').selectOption('own');
    assert.equal(await serviceRows.count(), 4, 'A hidden filter must not apply');
    await page.locator('[data-service-filter="kind"]').selectOption('t3');
    assert.equal(await serviceRows.count(), 3);
    await serviceRow('Weekly report').locator('[data-service-edit]').click();
    assert.match(await page.locator('#service-facts').innerText(), /Next run\s+Jan 3, 2027[\s\S]*Last run\s+Dec 27, 2026[\s\S]*Example error[\s\S]*Scheduled task in T3 Code/);
    assert.equal(await page.locator('#service-control button').count(), 0, 'T3 Code tasks stay read-only');
    await page.locator('#service-cancel').click();
    await page.locator('#services-reset').click();
    await page.locator('[data-service-filter="origin"]').selectOption('all');
    assert.equal(await serviceRows.count(), 7);
    assert.match(await serviceRow('com.apple.fixture').locator('.service-title').getAttribute('data-tooltip'), /Part of macOS/);
    assert(await serviceRows.locator('td.service-status').evaluateAll(cells => cells.every(cell => [...cell.childNodes].every(node => node.nodeType !== Node.TEXT_NODE || node.textContent.trim() !== '0'))), 'A missing PID must not render a stray zero');
    assert(await serviceRows.evaluateAll(rows => rows.every(row => [...row.cells].every(cell => {
      const bounds = cell.getBoundingClientRect();
      return [...cell.children].every(child => child.getBoundingClientRect().right <= bounds.right + 1);
    }))), 'Service content must remain inside its own table cell');
    await page.locator('[data-service-filter="origin"]').selectOption('own');
    assert.equal(await serviceRows.count(), 4, 'My services must include automatically detected custom services');
    await page.locator('[data-service-filter="status"]').selectOption('running');
    assert.equal(await serviceRows.count(), 0);
    await page.locator('#services-show-own').click();
    assert.equal(await serviceRows.count(), 4);
    assert.equal(await page.locator('[data-service-filter="origin"]').inputValue(), 'own');
    assert.equal(await page.locator('[data-service-filter="status"]').inputValue(), 'all');
    const showAll = async () => {
      await page.locator('#services-reset').click();
      assert.equal(await page.locator('[data-service-filter="origin"]').inputValue(), 'own', 'Reset returns to personal services');
      await page.locator('[data-service-filter="origin"]').selectOption('all');
    };
    await showAll();
    // The project next to the name leads to that project.
    await serviceRow('backup.sh').locator('[data-service-project]').click();
    await page.waitForSelector('#search');
    assert.equal(await page.locator('#search').inputValue(), 'alpha-app');
    await page.goBack();
    await page.waitForSelector('[data-service-id]');
    assert.match(await serviceRow('broken-worker').locator('.service-status').innerText(), /Last run failed[\s\S]*Program missing[\s\S]*Exit code 7/);
    await page.locator('[data-service-filter="scope"]').selectOption('system');
    assert.equal(await serviceRows.count(), 2);
    await page.locator('[data-service-filter="origin"]').selectOption('apple');
    assert.equal(await serviceRows.count(), 1);
    await showAll();
    const backup = serviceRows.filter({hasText: 'backup.sh'});
    // Anywhere in the row opens the details; its other buttons keep their own action.
    await backup.locator('.service-schedule').click();
    const facts = await page.locator('#service-facts').innerText();
    for (const text of [/custom-backup/, /LaunchAgent/, /Exit code\s+0/, /VeryLongFrameworkName/, /~\/Work\/scripts\/backup\.sh/]) assert.match(facts, text);
    assert.doesNotMatch(facts, /launchctl bootout/, 'The button replaces the command');
    assert.match(await page.locator('#service-summary').innerText(), /Waiting[\s\S]*Backup[\s\S]*alpha-app[\s\S]*Long explanation with bin\/backup/);
    // Turning a service off asks first and keeps the dialog's height; typed text survives.
    const switchArea = page.locator('#service-control');
    const height = () => page.locator('#service-form').evaluate(form => form.offsetHeight);
    const before = await height();
    await page.locator('#service-description').fill('Unsaved text');
    await switchArea.getByRole('button', {name: 'Turn off'}).click();
    assert.match(await switchArea.innerText(), /Turn off\? It stays off after the next login/);
    assert.equal(await height(), before, 'The question must not move the dialog');
    await switchArea.getByRole('button', {name: 'Cancel'}).click();
    assert.match(await switchArea.innerText(), /This service is on/);
    await switchArea.getByRole('button', {name: 'Turn off'}).click();
    await switchArea.getByRole('button', {name: 'Turn off'}).click();
    await switchArea.getByRole('button', {name: 'Turn on'}).waitFor();
    assert.match(await page.locator('#service-summary').innerText(), /Disabled/);
    assert.equal(await switchArea.getByRole('button', {name: 'Run now'}).count(), 0);
    await switchArea.getByRole('button', {name: 'Turn on'}).click();
    await switchArea.getByRole('button', {name: 'Run now'}).click();
    await page.waitForFunction(() => /backup\.sh was started/.test(document.getElementById('toast').textContent));
    assert.equal(await page.locator('#service-description').inputValue(), 'Unsaved text');
    await page.locator('#service-description').fill('');
    assert.equal(await page.locator('#service-description').getAttribute('placeholder'), 'Copies the example project to a second disk');
    assert(await page.locator('#service-form label').evaluateAll(labels => labels.every(label => parseFloat(getComputedStyle(label).marginTop) <= 4)), 'Service labels must not add large margins');
    await page.screenshot({path: shot('service-details-compact')});
    assert.equal(await page.locator('#service-own').isChecked(), true);
    await page.locator('#service-own').uncheck();
    await page.locator('#service-save').click();
    await page.waitForFunction(() => !document.getElementById('service-dialog').open);
    await page.locator('[data-service-filter="origin"]').selectOption('own');
    assert.equal(await serviceRow('backup.sh').count(), 0, 'Manual exclusion must override automatic ownership');
    // Without any personal service the empty list leads to the complete one.
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      window.serviceItems = store.data.services.items;
      store.data.services.items = window.serviceItems.filter(row => row.kind !== 't3');
      (await import('/js/render.js')).render();
    });
    await page.locator('#services-show-all').click();
    assert.equal(await serviceRows.count(), 4);
    await page.evaluate(async () => {
      (await import('/js/store.js')).store.data.services.items = window.serviceItems;
      (await import('/js/render.js')).render();
    });
    await backup.locator('[data-service-edit]').click();
    assert.equal(await backup.locator('.service-name strong').innerText(), 'backup.sh');
    await page.locator('#service-description').fill('My backup <script>literal</script>');
    await page.locator('#service-own').check();
    await page.locator('#service-favorite').check();
    await page.locator('#service-save').click();
    await page.waitForFunction(() => !document.getElementById('service-dialog').open);
    await page.reload();
    await page.waitForSelector('[data-service-id]');
    assert.equal(await backup.locator('.service-title').getAttribute('data-tooltip'), 'My backup <script>literal</script>', 'A personal description replaces the one from the file');
    assert.equal(await page.locator('[data-service-filter="origin"]').inputValue(), 'all', 'A chosen filter survives a reload');
    // The former default was stored without being chosen and must not hide the new one.
    for (const [stored, expected] of [['all', 'own'], ['apple', 'apple']]) {
      await page.evaluate(origin => {
        const key = 'orbit-list-preferences-v1';
        const {servicesDefault, ...saved} = JSON.parse(localStorage.getItem(key));
        localStorage.setItem(key, JSON.stringify({...saved, services: {...saved.services, origin}}));
      }, stored);
      await page.reload();
      await page.waitForSelector('[data-service-id]');
      assert.equal(await page.locator('[data-service-filter="origin"]').inputValue(), expected);
    }
    assert.equal(await backup.locator('script').count(), 0);
    await page.locator('[data-service-filter="origin"]').selectOption('own');
    assert.equal(await serviceRows.count(), 4);
    await page.reload();
    await page.waitForSelector('[data-service-id]');
    assert.equal(await serviceRows.count(), 4);
    assert.equal(await page.locator('[data-service-filter="origin"]').inputValue(), 'own');
    await page.locator('#services-reset').click();
    for (const language of ['en', 'de']) {
      for (const theme of ['light', 'dark']) {
        await page.evaluate(async ({language, theme}) => {
          Object.assign((await import('/js/store.js')).store.data.config, {language, theme});
          (await import('/js/render.js')).render();
        }, {language, theme});
        assert.match(await backup.innerText(), language === 'en' ? /Waiting/ : /Wartet/);
        assert.match(await serviceRow('Weekly report').locator('.service-schedule').innerText(), language === 'en' ? /Sunday 18:00/ : /Sonntag 18:00/);
        assert(await serviceRows.evaluateAll(rows => rows.every(row => [...row.cells].every(cell => cell.scrollWidth <= cell.clientWidth + 1))), 'Service cells must not overflow at desktop width');
        await page.screenshot({path: shot('services-desktop-' + language + '-' + theme), fullPage: true});
        await page.setViewportSize({width: 390, height: 844});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
        assert(await page.locator('.services-panel .table-wrap').evaluate(node => node.scrollWidth <= node.clientWidth + 1), 'Narrow service rows must stack instead of scrolling sideways');
        await page.screenshot({path: shot('services-' + language + '-' + theme), fullPage: true});
        await page.setViewportSize({width: 1440, height: 1100});
      }
    }
    await page.locator('nav [data-view="overview"]').click();
    assert.match(await page.locator('.service-summary').innerText(), /My backup/);
    const cardFonts = await page.evaluate(() => {
      const font = selector => getComputedStyle(document.querySelector(selector)).fontSize;
      return {favoriteTitle: font('.favorite-services h2'), attentionTitle: font('.overview-attention h2'),
        favoriteText: font('.service-summary strong'), attentionText: font('.overview-attention .attention-row strong'),
        favoriteStatus: font('.service-summary p'), attentionDescription: font('.overview-attention .attention-row p')};
    });
    assert.equal(cardFonts.favoriteTitle, cardFonts.attentionTitle);
    assert.equal(cardFonts.favoriteText, cardFonts.attentionText);
    assert.equal(cardFonts.favoriteStatus, cardFonts.attentionDescription);
    await page.locator('.overview-rail').screenshot({path: '/private/tmp/orbit-style-audit.png'});
    assert.notEqual(await page.locator('nav [data-view="services"] svg').innerHTML(), await page.locator('.overview-attention h2 svg').innerHTML());

    await page.evaluate(async () => {
      Object.assign((await import('/js/store.js')).store.data.config, {language: 'en', theme: 'light'});
      (await import('/js/render.js')).render();
    });
    // Remote states stay distinguishable in both languages and appearances.
    for (const language of ['en', 'de']) {
      for (const theme of ['light', 'dark']) {
        await page.evaluate(async ({language, theme}) => {
          Object.assign((await import('/js/store.js')).store.data.config, {language, theme});
          (await import('/js/render.js')).render();
        }, {language, theme});
        const row = name => page.locator('#project-table tbody tr').filter({hasText: name});
        assert.equal(await row('shop').locator('.remote-state').innerText(), language === 'en' ? 'No remote' : 'Kein Remote');
        assert.equal(await row('intranet').locator('.remote-state').innerText(), language === 'en' ? 'No tracking branch' : 'Kein Tracking-Branch');
        assert.equal(await row('alpha-app').locator('.remote-state').innerText(), language === 'en' ? 'In sync' : 'Synchron');
        assert.equal(await row('portal').locator('.remote-state').innerText(), language === 'en' ? 'Comparison unavailable' : 'Vergleich nicht verfügbar');
        assert.match(await row('beta-site').locator('.branch').innerText(), /↑2.*↓1/);
        assert.equal(await row('beta-site').locator('.remote-state').count(), 0);
        assert(await page.locator('.remote-state').evaluateAll(items => items.every(el => {
          const branch = el.closest('.branch');
          if (!branch) return false;
          const status = el.getBoundingClientRect();
          const line = branch.getBoundingClientRect();
          return status.top >= line.top && status.bottom <= line.bottom + 1;
        })), 'Remote status must share the branch line');
        assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
        await page.screenshot({path:shot(`remote-${language}-${theme}`),fullPage:true});
      }
    }
    await page.evaluate(async () => {
      Object.assign((await import('/js/store.js')).store.data.config, {language: 'en', theme: 'system'});
      (await import('/js/render.js')).render();
    });
    await page.locator('#search').focus();
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      store.view = 'projects';
      store.data.projects = Array.from({length:80},(_,i)=>({...store.data.projects[0],id:'scroll-'+i,name:'Scroll project '+i}));
      (await import('/js/render.js')).render();
      window.scrollTo(0,800);
    });
    const beforeRefresh = await page.evaluate(()=>window.scrollY);
    assert(beforeRefresh > 400,'Test page must be scrolled');
    await page.evaluate(async () => (await import('/js/render.js')).render());
    assert.equal(await page.evaluate(()=>window.scrollY),beforeRefresh,'Refreshing while search retains focus must preserve scroll');
    await page.reload();
    await page.waitForSelector('#project-table tbody tr');
    await page.setViewportSize({width:2200,height:1100});
    const controls = await page.locator('#search, #status-filters, #group').evaluateAll(items => items.map(el=>{const box=el.getBoundingClientRect();return box.top+box.height/2}));
    assert(Math.max(...controls)-Math.min(...controls)<2,'Search, filters and group must share a row when space is available');
    assert.match(await page.locator('.modified-cell').first().innerText(), /ago$/);
    assert.match(await page.locator('.modified-cell').first().getAttribute('title'), /\d{1,2}:\d{2}:\d{2}/);
    const relative = await page.evaluate(async () => {
      const {relativeTime} = await import('/js/format.js');
      const now = 1800000000000;
      const {setLanguage} = await import('/js/i18n.js');
      const english = [7200, 259200].map(age => relativeTime(now / 1000 - age, now));
      setLanguage('de');
      const german = [7200, 259200].map(age => relativeTime(now / 1000 - age, now));
      setLanguage('en');
      return [...english, ...german];
    });
    assert.deepEqual(relative, ['2 hours ago', '3 days ago', 'vor 2 Stunden', 'vor 3 Tagen']);
    await page.setViewportSize({width:1440,height:1100});
    const headings = await page.locator('#project-table thead th').allTextContents();
    assert(headings.indexOf('Last changed↓') > headings.findIndex(text=>text.startsWith('Git status')));
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      store.data.config.ddev_enabled = false;
      store.data.config.show_next_step = false;
      (await import('/js/render.js')).render();
    });
    assert.equal(await page.locator('[data-sort="ddev"], [data-sort="next_step"]').count(),0);
    assert.equal(await page.locator('.next-cell, .ddev-cell').count(),0);
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      store.data.config.ddev_enabled = true;
      store.data.config.show_next_step = true;
      (await import('/js/render.js')).render();
    });

    assert.equal(new URL(page.url()).hash, '#overview');
    assert.equal(await page.locator('#title').innerText(), 'Overview');
    assert.equal(await page.locator('.page-heading').isVisible(), false);
    assert.match(await page.locator('.server-metric').innerText(), /Moon.*54.4.*GiB free/s);
    assert.match(await page.locator('.overview-server').innerText(), /Free space.*54.4 GiB/s);
    assert(!(await page.locator('.overview-server').innerText()).includes('Last completion'));
    await page.locator('.server-services summary').first().click();
    await page.waitForSelector('.server-services[open]');
    await page.evaluate(async () => (await import('/js/render.js')).render());
    assert(await page.locator('.server-services').first().evaluate(el=>el.open), 'Expanded services survive refresh');
    await page.locator('.server-services summary').first().click();

    await page.setViewportSize({width:1180,height:760});
    const position = await page.evaluate(() => ({
      projects: document.querySelector('.overview-workspace>.project-section').getBoundingClientRect(),
      rail: document.querySelector('.overview-rail').getBoundingClientRect(),
      strip: document.querySelector('.overview-status').getBoundingClientRect(),
      first: document.querySelector('#project-table tbody tr').getBoundingClientRect().top,
    })).catch(() => null);
    assert(position);
    assert(position.first < 600, 'Projects start within the laptop viewport');
    assert.equal(await page.locator('.overview-status .metric').evaluateAll(items => new Set(items.map(el=>Math.round(el.getBoundingClientRect().top))).size),1);
    assert(await page.locator('.overview-rail').evaluate(el => el.getBoundingClientRect().left > document.querySelector('.overview-workspace>.project-section').getBoundingClientRect().left));
    await page.screenshot({path:shot('overview-laptop'),fullPage:true});
    await page.setViewportSize({width:3840,height:1600});
    assert(await page.locator('main').evaluate(el=>el.getBoundingClientRect().right>innerWidth-100));
    await page.screenshot({path:shot('overview-large'),fullPage:true});
    await page.setViewportSize({width:1440,height:1100});
    await page.screenshot({ path: shot('overview'), fullPage: true });

    // Sorting uses only the column headers.
    // Views switch through the address, so wait for the overview tiles to leave.
    await page.locator('nav a[data-view="projects"]').click();
    await page.waitForSelector('.metrics', { state: 'detached' });
    assert.equal(await page.locator('[data-sort="activity"]').locator('..').getAttribute('aria-sort'), 'descending');
    await page.evaluate(async () => {
      const node = document.querySelector('.project-path');
      node.dataset.displayPath = '~/Work/' + 'nested-directory/'.repeat(30) + 'project-name';
      node.title = node.dataset.displayPath;
      (await import('/js/paths.js')).fitProjectPaths();
    });
    const pathLabel = page.locator('.project-path').first();
    assert.match(await pathLabel.innerText(), /^~\/Work\/.*….*project-name$/);
    assert((await pathLabel.getAttribute('title')).length>400);
    assert(await pathLabel.evaluate(node=>node.scrollWidth<=node.clientWidth+1));

    for (const name of ['old-site', 'legacy-api', 'gamma-tool']) assert(!(await names()).includes(name));
    await page.locator('[data-sort="name"]').click();
    assert.equal(await page.locator('[data-sort="name"]').locator('..').getAttribute('aria-sort'), 'ascending');
    let shown = await names();
    assert.deepEqual(shown, [...shown].sort((a, b) => a.localeCompare(b, 'en-US')));
    await page.locator('[data-sort="name"]').click();
    shown = await names();
    assert.deepEqual(shown, [...shown].sort((a, b) => b.localeCompare(a, 'en-US')));
    for (const key of ['size', 'git', 'ddev', 'activity', 'next_step']) {
      await page.locator(`[data-sort="${key}"]`).click();
      assert.notEqual(await page.locator(`[data-sort="${key}"]`).locator('..').getAttribute('aria-sort'), 'none');
    }

    await page.locator('.git-preview').first().hover();
    await page.waitForSelector('#git-mini-preview li');
    assert((await page.locator('#git-mini-preview li').count()) <= 3);
    assert.equal(await page.locator('#git-mini-preview strong').innerText(), 'Changed files');
    assert(await page.locator('#git-mini-preview code').evaluateAll(items => items.every(item => {
      const style = getComputedStyle(item);
      return style.whiteSpace === 'nowrap' && style.fontFamily === getComputedStyle(item.closest('.git-mini-preview')).fontFamily;
    })), 'File mini previews must use the shared font without wrapping');

    assert.equal(await page.locator('.git-preview').first().getAttribute('title'), '');
    await page.locator('.git-preview').first().click();
    await page.waitForSelector('#git-dialog[open]');
    assert((await page.locator('#git-dialog .git-files code').count()) <= 12);
    await page.keyboard.press('Escape');

    // Actions send the key from the address.
    let terminalKey;
    await page.route('**/api/projects/*/terminal', async (route) => {
      terminalKey = route.request().headers()['x-orbit-key'];
      await route.fulfill({ json: { ok: true } });
    });
    await page.locator('.open-terminal').first().click();
    await page.waitForTimeout(200);
    assert.equal(terminalKey, ready.key);
    await page.unroute('**/api/projects/*/terminal');

    // The archive switch shows manually archived projects and the archive category.
    assert.equal(await page.locator('[data-category="Archive"]').count(), 0);
    await page.locator('#show-archived').check();
    for (const name of ['old-site', 'legacy-api', 'gamma-tool']) assert((await names()).includes(name));
    await page.locator('#search').fill('beta');
    assert.equal(await page.locator('#project-table tbody tr').count(), 1);
    assert.match(await page.locator('#project-table').innerText(), /beta-site/);
    await page.locator('#search').fill('no-project-has-this-name');
    assert.match(await page.locator('#project-table').innerText(), /No projects/);
    await page.locator('#search').fill('');

    await page.locator('[data-category="Clients"]').click();
    assert.equal(await page.locator('[data-category="Clients"]').getAttribute('aria-pressed'), 'true');
    assert((await paths()).every((value) => value.includes('/Work/Clients/')));
    await page.locator('#group').selectOption('Acme');
    assert.deepEqual((await names()).sort(), ['portal', 'shop']);
    await page.locator('[data-category="Own projects"]').click();
    assert.equal(await page.locator('#group').inputValue(), 'all');
    assert((await paths()).every((value) => value.includes('/Work/Projects/')));
    await page.locator('[data-category="Archive"]').click();
    assert((await paths()).every((value) => value.includes('/Work/Archive/')));
    // Hiding the archive again leaves the archive category.
    await page.locator('#show-archived').uncheck();
    assert.equal(await page.locator('[data-category="Archive"]').count(), 0);
    assert.equal(await page.locator('[data-category="all"]').getAttribute('aria-pressed'), 'true');
    await page.locator('[data-category="Own projects"]').focus();
    await page.keyboard.press('Space');
    assert.equal(await page.locator('[data-category="Own projects"]').getAttribute('aria-pressed'), 'true');
    await page.locator('[data-category="all"]').click();

    // State filters toggle on a second click; the result bar offers a reset.
    const changes = page.locator('#status-filters [data-filter="changes"]');
    await changes.click();
    assert.equal(await changes.getAttribute('aria-pressed'), 'true');
    assert.deepEqual((await names()).sort(), ['alpha-app', 'shop']);
    assert.match(await page.locator('#result-bar').innerText(), /2 of \d+ projects/);
    await changes.click();
    assert.equal(await changes.getAttribute('aria-pressed'), 'false');
    await page.locator('#search').fill('beta');
    await page.locator('.reset-filters').click();
    assert.equal(await page.locator('#search').inputValue(), '');
    assert.equal(await page.locator('#result-bar').innerText(), '');

    // Overview choices survive attention shortcuts, navigation, and a reload.
    await page.locator('nav [data-view="overview"]').click();
    await page.waitForFunction(() => document.body.dataset.view === 'overview');
    await page.locator('#status-filters [data-filter="unpushed"]').click();
    const overviewSort = await page.evaluate(async () => (await import('/js/store.js')).store.sort);
    await page.locator('.metric-filter[data-filter="changes"]').first().click();
    await page.waitForFunction(() => document.body.dataset.view === 'projects');
    assert.equal(await changes.getAttribute('aria-pressed'), 'true');
    await page.locator('a[href="#overview"]').first().click();
    await page.waitForFunction(() => document.body.dataset.view === 'overview');
    assert.equal(await page.locator('#status-filters [data-filter="unpushed"]').getAttribute('aria-pressed'), 'true');
    assert.equal(await changes.getAttribute('aria-pressed'), 'false');
    await page.reload();
    await page.waitForSelector('#status-filters');
    assert.equal(await page.locator('#status-filters [data-filter="unpushed"]').getAttribute('aria-pressed'), 'true');
    assert.deepEqual(await page.evaluate(async () => (await import('/js/store.js')).store.sort), overviewSort);
    await page.locator('a[href="#projects"]').first().click();
    await page.waitForFunction(() => document.body.dataset.view === 'projects');
    assert.equal(await changes.getAttribute('aria-pressed'), 'true');
    await page.locator('.reset-filters').click();
    await page.locator('a[href="#overview"]').first().click();
    await page.waitForFunction(() => document.body.dataset.view === 'overview');
    await page.locator('.reset-filters').click();
    await page.locator('nav [data-view="projects"]').click();
    await page.waitForFunction(() => document.body.dataset.view === 'projects');

    await page.locator('.name-button').first().click();
    await page.waitForSelector('#project-dialog[open]');
    await page.locator('.close-dialog').first().click();
    assert.equal(await page.locator('#project-dialog[open]').count(), 0);
    let saved;
    await page.route('**/api/projects/*', async (route) => {
      saved = route.request().postDataJSON();
      await route.fulfill({ json: { ok: true } });
    });
    await page.locator('.name-button').first().click();
    await page.locator('#next-step').fill('Browser test: next step');
    await page.locator('#project-state').selectOption('archived');
    await page.locator('#project-priority').selectOption('high');
    await page.locator('#save-note').click();
    await page.waitForSelector('#project-dialog[open]', { state: 'detached' });
    assert.deepEqual(saved, { next_step: 'Browser test: next step', state: 'archived', priority: 'high' });
    await page.unroute('**/api/projects/*');

    // Without the key the dashboard can view but not change anything.
    const viewer = await browser.newPage();
    await viewer.goto(ready.url + '/#projects');
    await viewer.waitForSelector('#project-table tbody tr');
    await viewer.locator('#refresh').click();
    await viewer.waitForSelector('#toast:not([hidden])');
    assert.match(await viewer.locator('#toast').innerText(), /can only view Orbit/);
    await viewer.close();

    await page.locator('#settings').click();
    await page.waitForSelector('#settings-dialog[open]');
    await page.locator('.close-settings').first().click();

    await page.locator('nav a[data-view="docker"]').click();
    await page.waitForSelector('.docker-panel');
    assert.match(await page.locator('#content').innerText(), /Volumes \/ databases/);
    assert.match(await page.locator('#content').innerText(), /Colima on Mac/);
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      store.data.ddev.projects.push({name:'analytics',path:'/Users/developer/Work/analytics',status:'stopped'});
      (await import('/js/render.js')).render();
    });
    await page.locator('[data-list-state="ddev"]').selectOption('running');
    assert.equal(await page.locator('#ddev-list tbody tr').count(), 1);
    await page.locator('[data-list-state="ddev"]').selectOption('all');
    await page.locator('[data-list-sort="ddev"][data-key="name"]').click();
    assert.deepEqual(await page.locator('#ddev-list tbody td:first-child').allTextContents(), ['portal','analytics']);
    await page.locator('#ddev-search').fill('analytics');
    assert.equal(await page.locator('#ddev-list tbody tr').count(),1);
    await page.locator('#ddev-search').fill('');
    assert.equal(await page.locator('#container-list tbody tr').count(),3);
    await page.locator('[data-list-scope="containers"]').selectOption('outside');
    assert.equal(await page.locator('#container-list tbody tr').count(),2);
    await page.locator('[data-list-state="containers"]').selectOption('running');
    assert.equal(await page.locator('#container-list tbody td:first-child').innerText(),'app-database');
    await page.evaluate(async () => (await import('/js/render.js')).render());
    assert.equal(await page.locator('[data-list-scope="containers"]').inputValue(),'outside');
    await page.locator('[data-list-state="containers"]').selectOption('all');
    await page.locator('[data-list-scope="containers"]').selectOption('all');
    // Reload restores each list independently, while searches remain session-only.
    await page.locator('[data-list-state="ddev"]').selectOption('running');
    await page.locator('[data-list-scope="containers"]').selectOption('outside');
    await page.locator('#ddev-search').fill('portal');
    const savedLists = await page.evaluate(() => JSON.parse(localStorage.getItem('orbit-list-preferences-v1')));
    assert.equal(savedLists.ddev.status, 'running');
    assert.equal(savedLists.containers.scope, 'outside');
    assert(!JSON.stringify(savedLists).includes('query'), 'Search fields must never be saved');
    await page.reload();
    await page.waitForSelector('#ddev-list');
    assert.equal(await page.locator('[data-list-state="ddev"]').inputValue(), 'running');
    assert.equal(await page.locator('#ddev-search').inputValue(), '');
    assert.equal(await page.locator('[data-list-scope="containers"]').inputValue(), 'outside');
    await page.locator('[data-list-reset="ddev"]').click();
    assert.equal(await page.locator('[data-list-state="ddev"]').inputValue(), 'all');
    assert.equal(await page.locator('[data-list-sort="ddev"][data-key="name"]').locator('..').getAttribute('aria-sort'), 'descending');
    await page.locator('[data-list-reset="containers"]').click();
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      const preferences = await import('/js/list-preferences.js');
      store.filters.category = 'Example category';
      store.filters.query = 'Private search';
      store.sort = {key: 'name', direction: 'asc'};
      preferences.saveListPreferences();
    });
    await page.reload();
    await page.waitForSelector('#ddev-list');
    assert.deepEqual(await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      return [store.filters.category, store.filters.query, store.sort];
    }), ['Example category', '', {key: 'name', direction: 'asc'}]);
    await page.evaluate(async () => {
      const {syncListPreferences} = await import('/js/list-preferences.js');
      syncListPreferences({remember_list_preferences: false});
    });
    assert.equal(await page.evaluate(() => localStorage.getItem('orbit-list-preferences-v1')), null);
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      store.filters.category = 'all';
      (await import('/js/list-preferences.js')).syncListPreferences({});
    });
    await page.screenshot({ path: shot('docker'), fullPage: true });
    // Simulate a stopped runtime.
    const snapshot = await (await page.request.get(ready.url + '/api/state')).json();
    await page.route('**/api/state', (route) => route.fulfill({ json: { ...snapshot,
      docker: { status: 'unreachable', colima_status: 'stopped', checked_at: new Date().toISOString(), usage: [], errors: [] },
      ddev: { checked_at: null, error: 'DDEV unavailable.', projects: [], running: null },
    } }));
    await page.reload();
    await page.waitForSelector('.docker-panel');
    assert.match(await page.locator('#content').innerText(), /Stopped/);
    assert.match(await page.locator('#content').innerText(), /DDEV unavailable/);
    assert(!(await page.locator('#content').innerText()).includes('0 DDEV running'));
    await page.unroute('**/api/state');
    await page.reload();
    await page.waitForSelector('.docker-panel');

    await page.locator('nav a[data-view="moon"]').click();
    await page.waitForSelector('.moon-grid');
    await page.evaluate(async () => {
      const {store}=await import('/js/store.js');
      store.data.servers[0].website_links={'a-very-long-domain.example.com':'https://a-very-long-domain.example.com/dashboard?a=b'};
      (await import('/js/render.js')).render();
    });
    assert.equal(await page.locator('a:has-text("a-very-long-domain.example.com")').getAttribute('href'),'https://a-very-long-domain.example.com/dashboard?a=b');
    await page.setViewportSize({width:2200,height:1400});
    await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      const state = structuredClone(store.data);
      state.servers[0].status.sections.DIENSTE = Array.from({length:30},(_,i)=>({label:'Service '+i,value:'aktiv'}));
      state.servers[0].status.sections.SYSTEM = [
        {label:'Hostname',value:'fixture'},
        {label:'IP addresses',value:'192.0.2.10 10.0.0.1 2001:db8:1234:5678:9abc:def0:1234:5678'},
        {label:'Uptime',value:'555975 seconds'},
        {label:'RAM',value:'1.0 / 4.0 GiB used'},
      ];
      state.servers[0].status.memory = {used:1073741824,total:4294967296};
      state.servers[0].status.sections.SPEICHER = [{label:'Home-Dateisystem',value:'20 / 80 GiB used (25 %)'},{label:'Freier Platz',value:'60 GiB'}];
      state.servers[0].status.sections.PORTS = [{label:'HTTPS · TCP 443',value:'reachable'}];
      state.servers[0].status.sections['GASAMBA REVIEW-SMB'] = [{label:'Port 44545',value:'lokal erreichbar'}];
      store.data = state;
      (await import('/js/render.js')).render();
    });
    const cards = await page.locator('.moon-grid > .panel').evaluateAll(items => items.map(el=>({title:el.querySelector('h2').textContent,top:el.getBoundingClientRect().top,height:el.getBoundingClientRect().height,bottom:el.getBoundingClientRect().bottom})));
    assert.equal(cards[0].title,'System','System facts must lead the server view');
    assert.deepEqual(await page.locator('.server-address').allTextContents(),['192.0.2.10','10.0.0.1','2001:db8:1234:5678:9abc:def0:1234:5678']);
    assert.match(await page.locator('.server-facts > .panel').first().innerText(), /6 d 10 h 26 min/);
    assert.equal(await page.locator('.server-ram-chart [role="meter"]').getAttribute('aria-valuenow'),'25');
    await page.evaluate(()=>window.scrollTo(0,700));
    const serverScroll = await page.evaluate(()=>window.scrollY);
    await page.evaluate(async () => (await import('/js/render.js')).render());
    assert.equal(await page.evaluate(()=>window.scrollY),serverScroll,'Server refresh must preserve scrolling without a search field');
    await page.evaluate(()=>window.scrollTo(0,0));
    const storage = cards.find(card=>card.title==='Storage');
    const services = cards.find(card=>card.title==='Services');
    for (const title of ['Services','Websites','Ports']) assert(cards.find(card=>card.title===title).top>storage.bottom,title+' must grow below storage');
    assert.equal(await page.locator('.server-disk-chart').count(),1);
    assert(storage.height<services.height/2,'Storage must not stretch to the height of services');
    assert.match(await page.locator('#content').innerText(), /HTTPS · TCP 443/);
    assert.match(await page.locator('#content').innerText(), /Review-SMB · Port 44545/);
    await page.setViewportSize({width:1440,height:1100});
    await page.screenshot({ path: shot('moon'), fullPage: true });
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth > innerWidth),false,'System addresses and meters must fit a narrow viewport');
    await page.setViewportSize({width:1440,height:1100});
    // Multiple servers use an aggregate status and select one set of details.
    const multi = structuredClone(snapshot);
    multi.servers = [
      {label:'Moon', host:'example', command:'moon-status', status:{...snapshot.moon, warnings:[]}},
      {label:'Build <server>', host:'build', command:'moon-status', status:{...snapshot.moon, warnings:['Backup needs review']}},
      {label:'Offline', host:'offline', command:'moon-status', status:null},
    ];
    await page.route('**/api/state', route => route.fulfill({json:multi}));
    await page.reload();
    await page.waitForSelector('.server-choice');
    assert.equal(await page.locator('.server-choice').count(),3);
    await page.locator('.server-choice').nth(1).click();
    await page.waitForFunction(() => document.querySelector('.server-section-title')?.textContent === 'Build <server>');
    assert.equal(await page.locator('.server-section-title').count(),1);
    await page.reload();
    await page.waitForFunction(() => document.querySelector('.server-section-title')?.textContent === 'Build <server>');
    await page.locator('nav [data-view="overview"]').click();
    await page.waitForSelector('.server-metric');
    assert.match(await page.locator('.server-metric').innerText(), /3.*enabled/s);
    assert.match(await page.locator('.server-metric').innerText(), /1 healthy.*2 need attention/s);
    assert.equal(await page.locator('.overview-server').count(),3);
    // Visibility hides cards, not connections or attention notices.
    const selected = structuredClone(multi);
    selected.servers[0].show_in_overview = false;
    selected.servers[2].show_in_overview = false;
    await page.evaluate(async snapshot => {
      (await import('/js/store.js')).store.data = snapshot;
      (await import('/js/render.js')).render();
    }, selected);
    assert.equal(await page.locator('.overview-server').count(),1);
    assert.match(await page.locator('.server-metric').innerText(), /Build <server>.*54.4/s);
    assert.match(await page.locator('.overview-attention').innerText(), /Build <server>/);
    selected.servers[1].show_in_overview = false;
    await page.evaluate(async snapshot => {
      (await import('/js/store.js')).store.data = snapshot;
      (await import('/js/render.js')).render();
    }, selected);
    assert.equal(await page.locator('.server-metric').count(),0);
    assert.equal(await page.locator('.overview-server').count(),0);
    await page.evaluate(async snapshot => {
      (await import('/js/store.js')).store.data = snapshot;
      (await import('/js/render.js')).render();
    }, multi);
    await page.locator('.overview-server').nth(1).locator('a').click();
    await page.waitForFunction(() => document.querySelector('.server-section-title')?.textContent === 'Build <server>');
    await page.screenshot({path:shot('servers-multiple'),fullPage:true});
    await page.locator('#sidebar-toggle').click();
    assert.equal(await page.locator('body').getAttribute('data-sidebar'),'collapsed');
    await page.reload();
    await page.waitForSelector('.server-choice');
    assert.equal(await page.locator('body').getAttribute('data-sidebar'),'collapsed');
    await page.locator('#sidebar-toggle').click();
    // Every view remains inside a narrow window with the compact shared header.
    for (const view of ['overview','projects','docker','moon','storage','services']) {
      await page.setViewportSize({width:390,height:844});
      await page.locator(`nav [data-view="${view}"]`).click();
      assert(await page.locator('.section-heading h2').evaluateAll(headings => headings.every(heading => {
        const root = getComputedStyle(document.documentElement);
        const expected = parseFloat(root.fontSize) * parseFloat(root.getPropertyValue('--font-card-title'));
        return Math.abs(parseFloat(getComputedStyle(heading).fontSize) - expected) < .1;
      })), 'Card headings must use the same typography role in ' + view);

      await page.waitForFunction(view => document.body.dataset.view === view,view);
      assert.equal(await page.locator('.page-heading').isVisible(),false);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false,view);
      await page.screenshot({path:shot(view+'-mobile'),fullPage:true});
    }
    await page.setViewportSize({width:1440,height:1100});
    await page.unroute('**/api/state');
    await page.reload();
    await page.waitForSelector('#content .panel');
    await page.locator('nav a[data-view="storage"]').click();
    await page.waitForSelector('.size-bars');
    assert.equal(await page.locator('#content .moon-grid, #content .server-workspace').count(),0);
    assert(!(await page.locator('#content').innerText()).includes('Moon'));
    await page.screenshot({ path: shot('storage'), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('nav a[data-view="overview"]').click();
    await page.screenshot({ path: shot('mobile'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    // Older installs migrate shared selections into independent view objects.
    await page.evaluate(() => localStorage.setItem('orbit-list-preferences-v1', JSON.stringify({
      filters: {status: 'changes', category: 'all', group: 'all', showArchived: false},
      sort: {key: 'name', direction: 'asc'},
    })));
    await page.reload();
    await page.waitForSelector('#status-filters');
    assert.deepEqual(await page.evaluate(async () => {
      const {store} = await import('/js/store.js');
      const {overview, projects} = store.projectLists;
      const restored = [overview.filters.status, projects.filters.status, {...overview.sort}, {...projects.sort}];
      projects.filters.status = 'running';
      projects.sort.direction = 'desc';
      return [restored, overview.filters.status, overview.sort.direction];
    }), [['changes', 'changes', {key: 'name', direction: 'asc'}, {key: 'name', direction: 'asc'}], 'changes', 'asc']);
    assert.deepEqual(errors.filter((message) => !message.includes('403')), []);
    console.log('Dashboard checks passed: sorting, filters, archive, action key, dialogs, Docker, server, storage, narrow layout.');
  } catch (error) {
    if (page && !page.isClosed()) {
      console.error('Dashboard failure diagnostics:', JSON.stringify({
        errors,
        state: await page.evaluate(() => ({
          route: location.hash.startsWith('#key=') ? '#key=[redacted]' : location.hash,
          view: document.body.dataset.view,
          connectionLost: document.getElementById('notices-toggle').dataset.level === 'error',
          content: document.getElementById('content').innerText.slice(0, 1200),
        })),
      }));
      await page.screenshot({path: shot('browser-failure'), fullPage: true});
    }
    throw error;
  } finally {
    await browser?.close();
    fixture.kill();
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
