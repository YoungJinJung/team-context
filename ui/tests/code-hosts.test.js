// GitHub and GitLab share one page structure, so each test runs against both scripts.
const test = require('node:test');
const assert = require('node:assert/strict');
const { load, settle, deferred } = require('./harness');

const HOSTS = [
  { name: 'GitHub', id: 'github', origin: 'https://github.com', field: 'github-repository', param: 'repository', value: 'acme/app', noun: 'PR' },
  { name: 'GitLab', id: 'gitlab', origin: 'https://gitlab.com', field: 'gitlab-project', param: 'project', value: 'acme/app', noun: 'MR' },
];

for (const host of HOSTS) {
  const trusted = host.origin.slice('https://'.length);
  const url = (path) => `/api/${host.id}/${path}`;
  const searchUrl = (query) => `${url('private/search')}?${host.param}=acme%2Fapp&q=${query}`;
  const previewUrl = `${url('preview')}?${host.param}=acme%2Fapp`;
  const items = [
    { title: 'Good', url: `${host.origin}/acme/app/pull/1` },
    { title: 'Plain http', url: `http://${trusted}/acme/app/pull/2` },
    { title: 'Subdomain', url: `https://api.${trusted}/x` },
    { title: 'Lookalike', url: `${host.origin}.evil.example/x` },
    { title: 'Broken', url: 'not a url' },
    { title: 'Script', url: 'javascript:alert(1)' },
    { title: '<b>Second</b>', url: `${host.origin}/acme/app/pull/7` },
  ];
  const expected = [['Good', items[0].url, 'noopener noreferrer'], ['<b>Second</b>', items[6].url, 'noopener noreferrer']];

  function backend(overrides = {}, connected = true) {
    return (path, options) => {
      if (path in overrides) return overrides[path](path, options);
      if (path === url('status')) return { body: { connected, host: trusted } };
      throw new Error('unexpected ' + path);
    };
  }

  async function page(overrides, connected) {
    const view = load(`${host.id}.js`, backend(overrides, connected));
    await settle();
    view.$ = (id) => view.document.getElementById(`${host.id}-${id}`);
    view.status = () => view.$('status').textContent;
    view.links = () => [...view.$('results').querySelectorAll('a')].map((a) => [a.textContent, a.href, a.rel]);
    view.document.getElementById(host.field).value = host.value;
    return view;
  }

  // Fills the results list so a test can tell whether an action cleared it.
  function stale(view) {
    view.$('results').append(view.document.createElement('li'));
  }

  function submit(view) {
    const event = new view.window.Event('submit', { cancelable: true });
    view.$('preview').dispatchEvent(event);
    return event;
  }

  test(`${host.name} status shows the connected controls`, async () => {
    const view = await page();
    assert.equal(view.status(), `${host.name} 인증 완료`);
    assert.equal(view.$('connect').hidden, true);
    assert.equal(view.$('disconnect').hidden, false);
    assert.equal(view.$('preview').hidden, false);
    assert.deepEqual(view.calls.map((call) => call.url), [url('status')]);
  });

  test(`${host.name} status shows the disconnected controls`, async () => {
    const view = await page({}, false);
    assert.equal(view.status(), `${host.name} 미연결`);
    assert.equal(view.$('connect').hidden, false);
    assert.equal(view.$('disconnect').hidden, true);
    assert.equal(view.$('preview').hidden, true);
  });

  for (const failure of [() => ({ status: 500, body: { error: 'secret detail' } }), () => { throw new Error('offline'); }]) {
    test(`${host.name} status failure shows a fixed message`, async () => {
      const view = await page({ [url('status')]: failure });
      assert.equal(view.status(), '연결 상태를 확인할 수 없습니다.');
    });
  }

  test(`${host.name} connect redirects only to ${host.origin}`, async () => {
    const view = await page({ [url('start')]: () => ({ body: { url: `${host.origin}/login/oauth/authorize?state=x` } }) });
    view.$('connect').click();
    await settle();
    assert.deepEqual(view.calls[1], { url: url('start'), options: { method: 'POST' } });
    assert.deepEqual(view.assigned, [`${host.origin}/login/oauth/authorize?state=x`]);
  });

  for (const [target, message] of [[`${host.origin}.evil.example/authorize`, '인증 주소가 올바르지 않습니다.'], [`http://${trusted}/authorize`, '인증 주소가 올바르지 않습니다.'], ['not a url', 'Invalid URL']]) {
    test(`${host.name} connect refuses ${target}`, async () => {
      const view = await page({ [url('start')]: () => ({ body: { url: target } }) });
      view.$('connect').click();
      await settle();
      assert.deepEqual(view.assigned, []);
      assert.match(view.status(), new RegExp(message));
    });
  }

  test(`${host.name} trusts only the host the server is configured for`, async () => {
    const enterprise = 'https://code.example.com';
    let target = `${enterprise}/authorize`;
    const body = { items: [{ title: 'Ours', url: `${enterprise}/acme/app/1` }, { title: 'Port', url: `${enterprise}:8443/acme/app/1` }, items[0]] };
    const view = await page({
      [url('status')]: () => ({ body: { connected: true, host: 'code.example.com' } }),
      [url('start')]: () => ({ body: { url: target } }),
      [searchUrl('x')]: () => ({ body }),
      [previewUrl]: () => ({ body }),
    });
    view.$('connect').click();
    await settle();
    target = `${host.origin}/authorize`;
    view.$('connect').click();
    await settle();
    assert.deepEqual(view.assigned, [`${enterprise}/authorize`]);
    assert.equal(view.status(), '인증 주소가 올바르지 않습니다.');
    view.$('private-query').value = 'x';
    view.$('private-search').click();
    await settle();
    assert.deepEqual(view.links().map((link) => link[0]), ['Ours']);
    submit(view);
    await settle();
    assert.deepEqual(view.links().map((link) => link[0]), ['Ours']);
  });

  test(`${host.name} connect shows the server error`, async () => {
    const view = await page({ [url('start')]: () => ({ status: 503, body: { error: 'Set the client ID.' } }) });
    view.$('connect').click();
    await settle();
    assert.equal(view.status(), 'Set the client ID.');
    assert.deepEqual(view.assigned, []);
  });

  test(`${host.name} disconnect clears results and rechecks the status`, async () => {
    let connected = true;
    const view = await page({ [url('status')]: () => ({ body: { connected, host: trusted } }), [url('disconnect')]: () => { connected = false; return { body: {} }; } });
    stale(view);
    view.$('disconnect').click();
    await settle();
    assert.deepEqual(view.calls.slice(1).map((call) => [call.url, call.options]), [[url('disconnect'), { method: 'POST' }], [url('status'), undefined]]);
    assert.equal(view.$('results').children.length, 0);
    assert.equal(view.status(), `${host.name} 미연결`);
    assert.equal(view.$('preview').hidden, true);
  });

  test(`${host.name} disconnect failure keeps the results and shows the error`, async () => {
    const view = await page({ [url('disconnect')]: () => ({ status: 502, body: { error: 'Unable to disconnect' } }) });
    stale(view);
    view.$('disconnect').click();
    await settle();
    assert.equal(view.status(), 'Unable to disconnect');
    assert.equal(view.$('results').children.length, 1);
    assert.equal(view.calls.length, 2);
  });

  test(`${host.name} collect posts the field value and reports the count`, async () => {
    const pending = deferred();
    const view = await page({ [url('private/collect')]: () => pending.promise });
    stale(view);
    const button = view.$('private-collect');
    button.click();
    await settle();
    assert.equal(button.disabled, true);
    assert.equal(view.$('results').children.length, 0);
    const call = view.calls.at(-1);
    assert.equal(call.url, url('private/collect'));
    assert.deepEqual({ ...call.options, body: JSON.parse(call.options.body) }, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: { [host.param]: host.value } });
    pending.resolve({ body: { count: 4 } });
    await settle();
    assert.equal(button.disabled, false);
    assert.equal(view.status(), `4개 비공개 ${host.noun}을 로컬에 수집했습니다.`);
  });

  test(`${host.name} collect shows the server error and re-enables the button`, async () => {
    const view = await page({ [url('private/collect')]: () => ({ status: 400, body: { error: 'Private collection unavailable' } }) });
    view.$('private-collect').click();
    await settle();
    assert.equal(view.status(), 'Private collection unavailable');
    assert.equal(view.$('private-collect').disabled, false);
  });

  test(`${host.name} search encodes the query and renders only ${host.origin} links`, async () => {
    const pending = deferred();
    const view = await page({ [searchUrl('a%26b%20c')]: () => pending.promise });
    stale(view);
    view.$('private-query').value = 'a&b c';
    const button = view.$('private-search');
    button.click();
    await settle();
    assert.equal(button.disabled, true);
    assert.equal(view.$('results').children.length, 0);
    pending.resolve({ body: { items } });
    await settle();
    assert.equal(button.disabled, false);
    assert.deepEqual(view.links(), expected);
    assert.equal(view.$('results').children.length, 2);
    assert.equal(view.$('results').querySelectorAll('b').length, 0);
    assert.equal(view.status(), `7개 비공개 ${host.noun}을 찾았습니다.`);
  });

  test(`${host.name} search shows the server error and re-enables the button`, async () => {
    const view = await page({ [searchUrl('')]: () => ({ status: 400, body: { error: 'Private search unavailable' } }) });
    view.$('private-search').click();
    await settle();
    assert.equal(view.status(), 'Private search unavailable');
    assert.equal(view.$('private-search').disabled, false);
    assert.equal(view.$('results').children.length, 0);
  });

  test(`${host.name} preview submits without navigating and renders only ${host.origin} links`, async () => {
    const view = await page({ [previewUrl]: () => ({ body: { items } }) });
    stale(view);
    const event = submit(view);
    assert.equal(event.defaultPrevented, true);
    assert.equal(view.$('results').children.length, 0);
    await settle();
    assert.deepEqual(view.links(), expected);
    assert.equal(view.$('results').querySelectorAll('b').length, 0);
    assert.equal(view.status(), `7개 ${host.noun}을 불러왔습니다.`);
  });

  test(`${host.name} preview shows the server error`, async () => {
    const view = await page({ [previewUrl]: () => ({ status: 400, body: { error: `${host.name} preview unavailable` } }) });
    submit(view);
    await settle();
    assert.equal(view.status(), `${host.name} preview unavailable`);
    assert.equal(view.$('results').children.length, 0);
  });

  test(`${host.name} source file collection posts the trimmed folder`, async () => {
    const view = await page({ [url('files/collect')]: () => ({ body: { count: 12 } }) });
    view.$('folder').value = ' docs/guide ';
    view.$('files-collect').click();
    await settle();
    const call = view.calls.at(-1);
    assert.deepEqual({ ...call.options, body: JSON.parse(call.options.body) }, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: { [host.param]: host.value, folder: 'docs/guide' } });
    assert.equal(view.status(), '12개 소스 파일을 로컬에 수집했습니다.');
    assert.equal(view.$('files-collect').disabled, false);
  });

  test(`${host.name} source file search renders only ${host.origin} links`, async () => {
    const view = await page({ [searchUrl('a%26b').replace('/private/', '/files/')]: () => ({ body: { items } }) });
    view.$('private-query').value = 'a&b';
    view.$('files-search').click();
    await settle();
    assert.deepEqual(view.links(), expected);
    assert.equal(view.status(), '7개 소스 파일을 찾았습니다.');
    assert.equal(view.$('files-search').disabled, false);
  });

  // A response, error or network failure that arrives after disconnect must not render or change the status.
  const actions = [
    ['collect', url('private/collect'), (view) => view.$('private-collect').click(), { body: { count: 3 } }],
    ['search', searchUrl(''), (view) => view.$('private-search').click(), { body: { items } }],
    ['preview', previewUrl, (view) => submit(view), { body: { items } }],
  ];
  for (const [action, path, start, success] of actions) {
    for (const outcome of [success, { status: 400, body: { error: 'late error' } }, new Error('late network error')]) {
      test(`${host.name} ${action} result that arrives after disconnect is ignored`, async () => {
        const pending = deferred();
        const view = await page({ [path]: () => pending.promise, [url('disconnect')]: () => ({ body: {} }) });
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
  test(`${host.name} a response that lands between disconnect and the status recheck is ignored`, async () => {
    const search = deferred();
    const recheck = deferred();
    let calls = 0;
    const view = await page({
      [searchUrl('')]: () => search.promise,
      [url('disconnect')]: () => ({ body: {} }),
      [url('status')]: () => (++calls === 1 ? { body: { connected: true, host: trusted } } : recheck.promise),
    });
    view.$('private-search').click();
    view.$('disconnect').click();
    await settle();
    search.resolve({ body: { items } });
    await settle();
    assert.equal(view.$('results').children.length, 0);
    assert.equal(view.status(), `${host.name} 인증 완료`);
    recheck.resolve({ body: { connected: false, host: trusted } });
    await settle();
    assert.equal(view.status(), `${host.name} 미연결`);
  });

  test(`${host.name} a response older than both disconnect and the status recheck is ignored`, async () => {
    const search = deferred();
    let calls = 0;
    const view = await page({
      [searchUrl('')]: () => search.promise,
      [url('disconnect')]: () => ({ body: {} }),
      [url('status')]: () => ({ body: { connected: ++calls === 1, host: trusted } }),
    });
    view.$('private-search').click();
    view.$('disconnect').click();
    await settle();
    search.resolve({ body: { items } });
    await settle();
    assert.equal(view.$('results').children.length, 0);
  });

  test(`${host.name} a disconnected status recheck drops a request started before it`, async () => {
    const search = deferred();
    const recheck = deferred();
    let calls = 0;
    const view = await page({
      [searchUrl('')]: () => search.promise,
      [url('disconnect')]: () => ({ body: {} }),
      [url('status')]: () => (++calls === 1 ? { body: { connected: true, host: trusted } } : recheck.promise),
    });
    view.$('disconnect').click();
    await settle();
    view.$('private-search').click();
    await settle();
    stale(view);
    recheck.resolve({ body: { connected: false, host: trusted } });
    await settle();
    assert.equal(view.$('results').children.length, 0);
    search.resolve({ body: { items } });
    await settle();
    assert.equal(view.$('results').children.length, 0);
  });

  test(`${host.name} a connected status recheck keeps a request started after disconnect`, async () => {
    const search = deferred();
    const recheck = deferred();
    let calls = 0;
    const view = await page({
      [searchUrl('')]: () => search.promise,
      [url('disconnect')]: () => ({ body: {} }),
      [url('status')]: () => (++calls === 1 ? { body: { connected: true, host: trusted } } : recheck.promise),
    });
    view.$('disconnect').click();
    await settle();
    view.$('private-search').click();
    await settle();
    recheck.resolve({ body: { connected: true, host: trusted } });
    await settle();
    search.resolve({ body: { items } });
    await settle();
    assert.equal(view.$('results').children.length, 2);
  });
}
