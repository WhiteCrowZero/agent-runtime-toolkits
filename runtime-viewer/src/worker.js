'use strict';
const num = Number.isFinite,
  MB = 1048576;
const div = (x, k) => (num(x) ? x / k : null),
  ms = (x) => div(x, 1e6),
  sec = (x) => div(x, 1e9);
function sum(a) {
  return a.length && a.every(num) ? a.reduce((v, b) => v + b, 0) : null;
}
function delta(a, b, dt) {
  return num(a) && num(b) && dt > 0 && a >= b ? (a - b) / dt : null;
}
function stats(list) {
  const a = list.filter(num).sort((x, y) => x - y),
    n = a.length;
  return n
    ? { count: n, avg: sum(a) / n, p95: a[Math.ceil(n * 0.95) - 1], max: a[n - 1], min: a[0] }
    : { count: 0 };
}
function metrics(source, row, prev, dt) {
  let out = {},
    next = {},
    procs = row.processes || [];
  if (source === 'host') {
    const ids = new Map();
    let cpu = 0,
      matched = 0;
    for (let p of procs) {
      let id = p.pid + ':' + p.create_time_s;
      ids.set(id, p.cpu_usec);
      let use = delta(p.cpu_usec, prev.ids?.get(id), dt);
      if (num(use)) {
        cpu += use;
        matched++;
      }
    }
    next.ids = ids;
    out.cpu = matched ? cpu / 1e4 : null;
    out.processes = procs.length;
    for (let [key, column] of Object.entries({
      rss: 'rss_bytes',
      pss: 'pss_bytes',
      uss: 'uss_bytes',
      swap: 'swap_bytes',
      threads: 'thread_count',
    })) {
      out[key] = div(sum(procs.map((p) => p[column])), key === 'threads' ? 1 : MB);
    }
    for (let [key, columns] of Object.entries({
      switches: ['voluntary_switches', 'involuntary_switches'],
      faults: ['minor_faults', 'major_faults'],
    })) {
      next[key] = sum(procs.flatMap((p) => columns.map((k) => p[k])));
      out[key] = delta(next[key], prev[key], dt);
    }
  } else if (source === 'system') {
    let cpu = row.cpu?.ticks || {},
      m = row.memory_bytes || {};
    next.total = sum(Object.values(cpu));
    next.idle = sum([cpu.idle, cpu.iowait]);
    let total = delta(next.total, prev.total, dt),
      idle = delta(next.idle, prev.idle, dt);
    out.cpu = total && num(idle) ? 100 * (1 - idle / total) : null;
    out.memory = div(m.MemTotal - m.MemAvailable, MB);
    out.swap = div(m.SwapTotal - m.SwapFree, MB);
    for (let kind of ['cpu', 'memory', 'io']) out[kind + 'Psi'] = row[kind + '_pressure']?.some?.avg10;
    for (let [k, n] of [
      ['rx', 'rx_bytes'],
      ['tx', 'tx_bytes'],
    ]) {
      next[k] = sum(
        Object.entries(row.network || {})
          .filter(([name]) => name !== 'lo')
          .map(([, v]) => v[n]),
      );
      out[k] = div(delta(next[k], prev[k], dt), MB);
    }
    for (let [disk, val] of Object.entries(row.disk || {}))
      for (let k of ['read', 'write']) {
        const name = k + '@' + disk;
        next[name] = val[k + '_bytes'];
        out[name] = div(delta(next[name], prev[name], dt), MB);
      }
  } else {
    const field = (k) => row.files?.[k]?.text;
    const counter = (k, n) => Number(field(k)?.match(new RegExp('(?:^|\\n)' + n + '\\s+(\\d+)'))?.[1]);
    next.cpu = counter('cpu.stat', 'usage_usec');
    out.cpu = div(delta(next.cpu, prev.cpu, dt), 1e4);
    out.memory = div(Number(field('memory.current')), MB);
    out.swap = div(Number(field('memory.swap.current')), MB);
    out.threads = row.thread_count ?? Number(field('pids.current'));
    out.processes = row.process_count ?? row.processes?.length;
    out.throttle = counter('cpu.stat', 'nr_throttled');
    out.oom = counter('memory.events', 'oom_kill');
    for (let k of ['read', 'write']) {
      next[k] = sum(
        Array.from((field('io.stat') || '').matchAll(new RegExp(k[0] + 'bytes=(\\d+)', 'g')), (m) =>
          Number(m[1]),
        ),
      );
      out[k] = div(delta(next[k], prev[k], dt), MB);
    }
  }
  return [out, next];
}
async function lines(file, each) {
  const reader = file.stream().pipeThrough(new TextDecoderStream()).getReader();
  let tail = '',
    n = 0;
  while (true) {
    const { value, done } = await reader.read();
    let a = (tail + (value || '')).split('\n');
    tail = done ? '' : a.pop();
    for (let s of a) {
      n++;
      if (s.trim()) each(s, n);
    }
    if (done) break;
  }
}
/*EVIDENCE*/
async function parse(files, quick = false, onTrace) {
  const notes = [],
    data = {},
    receipts = [],
    issues = [],
    gaps = [],
    events = [],
    requests = [],
    tools = [],
    contexts = [],
    snapshots = {},
    audit = [];
  const value = async (k) => {
    if (!files[k]) return {};
    try {
      return JSON.parse(await files[k].text()) || {};
    } catch {
      notes.push(k + ' 解析失败');
      return {};
    }
  };
  const read = async (k, fn) => {
    if (!files[k]) return;
    let bad = 0,
      first;
    await lines(files[k], (s, n) => {
      try {
        fn(JSON.parse(s), n);
      } catch {
        bad++;
        first ??= n;
      }
    });
    if (bad) notes.push(k + ' 有 ' + bad + ' 条损坏记录，首条在第 ' + first + ' 行');
  };
  const result = await value('result.json'),
    cfg = await value('config.resolved.json'),
    man = await value('manifest.json'),
    env = await value('environment.json');
  const trace = result.coverage?.trace || {},
    anchor = man.clock_anchor || {},
    timing = result.timing || {};
  const start = anchor.t_mono_ns,
    utc = Date.parse(anchor.utc) / 1000;
  if (!num(start) || !num(utc)) notes.push('缺少有效时钟锚点，部分时间序列无法对齐');
  if (!quick) await read('collector.jsonl', (r, n) => receipts.push({ ...r, line: n }));
  await read('events.jsonl', (r, n) => {
    const a = sec(r.start_mono_ns ?? r.t_mono_ns),
      b = sec(r.end_mono_ns);
    // A runner cutoff is a local observation bound, never a measured response end.
    const cutoff = r.timing_quality === 'runner_cutoff';
    const open = cutoff || r.status === 'incomplete' || (!num(b) && num(r.start_mono_ns));
    if (num(a))
      events.push({
        a,
        b: b ?? a,
        open,
        cutoff,
        phase: r.phase,
        id: r.event_id,
        status: r.status,
        line: n,
        turn: r.turn_id,
        request: r.request_id,
        parent: r.parent_event_id,
        call: r.tool_call_id,
        code: r.returncode,
        error: r.error_type || r.error_message || r.error,
      });
  });
  const eventMap = new Map(events.map((e) => [e.id, e]));
  for (let [k, dest] of [
    ['model-requests.jsonl', requests],
    ['tool-calls.jsonl', tools],
    ['context-snapshots.jsonl', contexts],
  ])
    if (!quick || dest === tools)
      await read(k, (r, line) => {
        if (quick) {
          dest.push({ event_id: r.event_id, returncode: r.returncode });
          return;
        }
        const { exec_steps, command, ...x } = r;
        dest.push({
          ...x,
          line,
          event: eventMap.get(r.event_id),
          command: dest === tools ? commandText(r) : undefined,
        });
      });
  const inputs = await value('inputs.json');
  const native = await nativeEvidence(files, read, value, tools, quick, notes);
  const diagnosis = diagnose(result, cfg, events, tools, native);
  const summary = {
    task: inputs.task_id,
    batch: cfg.batch?.batch_id,
    diagnosis,
    name: cfg.harness_id || man.instances?.[0]?.instance_id,
    experiment: man.experiment_id,
    id: man.run_id,
    created: man.created_at_utc,
    wall: sec(timing.run_wall_ns),
    status: result.collection_status,
    execution: result.execution_status,
    validation: result.validation_status,
    replay: result.replay_status,
  };
  if (quick) {
    summary.model_request_count =
      trace.model_request_count ?? diagnosis.steps.filter((e) => e.phase === 'model_request').length;
    summary.tool_execution_count = trace.tool_execution_count ?? tools.length;
    delete diagnosis.steps;
    diagnosis.evidence = diagnosis.evidence.slice(0, 2);
    return summary;
  }
  onTrace?.({
    ...summary,
    tools,
    requests,
    events,
    profile: cfg.collection_profile,
    model: cfg.model_name || cfg.model?.name,
  });
  const kernel = result.coverage?.ebpf;
  const ebpf = kernel || files['ebpf.jsonl'] ? {
    report: kernel || { status: 'partial' },
    from: sec(kernel?.window_start_ns - start),
    to: sec(kernel?.window_end_ns - start),
    rows: [],
  } : null;
  if (ebpf) {
    await read('ebpf.jsonl', (row, line) => {
      const fields = ['pid', 'tid', 't_mono_ns'];
      if (['wait', 'exit'].includes(row.kind)) fields.push('wait_count', 'wait_ns', 'wait_max_ns');
      if (['direct_reclaim', 'memcg_reclaim'].includes(row.kind)) fields.push('duration_ns', 'pages');
      if (!['host', 'container'].includes(row.scope) ||
          !['fork', 'exec', 'exit', 'wait', 'oom', 'direct_reclaim', 'memcg_reclaim'].includes(row.kind) ||
          fields.some((k) => !num(row[k]) || row[k] < 0)) throw Error('invalid kernel event');
      ebpf.rows.push({ ...row, t: num(start) ? sec(row.t_mono_ns - start) : null, line });
    });
    ebpf.rows.sort((a, b) => a.t_mono_ns - b.t_mono_ns);
    if (kernel?.status === 'complete' && (!files['ebpf.jsonl'] || kernel.rows !== ebpf.rows.length || kernel.lost !== 0)) {
      ebpf.report = { ...kernel, status: 'partial', reason: 'stream_mismatch' };
      notes.push('eBPF 文件缺失、丢失事件或行数与回执不符');
    }
  }
  await read('tool-snapshots.jsonl', (r, line) => {
    snapshots[r.snapshot_id] = { line, memory: div(Number(r.snapshot?.files?.['memory.current']?.text), MB) };
  });
  let end = sec(timing.end_mono_ns ?? timing.run_wall_ns) || 0;
  for (let e of events) end = Math.max(end, e.b);
  for (let source of ['host', 'system', 'container']) {
    let file = source === 'system' ? 'system.jsonl' : source + '-samples.jsonl',
      r = receipts.find((x) => x.source === source);
    if (!files[file] && !r) continue;
    if (!files[file]) notes.push(file + ' 缺失，只有回执');
    const period = r?.requested_interval_ms ?? cfg.collection_interval_ms,
      limit = period * 3;
    const toTime = (t) => (source === 'container' ? t / 1e9 - utc : (t - start) / 1e9);
    let prev = {},
      last,
      series = {},
      points = [],
      maxgap = 0;
    const processes = new Map();
    const mark = (p, duration, type, other) => {
      if (num(limit) && duration > limit) gaps.push({ ...p, duration, type, source, file, limit, other });
    };
    await read(file, (row, line) => {
      const stamp = source === 'container' ? row.t_utc_ns : row.t_mono_ns;
      if (!num(stamp)) throw Error();
      if (stamp < r?.window_start_ns || stamp > r?.window_end_ns) return;
      let t = toTime(stamp);
      if (!num(t)) return;
      let dt = last ? (stamp - last.stamp) / 1e9 : 0;
      if (source === 'host')
        for (const proc of row.processes || []) {
          let key = proc.pid + ':' + proc.create_time_s;
          let item = processes.get(key) ?? {
            pid: proc.pid,
            name: proc.name,
            first: t,
            count: 0,
            cpuStart: proc.cpu_usec,
          };
          item.count++;
          item.last = t;
          item.cpu = div(proc.cpu_usec - item.cpuStart, 1e6);
          if (num(proc.pss_bytes) && !(item.pss >= proc.pss_bytes / MB)) {
            item.pss = proc.pss_bytes / MB;
            item.line = line;
            item.peak = t;
          }
          if (num(proc.rss_bytes)) item.rss = Math.max(item.rss || 0, proc.rss_bytes / MB);
          processes.set(key, item);
        }
      let [values, next] = metrics(source, row, prev, dt);
      prev = next;
      let p = { t, stamp, line, read: ms(row.read_duration_ns), method: row.discovery?.method };
      if (last) {
        values.gap = dt * 1000;
        maxgap = Math.max(maxgap, values.gap);
        mark(last, values.gap, '相邻采样', line);
        if (dt <= 0 && !issues.includes(source + '_clock_regression')) issues.push(source + '_clock_regression');
      } else if (num(r?.window_start_ns)) mark(p, (stamp - r.window_start_ns) / 1e6, '首部空窗');
      if (row.discovery?.audit_started || p.method === 'global_audit')
        audit.push({ ...p, async: !!row.discovery.audit_started });
      values.readMs = p.read;
      for (let [k, v] of Object.entries(values)) if (num(v)) (series[k] ??= []).push([t, v, line]);
      last = p;
      points.push(p);
      end = Math.max(end, t);
    });
    if (last && num(r?.window_end_ns)) mark(last, (r.window_end_ns - last.stamp) / 1e6, '尾部空窗');
    if (num(r?.measured) && r.measured !== points.length)
      notes.push(source + ' 实读 ' + points.length + ' 点，回执 ' + r.measured + ' 点');
    let coverage = r?.coverage ?? (source === 'container' ? result.coverage?.sample_coverage : null);
    if (num(coverage) && coverage < 0.95) issues.push(source + ' 覆盖率不足 95%');
    if (
      num(limit) &&
      Math.max(r?.max_gap_ns || 0, r?.head_gap_ns || 0, r?.tail_gap_ns || 0) > limit * 1e6 &&
      !gaps.some((x) => x.source === source)
    )
      issues.push(source + ' 回执记录采样间隔超限');
    if (r && !r.measured) issues.push(source + ' 测量窗口内没有有效样本');
    data[source] = {
      file,
      series,
      processes: [...processes.values()],
      summary: Object.fromEntries(Object.entries(series).map(([k, v]) => [k, stats(v.map((x) => x[1]))])),
      period,
      coverage,
      measured: r?.measured ?? points.length,
      expected: r?.expected ?? (source === 'container' ? result.coverage?.expected_sample_count : null),
      maxGap: ms(r?.max_gap_ns) ?? (points.length > 1 ? maxgap : null),
      receipt: r,
    };
  }
  for (let g of gaps) {
    g.phase = events.filter((e) => e.a <= g.t && e.b >= g.t).sort((a, b) => a.b - a.a - (b.b - b.a))[0]?.phase;
  }
  gaps.sort((a, b) => b.duration - a.duration);
  issues.push(
    ...(trace.issues || []),
    ...(Array.isArray(result.errors) ? result.errors : []),
    ...(result.coverage?.collection?.missing || []).map((x) => '缺少 ' + x),
  );
  for (let [name, key] of [
    ['model-requests', 'model_request_count'],
    ['tool-calls', 'tool_execution_count'],
    ['context-snapshots', 'context_snapshot_count'],
  ])
    if (trace[key] > 0 && !files[name + '.jsonl']) notes.push(name + '.jsonl 缺失');
  if (result.flags?.task_oom_killed) issues.push('容器因内存不足被终止');
  if (!result.collection_status) notes.push('归档未声明采集状态');
  return {
    data,
    ebpf,
    end: end || 1,
    events,
    requests,
    tools,
    contexts,
    snapshots,
    receipts,
    notes,
    issues: [...new Set(issues)],
    gaps,
    audit,
    ...summary,
    layout: man.harness_layout_version,
    profile: cfg.collection_profile,
    model: cfg.model_name || cfg.model?.name,
    limits: cfg.resources,
    cpus: env.logical_cpus,
    release: sec(timing.release_mono_ns),
    trace,
  };
}
self.onmessage = async (e) => {
  try {
    self.postMessage({
      run: await parse(e.data.files, e.data.quick, (partial) => self.postMessage({ partial })),
    });
  } catch (error) {
    self.postMessage({ error: error.message });
  }
};
