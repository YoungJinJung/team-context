const test = require('node:test');
const assert = require('node:assert/strict');
const { load, settle, deferred } = require('./harness');

const TEAMS = [{ id: 'team-1', name: 'Engineering' }, { id: 'team-2', name: 'Design' }];
const ITEMS = [
  { identifier: 'ENG-1', title: 'Good', url: 'https://linear.app/acme/issue/ENG-1/good' },
  { identifier: 'ENG-2', title: 'Plain http', url: 'http://linear.app/acme/issue/ENG-2' },
  { identifier: 'ENG-3', title: 'Lookalike', url: 'https://linear.app.evil.example/x' },
  { identifier: 'ENG-4', title: 'Subdomain', url: 'https://api.linear.app/x' },
  { identifier: 'ENG-5', title: 'Broken', url: 'not a url' },
  { identifier: 'ENG-6', title: 'Script', url: 'javascript:alert(1)' },
  { identifier: 'ENG-7', title: '<b>Second</b>', url: 'https://linear.app/acme/issue/ENG-7' },
];
const RENDERED = [['ENG-1 · Good', ITEMS[0].url, 'noopener noreferrer'], ['ENG-7 · <b>Second</b>', ITEMS[6].url, 'noopener noreferrer']];
const SEARCH = (query) => `/api/linear/private/search?team=team-1&q=${query}`;
const ISSUES = '/api/linear/issues?team=team-1';

function backend(overrides = {}, connected = true) {
  return (url, options) => {
    if (url in overrides) return overrides[url](url, options);
    if (url === '/api/linear/status') return { body: { connected } };
    if (url === '/api/linear/teams') return { body: { items: TEAMS } };
    throw new Error('unexpected ' + url);
  };
}

async function page(overrides, connected) {
  const view = load('linear.js', backend(overrides, connected));
  await settle();
  view.$ = (id) => view.document.getElementById(`linear-${id}`);
  view.status = () => view.$('status').textContent;
  view.links = () => [...view.$('results').querySelectorAll('a')].map((a) => [a.textContent, a.href, a.rel]);
  view.stale = () => view.$('results').append(view.document.createElement('li'));
  return view;
}

async function loadTeams(view) {
  view.$('teams').click();
  await settle();
}

test('status shows the connected controls', async () => {
  const view = await page();
  assert.equal(view.status(), 'Linear 인증 완료');
  assert.equal(view.$('connect').hidden, true);
  assert.equal(view.$('disconnect').hidden, false);
  assert.equal(view.$('preview').hidden, false);
  assert.deepEqual(view.calls.map((call) => call.url), ['/api/linear/status']);
});

test('status shows the disconnected controls', async () => {
  const view = await page({}, false);
  assert.equal(view.status(), 'Linear 미연결');
  assert.equal(view.$('connect').hidden, false);
  assert.equal(view.$('disconnect').hidden, true);
  assert.equal(view.$('preview').hidden, true);
});

for (const failure of [() => ({ status: 500, body: { error: 'secret detail', connected: false } }), () => { throw new Error('offline'); }]) {
  test('status failure shows a fixed message and leaves the controls', async () => {
    const view = await page({ '/api/linear/status': failure });
    assert.equal(view.status(), '연결 상태를 확인할 수 없습니다.');
    assert.equal(view.$('connect').hidden, false);
    assert.equal(view.$('preview').hidden, true);
  });
}

test('connect redirects only to linear.app', async () => {
  const view = await page({ '/api/linear/start': () => ({ body: { url: 'https://linear.app/oauth/authorize?state=x' } }) });
  view.$('connect').click();
  await settle();
  assert.deepEqual(view.calls[1], { url: '/api/linear/start', options: { method: 'POST' } });
  assert.deepEqual(view.assigned, ['https://linear.app/oauth/authorize?state=x']);
});

for (const [target, message] of [['https://linear.app.evil.example/authorize', '인증 주소가 올바르지 않습니다.'], ['http://linear.app/authorize', '인증 주소가 올바르지 않습니다.'], ['not a url', 'Invalid URL']]) {
  test(`connect refuses ${target}`, async () => {
    const view = await page({ '/api/linear/start': () => ({ body: { url: target } }) });
    view.$('connect').click();
    await settle();
    assert.deepEqual(view.assigned, []);
    assert.match(view.status(), new RegExp(message));
  });
}

test('connect shows the server error', async () => {
  const view = await page({ '/api/linear/start': () => ({ status: 503, body: { error: 'Set LINEAR_CLIENT_ID.' } }) });
  view.$('connect').click();
  await settle();
  assert.equal(view.status(), 'Set LINEAR_CLIENT_ID.');
  assert.deepEqual(view.assigned, []);
});

test('disconnect clears teams and results and rechecks the status', async () => {
  let connected = true;
  const view = await page({ '/api/linear/status': () => ({ body: { connected } }), '/api/linear/disconnect': () => { connected = false; return { body: {} }; } });
  await loadTeams(view);
  view.stale();
  view.$('disconnect').click();
  await settle();
  assert.deepEqual(view.calls.slice(2).map((call) => [call.url, call.options]), [['/api/linear/disconnect', { method: 'POST' }], ['/api/linear/status', undefined]]);
  assert.equal(view.$('results').children.length, 0);
  assert.equal(view.$('team').options.length, 0);
  assert.equal(view.status(), 'Linear 미연결');
});

test('disconnect failure keeps the results and shows the error', async () => {
  const view = await page({ '/api/linear/disconnect': () => ({ status: 502, body: { error: 'Unable to disconnect' } }) });
  view.stale();
  view.$('disconnect').click();
  await settle();
  assert.equal(view.status(), 'Unable to disconnect');
  assert.equal(view.$('results').children.length, 1);
  assert.equal(view.calls.length, 2);
});

test('teams fill the select', async () => {
  const view = await page();
  await loadTeams(view);
  assert.deepEqual([...view.$('team').options].map((option) => [option.value, option.textContent]), [['team-1', 'Engineering'], ['team-2', 'Design']]);
  assert.equal(view.status(), '2개 팀을 불러왔습니다.');
  await loadTeams(view);
  assert.equal(view.$('team').options.length, 2);
});

test('a team error shows the error and keeps the select', async () => {
  let fail = false;
  const view = await page({ '/api/linear/teams': () => (fail ? { status: 400, body: { error: 'Linear preview unavailable' } } : { body: { items: TEAMS } }) });
  await loadTeams(view);
  fail = true;
  await loadTeams(view);
  assert.equal(view.status(), 'Linear preview unavailable');
  assert.equal(view.$('team').options.length, 2);
});

test('the issue preview needs a team', async () => {
  const view = await page();
  view.$('issues').click();
  await settle();
  assert.equal(view.status(), '먼저 팀을 선택하세요.');
  assert.equal(view.calls.length, 1);
});

test('the issue preview renders only linear.app links', async () => {
  const view = await page({ [ISSUES]: () => ({ body: { items: ITEMS } }) });
  await loadTeams(view);
  view.stale();
  view.$('issues').click();
  await settle();
  assert.deepEqual(view.links(), RENDERED);
  assert.equal(view.$('results').children.length, 2);
  assert.equal(view.$('results').querySelectorAll('b').length, 0);
  assert.equal(view.status(), '7개 이슈를 불러왔습니다.');
});

test('the issue preview shows the server error and keeps the earlier results', async () => {
  const view = await page({ [ISSUES]: () => ({ status: 400, body: { error: 'Linear preview unavailable' } }) });
  await loadTeams(view);
  view.stale();
  view.$('issues').click();
  await settle();
  assert.equal(view.status(), 'Linear preview unavailable');
  assert.equal(view.$('results').children.length, 1);
});

test('collect and search need a team', async () => {
  const view = await page();
  for (const action of ['private-collect', 'private-search']) {
    view.stale();
    view.$(action).click();
    await settle();
    assert.equal(view.status(), '먼저 팀을 선택하세요.');
    assert.equal(view.$('results').children.length, 0);
    assert.equal(view.$(action).disabled, false);
  }
  assert.equal(view.calls.length, 1);
});

test('collect posts the team and reports the count', async () => {
  const pending = deferred();
  const view = await page({ '/api/linear/private/collect': () => pending.promise });
  await loadTeams(view);
  view.stale();
  const button = view.$('private-collect');
  button.click();
  await settle();
  assert.equal(button.disabled, true);
  assert.equal(view.$('results').children.length, 0);
  const call = view.calls.at(-1);
  assert.equal(call.url, '/api/linear/private/collect');
  assert.deepEqual({ ...call.options, body: JSON.parse(call.options.body) }, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: { team: 'team-1' } });
  pending.resolve({ body: { count: 5 } });
  await settle();
  assert.equal(button.disabled, false);
  assert.equal(view.status(), '5개 비공개 이슈를 로컬에 수집했습니다.');
});

test('collect shows the server error and re-enables the button', async () => {
  const view = await page({ '/api/linear/private/collect': () => ({ status: 400, body: { error: 'Private collection unavailable' } }) });
  await loadTeams(view);
  view.$('private-collect').click();
  await settle();
  assert.equal(view.status(), 'Private collection unavailable');
  assert.equal(view.$('private-collect').disabled, false);
});

test('search encodes the query and renders only linear.app links', async () => {
  const pending = deferred();
  const view = await page({ [SEARCH('a%26b%20c')]: () => pending.promise });
  await loadTeams(view);
  view.stale();
  view.$('private-query').value = 'a&b c';
  const button = view.$('private-search');
  button.click();
  await settle();
  assert.equal(button.disabled, true);
  assert.equal(view.$('results').children.length, 0);
  pending.resolve({ body: { items: ITEMS } });
  await settle();
  assert.equal(button.disabled, false);
  assert.deepEqual(view.links(), RENDERED);
  assert.equal(view.$('results').querySelectorAll('b').length, 0);
  assert.equal(view.status(), '7개 비공개 이슈를 찾았습니다.');
});

test('search shows the server error and re-enables the button', async () => {
  const view = await page({ [SEARCH('')]: () => ({ status: 400, body: { error: 'Private search unavailable' } }) });
  await loadTeams(view);
  view.$('private-search').click();
  await settle();
  assert.equal(view.status(), 'Private search unavailable');
  assert.equal(view.$('private-search').disabled, false);
  assert.equal(view.$('results').children.length, 0);
});

// A response, error or network failure that arrives after disconnect must not render or change the status.
const ACTIONS = [
  ['teams', '/api/linear/teams', (view) => view.$('teams').click(), { body: { items: TEAMS } }, false],
  ['issues', ISSUES, (view) => view.$('issues').click(), { body: { items: ITEMS } }, true],
  ['collect', '/api/linear/private/collect', (view) => view.$('private-collect').click(), { body: { count: 3 } }, true],
  ['search', SEARCH(''), (view) => view.$('private-search').click(), { body: { items: ITEMS } }, true],
];
for (const [action, path, start, success, needsTeam] of ACTIONS) {
  for (const outcome of [success, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
    test(`${action} result that arrives after disconnect is ignored`, async () => {
      const pending = deferred();
      let teamsLoaded = false;
      const view = await page({
        [path]: () => (path === '/api/linear/teams' && !teamsLoaded ? (teamsLoaded = true, { body: { items: TEAMS } }) : pending.promise),
        '/api/linear/disconnect': () => ({ body: {} }),
      });
      if (needsTeam || path === '/api/linear/teams') await loadTeams(view);
      start(view);
      await settle();
      view.$('disconnect').click();
      await settle();
      const before = view.status();
      if (outcome instanceof Error) pending.reject(outcome); else pending.resolve(outcome);
      await settle();
      assert.equal(view.$('results').children.length, 0);
      assert.equal(view.status(), before);
    });
  }
}

// Each guard alone must drop a stale response: the disconnect handler's and the status check's.
function racing() {
  const search = deferred();
  const recheck = deferred();
  let calls = 0;
  return {
    search,
    recheck,
    routes: {
      [SEARCH('')]: () => search.promise,
      '/api/linear/disconnect': () => ({ body: {} }),
      '/api/linear/status': () => (++calls === 1 ? { body: { connected: true } } : recheck.promise),
    },
  };
}

test('a response that lands between disconnect and the status recheck is ignored', async () => {
  const race = racing();
  const view = await page(race.routes);
  await loadTeams(view);
  view.$('private-search').click();
  view.$('disconnect').click();
  await settle();
  race.search.resolve({ body: { items: ITEMS } });
  await settle();
  assert.equal(view.$('results').children.length, 0);
  assert.equal(view.status(), '2개 팀을 불러왔습니다.');
  race.recheck.resolve({ body: { connected: false } });
  await settle();
  assert.equal(view.status(), 'Linear 미연결');
});

test('a response older than both disconnect and the status recheck is ignored', async () => {
  let calls = 0;
  const search = deferred();
  const view = await page({ [SEARCH('')]: () => search.promise, '/api/linear/disconnect': () => ({ body: {} }), '/api/linear/status': () => ({ body: { connected: ++calls === 1 } }) });
  await loadTeams(view);
  view.$('private-search').click();
  view.$('disconnect').click();
  await settle();
  search.resolve({ body: { items: ITEMS } });
  await settle();
  assert.equal(view.$('results').children.length, 0);
});

test('a disconnected status recheck drops a request started before it', async () => {
  const race = racing();
  const view = await page(race.routes);
  await loadTeams(view);
  view.$('disconnect').click();
  await settle();
  view.$('private-search').click();
  await settle();
  race.recheck.resolve({ body: { connected: false } });
  await settle();
  race.search.resolve({ body: { items: ITEMS } });
  await settle();
  assert.equal(view.$('results').children.length, 0);
  assert.equal(view.status(), 'Linear 미연결');
});

test('a connected status recheck keeps a request started after disconnect', async () => {
  const race = racing();
  const view = await page(race.routes);
  await loadTeams(view);
  view.$('disconnect').click();
  await settle();
  view.$('private-search').click();
  await settle();
  race.recheck.resolve({ body: { connected: true } });
  await settle();
  race.search.resolve({ body: { items: ITEMS } });
  await settle();
  assert.equal(view.$('results').children.length, 2);
});
