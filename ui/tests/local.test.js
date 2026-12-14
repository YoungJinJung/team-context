const test = require('node:test');
const assert = require('node:assert/strict');
const { load, settle, deferred } = require('./harness');

const CONNECTORS = [
  { id: 'github', name: 'GitHub', fields: [{ name: 'repository', label: 'Repository (owner/name)', required: true }] },
  { id: 'gitlab', name: 'GitLab', fields: [{ name: 'project', label: 'Project', required: false }, { name: 'note', label: 'Note', required: false }] },
];
const SOURCES = [
  { connector: 'github', source: 'acme/app', count: 3 },
  { connector: 'gitlab', source: 'acme/site', count: 5 },
];
const RECORDS = [
  { title: 'GitHub', url: 'https://github.com/acme/app/pull/1', updated_at: '2026-01-01' },
  { title: 'GitLab', url: 'https://gitlab.com/acme/site/-/merge_requests/2', updated_at: '2026-01-02' },
  { title: 'Plain http', url: 'http://github.com/acme/app/pull/3', updated_at: 'x' },
  { title: 'Subdomain', url: 'https://api.github.com/x', updated_at: 'x' },
  { title: 'Lookalike', url: 'https://github.com.evil.example/x', updated_at: 'x' },
  { title: 'Other host', url: 'https://linear.app/x', updated_at: 'x' },
  { title: 'Broken', url: 'not a url', updated_at: 'x' },
  { title: '<b>Script</b>', url: 'javascript:alert(1)', updated_at: 'x' },
];
const RENDERED = [
  ['GitHub', RECORDS[0].url, 'noopener noreferrer', '2026-01-01'],
  ['GitLab', RECORDS[1].url, 'noopener noreferrer', '2026-01-02'],
];
const many = (n) => Array.from({ length: n }, (_, i) => ({ title: `PR ${i}`, url: `https://github.com/acme/app/pull/${i}`, updated_at: '' }));

function backend(overrides = {}) {
  return (url, options) => {
    if (url in overrides) return overrides[url](url, options);
    if (url === '/api/sources') return { body: { sources: SOURCES } };
    if (url === '/api/connectors') return { body: CONNECTORS };
    throw new Error('unexpected ' + url);
  };
}

async function page(overrides, answer = true) {
  const view = load('local.js', backend(overrides));
  const questions = [];
  view.window.confirm = (question) => { questions.push(question); return answer; };
  view.questions = questions;
  await settle();
  view.$ = (id) => view.document.getElementById(id);
  view.status = () => view.$('status').textContent;
  view.sources = () => [...view.$('sources-list').children].map((li) => li.textContent);
  view.rendered = () => [...view.$('results').children].map((li) => {
    const a = li.querySelector('a');
    return [a.textContent, a.href, a.rel, li.querySelector('.meta').textContent];
  });
  view.card = (index) => view.$('cards').children[index];
  view.stale = () => view.$('results').append(view.document.createElement('li'));
  return view;
}

const body = (call) => ({ ...call.options, body: JSON.parse(call.options.body) });
const POST = (data) => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: data });

function search(view, query = 'acme') {
  view.$('query').value = query;
  view.$('search-form').dispatchEvent(new view.window.Event('submit', { cancelable: true }));
}

function collect(view, index = 0) {
  const event = new view.window.Event('submit', { cancelable: true });
  view.card(index).querySelector('form').dispatchEvent(event);
  return event;
}

const removeButton = (view, index = 0) => view.card(index).querySelectorAll('button')[1];

test('page load lists sources and builds a card per connector', async () => {
  const view = await page();
  assert.deepEqual(view.calls.map((call) => call.url), ['/api/sources', '/api/connectors']);
  assert.deepEqual(view.sources(), ['github · acme/app · 마지막 수집 3개 로컬 자료 삭제', 'gitlab · acme/site · 마지막 수집 5개 로컬 자료 삭제']);
  const [card] = view.$('cards').children;
  assert.equal(card.tagName, 'ARTICLE');
  assert.equal(card.querySelector('h2').textContent, 'GitHub');
  const input = card.querySelector('input');
  assert.deepEqual([input.parentElement.tagName, input.parentElement.textContent, input.name, input.required, input.autocomplete], ['LABEL', 'Repository (owner/name)', 'repository', true, 'off']);
  const [submit, remove] = card.querySelectorAll('button');
  assert.deepEqual([submit.textContent, submit.type], ['자료 가져오기', 'submit']);
  assert.deepEqual([remove.textContent, remove.type, remove.style.marginLeft], ['저장 자료 삭제', 'button', '8px']);
  assert.deepEqual([...view.card(1).querySelectorAll('input')].map((field) => [field.name, field.required]), [['project', false], ['note', false]]);
  for (const button of view.$('sources-list').querySelectorAll('button')) assert.equal(button.type, 'button');
});

test('a connector list failure shows a fixed message', async () => {
  for (const failure of [() => ({ status: 500, body: { error: 'secret detail' } })]) {
    const view = await page({ '/api/connectors': failure });
    assert.equal(view.status(), '커넥터를 불러오지 못했습니다.');
    assert.equal(view.$('cards').children.length, 0);
  }
});

test('a network failure while listing connectors shows its message', async () => {
  const view = await page({ '/api/connectors': () => { throw new Error('offline'); } });
  assert.equal(view.status(), 'offline');
});

test('a source list error shows the error', async () => {
  const view = await page({ '/api/sources': () => ({ status: 500, body: { error: 'Sources unavailable' } }) });
  assert.equal(view.status(), 'Sources unavailable');
  assert.equal(view.$('sources-list').children.length, 0);
});

test('refresh replaces the source list', async () => {
  let sources = SOURCES;
  const view = await page({ '/api/sources': () => ({ body: { sources } }) });
  sources = [SOURCES[1]];
  view.$('sources-refresh').click();
  await settle();
  assert.deepEqual(view.sources(), ['gitlab · acme/site · 마지막 수집 5개 로컬 자료 삭제']);
});

for (const [index, config] of [[0, { repository: 'acme/app' }], [1, { project: 'acme/site' }]]) {
  test(`removing a ${SOURCES[index].connector} source posts its config and refreshes`, async () => {
    const pending = deferred();
    let sources = SOURCES;
    const view = await page({ '/api/remove-source': () => pending.promise, '/api/sources': () => ({ body: { sources } }) });
    view.stale();
    const button = view.$('sources-list').children[index].querySelector('button');
    button.click();
    await settle();
    assert.deepEqual(view.questions, [`${SOURCES[index].source}의 로컬 자료를 삭제할까요?`]);
    assert.equal(button.disabled, true);
    assert.deepEqual(body(view.calls.at(-1)), POST({ connector: SOURCES[index].connector, config }));
    sources = [];
    pending.resolve({ body: { removed: 4 } });
    await settle();
    assert.equal(view.$('results').children.length, 0);
    assert.equal(view.status(), '저장 자료 4개를 삭제했습니다.');
    assert.equal(view.calls.at(-1).url, '/api/sources');
    assert.equal(view.$('sources-list').children.length, 0);
  });
}

test('a cancelled source removal sends nothing', async () => {
  const view = await page({}, false);
  view.$('sources-list').querySelector('button').click();
  await settle();
  assert.equal(view.questions.length, 1);
  assert.equal(view.calls.length, 2);
  assert.equal(view.$('sources-list').querySelector('button').disabled, false);
});

test('a source removal error keeps the results and re-enables the button', async () => {
  const view = await page({ '/api/remove-source': () => ({ status: 400, body: { error: 'Unknown source' } }) });
  view.stale();
  const button = view.$('sources-list').querySelector('button');
  button.click();
  await settle();
  assert.equal(view.status(), 'Unknown source');
  assert.equal(button.disabled, false);
  assert.equal(view.$('results').children.length, 1);
  assert.equal(view.calls.length, 3);
});

test('cleanup asks first, then clears results and reports the count', async () => {
  const pending = deferred();
  const view = await page({ '/api/cleanup-unavailable': () => pending.promise });
  view.stale();
  const button = view.$('cleanup-unavailable');
  button.click();
  await settle();
  assert.deepEqual(view.questions, ['접근할 수 없는 공개 원본의 로컬 기록을 삭제할까요?']);
  assert.equal(button.disabled, true);
  assert.deepEqual(view.calls.at(-1), { url: '/api/cleanup-unavailable', options: { method: 'POST' } });
  pending.resolve({ body: { removed: 2 } });
  await settle();
  assert.equal(button.disabled, false);
  assert.equal(view.$('results').children.length, 0);
  assert.equal(view.status(), '접근 불가 기록 2개를 삭제했습니다.');
});

test('a cancelled cleanup sends nothing', async () => {
  const view = await page({}, false);
  view.$('cleanup-unavailable').click();
  await settle();
  assert.equal(view.calls.length, 2);
  assert.equal(view.$('cleanup-unavailable').disabled, false);
});

test('a cleanup error keeps the results and re-enables the button', async () => {
  const view = await page({ '/api/cleanup-unavailable': () => ({ status: 500, body: { error: 'Cleanup failed' } }) });
  view.stale();
  view.$('cleanup-unavailable').click();
  await settle();
  assert.equal(view.status(), 'Cleanup failed');
  assert.equal(view.$('cleanup-unavailable').disabled, false);
  assert.equal(view.$('results').children.length, 1);
});

test('search encodes the query and renders only GitHub and GitLab links', async () => {
  const pending = deferred();
  const view = await page({ '/api/search?q=a%26b%20c': () => pending.promise });
  view.stale();
  const event = new view.window.Event('submit', { cancelable: true });
  view.$('query').value = 'a&b c';
  view.$('search-form').dispatchEvent(event);
  assert.equal(event.defaultPrevented, true);
  assert.equal(view.status(), '검색 중…');
  assert.equal(view.$('results').children.length, 0);
  pending.resolve({ body: { records: RECORDS } });
  await settle();
  assert.deepEqual(view.rendered(), RENDERED);
  assert.equal(view.$('results').querySelector('.meta').className, 'meta');
  assert.equal(view.$('results').querySelectorAll('b').length, 0);
  assert.equal(view.status(), '8개 결과를 찾았습니다.');
});

test('search shows at most 30 results', async () => {
  const view = await page({ '/api/search?q=acme': () => ({ body: { records: many(31) } }) });
  search(view);
  await settle();
  assert.equal(view.$('results').children.length, 30);
  assert.equal(view.status(), '31개 결과를 찾았습니다.');
});

test('a search error shows the error', async () => {
  const view = await page({ '/api/search?q=acme': () => ({ status: 400, body: { error: 'Query too short' } }) });
  search(view);
  await settle();
  assert.equal(view.status(), 'Query too short');
  assert.equal(view.$('results').children.length, 0);
});

test('collect posts the form, renders links and refreshes the sources', async () => {
  const pending = deferred();
  const view = await page({ '/api/collect': () => pending.promise });
  view.stale();
  view.card(1).querySelector('input[name=project]').value = 'acme/site';
  const event = collect(view, 1);
  const button = view.card(1).querySelector('button');
  assert.equal(event.defaultPrevented, true);
  assert.equal(button.disabled, true);
  assert.equal(view.status(), '자료를 가져오고 있습니다…');
  assert.equal(view.$('results').children.length, 0);
  assert.deepEqual(body(view.calls.at(-1)), POST({ connector: 'gitlab', config: { project: 'acme/site', note: '' } }));
  pending.resolve({ body: { records: RECORDS } });
  await settle();
  assert.equal(button.disabled, false);
  assert.deepEqual(view.rendered(), RENDERED);
  assert.equal(view.$('results').querySelectorAll('b').length, 0);
  assert.equal(view.status(), '8개 자료를 가져왔습니다.');
  assert.equal(view.calls.at(-1).url, '/api/sources');
});

for (const [count, shown, suffix] of [[30, 30, ''], [31, 30, ' 처음 30개만 표시합니다.']]) {
  test(`collecting ${count} records shows ${shown}`, async () => {
    const view = await page({ '/api/collect': () => ({ body: { records: many(count) } }) });
    collect(view);
    await settle();
    assert.equal(view.$('results').children.length, shown);
    assert.equal(view.status(), `${count}개 자료를 가져왔습니다.${suffix}`);
  });
}

test('a collect error shows the error and re-enables the button', async () => {
  const view = await page({ '/api/collect': () => ({ status: 400, body: { error: 'Repository unavailable' } }) });
  collect(view);
  await settle();
  assert.equal(view.status(), 'Repository unavailable');
  assert.equal(view.card(0).querySelector('button').disabled, false);
  assert.equal(view.calls.length, 3);
});

test('removing a card source checks the form, asks, posts and refreshes', async () => {
  const pending = deferred();
  const view = await page({ '/api/remove-source': () => pending.promise });
  view.stale();
  view.card(0).querySelector('input').value = 'acme/app';
  const button = removeButton(view);
  button.click();
  await settle();
  assert.deepEqual(view.questions, ['이 저장소에서 수집한 로컬 자료를 삭제할까요?']);
  assert.equal(button.disabled, true);
  assert.deepEqual(body(view.calls.at(-1)), POST({ connector: 'github', config: { repository: 'acme/app' } }));
  pending.resolve({ body: { removed: 6 } });
  await settle();
  assert.equal(button.disabled, false);
  assert.equal(view.$('results').children.length, 0);
  assert.equal(view.status(), '저장 자료 6개를 삭제했습니다.');
  assert.equal(view.calls.at(-1).url, '/api/sources');
});

test('removing a card source needs a valid form and a yes', async () => {
  const view = await page({}, false);
  removeButton(view).click();
  await settle();
  assert.deepEqual(view.questions, []);
  view.card(0).querySelector('input').value = 'acme/app';
  removeButton(view).click();
  await settle();
  assert.equal(view.questions.length, 1);
  assert.equal(view.calls.length, 2);
  assert.equal(removeButton(view).disabled, false);
});

test('a card source removal error keeps the results and re-enables the button', async () => {
  const view = await page({ '/api/remove-source': () => ({ status: 400, body: { error: 'Unknown source' } }) });
  view.stale();
  view.card(0).querySelector('input').value = 'acme/app';
  removeButton(view).click();
  await settle();
  assert.equal(view.status(), 'Unknown source');
  assert.equal(removeButton(view).disabled, false);
  assert.equal(view.$('results').children.length, 1);
});

// An older search or collection must not add to, or overwrite the status of, a newer one; nor
// render records after a removal or cleanup has cleared the results.
const STARTS = [
  ['search', '/api/search?q=acme', (view) => search(view)],
  ['collection', '/api/collect', (view) => collect(view)],
];
const LATER = [
  ['search', (view) => search(view, 'other')],
  ['collection', (view) => collect(view, 1)],
  ['source removal', (view) => view.$('sources-list').querySelector('button').click()],
  ['card source removal', (view) => { view.card(1).querySelector('input').value = 'acme/site'; removeButton(view, 1).click(); }],
  ['cleanup', (view) => view.$('cleanup-unavailable').click()],
];
for (const [first, path, start] of STARTS) {
  for (const [later, run] of LATER) {
    for (const outcome of [{ body: { records: RECORDS } }, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
      test(`an older ${first} result that arrives after a ${later} is ignored`, async () => {
        const pending = deferred();
        let calls = 0;
        const view = await page({
          '/api/search?q=other': () => ({ body: { records: [] } }),
          '/api/collect': () => ({ body: { records: [] } }),
          '/api/remove-source': () => ({ body: { removed: 1 } }),
          '/api/cleanup-unavailable': () => ({ body: { removed: 1 } }),
          // The first request on this path is the older one the test resolves last.
          [path]: () => (++calls === 1 ? pending.promise : { body: { records: [] } }),
        });
        start(view);
        await settle();
        run(view);
        await settle();
        const before = view.status();
        if (outcome instanceof Error) pending.reject(outcome); else pending.resolve(outcome);
        await settle();
        assert.equal(view.$('results').children.length, 0);
        assert.equal(view.status(), before);
      });
    }
  }
}

// Every action that touches the results must move the request counter forward: one that moved it
// back would let a later request give an older pending one the current number again.
const STEPS = Object.fromEntries(LATER);
for (const [first, path, start] of STARTS) {
  for (const [middle, last] of first === 'search'
    ? [['source removal', 'collection'], ['card source removal', 'collection'], ['cleanup', 'collection'], ['collection', 'search']]
    : [['search', 'collection']]) {
    test(`a ${middle} keeps an older pending ${first} from matching a later ${last}`, async () => {
      const pending = deferred();
      let calls = 0;
      const view = await page({
        '/api/search?q=other': () => ({ body: { records: [] } }),
        '/api/collect': () => ({ body: { records: [] } }),
        '/api/remove-source': () => ({ body: { removed: 1 } }),
        '/api/cleanup-unavailable': () => ({ body: { removed: 1 } }),
        [path]: () => (++calls === 1 ? pending.promise : { body: { records: [] } }),
      });
      start(view);
      await settle();
      STEPS[middle](view);
      await settle();
      STEPS[last](view);
      await settle();
      pending.resolve({ body: { records: RECORDS } });
      await settle();
      assert.equal(view.$('results').children.length, 0);
    });
  }
}
