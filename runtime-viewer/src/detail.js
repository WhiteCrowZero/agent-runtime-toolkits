const detailTabs = [
  '运行概览',
  'CPU 与内存',
  '进程与 I/O',
  '模型请求',
  '工具与轨迹',
  'A/B 整机',
  '采集质量',
  '任务与评分',
  '归档路径',
  '联动时间线',
  '进程时间线',
]
const fold = (t, x) => '<details><summary>' + esc(t) + '</summary>' + pre(x) + '</details>'
function eventLink(t, body, label = '详情') {
  return btn(esc(label), 'event', expanded.push([t, body]) - 1, 'link')
}
const detailFiles = {
  m: 'observer/meter.json', q: 'requests.jsonl', t: 'tools.jsonl', n: 'remote/network.jsonl',
  a: 'system.jsonl', b: 'remote/system.jsonl', task: 'workload/task.json', ep: 'workload/episode.json',
  env: 'environment.json', user: 'workload/requests.jsonl', evaluation: 'workload/evaluation-input.json',
  life: 'observer/lifecycle.json',
}
// Keep only the active run's parsed data. Reuse shared inputs when switching tabs.
const tabInputs = [
  'm q t n b task ep env fast sec life', 'm fast slow sec q', 'm slow',
  'q user', 'q t n links ep task', 'a b env q t', 'm fast slow',
  'task ep evaluation', '', 'm q t a b env fast slow', 'life fast slow q',
]
async function loadDetail(r, tab, cache) {
  const inputs = tabInputs[tab].split(' ').filter(Boolean)
  await Promise.all(inputs.map(async (key) => {
    if (Object.hasOwn(cache, key)) return
    const name = detailFiles[key] || 'instances/' + r.harness + '/' + ({
      links: 'trace/links.jsonl', fast: 'resources/light.jsonl',
      slow: 'resources/processes.jsonl', sec: 'resources/seconds.jsonl',
    })[key]
    cache[key] = await from(r, name)
  }))
  const d = { cache }
  for (const key of ['m', 'task', 'ep', 'env']) d[key] = cache[key] || {}
  for (const key of ['q', 't', 'n', 'a', 'b', 'user', 'fast', 'slow', 'sec', 'links']) d[key] = cache[key] || []
  d.evaluation = cache.evaluation
  const values = { lifecycle_mode: r.lifecycle_mode, run_id: r.run_id,
    process_id: r.process_id, sequence: r.sequence, issues: r.issues }
  if (cache.m) summarize(values, d.m, d.sec, cache.q, cache.t, cache.n, d.fast)
  else if (cache.q || cache.n) summarizeCalls(values, cache.q, cache.n)
  if (cache.t) {
    values.tools = d.t.length
    values.feedback = d.t.filter((x) => x.feedback_request).length
  }
  if (cache.b) summarizeServer(values, d.b)
  if (cache.life && !r.life) attachLifecycle(values, cache.life)
  if (tab === 10) Object.assign(values, memoryWindow(d.fast))
  d.metrics = values
  return d
}
let returnScroll = []
async function run(id, tab) {
  if (state.run == null) {
    backY = scrollY
    returnScroll = [...main.querySelectorAll('.scroll')].map((el) => [el.scrollLeft, el.scrollTop])
    state.tab = tab ?? (state.page === 3 ? 7 : state.page === 5 ? 10 : 0)
  }
  if (tab != null) state.tab = tab
  const r = batch.rows[id]
  if (!r) return
  const tick = ++serial
  busy('正在读取运行明细…')
  try {
    const cache = state.run === id ? detailData.cache : {}
    const valid = await verifyRun(r)
    const d = await loadDetail(r, valid ? state.tab : 8, cache)
    if (tick !== serial) return
    r.issues = d.metrics.issues = uniq(r.issues)
    detailData = d
    indexFrames(d)
    if (r.directory) await loadFrames(r)
    if (tick !== serial) return
    state.run = id
    render()
    scrollTo(0, 0)
  } catch (e) {
    modal('运行明细读取失败', pre(e.message))
  } finally {
    busy('')
  }
}
function back() {
  state.run = null
  detailData = null
  render()
  main.querySelectorAll('.scroll').forEach((el, i) => {
    if (returnScroll[i]) el.scrollTo(...returnScroll[i])
  })
  scrollTo(0, backY)
}
function neighbors() {
  const rows = state.page === 2 ? [...state.chosen].map((i) => batch.rows[i]) : filtered
  const i = rows.findIndex((r) => r.id === state.run)
  return [rows[i - 1], rows[i + 1]]
}
function move(dir) {
  const r = neighbors()[dir < 0 ? 0 : 1]
  if (r) run(r.id)
}
function drawDetail() {
  const r = batch.rows[state.run],
    d = detailData,
    [prev, next] = neighbors()
  const head =
    '<div class="row title">' +
    btn('← 返回', 'back') +
    '<h1>' +
    dot(r.harness) +
    '　/　' +
    esc(r.workload) +
    '</h1>' +
    badge(r.execution_status) +
    badge(r.collection_status) +
    scoreBadge(r) +
    tag(
      batch.demo
        ? '合成演示'
        : batch.plan.mode === 'fixed_sse'
          ? '固定 SSE · 仅链路验证'
          : batch.plan.mode || '未载入计划',
      'warn',
    ) +
    '<div class="push row">' +
    (prev ? btn('← 上一条', 'run', prev.id) : '') +
    (next ? btn('下一条 →', 'run', next.id) : '') +
    '</div></div><div class="long muted">' +
    esc(r.task_id) +
    '　 ·　Trial ' +
    esc(r.trial) +
    '　 ·　Seed ' +
    esc(r.seed) +
    '　 ·　' +
    esc(r.run_id) +
    '</div><div class="sub">' +
    [0, 10, 9, 1, 2, 3, 4, 5, 6, 7, 8]
      .map((i) => btn(detailTabs[i], 'tab', i, state.tab === i ? 'active' : ''))
      .join('') +
    '</div>'
  const pages = [
    summary,
    resource,
    processes,
    models,
    trajectory,
    systems,
    quality,
    taskScore,
    raw,
    timeline,
    processDetail,
  ]
  let body = ''
  try {
    body = r.run_id
      ? pages[state.tab]({ ...r, ...d.metrics }, d)
      : empty(r.issues.length ? esc(r.issues.join(' · ')) : '该计划项没有活动运行')
  } catch (e) {
    body = panel('部分字段无法解析', pre(e.message) + btn('查看归档路径', 'tab', 8))
  }
  mount(head + (r.issues.length ? hint('⚠ ' + esc(r.issues.slice(0, 3).join(' · '))) : '') + body)
  if ($('#timeline-readout')) bindTimeline(charts[0])
}
function lines(series, unit, link = false, h = 240, label = '秒') {
  const items = series.filter((s) => s.data.some((p) => num(p[1])))
  if (!items.length) return empty('未记录该指标')
  return chart(
    {
      legend: {
        type: 'scroll',
        top: 0,
        right: 0,
        icon: 'roundRect',
        itemWidth: 13,
        itemHeight: 7,
        textStyle: { color: '#52647d' },
      },
      grid: { left: 64, right: 47, top: 44, bottom: 58 },
      tooltip: { trigger: 'axis', valueFormatter: (x) => fmt(x, 3) + ' ' + unit },
      xAxis: { ...axis, type: 'value', name: label, min: 0, axisLabel: { formatter: (x) => fmt(x, 3) } },
      yAxis: { ...axis, type: 'value', name: unit },
      dataZoom: [
        {
          type: 'slider',
          height: 16,
          bottom: 5,
          brushSelect: false,
          borderColor: '#e4ebf5',
          backgroundColor: '#f6f8fe',
          showDetail: false,
        },
      ],
      series: items.map((s, i) => ({
        type: 'line',
        showSymbol: s.data.length <= 16,
        symbol: 'circle',
        symbolSize: 6,
        lineStyle: { width: 2 },
        areaStyle: items.length === 1 ? { opacity: 0.09 } : undefined,
        itemStyle: { color: colors[i % colors.length] },
        ...s,
      })),
    },
    null,
    h,
    link,
  )
}
function trend(rows, fields, unit, link = true, start = rows[0]?.t_mono_ns) {
  return lines(
    Object.entries(fields).map(([name, fn]) => ({
      name,
      data: rows.map((x, i) => [div(x.t_mono_ns - start, 1e9), fn(x, rows[i - 1]) ?? null]),
    })),
    unit,
    link,
  )
}
const pair = (a, b) => '<div class="pair">' + a + b + '</div>'
function coreCharts(d) {
  const rate = (k) => (x, y) => div(delta(x[k], y?.[k]) * 1000, delta(x.t_mono_ns, y?.t_mono_ns))
  return pair(
    panel(
      'A 端 · CPU 占用',
      trend(d.fast, { 总计: rate('cpu_us'), 用户态: rate('user_us'), 内核态: rate('system_us') }, '核'),
      btn('资源详情 ›', 'tab', 1, 'link'),
    ),
    panel(
      'A 端 · Harness 内存占用',
      trend(d.fast, { 'memory.current': (x) => div(x.memory_bytes, MiB) }, 'MiB'),
      btn('进程明细 ›', 'tab', 2, 'link'),
    ),
  )
}
function summary(r, d) {
  const peakKey = peakMetric([r])
  return (
    kpis([
      ['运行耗时', fmt(r.wall), 's', '退出码　' + esc(r.exit), 'clock'],
      ['CPU 时间', fmt(r.cpu), 's', '平均 ' + fmt(r.cores) + ' 核', 'cpu'],
      [metrics[peakKey][0], fmt(r[peakKey]), 'MiB', '平均 ' + fmt(r.mem) + ' MiB', 'mem'],
      ['模型请求', fmt(r.requests), '次', '已知 ' + fmt(r.tokens) + ' Token', 'chat'],
      ['工具调用', fmt(r.tools), '次', '有反馈 ' + fmt(r.feedback) + ' 次', 'box'],
    ]) +
    phaseSummary(r) +
    coreCharts(d) +
    serverSummary(r, d) +
    pair(
      panel(
        '任务与回答',
        promptView(d) + fold('最终回答', d.ep.answer),
        btn('评分 ' + scoreStatus(r) + ' ›', 'tab', 7, 'link'),
      ),
      panel('交互轨迹 · B 端', events(d, 6), btn('全部轨迹 ›', 'tab', 4, 'link')),
    ) +
    panel(
      '测量范围',
      kv({
        运行主机: d.env.edge?.host,
        服务主机: d.env.server?.host,
        'cgroup 验证': r.verified,
        开销验证: r.overhead_verified,
        正式测量资格: r.measurement_eligible,
        '模型首内容均值 ms': fmt(r.first),
        模型通信: bytes(r.modelBytes),
        工具通信: bytes(r.toolBytes),
      }) + hint('A 端只覆盖 Harness 及原生后代。图表按各自主机的单调时钟显示，不能直接相减。'),
    )
  )
}
function resource(r, d) {
  const end = d.m.scope?.end || {},
    cpu = end['cpu.stat'] || {},
    event = end['memory.events'] || {}
  const start = d.fast[0]?.t_mono_ns ?? d.slow[0]?.t_mono_ns
  const memory = (k) => (x) => div(field(x['memory.stat'], k), MiB)
  return (
    panel(
      'Harness · cgroup v2',
      kv({
        '总 CPU s': fmt(r.cpu),
        '用户态 s': fmt(div(cpu.user_usec, 1e6)),
        '内核态 s': fmt(div(cpu.system_usec, 1e6)),
        平均核数: fmt(r.cores),
        调度周期: fmt(cpu.nr_periods),
        限流次数: fmt(cpu.nr_throttled),
        '限流 ms': fmt(div(cpu.throttled_usec, 1000)),
        'OOM / Kill': fmt(event.oom) + ' / ' + fmt(event.oom_kill),
        '内核峰值 MiB': r.lifecycle_mode === 'resident' ? '常驻进程跨题累计，单题不适用' : fmt(r.peak),
        '采样峰值 MiB': fmt(r.sampled),
        '时间加权均值 MiB': fmt(r.mem),
        '覆盖时长 s': fmt(r.covered),
      }),
    ) +
    coreCharts(d) +
    memoryChange(r, d) +
    pair(
      panel(
        '内存构成',
        trend(
          d.slow,
          {
            匿名: memory('anon'),
            文件: memory('file'),
            内核: memory('kernel'),
            共享: memory('shmem'),
            Swap: (x) => div(parseFloat(x['memory.swap.current']), MiB),
          },
          'MiB',
          true,
          start,
        ),
      ),
      panel(
        '资源压力 · some avg10',
        trend(
          d.slow,
          Object.fromEntries(
            ['cpu', 'memory', 'io'].map((k) => [
              k,
              (x) => parseFloat(x[k + '.pressure']?.match(/some avg10=([\d.]+)/)?.[1]),
            ]),
          ),
          '%',
          true,
          start,
        ),
      ),
    ) +
    panel(
      '内存事件与调度',
      kv({
        缺页: fmt(end['memory.stat']?.pgfault),
        重大缺页: fmt(end['memory.stat']?.pgmajfault),
        '内存 high 事件': fmt(event.high),
        '内存 max 事件': fmt(event.max),
        '任务数峰值 · 含线程': fmt(end['pids.peak']),
        '内存时间积分 MiB·s': fmt(num(r.mem) ? r.mem * r.covered : null),
        有效窗口数: d.sec.length,
        '每轮 CPU s': fmt(div(r.cpu, r.rounds)),
      }),
    ) +
    panel(
      '秒级窗口',
      hint('CPU 为按覆盖时间分摊的估值。折线连接有效采样点，长空档期间没有实测值。可拖动滑块同步缩放。') +
        table(
          ['窗口', '点数', '覆盖 ms', 'CPU ms', '平均核数', '平均内存', '采样峰值'],
          d.sec.map((x, i) =>
            tr([
              i + 1,
              fmt(x.samples),
              fmt(div(x.covered_ns, 1e6)),
              fmt(div(x.cpu_us_estimate, 1000)),
              fmt(x.mean_cores),
              bytes(x.memory_mean_bytes),
              bytes(x.sampled_peak_bytes),
            ]),
          ),
        ) +
        fold('内核起止计数', d.m.scope),
    )
  )
}
function io(raw) {
  if (typeof raw === 'string' && !raw.trim()) return empty('io.stat 为空，未记录设备计数')

  const rows = String(raw || '')
    .trim()
    .split('\n')
    .filter(Boolean)
    .map((l) => l.split(/\s+/))
  return table(
    ['设备', '读取', '写入', '读次数', '写次数', '丢弃量'],
    rows.map(([k, ...fields]) => {
      const v = Object.fromEntries(fields.map((x) => x.split('=')))
      return tr([esc(k), bytes(+v.rbytes), bytes(+v.wbytes), fmt(+v.rios), fmt(+v.wios), bytes(+v.dbytes)])
    }),
  )
}
function processes(r, d) {
  const rows = d.slow,
    ps = rows.flatMap((x) =>
      (x.processes || []).map((p) => ({ ...p, at: div(x.t_mono_ns - rows[0].t_mono_ns, 1e9) })),
    )
  const total = (fn) => (x) =>
    x.processes?.length && !x.skipped && x.processes.every((p) => p.stable && num(fn(p)))
      ? sum(x.processes.map(fn))
      : null
  return (
    pair(
      panel(
        '观察到的进程与线程',
        trend(rows, { 进程: (x) => x.processes?.length, 线程: total((p) => p.status?.Threads) }, '个'),
      ),
      panel(
        '稳定进程内存',
        trend(
          rows,
          {
            RSS: total((p) => div(p.rss_bytes, MiB)),
            PSS: total((p) => div(p.pss_bytes, MiB)),
            USS: total((p) => div(p.uss_bytes, MiB)),
          },
          'MiB',
        ),
      ),
    ) +
    panel(
      '块设备 I/O · 组终值',
      hint('同一写入可能经过多层块设备，各行不相加。') + io(d.m.scope?.end?.['io.stat']),
    ) +
    panel(
      '进程采样',
      hint(
        'RSS 可能重复计算共享页。按 PID 和启动 tick 区分进程，点击 PID 可查看完整 status、smaps 与 I/O。',
      ) +
        table(
          [
            '相对秒',
            'PID',
            '启动 tick',
            '线程',
            'RSS',
            'PSS',
            'USS',
            '主动切换',
            '抢占切换',
            '逻辑读',
            '逻辑写',
            '存储读',
            '存储写',
            'smaps ms',
          ],
          ps.map((p) =>
            tr([
              fmt(p.at),
              eventLink('PID ' + p.pid, () => pre(p), p.pid),
              esc(p.start_ticks),
              fmt(p.status?.Threads),
              bytes(p.rss_bytes),
              bytes(p.pss_bytes),
              bytes(p.uss_bytes),
              fmt(p.status?.voluntary_ctxt_switches),
              fmt(p.status?.nonvoluntary_ctxt_switches),
              bytes(p.io?.rchar),
              bytes(p.io?.wchar),
              bytes(p.io?.read_bytes),
              bytes(p.io?.write_bytes),
              fmt(div(p.smaps_duration_ns, 1e6)),
            ]),
          ),
        ),
    )
  )
}
function requestView(x) {
  const stages = [
    'upstream',
    'headers',
    'first_block',
    'first_reasoning',
    'first_text',
    'first_tool',
    'first_content',
    'first_content_written',
    'last_content',
    'last_written',
    'end',
  ]
  return (
    kv({
      HTTP: x.status,
      结束原因: x.finish_reason,
      复用连接: x.reused,
      代理: x.proxy,
      块数: x.blocks,
      丢失字节: x.dropped_bytes,
      用量来源: x.usage_source,
      错误: x.error,
    }) +
    '<h3>网关时间点 · 距请求开始 ms</h3>' +
    kv(Object.fromEntries(stages.map((k) => [k, fmt(ms(x[k + '_ns'], x.start_ns), 3)]))) +
    thumbnails(x) +
    '<h3>模型可见输出</h3>' +
    pre(x.text) +
    fold('工具调用', x.calls) +
    fold('Token 用量', x.usage) +
    fold('完整输入', x.input) +
    fold('完整记录', x)
  )
}
function models(r, d) {
  const q = d.q,
    u = q.map((x) => x.usage || {})
  const values = (k) =>
    fmt(
      stats(
        u.map((x) => x[k]),
        'sum',
      ),
    )
  const byRequest = (fields, unit) =>
    lines(
      Object.entries(fields).map(([name, f]) => ({ name, data: q.map((x, i) => [i + 1, f(x) ?? null]) })),
      unit,
      false,
      220,
      '请求',
    )
  return (
    panel(
      '模型交互 · Gateway',
      kv({
        '请求 / 轮次': fmt(r.requests) + ' / ' + fmt(r.rounds),
        请求失败: q.filter((x) => x.ok === false).length,
        '首内容均值 ms': fmt(r.first),
        '首内容 P95 ms': fmt(r.p95),
        '输入 Token': values('prompt_tokens'),
        '输出 Token': values('completion_tokens'),
        '已知总 Token': fmt(r.tokens),
        缺用量请求: fmt(r.missing),
        '推理 Token': fmt(
          stats(
            u.map((x) => x.completion_tokens_details?.reasoning_tokens),
            'sum',
          ),
        ),
        '缓存 Token': fmt(
          stats(
            u.map((x) => x.prompt_tokens_details?.cached_tokens ?? x.prompt_cache_hit_tokens),
            'sum',
          ),
        ),
        首内容有效样本: q.filter((x) => num(x.first_content_ns)).length,
        '累计请求时长 ms': fmt(stats(q.map(duration), 'sum')),
        '完整估算 USD': fmt(r.cost, 6),
        '已知费用 USD': fmt(r.known, 6),
        请求体: bytes(
          stats(
            q.map((x) => x.request_bytes),
            'sum',
          ),
        ),
        响应体: bytes(
          stats(
            q.map((x) => x.response_bytes),
            'sum',
          ),
        ),
      }) + hint('首内容包括正文或工具增量。网关观测时长包含网络、排队与推理。缺失用量不按免费处理。'),
    ) +
    pair(
      panel(
        '请求延迟',
        byRequest(
          {
            总时长: duration,
            首内容: (x) => ms(x.first_content_ns, x.start_ns),
            首块: (x) => ms(x.first_block_ns, x.start_ns),
          },
          'ms',
        ),
      ),
      panel(
        '上下文与生成量',
        byRequest(
          {
            输入: (x) => x.usage?.prompt_tokens,
            输出: (x) => x.usage?.completion_tokens,
            缓存: (x) => x.usage?.prompt_tokens_details?.cached_tokens ?? x.usage?.prompt_cache_hit_tokens,
            推理: (x) => x.usage?.completion_tokens_details?.reasoning_tokens,
          },
          'Token',
        ),
      ),
    ) +
    panel(
      '逐请求记录',
      table(
        [
          '请求',
          '轮次',
          '尝试',
          '状态',
          'HTTP',
          '首内容 ms',
          '总时长 ms',
          '输入',
          '输出',
          '请求体',
          '响应体',
          '估算 USD',
          '结束原因',
        ],
        q.map((x, i) =>
          tr([
            eventLink('请求 #' + (i + 1), () => requestView(x), '#' + (i + 1) + ' ›'),
            esc(x.turn_id),
            esc(x.attempt),
            badge(x.ok ? 'ok' : 'failed'),
            esc(x.status),
            fmt(ms(x.first_content_ns, x.start_ns)),
            fmt(duration(x)),
            fmt(x.usage?.prompt_tokens),
            fmt(x.usage?.completion_tokens),
            bytes(x.request_bytes),
            bytes(x.response_bytes),
            fmt(x.estimated_usd, 6),
            esc(x.finish_reason),
          ]),
        ),
      ) + fold('用户模拟器请求 · 单独记录', d.user),
    )
  )
}
function parse(x) {
  try {
    return JSON.parse(x)
  } catch {
    return x
  }
}
function events(d, limit) {
  const data = [...d.q, ...d.t].sort((a, b) => a.start_ns - b.start_ns)
  const req = new Map(d.q.map((x, i) => [x.request_id, i + 1]))
  const end = stats(
      data.map((x) => x.end_ns),
      'max',
    ),
    start = data[0]?.start_ns
  return table(
    ['相对 ms', '事件', '持续 ms', '时间分布', '关联'],
    data.slice(0, limit).map((x) => {
      const tool = !!x.invocation_id,
        action = parse(x.action),
        name = tool ? action?.name || action?.tool || '工具调用' : '模型 #' + req.get(x.request_id)
      const body = () =>
        tool
          ? '<h3>动作</h3>' +
            pre(action) +
            '<h3>返回</h3>' +
            thumbnails(x) +
            pre(x.observation) +
            fold('调用与回执', x)
          : requestView(x)
      const pos = div(delta(x.start_ns, start), end - start) * 100,
        width = div(delta(x.end_ns, x.start_ns), end - start) * 100
      return tr([
        fmt(ms(x.start_ns, start)),
        eventLink(name, body, name) + ' ' + badge(x.ok ? 'ok' : 'failed'),
        fmt(duration(x)),
        '<div style="width:115px;background:#ecf1f9"><div style="height:10px;border-radius:3px;margin-left:' +
          pos +
          '%;width:' +
          Math.max(1, width) +
          '%;background:' +
          colors[tool ? 1 : 0] +
          '"></div></div>',
        tool
          ? '#' +
            (req.get(x.request_id) || '—') +
            ' → ' +
            (req.has(x.feedback_request) ? '#' + req.get(x.feedback_request) : '—')
          : esc(x.finish_reason),
      ])
    }),
  )
}
function localToolPanel(windows) {
  if (!windows.length) return ''
  return panel(
    'Harness 工具 · 轮间区间',
    hint('从模型响应结束到下一次模型请求开始，包含调度、通信及同轮其他操作。每轮只计一次。自报耗时取自工具返回文本，精度有限。') +
      table(
        ['模型请求', '工具', '同轮调用', '轮间耗时 ms', '自报耗时 s', '反馈关联'],
        windows.map((w) => tr([
          '#' + w.id + (w.next ? ' → #' + w.next : ''),
          w.results.map((x) => esc(x.name)).join(' · '),
          w.mixed ? '含 Workload' : w.results.length > 1 ? '多个自身工具' : '单个自身工具',
          fmt(duration(w), 3),
          w.results.map((x) => fmt(x.reported)).join(' · '),
          w.reason || '已关联',
        ])),
      ),
  )
}

function trajectory(r, d) {
  return (
    filmstrip() +
    panel(
      '模型与工具时间轴',
      hint('B 端本地时间。点击事件查看输入与输出，关联列显示来源请求和反馈进入的下一次请求。') +
        events(d) +
        fold('工具调用、回执与反馈关联', d.links),
    ) +
    localToolPanel(localToolWindows(d.q, r.harness)),
    panel(
      'Workload 工具执行',
      table(
        ['调用', '操作', '状态', 'B 端耗时 ms', '参数', '返回', '回执', '进入下一请求'],
        d.t.map((x, i) =>
          tr([
            eventLink('工具 #' + (i + 1), () => thumbnails(x) + pre(x), '#' + (i + 1)),
            esc(parse(x.action)?.name ?? parse(x.action)?.tool),
            badge(x.ok ? 'ok' : 'failed'),
            fmt(duration(x), 3),
            bytes(x.argument_bytes),
            bytes(x.result_bytes),
            esc(x.receipt),
            x.feedback_request ? '是' : '—',
          ]),
        ),
      ),
    ) +
    panel(
      '应用层通信',
      kv({
        模型请求与响应: bytes(r.modelBytes),
        工具请求与响应: bytes(r.toolBytes),
        实际调用: fmt(r.tools),
        关联到下一请求: fmt(r.feedback),
      }) +
        table(
          ['角色', '操作', 'HTTP', '请求体', '响应体', '耗时 ms'],
          d.n.map((x) =>
            tr([
              esc(x.role),
              esc(x.operation),
              esc(x.status),
              bytes(x.request_bytes),
              bytes(x.response_bytes),
              fmt(duration(x)),
            ]),
          ),
        ) +
        fold('环境动作序列', d.ep.history),
    )
  )
}
function host(title, source, info) {
  const rows = hostRows(source)
  const first = rows[0],
    last = rows.at(-1)
  const diff = (k, x, y) => delta(x[k], y?.[k])
  function devices(k, rx, tx) {
    const devices = Object.keys(last?.[k] || {})
    return table(
      ['设备', '接收 / 读增量', '发送 / 写增量'],
      devices.map((device) => {
        const inc = (key) =>
          rows.length > 1 ? bytes(delta(last[k][device][key], first[k]?.[device]?.[key])) : '—'
        return tr([esc(device), inc(rx), inc(tx)])
      }),
    )
  }
  return panel(
    title,
    kv({
      主机: info?.host,
      'CPU 数': info?.cpus,
      内存: bytes(info?.memory_bytes),
      采样点: rows.length,
      内核: info?.kernel,
      '最高温度 °C': fmt(
        stats(
          rows.map((x) => x.temp),
          'max',
        ),
      ),
      '最高频率 MHz': fmt(
        stats(
          rows.map((x) => x.freq),
          'max',
        ),
      ),
      '平均负载 1m · 末值': fmt(last?.load),
    }) +
      trend(
        rows,
        {
          'CPU 忙碌': hostBusy,
          'I/O 等待': (x, y) => div(diff('wait', x, y) * 100, diff('total', x, y)),
        },
        '%',
        false,
      ) +
      trend(rows, { 已用估值: (x) => x.used, 可用: (x) => x.available }, 'MiB', false) +
      '<h3>整机网卡</h3>' +
      devices('network', 'rx_bytes', 'tx_bytes') +
      '<h3>整机磁盘</h3>' +
      devices('disk', 'read_bytes', 'write_bytes') +
      fold('设备与时钟', info) +
      fold('最近一次整机快照', last),
  )
}
function systems(r, d) {
  return (
    serverSummary(r, d) +
    hint('整机曲线各自从首个采样点计时。网卡和磁盘展示首末差值，包含其他进程活动。') +
    pair(host('A 端 · 边缘设备', d.a, d.env.edge), host('B 端 · 服务主机', d.b, d.env.server))
  )
}
function quality(r, d) {
  const obs = d.m.observer?.end || {},
    gap = (x, y) => ms(x.t_mono_ns, y?.t_mono_ns),
    samples = d.fast
  return (
    panel(
      '采集完整性',
      kv({
        归档标记: r.collection_status,
        核心点数: samples.length,
        明细点数: d.slow.length,
        '最大间隔 ms': fmt(
          stats(
            samples.map((x, i) => gap(x, samples[i - 1])),
            'max',
          ),
        ),
        漏采: r.missed,
        丢弃: r.dropped,
        采集错误: d.m.meter?.errors,
        开销已验证: r.overhead_verified,
      }) +
        pre([...(r.collection_issues || []), ...r.issues].join('\n') || '未记录采集问题') +
        fold(
          '明细采样缺失项',
          d.slow.map((x) => ({ t_mono_ns: x.t_mono_ns, missing: x.missing, skipped: x.skipped })),
        ),
    ) +
    pair(
      panel('采样间隔', trend(samples, { 间隔: gap }, 'ms')),
      panel('读取成本', trend(samples, { 读取: (x) => div(x.read_duration_ns, 1e6) }, 'ms')),
    ) +
    panel(
      '观察组开销',
      kv({
        'CPU ms': fmt(r.observer),
        内存峰值: bytes(obs['memory.peak']),
        结束内存: bytes(obs['memory.current']),
        '核心读取 P95 ms': fmt(
          stats(
            samples.map((x) => div(x.read_duration_ns, 1e6)),
            'p95',
          ),
          4,
        ),
      }) +
        hint('观察组资源消耗不能替代开启和关闭采集的配对实验。') +
        io(obs['io.stat']) +
        fold('观察组与采样器', d.m),
    )
  )
}
const promptView = (d) =>
  '<div class="long">' + esc(parse(d.task.prompt)?.query ?? d.task.prompt) + '</div>' + thumbnails(d.task)
function scoreNotes(metrics, termination, history = []) {
  const notes = []
  if (Array.isArray(metrics.env_assertions)) {
    for (const check of metrics.env_assertions) {
      const assertion = check?.env_assertion
      if (check?.met === false && assertion)
        notes.push('环境断言未通过　' + assertion.func_name + ' ' + JSON.stringify(assertion.arguments ?? {}))
    }
  }
  if (Array.isArray(metrics.action_checks)) {
    for (const check of metrics.action_checks) {
      const action = check?.action
      if (check?.action_match !== false || !action) continue
      const attempts = (Array.isArray(history) ? history : [])
        .map((step) => parse(step?.action))
        .filter((call) => call?.name === action.name)
      notes.push(
        '动作未匹配　' +
          action.name +
          '　期望 ' +
          JSON.stringify(action.arguments ?? {}) +
          (attempts.length
            ? '，轨迹中同名调用 ' + attempts.map((x) => JSON.stringify(x.arguments)).join('、')
            : ''),
      )
    }
  }
  if (metrics.terminal?.won === false)
    notes.push(
      '环境未判定成功' +
        (termination === 'step_limit' ? '，已达步数上限' : '') +
        (num(metrics.average_steps) ? '（' + metrics.average_steps + ' 步）' : ''),
    )
  if (Array.isArray(metrics.required_actions)) {
    for (const action of metrics.required_actions)
      if (action?.invoked === false)
        notes.push('未执行必需调用　' + action.tool + ' ' + JSON.stringify(action.params ?? {}))
  }
  if (Array.isArray(metrics.targets_eval)) {
    for (const target of metrics.targets_eval) {
      if (target?.ok !== false || !Array.isArray(target.diffs)) continue
      for (const diff of target.diffs)
        if (diff)
          notes.push(
            target.device_id +
              ' · ' +
              diff.attribute +
              '　期望 ' +
              JSON.stringify(diff.expected) +
              '，实际 ' +
              JSON.stringify(diff.actual),
          )
    }
  }
  return notes.length
    ? '<div class="score-notes bad"><b>未满足的评分条件</b><br>' + notes.map(esc).join('<br>') + '</div>'
    : ''
}
function taskScore(r, d) {
  const groups = uniq(r.reports.filter((a) => a.status === 'completed').map((a) => a.group))
  const selected = r.selected
  const m = selected?.native_metrics || {},
    cost = selected?.evaluation_cost || {}
  const fields = Object.entries(m).filter(([, v]) => v == null || typeof v !== 'object')
  const parts = Object.entries(m).filter(([, v]) => v != null && typeof v === 'object')
  return (
    panel(
      '原生评分 ' + scoreStatus(r) + scoreBadge(r),
      scoreNotes(m, r.termination_reason, d.ep.history) +
        hint(
          '评分完成不代表任务成功。' +
            (r.invalid ? '有 ' + r.invalid + ' 条报告来源不符，已排除。' : '') +
            (batch.plan.mode === 'fixed_sse' ? '固定响应仅用于链路验证。' : ''),
        ) +
        (selected
          ? kv({
              主指标: r.value ?? '见下方分项',
              '评测耗时 ms': fmt(ms(selected.finished_ns, selected.started_ns)),
              需要模型判分: r.requires_llm_judge ?? d.task.judge,
              '评测 ID': selected.evaluation_id,
            }) +
            kv({
              '评测进程 CPU ms': fmt(div(cost.worker?.cpu_ns, 1e6)),
              '进程峰值 RSS MiB': fmt(div(cost.worker?.process_peak_rss_kib, 1024)),
              评测请求次数: fmt(cost.requests),
              '评测估算 USD': fmt(cost.estimated_usd, 6),
            }) +
            '<h3>原生分项</h3>' +
            kv(Object.fromEntries(fields)) +
            parts.map(([k, v]) => fold(k, v)).join('') +
            fold('评测费用', selected.evaluation_cost)
          : empty(groups.length > 1 ? '选择评测组后查看' : '暂无可用的评分结果')) +
        r.reports.map((x) => fold(x.status + ' · ' + x.evaluation_id, x)).join(''),
      groups.length > 1
        ? select(
            'scoreGroup',
            [['', '选择评测组'], ...groups.map((g, i) => [g, i + 1 + ' · ' + g])],
            selected?.group || '',
          )
        : '',
    ) +
    pair(
      panel('原生任务', promptView(d) + fold('完整题面', d.task) + fold('评测入口', d.evaluation)),
      panel('最终回答', pre(d.ep.answer) + fold('动作与环境', d.ep)),
    )
  )
}
function raw(r) {
  return panel('归档路径',
    hint('路径相对于所选目录的上一级。可复制到文件管理器中定位，查看器不展开原始文件。') +
    kv({ 运行目录: r.path || r.reference || '演示数据' }) +
    (r.scorePaths?.length ? '<h3>评分目录</h3>' + pre(r.scorePaths.join('\n')) : ''))
}
function comparison() {
  const rows = [...state.chosen].map((id) => batch.rows[id])
  if (!rows.length)
    return panel(
      '选择运行',
      empty('在运行列表勾选需要对比的任务。' + btn('前往运行列表', 'page', 1, 'primary')),
    )
  const pending = rows.filter((r) => !compareData.has(r.id))
  if (pending.length) {
    const tick = serial,
      cache = compareData
    pool(pending, async (r) => {
      const a = (await verifyRun(r) && await resources(r, 'light')) || []
      if (tick === serial) cache.set(r.id, a)
    }).then(() => {
      if (tick === serial) render()
    })
  }
  function overlay(key) {
    return lines(
      rows.map((r) => {
        const a = compareData.get(r.id) || []
        return {
          name: rowName(r),
          data: a.map((x, i) => [
            div(x.t_mono_ns - a[0].t_mono_ns, 1e9),
            key === 'mem'
              ? div(x.memory_bytes, MiB)
              : div(delta(x.cpu_us, a[i - 1]?.cpu_us) * 1000, delta(x.t_mono_ns, a[i - 1]?.t_mono_ns)),
          ]),
        }
      }),
      key === 'mem' ? 'MiB' : '核',
      true,
      310,
    )
  }
  return (
    hint('按各次运行首个快速采样点对齐。任务、轮次、采集档与执行结果可能不同，请先核对实验条件。') +
    pair(panel('内存曲线', overlay('mem')), panel('CPU 占用', overlay('cpu'))) +
    panel(
      '逐项对比',
      table(
        [
          '指标',
          ...rows.map(
            (r) => btn(esc(rowName(r)), 'run', r.id, 'link') + ' ' + btn('移除', 'remove', r.id, 'link'),
          ),
        ],
        [
          tr(['任务 ID', ...rows.map((r) => esc(r.task_id))]),
          tr(['Trial / Seed', ...rows.map((r) => esc(r.trial) + ' / ' + esc(r.seed))]),
          tr([
            '执行 / 采集',
            ...rows.map((r) => badge(r.execution_status) + ' ' + badge(r.collection_status)),
          ]),
          tr(['评分 / 得分', ...rows.map((r) => scoreStatus(r) + ' ' + scoreBadge(r, true))]),
          ...Object.entries(metrics).map(([k, [title, unit]]) =>
            tr([title + ' ' + unit, ...rows.map((r) => metric(r, k))]),
          ),
        ],
      ),
      btn('清空选择', 'clear'),
    )
  )
}

function timeline(r, d) {
  const server = state.side === 'server'
  const { shift, note: clockNote } = server
    ? { shift: 0, note: '事件与资源使用 B 端同一单调时钟。' }
    : timelineClock(d.env, d.m.control)
  const host = hostCounters(hostRows(server ? d.b : d.a))
  const devices = server ? [] : uniq([
    ...blockDevices(d.m.scope?.end?.['io.stat']),
    ...d.slow.flatMap((x) => blockDevices(x['io.stat'])),
  ])
  const device = devices.includes(state.ioDevice) ? state.ioDevice : devices[0]
  const chooseDevice = devices.length > 1
    ? select('ioDevice', devices.map((k) => [k, '块设备 ' + k]), device, '选择块设备')
    : ''
  const windows = localToolWindows(d.q, r.harness)
  const tracks = [
    server
      ? ['整机 CPU · %', host.map((x, i) => [x.t_mono_ns, hostBusy(x, host[i - 1])]), ['CPU 忙碌']]
      : ['CPU · 核', intervalRates(d.fast, ['cpu_us'], 1e6), ['CPU']],
    server
      ? ['整机已用内存 · MiB', host.map((x) => [x.t_mono_ns, x.used]), ['已用内存']]
      : ['内存 · MiB', d.fast.map((x) => [x.t_mono_ns, div(x.memory_bytes, MiB)]), ['内存']],
    ['整机网络 · KiB/s', intervalRates(host, ['rx', 'tx'], 1024), ['接收', '发送']],
    [
      server ? '整机磁盘 · KiB/s' : '块 I/O · ' + (device ? device + ' · ' : '') + 'KiB/s',
      intervalRates(server ? host : d.slow.map((x) => blockCounters(x, device)), ['read', 'write'], 1024),
      ['读', '写'],
    ],
  ]
  const meter = server ? { start_ns: host[0]?.t_mono_ns ?? statsFirstEvent(d) } : d.m.meter
  const origin = server
    ? meter.start_ns
    : (meter?.start_ns ?? d.fast[0]?.t_mono_ns ?? host[0]?.t_mono_ns ?? d.slow[0]?.t_mono_ns)
  if (!num(origin))
    return panel('运行联动时间线', empty(server ? '缺少 B 端采样和事件' : '缺少 A 端时间基准'), sideButtons())
  const sec = (t) => (t - origin) / 1e9
  let min = 0,
    max = num(meter?.end_ns) ? sec(meter.end_ns) : 0
  const series = []
  const palette = [0, 2, 1, 5, 3, 4]
  for (const [i, [title, rows, names]] of tracks.entries()) {
    const valid = rows.filter((p) => num(p[0]))
    if (valid.length) {
      min = Math.min(min, sec(valid[0][0]))
      max = Math.max(max, sec(valid.at(-1)[0]))
    }
    names.forEach((name, j) => {
      const data = valid.map((p) => [sec(p[0]), num(p[j + 1]) ? p[j + 1] : null])
      series.push({
        type: 'line',
        name,
        data,
        xAxisIndex: i,
        yAxisIndex: i,
        step: i === 1 ? 'end' : 'start',
        showSymbol: data.length === 1,
        silent: true,
        lineStyle: { width: 1.7 },
        itemStyle: { color: colors[palette[series.length]] },
        areaStyle: { opacity: 0.08 },
      })
    })
    if (!valid.some((p) => p.slice(1).some(num))) tracks[i][0] = title + ' · 暂无有效采样'
  }
  const lanes = ['模型请求', 'Workload 工具', '自身工具区间']
  const spans = []
  if (num(shift))
    [d.q, d.t].forEach((rows, lane) =>
      rows.forEach((x, i) => {
        if (!num(x.start_ns)) return
        const start = sec(x.start_ns + shift)
        const end = num(x.end_ns) && x.end_ns >= x.start_ns ? sec(x.end_ns + shift) : start
        min = Math.min(min, start)
        max = Math.max(max, end)
        const action = lane ? parse(x.action) : null
        const name =
          lanes[lane] +
          ' #' +
          (i + 1) +
          (lane ? ' ' + (action?.name || action?.tool || '') : '') +
          (x.ok === false ? ' · 失败' : '')
        spans.push({
          name,
          value: [start, end, lane],
          itemStyle: { color: colors[x.ok === false ? 4 : lane] },
        })
      }),
    )
  if (num(shift)) {
    for (const w of windows) {
      if (w.reason) continue
      const label = w.results.map((x) => x.name).join(' + ')
      spans.push({
        name: '轮间 #' + w.id + ' → #' + w.next + ' · ' + label +
          (w.mixed ? ' + Workload' : '') + ' · ' + fmt(duration(w), 3) + ' ms',
        value: [sec(w.start_ns + shift), sec(w.end_ns + shift), 2],
        itemStyle: { color: colors[3] },
      })
    }
  }
  series.push({
    type: 'custom',
    xAxisIndex: 4,
    yAxisIndex: 4,
    data: spans,
    encode: { x: [0, 1], y: 2 },
    clip: true,
    renderItem(params, api) {
      const [x, y] = api.coord([api.value(0), api.value(2)])
      const right = api.coord([api.value(1), api.value(2)])[0]
      return {
        type: 'rect',
        shape: { x, y: y - 10, width: Math.max(2, right - x), height: 20, r: 3 },
        style: { fill: api.visual('color') },
      }
    },
    tooltip: { formatter: (p) => esc(p.name) + '  ' + fmt(p.value[0], 4) + ' – ' + fmt(p.value[1], 4) + ' s' },
  })
  const ids = [0, 1, 2, 3, 4]
  const option = {
    grid: ids.map((i) => ({ left: 100, right: 32, top: 38 + i * 151, height: i === 4 ? 80 : 103 })),
    title: [
      ...tracks.map((t) => t[0]),
      '交互轨迹 · B 端' + (!num(shift) ? ' · 缺少时钟对，无法对齐' : !spans.length ? ' · 无事件' : ''),
    ].map((text, i) => ({ text, top: i * 151, left: 6, textStyle: { fontSize: 13, color: '#354560' } })),
    xAxis: ids.map((i) => ({
      ...axis,
      type: 'value',
      gridIndex: i,
      min,
      max: max > min ? max : min + 1,
      axisLabel: { show: i === 4, formatter: (x) => fmt(x, 4) + ' s' },
    })),
    yAxis: ids.map((i) =>
      i === 4
        ? {
            gridIndex: i,
            type: 'category',
            inverse: true,
            data: lanes,
            axisTick: { show: false },
            axisLine: { show: false },
          }
        : { ...axis, type: 'value', gridIndex: i, scale: i === 1, splitNumber: 3 },
    ),
    dataZoom: ['slider', 'inside'].map((type) => ({
      type,
      xAxisIndex: ids,
      filterMode: 'none',
      height: 19,
      bottom: 6,
      showDetail: false,
    })),
    series,
  }
  const note = server
    ? 'B 端整机含其他进程，网卡排除回环，磁盘可能重复统计分区。外部模型服务没有资源采样。' + clockNote
    : 'CPU、内存和块 I/O 属于 Harness，网络汇总 A 端非回环网卡。速率按采样区间平均，内存取最近一次已采样值。' +
      clockNote
  return panel(
    '运行联动时间线',
    hint(note + (device ? ' 块 I/O 仅显示所选设备，空计数留空。' : '')) +
      (windows.length ? hint('橙色代表含 Harness 工具的轮间区间，含调度与通信。缺少反馈或时间边界的轮次不绘制，详见「工具与轨迹」。') : '') +
      '<div id="timeline-readout"></div><div class="timeline-wrap">' +
      chart(option, null, 790) +
      '<i hidden></i></div>',
    '<small>移动查看 · 滚轮缩放 · 拖动平移 · 双击复位</small>' + chooseDevice + sideButtons(),
  )
}

function bindTimeline(c) {
  const out = $('#timeline-readout'),
    cursor = $('.timeline-wrap > i')
  const { series } = plots[0].option
  const spans = series.at(-1).data
  const units = [state.side === 'server' ? '%' : '核', 'MiB', 'KiB/s', 'KiB/s', 'KiB/s', 'KiB/s']
  function show(x) {
    const t = c.convertFromPixel({ xAxisIndex: 0 }, x)
    if (!num(t)) return
    cursor.hidden = false
    cursor.style.left = x + 'px'
    out.innerHTML =
      '<b>' +
      fmt(t, 4) +
      ' s</b>' +
      series
        .slice(0, 6)
        .map((s, i) => {
          const value = sampleAt(s.data, t, i === 1)
          return (
            '<span><i style="background:' +
            s.itemStyle.color +
            '"></i>' +
            s.name +
            ' <b>' +
            fmt(value, 3) +
            '</b> ' +
            units[i] +
            '</span>'
          )
        })
        .join('') +
      '<div></div>'
    out.lastChild.textContent =
      spans
        .filter(({ value: [a, b] }) => a <= t && t <= b)
        .map((s) => s.name)
        .join(' · ') || (spans.length ? '当前无交互' : '无可对齐事件')
  }
  show((c.getWidth() + 68) / 2)
  c.getZr().on('mousemove', ({ offsetX: x, offsetY: y }) => {
    if (y < 723 && x >= 100 && x <= c.getWidth() - 32) show(x)
  })
  c.on('datazoom', () => show(parseFloat(cursor.style.left)))
  c.on('finished', () => show(Math.min(c.getWidth() - 32, parseFloat(cursor.style.left))))
}

function statsFirstEvent(d) {
  return [...d.q, ...d.t]
    .map((x) => x.start_ns)
    .filter(num)
    .sort((a, b) => a - b)[0]
}
function sideButtons() {
  return (
    btn('A 端 · Harness', 'side', 'edge', state.side === 'edge' ? 'primary' : '') +
    btn('B 端 · 整机', 'side', 'server', state.side === 'server' ? 'primary' : '')
  )
}
function serverSummary(r, d) {
  const time = (rows) => fmt(div(stats(rows.map(duration), 'sum'), 1000), 3)
  return panel(
    'B 端 · 服务主机与调用',
    kv({
      '整机 CPU 忙碌 %': fmt(r.serverBusy),
      '已用内存峰值 MiB': fmt(r.serverMem),
      '整机接收 / 发送': bytes(r.serverRxBytes) + ' / ' + bytes(r.serverTxBytes),
      '观测窗口 s / 采样点': fmt(r.serverWall) + ' / ' + fmt(r.serverSamples),
      '网关请求累计 s': time(d.q),
      'Workload 调用累计 s': time(d.t),
      '模型首内容均值 ms': fmt(r.first),
      主机: d.env.server?.host,
    }) +
      hint(
        (d.b.length ? '整机采样含其他进程，窗口可能长于 A 端会话。' : '缺少 B 端整机采样。') +
          '调用时长按记录累加，可能重叠。网关耗时包含外部推理与传输。',
      ),
    btn('查看 B 端时间线 ›', 'serverTimeline', '', 'link'),
  )
}
