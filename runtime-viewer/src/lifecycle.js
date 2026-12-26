// Keep only numeric series for the currently inspected process. Never retain
// process snapshots, model inputs, or other runs' full detail objects here.
let activeProcess
function processParts(rows) {
  const segments = []
  for (const r of rows) {
    const prev = segments.at(-1)?.at(-1)
    const last = prev?.life?.events.session_closed?.t_mono_ns
    const start = r.life?.events.previous?.t_mono_ns
    if (
      !prev ||
      r.sequence !== prev.sequence + 1 ||
      !num(last) ||
      start !== last ||
      prev.life.events.process_exit ||
      r.life.events.process_start
    )
      segments.push([])
    segments.at(-1).push(r)
  }
  return segments
}
function phaseRows(r) {
  if (!r.life) return []
  const { events, phases } = r.life
  return Object.entries(phaseSpec).flatMap(([key, [name, a, b, color]]) => {
    const first = events[key === 'shutdown' && !r.life.process_id ? 'task_done' : a],
      last = events[b]
    if (!num(first?.t_mono_ns) || !num(last?.t_mono_ns) || !num(phases[key]?.wall_ns)) return []
    return [{ key, name, color, first, last, wall: r[key + 'Ms'], cpu: div(phases[key].cpu_us, 1000) }]
  })
}
const signed = (x) => (num(x) ? (x > 0 ? '+' : '') + fmt(x, 3) : '—')
const stageTime = (x) => (!num(x) ? '—' : x >= 1000 ? fmt(x / 1000, 3) + ' s' : fmt(x, 3) + ' ms')
function phaseSummary(r) {
  const rows = phaseRows(r)
  if (!rows.length) return ''
  return panel(
    'A 端 · 生命周期',
    '<div class="stages">' +
      rows
        .map(
          (p) =>
            '<div style="--tone:' +
            p.color +
            '">' +
            p.name +
            '<strong>' +
            stageTime(p.wall) +
            '</strong></div>',
        )
        .join('') +
      '</div>' +
      (r.lifecycle_mode === 'resident'
        ? hint(
            '常驻进程第 ' + esc(r.sequence) + ' 题。单题耗时包含准备、任务和清理，启动与退出只记在对应边界。',
          )
        : ''),
    btn('查看进程时间线 ›', 'tab', 10, 'link'),
  )
}
function memoryChange(r, d) {
  const start = r.memStart
  return panel(
    '相对起点的内存变化',
    kv({
      '起点 MiB': fmt(start, 3),
      '末点 MiB': fmt(r.memEnd, 3),
      '净变化 MiB': signed(r.memDelta),
      '极差 MiB': fmt(r.memRange, 3),
    }) +
      trend(d.fast, { 相对起点: (x) => delta(div(x.memory_bytes, MiB), start) }, 'MiB') +
      hint('以首个有效轻量样本为零。极差为最高值减最低值。文件页可能跨题保留，shmem 包含在文件页中。'),
  )
}
function processOverview() {
  const groups = processGroups(filtered)
  const total = (rows, k) =>
    stageTime(
      stats(
        rows.map((r) => r[k + 'Ms']),
        'sum',
      ),
    )
  return panel(
    'A 端 · 按实际进程查看',
    hint(
      '按筛选结果汇总已记录的阶段。点击进程查看本批次中该进程的全部已导入会话。缺少进程标识时单独列出，缺失时段不补零。',
    ) +
      table(
        [
          'Harness',
          'Workload',
          '进程 / 单题',
          '题数',
          '连续段',
          '启动',
          '空闲',
          '准备 / 等待',
          '任务',
          '清理',
          '退出',
          '采样峰值 MiB',
        ],
        groups.map((rows) => {
          const r = rows[0]
          return tr(
            [
              dot(r.harness),
              esc(r.workload),
              btn(esc(String(r.process_id || r.run_id).slice(0, 10)) + ' ›', 'process', r.id, 'link'),
              rows.length,
              processParts(rows).length,
              ...[
                'startup',
                'idle',
                r.lifecycle_mode === 'resident' ? 'setup' : 'waiting',
                'task',
                'cleanup',
                'shutdown',
              ].map((k) => total(rows, k)),
              fmt(
                stats(
                  rows.map((x) => x.sampled),
                  'max',
                ),
              ),
            ],
            r.id,
          )
        }),
      ),
    tag(groups.length + ' 组'),
  )
}
function compactSeries(light, slow) {
  return {
    fast: light.map((x) => [x.t_mono_ns, div(x.memory_bytes, MiB), x.cpu_us]),
    detail: slow.map((x) => [
      x.t_mono_ns,
      ...['anon', 'file', 'kernel'].map((k) => div(field(x['memory.stat'], k), MiB)),
    ]),
  }
}
async function loadProcess(cache, rows, selected, detailData) {
  try {
    await pool(rows, async (r) => {
      if (cache !== activeProcess || !await verifyRun(r)) return
      const [fast, slow, between, detail, life] = await Promise.all([
        r === selected ? detailData.fast : resources(r, 'light'),
        r === selected ? detailData.slow : resources(r, 'processes'),
        resources(r, 'between-sessions'), resources(r, 'between-sessions-detail'),
        r.life || from(r, 'observer/lifecycle.json'),
      ])
      const metrics = { run_id: r.run_id, sequence: r.sequence, process_id: r.process_id,
        issues: r.issues, ...memoryWindow(fast || []) }
      attachLifecycle(metrics, life)
      cache.metrics.set(r.id, metrics)
      cache.data.set(
        r.id,
        compactSeries([...(between || []), ...(fast || [])], [...(detail || []), ...(slow || [])]),
      )
    })
    cache.ready = true
  } catch {
    cache.error = true
  }
  if (
    activeProcess === cache &&
    $('#loading').hidden &&
    state.tab === 10 &&
    rows.some((r) => r.id === state.run)
  )
    render()
}
function processDetail(r, d) {
  const all = processGroups(batch.rows.map((row) => row.id === r.id ? r : row)),
    group = all.find((g) => g.includes(r))
  const full = state.lifeView === 'process',
    relative = state.lifeView === 'delta'
  if (full && activeProcess?.first !== group[0].id) {
    activeProcess = { first: group[0].id, data: new Map(), metrics: new Map() }
    loadProcess(activeProcess, group, r, d)
  }
  const cache = full ? activeProcess : { ready: true, data: new Map([[r.id, compactSeries(d.fast, d.slow)]]) }
  const rows = full && cache.ready
    ? group.map((row) => row === r ? r : { ...row, ...cache.metrics.get(row.id) }) : group
  const segments = processParts(rows)
  const resident = r.lifecycle_mode === 'resident'
  const selected = full ? rows : [r]
  const totals = (k) =>
    stageTime(
      stats(
        selected.map((x) => x[k + 'Ms']),
        'sum',
      ),
    )
  const phases = phaseRows(r)
  const label = (x) => '#' + (x.sequence ?? x.id + 1) + '　' + x.task_id
  const navigation =
    select(
      'lifeRun',
      all.map((g) => [
        g.includes(r) ? r.id : g[0].id,
        g[0].harness +
          ' · ' +
          g[0].workload +
          ' · ' +
          (g[0].process_id?.slice(0, 7) || g[0].case_id) +
          ' · ' +
          g.length +
          ' 题',
      ]),
      r.id,
      '进程',
    ) +
    select(
      'lifeRun',
      rows.map((x) => [x.id, label(x)]),
      r.id,
      '会话',
    )
  const controls = [
    ['process', '整个进程'],
    ['session', '单题绝对值'],
    ['delta', '单题增量'],
  ]
    .map(([v, t]) => btn(t, 'lifeView', v, state.lifeView === v ? 'primary' : ''))
    .join('')
  const first = rows[0],
    last = rows.at(-1)
  const caption = resident
    ? [
        rows.length + ' 题',
        segments.length + ' 个连续段',
        num(first.startupMs) ? '启动 ' + stageTime(first.startupMs) : '启动未收录',
        num(last.shutdownMs) ? '退出 ' + stageTime(last.shutdownMs) : '退出未收录',
      ].join('　·　')
    : '独立运行或缺少常驻标识'
  return (
    panel(
      'A 端 · ' + esc(caption),
      '<div class="row">' + navigation + '<div class="push row">' + controls + '</div></div>',
    ) +
    kpis([
      [resident ? '空闲合计' : '就绪等待', totals(resident ? 'idle' : 'waiting'), '', '含调度等待', 'clock'],
      ['任务合计', totals('task'), '', '提交至完成', 'chat'],
      ['会话清理', totals('cleanup'), '', '完成至关闭', 'check'],
      ['所选题净变化', signed(r.memDelta), 'MiB', '极差 ' + fmt(r.memRange, 3) + ' MiB', 'mem'],
      ['所选题工具请求', fmt(r.localCalls), '次', '不含 Workload 调用', 'box'],
    ]) +
    panel(
      relative ? '内存变化 · 相对本题起点' : '进程资源 · cgroup v2',
      (cache.error
        ? empty('无法读取进程资源')
        : !cache.ready
          ? empty('正在读取同一进程的采样…')
          : lifeChart(full ? segments : [[r]], cache.data, r, full, relative)) +
        hint(
          (full ? '按 A 端单调时间显示。留白表示缺题或采样中断，边界点含阶段快照。' : '单题采用会话窗口。') +
            (relative ? '总量和各分项分别减去各自首个有效值。' : '') +
            '匿名页、文件页和内核内存来自低频明细，采样时刻可能不同。点击阶段条切换题目。',
        ),
      tag('当前题 #' + (r.sequence ?? r.id + 1)),
    ) +
    panel(
      '所选题 · 阶段明细',
      (phases.length
        ? table(
            ['阶段', '墙钟', 'CPU 时间', '开始 MiB', '结束 MiB', '净变化 MiB'],
            phases.map((p) =>
              tr([
                '<i class="phase-dot" style="background:' + p.color + '"></i>' + p.name,
                stageTime(p.wall),
                stageTime(p.cpu),
                fmt(div(p.first.memory_bytes, MiB), 3),
                fmt(div(p.last.memory_bytes, MiB), 3),
                signed(div(delta(p.last.memory_bytes, p.first.memory_bytes), MiB)),
              ]),
            ),
          )
        : empty('未记录生命周期事件')) +
        hint('退出表示进程结束。会话清理只覆盖适配器关闭会话的时间，后续归档和观察组清理另计。') +
        (r.life ? fold('生命周期原始记录', r.life) : ''),
      tag(r.life?.source || '缺少来源'),
    ) +
    panel(
      '同一进程 · 会话顺序',
      table(
        [
          '序号',
          '任务',
          '空闲',
          '准备 / 等待',
          '执行',
          '清理',
          '起点 MiB',
          '末点 MiB',
          '净变化 MiB',
          '极差 MiB',
          '其他工具请求',
        ],
        rows.map((x) =>
          tr(
            [
              x === r ? tag('当前 ' + (x.sequence ?? 1)) : esc(x.sequence ?? 1),
              esc(x.task_id),
              stageTime(x.idleMs),
              stageTime(x.setupMs ?? x.waitingMs),
              stageTime(x.taskMs),
              stageTime(x.cleanupMs),
              fmt(x.memStart, 3),
              fmt(x.memEnd, 3),
              signed(x.memDelta),
              fmt(x.memRange, 3),
              fmt(x.localCalls),
            ],
            x.id,
          ),
        ),
      ),
      btn('查看全部进程', 'page', 5, 'link'),
    )
  )
}

function lifeChart(segments, data, focus, full, relative) {
  const spans = [],
    chunks = []
  let origin = Infinity,
    end = -Infinity
  const include = (t) => {
    if (num(t)) {
      origin = Math.min(origin, t)
      end = Math.max(end, t)
    }
  }
  for (const group of segments) {
    const fast = [],
      detail = []
    for (const r of group) {
      const samples = data.get(r.id)
      if (!samples) continue
      for (const p of samples.fast) fast.push(p)
      for (const p of samples.detail) detail.push(p)
      for (const p of phaseRows(r)) {
        if (!full && r.lifecycle_mode === 'resident' && !['setup', 'task', 'cleanup'].includes(p.key))
          continue
        spans.push({ r, ...p })
        for (const point of [p.first, p.last]) {
          include(point.t_mono_ns)
          if (full && num(point.memory_bytes)) fast.push([point.t_mono_ns, point.memory_bytes / MiB])
        }
      }
    }
    for (const points of [fast, detail]) {
      points.sort((a, b) => a[0] - b[0])
      include(points[0]?.[0])
      include(points.at(-1)?.[0])
    }
    chunks.push({ fast, detail })
  }
  if (!num(origin)) return empty('没有可用的采样或阶段记录')
  const secs = (t) => (t - origin) / 1e9
  const lines = ['总内存', '匿名页', '文件页', '内核内存']
    .map((name, i) => {
      const points = []
      const period = batch.plan.collection?.[i ? 'detail_interval_ms' : 'harness_interval_ms']
      for (const c of chunks) {
        const values = i ? c.detail : c.fast,
          idx = i || 1
        const base = relative ? values.find((x) => num(x[idx]))?.[idx] : 0
        let last
        for (const x of values) {
          if (!num(x[0]) || x[0] === last) continue
          if (points.length && (!num(last) || (period > 0 && x[0] - last > period * 2e6))) {
            points.push([(points.at(-1)[0] + secs(x[0])) / 2, null])
          }
          points.push([secs(x[0]), delta(x[idx], base)])
          last = x[0]
        }
      }
      return {
        type: 'line',
        name,
        data: points,
        showSymbol: points.length < 30,
        symbolSize: 5,
        symbol: 'circle',
        itemStyle: { color: colors[i] },
        lineStyle: { width: i ? 1.6 : 2.3 },
        xAxisIndex: 1,
        yAxisIndex: 1,
        emphasis: { focus: 'series' },
      }
    })
    .filter((s) => s.data.some((p) => num(p[1])))
  const period = batch.plan.collection?.harness_interval_ms
  const cpu = []
  for (const c of chunks) {
    let prev
    for (const x of c.fast) {
      // Phase snapshots can be just microseconds apart. Use the original
      // light stream only, with no differencing across missing sessions.
      if (!num(x[2])) continue
      const elapsed = delta(x[0], prev?.[0])
      const used = delta(x[2], prev?.[2])
      const valid = elapsed > 0 && used >= 0 && (!period || elapsed <= period * 2e6)
      cpu.push([secs(x[0]), valid ? div(used * 1000, elapsed) : null])
      prev = x
    }
  }
  const hasCpu = cpu.some((p) => num(p[1]))
  const ids = hasCpu ? [0, 1, 2] : [0, 1]
  const task = spans.find((p) => p.r === focus && p.key === 'task')
  if (full && task && lines.length)
    lines[0].markArea = {
      silent: true,
      itemStyle: { color: 'rgba(56,103,232,.07)' },
      data: [[{ xAxis: secs(task.first.t_mono_ns) }, { xAxis: secs(task.last.t_mono_ns) }]],
    }
  const bars = spans.map((p) => ({
    name: '#' + (p.r.sequence ?? p.r.id + 1) + ' ' + p.name + '  ' + stageTime(p.wall),
    value: [secs(p.first.t_mono_ns), secs(p.last.t_mono_ns), 0, p.r.id],
    itemStyle: { color: p.color, opacity: p.r === focus ? 1 : 0.52 },
  }))
  const lane = {
    type: 'custom',
    name: '生命周期',
    clip: true,
    data: bars,
    encode: { x: [0, 1], y: 2 },
    z: 5,
    renderItem(params, api) {
      const [x, y] = api.coord([api.value(0), 0]),
        right = api.coord([api.value(1), 0])[0]
      const w = Math.max(2, right - x)
      const items = [
        {
          type: 'rect',
          shape: { x, y: y - 13, width: w, height: 26, r: 2 },
          style: { fill: api.visual('color'), opacity: api.value(3) === focus.id ? 1 : 0.58 },
        },
      ]
      const span = spans[params.dataIndex]
      if (w > 36 && span.key === 'task')
        items.push({
          type: 'text',
          style: {
            x: x + w / 2,
            y,
            text: '#' + (span.r.sequence ?? span.r.id + 1),
            fill: 'white',
            align: 'center',
            verticalAlign: 'middle',
            font: 'bold 12px sans-serif',
          },
        })
      return { type: 'group', children: items }
    },
    tooltip: { trigger: 'item', formatter: (p) => p.name },
  }
  const max = Math.max(0.001, secs(end))
  const key =
    '<div class="phase-key">' +
    uniq(spans.map((p) => p.key))
      .map(
        (k) =>
          '<span><i class="phase-dot" style="background:' +
          phaseSpec[k][3] +
          '"></i>' +
          phaseSpec[k][0] +
          '</span>',
      )
      .join('') +
    '</div>'
  return (
    key +
    chart(
      {
        legend: {
          data: lines.map((s) => s.name),
          top: 50,
          right: 22,
          icon: 'roundRect',
          itemWidth: 13,
          itemHeight: 7,
        },
        grid: [
          { left: 75, right: 36, top: 2, height: 38 },
          { left: 75, right: 36, top: 89, height: 228 },
          ...(hasCpu ? [{ left: 75, right: 36, top: 362, height: 98 }] : []),
        ],
        xAxis: ids.map((i) => ({
          ...axis,
          type: 'value',
          gridIndex: i,
          min: 0,
          max,
          axisLabel: { show: i === ids.at(-1), formatter: (v) => fmt(v, 2) + ' s' },
        })),
        yAxis: [
          { type: 'category', data: ['阶段'], axisLine: { show: false }, axisTick: { show: false } },
          { ...axis, gridIndex: 1, type: 'value', name: 'MiB', scale: relative || !full },
          ...(hasCpu ? [{ ...axis, gridIndex: 2, type: 'value', name: 'CPU · 核', splitNumber: 3 }] : []),
        ],
        axisPointer: { link: [{ xAxisIndex: ids.slice(1) }] },
        dataZoom: ['slider', 'inside'].map((type) => ({
          type,
          xAxisIndex: ids,
          filterMode: 'none',
          bottom: 6,
          height: 18,
          showDetail: false,
        })),
        tooltip: { trigger: 'axis', valueFormatter: (v) => fmt(v, 3) + ' MiB' },
        series: [
          lane,
          ...lines,
          ...(hasCpu
            ? [
                {
                  type: 'line',
                  name: 'CPU',
                  step: 'start',
                  showSymbol: false,
                  xAxisIndex: 2,
                  yAxisIndex: 2,
                  data: cpu,
                  lineStyle: { width: 1.4 },
                  itemStyle: { color: '#35869a' },
                  areaStyle: { opacity: 0.1 },
                  tooltip: { valueFormatter: (v) => fmt(v, 3) + ' 核' },
                },
              ]
            : []),
        ],
      },
      (p) => {
        if (p.seriesIndex === 0) run(p.value[3], 10)
      },
      hasCpu ? 525 : 385,
    ) +
    (lines.length ? '' : hint('此区间未记录内存样本。'))
  )
}
