const $ = (s) => document.querySelector(s),
  main = $('#main'),
  dialog = $('dialog')
const esc = (x) =>
  String(x ?? '—').replace(
    /[<>&"']/g,
    (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;', "'": '&#39;' })[c],
  )
const fmt = (x, n = 2) => (!num(x) ? '—' : x.toLocaleString('en-US', { maximumFractionDigits: n }))
const bytes = (x) =>
  !num(x) ? '—' : x >= MiB ? fmt(x / MiB) + ' MiB' : x >= 1024 ? fmt(x / 1024) + ' KiB' : fmt(x) + ' B'
const pct = (n, d) => (d ? fmt((100 * n) / d, 1) + '%' : '—')
const colors = ['#3867e8', '#10aa91', '#8c67de', '#ed9541', '#e46581', '#389fce', '#a5933d']
const paths = {
  grid: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  list: 'M4 5h16M4 12h16M4 19h16',
  award: 'M7 13l-2 9 7-4 7 4-2-9 M19 8a7 7 0 1 1-14 0 7 7 0 1 1 14 0',
  box: 'M3 6l9-4 9 4v12l-9 4-9-4z M3 6l9 5 9-5M12 11v11',
  clock: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6v6l4 2',
  cpu: 'M5 5h14v14H5z M9 9h6v6H9z M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
  mem: 'M2 6h20v12H2z M6 10v4m4-4v4m4-4v4m4-4v4',
  chat: 'M3 4h18v13H9l-6 4z M7 9h10m-10 4h6',
  check: 'M21 12a9 9 0 1 1-9-9h3 M9 11l3 3 9-10',
  folder: 'M2 19V5h7l3 3h10v11z',
  compare: 'M4 20V9h5v11zM15 20V4h5v16z',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6',
}
const icon = (k) =>
  '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' +
  paths[k] +
  '"/></svg>'
const tabs = ['批次总览', '运行列表', '运行对比', '原生评分', '归档信息', '进程时间线'],
  icons = ['grid', 'list', 'compare', 'award', 'box', 'clock']
const names = {
  completed: '已完成',
  failed: '失败',
  pending: '未评分',
  blocked: '阻塞',
  unsupported: '不支持',
  selection_required: '多组评分',
  missing: '未启动',
  unavailable: '未找到',
  invalid: '来源不符',
  complete: '完整',
  incomplete: '不完整',
  ok: '成功',
  timeout: '超时',
}
const badge = (x) =>
  '<span class="badge ' +
  (['completed', 'complete', 'ok'].includes(x)
    ? 'good'
    : ['failed', 'timeout', 'incomplete', 'invalid'].includes(x)
      ? 'bad'
      : '') +
  '">' +
  esc(Object.hasOwn(names, x) ? names[x] : x) +
  '</span>'
const metrics = {
  wall: ['运行耗时', 's'],
  cpu: ['CPU 时间', 's'],
  cores: ['平均核数', '核'],
  peak: ['内核峰值', 'MiB'],
  mem: ['平均内存', 'MiB'],
  sampled: ['采样峰值', 'MiB'],
  memStart: ['起点内存', 'MiB'],
  memDelta: ['内存净变化', 'MiB'],
  memRange: ['内存极差', 'MiB'],
  localCalls: ['其他工具请求', ''],
  ...Object.fromEntries(Object.entries(phaseSpec).map(([k, [name]]) => [k + 'Ms', [name, 'ms']])),
  serverSamples: ['B 采样点', ''],
  serverWall: ['B 观测窗口', 's'],
  serverBusy: ['B 整机 CPU', '%'],
  serverMem: ['B 已用峰值', 'MiB'],
  serverRxBytes: ['B 接收', 'B'],
  serverTxBytes: ['B 发送', 'B'],
  rounds: ['模型轮次', ''],
  requests: ['请求', ''],
  first: ['首内容均值', 'ms'],
  p95: ['首内容 P95', 'ms'],
  tokens: ['已知 Token', ''],
  cost: ['估算费用', 'USD'],
  tools: ['工具调用', ''],
  feedback: ['有反馈', ''],
  modelBytes: ['模型通信', 'B'],
  toolBytes: ['工具通信', 'B'],
  observer: ['观察组 CPU', 'ms'],
  samples: ['采样点', ''],
  missed: ['漏采', ''],
  dropped: ['丢弃', ''],
}
const metric = (r, k) => (k.endsWith('Bytes') ? bytes(r[k]) : fmt(r[k], k === 'cost' ? 6 : 2))
const rowName = (r) => r.harness + ' · ' + r.workload + ' · ' + r.case_id.split('-')[0]
const tag = (s, cls = '') => '<span class="badge ' + cls + '">' + esc(s) + '</span>'
const scoreNames = { one: '1 分', zero: '0 分', other: '其他分数', none: '无分数' }
const scoreStatus = (r) => (r.selected ? tag('已完成') : badge(r.evaluation))
function scoreBadge(r, clickable = false) {
  const text = num(r.value) ? String(r.value) : '—'
  const cls = 'points ' + scoreBand(r.value)
  const label = num(r.value) ? text + ' 分' : '无数值评分'
  if (!clickable || !r.run_id) return '<span class="' + cls + '">' + text + '</span>'
  const title = esc(rowName(r) + ' · ' + label + ' · 查看任务与评分')
  return (
    '<button class="' +
    cls +
    '" data-act="grade" data-v="' +
    r.id +
    '" title="' +
    title +
    '" aria-label="' +
    title +
    '">' +
    text +
    '</button>'
  )
}
const btn = (t, action, value = '', cls = '') =>
  '<button class="' + cls + '" data-act="' + action + '" data-v="' + esc(value) + '">' + t + '</button>'
const select = (key, options, current, label) =>
  '<select aria-label="' +
  esc(label || key) +
  '" data-key="' +
  key +
  '">' +
  options
    .map(
      ([v, t]) =>
        '<option value="' +
        esc(v) +
        '" ' +
        (String(current) === String(v) ? 'selected' : '') +
        '>' +
        esc(t) +
        '</option>',
    )
    .join('') +
  '</select>'
const panel = (t, body, extra = '', cls = '') =>
  '<section class="' +
  cls +
  '"><div class="row heading"><h2>' +
  t +
  '</h2><div class="push row">' +
  extra +
  '</div></div>' +
  body +
  '</section>'
const hint = (t) => '<p class="hint">' + t + '</p>',
  empty = (t) => '<div class="empty">' + t + '</div>'
const kv = (obj) =>
  '<dl>' +
  Object.entries(obj)
    .map(([k, v]) => '<div><dt>' + esc(k) + '</dt><dd>' + esc(v) + '</dd></div>')
    .join('') +
  '</dl>'
const pre = (x) => '<pre>' + esc(typeof x === 'string' ? x : JSON.stringify(x, null, 2)) + '</pre>'
const table = (head, rows, cls = '') =>
  '<div class="scroll ' +
  cls +
  '"><table><thead><tr>' +
  head.map((x) => '<th>' + x + '</th>').join('') +
  '</tr></thead><tbody>' +
  rows.join('') +
  '</tbody></table>' +
  (rows.length ? '' : empty('暂无匹配记录')) +
  '</div>'
const tr = (cells, id) =>
  '<tr ' +
  (id != null ? 'tabindex="0" data-act="run" data-v="' + id + '"' : '') +
  '>' +
  cells.map((x) => '<td>' + x + '</td>').join('') +
  '</tr>'
const kpis = (items) =>
  '<div class="kpis">' +
  items
    .map(
      ([title, val, unit, sub, key], i) =>
        '<section style="--tone:' +
        colors[[0, 1, 2, 3, 5][i % 5]] +
        '"><div class="row"><i>' +
        icon(key) +
        '</i>' +
        title +
        '</div><strong>' +
        val +
        '</strong> <small>' +
        unit +
        '</small><footer>' +
        sub +
        '</footer></section>',
    )
    .join('') +
  '</div>'
let batches = [],
  batch,
  files = new Map(),
  warnings = [],
  state,
  filtered = [],
  charts = [],
  plots = [],
  serial = 0,
  detailData,
  expanded = [],
  compareData = new Map(),
  backY = 0
const initial = () => ({
  page: 0,
  tab: 0,
  h: '',
  w: '',
  q: '',
  status: '',
  band: '',
  sort: 'case_id',
  desc: false,
  group: 'harness',
  metric: 'wall',
  agg: 'mean',
  columns: 0,
  offset: 0,
  chosen: new Set(),
  raw: 0,
  lifeView: 'process',
  side: 'edge',
})
const hs = () => batch.harnesses ??= uniq(batch.rows.map((r) => r.harness)),
  color = (h) => colors[hs().indexOf(h) % colors.length]
const dot = (h) => '<span class="dot" style="background:' + color(h) + '"></span>' + esc(h)
const good = (r) => r.execution_status === 'completed',
  complete = (r) => r.collection_complete === true
const statuses = {
  done: ['执行完成', good],
  fail: ['执行异常', (r) => r.run_id && !good(r)],
  missing: ['未启动 / 缺失', (r) => !r.run_id],
  incomplete: ['采集未完整', (r) => r.run_id && !complete(r)],
  issue: ['读取异常', (r) => r.issues.length || r.invalid],
  score: ['已评分', (r) => r.selected],
  pending: ['无有效评分', (r) => !r.selected],
}
function filterScope() {
  const s = state
  return batch.rows.filter(
    (r) =>
      (!s.h || r.harness === s.h) &&
      (!s.w || r.workload === s.w) &&
      (!s.status || statuses[s.status][1](r)) &&
      [r.case_id, r.run_id, r.task_id, r.harness, r.workload].some((x) =>
        String(x ?? '')
          .toLowerCase()
          .includes(s.q.trim().toLowerCase()),
      ),
  )
}
function filterScores(rows) {
  const s = state
  return rows
    .filter((r) => !s.band || scoreBand(r.value) === s.band)
    .sort((a, b) => {
      const x = a[s.sort],
        y = b[s.sort]
      if (x == null || y == null) return (x == null) - (y == null)
      return (
        (s.desc ? -1 : 1) *
        (num(x) && num(y) ? x - y : String(x).localeCompare(String(y), 'en', { numeric: true }))
      )
    })
}
function chart(option, click, height = 246, link = false) {
  const id = 'plot' + plots.length
  plots.push({ id, option, click, link })
  return '<div class="plot" id="' + id + '" style="height:' + height + 'px"></div>'
}
const axis = {
  axisLine: { show: false },
  axisTick: { show: false },
  axisLabel: { color: '#667890', fontSize: 11 },
  splitLine: { lineStyle: { color: '#e9eef5', type: 'dashed' } },
}
function mount(html) {
  charts.forEach((x) => x.dispose())
  charts = []
  main.innerHTML = html
  for (const { id, option, click, link } of plots) {
    const el = $('#' + id)
    if (!el) continue
    const c = echarts.init(el)
    charts.push(c)
    if (link) c.group = 'time'
    c.setOption({
      animation: false,
      color: colors,
      textStyle: { fontFamily: 'Segoe UI, Microsoft YaHei, sans-serif' },
      ...option,
      tooltip: { renderMode: 'richText', confine: true, ...option.tooltip },
    })
    if (click) c.on('click', click)
    c.on('dblclick', () => c.dispatchAction({ type: 'dataZoom', start: 0, end: 100 }))
  }
  if (plots.some((p) => p.link)) echarts.connect('time')
}
window.onresize = () => charts.forEach((x) => x.resize())
function scoreFilters(scoreScope) {
  const counts = scoreCounts(scoreScope)
  const buttons = Object.entries({ '': scoreScope.length, ...counts }).map(
    ([key, count]) =>
      '<button class="' +
      key +
      '" data-act="band" data-v="' +
      key +
      '" aria-pressed="' +
      (state.band === key) +
      '">' +
      (key ? '<i></i>' + scoreNames[key] : '全部') +
      ' <b>' +
      count +
      ' 条</b></button>',
  )
  const strip = Object.entries(counts).map(
    ([key, count]) =>
      '<i class="' +
      key +
      '" style="flex:' +
      count +
      '" title="' +
      scoreNames[key] +
      ' · ' +
      count +
      '"></i>',
  )
  return (
    '<div class="row score-filters" role="group" aria-label="按原生得分筛选">' +
    icon('award') +
    '得分' +
    buttons.join('') +
    '<div class="score-strip">' +
    strip.join('') +
    '</div>' +
    '<span class="muted" title="1 分记录数除以有数值得分的记录数">1 分占比 ' +
    pct(counts.one, scoreScope.length - counts.none) +
    '</span></div>'
  )
}
function metricStatus() {
  if (batch.demo || (batch.extraReady && batch.sampleReady)) return ''
  const actions = batch.coreReady && !batch.loading
    ? (batch.sampleReady ? '' : btn('加载采样、生命周期与工具', 'metrics', 'sample')) +
      (batch.extraReady ? '' : btn('加载全批模型与 B 端统计', 'metrics', 'extra'))
    : ''
  return '<div class="row hint"><span id="metricStatus" role="status">' +
    (batch.loading || (actions ? '基础指标已就绪。其余统计按需读取。' :
      '正在核对活动运行并读取基础指标…')) + '</span>' + actions + '</div>'
}
async function refreshMetrics(b, group = 'core') {
  if (b.demo || b.loading || b[group + 'Ready']) return
  const current = () => batches.includes(b)
  const label = {
    core: '正在核对运行并读取耗时、CPU 与峰值内存',
    sample: '正在读取资源采样、生命周期与工具',
    extra: '正在读取模型请求与 B 端统计',
  }[group]
  b.loading = label + '…'
  if (group !== 'core') render()
  try {
    await loadMetrics(b, group, (done, total) => {
      if (done % 10 && done !== total) return
      b.loading = label + '　' + done + ' / ' + total
      if (batch === b && $('#metricStatus')) $('#metricStatus').textContent = b.loading
    }, current)
    b[group + 'Ready'] = true
  } finally {
    b.loading = ''
    if (batch === b && state.run == null && $('#loading').hidden) {
      const input = document.activeElement
      const pos = input?.id === 'query' ? input.selectionStart : null
      render()
      if (pos != null && $('#query')) {
        $('#query').focus({ preventScroll: true })
        $('#query').setSelectionRange(pos, pos)
      }
    }
  }
}
function pageHeader(scoreScope) {
  const s = state,
    p = batch.plan,
    mode = p.mode === 'fixed_sse' ? '固定 SSE · 仅链路验证' : p.mode || '未载入计划'
  const title =
    '<div class="row title"><h1>' +
    tabs[s.page] +
    '</h1>' +
    tag(batch.demo ? '演示 · 合成数据' : mode, batch.demo || p.mode === 'fixed_sse' ? 'warn' : '') +
    '<span class="muted">' +
    esc(p.model || '') +
    '　' +
    hs().length +
    ' Harness　' +
    uniq(batch.rows.map((r) => r.workload)).length +
    ' Workload</span><div class="row push muted">批次 ' +
    select(
      'batch',
      batches.map((b, i) => [i, b.name]),
      batches.indexOf(batch),
    ) +
    '</div></div>' + metricStatus()
  if ([2, 4].includes(s.page)) return title
  return (
    title +
    '<div class="row filters"><label>' +
    icon('search') +
    '<input placeholder="搜索任务、运行 ID 或名称    /" value="' +
    esc(s.q) +
    '" id="query"></label>' +
    select('h', [['', '全部 Harness'], ...hs().map((h) => [h, h])], s.h) +
    select('w', [['', '全部 Workload'], ...uniq(batch.rows.map((r) => r.workload)).map((w) => [w, w])], s.w) +
    select('status', [['', '全部状态'], ...Object.entries(statuses).map(([k, [v]]) => [k, v])], s.status) +
    btn('重置', 'reset') +
    '<span class="push muted">已选范围　<b>' +
    filtered.length +
    '</b> / ' +
    batch.rows.length +
    ' 项</span></div>' +
    scoreFilters(scoreScope)
  )
}
function scoreMatrix(rows) {
  const workloads = uniq(rows.map((r) => r.workload))
  const groups = Object.groupBy(rows, (r) => JSON.stringify([r.harness, r.workload]))
  return table(
    ['Harness', ...workloads.map(esc)],
    uniq(rows.map((r) => r.harness)).map((h) =>
      tr([
        dot(h),
        ...workloads.map((w) => {
          const group = groups[JSON.stringify([h, w])]
          if (!group) return '—'
          if (group.length === 1) return scoreBadge(group[0], true)
          const labels = Object.entries(scoreCounts(group))
            .filter(([, count]) => count)
            .map(([key, count]) => {
              const label = scoreNames[key] + ' · ' + count + ' 条'
              return (
                '<span class="' +
                key +
                '" title="' +
                label +
                '" aria-label="' +
                label +
                '"><i></i>' +
                count +
                ' 条</span>'
              )
            })
          return btn(labels.join(''), 'cell', group[0].id, 'breakdown')
        }),
      ]),
    ),
    'score-grid',
  )
}
function overview() {
  const rows = filtered,
    peakKey = peakMetric(batch.rows),
    peakLabel = metrics[peakKey][0],
    n = rows.length,
    count = (f) => rows.filter(f).length,
    values = (k) => rows.map((r) => r[k]),
    mean = (k) => fmt(stats(values(k))),
    total = (k) => fmt(stats(values(k), 'sum'))
  const cards = kpis([
    [
      '执行完成',
      count(good),
      '/ ' + n,
      '采集完整 ' + count(complete) + '　已评分 ' + count((r) => r.selected),
      'check',
    ],
    ['平均运行耗时', mean('wall'), 's', 'P95　' + fmt(stats(values('wall'), 'p95')) + ' s', 'clock'],
    ['平均 CPU 时间', mean('cpu'), 's', '平均占用　' + mean('cores') + ' 核', 'cpu'],
    [
      '内存' + peakLabel,
      fmt(stats(values(peakKey), 'max')),
      'MiB',
      batch.demo || batch.sampleReady ? '平均内存　' + mean('mem') + ' MiB' : '平均内存需加载采样',
      'mem',
    ],
    !batch.demo && !batch.extraReady
      ? ['采样点', total('samples'), '个', '漏采 ' + total('missed') + '　丢弃 ' + total('dropped'), 'box']
      : [
      '模型请求',
      total('requests'),
      '次',
      '工具 ' + total('tools') + ' 次　已知 ' + total('tokens') + ' Token',
      'chat',
    ],
  ])
  if (!n) return cards
  const { group, metric: k, agg } = state
  const grouped = Object.entries(Object.groupBy(rows, (r) => r[group]))
    .map(([key, rs]) => ({
      key,
      n: rs.filter((r) => num(r[k])).length,
      v: stats(
        rs.map((r) => r[k]),
        agg,
      ),
    }))
    .filter((g) => g.n)
    .sort((a, b) => b.v - a.v)
  const options =
    select(
      'group',
      [
        ['harness', 'Harness'],
        ['workload', 'Workload'],
      ],
      group,
    ) +
    select(
      'metric',
      Object.entries(metrics).map(([k, [t]]) => [k, t]),
      k,
    ) +
    select(
      'agg',
      [
        ['mean', '均值'],
        ['median', '中位数'],
        ['p95', 'P95'],
        ['max', '最大值'],
      ],
      agg,
    )
  const bar = panel(
    '分组对比',
    grouped.length
      ? chart(
          {
            grid: { left: 8, right: 90, top: 10, bottom: 22, containLabel: true },
            xAxis: { ...axis, type: 'value' },
            yAxis: {
              ...axis,
              type: 'category',
              inverse: true,
              data: grouped.map((g) => g.key),
              splitLine: { show: false },
              axisLabel: { color: '#3c4b64', fontSize: 12 },
            },
            tooltip: {
              formatter: (p) =>
                p.name +
                ' · ' +
                grouped[p.dataIndex].n +
                ' 条有效值\n' +
                fmt(p.value, 6) +
                ' ' +
                metrics[k][1],
            },
            series: [
              {
                type: 'bar',
                barWidth: 15,
                showBackground: true,
                backgroundStyle: { color: '#f2f5fa', borderRadius: 4 },
                label: {
                  show: true,
                  position: 'right',
                  distance: 9,
                  color: '#354560',
                  formatter: (p) =>
                    metric({ [k]: p.value }, k) + (k.endsWith('Bytes') ? '' : ' ' + metrics[k][1]),
                },
                data: grouped.map((g, i) => ({
                  value: g.v,
                  itemStyle: {
                    color: group === 'harness' ? color(g.key) : colors[i % colors.length],
                    borderRadius: 4,
                  },
                })),
              },
            ],
          },
          (p) => change(group === 'harness' ? 'h' : 'w', p.name),
          Math.max(233, grouped.length * 31),
        )
      : empty('缺少有效数值'),
    options,
  )
  const xy = rows.filter((r) => num(r.wall) && num(r[peakKey]))
  const distribution = panel(
    '耗时与内存分布',
    xy.length
      ? chart(
          {
            legend: {
              bottom: 0,
              itemWidth: 9,
              itemHeight: 9,
              icon: 'circle',
              textStyle: { color: '#64748b' },
            },
            grid: { left: 55, top: 34, right: 54, bottom: 55 },
            xAxis: { ...axis, type: 'value', name: '耗时 s' },
            yAxis: { ...axis, type: 'value', name: peakLabel + ' MiB' },
            tooltip: {
              formatter: (p) =>
                rowName(batch.rows[p.value[2]]) +
                '\n' +
                fmt(p.value[0]) +
                ' s    ' +
                fmt(p.value[1]) +
                ' MiB',
            },
            series: uniq(xy.map((r) => r.harness)).map((h) => ({
              type: 'scatter',
              name: h,
              symbolSize: 12,
              itemStyle: { color: color(h), opacity: 0.85, borderColor: 'white', borderWidth: 1 },
              data: xy.filter((r) => r.harness === h).map((r) => [r.wall, r[peakKey], r.id]),
            })),
          },
          (p) => run(p.value[2]),
          233,
        )
      : empty('没有同时具备耗时和' + peakLabel + '的记录'),
    '<small>点击散点查看运行</small>',
  )
  const groups = Object.groupBy(rows, (r) => r.harness)
  const names = Object.keys(groups)
  const interactions = !batch.demo && !batch.sampleReady && !batch.extraReady ? '' : panel(
    '每次运行的平均交互次数',
    chart(
      {
        grid: { left: 8, right: 44, top: 32, bottom: 8, containLabel: true },
        legend: { right: 0, itemHeight: 9, itemWidth: 14 },
        tooltip: { trigger: 'axis', valueFormatter: (x) => fmt(x) + ' 次' },
        xAxis: { ...axis, type: 'value' },
        yAxis: { ...axis, type: 'category', inverse: true, data: names, splitLine: { show: false } },
        series: ['requests', 'tools'].map((k, i) => ({
          type: 'bar',
          name: i ? '工具调用' : '模型请求',
          barMaxWidth: 11,
          itemStyle: { borderRadius: [0, 4, 4, 0] },
          label: { show: true, position: 'right', formatter: (p) => fmt(p.value, 1) },
          data: names.map((h) => stats(groups[h].map((r) => r[k]))),
        })),
      },
      (p) => change('h', p.name),
      Math.max(243, names.length * 34 + 48),
    ),
    '<small>按 Harness 分组</small>',
  )
  const scores = panel('得分矩阵', scoreMatrix(rows), '<small>点击得分查看明细</small>')
  return (
    cards +
    pair(bar, distribution) +
    (interactions ? pair(interactions, scores) : scores) +
    hint(
      '统计包含筛选范围内有记录的失败项，缺失值不参与计算。点击条形可筛选分组。' +
        (peakKey === 'sampled' ? ' 内存卡片和散点图使用单题采样峰值，可能漏掉采样间隔内的尖峰。' : '') +
        (count((r) => r.missing) ? ' 部分请求缺少 Token 用量。' : ''),
    )
  )
}
const views = [
  ['核心指标', 'wall', 'cpu', 'peak', 'requests', 'tools'],
  ['计算与内存', 'wall', 'cpu', 'cores', 'peak', 'sampled', 'mem'],
  ['内存变化', 'memStart', 'memDelta', 'memRange', 'sampled', 'localCalls'],
  ['生命周期', ...Object.keys(phaseSpec).map((k) => k + 'Ms')],
  ['B 端整机', 'serverWall', 'serverSamples', 'serverBusy', 'serverMem', 'serverRxBytes', 'serverTxBytes'],
  ['模型与工具', 'rounds', 'requests', 'first', 'p95', 'tokens', 'cost', 'tools', 'feedback'],
  ['通信与采集', 'modelBytes', 'toolBytes', 'samples', 'missed', 'dropped', 'observer'],
]
function list(scores = false) {
  const s = state,
    rows = filtered,
    columns = scores
      ? []
      : views[s.columns].slice(1).map((k) => (s.columns === 0 && k === 'peak' ? peakMetric(batch.rows) : k))
  const sort = (k, t) => btn(t + (s.sort === k ? (s.desc ? ' ↓' : ' ↑') : ' ↕'), 'sort', k, 'sort')
  const head = [
    '',
    sort('harness', 'Harness'),
    sort('workload', 'Workload'),
    sort('task_id', '任务 ID'),
    sort('trial', 'Trial'),
    sort('execution_status', '执行'),
    '采集',
    ...columns.map((k) => sort(k, metrics[k].filter(Boolean).join(' / '))),
    ...(scores ? ['报告数'] : []),
    sort('evaluation', '评分'),
    sort('value', '得分'),
  ]
  const page = rows.slice(s.offset, s.offset + 50)
  const max = stats(
    rows.map((r) => r.wall),
    'max',
  )
  return panel(
    (scores ? '评分记录' : '运行明细') + ' <small>' + rows.length + '</small>',
    table(
      head,
      page.map((r) =>
        tr(
          [
            r.run_id
              ? '<input type="checkbox" aria-label="加入对比" data-check="' +
                r.id +
                '" ' +
                (s.chosen.has(r.id) ? 'checked' : '') +
                '>'
              : '',
            dot(r.harness),
            esc(r.workload),
            '<span class="clip" title="' + esc(r.task_id) + '">' + esc(r.task_id) + '</span>',
            esc(r.trial),
            badge(r.execution_status),
            badge(r.collection_status) + (r.issues.length || r.invalid ? ' ⚠' : ''),
            ...columns.map((k) =>
              k === 'wall'
                ? '<span class="bar" style="--w:' +
                  (div(r.wall, max) || 0) * 100 +
                  '%">' +
                  metric(r, k) +
                  '</span>'
                : metric(r, k),
            ),
            ...(scores ? [r.reports.length] : []),
            scoreStatus(r),
            scoreBadge(r, true),
          ],
          r.id,
        ),
      ),
      'run-table',
    ) +
      '<div class="row pager"><small>勾选运行加入对比 · 点击行打开详情 · 点击得分查看评分依据</small><div class="push row">' +
      (s.offset ? btn('上一页', 'offset', -50) : '') +
      fmt(s.offset + (rows.length ? 1 : 0)) +
      ' – ' +
      Math.min(rows.length, s.offset + 50) +
      ' / ' +
      rows.length +
      (s.offset + 50 < rows.length ? btn('下一页', 'offset', 50) : '') +
      '</div></div>',
    (scores
      ? ''
      : select(
          'columns',
          views.map(([t], i) => [i, t]),
          s.columns,
        )) + btn('运行对比 (' + s.chosen.size + ')', 'page', 2, 'primary'),
  )
}
function matrix() {
  const { metric: k, agg } = state
  const ws = uniq(filtered.map((r) => r.workload))
  const groups = Object.groupBy(filtered, (r) => JSON.stringify([r.harness, r.workload]))
  const values = Object.values(groups).map((rs) =>
    stats(
      rs.map((r) => r[k]),
      agg,
    ),
  )
  const max = stats(values, 'max')
  return panel(
    'Harness × Workload',
    hint('点击单元格查看对应运行。底色越深表示数值越大，括号内为有效记录数。') +
      table(
        ['Harness', ...ws.map(esc)],
        uniq(filtered.map((r) => r.harness)).map((h) =>
          tr([
            dot(h),
            ...ws.map((w) => {
              const rs = groups[JSON.stringify([h, w])]
              if (!rs) return '—'
              const v = rs.map((r) => r[k]).filter(num),
                value = stats(v, agg)
              return (
                '<div style="background:rgba(56,103,232,' +
                (0.04 + 0.24 * (div(value, max) || 0)) +
                ');padding:8px;border-radius:5px">' +
                btn(metric({ [k]: value }, k) + ' (' + v.length + ')', 'cell', rs[0].id, 'link') +
                '</div>'
              )
            }),
          ]),
        ),
      ),
    select(
      'metric',
      Object.entries(metrics).map(([k, [t, u]]) => [k, t + ' ' + u]),
      k,
    ) +
      select(
        'agg',
        [
          ['mean', '均值'],
          ['median', '中位数'],
          ['p95', 'P95'],
          ['max', '最大值'],
        ],
        agg,
      ),
  )
}
function info() {
  const p = batch.plan
  return (
    panel(
      '实验配置',
      kv({
        '批次 ID': batch.id,
        部署: p.deployment,
        模式: p.mode,
        模型: p.model,
        采样器: p.sampler,
        生命周期: p.lifecycle,
        'A 端文件隔离': p.harness_filesystem ?? '未声明',
        采集档: p.collection?.edge_profile,
        '核心间隔 ms': p.collection?.harness_interval_ms,
        '明细间隔 ms': p.collection?.detail_interval_ms,
        'B 端间隔 ms': p.collection?.server_metrics ? p.collection.server_interval_ms : null,
        '采集开销目标 %': p.collection?.overhead_limit_pct,
        计划项: p.count,
        未计入的历史尝试: batch.unused,
        开销已验证: batch.rows.filter((r) => r.overhead_verified).length,
        标记可正式测量: batch.rows.filter((r) => r.measurement_eligible).length,
      }) +
        fold('批次计划', p) +
        fold('活动索引', batch.index),
    ) +
    panel(
      '读取诊断',
      hint('这里只显示已读取的文件和来源检查结果。未逐项检查原始文件和历史尝试，正式归档复核与测量资格请以 edge-report 为准。') +
        pre(
          [
            ...warnings,
            ...batch.rows.flatMap((r) =>
              [...r.issues, ...(r.invalid ? ['评分来源不符 × ' + r.invalid] : [])].map(
                (t) => r.case_id + ' · ' + t,
              ),
            ),
          ].join('\n') || '未发现读取异常',
        ),
    )
  )
}
function scoring() {
  const reports = filtered.filter((r) => r.selected)
  return (
    panel(
      '评分覆盖',
      kv({
        有效评分: reports.length,
        有多组评分: filtered.filter((r) => r.evaluation === 'selection_required').length,
        需要模型判定: filtered.filter((r) => r.requires_llm_judge).length,
        来源不符: sum(filtered.map((r) => r.invalid || 0)),
      }) +
        hint(
          '完成表示评测器返回了结果。原生值依次取 reward、average_points 或 score，不跨任务合并。多组评分可进入单题选择。',
        ),
    ) +
    list(true) +
    panel(
      '批次原生汇总',
      hint('以下报告保留上游汇总的原始范围，不随本页筛选变化。') +
        (batch.aggregates
          .map((a) => fold([a.harness, a.workload, a.split, a.status].join(' · '), a))
          .join('') || empty('未载入批次汇总')),
    )
  )
}
function render() {
  if (!detailData) releaseFrames()
  serial++
  plots = []
  expanded = []
  const scope = filterScope()
  filtered = filterScores(scope)
  if (state.offset >= filtered.length) state.offset = 0
  $('#nav').innerHTML = tabs
    .map((t, i) =>
      btn(
        icon(icons[i]) + t + (i === 2 && state.chosen.size ? ' (' + state.chosen.size + ')' : ''),
        'page',
        i,
        state.page === i ? 'active' : '',
      ),
    )
    .join('')
  $('#add').hidden = !!batch.demo
  if (state.run != null) {
    drawDetail()
    return
  }
  const content = [
    () => batch.demo || batch.coreReady ? overview() + list() + matrix() : list(),
    () => list(),
    comparison,
    scoring,
    info,
    processOverview,
  ]
  mount(pageHeader(scope) + content[state.page]())
}
function change(key, v) {
  if (key === 'batch') {
    batch = batches[+v]
    refreshMetrics(batch)
    state = initial()
    activeProcess = null
    compareData.clear()
  } else state[key] = v
  state.offset = 0
  render()
}
function modal(t, html) {
  $('dialog h2').textContent = t
  $('article').innerHTML = typeof html === 'function' ? html() : html
  dialog.showModal()
  $('article').scrollTop = 0
}
function busy(msg) {
  $('#loading').hidden = !msg
  $('#loading').textContent = msg
}
async function loadArchive(entries, append) {
  busy('正在识别 Edge v7 归档…')
  try {
    const next = new Map(append ? files : [])
    for (const [path, f] of entries)
      if ((/\.jsonl?$/.test(path) || framePath.test(path)) && !path.split('/').some((s) => s.startsWith('.')))
        next.set(path, f)
    const scoresOnly = append && !entries.some(([path]) =>
      /\/(plan|result)\.json$/.test(path) && !path.endsWith('/native/result.json'))
    const result = await indexFiles(next, busy, scoresOnly ? batches : [])
    if (!result.batches.length)
      throw Error('没有找到 v7 计划或运行。请选择包含 plan.json 的批次，或运行和 scores 的共同父目录。')
    const id = append ? batch?.id : null
    batches = result.batches
    warnings = result.issues
    files = next
    batch = batches.find((b) => b.id === id) || batches[0]
    state = initial()
    activeProcess = null
    compareData.clear()
    detailData = null
    render()
    scrollTo(0, 0)
    refreshMetrics(batch)
  } catch (e) {
    modal('无法打开目录', pre(e.message))
  } finally {
    busy('')
  }
}
// Stop at batch roots. Nested case folders and their files are never enumerated.
async function collectDirectories(roots, items) {
  let queue = roots.map((dir) => [dir, dir.name + '/'])
  while (queue.length) {
    const next = []
    await pool(queue, async ([dir, path]) => {
      const plan = await child(dir, 'plan.json')
      if (plan) {
        items.push([path + 'plan.json', { root: dir, text: () => plan.text() }])
        const index = await child(dir, 'batch.jsonl')
        if (index) items.push([path + 'batch.jsonl', index])
        return
      }
      const children = []
      for await (const entry of dir.values()) {
        if (safeName(entry.name)) children.push(entry)
      }
      const names = new Set(children.map((entry) => entry.name))
      if (names.has('report.json') || (names.has('result.json') && dir.name !== 'native')) {
        const keys = names.has('report.json') ? ['report.json', 'source.json'] : ['result.json']
        for (const name of keys) {
          const file = await child(dir, name)
          if (file) items.push([path + name, { directory: dir, text: () => file.text() }])
        }
        return
      }
      for (const entry of children)
        if (entry.kind === 'directory') next.push([entry, path + entry.name + '/'])
    })
    queue = next
  }
}
async function openDirectories(roots, append) {
  busy('正在定位批次与评分…')
  try {
    const items = []
    await collectDirectories(roots, items)
    await loadArchive(items, append)
  } catch (e) {
    modal('目录读取失败', pre(e.message))
  } finally {
    busy('')
  }
}
async function walk(entry, items) {
  if (entry.isFile) {
    if (!/\.jsonl?$/.test(entry.name) && !framePath.test(entry.fullPath)) return
    const file = await new Promise((y, n) => entry.file(y, n))
    items.push([entry.fullPath.slice(1), file])
    return
  }
  const reader = entry.createReader()
  for (;;) {
    const list = await new Promise((y, n) => reader.readEntries(y, n))
    if (!list.length) return
    for (const e of list) if (!e.name.startsWith('.')) await walk(e, items)
  }
}
function start() {
  $('#open').innerHTML = icon('folder') + '打开目录'
  $('#help').onclick = () =>
    modal(
      '使用指南',
      `<h3>01　打开本地数据</h3><p>大批次建议直接选择含 plan.json 的批次，按需追加 scores。耗时、CPU 与峰值内存在后台读取，采样、工具、模型与 B 端统计可手动加载。支持直接拖入多个目录。打开目录会替换当前工作区。所有数据只在本页读取。</p>
 <h3>02　从总体到单题</h3><p>按 / 搜索，点击对比条形筛选，点击散点或表格行打开运行。勾选多条运行后进入对比。详情中可用 ← → 切换，Esc 返回。拖动图表底部滑块缩放，双击重置。</p>
 <h3>03　查看得分</h3><p>绿色为 1 分，红色为 0 分，橙色为其他分数，灰色表示无数值得分。点击顶部分数筛选，再次点击取消。矩阵单条显示得分，多条显示各颜色的记录数。点击得分查看评分依据，点击记录数打开对应列表。各任务计分规则可能不同。</p>
 <h3>04　理解数据</h3><p>每次只汇总一个批次。缺失显示 —，有效零值保留。平均内存按有效覆盖时长加权，CPU 核数由 CPU 时间除以运行耗时得到。时间曲线以各端本地时钟为准。模型首内容包含正文或工具增量。固定 SSE 只用于链路验证。</p>` +
        btn('打开演示数据', 'demo'),
    )
  $('#close').onclick = () => dialog.close()
  let append = false
  for (const id of ['open', 'add'])
    $('#' + id).onclick = async () => {
      append = id === 'add'
      if (!window.showDirectoryPicker) return $('#picker').click()
      try {
        const dir = await window.showDirectoryPicker({ mode: 'read' })
        await openDirectories([dir], append)
      } catch (e) {
        if (e.name !== 'AbortError') $('#picker').click()
      }
    }
  $('#picker').onchange = (e) => {
    loadArchive(
      [...e.target.files].map((f) => [f.webkitRelativePath, f]),
      append,
    )
    e.target.value = ''
  }
  document.ondragover = (e) => e.preventDefault()
  document.ondrop = async (e) => {
    e.preventDefault()
    if (!$('#loading').hidden) return
    busy('正在扫描目录…')
    const items = []
    try {
      const dropped = [...e.dataTransfer.items].filter((i) => i.kind === 'file')
      const handles = dropped.map((i) => i.getAsFileSystemHandle?.())
      const entries = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry()).filter(Boolean)
      const roots = await Promise.all(handles).catch(() => [])
      if (roots.length && roots.every((root) => root?.kind === 'directory'))
        return await openDirectories(roots, false)
      for (const entry of entries)
        await walk(entry, items)
      await loadArchive(items, false)
    } catch (e) {
      busy('')
      modal('目录读取失败', pre(e.message))
    }
  }
  document.onchange = (e) => {
    const t = e.target,
      k = t.dataset.key
    if (k === 'lifeRun') {
      run(+t.value, 10)
    } else if (k === 'scoreGroup') {
      score(batch.rows[state.run], t.value)
      render()
    } else if (k) change(k, t.value)
    if (t.dataset.check != null) {
      const id = +t.dataset.check
      if (t.checked) state.chosen.add(id)
      else state.chosen.delete(id)
      const scroller = t.closest('.scroll'),
        { scrollLeft, scrollTop } = scroller
      render()
      const next = $('.run-table')
      if (next) {
        next.scrollTop = scrollTop
        next.scrollLeft = scrollLeft
      }
    }
  }
  document.oninput = (e) => {
    if (e.target.id === 'query' && !e.isComposing) {
      const pos = e.target.selectionStart
      change('q', e.target.value)
      $('#query').focus()
      $('#query').setSelectionRange(pos, pos)
    }
  }
  document.onclick = (e) => {
    const t = e.target.closest('[data-act]')
    if (!t || e.target.closest('input,select')) return
    const { act, v } = t.dataset
    switch (act) {
      case 'demo':
        dialog.close()
        demo()
        break
      case 'metrics':
        refreshMetrics(batch, v)
        break
      case 'run':
        run(+v)
        break
      case 'process':
        state.lifeView = 'process'
        run(+v, 10)
        break
      case 'lifeView':
        change('lifeView', v)
        break
      case 'serverTimeline':
        state.side = 'server'
        run(state.run, 9)
        break
      case 'side':
        change('side', v)
        break
      case 'grade':
        run(+v, 7)
        break
      case 'band':
        change('band', state.band === v ? '' : v)
        break
      case 'page':
        detailData = null
        state.run = null
        state.page = +v
        state.offset = 0
        render()
        scrollTo(0, 0)
        break
      case 'reset':
        Object.assign(state, { q: '', h: '', w: '', status: '', band: '', offset: 0 })
        render()
        break
      case 'cell': {
        const row = batch.rows[+v]
        Object.assign(state, { page: 1, h: row.harness, w: row.workload, offset: 0 })
        render()
        scrollTo(0, 0)
        break
      }
      case 'sort':
        state.desc = state.sort === v ? !state.desc : v in metrics
        change('sort', v)
        break
      case 'offset':
        state.offset += +v
        render()
        $('.run-table')?.parentElement.scrollIntoView()
        break
      case 'back':
        back()
        break
      case 'tab':
        run(state.run, +v)
        break
      case 'remove':
        state.chosen.delete(+v)
        render()
        break
      case 'clear':
        state.chosen.clear()
        render()
        break
      case 'requestFrame':
      case 'preview':
        gallery = act === 'requestFrame' ? requestFrames : observations
        previewFrame(+v)
        break
      case 'previous':
      case 'next':
        previewFrame(frameIndex + (act === 'next' ? 1 : -1))
        break
      case 'dismiss':
        preview.close()
        break
      case 'event':
        modal(...expanded[+v])
        break
    }
  }
  document.onkeydown = (e) => {
    if (preview.open) {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault()
        previewFrame(frameIndex + (e.key === 'ArrowLeft' ? -1 : 1))
      }
      return
    }
    if (dialog.open || !$('#loading').hidden || e.target.matches('input,select,textarea')) return
    if (e.key === 'Enter' && e.target.tagName === 'TR') e.target.click()
    if (e.key === '/' && $('#query')) {
      e.preventDefault()
      $('#query').focus()
    }
    if (state.run == null) return
    if (e.key === 'Escape') back()
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') move(e.key === 'ArrowLeft' ? -1 : 1)
  }
  const payload = $('#archive').textContent.trim()
  if (payload.startsWith('['))
    loadArchive(
      JSON.parse(payload).map(([p, b]) => [
        p,
        {
          ...(framePath.test(p) ? { png: b } : {}),
          size: (b.length * 3) / 4 - (b.endsWith('==') ? 2 : b.endsWith('=') ? 1 : 0),
          text: async () => new TextDecoder().decode(Uint8Array.from(atob(b), (c) => c.charCodeAt(0))),
        },
      ]),
    )
  else demo()
}
