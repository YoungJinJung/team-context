// Every mutant runs the command below, so a run limited to one script should also run only its tests.
// CI does that per script (UI_SCRIPT and UI_TESTS); a plain `npx stryker run` mutates every script against every test.
const script = process.env.UI_SCRIPT;
const tests = process.env.UI_TESTS ?? 'ui/tests/*.test.js';

export default {
  mutate: [script ? `ui/${script}.js` : 'ui/*.js'],
  testRunner: 'command',
  commandRunner: { command: `node --test ${tests}` },
  coverageAnalysis: 'off',
  concurrency: 4,
  reporters: ['clear-text', 'progress', 'html'],
  htmlReporter: { fileName: `reports/mutation/${script ?? 'ui'}.html` },
  thresholds: { high: 90, low: 90, break: 90 },
  ignorePatterns: ['/*', '!/ui', '!/index.html', '!/package.json'],
  disableTypeChecks: false,
};
