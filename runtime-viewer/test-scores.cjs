// Node.js 22+, synthetic data only.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInThisContext } = require('node:vm');
const { test, beforeEach } = require('node:test');
global.num = Number.isFinite;
global.records = [];
runInThisContext(readFileSync(__dirname + '/src/scores.js', 'utf8'));
const file = (path, data, lastModified = 1) => [
  path,
  new File([typeof data === 'string' ? data : JSON.stringify(data)], 'file', { lastModified }),
];
const run = (experiment, id, instance = 'pi') => ({
  path: id,
  instance,
  meta: { experiment, id, task: 'example', validation: 'not_run' },
});
beforeEach(() => {
  records.length = 0;
  reports.clear();
  linkScores([]);
});

test('reports alone, append runs, deduplicate and keep all attempts including errors', async () => {
  const input = [
    file('scores/e/r/old/report.json', { status: 'passed', reward: 1, summary: { passed: 3, tests: 3 } }),
    file('scores/e/r/new/report.json', { status: 'error', error: ['failed to start'] }, 5),
    file('scores/e/r/new/source.json', { reference: 'e/r' }),
    file('scores/e/r/old/logs/ctrf.json', {}),
  ];
  const rows = await readScores(input);
  linkScores(rows);
  assert.equal(scoreGroups.get('e/r').runs.length, 0);
  records.push(run('e', 'r'), run('e', 'r', 'mini'), run('other', 'r'));
  linkScores(rows);
  assert.equal(scoreGroups.size, 2);
  const g = records[0].scores;
  assert.equal(records[1].scores, g);
  assert.equal(g.history.length, 2);
  assert.equal(g.last.reward, null);
  assert.equal(g.last.status, 'error');
  assert.equal(g.history[1].tests, '3 / 3');
  assert.ok(g.history[1].ctrf);
  assert.equal(records[2].scores.status, 'unscored');
  assert.equal(scoreSummary(g).scores.length, 2);
});
test('partial folder with source, renamed root, zero reward and legacy report', async () => {
  records.push(run('e', 'a'), run('e', 'b'));
  linkScores([]);
  assert.equal(records[0].scores.status, 'unscored');
  linkScores(
    await readScores([
      file('report-id/source.json', { reference: 'e/a' }),
      file('report-id/report.json', {
        status: 'failed',
        reward: 0,
        tests_status: {
          FAIL_TO_PASS: { success: [], failure: ['a'] },
          PASS_TO_PASS: { success: ['b'], failure: [] },
        },
      }),
      file('copy/e/b/old/report.json', { resolved: true, reward: 1 }),
    ]),
  );
  assert.equal(records[0].scores.last.reward, 0);
  assert.equal(records[0].scores.last.tests, '1 / 2');
  assert.equal(records[1].scores.status, 'passed');
  assert.equal(records[0].meta.validation, 'not_run');
});
test('unrelated reports, inconsistent source and malformed data', async () => {
  records.push(run('e', 'r'), run('other', 'r'));
  linkScores(
    await readScores([
      file('other/report.json', { unrelated: true }),
      file('scores/e/r/s/source.json', { reference: 'other/r' }),
      file('scores/e/r/s/report.json', { status: 'failed', reward: 0 }),
      file('scores/e/broken/x/report.json', '{'),
      file('scores/e/u/y/report.json', { status: 'unsupported' }),
    ]),
  );
  assert.ok(records.every((r) => r.scores.status === 'unscored'));
  assert.equal(reports.size, 3);
  assert.equal(scoreGroups.get('e/broken').status, 'invalid');
  assert.equal(scoreGroups.get('e/u').last.reward, null);
  assert.ok([...reports.values()].some((x) => !x.reference && x.problem));
});
