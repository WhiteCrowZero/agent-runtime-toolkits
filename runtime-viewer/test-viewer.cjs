const fs = require('node:fs')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const path = require('node:path')
const context = { Blob }
vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'src/data.js'), 'utf8'), context)
const { indexFiles, stats, score } = context
async function test() {
  const files = new Map()
  const write = (path, x) => files.set(path, new Blob([JSON.stringify(x)]))
  const r = {
    case_id: 'case',
    batch_id: 'batch',
    run_id: 'a',
    layout_version: 7,
    harness: 'pi',
    workload: 'simuhome',
    task_id: '01',
    trial: 1,
    seed: 42,
    reference: 'case/a',
  }
  write('batch/plan.json', {
    layout_version: 7,
    batch_id: 'batch',
    cases: { case: ['pi', 'simuhome', '01'], second: ['pi', 'simuhome', '02'] },
  })
  write('batch/batch.jsonl', r)
  write('batch/case/a/result.json', r)
  write('batch/case/a/manifest.json', { ...r, files: [] })
  write('batch/case/a/observer/meter.json', {
    meter: { start_ns: 0, end_ns: 2e9 },
    scope: { end: { 'cpu.stat': { usage_usec: 500000 } } },
  })
  write('batch/case/a/requests.jsonl', { start_ns: 0, first_content_ns: 4e6 })
  write('batch/case/a/instances/pi/resources/seconds.jsonl', { covered_ns: 1e9, memory_byte_ns: 1048576e9 })
  write('batch/case/old/result.json', { ...r, run_id: 'old' })
  function attach(id, group, n, src) {
    const p = 'scores/batch/a/' + id + '/'
    write(p + 'source.json', src)
    write(p + 'report.json', {
      ...r,
      schema_version: 1,
      evaluation_id: id,
      scope: 'episode',
      finished_ns: n,
      group,
      status: 'completed',
      native_metrics: { score: 0 },
    })
  }
  attach('one', 'g', 3, r)
  attach('two', 'g', 4, r)
  attach('other', 'g2', 5, r)
  attach('invalid', 'g', 6, { ...r, trial: 3 })
  const { batches } = await indexFiles(files, () => {})
  const [row, missing] = batches[0].rows
  assert.equal(batches[0].unused, 1)
  assert.equal(missing.execution_status, 'missing')
  assert.equal(row.wall, undefined)
  const load = (group) => context.loadMetrics(batches[0], group, () => {}, () => true)
  await load('core')
  await load('sample')
  assert.equal(row.requests, undefined)
  await load('extra')
  assert.equal(row.cores, 0.25)
  assert.equal(row.mem, 1)
  assert.equal(row.peak, null)
  const resident = { lifecycle_mode: 'resident' }
  const meter = { scope: { end: { 'memory.peak': 9 * 1048576 } } }
  const seconds = [{ sampled_peak_bytes: 1048576 }]
  context.summarize(resident, meter, seconds, [], [], [], [{ memory_bytes: 2 * 1048576 }])
  assert.equal(resident.peak, null)
  assert.equal(resident.sampled, 2)
  const isolated = { lifecycle_mode: 'isolated' }
  context.summarize(isolated, meter, seconds, [], [], [])
  assert.equal(isolated.peak, 9)
  assert.equal(isolated.sampled, 1)
  assert.equal(context.peakMetric([isolated]), 'peak')
  assert.equal(context.peakMetric([isolated, resident]), 'sampled')
  assert.equal(row.first, 4)
  assert.equal(row.tokens, null)
  assert.equal(row.missing, 1)
  assert.equal(row.invalid, 1)
  assert.equal(row.evaluation, 'selection_required')
  assert.equal(row.value, null)
  assert.equal(missing.value, null)
  score(row, 'g')
  assert.equal(row.selected.evaluation_id, 'two')
  assert.equal(row.value, 0)
  assert.equal(stats([0, null, 2]), 1)

  // The fast path must stop at the batch root, even for a directory with
  // previous attempts, and must not read request bodies for the overview.
  const opened = []
  const dir = (path) => ({
    name: path.split('/').at(-2),
    async getDirectoryHandle(name) { return dir(path + name + '/') },
    async getFileHandle(name) {
      const file = files.get(path + name)
      if (!file) throw Object.assign(Error(), { name: 'NotFoundError' })
      return { getFile: async () => {
        opened.push(path + name)
        return file
      } }
    },
    values() { throw Error('unexpected directory scan') },
  })
  const items = []
  await ui.collectDirectories([dir('batch/')], items)
  const fast = new Map(items)
  const indexed = await indexFiles(fast)
  const b = indexed.batches[0]
  assert.deepEqual(opened, ['batch/plan.json', 'batch/batch.jsonl'])
  assert.equal(b.rows[0].run_id, 'a')
  await context.loadMetrics(b, 'core', () => {}, () => true)
  assert.equal(b.rows[0].cores, 0.25)
  assert.deepEqual(opened.slice(2), ['batch/case/a/result.json', 'batch/case/a/observer/meter.json'])
  b.coreReady = true
  for (const [path, file] of files) if (path.startsWith('scores/')) fast.set(path, file)
  const appended = (await indexFiles(fast, () => {}, [b])).batches[0]
  assert.equal(appended.coreReady, true)
  assert.equal(appended.rows[0].cores, 0.25)
  assert.equal(appended.rows[0].reports.length, 3)
  const cache = {}
  await ui.loadDetail(b.rows[0], 8, cache)
  assert.equal(opened.length, 4)
  await ui.loadDetail(b.rows[0], 3, cache)
  await ui.loadDetail(b.rows[0], 3, cache)
  assert.deepEqual(opened.slice(4), ['batch/case/a/requests.jsonl'])
  write('batch/case/a/result.json', { ...r, seed: 99 })
  const stale = (await indexFiles(fast)).batches[0].rows[0]
  assert.equal(await context.verifyRun(stale), false)
  assert.equal(stale.execution_status, 'unavailable')
  assert.equal(stale.reports.length, 0)
  console.log('v7 data checks passed')
}
test()

const ui = { window: {}, document: { querySelector: () => null } }
for (const file of ['data.js', 'app.js', 'detail.js', 'lifecycle.js'])
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'src', file), 'utf8'), ui)
const samples = [
  { score: 0 },
  { average_points: 1 },
  { reward: 0.375 },
  { score: 1 },
  { score: { passed: false } },
  { score: null },
]
ui.rows = samples.map((native_metrics, id) => {
  const row = {
    id,
    run_id: 'run' + id,
    case_id: String(id),
    harness: 'pi',
    workload: 'test',
    issues: [],
    reports: [{ status: 'completed', native_metrics }],
  }
  ui.score(row)
  return row
})
assert.deepEqual(
  ui.rows.map((r) => r.value),
  [0, 1, 0.375, 1, null, null],
)
assert.deepEqual({ ...ui.scoreCounts(ui.rows) }, { one: 2, zero: 1, other: 1, none: 2 })
const inUI = (code) => vm.runInNewContext(code, ui)
inUI("batch = {rows}; state = initial(); state.sort = 'value'; filtered = filterScores(filterScope())")
assert.deepEqual([...inUI('filtered.map(r => r.value)')], [0, 0.375, 1, 1, null, null])
assert.match(ui.list(), /class="points zero"[^>]*>0<\/button>/)
assert.match(ui.list(true), /class="points other"[^>]*>0.375<\/button>/)
inUI("state.desc = true; state.band = 'zero'")
assert.deepEqual([...ui.filterScores(ui.rows)], [ui.rows[0]])
inUI("state.band = ''")
assert.deepEqual(
  ui.filterScores(ui.rows).map((r) => r.value),
  [1, 1, 0.375, 0, null, null],
)
assert.match(ui.scoreNotes({ required_actions: [{ invoked: false, tool: '<device>' }] }), /&lt;device&gt;/)
assert.equal(ui.scoreNotes({ targets_eval: [{ ok: true }] }), '')
assert.match(ui.scoreNotes({ terminal: { won: false }, average_steps: 50 }, 'step_limit'), /50 步/)
assert.equal(ui.scoreNotes({ terminal: { won: true } }), '')
assert.match(ui.scoreNotes({
  env_assertions: [{ met: false, env_assertion: { func_name: 'amount' } }],
  action_checks: [{ action_match: false, action: { name: 'refuel', arguments: { gb: 2 } } }],
}, '', [{ action: '{"name":"refuel","arguments":{"gb":1}}' }]), /amount.*refuel.*2.*轨迹.*1/)

const media = {
  $: () => ({ replaceChildren() {} }),
  batch: { rows: [{ files: new Map() }] },
  state: { run: 0 },
}
vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'src/media.js'), 'utf8'), media)
const ref = { image_ref: 'media/frame_000000.png' }
const inline = 'data:image/png;base64,AA=='
const source = { type: 'image', mimeType: 'image/png', data: 'AA==' }
assert.deepEqual([...media.imageSources([source, { image_url: ref }])], [inline, ref.image_ref])
assert.equal(media.frameSrc(ref.image_ref), '')
media.batch.rows[0].files.set(ref.image_ref, { png: 'AA==' })
assert.equal(media.frameSrc(ref.image_ref), inline)
assert.equal(media.frameSrc('../' + ref.image_ref), '')
assert.equal(media.frameSrc('https://example.com/' + ref.image_ref), '')

const { timelineClock, sampleAt, intervalRates, blockCounters } = context
const clocks = { edge: { mono_ns: 300, utc_ns: 400 }, server: { mono_ns: 20, utc_ns: 420 } }
assert.equal(timelineClock(clocks).shift, 300)
assert.equal(timelineClock(clocks, { operation: 'next', start_ns: 240 }).shift, 220)
assert.equal(timelineClock({}).shift, null)
assert.equal(timelineClock({ edge: { boot_id: 'one' }, server: { boot_id: 'one' } }).shift, 0)
const rates = intervalRates(
  [
    { t_mono_ns: 0, v: 0 },
    { t_mono_ns: 2e9, v: 4096 },
    { t_mono_ns: 3e9, v: 0 },
  ],
  ['v'],
  1024,
)
assert.equal(sampleAt(rates, 1e9), 2)
assert.equal(sampleAt(rates, 1e9, true), null)
assert.equal(sampleAt(rates, 2e9), 2)
assert.equal(sampleAt(rates, 3e9), null)
assert.equal(sampleAt(rates, 4e9, true), null)
const disks = { 'io.stat': '8:0 rbytes=100 wbytes=3\n252:0 rbytes=100 wbytes=3' }
assert.equal(blockCounters(disks, '8:0').read, 100)
assert.equal(blockCounters(disks, '252:0').write, 3)
assert.equal(blockCounters({ 'io.stat': '' }, '8:0').read, null)
assert.equal(blockCounters({}, '8:0').read, null)
const ask = { ok: true, end_ns: 100, calls: [{ id: 'a', name: 'bash' }, { id: 'b', name: 'read' },
  { id: 'c', name: 'edge_workload' }] }
const next = { start_ns: 120, input: { messages: [
  { role: 'tool', tool_call_id: 'a', content: '[took 1.25s]' },
  { role: 'tool', tool_call_id: 'b' },
] } }
const ranges = context.localToolWindows([ask, next], 'oh-my-pi')
assert.equal(ranges.length, 1)
assert.equal(ranges[0].results.length, 2)
assert.equal(ranges[0].results[0].reported, 1.25)
assert.equal(ranges[0].mixed, true)
assert.equal(ranges[0].end_ns, 120)
assert.equal(context.localToolWindows([ask])[0].end_ns, null)
assert.equal(context.localToolWindows([ask, { start_ns: 120 }])[0].end_ns, null)
assert.equal(context.localToolWindows([ask, { ...next, start_ns: 90 }])[0].end_ns, null)

const processRow = (sequence, process_id = 'p') => ({
  run_id: 'run' + sequence, sequence, process_id, lifecycle_mode: 'resident',
  life: { events: { previous: { t_mono_ns: sequence - 1 }, session_closed: { t_mono_ns: sequence } } },
})
const groups = ui.processGroups([processRow(2), processRow(1), processRow(4), processRow(5, 'restart')])
assert.equal(groups.length, 2)
assert.deepEqual([...ui.processParts(groups[0])].map(g => g.length), [2, 1])
const memory = ui.memoryWindow([{ memory_bytes: 1048576 }, { memory_bytes: 0 }])
assert.equal(memory.memDelta, -1)
assert.equal(memory.memRange, 1)
assert.equal(ui.memoryWindow([]).memDelta, null)
const server = {}
ui.summarizeServer(server, [0, 1].map(i => ({
  t_mono_ns: i * 1e9, cpu: { ticks: { idle: i * 7, user: i * 2, iowait: i } },
  network: { lo: { rx_bytes: 300 * i }, eth0: { rx_bytes: i * 50 } },
})))
assert.equal(server.serverBusy, 20)
assert.equal(server.serverRxBytes, 50)
assert.equal(server.serverMem, null)
