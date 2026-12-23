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
    cpu: cpuTime,
    cores: div(cpuTime, wall),
    peak: r.lifecycle_mode === 'resident' ? null : div(end['memory.peak'], MiB),
    mem: div(sum(seconds.map((x) => x.memory_byte_ns)), covered * MiB),
    covered: seconds.length ? covered / 1e9 : null,
    sampled: div(
      // The last boundary sample has no following interval in seconds.jsonl.
      stats(light.map((x) => x.memory_bytes), 'max') ??
        stats(seconds.map((x) => x.sampled_peak_bytes), 'max'),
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

function blockCounters(x) {
  const raw = x['io.stat']
  const total = (key) => {
    if (typeof raw !== 'string') return null
    const values = raw
      .trim()
      .split(/\s+/)
      .filter((t) => t.startsWith(key + '='))
      .map((t) => Number(t.split('=')[1]))
    return values.length || !raw.trim() ? sum(values) : null
  }
  return { t_mono_ns: x.t_mono_ns, read: total('rbytes'), write: total('wbytes') }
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
