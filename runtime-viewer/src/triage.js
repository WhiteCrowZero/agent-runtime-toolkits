// Keep batch navigation independent of the heavy sampling files.
let levelFilter = '',
  batchFilter = '',
  stepFilter = '关键步骤',
  generation = 0;
let recordSort = 'time_desc';
const recordFilters = {
  harness: '',
  workload: '',
  experiment: '',
  model: '',
  execution: '',
  validation: '',
  collection: '',
  from: '',
  to: '',
};
const brief = (x) => x.run || x.partial || x.preview;
function recordMeta(x) {
  return x.meta || brief(x) || {};
}
function recordTime(x) {
  const m = recordMeta(x),
    value = m.created || m.created_at_utc || brief(x)?.created;
  const parsed = Date.parse(value || '');
  return Number.isFinite(parsed) ? parsed : x.files?.['result.json']?.lastModified || 0;
}
function orderedRecords(items) {
  const copy = [...items];
  const key = recordSort.startsWith('name') ? 'name' : 'time',
    direction = recordSort.endsWith('desc') ? -1 : 1;
  return copy.sort((a, b) => {
    if (recordSort.startsWith('wall')) {
      const aWall = brief(a)?.wall,
        bWall = brief(b)?.wall;
      return num(aWall) && num(bWall) ? direction * (aWall - bWall) : Number(num(bWall)) - Number(num(aWall));
    }
    const av =
      key === 'time' ? recordTime(a) : (recordMeta(a).task || a.path.split('/').at(-1)).toLocaleLowerCase();
    const bv =
      key === 'time' ? recordTime(b) : (recordMeta(b).task || b.path.split('/').at(-1)).toLocaleLowerCase();
    const order =
      key === 'time'
        ? av - bv
        : String(av).localeCompare(String(bv), 'zh-CN', { numeric: true, sensitivity: 'base' });
    return direction * order || a.path.localeCompare(b.path, 'zh-CN', { numeric: true, sensitivity: 'base' });
  });
}
function optionValues(key) {
  const values = new Set(
    records
      .map((x) => recordMeta(x)[key])
      .filter((v) => v != null && String(v).trim())
      .map(String),
  );
  if (recordFilters[key]) values.add(recordFilters[key]);
  return [...values].sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true, sensitivity: 'base' }));
}
function filterLabel(key, value) {
  const labels = {
    harness: { 'mini-swe-agent': 'Mini-SWE-agent', pi: 'Pi', openhands: 'OpenHands' },
    workload: { 'terminal-bench-2.1': 'Terminal-Bench 2.1', 'swe-bench-lite': 'SWE-bench Lite' },
    execution: {
      completed: '执行完成',
      exited_error: '异常退出',
      launch_error: '启动失败',
      timeout: '超时',
      oom_killed: 'OOM',
      cancelled: '已取消',
      interrupted: '中断',
      not_started: '未开始',
    },
    validation: { passed: '通过', failed: '失败', not_run: '未验证', not_configured: '未配置' },
    collection: { complete: '完整', partial: '部分', error: '报错', not_run: '未运行' },
  };
  return labels[key]?.[value] || value;
}
function recordFilterOptions(key, label) {
  return (
    '<label>' +
    label +
    '<select data-record-filter="' +
    key +
    '"><option value="">不限制</option>' +
    optionValues(key)
      .map(
        (v) =>
          '<option value="' +
          esc(v) +
          '" ' +
          (recordFilters[key] === v ? 'selected' : '') +
          '>' +
          esc(filterLabel(key, v)) +
          '</option>',
      )
      .join('') +
    '</select></label>'
  );
}
const stateClass = (d) => (d?.level === 'bad' ? 'fault' : d?.level === 'warn' ? 'caution' : d ? 'clear' : '');
function matches(x) {
  const r = { ...brief(x), ...recordMeta(x) },
    d = brief(x)?.diagnosis;
  for (const key of ['harness', 'workload', 'experiment', 'model', 'execution', 'validation', 'collection'])
    if (recordFilters[key] && String(r[key] ?? '') !== recordFilters[key]) return false;
  const stamp = recordTime(x),
    from = recordFilters.from ? new Date(recordFilters.from + 'T00:00:00').getTime() : null;
  const to = recordFilters.to ? new Date(recordFilters.to + 'T23:59:59.999').getTime() : null;
  if ((from != null && stamp < from) || (to != null && stamp > to)) return false;
  return [
    x.path,
    label(x),
    r.id,
    r.batch,
    r.task,
    r.execution,
    r.harness,
    r.model,
    r.workload,
    r.experiment,
    d?.group,
    d?.why,
    ...(d?.evidence || []).map((a) => a.text),
  ]
    .join(' ')
    .toLowerCase()
    .includes($('#find').value.trim().toLowerCase());
}
let indexTimer;
function scheduleIndexUpdate() {
  if (indexTimer) return;
  indexTimer = setTimeout(() => {
    indexTimer = null;
    if (page === 6) render();
    else list();
  }, 150);
}
async function indexRuns(entries) {
  const queue = entries.filter((x) => !brief(x) && !x.indexing),
    ticket = generation;
  if (!queue.length) return;
  for (const x of queue) x.indexing = true;
  async function consume() {
    const worker = new Worker(url);
    try {
      while (queue.length && generation === ticket) {
        const x = queue.shift();
        try {
          x.preview = await new Promise((resolve, reject) => {
            worker.onmessage = ({ data }) => (data.error ? reject(Error(data.error)) : resolve(data.run));
            worker.onerror = (e) => reject(Error(e.message));
            worker.postMessage({ files: x.files, quick: true });
          });
        } catch (err) {
          x.problem = err.message;
        }
        x.indexing = false;
        if (ticket === generation) scheduleIndexUpdate();
      }
    } finally {
      worker.terminate();
    }
  }
  await Promise.all([consume(), consume()]);
}
let filtersOpen = false;
function resetFilters() {
  levelFilter = batchFilter = '';
  for (const key in recordFilters) recordFilters[key] = '';
  filtersOpen = false;
}
function matchesDiagnosis(x) {
  const d = brief(x)?.diagnosis;
  return (!levelFilter || levelFilter === d?.level) && (!batchFilter || batchFilter === d?.group);
}
function recordControlsPanel() {
  const fields =
    Object.entries({
      harness: 'Harness',
      workload: 'Workload',
      experiment: '实验',
      model: '模型',
      execution: '执行结果',
      validation: '验证结果',
      collection: '采集状态',
    })
      .map(([key, label]) => recordFilterOptions(key, label))
      .join('') +
    '<label>开始日期<input type="date" data-record-filter="from" value="' +
    esc(recordFilters.from) +
    '"></label>' +
    '<label>结束日期<input type="date" data-record-filter="to" value="' +
    esc(recordFilters.to) +
    '"></label>';
  return '<div class="archiveFilters">' + fields + '</div>';
}
function batchStats(entries) {
  const counts = ['ok', 'warn', 'bad'].map(
    (level) => entries.filter((x) => brief(x).diagnosis.level === level).length,
  );
  const portions = counts.map((count) => (100 * count) / (entries.length || 1));
  const ring = entries.length
    ? 'conic-gradient(#15b494 ' + portions[0] + '%,#f6ac44 0 ' + (portions[0] + portions[1]) + '%,#ef6877 0)'
    : '#e6e8ef';
  const legend = counts
    .map(
      (n, i) =>
        '<div><i class="dot ' +
        ['clear', 'caution', 'fault'][i] +
        '"></i>' +
        ['正常', '有提示', '异常'][i] +
        '<b>' +
        n +
        '</b></div>',
    )
    .join('');
  const harness = new Map();
  for (const x of entries) {
    const name = x.meta.harness || label(x);
    harness.set(name, (harness.get(name) || 0) + 1);
  }
  const ranking = [...harness].sort((a, b) => b[1] - a[1]).slice(0, 3);
  const values = entries
    .map((x) => brief(x).wall)
    .filter(num)
    .sort((a, b) => a - b);
  const mid = Math.floor(values.length / 2);
  const median = values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
  const bins = Array(18).fill(0),
    max = values.at(-1);
  for (const seconds of values)
    bins[Math.min(bins.length - 1, Math.max(0, Math.floor((seconds / (max || 1)) * bins.length)))]++;
  const histogram = bins
    .map(
      (n, i) =>
        '<i title="' +
        fmt((i * max) / bins.length, 1) +
        ' – ' +
        fmt(((i + 1) * max) / bins.length, 1) +
        ' s · ' +
        n +
        ' 条" style="height:' +
        Math.max(4, (n / Math.max(...bins, 1)) * 100) +
        '%"></i>',
    )
    .join('');
  return (
    '<section class="summaryStrip"><article><h2>运行状态</h2><div class="distribution"><div class="ring" style="background:' +
    ring +
    '"><b>' +
    entries.length +
    '</b></div><div class="legend">' +
    legend +
    '</div></div></article>' +
    '<article><h2>Harness 分布' +
    (harness.size > 3 ? ' · 前三项' : '') +
    '</h2>' +
    breakdown(
      ranking.map(([name, n], i) => [filterLabel('harness', name), n, (n / entries.length) * 100, colors[i]]),
    ) +
    '</article>' +
    '<article><h2>运行耗时 <small>中位数 ' +
    fmt(median, 1) +
    ' s</small></h2><div class="histogram">' +
    histogram +
    '</div><div class="flex"><small>0 s</small><span class="fill"></span><small>' +
    fmt(max, 1) +
    ' s</small></div></article></section>'
  );
}
function batchPage() {
  const ready = records.filter(brief),
    pending = records.some((x) => x.indexing);
  const entries = orderedRecords(ready.filter(matches));
  const groups = new Map();
  for (const x of entries) {
    const d = brief(x).diagnosis;
    if (!levelFilter || levelFilter === d.level) groups.set(d.group, (groups.get(d.group) || 0) + 1);
  }
  const visible = entries.filter(matchesDiagnosis);
  const tabs = [
    ['', '全部'],
    ['bad', '异常'],
    ['warn', '有提示'],
    ['ok', '正常'],
  ]
    .map(([k, name]) =>
      button(
        name + '  ' + entries.filter((x) => !k || brief(x).diagnosis.level === k).length,
        () => {
          levelFilter = k;
          batchFilter = '';
          render();
        },
        levelFilter === k ? 'active' : '',
      ),
    )
    .join('');
  const select =
    '<select aria-label="诊断原因" id="diagnosis"><option value="">全部原因</option>' +
    [...groups]
      .map(
        ([k, n]) =>
          '<option value="' +
          esc(k) +
          '" ' +
          (batchFilter === k ? 'selected' : '') +
          '>' +
          esc(k) +
          ' (' +
          n +
          ')</option>',
      )
      .join('') +
    '</select>';
  const sort =
    '<select aria-label="排序" data-record-filter="sort">' +
    [
      ['time_desc', '最新运行'],
      ['time_asc', '最早运行'],
      ['name_asc', '名称 A – Z'],
      ['name_desc', '名称 Z – A'],
      ['wall_desc', '耗时最长'],
      ['wall_asc', '耗时最短'],
    ]
      .map(
        ([v, n]) => '<option value="' + v + '" ' + (recordSort === v ? 'selected' : '') + '>' + n + '</option>',
      )
      .join('') +
    '</select>';
  const count = Object.values(recordFilters).filter(Boolean).length;
  const clear = () => {
    resetFilters();
    $('#find').value = '';
    render();
  };
  const rows = visible
    .map((x) => {
      const r = brief(x),
        d = r.diagnosis;
      const hint = [d.why, d.evidence[0]?.text].filter(Boolean).join(' · ');
      const m = r.trace || r;
      return (
        '<button class="batchRow" data-run="' +
        x.key +
        '"><span title="' +
        esc(x.path) +
        '"><b>' +
        esc(r.task || short(x)) +
        '</b><small>' +
        esc(runStamp(x)) +
        '</small></span>' +
        '<span>' +
        esc(filterLabel('harness', x.meta.harness || label(x))) +
        '</span>' +
        '<span title="' +
        esc(hint.slice(0, 600)) +
        '"><strong class="' +
        stateClass(d) +
        '"><i class="dot"></i>' +
        esc(d.group) +
        '</strong></span>' +
        '<span>' +
        badge(r.status) +
        '</span><span>' +
        scoreBadge(x.scores) +
        '</span>' +
        '<span>' +
        esc(m.model_request_count ?? r.requests?.length) +
        ' / ' +
        esc(m.tool_execution_count ?? r.tools?.length) +
        '</span>' +
        '<span class="duration">' +
        fmt(r.wall, 1) +
        ' s</span>' +
        icon('arrow', 15) +
        '</button>'
      );
    })
    .join('');
  return (
    '<div class="flex pageTitle"><h1>运行总览</h1><span class="muted">' +
    (pending ? '正在读取 ' + ready.length + ' / ' + records.length : '共 ' + records.length + ' 条记录') +
    '</span><span class="fill"></span>' +
    (levelFilter || batchFilter || count || $('#find').value ? button('重置筛选', clear) : '') +
    '<div id="searchSlot"></div>' +
    actionIcon(
      'filter',
      '筛选' + (count ? ' · ' + count : ''),
      () => {
        filtersOpen = !filtersOpen;
        render();
      },
      filtersOpen || count ? 'selected' : '',
    ) +
    '</div>' +
    (filtersOpen ? recordControlsPanel() : '') +
    batchStats(entries) +
    records
      .filter((x) => x.problem)
      .map((x) => message(x.path, esc(x.problem)))
      .join('') +
    '<div class="flex batchTools"><div class="tabs">' +
    tabs +
    '</div><span class="fill"></span>' +
    select +
    sort +
    '</div>' +
    (rows
      ? '<section class="batch"><div class="batchHead"><span>任务 / 运行时间</span><span>Harness</span><span>执行诊断</span><span>采集</span><span>独立评分</span><span>请求 / 工具</span><span class="duration">耗时</span></div>' +
        rows +
        '</section>'
      : empty(pending ? '正在读取轨迹…' : '无匹配记录，请调整筛选或搜索条件。'))
  );
}
function stepLabel(e) {
  return [e.turn != null ? '第 ' + e.turn + ' 轮' : null, phases[e.phase] || e.phase, e.request]
    .filter(Boolean)
    .join(' · ');
}
function evidenceRef(x) {
  const name = x.file + (x.line ? ' #' + x.line : '');
  return x.through
    ? button(name + '–' + x.through, () => raw(x.file, x.line, x.through, true))
    : ref(x.file, x.line, name);
}
function evidenceRow(x) {
  return '<div class="proof">' + evidenceRef(x) + '<code>' + esc(x.text) + '</code></div>';
}
function eventRef(e) {
  return ref('events.jsonl', e.line, '事件 #' + e.line);
}
function stepInterval(e) {
  return (
    fmt(e.a, 2) +
    ' s' +
    (e.open
      ? e.cutoff
        ? ' → 本地截停 ' + fmt(e.b, 2) + ' s（实际耗时未知）'
        : ' → 未记录结束'
      : ' → ' + fmt(e.b, 2) + ' s')
  );
}
function stepJump(e) {
  return button('定位时间轴', () => {
    $('dialog').close();
    go(1, [Math.max(0, e.a - 1), e.b + 1, e.line]);
  });
}
function finding(r) {
  const d = r.diagnosis,
    e = d.primary,
    items = d.evidence;
  const limits = [
    num(d.deadline) ? '任务时限 ' + d.deadline + ' s' : '',
    num(d.limit) ? '步数上限 ' + d.limit : '',
    d.exit ? 'Harness · ' + d.exit : '',
    num(d.code) ? '退出码 ' + d.code : '',
  ].filter(Boolean);
  const tail =
    num(d.tailStart) && num(d.end) && d.end > d.tailStart && e
      ? button('查看末段 ' + fmt(d.end - d.tailStart, 1) + ' s', () =>
          go(1, [Math.max(0, d.tailStart - 1), d.end, e.line]),
        )
      : '';
  const where = e
    ? '<div class="where">' +
      (r.execution === 'timeout' ? '最后记录　' : '') +
      esc(stepLabel(e)) +
      '　' +
      stepInterval(e) +
      '　' +
      eventRef(e) +
      '</div>'
    : '';
  const actions =
    tail + (e ? stepJump(e) : '') + (r.events && e ? button('查看详情', () => stepDialog(r, e), 'primary') : '');
  const links = ['config.resolved.json', 'native/stderr.log', 'native/stdout.log']
    .filter((k) => current.files[k]?.size)
    .map((k) => ref(k, null, k.split('/').at(-1)))
    .join('');
  const shown = d.level === 'ok' ? 0 : Math.min(items.length, 1);
  if (d.level === 'ok')
    return (
      '<details class="box"><summary>运行参数与日志 · ' +
      items.length +
      ' 条证据</summary><div class="flex hint">' +
      esc(limits.join('　·　')) +
      links +
      '</div>' +
      items.map(evidenceRow).join('') +
      '</details>'
    );
  return (
    '<section class="box finding ' +
    stateClass(d) +
    '"><div class="flex"><h2>' +
    esc(d.group) +
    '</h2><span class="fill"></span>' +
    actions +
    '</div>' +
    '<p class="why">' +
    esc(d.why) +
    '</p>' +
    where +
    items.slice(0, shown).map(evidenceRow).join('') +
    (d.next ? '<p class="next"><b>建议检查</b>　' + esc(d.next) + '</p>' : '') +
    '<details class="sources"><summary>运行参数与日志' +
    (items.length > shown ? ' · 另有 ' + (items.length - shown) + ' 条证据' : '') +
    '</summary>' +
    '<div class="flex hint">' +
    esc(limits.join('　·　')) +
    links +
    '</div>' +
    (r.data ? windowStats(r, e) : '') +
    items.slice(shown).map(evidenceRow).join('') +
    '</details></section>'
  );
}
function windowStats(r, e) {
  const d = r.diagnosis;
  if (!e || d.level !== 'bad') return '';
  const a = d.tailStart ?? e.a,
    b = num(d.tailStart) ? d.end : e.b;
  if (!num(b) || b <= a) return '';
  const items = [];
  for (const [scope, key, name] of [
    ['host', 'pss', '进程树 PSS'],
    ['container', 'memory', '容器内存'],
    ['container', 'cpu', '容器 CPU'],
  ]) {
    const s = r.data[scope];
    let peak;
    for (const p of s?.series[key] || []) if (p[0] >= a && p[0] <= b && (!peak || p[1] > peak[1])) peak = p;
    if (peak) items.push(ref(s.file, peak[2], name + ' ' + fmt(peak[1], 1) + ' ' + unit(key)));
  }
  return (
    '<div class="flex hint">区间采样峰值　' +
    fmt(a, 1) +
    '–' +
    fmt(b, 1) +
    ' s' +
    (items.join('') || '　无可用样本') +
    '　时间重叠不能证明因果</div>'
  );
}
function contextFor(r, e) {
  return e.request != null && r.contexts?.find((x) => x.request_id === e.request && x.turn_id === e.turn);
}
function toolDetails(row) {
  return factList([
    ['工具调用 ID', row.tool_call_id],
    ['命令 (B)', row.command_bytes],
    ['参数 (B)', row.argument_bytes],
    ['输出 (B)', row.combined_output_bytes],
    ['回执 (B)', row.observation_bytes],
    ['已确认截断 (B)', row.elided_bytes],
    ['执行前快照等待', num(row.before_wait_ns) ? fmt(row.before_wait_ns / 1e6) + ' ms' : null],
    ['执行后快照等待', num(row.after_wait_ns) ? fmt(row.after_wait_ns / 1e6) + ' ms' : null],
  ]);
}
function streamDetails(row, ctx) {
  const fields = [
    ['请求尝试', row.attempt],
    ['首个增量类型', row.first_content_event],
    ['停止原因', row.stop_reason],
    ['输入 tokens', row.prompt_tokens],
    ['输出 tokens', row.completion_tokens],
    ['推理 tokens', row.reasoning_tokens],
    ['缓存命中 tokens', row.cached_tokens],
    ['用量来源', row.usage_source],
    ['上下文 (B)', ctx?.context_bytes],
    ['工具定义 (B)', ctx?.tool_definition_bytes],
  ];
  for (const [label, key] of [
    ['首个有效增量', 'first_content_ns'],
    ['最后记录的增量', 'last_content_ns'],
  ]) {
    if (num(row[key])) fields.push([label, fmt(row[key] / 1e6) + ' ms']);
  }
  return factList(fields);
}
function factList(fields) {
  const rows = fields.filter(([, v]) => v != null && v !== '');
  return rows.length
    ? '<dl class="facts">' + rows.map(([k, v]) => '<dt>' + k + '</dt><dd>' + esc(v) + '</dd>').join('') + '</dl>'
    : '';
}
function stepContent(r, e, full = false, source = null) {
  const isTool = e.phase === 'tool_execute',
    row = (isTool ? r.tools : r.requests).find((x) => x.event_id === e.id);
  const code = num(e.code) ? '返回码 ' + e.code : '';
  const brief = [
    code,
    e.error,
    row?.tool,
    isTool ? null : row?.model,
    num(row?.total_tokens) ? row.total_tokens + ' tokens' : null,
  ]
    .filter(Boolean)
    .join(' · ');
  const text = (s, c) => (s ? '<pre class="' + c + '">' + esc(s) + '</pre>' : '');
  const output = row?.output;
  const stream = row && full ? (isTool ? toolDetails(row) : streamDetails(row, contextFor(r, e))) : '';
  const rawLink = row
    ? ref(
        isTool ? 'tool-calls.jsonl' : 'model-requests.jsonl',
        row.line,
        (isTool ? '工具' : '请求') + ' #' + row.line,
      )
    : '';
  const parent = e.parent && r.events.find((x) => x.id === e.parent);
  const context = full && !isTool && contextFor(r, e);
  return (
    '<article class="step ' +
    (e.bad ? 'problem' : '') +
    '"><div class="flex"><b>' +
    esc(stepLabel(e)) +
    '</b>' +
    (full ? badge(e.status) : inspectButton(r, e)) +
    '<small>' +
    stepInterval(e) +
    (!e.open ? '　·　' + fmt(e.b - e.a, 2) + ' s' : '') +
    '</small><span class="fill"></span>' +
    stepJump(e) +
    eventRef(e) +
    rawLink +
    '</div>' +
    '<div class="stepMeta">' +
    esc(brief) +
    '</div>' +
    errorContext(r, e, output, full) +
    stream +
    (full && parent && parent !== source
      ? '<div class="flex hint">上级事件　' +
        esc(stepLabel(parent)) +
        '　' +
        esc(parent.error || parent.status) +
        eventRef(parent) +
        '</div>'
      : '') +
    (context ? ref('context-snapshots.jsonl', context.line, '请求上下文 #' + context.line) : '') +
    (row?.command ? text(row.command, 'command') : isTool ? '<small>调用记录中没有命令正文</small>' : '') +
    (output
      ? '<details ' +
        (e.bad || full ? 'open' : '') +
        '><summary>工具输出片段</summary>' +
        text(output.text, 'output') +
        evidenceRef(output) +
        '</details>'
      : isTool
        ? '<small>　未关联到工具输出</small>'
        : '') +
    '</article>'
  );
}
function isProblem(e) {
  return (
    e.bad || tone(e.status) === 'bad' || !!e.error || (num(e.code) && e.code !== 0 && e.status !== 'submitted')
  );
}
function inspectButton(r, e, value) {
  if (!e) return esc(value);
  const bad = isProblem(e),
    text = value ?? tags[e.status] ?? e.status ?? '详情';
  const hint = e.error || (value == null && bad && e.line === r.diagnosis.primary?.line ? r.diagnosis.group : '');
  return button(
    text + (hint ? ' · ' + hint : '') + '　›',
    () => stepDialog(r, e),
    'inspect ' + (bad ? 'issue' : ''),
  );
}
// Only follow explicit event, tool or turn links. Never borrow a nearby error.
function relatedSteps(r, e) {
  const steps = r.diagnosis.steps;
  if (['model_request', 'tool_execute'].includes(e.phase)) return [e];
  if (e.phase === 'model_turn') {
    const direct = steps.filter((s) => s.phase === 'model_request' && e.id && s.parent === e.id);
    return direct.length
      ? direct
      : steps.filter((s) => s.phase === 'model_request' && !s.parent && e.turn != null && s.turn === e.turn);
  }
  if (['docker_exec', 'tool_dispatch'].includes(e.phase)) {
    const direct = steps.filter(
      (s) => s.phase === 'tool_execute' && ((s.id && s.id === e.parent) || (e.id && s.parent === e.id)),
    );
    if (direct.length) return direct;
    const byCall = steps.filter(
      (s) => s.phase === 'tool_execute' && e.call && e.call === s.call && e.turn === s.turn,
    );
    return byCall.length === 1 ? byCall : [];
  }
  return [];
}
function eventDetail(r, e, full) {
  const linked = relatedSteps(r, e),
    direct = linked[0] === e;
  const head = direct
    ? ''
    : '<div class="flex row"><b>' +
      esc(stepLabel(e)) +
      '</b>' +
      badge(e.status) +
      '<span>' +
      esc([e.error, num(e.code) ? '返回码 ' + e.code : null].filter(Boolean).join(' · ')) +
      '</span><small>' +
      stepInterval(e) +
      '</small>' +
      eventRef(e) +
      stepJump(e) +
      '</div>';
  const steps = linked.map((s) => stepContent(r, s, full, e)).join('');
  if (steps) return head + steps;
  if (e.phase === 'harness' && isProblem(e)) {
    return (
      head +
      '<p>' +
      esc(r.diagnosis.group) +
      '　' +
      esc(r.diagnosis.why) +
      '</p>' +
      r.diagnosis.evidence.slice(0, 4).map(evidenceRow).join('')
    );
  }
  return head + '<p class="hint">没有关联的请求或工具。点击事件行号可查看完整原始记录。</p>';
}
function stepDialog(r, e) {
  const rows = r.diagnosis.steps,
    linked = relatedSteps(r, e);
  const currentStep = linked.find(isProblem) || linked[0];
  const i = rows.findIndex((x) => x.line === currentStep?.line);
  const nav =
    i < 0
      ? ''
      : '<div class="flex dialogNav">' +
        (i ? button('← 上一步', () => stepDialog(r, rows[i - 1])) : '') +
        '<span class="fill"></span>' +
        (i + 1 < rows.length ? button('下一步 →', () => stepDialog(r, rows[i + 1])) : '') +
        '</div>';
  dialog((isProblem(e) ? '异常详情' : '事件详情') + ' · #' + e.line, eventDetail(r, e, true) + nav);
  $('dialog').scrollTop = 0;
}
function errorContext(r, e, output, full) {
  if (!isProblem(e)) return '';
  const d = r.diagnosis,
    terminal = e.line === d.primary?.line;
  if (output?.issue && !e.open)
    return '<div class="cause"><b>工具输出</b>　<code>' + esc(output.issue) + '</code></div>';
  if (terminal && (e.open || r.execution === 'exited_error')) {
    const proof = d.evidence.filter((x) => x.file !== 'events.jsonl' && x.file !== 'native/exit.json');
    const native = proof.filter((x) => ['native/events.jsonl', 'native/session.jsonl'].includes(x.file)).at(-1);
    const selected = [proof[0], native].filter((x, i, a) => x && a.indexOf(x) === i);
    const rest = proof.filter((x) => !selected.includes(x));
    return (
      '<div class="cause"><b>' +
      esc(d.group) +
      '</b>　' +
      esc(d.why) +
      '</div>' +
      selected.map(evidenceRow).join('') +
      (full && rest.length
        ? '<details><summary>更多日志证据</summary>' + rest.map(evidenceRow).join('') + '</details>'
        : '')
    );
  }
  if (e.phase === 'model_request') {
    const retries = d.evidence.filter((x) => x.text.startsWith('重试日志'));
    const follow = d.steps.find((x) => e.turn != null && x.turn === e.turn && x.phase === e.phase && x.a > e.a);
    return (
      (follow ? '<p>同轮后续请求　' + inspectButton(r, follow, follow.request) + '</p>' : '') +
      (retries.length
        ? '<p class="hint">本次运行另有重试日志，未按请求 ID 确认。</p>' + retries.map(evidenceRow).join('')
        : '<p class="hint">没有与此请求明确关联的异常原文。可核对事件和请求记录。</p>')
    );
  }
  return '';
}
function filterErrors(rows) {
  if (!rows.length) return '';
  const n = rows.filter((x) => isProblem(x.event || x)).length;
  return (
    '<label class="hint"><input type="checkbox" class="issuesOnly" ' +
    (n ? '' : 'disabled') +
    '> 只看异常 (' +
    n +
    ')</label>'
  );
}
view.addEventListener('change', (event) => {
  if (!event.target.matches('.issuesOnly')) return;
  const box = event.target.closest('.box');
  for (const row of box.querySelectorAll('tbody tr'))
    row.hidden = event.target.checked && !row.querySelector('.issue');
  const scroll = box.querySelector('.scroll');
  if (scroll) scroll.scrollTop = 0;
  const empty = event.target.checked && !box.querySelector('.issue');
  box.classList.toggle('noIssues', empty);
});
view.addEventListener('click', (event) => {
  if (event.target.closest('button,a,input,summary') || window.getSelection()?.toString()) return;
  event.target.closest('tbody tr,.trailRow:not(.trailHead)')?.querySelector('.inspect')?.click();
});
function trail(r) {
  const steps = r.diagnosis.steps;
  if (!steps.length) return '';
  const bad = steps.filter(isProblem);
  const show =
    stepFilter === '仅异常'
      ? bad
      : stepFilter === '全部'
        ? steps
        : steps.filter((e, i) => i >= steps.length - 3 || e === bad[0]);
  const controls = ['关键步骤', '仅异常', '全部']
    .map((k) =>
      button(
        k + (k === '仅异常' ? ' ' + bad.length : k === '全部' ? ' ' + steps.length : ''),
        () => {
          stepFilter = k;
          const pos = $('#trail').getBoundingClientRect().top;
          render();
          window.scrollBy(0, $('#trail').getBoundingClientRect().top - pos);
        },
        stepFilter === k ? 'active' : '',
      ),
    )
    .join('');
  const tools = new Map(r.tools.map((x) => [x.event_id, x]));
  const requests = new Map(r.requests.map((x) => [x.event_id, x]));
  const rows = show
    .map((e) => {
      const tool = tools.get(e.id);
      const request = requests.get(e.id);
      const info =
        tool?.output?.issue && isProblem(e)
          ? tool.output.issue
          : tool?.command ||
            tool?.tool ||
            (isProblem(e) && e.line === r.diagnosis.primary?.line ? r.diagnosis.evidence[0]?.text : null) ||
            (num(request?.total_tokens)
              ? fmt(request.total_tokens, 0) + ' tokens'
              : request?.model || e.error || '—');
      const duration = e.open ? '未结束' : fmt(e.b - e.a, 2) + ' s';
      return (
        '<div class="trailRow"><span class="muted">' +
        fmt(e.a, 2) +
        ' s</span><b>' +
        esc(stepLabel(e)) +
        '</b>' +
        '<code title="' +
        esc(info) +
        '">' +
        esc(info) +
        '</code><span class="duration">' +
        duration +
        '</span>' +
        inspectButton(r, e, tool?.returncode) +
        '</div>'
      );
    })
    .join('');
  return (
    '<div id="trail">' +
    box(
      '请求与工具调用',
      '<div class="trailRows">' +
        (rows
          ? '<div class="trailRow trailHead"><span>开始</span><span>步骤</span><span>摘要</span><span class="duration">耗时</span><span>状态 / 返回码</span></div>' +
            rows
          : empty('未发现异常步骤')) +
        '</div>',
      stepFilter === '关键步骤' ? '显示首个异常和最后三步，点击任一行查看详情。' : '',
      '<div class="tabs">' + controls + '</div>',
    ) +
    '</div>'
  );
}
