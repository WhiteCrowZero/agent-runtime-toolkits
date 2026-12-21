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
  assert.equal(row.cores, 0.25)
  assert.equal(row.mem, 1)
  assert.equal(row.peak, null)
  assert.equal(row.first, 4)
  assert.equal(row.tokens, null)
  assert.equal(row.missing, 1)
  assert.equal(row.invalid, 1)
  assert.equal(row.evaluation, 'selection_required')
  score(row, 'g')
  assert.equal(row.selected.evaluation_id, 'two')
  assert.equal(row.value, 0)
  assert.equal(stats([0, null, 2]), 1)
  console.log('v7 data checks passed')
}
test()
