const test = require('node:test');
const assert = require('node:assert/strict');
const { load, settle, deferred } = require('./harness');

const TEAMS = [{ id: 'team-1', name: 'Engineering' }, { id: 'team-2', name: 'Design' }];
const CHANNELS = [
  { id: 'chan-1', name: 'General', standard: true },
  { id: 'chan-2', name: 'Private', standard: false },
  { id: 'chan-3', name: 'Truthy', standard: 'yes' },
];
const CHANNELS_URL = '/api/teams/channels?team=team-1';
const MESSAGES_URL = '/api/teams/messages?team=team-1&channel=chan-1';
const SEARCH = (query) => `/api/teams/private/search?team=team-1&channel=chan-1&q=${query}`;
const ITEMS = [
  { text: 'Good', url: 'https://teams.microsoft.com/l/message/19:a/1' },
  { text: 'Plain http', url: 'http://teams.microsoft.com/l/message/19:a/2' },
  { text: 'Lookalike', url: 'https://teams.microsoft.com.evil.example/x' },
  { text: 'Other Microsoft host', url: 'https://login.microsoftonline.com/x' },
  { text: 'Broken', url: 'not a url' },
  { text: 'Script', url: 'javascript:alert(1)' },
  { text: '<b>Second</b>', url: 'https://teams.microsoft.com/l/message/19:a/7' },
];

function backend(overrides = {}, state = { connected: true, messagesEnabled: true }) {
  return (url, options) => {
    if (url in overrides) return overrides[url](url, options);
    if (url === '/api/teams/status') return { body: state };
    if (url === '/api/teams/list') return { body: { items: TEAMS } };
    if (url === CHANNELS_URL) return { body: { items: CHANNELS } };
    if (url === MESSAGES_URL) return { body: { items: [{ text: 'hello' }, { text: '<i>world</i>' }] } };
    throw new Error('unexpected ' + url);
  };
}

async function page(overrides, state) {
  const view = load('teams.js', backend(overrides, state));
  await settle();
  view.$ = (id) => view.document.getElementById(`teams-${id}`);
  view.status = () => view.$('status').textContent;
  view.texts = (id) => [...view.$(id).children].map((li) => li.textContent);
  return view;
}

async function click(view, id) {
  view.$(id).click();
  await settle();
}

async function openChannels(view) {
  await click(view, 'load');
  await click(view, 'channels');
}

// The per-channel buttons are created by the channel list: [preview, collect].
const buttons = (view, index = 0) => [...view.$('results').children[index].querySelectorAll('button')];

async function openMessages(view) {
  await openChannels(view);
  buttons(view)[0].click();
  await settle();
}

test('status shows the connected controls', async () => {
  const view = await page();
  assert.equal(view.status(), 'Teams 인증 완료');
  assert.equal(view.$('connect').hidden, true);
  assert.equal(view.$('disconnect').hidden, false);
  assert.equal(view.$('preview').hidden, false);
  assert.deepEqual(view.calls.map((call) => call.url), ['/api/teams/status']);
});

test('status shows the disconnected controls', async () => {
  const view = await page({}, { connected: false, messagesEnabled: true });
  assert.equal(view.status(), 'Teams 미연결');
  assert.equal(view.$('connect').hidden, false);
  assert.equal(view.$('disconnect').hidden, true);
  assert.equal(view.$('preview').hidden, true);
});

for (const failure of [() => ({ status: 500, body: { error: 'secret detail' } }), () => { throw new Error('offline'); }]) {
  test('status failure shows a fixed message', async () => {
    const view = await page({ '/api/teams/status': failure });
    assert.equal(view.status(), '연결 상태를 확인할 수 없습니다.');
  });
}

test('connect redirects only to the Microsoft sign-in origin', async () => {
  const view = await page({ '/api/teams/start': () => ({ body: { url: 'https://login.microsoftonline.com/common/oauth2/v2.0/authorize?state=x' } }) });
  await click(view, 'connect');
  assert.deepEqual(view.calls[1], { url: '/api/teams/start', options: { method: 'POST' } });
  assert.deepEqual(view.assigned, ['https://login.microsoftonline.com/common/oauth2/v2.0/authorize?state=x']);
});

for (const [target, message] of [['https://login.microsoftonline.com.evil.example/x', '인증 주소가 올바르지 않습니다.'], ['http://login.microsoftonline.com/x', '인증 주소가 올바르지 않습니다.'], ['not a url', 'Invalid URL']]) {
  test(`connect refuses ${target}`, async () => {
    const view = await page({ '/api/teams/start': () => ({ body: { url: target } }) });
    await click(view, 'connect');
    assert.deepEqual(view.assigned, []);
    assert.match(view.status(), new RegExp(message));
  });
}

test('connect shows the server error', async () => {
  const view = await page({ '/api/teams/start': () => ({ status: 503, body: { error: 'Set TEAMS_CLIENT_ID.' } }) });
  await click(view, 'connect');
  assert.equal(view.status(), 'Set TEAMS_CLIENT_ID.');
  assert.deepEqual(view.assigned, []);
});

test('teams fill the select', async () => {
  const view = await page();
  await click(view, 'load');
  assert.deepEqual([...view.$('team').options].map((option) => [option.value, option.textContent]), [['team-1', 'Engineering'], ['team-2', 'Design']]);
  assert.equal(view.status(), '2개 팀을 불러왔습니다.');
  await click(view, 'load');
  assert.equal(view.$('team').options.length, 2);
});

test('a team error shows the error and keeps the select', async () => {
  let fail = false;
  const view = await page({ '/api/teams/list': () => (fail ? { status: 400, body: { error: 'Teams preview unavailable' } } : { body: { items: TEAMS } }) });
  await click(view, 'load');
  fail = true;
  await click(view, 'load');
  assert.equal(view.status(), 'Teams preview unavailable');
  assert.equal(view.$('team').options.length, 2);
});

test('channels need a team', async () => {
  const view = await page();
  await click(view, 'channels');
  assert.equal(view.status(), '먼저 팀을 선택하세요.');
  assert.equal(view.calls.length, 1);
});

test('channels list names and add message buttons only to standard channels', async () => {
  const view = await page();
  await openChannels(view);
  assert.deepEqual(view.texts('results'), ['General 메시지 미리보기 비공개 수집', 'Private', 'Truthy']);
  const [preview, collect] = buttons(view);
  assert.equal(preview.type, 'button');
  assert.equal(collect.type, 'button');
  assert.equal(preview.getAttribute('aria-label'), 'General 메시지 미리보기');
  assert.equal(collect.getAttribute('aria-label'), 'General 메시지 비공개 수집');
  assert.equal(view.status(), '3개 채널을 불러왔습니다.');
});

test('channels have no message buttons when message preview is disabled', async () => {
  const view = await page({}, { connected: true, messagesEnabled: 'true' });
  await openChannels(view);
  assert.deepEqual(view.texts('results'), ['General', 'Private', 'Truthy']);
});

test('a channel error shows the error', async () => {
  const view = await page({ [CHANNELS_URL]: () => ({ status: 400, body: { error: 'Teams preview unavailable' } }) });
  await openChannels(view);
  assert.equal(view.status(), 'Teams preview unavailable');
  assert.equal(view.$('results').children.length, 0);
});

test('message preview shows the channel and plain text messages', async () => {
  const view = await page();
  await openMessages(view);
  assert.equal(view.$('messages').hidden, false);
  assert.equal(view.document.getElementById('teams-message-channel').textContent, 'General');
  assert.deepEqual(view.texts('message-results'), ['hello', '<i>world</i>']);
  assert.equal(view.$('message-results').querySelectorAll('i').length, 0);
  assert.equal(view.status(), '2개 메시지를 불러왔습니다.');
});

const REPLIES_URL = '/api/teams/replies?team=team-1&channel=chan-1&message=1616989510408';
const THREAD = { [MESSAGES_URL]: () => ({ body: { items: [{ id: '1616989510408', text: 'root' }, { text: 'no id' }] } }) };
const thread = (view) => {
  const li = view.$('message-results').children[0];
  return { button: li.querySelector('button'), list: li.querySelector('ul') };
};

test('replies load on request as plain text under their message', async () => {
  const pending = deferred();
  const view = await page({ ...THREAD, [REPLIES_URL]: () => pending.promise });
  await openMessages(view);
  const { button, list } = thread(view);
  assert.equal(view.$('message-results').children[1].querySelector('button'), null);
  assert.equal(view.$('message-results').children[0].textContent, 'root 답글 미리보기');
  assert.equal(button.type, 'button');
  assert.equal(list.hidden, true);
  button.click();
  await settle();
  assert.equal(button.disabled, true);
  pending.resolve({ body: { items: [{ text: 'first' }, { text: '<i>second</i>' }] } });
  await settle();
  assert.equal(button.disabled, false);
  assert.equal(list.hidden, false);
  assert.deepEqual([...list.children].map((li) => li.textContent), ['first', '<i>second</i>']);
  assert.equal(list.querySelectorAll('i').length, 0);
  assert.equal(view.status(), '답글 2개를 불러왔습니다. 첫 페이지에서 최대 20개를 표시합니다.');
});

test('reloading replies replaces them and hides an empty list', async () => {
  const items = [{ text: 'first' }];
  const view = await page({ ...THREAD, [REPLIES_URL]: () => ({ body: { items: [...items] } }) });
  await openMessages(view);
  const { button, list } = thread(view);
  for (let i = 0; i < 2; i++) { button.click(); await settle(); }
  assert.equal(list.children.length, 1);
  items.pop();
  button.click();
  await settle();
  assert.equal(list.children.length, 0);
  assert.equal(list.hidden, true);
});

test('a failed reply reload hides the old replies and shows the error', async () => {
  let response = { body: { items: [{ text: 'first' }] } };
  const view = await page({ ...THREAD, [REPLIES_URL]: () => response });
  await openMessages(view);
  const { button, list } = thread(view);
  button.click();
  await settle();
  response = { status: 400, body: { error: 'Teams preview unavailable' } };
  button.click();
  await settle();
  assert.equal(view.status(), 'Teams preview unavailable');
  assert.equal(list.hidden, true);
  assert.equal(list.children.length, 0);
  assert.equal(button.disabled, false);
});

for (const outcome of [{ body: { items: [{ text: 'late' }] } }, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
  test('a reply result that arrives after a team change is ignored', async () => {
    const pending = deferred();
    const view = await page({ ...THREAD, [REPLIES_URL]: () => pending.promise });
    await openMessages(view);
    const { button, list } = thread(view);
    button.click();
    await settle();
    view.$('team').dispatchEvent(new view.window.Event('change'));
    const before = view.status();
    if (outcome instanceof Error) pending.reject(outcome); else pending.resolve(outcome);
    await settle();
    assert.equal(view.status(), before);
    assert.equal(list.children.length, 0);
    assert.equal(button.disabled, false);
  });
}

test('a message preview error keeps the panel hidden', async () => {
  const view = await page({ [MESSAGES_URL]: () => ({ status: 404, body: { error: 'Teams message preview disabled' } }) });
  await openMessages(view);
  assert.equal(view.status(), 'Teams message preview disabled');
  assert.equal(view.$('messages').hidden, true);
  await click(view, 'private-search');
  assert.equal(view.calls.at(-1).url, MESSAGES_URL);
});

test('changing the team clears channels and the message panel', async () => {
  const view = await page();
  await openMessages(view);
  view.$('team').dispatchEvent(new view.window.Event('change'));
  assert.equal(view.$('results').children.length, 0);
  assert.equal(view.$('messages').hidden, true);
  assert.equal(view.$('message-results').children.length, 0);
  assert.equal(view.document.getElementById('teams-message-channel').textContent, '');
  await click(view, 'private-search');
  assert.equal(view.calls.at(-1).url, MESSAGES_URL);
});

test('collect posts the team and channel and reports the count', async () => {
  const pending = deferred();
  const view = await page({ '/api/teams/private/collect': () => pending.promise });
  await openChannels(view);
  const collect = buttons(view)[1];
  collect.click();
  await settle();
  assert.equal(collect.disabled, true);
  const call = view.calls.at(-1);
  assert.equal(call.url, '/api/teams/private/collect');
  assert.deepEqual({ ...call.options, body: JSON.parse(call.options.body) }, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: { team: 'team-1', channel: 'chan-1' } });
  pending.resolve({ body: { count: 9 } });
  await settle();
  assert.equal(collect.disabled, false);
  assert.equal(view.status(), 'General에서 9개 비공개 메시지를 로컬에 수집했습니다. 메시지 미리보기에서 검색할 수 있습니다.');
});

test('collect shows the server error and re-enables the button', async () => {
  const view = await page({ '/api/teams/private/collect': () => ({ status: 400, body: { error: 'Private collection unavailable' } }) });
  await openChannels(view);
  const collect = buttons(view)[1];
  collect.click();
  await settle();
  assert.equal(view.status(), 'Private collection unavailable');
  assert.equal(collect.disabled, false);
});

test('search encodes the query and renders only teams.microsoft.com links', async () => {
  const pending = deferred();
  const view = await page({ [SEARCH('a%26b+c')]: () => pending.promise });
  await openMessages(view);
  view.$('private-query').value = 'a&b c';
  const button = view.$('private-search');
  button.click();
  await settle();
  assert.equal(button.disabled, true);
  assert.equal(view.$('message-results').children.length, 0);
  pending.resolve({ body: { items: ITEMS } });
  await settle();
  assert.equal(button.disabled, false);
  assert.deepEqual([...view.$('message-results').querySelectorAll('a')].map((a) => [a.textContent, a.href, a.rel]), [
    ['Good', ITEMS[0].url, 'noopener noreferrer'],
    ['<b>Second</b>', ITEMS[6].url, 'noopener noreferrer'],
  ]);
  assert.equal(view.$('message-results').children.length, 2);
  assert.equal(view.$('message-results').querySelectorAll('b').length, 0);
  assert.equal(view.status(), '7개 비공개 메시지를 찾았습니다.');
});

test('search shows the server error and re-enables the button', async () => {
  const view = await page({ [SEARCH('')]: () => ({ status: 400, body: { error: 'Private search unavailable' } }) });
  await openMessages(view);
  await click(view, 'private-search');
  assert.equal(view.status(), 'Private search unavailable');
  assert.equal(view.$('private-search').disabled, false);
  assert.equal(view.$('message-results').children.length, 0);
});

test('search does nothing before a channel preview', async () => {
  const view = await page();
  await click(view, 'private-search');
  assert.equal(view.calls.length, 1);
  assert.equal(view.$('private-search').disabled, false);
});

test('disconnect clears the team, channels and messages and rechecks the status', async () => {
  const state = { connected: true, messagesEnabled: true };
  const view = await page({ '/api/teams/disconnect': () => { state.connected = false; return { body: {} }; } }, state);
  await openMessages(view);
  await click(view, 'disconnect');
  assert.deepEqual(view.calls.slice(-2).map((call) => [call.url, call.options]), [['/api/teams/disconnect', { method: 'POST' }], ['/api/teams/status', undefined]]);
  assert.equal(view.$('team').options.length, 0);
  assert.equal(view.$('results').children.length, 0);
  assert.equal(view.$('messages').hidden, true);
  assert.equal(view.status(), 'Teams 미연결');
});

test('disconnect failure hides messages, keeps the channels and shows the error', async () => {
  const view = await page({ '/api/teams/disconnect': () => ({ status: 502, body: { error: 'Unable to disconnect' } }) });
  await openMessages(view);
  await click(view, 'disconnect');
  assert.equal(view.status(), 'Unable to disconnect');
  assert.equal(view.$('messages').hidden, true);
  assert.equal(view.$('results').children.length, 3);
  assert.equal(view.$('team').options.length, 2);
});

test('a connected recheck after disconnect keeps the team list', async () => {
  const view = await page({ '/api/teams/disconnect': () => ({ body: {} }) });
  await openChannels(view);
  await click(view, 'disconnect');
  assert.equal(view.$('team').options.length, 2);
  assert.equal(view.$('results').children.length, 3);
});

// Each action's result must be dropped once a newer action, a team change or a disconnect starts.
const ACTIONS = [
  ['team list', '/api/teams/list', async (view) => { view.$('load').click(); await settle(); }, { body: { items: TEAMS } }, (view) => view.$('team').options.length],
  ['channel list', CHANNELS_URL, async (view) => { await click(view, 'load'); view.$('channels').click(); await settle(); }, { body: { items: CHANNELS } }, (view) => view.$('results').children.length],
  ['message preview', MESSAGES_URL, async (view) => { await openChannels(view); buttons(view)[0].click(); await settle(); }, { body: { items: [{ text: 'late' }] } }, (view) => view.$('message-results').children.length + (view.$('messages').hidden ? 0 : 1)],
  ['private search', SEARCH(''), async (view) => { await openMessages(view); view.$('private-search').click(); await settle(); }, { body: { items: ITEMS } }, (view) => view.$('message-results').children.length],
];
for (const [action, path, start, success, rendered] of ACTIONS) {
  for (const outcome of [success, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
    for (const [cancel, interrupt] of [['disconnect', (view) => view.$('disconnect').click()], ['team change', (view) => view.$('team').dispatchEvent(new view.window.Event('change'))]]) {
      test(`${action} result that arrives after a ${cancel} is ignored`, async () => {
        const pending = deferred();
        // The setup steps never call the action's own route, so its first call is the one left pending.
        const view = await page({ [path]: () => pending.promise, '/api/teams/disconnect': () => ({ body: {} }) });
        await start(view);
        interrupt(view);
        await settle();
        const before = [view.status(), rendered(view)];
        if (outcome instanceof Error) pending.reject(outcome); else pending.resolve(outcome);
        await settle();
        assert.deepEqual([view.status(), rendered(view)], before);
      });
    }
  }
}

test('a newer channel request wins over an older one', async () => {
  const older = deferred();
  let calls = 0;
  const view = await page({ [CHANNELS_URL]: () => (++calls === 1 ? older.promise : { body: { items: [CHANNELS[1]] } }) });
  await click(view, 'load');
  view.$('channels').click();
  await click(view, 'channels');
  older.resolve({ body: { items: CHANNELS } });
  await settle();
  assert.deepEqual(view.texts('results'), ['Private']);
  assert.equal(view.status(), '1개 채널을 불러왔습니다.');
});

for (const outcome of [{ body: { count: 2 } }, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
  test('a collect result that arrives after disconnect does not change the status', async () => {
    const pending = deferred();
    const view = await page({ '/api/teams/private/collect': () => pending.promise, '/api/teams/disconnect': () => ({ body: {} }) });
    await openChannels(view);
    const collect = buttons(view)[1];
    collect.click();
    await settle();
    await click(view, 'disconnect');
    const before = view.status();
    if (outcome instanceof Error) pending.reject(outcome); else pending.resolve(outcome);
    await settle();
    assert.equal(view.status(), before);
    assert.equal(collect.disabled, false);
  });
}

test('channels have no message buttons when the status check failed', async () => {
  const view = await page({ '/api/teams/status': () => ({ status: 500, body: { error: 'x' } }) });
  await openChannels(view);
  assert.deepEqual(view.texts('results'), ['General', 'Private', 'Truthy']);
});

// The disconnect handler and a disconnected status check each advance the request counter; together they must not cancel out.
for (const [action, path, start, rendered] of [
  ['private search', SEARCH(''), async (view) => { await openMessages(view); view.$('private-search').click(); await settle(); }, (view) => view.$('message-results').children.length],
  ['channel list', CHANNELS_URL, async (view) => { await click(view, 'load'); view.$('channels').click(); await settle(); }, (view) => view.$('results').children.length],
]) {
  test(`a ${action} result older than disconnect and a disconnected recheck is ignored`, async () => {
    const pending = deferred();
    const state = { connected: true, messagesEnabled: true };
    const view = await page({ [path]: () => pending.promise, '/api/teams/disconnect': () => { state.connected = false; return { body: {} }; } }, state);
    await start(view);
    await click(view, 'disconnect');
    pending.resolve({ body: { items: action === 'private search' ? ITEMS : CHANNELS } });
    await settle();
    assert.equal(rendered(view), 0);
    assert.equal(view.status(), 'Teams 미연결');
  });
}

// Every action must move the request counter forward: one that moved it back would let a later action
// give an older pending search the current number again.
for (const [action, step] of [
  ['team change', (view) => view.$('team').dispatchEvent(new view.window.Event('change'))],
  ['team list', (view) => view.$('load').click()],
  ['channel list', (view) => view.$('channels').click()],
  ['message preview', (view) => buttons(view)[0].click()],
  ['private search', (view) => view.$('private-search').click()],
]) {
  test(`a ${action} keeps an older pending search from matching a later request`, async () => {
    const pending = deferred();
    const view = await page({ [SEARCH('')]: () => pending.promise });
    await openMessages(view);
    view.$('private-search').click();
    await settle();
    step(view);
    await settle();
    await click(view, action === 'team list' ? 'channels' : 'load');
    pending.resolve({ body: { items: ITEMS } });
    await settle();
    assert.equal(view.$('message-results').children.length, 0);
  });
}

test('a private search keeps an older pending team list from matching it', async () => {
  const pending = deferred();
  let calls = 0;
  const view = await page({ '/api/teams/list': () => (++calls === 1 ? { body: { items: TEAMS } } : pending.promise) });
  await openChannels(view);
  const preview = buttons(view)[0];
  view.$('load').click();
  await settle();
  // The channel list is gone now, but its preview button still works and selects the channel again.
  preview.click();
  await settle();
  await click(view, 'private-search');
  const before = view.status();
  pending.resolve({ body: { items: [TEAMS[1]] } });
  await settle();
  assert.equal(view.status(), before);
  assert.deepEqual([...view.$('team').options].map((option) => option.value), ['team-1', 'team-2']);
});
