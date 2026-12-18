// Run with Node.js 22+. Only built-in modules and synthetic archives are used.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInThisContext } = require('node:vm');
const { test } = require('node:test');
const read = (name) => readFileSync(__dirname + '/src/' + name + '.js', 'utf8');
global.self = global;
runInThisContext(read('worker').replace('/*EVIDENCE*/', () => read('evidence')));

function archive(state, phase = 'model_request', status = 'error', extra = {}) {
  const files = {
    'inputs.json': { task_id: 'example' },
    'result.json': {
      execution_status: state,
      errors: [],
      collection_status: 'complete',
      timing: { end_mono_ns: 300e9 },
    },
    'config.resolved.json': { task_timeout_s: 300 },
    'events.jsonl': {
      phase,
      status,
      turn_id: 3,
      event_id: 'abc',
      start_mono_ns: 4e9,
      end_mono_ns: status === 'incomplete' ? null : 7e9,
    },
    ...extra,
  };
  return Object.fromEntries(
    Object.entries(files).map(([k, v]) => [k, new Blob([typeof v === 'string' ? v : JSON.stringify(v)])]),
  );
}
async function check(files, expected) {
  const { diagnosis: d } = await parse(files, true);
  let early;
  const run = await parse(files, false, (x) => {
    early = x;
  });
  for (const x of [d, early.diagnosis, run.diagnosis]) assert.equal(x.group, expected);
  assert.equal(run.task, 'example');
  return run;
}
test('Pi message and line number survive a damaged row', async () => {
  const run = await check(
    archive('exited_error', undefined, undefined, {
      'native/session.jsonl': '{\n{"message":{"role":"assistant","errorMessage":"Connection error."}}',
    }),
    '模型连接失败',
  );
  assert.equal(run.diagnosis.evidence[0].line, 2);
  assert.ok(run.notes.some((x) => x.includes('损坏')));
});
test('OpenHands keeps underlying TLS evidence ahead of wrappers', async () => {
  const run = await check(
    archive('exited_error', undefined, undefined, {
      'native/stderr.log':
        'Traceback\nhttpcore.ConnectError: [SSL: UNEXPECTED_EOF_WHILE_READING]\nopenai.APIConnectionError: Connection error.',
    }),
    '模型连接中断 · TLS',
  );
  assert.match(run.diagnosis.evidence[0].text, /httpcore/);
  assert.equal(run.diagnosis.primary.turn, 3);
});
test('request timeout differs from termination at the task deadline', async () => {
  await check(
    archive('exited_error', undefined, undefined, { 'native/stderr.log': 'Error: Request timed out.' }),
    '模型请求超时',
  );
  await check(archive('timeout', undefined, 'incomplete'), '模型请求未结束时超时');
  const run = await check(archive('timeout', 'tool_execute', 'incomplete'), '工具未结束时超时');
  assert.equal(run.diagnosis.tailStart, 4);
});
test('step prompt requires both a limit message and a terminal prompt', async () => {
  const msg = 'Limits exceeded. Limits: 12 steps\nNew step limit: ';
  await check(archive('timeout', 'tool_execute', 'ok', { 'native/stdout.log': msg }), '步数上限后超时');
  await check(
    archive('timeout', 'tool_execute', 'ok', { 'native/stdout.log': msg + '15\ncontinued' }),
    '运行超时',
  );
});
test('submitted placeholder, earlier nonzero code and exact native tool IDs', async () => {
  const first = { phase: 'tool_execute', status: 'error', event_id: 'xyz', start_mono_ns: 1e9, end_mono_ns: 2e9 };
  const files = archive('completed', 'tool_execute', 'submitted', {
    'tool-calls.jsonl':
      '{"event_id":"xyz","tool_call_id":"a","returncode":127,"exec_steps":[{"argv":["sh","-c","missing"]}]}\n{"event_id":"abc","tool_call_id":"b","returncode":0,"observation_returncode":-1}',
    'native/trajectory.json': {
      messages: [{ role: 'tool', tool_call_id: 'a', extra: { raw_output: 'not found' } }],
    },
  });
  files['events.jsonl'] = new Blob([JSON.stringify(first), '\n', files['events.jsonl']]);
  const r = await check(files, '执行完成');
  assert.deepEqual(
    r.diagnosis.steps.map((e) => e.bad),
    [true, false],
  );
  assert.equal(r.tools[0].command, 'sh -c missing');
  assert.equal(r.tools[0].output.text, 'not found');
  assert.equal(r.tools[1].output, undefined);
});
test('cancellation overrides OOM and verification stays separate', async () => {
  await check(
    archive(null, undefined, undefined, {
      'result.json': { execution_status: 'cancelled', flags: { task_oom_killed: true } },
    }),
    '运行中断',
  );
  await check(
    archive(null, undefined, undefined, {
      'result.json': { execution_status: 'completed', validation_status: 'failed' },
    }),
    '验证失败',
  );
});
test('parent links distinguish failed tools from a later model timeout', async () => {
  const records = [
    { phase: 'tool_dispatch', event_id: 'dispatch', turn_id: 3 },
    { phase: 'tool_execute', event_id: 'tool', parent_event_id: 'dispatch', turn_id: 3 },
    { phase: 'docker_exec', event_id: 'docker', parent_event_id: 'tool', turn_id: 3, returncode: 127 },
    { phase: 'model_turn', event_id: 'turn', turn_id: 4, error_type: 'LLMTimeoutError' },
    { phase: 'model_request', event_id: 'req', parent_event_id: 'turn', turn_id: 4, error_type: 'Timeout' },
  ].map((e, i) => ({ ...e, status: 'error', start_mono_ns: i * 1e9, end_mono_ns: (i + 1) * 1e9 }));
  const r = await check(
    archive('exited_error', undefined, undefined, {
      'events.jsonl': records.map((x) => JSON.stringify(x)).join('\n'),
      'tool-calls.jsonl': { event_id: 'tool', tool_call_id: 't', returncode: 127 },
      'native/events.jsonl': {
        kind: 'ObservationEvent',
        tool_call_id: 't',
        observation: { content: [{ text: 'sh: 1: file: not found\n[exit code 127]' }] },
      },
      'native/stderr.log': 'httpcore.ReadTimeout: The read operation timed out',
    }),
    '模型请求超时',
  );
  global.view = { addEventListener() {} };
  runInThisContext(read('triage'));
  assert.deepEqual(
    r.events.map((e) => relatedSteps(r, e).map((s) => s.id)),
    [['tool'], ['tool'], ['tool'], ['req'], ['req']],
  );
  assert.equal(r.tools[0].output.issue, 'sh: 1: file: not found');
  assert.equal(r.diagnosis.primary.id, 'req');
});

test('local stream cutoff is not a completed model request', async () => {
  const files = archive('timeout', undefined, undefined, {
    'events.jsonl': {
      phase: 'model_request',
      event_id: 'r',
      status: 'interrupted',
      timing_quality: 'runner_cutoff',
      start_mono_ns: 10e9,
      end_mono_ns: 300e9,
    },
    'model-requests.jsonl': {
      event_id: 'r',
      first_content_ns: 300e6,
      last_content_ns: 8e9,
      stop_reason: 'deadline',
    },
  });
  const run = await check(files, '模型请求未结束时超时');
  assert.equal(run.requests[0].event.open, true);
  assert.equal(run.requests[0].event.cutoff, true);
  assert.equal(run.diagnosis.tailStart, 10);
  assert.equal(run.diagnosis.steps[0].bad, true);
  assert.equal(run.requests[0].last_content_ns, 8e9);
});
test('batch previews keep trace counts without reading resource samples', async () => {
  const files = archive('completed', undefined, 'ok', {
    'result.json': {
      execution_status: 'completed',
      coverage: { trace: { model_request_count: 8, tool_execution_count: 0 } },
    },
    'host-samples.jsonl': '{',
  });
  const preview = await parse(files, true);
  assert.equal(preview.model_request_count, 8);
  assert.equal(preview.tool_execution_count, 0);
  assert.equal(preview.data, undefined);
  assert.equal(preview.diagnosis.steps, undefined);
});

test('kernel events align with the host anchor and retain JSONL line references', async () => {
  const events = ['fork', 'exec', 'oom', 'memcg_reclaim', 'direct_reclaim', 'exit', 'wait'].map((kind, i) =>
    JSON.stringify({ kind, scope: 'container', t_mono_ns: (9 - i) * 1e9, tid: 12, pid: 11,
      pages: 3, duration_ns: 14, wait_count: 2, wait_ns: 110, wait_max_ns: 75 }));
  const files = archive('completed', undefined, undefined, {
    'manifest.json': { clock_anchor: { t_mono_ns: 1e9 } },
    'result.json': { coverage: { ebpf: { status: 'complete', rows: 7, lost: 0, window_start_ns: 2e9 } } },
    'ebpf.jsonl': events.join('\n'),
  });
  const run = await parse(files);
  assert.equal(run.ebpf.report.status, 'complete');
  assert.equal(run.ebpf.from, 1);
  assert.equal(run.ebpf.rows[0].line, 7);
  assert.equal(run.ebpf.rows[0].t, 2);
  assert.equal(run.ebpf.rows[0].wait_ns, 110);
  files['ebpf.jsonl'] = new Blob(['bad\n', events[1]]);
  assert.equal((await parse(files)).ebpf.report.status, 'partial');
  delete files['ebpf.jsonl'];
  assert.equal((await parse(files)).ebpf.report.status, 'partial');
  assert.equal((await parse(archive('completed'))).ebpf, null);
});
