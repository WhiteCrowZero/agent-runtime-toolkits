// Independent reports belong to runs, even when a run has several instances.
const scoreNames = ['report.json', 'source.json', 'ctrf.json'];
const reports = new Map();
let scoreGroups = new Map(),
  scoreFilter = '',
  scoreQuery = '';
const validRef = (s) =>
  typeof s === 'string' && /^[^/\\]+\/[^/\\]+$/.test(s) && !s.split('/').some((x) => x === '.' || x === '..');
function runReference(entry) {
  const m = entry.meta || {},
    parts = entry.path.split('/');
  const ref = [m.experiment || parts.at(-2), m.id || parts.at(-1)].join('/');
  return validRef(ref) ? ref : null;
}
function testRatio(report) {
  const s = report.summary;
  if (num(s?.tests) && num(s.passed)) return s.passed + ' / ' + s.tests;
  const suites = Object.values(report.tests_status || {}).filter(
    (x) => Array.isArray(x?.success) && Array.isArray(x?.failure),
  );
  if (!suites.length) return '—';
  const passed = suites.reduce((n, x) => n + x.success.length, 0);
  return passed + ' / ' + suites.reduce((n, x) => n + x.failure.length, passed);
}
async function readScores(entries) {
  const files = new Map(entries.filter(([path]) => scoreNames.includes(path.split('/').at(-1))));
  const rows = [];
  for (const [file, blob] of files) {
    if (!file.endsWith('/report.json') && file !== 'report.json') continue;
    const parts = file.split('/');
    parts.pop();
    const path = parts.join('/'),
      source = files.get(path + '/source.json');
    const inferred = parts.length >= 3 ? parts.slice(-3, -1).join('/') : null;
    let data = {},
      reference,
      problem = '';
    try {
      const value = JSON.parse(await blob.text());
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw Error();
      data = value;
    } catch {
      problem = 'report.json 无法解析';
    }
    // Other tools also produce report.json, e.g. in native trajectories.
    if (
      !source &&
      !parts.includes('scores') &&
      !['score_id', 'reward', 'resolved'].some((k) => k in data) &&
      !['passed', 'failed', 'error', 'unsupported', 'not_saved'].includes(data.status)
    )
      continue;
    try {
      reference = source ? JSON.parse(await source.text()).reference : data.reference || inferred;
      if (!validRef(reference)) throw Error();
      if (parts.at(-4) === 'scores' && reference !== inferred) throw Error();
    } catch {
      reference = null;
      problem = '运行引用缺失或与评分目录不一致，未关联运行';
    }
    const id = String(data.score_id || parts.at(-1) || file);
    let status =
      data.status ??
      (typeof data.resolved === 'boolean'
        ? data.resolved
          ? 'passed'
          : 'failed'
        : data.reward === 1
          ? 'passed'
          : data.reward === 0
            ? 'failed'
            : null);
    if (!['passed', 'failed', 'error', 'unsupported', 'not_saved'].includes(status)) {
      status = 'invalid';
      problem = problem || '评分状态无法识别';
    }
    const reward = ['passed', 'failed'].includes(status) && num(data.reward) ? data.reward : null;
    rows.push({
      path,
      reference,
      id,
      data,
      status,
      reward,
      problem,
      tests: testRatio(data),
      time: blob.lastModified || 0,
      ctrf: files.get(path + '/ctrf.json') || files.get(path + '/logs/ctrf.json'),
    });
  }
  return rows;
}
function linkScores(rows) {
  for (const row of rows) reports.set(JSON.stringify([row.reference || row.path, row.id]), row);
  const groups = new Map();
  function group(key, reference) {
    if (!groups.has(key)) groups.set(key, { reference, runs: [], history: [] });
    return groups.get(key);
  }
  for (const entry of records) {
    const ref = runReference(entry);
    entry.scores = group(ref || 'run:' + entry.path, ref);
    entry.scores.runs.push(entry);
  }
  for (const row of reports.values())
    group(row.reference || 'report:' + row.path, row.reference).history.push(row);
  for (const g of groups.values()) {
    g.history.sort((a, b) => b.time - a.time || b.id.localeCompare(a.id));
    g.last = g.history[0];
    g.task = g.runs[0]?.meta?.task || g.history.find((x) => x.data.task_id)?.data.task_id || '';
    g.harness = [...new Set(g.runs.map((x) => x.meta?.harness || x.instance).filter(Boolean))].join(', ');
    g.status = g.last?.status || 'unscored';
  }
  scoreGroups = groups;
}
function runScore(g) {
  return (
    scoreBadge(g, '独立评分 · ') +
    button(g.last ? '评分详情 · ' + g.history.length + ' 份' : '追加评分', () =>
      g.last ? scoreDetail(g) : chooseDirectory('scores'),
    )
  );
}
function scoreBadge(g, prefix = '') {
  return badge(g.status, prefix) + (g.last?.reward != null ? ' <b>' + esc(g.last.reward) + '</b>' : '');
}
function scoreLabel(g) {
  return g.task || g.reference?.split('/')[1] || g.last?.id || g.runs[0]?.path;
}
function scoreSearch() {
  const query = scoreQuery.trim().toLowerCase();
  return [...scoreGroups.values()].filter(
    (g) =>
      !query ||
      [g.reference, g.task, g.harness, ...g.history.map((x) => x.id)].join(' ').toLowerCase().includes(query),
  );
}
function scoreMatch(g, key) {
  if (key === 'repeat') return g.history.length > 1;
  if (key === 'orphan') return !g.runs.length;
  if (key === 'other') return ['error', 'unsupported', 'invalid', 'not_saved'].includes(g.status);
  return !key || g.status === key;
}
function scorePage() {
  const pool = scoreSearch(),
    shown = pool.filter((g) => scoreMatch(g, scoreFilter));

  const count = (key) => pool.filter((g) => scoreMatch(g, key)).length;
  const passed = count('passed'),
    failed = count('failed');
  const filters = [
    ['', '全部'],
    ['passed', '通过'],
    ['failed', '未通过'],
    ['other', '无有效分数'],
    ['unscored', '无报告'],
    ['repeat', '多次评分'],
    ['orphan', '未关联运行'],
  ];
  const tabs = filters
    .map(([k, name]) =>
      button(
        name + ' ' + count(k),
        () => {
          scoreFilter = k;
          render();
        },
        'diagnosisTag ' + (scoreFilter === k ? 'active' : ''),
      ),
    )
    .join('');
  const rows = shown
    .map((g) => {
      const m = g.runs[0]?.meta,
        last = g.last;
      return (
        '<div class="scoreRow"><div><b>' +
        esc(scoreLabel(g)) +
        '</b><small>' +
        esc(g.reference || '缺少运行引用') +
        '</small></div>' +
        '<div>' +
        esc(g.harness || '—') +
        '<small>' +
        esc(m ? tags[m.execution] || m.execution : '未导入运行') +
        '</small></div>' +
        '<div>' +
        scoreBadge(g) +
        '</div><span>' +
        esc(last?.tests) +
        '</span><div class="scoreActions">' +
        button(g.history.length > 1 ? g.history.length + ' 次评分' : '查看详情', () => scoreDetail(g)) +
        (g.runs.length ? button('运行 →', () => openRun(g.runs[0])) : '') +
        '</div></div>'
      );
    })
    .join('');
  return (
    '<div class="flex pageTitle"><h1>独立评分</h1><span class="muted">' +
    reports.size +
    ' 份报告</span><span class="fill"></span>' +
    '<div id="searchSlot"></div>' +
    button('＋ 添加运行', () => chooseDirectory('runs'), '') +
    button('＋ 添加评分', () => chooseDirectory('scores'), '') +
    '</div>' +
    cards([
      ['运行记录', pool.length],
      ['通过', passed],
      ['未通过', failed],
      ['通过率', passed + failed ? pct(passed / (passed + failed)) : '—'],
      ['无报告', count('unscored')],
    ]) +
    '<div class="diagnosisTags">' +
    tabs +
    '</div>' +
    '<p class="hint">按实验与运行 ID 合并。每次运行取修改时间最新的报告，通过率只计通过和未通过。点击详情可核对历次评分。</p>' +
    (rows
      ? '<section class="scoreTable"><div class="scoreRow scoreHead"><span>任务 / 运行引用</span><span>Harness / 执行</span><span>评分 / 得分</span><span>通过 / 测试</span><span>查看</span></div>' +
        rows +
        '</section>'
      : empty('没有匹配记录，请调整筛选或搜索条件。'))
  );
}
function suiteDetails(report) {
  const suites = Object.entries(report.tests_status || {}).filter(
    ([, v]) => Array.isArray(v?.success) && Array.isArray(v?.failure),
  );
  if (!suites.length) return '';
  return (
    '<details><summary>测试明细</summary>' +
    suites
      .map(
        ([name, v]) =>
          '<h3>' +
          esc(name) +
          '</h3>' +
          [
            ['failed', v.failure],
            ['passed', v.success],
          ]
            .map(([status, tests]) =>
              tests.map((test) => '<p>' + badge(status) + ' ' + esc(test) + '</p>').join(''),
            )
            .join(''),
      )
      .join('') +
    '</details>'
  );
}
function scoreDetail(g) {
  const meta = g.runs[0]?.meta;
  const links = g.runs
    .map((x) =>
      button('查看运行 · ' + label(x), () => {
        $('dialog').close();
        openRun(x);
      }),
    )
    .join('');
  const run = meta
    ? '<div class="flex">' +
      badge(meta.execution, '执行 · ') +
      badge(meta.validation, '归档验证 · ') +
      (num(meta.reward) ? '归档得分 ' + esc(meta.reward) : '') +
      links +
      '</div>'
    : '<p>未加载对应运行，可追加运行目录。</p>';
  const history = g.history
    .map((row, i) => {
      const d = row.data;
      const error = row.problem || d.error;
      return (
        '<details class="scoreReport" ' +
        (i ? '' : 'open') +
        '><summary>' +
        badge(row.status) +
        '　得分 ' +
        esc(row.reward) +
        '　测试通过 ' +
        esc(row.tests) +
        '　' +
        esc(row.time ? new Date(row.time).toLocaleString('zh-CN') : '') +
        '</summary>' +
        '<p class="hint">' +
        esc(row.path) +
        '/report.json</p>' +
        (error ? '<pre>' + esc(Array.isArray(error) ? error.join('\n') : error) + '</pre>' : '') +
        (row.ctrf
          ? '<details data-tests="' + i + '"><summary>测试明细</summary><div></div></details>'
          : suiteDetails(d)) +
        '<details><summary>report.json</summary><pre>' +
        esc(JSON.stringify(d, null, 2)) +
        '</pre></details></details>'
      );
    })
    .join('');
  dialog(
    '评分详情',
    '<div class="scoreDetail"><h3>' +
      esc(scoreLabel(g)) +
      '</h3><p class="hint">' +
      esc(g.reference) +
      '</p>' +
      run +
      (history || empty('未加载独立评分报告')) +
      '</div>',
  );
  for (const el of $('#db').querySelectorAll('[data-tests]'))
    el.ontoggle = async () => {
      if (!el.open) return;
      el.ontoggle = null;
      const target = el.querySelector('div');
      try {
        const tests = JSON.parse(await g.history[el.dataset.tests].ctrf.text()).results.tests;
        target.innerHTML =
          tests
            .map(
              (t) =>
                '<p>' +
                badge(t.status) +
                ' ' +
                esc(t.name) +
                '</p>' +
                (t.message ? '<pre>' + esc(t.message) + '</pre>' : ''),
            )
            .join('') || '无测试记录';
      } catch {
        target.textContent = 'ctrf.json 无法解析';
      }
    };
}
function scoreSummary(g) {
  return {
    reference: g.reference,
    task_id: g.task,
    harness: g.harness,
    scores: g.history.map((r) => ({
      score_id: r.id,
      status: r.status,
      reward: r.reward,
      tests: r.tests,
      modified_ms: r.time,
      problem: r.problem,
    })),
  };
}
