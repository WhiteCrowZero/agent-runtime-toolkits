// Directory paths are keys in the user's selection. Never fetch a path from a record.
const num = Number.isFinite,
  uniq = (a) => [...new Set(a)],
  sum = (a) => a.reduce((x, y) => x + y, 0)
function stats(a, kind = 'mean') {
  const v = a.filter(num)
  if (!v.length) return null
  if (kind === 'sum') return sum(v)
  if (kind === 'mean') return sum(v) / v.length
  if (kind === 'max') return v.reduce((x, y) => Math.max(x, y))
  v.sort((x, y) => x - y)
  const i = (v.length - 1) * (kind === 'p95' ? 0.95 : 0.5)
  return v[Math.floor(i)] + (v[Math.ceil(i)] - v[Math.floor(i)]) * (i % 1)
}
const div = (x, y) => (num(x) && y > 0 ? x / y : null),
  delta = (b, a) => (num(a) && num(b) ? b - a : null)
const ms = (b, a) => div(delta(b, a), 1e6),
  duration = (x) => ms(x.end_ns, x.start_ns)
const MiB = 1048576
function peakMetric(rows) {
  // Do not mix kernel high-water marks and sampled maxima in one series.
  return rows.some((r) => !num(r.peak) && num(r.sampled)) ? 'sampled' : 'peak'
}
function summarize(r, { meter = {}, scope = {}, observer = {} }, seconds, req, tools, net, light = []) {
  const end = scope.end || {},
    cpu = end['cpu.stat'] || {},
    covered = sum(seconds.map((x) => x.covered_ns))
  const rx = net?.filter((x) => x.role === 'tool')
  const total = (rows, key) =>
    rows?.length === 0
      ? 0
      : stats(
          (rows || []).map((x) => x[key]),
          'sum',
        )
  const bytes = (rows) =>
    rows
      ? stats(
          rows.flatMap((x) => [x.request_bytes, x.response_bytes]),
          'sum',
        )
      : null
  const first = (req || []).map((x) => ms(x.first_content_ns, x.start_ns))
  const wall = div(duration(meter), 1000),
    cpuTime = div(cpu.usage_usec, 1e6)
  const usage = (req || []).map((x) => x.usage || {})
  Object.assign(r, {
    wall,
    ...memoryWindow(light),
    localCalls: req
      ? sum(req.map((x) => localCalls(x).length))
      : null,
    cpu: cpuTime,
    cores: div(cpuTime, wall),
    peak: r.lifecycle_mode === 'resident' ? null : div(end['memory.peak'], MiB),
    mem: div(sum(seconds.map((x) => x.memory_byte_ns)), covered * MiB),
    covered: seconds.length ? covered / 1e9 : null,
    sampled: div(
      // The last boundary sample has no following interval in seconds.jsonl.
      stats(
        light.map((x) => x.memory_bytes),
        'max',
      ) ??
        stats(
          seconds.map((x) => x.sampled_peak_bytes),
          'max',
        ),
      MiB,
    ),
    requests: req?.length,
    rounds: req ? uniq(req.map((x) => x.turn_id).filter((v) => v != null)).length : null,
    tools: tools?.length,
    feedback: tools?.filter((x) => x.feedback_request).length,
    tokens: req ? total(usage, 'total_tokens') : null,
    missing: req?.filter((x) => !num(x.usage?.total_tokens)).length,
    known: total(req, 'estimated_usd'),
    cost: req?.every((x) => num(x.estimated_usd)) ? total(req, 'estimated_usd') : null,
    first: stats(first),
    p95: stats(first, 'p95'),
    modelBytes: bytes(req),
    toolBytes: bytes(rx),
    observer: div(observer.end?.['cpu.stat']?.usage_usec, 1000),
    samples: meter.samples,
    missed: meter.missed,
    dropped: meter.dropped,
    verified: scope.verified,
    exit: meter.exit_code,
  })
}
function score(r, group) {
  const valid = r.reports.filter((x) => x.status === 'completed' && (!group || group === x.group))
  const choose = uniq(valid.map((x) => x.group)).length > 1
  const selected = choose ? null : valid.at(-1)
  const m = selected?.native_metrics
  r.evaluation = choose
    ? 'selection_required'
    : selected?.status ||
      r.reports.at(-1)?.status ||
      (r.invalid ? 'invalid' : r.blocked ? 'blocked' : 'pending')
  r.selected = selected
  const value = m?.reward ?? m?.average_points ?? m?.score
  r.value = num(value) ? value : null
}
function scoreBand(value) {
  if (!num(value)) return 'none'
  return value === 1 ? 'one' : value === 0 ? 'zero' : 'other'
}
function scoreCounts(rows) {
  const counts = { one: 0, zero: 0, other: 0, none: 0 }
  for (const row of rows) counts[scoreBand(row.value)]++
  return counts
}
function sameSource(r, s) {
  return [
    'batch_id',
    'case_id',
    'run_id',
    'reference',
    'workload',
    'task_id',
    'harness',
    'task_set',
    'split',
    'trial',
    'seed',
  ].every((k) => s[k] === r[k])
}
const base = (p) => p.slice(0, p.lastIndexOf('/') + 1)
async function pool(items, fn) {
  let i = 0
  await Promise.all(
    Array.from({ length: 6 }, async () => {
      while (i < items.length) await fn(items[i++])
    }),
  )
}
async function read(file, issues = [], name = '') {
  if (!file) return
  try {
    const s = await file.text()
    if (!name.endsWith('.jsonl')) return JSON.parse(s)
    const out = []
    for (const [i, line] of s.split('\n').entries())
      if (line.trim()) {
        try {
          const o = JSON.parse(line)
          if (!o || typeof o !== 'object') throw Error()
          out.push(o)
        } catch {
          issues.push(name + ' 第 ' + (i + 1) + ' 行无法解析')
        }
      }
    return out
  } catch {
    issues.push(name + ' 读取失败')
  }
}
const from = (r, name) => read(r.files.get(name), r.issues, name)
const resources = (r, name) => from(r, 'instances/' + r.harness + '/resources/' + name + '.jsonl')
async function indexFiles(files, progress) {
  const batches = new Map(),
    issues = [],
    folders = new Map(),
    runs = new Map(),
    scores = [],
    paths = [...files.keys()]
  function batch(id) {
    if (!batches.has(id)) batches.set(id, { id, name: id, plan: {}, rows: [], aggregates: [], index: [] })
    return batches.get(id)
  }
  const roots = new Set(
    paths.filter((p) => /\/(result|report)\.json$/.test(p) && !p.endsWith('/native/result.json')).map(base),
  )
  for (const p of paths) {
    let dir = base(p)
    while (dir && !roots.has(dir)) dir = base(dir.slice(0, -1))
    if (dir) {
      if (!folders.has(dir)) folders.set(dir, new Map())
      folders.get(dir).set(p.slice(dir.length), files.get(p))
    }
  }
  await pool(
    paths.filter((p) => p.endsWith('/plan.json')),
    async (p) => {
      const plan = await read(files.get(p), issues, p)
      if (plan?.layout_version !== 7 || !plan.batch_id) return
      Object.assign(batch(plan.batch_id), {
        plan,
        name: base(p).split('/').at(-2),
        index: (await read(files.get(base(p) + 'batch.jsonl'), issues, 'batch.jsonl')) || [],
      })
    },
  )
  let n = 0
  await pool([...folders], async ([path, map]) => {
    const name = map.has('report.json') ? 'report.json' : 'result.json'
    const raw = await read(map.get(name), issues, path + name)
    if (!raw?.batch_id) return
    if (name === 'report.json') {
      if (raw.schema_version !== 1 || raw.evaluation_id !== path.split('/').at(-2)) return
      const source = await read(map.get('source.json'), issues, path + 'source.json')
      scores.push({ raw, source, map })
      return
    }
    if (raw.layout_version !== 7 || !raw.run_id) return
    const r = { ...raw, files: map, issues: [], reports: [], invalid: 0 }
    const evaluation = await from(r, 'workload/evaluation-input.json')
    r.requires_llm_judge ??= evaluation?.judge
    r.blocked = evaluation?.error
    const manifest = await from(r, 'manifest.json')
    if (!manifest || manifest.run_id !== r.run_id || manifest.batch_id !== r.batch_id)
      r.issues.push('清单缺失或身份不符')
    for (const f of manifest?.files || []) if (!map.has(f)) r.issues.push('缺少 ' + f)
    try {
      attachLifecycle(r, await from(r, 'observer/lifecycle.json'))
      summarizeServer(r, (await from(r, 'remote/system.jsonl')) || [])
      summarize(
        r,
        (await from(r, 'observer/meter.json')) || {},
        (await resources(r, 'seconds')) || [],
        await from(r, 'requests.jsonl'),
        await from(r, 'tools.jsonl'),
        await from(r, 'remote/network.jsonl'),
        (await resources(r, 'light')) || [],
      )
    } catch {
      r.issues.push('指标格式异常')
    }
    runs.set(r.batch_id + '/' + r.run_id, r)
    if (++n % 10 === 0) progress('已读取 ' + n + ' 条运行…')
  })
  for (const r of runs.values()) batch(r.batch_id).rows.push(r)
  for (const { raw, source, map } of scores) {
    const b = batches.get(raw.batch_id)
    if (!b) continue
    if (raw.scope === 'batch') {
      if (
        source?.batch_id === b.id &&
        Array.isArray(source.members) &&
        JSON.stringify(source.members) === JSON.stringify(raw.members)
      )
        b.aggregates.push(raw)
      else issues.push('批次汇总来源不符 ' + raw.evaluation_id)
      continue
    }
    const r = runs.get(raw.batch_id + '/' + raw.run_id)
    if (!r) continue
    if (
      !source ||
      !raw.native_metrics ||
      !num(raw.finished_ns) ||
      !['completed', 'failed', 'blocked', 'unsupported'].includes(raw.status) ||
      (raw.status === 'completed' && !Object.keys(raw.native_metrics).length) ||
      !sameSource(r, raw) ||
      !sameSource(r, source) ||
      raw.scope !== 'episode'
    ) {
      r.invalid++
      continue
    }
    r.reports.push(raw)
    for (const [k, v] of map) r.files.set('scores/' + raw.evaluation_id + '/' + k, v)
  }
  for (const b of batches.values()) {
    const rows = b.rows,
      byId = new Map(rows.map((r) => [r.run_id, r])),
      active = new Map(b.index.map((x) => [x.case_id, x]))
    const planned = Object.entries(b.plan.cases || {})
    if (planned.length) {
      b.rows = planned.map(([case_id, [harness, workload, task_id]]) => {
        const rec = active.get(case_id),
          found = rec ? byId.get(rec.run_id) : null
        if (
          found?.case_id === case_id &&
          found.harness === harness &&
          found.workload === workload &&
          found.task_id === task_id &&
          sameSource(found, rec)
        )
          return found
        return {
          case_id,
          harness,
          workload,
          task_id,
          ...b.plan.trials_by_case?.[case_id],
          execution_status: rec ? 'unavailable' : 'missing',
          issues: rec ? ['活动索引对应的运行缺失或身份不符'] : [],
          reports: [],
          files: new Map(),
        }
      })
      b.unused = rows.length - b.rows.filter((r) => r.run_id).length
    } else rows.sort((a, b) => a.case_id.localeCompare(b.case_id))
    b.rows.forEach((r, i) => {
      r.id = i
      r.reports.sort(
        (a, b) => a.finished_ns - b.finished_ns || a.evaluation_id.localeCompare(b.evaluation_id),
      )
      score(r)
    })
  }
  return { batches: [...batches.values()].sort((a, b) => a.name.localeCompare(b.name)), issues }
}

// The server records its clock when creating the run in /next, before opening
// the workload. The response may take minutes, so its midpoint is unsuitable.
function timelineClock({ edge: a, server: b }, control) {
  if (a?.boot_id && a.boot_id === b?.boot_id) return { shift: 0, note: '同机单调时钟。' }
  if (control?.operation === 'next' && num(control.start_ns) && num(b?.mono_ns))
    return {
      shift: control.start_ns - b.mono_ns,
      note: '跨主机按 next 发起与服务端创建运行的时间估算，事件可能因传输和调度延迟而提前。',
    }
  if (![a?.mono_ns, a?.utc_ns, b?.mono_ns, b?.utc_ns].every(num))
    return { shift: null, note: '缺少对齐依据，未叠加 B 端事件。' }
  return {
    shift: a.mono_ns - b.mono_ns + (b.utc_ns - a.utc_ns),
    note: '跨主机按 UTC 估算，时钟偏差可能使轨迹错位。',
  }
}

function intervalRates(rows, keys, divisor) {
  return rows.map((x, i) => {
    const prev = rows[i - 1]
    const seconds = div(delta(x.t_mono_ns, prev?.t_mono_ns), 1e9)
    return [
      x.t_mono_ns,
      ...keys.map((k) => {
        const diff = delta(x[k], prev?.[k])
        return num(diff) && diff >= 0 ? div(diff, seconds * divisor) : null
      }),
    ]
  })
}

function blockDevices(raw) {
  return typeof raw === 'string' ? raw.match(/^\d+:\d+(?=\s)/gm) || [] : []
}

function blockCounters(x, device) {
  const raw = x['io.stat']
  const line = typeof raw === 'string' && raw.split('\n').find((s) => s.split(/\s+/, 1)[0] === device)
  const fields = line ? Object.fromEntries(line.split(/\s+/).slice(1).map((s) => s.split('='))) : {}
  const count = (k) => (/^\d+$/.test(fields[k]) ? Number(fields[k]) : null)
  return { t_mono_ns: x.t_mono_ns, read: count('rbytes'), write: count('wbytes') }
}

function localCalls(x) {
  return (x.delivered_calls ?? x.calls ?? []).filter((c) => c.name && !/workload$/i.test(c.name))
}

// One gateway gap per round, even when tools are concurrent or mixed with Workload calls.
function localToolWindows(requests, harness) {
  const rows = []
  const agent = requests.map((q, i) => ({ q, id: i + 1 })).filter(({ q }) => q.role !== 'auxiliary')
  for (const [i, { q, id }] of agent.entries()) {
    const calls = localCalls(q)
    if (!calls.length) continue
    const next = agent[i + 1]
    const input = q.input?.messages || []
    const feedback = next?.q.input?.messages || []
    const results = calls.map((call) => {
      const matches = (m) => m.role === 'tool' && m.tool_call_id === call.id
      const found = feedback.filter(matches)
      const linked = !!call.id && found.length === 1 && !input.some(matches) &&
        calls.filter((c) => c.id === call.id).length === 1
      // A rounded text notice is only supporting evidence, never a pair of timestamps.
      const notice = linked && harness === 'oh-my-pi' && call.name === 'bash' &&
        typeof found[0].content === 'string' &&
        found[0].content.match(/(?:^|\n)\[took (\d+\.\d{2})s\](?:\n\n\[(?:exit code -?\d+|Some lines truncated [^\]\n]+)\])?\s*$/)
      return { name: call.name, linked, reported: notice ? Number(notice[1]) : null }
    })
    const gap = delta(next?.q.start_ns, q.end_ns)
    const reason = !q.ok || q.dropped_bytes ? '响应不完整'
      : !next ? '没有下一轮'
      : !results.every((x) => x.linked) ? '回执不完整'
      : !num(gap) || gap < 0 ? '时间边界无效' : ''
    const mixed = calls.length !== (q.delivered_calls ?? q.calls).length
    rows.push({
      id, next: next?.id, results, mixed, reason,
      start_ns: q.end_ns, end_ns: reason ? null : next.q.start_ns,
    })
  }
  return rows
}

// Rates describe the interval ending at the sample. Memory holds its last observed value.
function sampleAt(points, t, hold = false) {
  let lo = 0,
    hi = points.length
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (points[mid][0] < t) lo = mid + 1
    else hi = mid
  }
  if (!points.length || t < points[0][0] || lo === points.length) return null
  return points[hold && points[lo][0] > t ? lo - 1 : lo][1]
}

function field(raw, key) {
  if (raw && typeof raw === 'object') return raw[key]
  const v = String(raw ?? '')
    .split('\n')
    .find((l) => l.startsWith(key + ' ') || l.startsWith(key + ':'))
    ?.split(/\s+/)[1]
  return v != null ? Number(v) : null
}
function hostRows(rows) {
  return rows.map((x) => {
    const ticks = x.cpu?.ticks
      ? Object.values(x.cpu.ticks)
      : x['/proc/stat']?.split('\n')[0].split(/\s+/).slice(1, 9).map(Number)
    const mem = (k) => x.memory_bytes?.[k] ?? (field(x['/proc/meminfo'], k) ?? NaN) * 1024
    const network = x.network || {},
      disk = x.disk || {}
    for (const l of x['/proc/net/dev']?.split('\n').slice(2) || []) {
      const [dev, ...v] = l.trim().split(/[:\s]+/)
      if (dev) network[dev] = { rx_bytes: +v[0], tx_bytes: +v[8] }
    }
    for (const l of x['/proc/diskstats']?.split('\n') || []) {
      const v = l.trim().split(/\s+/)
      if (v[2]) disk[v[2]] = { read_bytes: +v[5] * 512, write_bytes: +v[9] * 512 }
    }
    return {
      ...x,
      network,
      disk,
      total: ticks ? sum(ticks) : null,
      idle: x.cpu?.ticks?.idle ?? ticks?.[3],
      wait: x.cpu?.ticks?.iowait ?? ticks?.[4],
      available: mem('MemAvailable') / MiB,
      used: (mem('MemTotal') - mem('MemAvailable')) / MiB,
      load: parseFloat(x['/proc/loadavg']),
      temp: div(x.temperature_millidegrees_c ?? parseFloat(x['/sys/class/thermal/thermal_zone0/temp']), 1000),
      freq: div(
        x.frequency_khz ?? parseFloat(x['/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq']),
        1000,
      ),
    }
  })
}

function memoryWindow(light) {
  const values = light.map((x) => x.memory_bytes).filter(num)
  const start = div(values[0], MiB),
    end = div(values.at(-1), MiB)
  const high = stats(values, 'max')
  const low = values.length ? values.reduce((a, b) => Math.min(a, b)) : null
  return { memStart: start, memEnd: end, memDelta: delta(end, start), memRange: div(delta(high, low), MiB) }
}

const phaseSpec = {
  startup: ['进程启动', 'process_start', 'harness_ready', '#8261d3'],
  idle: ['题前空闲', 'previous', 'session_start', '#c3ccdc'],
  waiting: ['就绪等待', 'harness_ready', 'task_submit', '#c3ccdc'],
  setup: ['会话准备', 'session_start', 'task_submit', '#db962b'],
  task: ['任务执行', 'task_submit', 'task_done', '#3867e8'],
  cleanup: ['会话清理', 'task_done', 'session_closed', '#079e88'],
  shutdown: ['进程退出', 'session_closed', 'process_exit', '#d96180'],
}
function attachLifecycle(r, life) {
  if (!life?.events || !life.phases) return
  if (
    (life.session_id && life.session_id !== r.run_id) ||
    (life.process_id && (life.process_id !== r.process_id || life.sequence !== r.sequence))
  ) {
    r.issues.push('生命周期与运行身份不符')
    return
  }
  r.life = life
  for (const k of Object.keys(phaseSpec)) r[k + 'Ms'] = div(life.phases[k]?.wall_ns, 1e6)
}
function processGroups(rows) {
  const groups = new Map()
  for (const r of rows) {
    if (!r.run_id) continue
    const resident = r.lifecycle_mode === 'resident' && r.process_id && Number.isInteger(r.sequence)
    const key = JSON.stringify([
      r.batch_id,
      r.harness,
      r.workload,
      resident ? 'process' : 'run',
      resident ? r.process_id : r.run_id,
    ])
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(r)
  }
  return [...groups.values()].map((g) => g.sort((a, b) => a.sequence - b.sequence))
}
function hostCounters(rows) {
  return rows.map((x) => {
    function total(devices, key) {
      return devices.length && devices.every((v) => num(v[key])) ? sum(devices.map((v) => v[key])) : null
    }
    const net = Object.entries(x.network)
      .filter(([k]) => k !== 'lo' && k !== 'loopback0')
      .map(([, v]) => v)
    const disk = Object.values(x.disk)
    return {
      ...x,
      rx: total(net, 'rx_bytes'),
      tx: total(net, 'tx_bytes'),
      read: total(disk, 'read_bytes'),
      write: total(disk, 'write_bytes'),
    }
  })
}
function hostBusy(x, prev) {
  const diff = (k) => delta(x?.[k], prev?.[k])
  const total = diff('total'),
    idle = diff('idle'),
    wait = diff('wait')
  return [total, idle, wait].every((v) => num(v) && v >= 0) && total >= idle + wait
    ? div((total - idle - wait) * 100, total)
    : null
}
function summarizeServer(r, source) {
  const rows = hostCounters(hostRows(source))
  const first = rows[0],
    last = rows.at(-1)
  const inc = (k) => {
    const v = delta(last?.[k], first?.[k])
    return rows.length > 1 && num(v) && v >= 0 ? v : null
  }
  Object.assign(r, {
    serverSamples: rows.length || null,
    serverWall: div(inc('t_mono_ns'), 1e9),
    serverBusy: hostBusy(last, first),
    serverMem: stats(
      rows.map((x) => x.used),
      'max',
    ),
    serverRxBytes: inc('rx'),
    serverTxBytes: inc('tx'),
  })
}
