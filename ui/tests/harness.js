// Loads index.html's markup and one UI script into jsdom with a fake fetch, so tests never reach a real server.
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const root = path.join(__dirname, '..', '..');
const markup = fs.readFileSync(path.join(root, 'index.html'), 'utf8');

// `respond(url, options)` returns {status, body}, a promise of one, or throws to simulate a network failure.
function load(script, respond) {
  const dom = new JSDOM(markup, { url: 'http://127.0.0.1:8765/', runScripts: 'outside-only' });
  const window = dom.window;
  // Stryker selects the active mutant through process.env, which a jsdom window does not have.
  window.process = { env: { __STRYKER_ACTIVE_MUTANT__: process.env.__STRYKER_ACTIVE_MUTANT__ } };
  const calls = [];
  const assigned = [];
  window.fetch = async (url, options) => {
    // Copy into this realm so deepStrictEqual compares values, not the page's prototypes.
    calls.push({ url, options: options === undefined ? undefined : JSON.parse(JSON.stringify(options)) });
    const { status = 200, body = {} } = await respond(url, options);
    return { ok: status >= 200 && status < 300, status, json: async () => body };
  };
  // location.assign cannot be replaced on a jsdom window, so the script sees a recording stand-in.
  window.__location = { assign: (url) => assigned.push(url) };
  const source = fs.readFileSync(path.join(root, 'ui', script), 'utf8');
  window.eval(`(function (location) {\n${source}\n})(window.__location)`);
  return { window, document: window.document, calls, assigned };
}

// Lets every pending promise chain in the page finish.
const settle = () => new Promise((resolve) => setImmediate(resolve));

// A response the test resolves later, to check behavior while a request is in flight.
function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

module.exports = { load, settle, deferred };
