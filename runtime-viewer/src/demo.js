// Synthetic data stays in memory and is replaced when a directory is opened.
function demo() {
  const rows = [],
    workloads = ['simuhome', 'tau2-bench', 'alfworld-visual']
  for (let i = 0; i < 36; i++) {
    const j = i % 6,
      harness = ['pi', 'openhands', 'dsh', 'oh-my-pi', 'zeroclaw', 'picoclaw'][j],
      workload = workloads[Math.floor(i / 6) % workloads.length]
    const id = String(i + 1).padStart(3, '0'),
      task_id = 'example_' + workload + '_' + (i < 18 ? 1 : 2)
    const r = {
      id: i,
      case_id: id + '-demo',
      run_id: 'demo-' + id,
      harness,
      workload,
      task_id,
      trial: 1,
      seed: 42,
      execution_status: i % 17 === 5 ? 'failed' : 'completed',
      collection_complete: i !== 11,
      collection_status: i === 11 ? 'incomplete' : 'complete',
      files: new Map(),
      issues: [],
      reports: [],
      invalid: 0,
    }
    const write = (k, v) =>
      r.files.set(
        k,
        new Blob([k.endsWith('jsonl') ? v.map((x) => JSON.stringify(x)).join('\n') : JSON.stringify(v)]),
      )
    const path = 'instances/' + harness + '/resources/'
    const wall = [8, 17, 12, 14, 6, 4][j] + ((i * 7) % 11),
      peak = ([154, 366, 238, 172, 88, 55][j] + ((i * 19) % 81)) * MiB
    const fast = [],
      sec = [],
      slow = []
    let cpu = 0
    for (let t = 0; t <= wall * 5; t++) {
      if (t) cpu += Math.round((0.18 + 0.53 * Math.cos(t / 8) ** 4) * 2e5)
      const memory_bytes = Math.floor(peak * (1 - 0.65 * Math.exp(-t / 12)) * (0.94 + 0.06 * Math.sin(t / 6)))
      fast.push({
        t_mono_ns: t * 2e8,
        cpu_us: cpu,
        user_us: cpu * 0.7,
        system_us: cpu * 0.3,
        memory_bytes,
        seq: t,
        read_duration_ns: 120000 + (t % 4) * 18000,
      })
      if (t % 5 === 0 && t) {
        const a = fast.slice(-6, -1).map((x) => x.memory_bytes),
          avg = stats(a)
        sec.push({
          samples: 5,
          covered_ns: 1e9,
          memory_byte_ns: avg * 1e9,
          memory_mean_bytes: avg,
          sampled_peak_bytes: stats(a, 'max'),
          cpu_us_estimate: cpu - fast[t - 5].cpu_us,
          mean_cores: (cpu - fast[t - 5].cpu_us) / 1e6,
        })
      }
      if (t % 10 === 0)
        slow.push({
          t_mono_ns: t * 2e8,
          processes: [
            {
              pid: 100 + i,
              stable: true,
              start_ticks: 12,
              rss_bytes: memory_bytes * 0.8,
              pss_bytes: memory_bytes * 0.6,
              uss_bytes: memory_bytes * 0.5,
              status: { Threads: 4 },
            },
          ],
        })
    }
    const m = {
      meter: {
        samples: fast.length,
        start_ns: 0,
        end_ns: wall * 1e9,
        missed: 0,
        dropped: 0,
        exit_code: i % 17 === 5 ? 1 : 0,
      },
      scope: {
        verified: true,
        end: {
          'cpu.stat': { usage_usec: cpu, user_usec: 0.7 * cpu, system_usec: 0.3 * cpu },
          'memory.peak': peak,
        },
      },
    }
    const q = [],
      tools = [],
      n = []
    for (let t = 1; t <= 3 + (i % 5); t++) {
      const start_ns = t * 4e8,
        prompt_tokens = 550 + t * 261 + i
      q.push({
        request_id: 'q' + t,
        turn_id: t,
        attempt: 1,
        status: 200,
        ok: true,
        start_ns,
        end_ns: start_ns + 32e7,
        first_content_ns: start_ns + 12e7,
        usage: { prompt_tokens, completion_tokens: 90, total_tokens: prompt_tokens + 90 },
        request_bytes: 3 * prompt_tokens,
        response_bytes: 700,
        text: '演示输出',
        finish_reason: t === 3 + (i % 5) ? 'stop' : 'tool_calls',
      })
      if (t < 3 + (i % 5)) {
        tools.push({
          action: { name: 'inspect' },
          ok: true,
          request_id: 'q' + t,
          invocation_id: 'tool' + t,
          feedback_request: 'q' + (t + 1),
          start_ns: start_ns + 33e7,
          end_ns: start_ns + 37e7,
          observation: '演示观测',
        })
        n.push({ role: 'tool', status: 200, request_bytes: 220, response_bytes: 570 })
      }
    }
    // Two synthetic sessions for each Harness / Workload combination.
    const prev = rows[i - 18]?.life.events.session_closed
    const start = (prev?.t_mono_ns ?? 1e9) + 5e8
    for (const x of [...fast, ...slow]) x.t_mono_ns += start
    for (const x of fast) x.cpu_us += (prev?.cpu_us ?? 0) + 250000
    for (const x of [m.meter, ...q, ...tools]) {
      x.start_ns += start
      x.end_ns += start
      if (num(x.first_content_ns)) x.first_content_ns += start
    }
    Object.assign(r, {
      lifecycle_mode: 'resident',
      process_id: 'example-' + ((i % 18) + 1),
      sequence: prev ? 2 : 1,
    })
    const events = {
      previous: prev ?? { t_mono_ns: 1e9, cpu_us: 200000, memory_bytes: fast[0].memory_bytes },
      session_start: fast[0],
      task_submit: fast[1],
      task_done: fast.at(-2),
      session_closed: fast.at(-1),
    }
    if (!prev) {
      events.process_start = { t_mono_ns: 0, cpu_us: 0, memory_bytes: 0 }
      events.harness_ready = events.previous
    } else
      events.process_exit = {
        t_mono_ns: m.meter.end_ns + 3e8,
        cpu_us: fast.at(-1).cpu_us + 70000,
        memory_bytes: 0,
      }
    const phases = {}
    for (const [k, [, a, b]] of Object.entries(phaseSpec)) {
      if (events[a] && events[b] && k !== 'waiting')
        phases[k] = {
          wall_ns: events[b].t_mono_ns - events[a].t_mono_ns,
          cpu_us: events[b].cpu_us - events[a].cpu_us,
        }
    }
    attachLifecycle(r, { events, phases, source: '合成演示', process_id: r.process_id, sequence: r.sequence })
    write('observer/lifecycle.json', r.life)
    const background = slow.map((x, n) => {
      const total = fast[n * 10].memory_bytes
      x['memory.stat'] = {
        anon: Math.round(total * 0.63),
        file: Math.round(total * 0.3),
        kernel: Math.round(total * 0.07),
      }
      return {
        t_mono_ns: x.t_mono_ns,
        cpu: { ticks: { idle: 710 * n, user: 280 * n, iowait: 10 * n } },
        memory_bytes: { MemTotal: 8192 * MiB, MemAvailable: (5800 - 20 * (n % 4)) * MiB },
        network: { eth0: { rx_bytes: n * 7000, tx_bytes: n * 4000 } },
        disk: { sda: { read_bytes: n * 32000, write_bytes: n * 9000 } },
      }
    })
    write('remote/system.jsonl', background)
    summarizeServer(r, background)
    const clock = { mono_ns: 0, utc_ns: 0, boot_id: 'demo' }
    write('environment.json', { edge: clock, server: clock })
    let read = 0,
      written = 0,
      rx = 0,
      tx = 0
    write(
      'system.jsonl',
      slow.map((x, i) => {
        read += 4096 * (i % 4)
        written += 8192 * (i % 3)
        x['io.stat'] = '8:0 rbytes=' + read + ' wbytes=' + written
        rx += 12000 + ((i * 7103) % 26000)
        tx += 4000 + ((i * 3217) % 17000)
        return { t_mono_ns: x.t_mono_ns, network: { eth0: { rx_bytes: rx, tx_bytes: tx } } }
      }),
    )
    write(path + 'light.jsonl', fast)
    write(path + 'processes.jsonl', slow)
    write(path + 'seconds.jsonl', sec)
    write('observer/meter.json', m)
    write('requests.jsonl', q)
    write('tools.jsonl', tools)
    write('remote/network.jsonl', n)
    write('workload/task.json', { prompt: '这是一条合成任务，供体验查看器。打开本地目录可查看实际运行。' })
    if (i % 17 !== 5)
      r.reports.push({
        status: 'completed',
        evaluation_id: 'demo-' + i,
        native_metrics: { score: i % 5 === 0 ? 0 : i % 7 === 0 ? 0.5 : 1 },
      })
    score(r)
    summarize(r, m, sec, q, tools, n, fast)
    rows.push(r)
  }
  batch = {
    name: '演示批次 · 36 条运行',
    demo: true,
    id: 'demo',
    plan: { mode: 'demo', count: 36 },
    rows,
    aggregates: [],
  }
  batches = [batch]
  warnings = []
  files.clear()
  activeProcess = null
  compareData.clear()
  detailData = null
  state = initial()
  render()
  scrollTo(0, 0)
}
