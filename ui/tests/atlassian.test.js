const test = require('node:test');
const assert = require('node:assert/strict');
const { load, settle, deferred } = require('./harness');

const SITES = [
  { id: 'both', name: 'Acme', jira: true, confluence: true },
  { id: 'docs', name: 'Docs', jira: false, confluence: true },
  { id: 'none', name: 'Bare', jira: false, confluence: false },
];

// Routes a fake Atlassian backend; `overrides` replace single routes by URL.
function backend(overrides = {}, connected = true) {
  return (url, options) => {
    if (url in overrides) return overrides[url](url, options);
    if (url === '/api/atlassian/status') return { body: { connected } };
    if (url === '/api/atlassian/sites') return { body: { items: SITES } };
    throw new Error('unexpected ' + url);
  };
}

async function page(overrides, connected) {
  const view = load('atlassian.js', backend(overrides, connected));
  await settle();
  return view;
}

const $ = (view, id) => view.document.getElementById(id);
const status = (view) => $(view, 'atlassian-status').textContent;
const links = (view) => [...$(view, 'atlassian-results').querySelectorAll('a')].map((a) => [a.textContent, a.href, a.rel]);

async function loadSites(view) {
  $(view, 'atlassian-sites').click();
  await settle();
}

test('status shows the connected controls', async () => {
  const view = await page();
  assert.equal(status(view), 'Atlassian 인증 완료');
  assert.equal($(view, 'atlassian-connect').hidden, true);
  assert.equal($(view, 'atlassian-disconnect').hidden, false);
  assert.equal($(view, 'atlassian-preview').hidden, false);
  assert.deepEqual(view.calls.map((call) => call.url), ['/api/atlassian/status']);
});

test('status shows the disconnected controls', async () => {
  const view = await page({}, false);
  assert.equal(status(view), 'Atlassian 미연결');
  assert.equal($(view, 'atlassian-connect').hidden, false);
  assert.equal($(view, 'atlassian-disconnect').hidden, true);
  assert.equal($(view, 'atlassian-preview').hidden, true);
});

for (const failure of [() => ({ status: 500, body: { error: 'secret detail' } }), () => { throw new Error('offline'); }]) {
  test('status failure shows a fixed message', async () => {
    const view = await page({ '/api/atlassian/status': failure });
    assert.equal(status(view), '연결 상태를 확인할 수 없습니다.');
  });
}

test('connect redirects only to the Atlassian authorization origin', async () => {
  const view = await page({ '/api/atlassian/start': () => ({ body: { url: 'https://auth.atlassian.com/authorize?state=x' } }) });
  $(view, 'atlassian-connect').click();
  await settle();
  assert.deepEqual(view.calls[1], { url: '/api/atlassian/start', options: { method: 'POST' } });
  assert.deepEqual(view.assigned, ['https://auth.atlassian.com/authorize?state=x']);
});

for (const [url, message] of [['https://auth.atlassian.com.evil.example/authorize', '인증 주소가 올바르지 않습니다.'], ['http://auth.atlassian.com/authorize', '인증 주소가 올바르지 않습니다.'], ['not a url', 'Invalid URL']]) {
  test(`connect refuses ${url}`, async () => {
    const view = await page({ '/api/atlassian/start': () => ({ body: { url } }) });
    $(view, 'atlassian-connect').click();
    await settle();
    assert.deepEqual(view.assigned, []);
    assert.match(status(view), new RegExp(message));
  });
}

test('connect shows the server error', async () => {
  const view = await page({ '/api/atlassian/start': () => ({ status: 503, body: { error: 'Set ATLASSIAN_CLIENT_ID.' } }) });
  $(view, 'atlassian-connect').click();
  await settle();
  assert.equal(status(view), 'Set ATLASSIAN_CLIENT_ID.');
  assert.deepEqual(view.assigned, []);
});

test('disconnect clears results and rechecks the status', async () => {
  let connected = true;
  const view = await page({
    '/api/atlassian/status': () => ({ body: { connected } }),
    '/api/atlassian/disconnect': () => { connected = false; return { body: { connected: false } }; },
  });
  await loadSites(view);
  assert.equal($(view, 'atlassian-results').children.length, 3);
  $(view, 'atlassian-disconnect').click();
  await settle();
  assert.deepEqual(view.calls.slice(2).map((call) => [call.url, call.options]), [['/api/atlassian/disconnect', { method: 'POST' }], ['/api/atlassian/status', undefined]]);
  assert.equal($(view, 'atlassian-results').children.length, 0);
  assert.equal(status(view), 'Atlassian 미연결');
  assert.equal($(view, 'atlassian-preview').hidden, true);
});

test('disconnect failure keeps the results and shows the error', async () => {
  const view = await page({ '/api/atlassian/disconnect': () => ({ status: 502, body: { error: 'Unable to disconnect' } }) });
  await loadSites(view);
  $(view, 'atlassian-disconnect').click();
  await settle();
  assert.equal(status(view), 'Unable to disconnect');
  assert.equal($(view, 'atlassian-results').children.length, 3);
  assert.equal(view.calls.length, 3);
});

test('sites fill the product selects and list each site with its products', async () => {
  const view = await page();
  await loadSites(view);
  const options = (id) => [...$(view, id).options].map((option) => [option.value, option.textContent]);
  assert.deepEqual(options('jira-site'), [['both', 'Acme']]);
  assert.deepEqual(options('confluence-site'), [['both', 'Acme'], ['docs', 'Docs']]);
  assert.deepEqual([...$(view, 'atlassian-results').children].map((li) => li.textContent), ['Acme · Jira, Confluence', 'Docs · Confluence', 'Bare · ']);
  assert.equal(status(view), '3개 사이트를 불러왔습니다. 사이트 권한은 개별 문서 접근을 보장하지 않습니다.');
  await loadSites(view);
  assert.equal($(view, 'jira-site').options.length, 1);
  assert.equal($(view, 'confluence-site').options.length, 2);
  assert.equal($(view, 'atlassian-results').children.length, 3);
});

test('a site error clears the list and shows the error', async () => {
  let fail = false;
  const view = await page({ '/api/atlassian/sites': () => (fail ? { status: 400, body: { error: 'Atlassian preview unavailable' } } : { body: { items: SITES } }) });
  await loadSites(view);
  fail = true;
  await loadSites(view);
  assert.equal(status(view), 'Atlassian preview unavailable');
  assert.equal($(view, 'atlassian-results').children.length, 0);
});

for (const outcome of [{ body: { items: SITES } }, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
  test('a site response that arrives after disconnect is ignored', async () => {
    const pending = deferred();
    const view = await page({ '/api/atlassian/sites': () => pending.promise, '/api/atlassian/disconnect': () => ({ body: {} }) }, true);
    $(view, 'atlassian-sites').click();
    $(view, 'atlassian-disconnect').click();
    await settle();
    const before = status(view);
    if (outcome instanceof Error) pending.reject(outcome); else pending.resolve(outcome);
    await settle();
    assert.equal($(view, 'atlassian-results').children.length, 0);
    assert.equal($(view, 'jira-site').options.length, 0);
    assert.equal(status(view), before);
  });
}

// Each guard alone must drop a stale site response: the disconnect handler's and the status check's.
test('a site response that lands between disconnect and the status recheck is ignored', async () => {
  const sites = deferred();
  const recheck = deferred();
  let calls = 0;
  const view = await page({
    '/api/atlassian/sites': () => sites.promise,
    '/api/atlassian/disconnect': () => ({ body: {} }),
    '/api/atlassian/status': () => (++calls === 1 ? { body: { connected: true } } : recheck.promise),
  });
  $(view, 'atlassian-sites').click();
  $(view, 'atlassian-disconnect').click();
  await settle();
  sites.resolve({ body: { items: SITES } });
  await settle();
  assert.equal($(view, 'jira-site').options.length, 0);
  assert.equal(status(view), 'Atlassian 인증 완료');
  recheck.resolve({ body: { connected: false } });
  await settle();
  assert.equal(status(view), 'Atlassian 미연결');
});

test('a site response older than both disconnect and the status recheck is ignored', async () => {
  const sites = deferred();
  let calls = 0;
  const view = await page({
    '/api/atlassian/sites': () => sites.promise,
    '/api/atlassian/disconnect': () => ({ body: {} }),
    '/api/atlassian/status': () => ({ body: { connected: ++calls === 1 } }),
  });
  $(view, 'atlassian-sites').click();
  $(view, 'atlassian-disconnect').click();
  await settle();
  assert.equal(status(view), 'Atlassian 미연결');
  sites.resolve({ body: { items: SITES } });
  await settle();
  assert.equal($(view, 'jira-site').options.length, 0);
  assert.equal($(view, 'atlassian-results').children.length, 0);
});

test('a connected status recheck keeps a site request started after disconnect', async () => {
  const sites = deferred();
  const recheck = deferred();
  let calls = 0;
  const view = await page({
    '/api/atlassian/sites': () => sites.promise,
    '/api/atlassian/disconnect': () => ({ body: {} }),
    '/api/atlassian/status': () => (++calls === 1 ? { body: { connected: true } } : recheck.promise),
  });
  $(view, 'atlassian-disconnect').click();
  await settle();
  $(view, 'atlassian-sites').click();
  await settle();
  recheck.resolve({ body: { connected: true } });
  await settle();
  sites.resolve({ body: { items: SITES } });
  await settle();
  assert.equal($(view, 'jira-site').options.length, 1);
  assert.equal($(view, 'atlassian-results').children.length, 3);
});

test('a disconnected status recheck drops a site request started before it', async () => {
  const sites = deferred();
  const recheck = deferred();
  let calls = 0;
  const view = await page({
    '/api/atlassian/sites': () => sites.promise,
    '/api/atlassian/disconnect': () => ({ body: {} }),
    '/api/atlassian/status': () => (++calls === 1 ? { body: { connected: true } } : recheck.promise),
  });
  $(view, 'atlassian-disconnect').click();
  await settle();
  $(view, 'atlassian-sites').click();
  await settle();
  $(view, 'atlassian-results').append(view.document.createElement('li'));
  recheck.resolve({ body: { connected: false } });
  await settle();
  assert.equal($(view, 'atlassian-results').children.length, 0);
  sites.resolve({ body: { items: SITES } });
  await settle();
  assert.equal($(view, 'jira-site').options.length, 0);
  assert.equal($(view, 'atlassian-results').children.length, 0);
});

test('a connected status recheck keeps a pending site request', async () => {
  const sites = deferred();
  const view = await page({ '/api/atlassian/sites': () => sites.promise, '/api/atlassian/disconnect': () => ({ body: {} }) });
  $(view, 'atlassian-disconnect').click();
  await settle();
  $(view, 'atlassian-sites').click();
  await settle();
  sites.resolve({ body: { items: SITES } });
  await settle();
  assert.equal($(view, 'jira-site').options.length, 1);
});

const PRODUCTS = [
  { name: 'Jira', prefix: 'jira', field: 'jira-project', param: 'project', value: 'ENG', missing: '먼저 사이트를 불러오고 프로젝트 키를 입력하세요.', noun: '비공개 Jira 이슈', text: (item) => item.key + ' · ' + item.title },
  { name: 'Confluence', prefix: 'confluence', field: 'confluence-space', param: 'space', value: 'TEAM', missing: '먼저 사이트를 불러오고 스페이스 키를 입력하세요.', noun: '비공개 Confluence 페이지', text: (item) => item.title },
];

for (const product of PRODUCTS) {
  const collectUrl = `/api/${product.prefix}/private/collect`;
  const searchUrl = (query) => `/api/${product.prefix}/private/search?site=both&${product.param}=${product.value}&q=${query}`;

  test(`${product.name} collect and search need a site and a key`, async () => {
    for (const [load, key] of [[false, product.value], [true, '  ']]) {
      const view = await page();
      if (load) await loadSites(view);
      $(view, product.field).value = key;
      for (const action of ['collect', 'search']) {
        $(view, 'atlassian-results').append(view.document.createElement('li'));
        $(view, `${product.prefix}-${action}`).click();
        await settle();
        assert.equal(status(view), product.missing);
        assert.equal($(view, 'atlassian-results').children.length, 0);
        assert.equal($(view, `${product.prefix}-${action}`).disabled, false);
      }
      assert.equal(view.calls.filter((call) => call.url.includes('/private/')).length, 0);
    }
  });

  test(`${product.name} collect posts the trimmed key and reports the count`, async () => {
    const pending = deferred();
    const view = await page({ [collectUrl]: () => pending.promise });
    await loadSites(view);
    $(view, product.field).value = ` ${product.value} `;
    const button = $(view, `${product.prefix}-collect`);
    button.click();
    await settle();
    assert.equal(button.disabled, true);
    assert.equal($(view, 'atlassian-results').children.length, 0);
    const call = view.calls.at(-1);
    assert.equal(call.url, collectUrl);
    assert.deepEqual({ ...call.options, body: JSON.parse(call.options.body) }, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: { site: 'both', [product.param]: product.value } });
    pending.resolve({ body: { count: 7 } });
    await settle();
    assert.equal(button.disabled, false);
    assert.equal(status(view), `7개 ${product.noun}를 로컬에 수집했습니다.`);
  });

  test(`${product.name} collect shows the server error and re-enables the button`, async () => {
    const view = await page({ [collectUrl]: () => ({ status: 400, body: { error: 'Private collection unavailable' } }) });
    await loadSites(view);
    $(view, product.field).value = product.value;
    $(view, `${product.prefix}-collect`).click();
    await settle();
    assert.equal(status(view), 'Private collection unavailable');
    assert.equal($(view, `${product.prefix}-collect`).disabled, false);
  });

  test(`${product.name} search encodes the query and renders only Atlassian Cloud links`, async () => {
    const pending = deferred();
    const items = [
      { key: 'ENG-1', title: 'Good', url: 'https://acme.atlassian.net/browse/ENG-1' },
      { key: 'ENG-2', title: 'Plain http', url: 'http://acme.atlassian.net/browse/ENG-2' },
      { key: 'ENG-3', title: 'Other host', url: 'https://acme.atlassian.net.evil.example/x' },
      { key: 'ENG-4', title: 'Bare domain', url: 'https://atlassian.net/x' },
      { key: 'ENG-5', title: 'Broken', url: 'not a url' },
      { key: 'ENG-6', title: 'Script', url: 'javascript:alert(1)' },
      { key: 'ENG-7', title: '<b>Second</b>', url: 'https://docs.atlassian.net/wiki/spaces/TEAM/pages/7' },
    ];
    const view = await page({ [searchUrl('a%26b%20c')]: () => pending.promise });
    await loadSites(view);
    $(view, product.field).value = ` ${product.value} `;
    $(view, `${product.prefix}-query`).value = 'a&b c';
    const button = $(view, `${product.prefix}-search`);
    button.click();
    await settle();
    assert.equal(button.disabled, true);
    assert.equal($(view, 'atlassian-results').children.length, 0);
    pending.resolve({ body: { items } });
    await settle();
    assert.equal(button.disabled, false);
    assert.deepEqual(links(view), [
      [product.text(items[0]), items[0].url, 'noopener noreferrer'],
      [product.text(items[6]), items[6].url, 'noopener noreferrer'],
    ]);
    assert.equal($(view, 'atlassian-results').querySelectorAll('b').length, 0);
    assert.equal($(view, 'atlassian-results').children.length, 2);
    assert.equal(status(view), `7개 ${product.noun}를 찾았습니다.`);
  });

  test(`${product.name} search shows the server error and re-enables the button`, async () => {
    const view = await page({ [searchUrl('')]: () => ({ status: 400, body: { error: 'Private search unavailable' } }) });
    await loadSites(view);
    $(view, product.field).value = product.value;
    $(view, `${product.prefix}-search`).click();
    await settle();
    assert.equal(status(view), 'Private search unavailable');
    assert.equal($(view, `${product.prefix}-search`).disabled, false);
    assert.equal($(view, 'atlassian-results').children.length, 0);
  });

  for (const outcome of [{ body: { items: [{ key: 'ENG-1', title: 'Late', url: 'https://acme.atlassian.net/browse/ENG-1' }] } }, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
    test(`${product.name} search results that arrive after disconnect are ignored`, async () => {
      const pending = deferred();
      const view = await page({ [searchUrl('')]: () => pending.promise, '/api/atlassian/disconnect': () => ({ body: {} }) });
      await loadSites(view);
      $(view, product.field).value = product.value;
      const button = $(view, `${product.prefix}-search`);
      button.click();
      await settle();
      $(view, 'atlassian-disconnect').click();
      await settle();
      const before = status(view);
      if (outcome instanceof Error) pending.reject(outcome); else pending.resolve(outcome);
      await settle();
      assert.equal($(view, 'atlassian-results').children.length, 0);
      assert.equal(status(view), before);
      assert.equal(button.disabled, false);
    });
  }
}
