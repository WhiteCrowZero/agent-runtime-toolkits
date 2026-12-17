// Shared by the lightweight batch index and the full run parser.
function clip(text, limit = 1200) {
  const s = String(text ?? '').trim();
  return s.length > limit ? s.slice(0, limit / 2) + '\n…\n' + s.slice(-limit / 2) : s;
}
function commandText(row) {
  const steps = Array.isArray(row.exec_steps) ? row.exec_steps : [];
  return clip(
    row.command ||
      steps
        .map((s) => s.argv?.join(' '))
        .filter(Boolean)
        .join('\n'),
    3000,
  );
}
function contentText(value) {
  return Array.isArray(value)
    ? value
        .map((x) => x?.text)
        .filter(Boolean)
        .join('\n')
    : value;
}
async function nativeEvidence(files, read, value, tools, quick, notes) {
  const errors = [],
    outputs = new Map(),
    exit = await value('native/exit.json');
  const add = (file, line, text) => {
    if (text) errors.push({ file, line, text: clip(text, 650) });
  };
  const output = (id, file, line, text) => {
    if (!quick && id && text) {
      const issue = String(text)
        .split(/\r?\n/)
        .reverse()
        .find((s) =>
          /not found|no such file|permission denied|command not found|timed out|cannot (?:open|find)|(?:error|exception):|failed to/i.test(
            s,
          ),
        );
      outputs.set(id, { file, line, text: clip(text, 3000), issue: clip(issue, 300) });
    }
  };
  await read('native/session.jsonl', (row, line) => {
    const m = row.message;
    if (m?.role === 'assistant' && m.errorMessage) add('native/session.jsonl', line, m.errorMessage);
    if (m?.role === 'toolResult') output(m.toolCallId, 'native/session.jsonl', line, contentText(m.content));
  });
  await read('native/events.jsonl', (row, line) => {
    if (row.kind === 'ConversationErrorEvent')
      add('native/events.jsonl', line, [row.code, row.detail].filter(Boolean).join(' · '));
    if (row.observation)
      output(row.tool_call_id, 'native/events.jsonl', line, contentText(row.observation.content));
  });
  if (!quick && files['native/trajectory.json']) {
    if (files['native/trajectory.json'].size > 32 * 1024 * 1024)
      notes.push('trajectory.json 超过 32 MiB，未自动提取工具输出');
    else {
      const trajectory = await value('native/trajectory.json');
      if (Array.isArray(trajectory.messages))
        for (const m of trajectory.messages) {
          if (m?.role === 'tool')
            output(m.tool_call_id, 'native/trajectory.json', null, m.extra?.raw_output || contentText(m.content));
        }
    }
  }
  for (const t of tools) t.output = outputs.get(t.tool_call_id);
  // Inspect only the tail of long text logs. Do not invent file line numbers for slices.
  async function tail(file) {
    const f = files[file];
    if (!f) return [];
    const offset = Math.max(0, f.size - 262144);
    const rows = (await f.slice(offset).text()).split(/\r?\n/);
    return rows
      .map((s, i) => ({ file, line: offset ? null : i + 1, text: s.replace(/\x1b\[[0-9;]*m/g, '').trim() }))
      .filter((x, i) => x.text && (!offset || i));
  }
  const stderr = await tail('native/stderr.log'),
    stdout = await tail('native/stdout.log');
  const exceptions = stderr.filter((x) =>
    /^[\w.]*?(?:Error|Exception|Timeout|Interrupt|Failure):|^Caused by:/i.test(x.text),
  );
  const retry = stderr.filter((x) => /^retrying\b/i.test(x.text));
  if (!exceptions.length && stderr.length && !retry.includes(stderr.at(-1))) exceptions.push(stderr.at(-1));
  const last = stdout.at(-1),
    prompt = /^New (step|cost) limit:\s*$/i.test(last?.text) ? last : null;
  const limit = prompt && stdout.slice(-6).find((x) => /^Limits exceeded/i.test(x.text));
  const fence = stdout.findLastIndex((x, i) => i < stdout.length - 1 && x.text.startsWith('```'));
  const command =
    last?.text === '```' && fence >= 0
      ? {
          ...stdout[fence],
          through: last.line,
          text: clip(
            stdout
              .slice(fence + 1, -1)
              .map((x) => x.text)
              .join('\n'),
          ),
        }
      : null;
  return {
    exit,
    errors: errors.slice(-3),
    exceptions: exceptions.slice(-12).map((x) => ({ ...x, text: clip(x.text, 650) })),
    prompt,
    limit,
    command,
    retry: retry.length ? { ...retry.at(-1), text: clip(retry.at(-1).text, 500), count: retry.length } : null,
  };
}
function diagnose(result, cfg, events, tools, native) {
  const execution = result.execution_status,
    errors = Array.isArray(result.errors)
      ? result.errors.map((x) => (typeof x === 'string' ? x : JSON.stringify(x)))
      : [];
  const steps = events
    .filter((e) => ['model_request', 'tool_execute'].includes(e.phase))
    .sort((a, b) => a.a - b.a);
  const calls = new Map(tools.filter((t) => t.event_id).map((t) => [t.event_id, t]));
  for (const e of steps) {
    const t = calls.get(e.id);
    e.bad =
      e.status !== 'submitted' &&
      (e.open ||
        e.status === 'interrupted' ||
        ['error', 'failed', 'timeout', 'incomplete', 'exited_error'].includes(e.status) ||
        (num(t?.returncode ?? e.code) && (t?.returncode ?? e.code) !== 0));
    e.code = t?.returncode ?? e.code;
  }
  const last = steps.at(-1),
    harness = events.find((e) => e.phase === 'harness');
  const evidence = [],
    seen = new Set();
  function cite(x) {
    if (!x?.text || seen.has(x.text)) return;
    seen.add(x.text);
    evidence.push(x);
  }
  const record = (file, text, line) => cite({ file, text, line });
  const end = sec(result.timing?.end_mono_ns) ?? harness?.b;
  const gap = last && num(end) && end >= last.b ? end - (last.open ? last.a : last.b) : null;
  const detail =
    native.exceptions.find((x) => /^[\w.]*(?:Error|Exception|Timeout):/i.test(x.text)) ||
    native.errors.at(-1) ||
    native.exceptions.at(-1);
  const exit = native.exit.reason || native.exit.stopReason;
  let group,
    why,
    next,
    primary = last,
    level = 'bad',
    tailStart;
  if (execution === 'timeout') {
    const deadline = num(cfg.task_timeout_s) ? cfg.task_timeout_s + ' s' : '归档配置的时限';
    why = '运行达到 ' + deadline + '，Harness 被终止。';
    if (native.prompt && native.limit) {
      const cost = /cost/i.test(native.prompt.text);
      group = cost ? '费用上限后超时' : '步数上限后超时';
      why += '标准输出停在要求输入新' + (cost ? '费用' : '步数') + '上限的提示，可能在等待交互。';
      next = '批量运行是否关闭了交互，预算耗尽时能否自动退出。';
      tailStart = last?.b;
      cite(native.limit);
      cite(native.prompt);
    } else if (last?.open) {
      const tool = last.phase === 'tool_execute';
      group = tool ? '工具未结束时超时' : '模型请求未结束时超时';
      tailStart = last.a;
      why += '最后一条' + (tool ? '工具调用' : '模型请求') + '缺少结束记录，实际耗时未知。';
      next = tool ? '最后的命令、输入范围和单次工具时限。' : '请求超时、重试日志和发起时剩余的任务时间。';
      if (tool && native.command)
        cite({ ...native.command, text: 'stdout 末尾命令片段（未按调用 ID 确认）\n' + native.command.text });
    } else {
      group = '运行超时';
      next = '核对最后的活动和时限。未记录超时瞬间的具体操作。';
    }
    if (num(gap))
      why +=
        '距监督结束约 ' + gap.toFixed(1) + ' s（从最后一次' + (last.open ? '调用开始' : '调用结束') + '算起）。';
  } else if (['cancelled', 'interrupted'].includes(execution)) {
    group = '运行中断';
    why = (result.released === false ? '尚未放行。' : '') + (errors[0] || '归档记录了中断。');
    primary = harness;
  } else if (execution === 'oom_killed' || result.flags?.task_oom_killed) {
    group = '任务容器 OOM';
    why = '归档记录任务容器因内存不足被终止。';
    next = '容器内核内存峰值与限额。';
    primary = harness;
  } else if (execution === 'launch_error' || execution === 'not_started') {
    group = '启动失败';
    why = errors[0] || '任务未正常启动。';
    primary = events.find((e) => e.status === 'error');
  } else if (
    execution === 'replay_failed' ||
    ['mismatch', 'submission_mismatch', 'incomplete', 'error'].includes(result.replay_status)
  ) {
    group = '回放异常';
    why = errors[0] || '回放状态为 ' + result.replay_status;
  } else if (execution !== 'completed') {
    const model = last?.phase === 'model_request' && last.bad;
    const hint = [detail?.text, native.errors.at(-1)?.text, exit, last?.error, errors[0]].join(' ');
    if (model && /UNEXPECTED_EOF_WHILE_READING/i.test(hint)) {
      group = '模型连接中断 · TLS';
      next = 'Harness 主机到模型服务的 TLS 连接、代理和网关日志。仅凭 EOF 无法判定哪一端断开。';
    } else if (model && /timed?\s*out/i.test(hint)) {
      group = '模型请求超时';
      next = '核对模型客户端的请求时限和服务响应耗时，任务总时限单独计算。';
    } else if (model && /connection error|ConnectError|APIConnectionError/i.test(hint)) {
      group = '模型连接失败';
      next = 'Harness 主机上的模型端点、代理和网络。日志未确定具体断点。';
    } else if (model) group = '模型请求失败';
    else if (result.harness_exit_status === 'LimitsExceeded') group = '预算耗尽';
    else if (!execution) {
      group = '执行状态未知';
      level = 'warn';
    } else group = '异常退出';
    const duration = model && !last.open ? '，耗时 ' + (last.b - last.a).toFixed(2) + ' s' : '';
    why = model
      ? '最后一次模型请求报错' + duration + '。此时已记录 ' + tools.length + ' 次工具调用。'
      : errors[0] ||
        exit ||
        last?.error ||
        (detail ? '异常信息见下方日志。' : '未记录具体异常，请核对原生日志。');
    cite(detail);
  } else if (['failed', 'error'].includes(result.validation_status)) {
    group = '验证失败';
    why = errors[0] || '进程已完成，归档中的验证未通过。';
    primary = events.find((e) => e.phase === 'validation');
  } else if (result.submission_status === 'not_saved') {
    group = '提交未保存';
    why = errors[0] || '执行已完成，提交未保存。';
  } else {
    level =
      result.collection_status === 'partial' || result.collection_status === 'failed' || errors.length
        ? 'warn'
        : 'ok';
    group = level === 'warn' ? '完成 · 有提示' : '执行完成';
    why =
      result.validation_status === 'passed'
        ? '归档内验证通过。'
        : '归档内没有通过的验证记录。答案正确性请查看独立评分。';
    if (level === 'warn') why += '请单独检查采集状态和归档提示。';
  }
  if (execution === 'completed' && level === 'warn') {
    const labels = {
      container_clock_regression: '容器采样时钟回退',
      unattributed_docker_exec: '存在未归属的 Docker 执行',
      unmatched_docker_exec: 'Docker 执行未匹配',
      missing_tool_observation: '工具回执缺失',
      missing_tool_snapshots: '工具边界快照缺失',
      incomplete_interval: '存在缺少结束记录的区间',
    };
    for (const key of result.coverage?.trace?.issues || [])
      record('result.json', labels[key] ? labels[key] + ' · ' + key : key);
  }
  if (primary?.error) record('events.jsonl', primary.error, primary.line);
  for (const x of errors) record('result.json', x);
  if (exit) record('native/exit.json', String(exit));
  for (const x of native.errors) cite(x);
  for (const x of native.exceptions) cite(x);
  if (native.retry)
    cite({ ...native.retry, text: '重试日志（尾部 ' + native.retry.count + ' 条） · ' + native.retry.text });
  if (result.flags?.task_oom_killed) record('result.json', 'flags.task_oom_killed = true');
  return {
    group,
    level,
    why,
    next,
    evidence,
    primary,
    steps,
    tailStart,
    end,
    exit: result.harness_exit_status || native.exit.status,
    code: result.exit_code,
    submission: result.submission_status,
    deadline: cfg.task_timeout_s,
    limit: cfg.model_step_limit,
  };
}
