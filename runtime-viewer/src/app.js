'use strict';
const $ = (s) => document.querySelector(s),
  view = $('#view'),
  num = Number.isFinite;
const esc = (x) =>
  String(x ?? '—').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const fmt = (x, n = 2) =>
    num(x) ? x.toLocaleString('en-US', { minimumFractionDigits: n, maximumFractionDigits: n }) : '—',
  pct = (x) => (num(x) ? fmt(100 * x) + '%' : '—');
const tags = {
  unsupported: '不支持',
  unscored: '无报告',
  invalid: '报告异常',
  not_run: '未验证',
  not_configured: '未配置',
  error: '报错',
  incomplete: '未结束',
  exited_error: '异常退出',
  launch_error: '启动失败',
  timeout: '超时',
  cancelled: '已取消',
  interrupted: '中断',
  oom_killed: 'OOM',
  replay_failed: '回放失败',
  saved: '已保存',
  not_saved: '未保存',
  submitted: '已提交',
  ok: '正常',
  complete: '完整',
  partial: '部分',
  completed: '完成',
  passed: '通过',
  failed: '失败',
  not_applicable: '不适用',
  not_started: '未开始',
  matched: '匹配',
};
const tone = (x) =>
  ['ok', 'submitted', 'saved', 'complete', 'passed', 'completed', 'matched'].includes(x)
    ? 'ok'
    : [
          'launch_error',
          'oom_killed',
          'cancelled',
          'interrupted',
          'not_saved',
          'error',
          'incomplete',
          'replay_failed',
          'mismatch',
          'partial',
          'failed',
          'exited_error',
          'timeout',
        ].includes(x)
      ? 'bad'
      : '';
const badge = (x, prefix = '') => '<span class="pill ' + tone(x) + '">' + prefix + esc(tags[x] || x) + '</span>';
const names = { ebpf: '内核事件 · eBPF', host: 'Harness 进程树', system: '宿主机', container: '任务容器', docker_events: 'Docker 事件' };
const phases = {
  tool_dispatch: '工具分发',
  format_observations: '整理工具输出',
  trajectory_write: '写入轨迹',
  context_measure: '上下文测量',
  save_submission: '保存提交',
  harness: 'Harness',
  container_start: '容器启动',
  sampler_start: '采集器启动',
  model_request: '模型请求',
  tool_execute: '工具执行',
  terminal_snapshot: '终态快照',
  container_cleanup: '容器清理',
  validation: '验证',
  docker_exec: 'Docker 执行',
  wait_for_sampler: '等待采集器',
  sdk_import: 'SDK 导入',
  model_turn: '模型轮次',
  context_prepare: '上下文准备',
  release: '放行',
};
const colors = ['#6554e8', '#0aaa94', '#4b94e6', '#e9a347', '#d45260', '#3897bd', '#61798f', '#af568c'];
const pages = ['运行概览', '时间轴', '资源监控', '采集诊断', 'Agent 行为', '实验对比', '运行总览', '独立评分'];
/*TRIAGE*/
/*SCORES*/
const paths = [
  'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  'M3 4v16h18M6 7h7M10 12h10M6 17h11',
  'M2 12h5l3-8 4 16 3-8h5',
  'M12 3l8 3v6q0 6-8 9-8-3-8-9V6zM12 8v5m0 2v2',
  'M12 3v4M5 7h14v12H5zM9 11v3m6-3v3M2 11v4m20-4v4',
  'M3 20h18M6 16V8m6 8V4m6 12v-5',
  'M3 5h12M3 11h6M3 17h6M19 17l3 4M20 14a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  'M5 3h14v18H5zM8 8h8M8 13l3 3 5-5',
];
const url = URL.createObjectURL(new Blob([$('#worker').textContent], { type: 'text/javascript' }));
let records = [],
  current = null,
  page = 0,
  scope = 'host',
  plots = [],
  actions = [],
  focus = null,
  toastTimer,
  chosen = new Set(),
  comparison = 'host.pss',
  zoomGroup = 0;
/*WORKSPACE*/
function toast(t) {
  clearTimeout(toastTimer);
  $('#toast').textContent = t;
  $('#toast').hidden = false;
  toastTimer = setTimeout(() => ($('#toast').hidden = true), 4200);
}
async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    else {
      const input = document.createElement('textarea');
      input.value = text;
      input.style.position = 'fixed';
      input.style.opacity = '0';
      document.body.append(input);
      input.select();
      const copied = document.execCommand('copy');
      input.remove();
      if (!copied) throw new Error('copy failed');
    }
    toast('已复制运行 ID');
  } catch {
    toast('复制失败，请手动选择运行 ID');
  }
}
function button(t, fn, c = 'link') {
  return '<button class="' + c + '" data-a="' + (actions.push(fn) - 1) + '">' + esc(t) + '</button>';
}
document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-a]');
  if (el) actions[el.dataset.a]?.();
});
function dialog(title, html) {
  $('dialog').scrollTop = 0;
  $('#dt').textContent = title;
  $('#db').innerHTML = html;
  if (!$('dialog').open) $('dialog').showModal();
}
$('#help').onclick = () =>
  dialog(
    '使用说明',
    (current?.run && page < 6 ? guide(current.run) : '') +
      '<p>默认自动识别。可在选择目录旁切换到「只读运行」或「只读评分」，仅影响接下来的导入。选择运行、评分或两者的共同父目录，也可拖入多个目录。浏览器只能访问已选内容，缺少一侧时可继续追加。按实验 ID 和运行 ID 自动匹配。独立评分与归档内验证分开显示，评分详情保留重评记录。</p><p>支持归档布局 v3、v4。多次运行先按异常现象分组，选择任务查看日志、请求和命令。日志和原生轨迹可能含敏感信息。选中某次运行后，点击图表上的数据点或表中行号查看步骤或原始 JSON。时间轴底部可拖动缩放，滚轮缩放，双击恢复。</p><p>采集完整性以 result.json 为准。独立复算的采样间隙、字段缺失和损坏文件单独提示。旧版本没有的指标显示为 —。</p><p>所有数据在本机内存中解析。清空或关闭页面后不保留选中的文件。命令行可运行 <code>python pack.py "归档目录" -o report.html</code>，生成包含原始数据的离线报告，请妥善保管。</p>',
  );
function box(title, body, hint = '', extra = '') {
  return (
    '<section class="box"><div class="flex"><h2>' +
    title +
    '</h2><span class="fill"></span>' +
    extra +
    '</div>' +
    (hint ? '<p class="hint">' + hint + '</p>' : '') +
    body +
    '</section>'
  );
}
const empty = (s = '此归档没有该项数据') => '<div class="empty">' + esc(s) + '</div>';
function table(cols, rows) {
  const kind = { '轮次 / 请求': 'requests', 轮次: 'tools', 事件: 'events' }[cols[0]] || '';
  return rows.length
    ? '<div class="scroll"><table class="' +
        kind +
        '"><thead><tr>' +
        cols.map((c) => '<th>' + explain(c) + '</th>').join('') +
        '</tr></thead><tbody>' +
        rows.map((row) => '<tr>' + row.map((c) => '<td>' + (c ?? '—') + '</td>').join('') + '</tr>').join('') +
        '</tbody></table></div>'
    : empty();
}
function cards(rows) {
  return (
    '<div class="grid">' +
    rows
      .map(
        ([label, v, u]) =>
          '<div class="metric">' +
          explain(label) +
          '<strong>' +
          esc(v) +
          '<small>' +
          (u || '') +
          '</small></strong></div>',
      )
      .join('') +
    '</div>'
  );
}
function message(title, body, extra = '') {
  return (
    '<div class="warn"><div class="flex"><b>' +
    esc(title) +
    '</b><span class="fill"></span>' +
    extra +
    '</div><p>' +
    body +
    '</p></div>'
  );
}
const nativeNames = ['stdout.log', 'stderr.log', 'events.jsonl', 'session.jsonl', 'trajectory.json', 'exit.json'];
const fileNames = [
  'inputs.json',
  'manifest.json',
  'result.json',
  'collector.jsonl',
  'config.resolved.json',
  'environment.json',
  'system.jsonl',
];
const sampleNames = [
  'ebpf',
  'container-samples',
  'host-samples',
  'tool-snapshots',
  'events',
  'context-snapshots',
  'model-requests',
  'tool-calls',
].map((x) => x + '.jsonl');
async function indexRecordMeta(entries) {
  await Promise.all(
    entries.map(async (entry) => {
      if (entry.meta) return;
      const json = async (name) => {
        try {
          return JSON.parse((await entry.files[name]?.text()) || '{}') || {};
        } catch {
          return {};
        }
      };
      const [inputs, cfg, result, manifest] = await Promise.all(
        ['inputs.json', 'config.resolved.json', 'result.json', 'manifest.json'].map(json),
      );
      entry.meta = {
        id: manifest.run_id || result.run_id || '',
        task: inputs.task_id || '',
        workload: inputs.dataset || '',
        harness: cfg.harness_id || entry.instance || '',
        reward: result.reward,
        experiment: manifest.experiment_id || cfg.experiment_id || '',
        model: cfg.model_name || cfg.model?.name || cfg.model?.model || '',
        execution: result.execution_status || '',
        validation: result.validation_status || '',
        collection: result.collection_status || '',
        created: manifest.created_at_utc || manifest.clock_anchor?.utc || '',
      };
    }),
  );
}
async function addFiles(entries, mode = $('#importMode').value) {
  const ticket = generation;
  const rows = mode === 'runs' ? [] : await readScores(entries);
  if (ticket !== generation) return;
  let groups = new Map(),
    added = [];
  for (let [path, file] of mode === 'scores' ? [] : entries) {
    let parts = path.split('/'),
      key = parts.pop(),
      inst = '';
    if (nativeNames.includes(key) && parts.at(-3) === 'instances' && parts.at(-1) === 'native') {
      inst = parts.at(-2);
      parts.splice(-3);
      key = 'native/' + key;
    } else if (
      sampleNames.includes(key) &&
      parts.at(-3) === 'instances' &&
      ['resources', 'trace'].includes(parts.at(-1))
    ) {
      inst = parts.at(-2);
      parts.splice(-3);
    } else if (!fileNames.includes(key)) continue;
    const id = parts.join('/');
    if (!groups.has(id)) groups.set(id, { base: {}, instances: new Map() });
    let g = groups.get(id);
    if (inst) {
      if (!g.instances.has(inst)) g.instances.set(inst, {});
      g.instances.get(inst)[key] = file;
    } else g.base[key] = file;
  }
  for (let [path, g] of groups) {
    if (!g.base['result.json'] || (!g.base['manifest.json'] && !g.base['collector.jsonl'] && !g.instances.size))
      continue;
    if (!g.instances.size) g.instances.set('', {});
    for (let [instance, files] of g.instances) {
      added.push({ path, instance, files: { ...g.base, ...files } });
    }
  }
  if (!added.length && !rows.length) return toast('当前导入范围内没有运行或评分。请检查目录和导入范围。');
  await indexRecordMeta(added);
  if (ticket !== generation) return;
  const identity = (x) => JSON.stringify([runReference(x) || x.path, x.instance]);
  const known = new Map(records.map((x) => [identity(x), x]));
  const unique = new Set();
  for (const entry of added) {
    const id = identity(entry);
    if (!known.has(id)) {
      entry.key = records.length;
      records.push(entry);
      known.set(id, entry);
      if (chosen.size < 4) chosen.add(entry);
    }
    unique.add(known.get(id));
  }
  $('#find').value = '';
  resetFilters();
  returnPage = 6;
  returnY = 0;
  linkScores(rows);
  scoreQuery = scoreFilter = runQuery = '';
  if (!unique.size || (reports.size && page === 7)) {
    if (!current && records.length) current = records[0];
    go(7);
    return;
  }
  if (records.length > 1) {
    current = [...unique][0];
    page = 6;
    indexRuns(records);
    go(6);
  } else openRun([...unique][0]);
}
async function readEntry(entry, path = '') {
  if (entry.isFile) {
    let file = await new Promise((ok, no) => entry.file(ok, no));
    return [[path + entry.name, file]];
  }
  const it = entry.createReader(),
    out = [];
  while (true) {
    let batch = await new Promise((ok, no) => it.readEntries(ok, no));
    if (!batch.length) break;
    for (let child of batch) {
      if (
        child.isFile &&
        !fileNames.includes(child.name) &&
        !sampleNames.includes(child.name) &&
        !nativeNames.includes(child.name) &&
        !scoreNames.includes(child.name)
      )
        continue;
      if (child.isDirectory && ['.git', '.venv', 'node_modules'].includes(child.name)) continue;
      for (let a of await readEntry(child, path + entry.name + '/')) out.push(a);
    }
  }
  return out;
}
function chooseDirectory(mode) {
  if ($('dialog').open) $('dialog').close();
  const picker = $('#pick');
  picker.dataset.mode = mode;
  picker.click();
}
$('#add').onclick = () => chooseDirectory($('#importMode').value);
$('#pick').onchange = (e) => {
  addFiles(
    Array.from(e.target.files, (f) => [f.webkitRelativePath || f.name, f]),
    e.target.dataset.mode || $('#importMode').value,
  );
  e.target.value = '';
  delete e.target.dataset.mode;
};
$('#pick').oncancel = () => {
  delete $('#pick').dataset.mode;
};
window.ondragover = (e) => {
  e.preventDefault();
  $('#drop').hidden = false;
};
window.ondragleave = (e) => {
  if (!e.relatedTarget) $('#drop').hidden = true;
};
window.ondrop = async (e) => {
  e.preventDefault();
  $('#drop').hidden = true;
  try {
    const ticket = generation;
    let a = Array.from(e.dataTransfer.items, (x) => x.webkitGetAsEntry?.()).filter(Boolean);
    toast('正在读取目录…');
    const entries = await Promise.all(a.map((x) => readEntry(x)));
    if (ticket === generation) await addFiles(entries.flat());
  } catch (err) {
    toast('读取失败，请使用选择数据目录。' + err.message);
  }
};
function load(entry) {
  if (entry.run) return Promise.resolve(entry.run);
  if (entry.loading) return entry.loading;
  entry.loading = new Promise((resolve, reject) => {
    const worker = (entry.worker = new Worker(url));
    function finish() {
      worker.terminate();
      entry.worker = null;
      entry.loading = null;
    }
    worker.onmessage = ({ data }) => {
      if (data.partial) {
        entry.partial = data.partial;
        if (current === entry && page === 0) render();
        return;
      }
      finish();
      entry.partial = null;
      if (data.error) reject(Error(data.error));
      else {
        entry.run = data.run;
        resolve(data.run);
      }
    };
    worker.onerror = (e) => {
      finish();
      reject(Error(e.message || '工作线程启动失败'));
    };
    worker.postMessage({ files: entry.files });
  });
  return entry.loading;
}
let returnPage = 6,
  returnY = 0;
function openRun(entry) {
  if (page >= 5) {
    returnPage = page;
    returnY = window.scrollY;
  }

  current = entry;
  focus = null;
  stepFilter = '关键步骤';
  if (page >= 5) page = 0;
  for (const k in panels) delete panels[k];
  window.scrollTo(0, 0);
  render();
  $('#list .active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  if (!entry.run)
    load(entry)
      .then(() => {
        if (current === entry && page < 5) render();
      })
      .catch((e) => {
        if (current === entry && page < 5) view.innerHTML = empty('无法读取归档 · ' + e.message);
      });
}
$('#clear').onclick = () => {
  if (!confirm('清空已导入的运行和评分？本地文件不会被删除。')) return;
  resetFilters();
  returnPage = 6;
  returnY = 0;
  recordSort = 'time_desc';
  for (let r of records) r.worker?.terminate();
  generation++;
  records = [];
  reports.clear();
  scoreGroups.clear();
  scoreQuery = scoreFilter = runQuery = '';
  chosen.clear();
  current = null;
  $('#list').replaceChildren();
  $('#db').replaceChildren();
  $('#find').value = '';
  go(0);
};
function label(x) {
  return x.instance || brief(x)?.name || x.path.split('/').at(-1);
}
function short(x) {
  let s = brief(x)?.id || x.path.split('/').at(-1);
  return s.length > 22 ? s.slice(0, 15) + '…' + s.slice(-5) : s;
}
function runStamp(x) {
  const r = brief(x) || x.meta,
    date = new Date(r?.created);
  return r?.created && num(date.getTime())
    ? date.toLocaleString('zh-CN', {
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false,
      })
    : short(x);
}
let runQuery = '';
function list() {
  if (page >= 5) return;
  const filtered = orderedRecords(records.filter((x) => matches(x) && matchesDiagnosis(x)));
  $('#count').textContent =
    filtered.length === records.length ? records.length : filtered.length + ' / ' + records.length;
  $('#list').innerHTML =
    filtered
      .map((x) => {
        const r = brief(x),
          m = recordMeta(x),
          d = r?.diagnosis;
        const task = r?.task || m.task || label(x),
          stamp = runStamp(x);
        return (
          '<button title="' +
          esc(
            [x.path, task, m.harness, m.workload, m.experiment, m.model, d?.group, d?.why]
              .filter(Boolean)
              .join(' · '),
          ) +
          '" data-run="' +
          x.key +
          '" class="' +
          (current === x && page < 6 ? 'active' : '') +
          '"><i class="dot ' +
          stateClass(d) +
          '"></i><span>' +
          esc(task) +
          '<small>' +
          esc([filterLabel('harness', m.harness || label(x)), stamp].filter(Boolean).join(' · ')) +
          '</small></span></button>'
        );
      })
      .join('') || empty('无匹配记录');
}
$('#find').oncompositionend = () => $('#find').oninput();
$('#find').oninput = (e) => {
  if (e?.isComposing) return;
  if (page === 7) {
    scoreQuery = $('#find').value;
    render();
    return;
  }
  batchFilter = '';
  if (page === 6) render();
  else list();
};
document.addEventListener('change', (e) => {
  if (e.target.id === 'diagnosis') {
    batchFilter = e.target.value;
    render();
    return;
  }
  const key = e.target.dataset.recordFilter;
  if (!key) return;
  if (key === 'sort') recordSort = e.target.value;
  else {
    recordFilters[key] = e.target.value;
    batchFilter = '';
  }
  if (page === 6) render();
  else list();
});
document.addEventListener('click', (e) => {
  let b = e.target.closest('[data-run]');
  if (b) openRun(records[b.dataset.run]);
});
async function raw(file, n, other, range = false) {
  const f = current.files[file];
  if (!f) return toast('归档缺少 ' + file);
  const modal = $('dialog');
  const back = modal.open ? [$('#dt').textContent, $('#db').innerHTML, modal.scrollTop] : null;
  const restore = back
    ? button('← 返回详情', () => {
        dialog(back[0], back[1]);
        modal.scrollTop = back[2];
      })
    : '';
  const path = esc(f.webkitRelativePath || current.path + '/' + file);
  const browse = n && !other && file.endsWith('.jsonl');
  const controls = browse
    ? '<form class="flex rawNav"><button type="button" id="prevLine">上一行</button><button type="button" id="nextLine">下一行</button><label>第 <input type="number" min="1" required id="lineNumber" aria-label="行号"> 行</label><button>跳转</button></form>'
    : '';
  dialog(
    file,
    '<div class="flex">' +
      restore +
      '<span class="fill"></span>' +
      controls +
      '</div><p class="hint">' +
      path +
      ' · 长整数以字符串展示，保留原始精度</p><div id="rawBody"></div>',
  );
  const body = $('#rawBody');
  function pretty(line, number) {
    let value = line;
    try {
      value = JSON.stringify(JSON.parse(line.replace(/(:\s*)(-?\d{16,})(?=\s*[,}\]])/g, '$1"$2"')), null, 2);
    } catch {}
    return (number ? '<b>第 ' + number + ' 行</b>' : '') + '<pre>' + esc(value) + '</pre>';
  }
  async function show(start) {
    body.textContent = '正在读取…';
    const form = $('.rawNav');
    if (form) for (const el of form.elements) el.disabled = true;
    try {
      if (!start) {
        body.innerHTML = pretty(await f.text());
        return;
      }
      // Stream only as far as the requested lines. Never materialize the whole sample file.
      const reader = f.stream().pipeThrough(new TextDecoderStream()).getReader();
      let tail = '',
        index = 0,
        rows = '',
        more = false;
      const stop = other || start;
      try {
        while (body.isConnected && modal.open) {
          const { value, done } = await reader.read();
          const batch = (tail + (value || '')).split('\n');
          tail = batch.pop();
          if (done && tail) batch.push(tail);
          for (const line of batch) {
            index++;
            if (index > stop) {
              more = true;
              break;
            }
            if (index === start || index === stop || (range && index > start)) rows += pretty(line, index);
          }
          if (done || more || (!browse && index >= stop)) break;
        }
      } finally {
        await reader.cancel();
      }
      body.innerHTML = rows || empty('未找到该行，文件共 ' + index + ' 行。');
      if (form) {
        const line = form.querySelector('input');
        line.disabled = false;
        line.value = start;
        form.querySelector('button:last-child').disabled = false;
        const prev = form.querySelector('#prevLine'),
          next = form.querySelector('#nextLine');
        prev.disabled = start === 1 || !index;
        next.disabled = !more;
        prev.onclick = () => show(Math.min(index, start - 1));
        next.onclick = () => show(start + 1);
        form.onsubmit = (e) => {
          e.preventDefault();
          show(line.valueAsNumber);
        };
      }
    } catch (e) {
      body.textContent = '无法读取 · ' + e.message;
    }
  }
  await show(n);
}
const ref = (file, n, txt) => button(txt || '#' + n, () => raw(file, n));
function go(i, range = null) {
  page = i;
  focus = range;
  window.scrollTo(0, 0);
  render();
}
const jump = (t, end = t) => button('定位时间轴', () => go(1, [Math.max(0, t - 1), end + 1]));
function gapInfo(g) {
  return message(
    names[g.source] + ' · ' + g.type + '超限 ' + fmt(g.duration - g.limit) + ' ms',
    '第 <b>' +
      fmt(g.t, 3) +
      ' s</b>　' +
      esc(phases[g.phase] || g.phase || '阶段未知') +
      '　间隔 <b>' +
      fmt(g.duration) +
      ' ms</b> / 阈值 ' +
      fmt(g.limit, 0) +
      ' ms　' +
      (g.method ? esc(g.method) + '　' : '') +
      (num(g.read) ? '该点读取耗时 ' + fmt(g.read) + ' ms' : ''),
    jump(g.t, g.t + g.duration / 1000) +
      button('原始记录 #' + g.line + (g.other ? '–' + g.other : ''), () => raw(g.file, g.line, g.other), ''),
  );
}
function alertInfo(r) {
  const remaining = r.issues.filter((x) => !r.gaps.some((g) => x === g.source + '_sampling_gap'));
  return (
    (r.gaps[0] ? gapInfo(r.gaps[0]) : '') +
    (r.gaps.length
      ? '<div class="flex row"><code>' +
        esc(r.issues.filter((x) => !remaining.includes(x)).join(' · ')) +
        '</code><span class="fill"></span>' +
        (page === 3 ? '' : button('全部诊断 →', () => go(3))) +
        '</div>'
      : '') +
    (remaining.length || r.notes.length || (!r.gaps.length && r.status === 'partial')
      ? message(
          '归档提示',
          [...remaining, ...r.notes].map(esc).join('　·　') || '归档未给出具体原因，请查看 result.json。',
          button('查看 result.json', () => raw('result.json')) +
            (page === 3 ? '' : button('全部诊断', () => go(3))),
        )
      : '')
  );
}

const titles = {
  cpu: 'CPU 使用率',
  pss: 'PSS',
  uss: 'USS',
  rss: 'RSS',
  swap: 'Swap',
  threads: '线程数',
  processes: '进程数',
  memory: '内存使用',
  rx: '网络接收',
  tx: '网络发送',
  cpuPsi: 'CPU PSI',
  memoryPsi: '内存 PSI',
  ioPsi: 'I/O PSI',
  read: '磁盘读取',
  write: '磁盘写入',
  gap: '采样间隔',
  readMs: '采集耗时',
  faults: '缺页',
  switches: '上下文切换',
  oom: 'OOM Kill 累计',
  throttle: 'CPU 节流累计',
};
function title(k) {
  let [name, d] = k.split('@');
  return (titles[name] || name) + (d ? ' · ' + d : '');
}
function unit(k) {
  let key = k.split('@')[0];
  return key === 'cpu' || key.endsWith('Psi')
    ? '%'
    : ['memory', 'pss', 'uss', 'rss', 'swap'].includes(key)
      ? 'MiB'
      : ['read', 'write', 'rx', 'tx'].includes(key)
        ? 'MiB/s'
        : ['gap', 'readMs'].includes(key)
          ? 'ms'
          : ['faults', 'switches'].includes(key)
            ? '次/s'
            : '';
}
let mounts = [];
function chart(h, setup) {
  let id = 'plot' + mounts.length;
  mounts.push(() => {
    const el = document.getElementById(id);
    if (!el) return;
    const ch = echarts.init(el, null, { renderer: 'canvas' });
    plots.push(ch);
    setup(ch);
  });
  return '<div id="' + id + '" class="chart" style="height:' + h + 'px"></div>';
}
function draw(ch, opt) {
  ch.setOption({
    animation: false,
    color: colors,
    textStyle: { fontFamily: 'Segoe UI, Microsoft YaHei, sans-serif', color: '#52667b' },
    tooltip: { trigger: 'axis', renderMode: 'richText', confine: true },
    legend: { top: 0, type: 'scroll', icon: 'roundRect', itemWidth: 13, itemHeight: 7 },
    grid: { top: 49, bottom: 36, left: 66, right: 34 },
    toolbox: {
      right: 0,
      top: -4,
      feature: { saveAsImage: { title: '保存 PNG', pixelRatio: 2, backgroundColor: '#fff' } },
    },
    ...opt,
  });
}
function axes(max, range) {
  return {
    xAxis: {
      type: 'value',
      min: 0,
      max,
      axisLabel: { formatter: (v) => +v.toFixed(3) + 's', hideOverlap: true },
      axisLine: { lineStyle: { color: '#b9c6d0' } },
    },
    dataZoom: [
      {
        type: 'inside',
        startValue: range?.[0] ?? 0,
        endValue: Math.min(max, range?.[1] ?? max),
        filterMode: 'none',
        moveOnMouseMove: true,
      },
      { type: 'slider', height: 17, bottom: 6, brushSelect: true, showDetail: false, borderColor: '#dce6ee' },
    ],
  };
}
function link(ch, group) {
  ch.group = group;
  echarts.connect(group);
  ch.on('dblclick', () => ch.dispatchAction({ type: 'dataZoom', start: 0, end: 100 }));
}
function lineChart(lines, max, range = null, group = '', height = 260, marks = []) {
  lines = lines.filter((l) => l.data?.length);
  if (!lines.length) return empty();
  return chart(height, (ch) => {
    draw(ch, {
      ...axes(max, range),
      legend: { right: 35 },
      grid: { top: 44, bottom: 57, left: 67, right: 34 },
      yAxis: {
        type: 'value',
        name: lines[0].unit || '',
        nameGap: 12,
        splitNumber: 4,
        splitLine: { lineStyle: { color: '#edf1f6' } },
      },
      series: lines.map((l, i) => ({
        name: l.name,
        type: 'line',
        data: l.data,
        encode: { x: 0, y: 1, tooltip: [1] },
        showSymbol: l.data.length < 40,
        symbolSize: 6,
        sampling: 'lttb',
        lineStyle: { width: 1.8 },
        itemStyle: { color: l.color || colors[i % colors.length] },
        markLine:
          i || !marks.length
            ? undefined
            : {
                silent: true,
                symbol: 'none',
                label: { position: 'insideEndTop', formatter: (p) => p.name },
                data: marks,
              },
        areaStyle: lines.length === 1 ? { opacity: 0.06 } : undefined,
      })),
    });
    if (group) link(ch, group);
    ch.getZr().on('click', (e) => {
      let pt = [e.offsetX, e.offsetY];
      if (!ch.containPixel('grid', pt)) return;
      let [t] = ch.convertFromPixel({ gridIndex: 0 }, pt),
        best,
        dist = Infinity;
      for (let l of lines)
        if (l.file) {
          for (let a of l.data) {
            let d = Math.abs(a[0] - t);
            if (d < dist) {
              dist = d;
              best = [l.file, a[2]];
            }
          }
        }
      if (best) raw(...best);
    });
  });
}
function series(r, s, k, color) {
  let a = r.data[s];
  return { name: names[s] + ' · ' + title(k), unit: unit(k), data: a?.series[k], file: a?.file, color };
}
function bars(labels, groups, u, click) {
  if (!labels.length) return empty();
  return chart(262, (ch) => {
    draw(ch, {
      legend: { right: 40 },
      xAxis: { type: 'category', data: labels },
      yAxis: { type: 'value', name: u, splitNumber: 4 },
      series: groups.map(([name, data, type = 'bar']) => ({
        name,
        type,
        data,
        barMaxWidth: 30,
        itemStyle: { borderRadius: [4, 4, 0, 0] },
      })),
    });
    if (click) ch.on('click', (e) => click(e.dataIndex));
  });
}
function timeline(r) {
  const group = 'sync' + ++zoomGroup,
    max = r.end,
    range = focus;
  const phaseColor = {
    harness: '#657e9b',
    model_request: '#326ccc',
    tool_execute: '#109385',
    sdk_import: '#8971bd',
    container_start: '#6f94b9',
    sampler_start: '#74b6af',
    terminal_snapshot: '#708aa4',
    container_cleanup: '#9baabe',
    全局审计: '#a7b7c9',
    采样超限: '#df7133',
  };
  let keys = [
    'harness',
    'sdk_import',
    'container_start',
    'sampler_start',
    'model_request',
    'tool_execute',
    'terminal_snapshot',
    'container_cleanup',
  ].filter((k) => r.events.some((e) => e.phase === k));
  let events = r.events.filter((e) => keys.includes(e.phase));
  if (r.audit.length) {
    keys.push('全局审计');
    events = events.concat(
      r.audit.map((p) => ({
        a: p.t,
        b: p.t + (p.async ? 0 : p.read / 1000),
        phase: '全局审计',
        line: p.line,
        host: true,
      })),
    );
  }
  if (r.gaps.length) {
    keys.push('采样超限');
    events = events.concat(
      r.gaps.map((g) => ({ a: g.t, b: g.t + g.duration / 1000, phase: '采样超限', line: g.line, g })),
    );
  }
  let html = events.length
    ? chart(90 + keys.length * 27, (ch) => {
        draw(ch, {
          ...axes(max, range),
          legend: { show: false },
          grid: { left: 98, right: 34, top: 12, bottom: 57 },
          tooltip: {
            trigger: 'item',
            renderMode: 'richText',
            confine: true,
            formatter: (p) => {
              let e = events[p.dataIndex];
              return (
                stepLabel(e) +
                '  ' +
                (e.status || '') +
                ' ' +
                (e.error || '') +
                '  ' +
                fmt(e.a, 3) +
                ' s   ' +
                (e.open
                  ? e.cutoff
                    ? '本地截停，实际耗时未知'
                    : '未记录结束'
                  : e.b > e.a
                    ? fmt((e.b - e.a) * 1e3, 1) + ' ms'
                    : '')
              );
            },
          },
          yAxis: {
            type: 'category',
            inverse: true,
            data: keys.map((k) => phases[k] || k),
            axisTick: { show: false },
            axisLine: { show: false },
            splitArea: { show: true, areaStyle: { color: ['#f6f9fc', '#fff'] } },
          },
          series: [
            {
              type: 'custom',
              encode: { x: [0, 1], y: 2 },
              data: events.map((e) => [
                e.a,
                e.b,
                keys.indexOf(e.phase),
                isProblem(e) && e.phase !== 'harness' ? 1 : 0,
              ]),
              renderItem: (p, api) => {
                let y = api.value(2),
                  a = api.coord([api.value(0), y]),
                  b = api.coord([api.value(1), y]),
                  shape = echarts.graphic.clipRectByRect(
                    { x: a[0], y: a[1] - 7, width: Math.max(4, b[0] - a[0]), height: 14 },
                    p.coordSys,
                  );
                if (shape)
                  return {
                    type: 'rect',
                    shape: { ...shape, r: 3 },
                    style: { fill: api.value(3) ? '#c32f4c' : phaseColor[keys[y]] || '#7590ab' },
                  };
              },
            },
          ],
        });
        link(ch, group);
        ch.on('click', (p) => {
          const e = events[p.dataIndex];
          if (e?.id && (['tool_execute', 'model_request'].includes(e.phase) || isProblem(e)))
            return stepDialog(r, e);
          if (e) raw(e.g?.file || (e.host ? 'host-samples.jsonl' : 'events.jsonl'), e.line, e.g?.other);
        });
      })
    : empty('缺少可定位的事件记录');
  let markers = r.gaps
    .slice(0, 12)
    .map((g) => ({ xAxis: g.t, lineStyle: { color: '#e1634b' }, label: { show: false } }));
  const tracks = {
    '内存与 CPU': [
      [
        ['host', 'pss'],
        ['host', 'uss'],
        ['container', 'memory'],
      ],
      [
        ['host', 'cpu'],
        ['container', 'cpu'],
        ['system', 'cpu'],
      ],
    ],
    采样质量: [
      [
        ['host', 'readMs'],
        ['container', 'readMs'],
        ['system', 'readMs'],
      ],
      [
        ['host', 'gap'],
        ['system', 'gap'],
        ['container', 'gap'],
      ],
    ],
    仅事件: [],
  };
  const control =
    '<select id="track" aria-label="联动曲线">' +
    Object.keys(tracks)
      .map((k) => '<option ' + (panels.track === k ? 'selected' : '') + '>' + k + '</option>')
      .join('') +
    '</select>';
  const rows = tracks[panels.track] || tracks['内存与 CPU'];
  for (let row of rows) {
    let a = row.map(([s, k], i) => series(r, s, k, colors[i]));
    if (a.some((l) => l.data)) {
      const htmlLine = lineChart(a, max, range, group, 232, markers);
      html += htmlLine.replace('style="height:', 'style="margin-left:31px;width:calc(100% - 31px);height:');
    }
  }
  return box(
    '阶段与资源联动',
    html,
    '时间相对归档时钟锚点。深红条块为异常步骤，橙红标记为采样超限。点击查看详情。',
    control +
      button('查看事件明细 ↓', () => $('#eventTable').scrollIntoView({ block: 'start' })) +
      button('恢复全程', () => go(1), ''),
  );
}
function runHeader(r) {
  return (
    '<div class="flex runStatus">' +
    badge(r.validation, '归档验证 · ') +
    (num(current.meta?.reward) ? '<span class="pill">归档得分 ' + esc(current.meta.reward) + '</span>' : '') +
    runScore(current.scores) +
    (r.diagnosis.submission ? badge(r.diagnosis.submission, '提交 · ') : '') +
    badge(r.status, '采集 · ') +
    (r.replay && r.replay !== 'not_applicable' ? badge(r.replay, '回放 · ') : '') +
    '</div>'
  );
}
function receiptTable(r) {
  return table(
    [
      '来源',
      '实测 / 预期',
      '覆盖率',
      '周期 ms',
      '最大间隔 ms',
      '首 / 尾空窗 ms',
      '采集 CPU s',
      '间隔与覆盖',
      '回执',
    ],
    Object.entries(r.data).map(([k, d]) => {
      const a = d.receipt,
        fail =
          d.measured === 0 ||
          [a?.head_gap_ns, a?.tail_gap_ns, a?.max_gap_ns].some((v) => v > 3 * d.period * 1e6) ||
          r.gaps.some((x) => x.source === k) ||
          r.issues.includes(k + '_sampling_gap') ||
          (num(d.coverage) && d.coverage < 0.95);
      return [
        explain(names[k]),
        esc(d.measured) + ' / ' + esc(d.expected),
        pct(d.coverage),
        esc(d.period),
        fmt(d.maxGap),
        fmt(a?.head_gap_ns / 1e6) + ' / ' + fmt(a?.tail_gap_ns / 1e6),
        fmt(a?.collector_cpu_ns / 1e9, 3),
        fail ? badge('failed') : num(d.coverage) && num(d.period) && num(d.maxGap) && a ? badge('passed') : '—',
        a ? ref('collector.jsonl', a.line) : '—',
      ];
    }),
  );
}
function kernelPanel(r) {
  const { report: q, rows } = r.ebpf;
  const status = { complete: '采集完成', partial: '记录不完整', unavailable: '不可用', disabled: '未开启' };
  const reasons = {
    helper_missing: '未找到 art-ebpf', container_not_local: '无法核对本机容器',
    load_failed: '内核加载失败，请检查权限和 BTF', attach_failed: '探针挂载失败',
    loss: '缓冲区或跟踪记录有丢失', stream_mismatch: '文件缺失或记录与回执不符',
    no_container: '未连接任务容器', profile: '当前采集档位未启用', configuration: '运行配置已关闭',
  };
  const label = esc(status[q.status] || '未知') + (q.reason ? ' · ' + esc(reasons[q.reason] || q.reason) : '');
  if (!rows.length && q.status !== 'complete') return box('内核事件', empty(label));
  const counts = (scope) => {
    const a = rows.filter((x) => x.scope === scope);
    const count = (kind) => a.filter((x) => x.kind === kind).length;
    const sum = (k) => a.reduce((v, x) => v + (num(x[k]) ? x[k] : 0), 0);
    return [names[scope], count('fork'), count('exec'), count('exit'), count('oom'),
      count('direct_reclaim') + count('memcg_reclaim'), sum('pages'), fmt(sum('duration_ns') / 1e6, 3),
      sum('wait_count'), fmt(sum('wait_ns') / 1e6, 3)];
  };
  const kind = { fork: '创建', exec: '执行', exit: '退出', wait: '窗口结束', oom: 'OOM 受害者',
    direct_reclaim: '直接回收', memcg_reclaim: '内存组回收' };
  function records(items, waits = false) {
    if (!items.length) return empty(q.status === 'complete' ? '采集窗口内未观测到此类事件' : '记录不完整，无法确认是否发生');
    const cols = ['时间 s', '范围', '事件类型', '进程名', 'PID / TID'];
    const reclaim = items[0].kind.endsWith('_reclaim');
    const extra = waits ? ['等待次数', '累计 ms', '最长 ms'] : reclaim ? ['回收页数', '回收 ms'] : ['父 PID'];
    const n = 100;
    let offset = 0;
    function slice(i) {
      return table([...cols, ...extra, '定位'], items.slice(i, i + n).map((x) => [
        fmt(x.t, 4), names[x.scope], kind[x.kind], esc(x.comm), x.pid + ' / ' + x.tid,
        ...(waits ? [x.wait_count, fmt(x.wait_ns / 1e6, 3), fmt(x.wait_max_ns / 1e6, 3)]
          : reclaim ? [esc(x.pages), fmt(x.duration_ns / 1e6, 3)] : [esc(x.ppid)]),
        (num(x.t) ? jump(x.t) : '') + ref('ebpf.jsonl', x.line),
      ]));
    }
    const more = (i) => button('第 ' + (i / n + 1) + ' 页', () => {
      offset = i;
      $('#kernelRows').innerHTML = pageRows();
    });
    function pageRows() {
      return (offset ? more(offset - n) : '') + ' 共 ' + items.length + ' 条 ' +
        (offset + n < items.length ? more(offset + n) : '') + slice(offset);
    }
    return '<div id="kernelRows">' + pageRows() + '</div>';
  }
  return box('内核事件 · ' + label,
    table(['范围', '创建', '执行', '退出', 'OOM', '回收次数', '回收页数', '回收 ms', '等待次数', '等待 ms'],
      ['host', 'container'].map(counts)) +
    '<p class="hint">观测窗口 ' + fmt(r.ebpf.from, 3) + ' – ' + fmt(r.ebpf.to, 3) + ' s · 探针 ' + esc(q.probes) + ' 个 · 丢失 ' + esc(q.lost) + ' · 读取器 CPU ' +
    fmt(q.reader_cpu_us / 1000) + ' ms · 峰值 RSS ' + fmt(q.reader_peak_rss_bytes / 1048576) + ' MiB</p>',
    '创建和退出包含线程。调度等待按线程在退出或窗口结束时汇总，定位时间是汇总时刻。各线程耗时可重叠。') +
    sections('kernel', {
      进程生命周期: () => records(rows.filter((x) => ['fork', 'exec', 'exit'].includes(x.kind))),
      OOM: () => records(rows.filter((x) => x.kind === 'oom')),
      内存回收: () => records(rows.filter((x) => x.kind.endsWith('_reclaim'))),
      调度等待: () => records(rows.filter((x) => num(x.wait_count)).sort((a, b) => b.wait_ns - a.wait_ns), true),
    });
}

function resource(r) {
  let keys = Object.keys(r.data);
  if (r.ebpf) keys.push('ebpf');
  if (!keys.length) return empty('当前档位没有周期采集数据');
  if (!keys.includes(scope)) scope = keys[0];
  const tabs =
    '<div class="tabs">' +
    keys
      .map((k) =>
        button(
          names[k],
          () => {
            scope = k;
            render();
          },
          scope === k ? 'active' : '',
        ),
      )
      .join('') +
    '</div>';
  if (scope === 'ebpf') return tabs + kernelPanel(r);
  const d = r.data[scope],
    metrics = Object.keys(d.summary).filter((k) => !['readMs', 'gap'].includes(k)),
    group = 'resource' + ++zoomGroup;
  return (
    tabs +
    scopeStats(r, scope) +
    resourceTrend(r, metrics, group) +
    '<details class="box"><summary>指标统计与峰值定位 · ' +
    metrics.length +
    ' 项</summary>' +
    table(
      ['指标', '单位', '有效点', '平均', 'P95', '峰值', '峰值时刻 / 原始记录'],
      metrics.map((k) => {
        let s = d.summary[k];
        let peak = d.series[k].find((x) => x[1] === s.max);
        return [
          explain(title(k)),
          unit(k),
          s.count,
          fmt(s.avg),
          fmt(s.p95),
          fmt(s.max),
          jump(peak[0]) + ref(d.file, peak[2], fmt(peak[0], 3) + ' s · #' + peak[2]),
        ];
      }),
    ) +
    '<p class="hint">' +
    (scope === 'host'
      ? 'CPU 按相邻点的进程 CPU 时间增量估算，100% 代表一核。短命进程可能低估。'
      : scope === 'container'
        ? '容器 CPU 以单核为 100%。配置预算 ' +
          esc(r.limits?.cpu_millis) +
          ' mCPU / ' +
          esc(r.limits?.memory_mib) +
          ' MiB。'
        : 'CPU 为全机非空闲且非 I/O 等待占比。PSI 为 some.avg10。网络汇总非回环接口，磁盘分设备显示。') +
    '</p></details>' +
    (scope === 'host' && d.processes.length ? processList(d) : '')
  );
}
function resourceTrend(r, metrics, group) {
  const units = [...new Set(metrics.map(unit))];
  if (!units.length) return empty('此范围没有可绘制的指标');
  const labels = {
    MiB: '内存',
    '%': 'CPU 与压力',
    '次/s': '缺页与切换',
    'MiB/s': '磁盘与网络',
    '': '进程与计数',
  };
  if (!units.includes(panels.unit)) panels.unit = units.includes('MiB') ? 'MiB' : units[0];
  const menu =
    '<select id="unit" aria-label="指标类别">' +
    units
      .map(
        (u) =>
          '<option value="' +
          u +
          '" ' +
          (u === panels.unit ? 'selected' : '') +
          '>' +
          esc(labels[u] || u) +
          '</option>',
      )
      .join('') +
    '</select>';
  const lines = metrics.filter((k) => unit(k) === panels.unit).map((k) => series(r, scope, k));
  return box(
    names[scope] + ' · 资源变化',
    lineChart(lines, r.end, null, group, 315),
    '点击图例切换指标，点击曲线查看最近的样本。',
    menu,
  );
}

function diagnostics(r) {
  const h = r.data.host?.receipt,
    ga = h?.global_audit,
    missing = [];
  function inspect(source, group) {
    for (let [k, v] of Object.entries(group?.fields || {}))
      for (let [why, n] of Object.entries(v.missing || {}))
        missing.push([esc(source), esc(k), esc(why), esc(n), esc(group.expected)]);
  }
  for (let row of r.receipts) {
    inspect(names[row.source] + ' / 采样', row.sample_fields);
    inspect(names[row.source] + ' / 进程', row.process_fields);
  }
  for (let [k, v] of Object.entries(r.trace.field_quality || {})) inspect(k, v);
  const group = 'diag' + ++zoomGroup;
  return (
    alertInfo(r) +
    sections('diagnostic', {
      完整性: () =>
        box(
          '采集完整性',
          receiptTable(r),
          '无有效点、覆盖率低于 95% 或首尾及相邻间隔超过 3 个周期会触发告警。间隔检查与归档总状态分别展示。',
        ) +
        (r.gaps.length
          ? box(
              '超限采样点',
              table(
                ['来源', '位置 s', '类型', '间隔 ms', '阈值 ms', '读取 ms', '采样方式', '阶段', '定位'],
                r.gaps.map((g) => [
                  names[g.source],
                  fmt(g.t, 3),
                  g.type,
                  fmt(g.duration),
                  fmt(g.limit),
                  fmt(g.read),
                  esc(g.method),
                  esc(g.phase),
                  jump(g.t, g.t + g.duration / 1000) + ref(g.file, g.line),
                ]),
              ),
            )
          : ''),
      采集开销: () =>
        box(
          '采集器开销',
          table(
            ['采集器', 'CPU 时间 s', '累计读取 s', '平均 ms', 'P95 ms', '最长 ms', '写入 KiB'],
            r.receipts.map((a) => {
              let s = r.data[a.source]?.summary.readMs;
              return [
                esc(names[a.source] || a.source),
                fmt(a.collector_cpu_ns / 1e9, 3),
                fmt(a.read_duration_ns / 1e9, 3),
                fmt(s?.avg),
                fmt(s?.p95),
                fmt(s?.max),
                fmt(a.written_bytes / 1024, 1),
              ];
            }),
          ),
          'CPU 时间按线程或进程累计，不等同于对任务的拖慢时间。评估实际扰动需要关闭采集的对照实验。',
        ) +
        (ga
          ? box(
              '后台全局审计',
              cards([
                ['执行次数', ga.count],
                ['失败', ga.failures],
                ['累计耗时', fmt(ga.duration_ns / 1e6), 'ms'],
                ['最大耗时', fmt(ga.max_duration_ns / 1e6), 'ms'],
                ['CPU 时间', fmt(ga.cpu_ns / 1e6), 'ms'],
              ]),
              '后台 CPU 已计入主机采集器总量。',
            )
          : '') +
        (r.audit.length
          ? box(
              '全局审计记录',
              table(
                ['时间 s', '方式', '所在采样读取 ms', '记录'],
                r.audit.map((a) => [
                  fmt(a.t, 3),
                  a.async ? '异步提交' : '同步复查',
                  fmt(a.read),
                  jump(a.t) + ref('host-samples.jsonl', a.line),
                ]),
              ),
              '采样读取耗时包含该点的其他读取，不代表单独审计时间。',
            )
          : ''),
      采样曲线: () =>
        Object.entries(r.data)
          .map(([k, d]) => {
            const marks = num(d.period)
              ? [1, 3].map((i) => ({
                  name: (i === 1 ? '周期 ' : '阈值 ') + d.period * i + ' ms',
                  yAxis: d.period * i,
                  lineStyle: { color: i === 3 ? '#d34c30' : '#61778f' },
                }))
              : [];
            return box(
              names[k] + ' · 采样间隔与读取耗时',
              lineChart([series(r, k, 'gap'), series(r, k, 'readMs')], r.end, null, group, 265, marks),
              '间隔绘在后一采样点，读取耗时绘在当前采样点。',
            );
          })
          .join('') +
        box(
          '单次采集耗时分布',
          bars(
            ['< 5', '5–10', '10–25', '25–50', '50–100', '100–200', '200–400', '≥ 400'],
            Object.entries(r.data).map(([s, d]) => {
              let hist = Array(8).fill(0);
              for (let [, v] of d.series.readMs || [])
                hist[[5, 10, 25, 50, 100, 200, 400, Infinity].findIndex((x) => v < x)]++;
              return [names[s], hist];
            }),
            '点数',
          ),
          '横轴为读取耗时区间，单位 ms。',
        ),
      字段缺失: () =>
        box(
          '字段缺失明细',
          missing.length
            ? table(['来源', '字段', '原因', '缺失数', '应有数'], missing)
            : empty('无缺失记录或没有字段回执'),
          '未启用、未报告或不适用的字段会单独记录，不直接等同于采集失败。',
        ),
    })
  );
}
const elapsed = (x) => (x?.event && !x.event.open ? (x.event.b - x.event.a) * 1000 : null);
const total = (a, key) => {
  let b = a.map((x) => x[key]).filter(num);
  return b.length ? b.reduce((s, x) => s + x, 0) : null;
};
function agent(r) {
  const a = r.requests,
    t = r.tools,
    c = r.contexts,
    labels = a.map((x) => String(x.request_id ?? x.line));
  let pos = (x) => (x.event ? stepJump(x.event) : '');
  const inspect = (row, file) => (row.event ? stepDialog(r, row.event) : raw(file, row.line));
  let token = [
    ['输入', 'prompt_tokens'],
    ['输出', 'completion_tokens'],
    ['缓存命中', 'cached_tokens'],
    ['推理', 'reasoning_tokens'],
  ];
  return (
    cards(token.map(([name, k]) => [name + ' tokens', fmt(total(a, k), 0)])) +
    '<p class="hint">汇总仅包含已报告的值。缓存、推理可能已包含在输入或输出中。点击请求或工具柱形查看详情。</p>' +
    sections('agent', {
      模型请求: () =>
        box(
          '模型请求',
          table(
            ['轮次 / 请求', '状态', '耗时 ms', '首个增量 ms', '输入', '输出', '缓存', '推理', '总计', '定位'],
            a.map((x) => [
              esc(x.turn_id) + ' / ' + esc(x.request_id),
              x.event ? inspectButton(r, x.event) : ref('model-requests.jsonl', x.line, '请求记录'),
              fmt(elapsed(x)),
              num(x.first_content_ns) ? fmt(x.first_content_ns / 1e6) : '—',
              ...token.map(([, k]) => fmt(x[k], 0)),
              fmt(x.total_tokens, 0),
              pos(x) + ref('model-requests.jsonl', x.line),
            ]),
          ),
          '首个增量从请求开始计时，含文本、思考或工具内容。截停请求不计实测耗时。',
          filterErrors(a),
        ),
      工具调用: () =>
        box(
          '工具调用',
          table(
            ['轮次', '工具', '返回码', '耗时 ms', '输出 B', '执行前 MiB', '执行后 MiB', '内存变化 MiB', '定位'],
            t.map((x) => {
              let u = r.snapshots[x.before_snapshot_id],
                v = r.snapshots[x.after_snapshot_id];
              return [
                esc(x.turn_id),
                esc(x.tool),
                x.event
                  ? inspectButton(r, x.event, x.returncode)
                  : ref('tool-calls.jsonl', x.line, String(x.returncode ?? '详情')),
                fmt(elapsed(x)),
                fmt(x.combined_output_bytes, 0),
                u ? ref('tool-snapshots.jsonl', u.line, fmt(u.memory)) : '—',
                v ? ref('tool-snapshots.jsonl', v.line, fmt(v.memory)) : '—',
                num(v?.memory) && num(u?.memory) ? fmt(v.memory - u.memory) : '—',
                pos(x) + ref('tool-calls.jsonl', x.line),
              ];
            }),
          ),
          '点击返回码查看命令与输出。内存来自工具前后的容器快照。',
          filterErrors(t),
        ),
      用量与耗时: () =>
        '<div class="split">' +
        box(
          '请求耗时',
          bars(labels, [['模型请求', a.map(elapsed)]], 'ms', (i) => inspect(a[i], 'model-requests.jsonl')),
        ) +
        box(
          '上下文大小',
          bars(
            c.map((x) => String(x.request_id ?? x.line)),
            [['上下文', c.map((x) => x.context_bytes / 1024), 'line']],
            'KiB',
            (i) => raw('context-snapshots.jsonl', c[i].line),
          ),
        ) +
        '</div>' +
        box(
          '工具耗时与快照等待',
          bars(
            t.map((x) => '#' + x.line),
            [
              ['工具执行', t.map(elapsed)],
              ['前后快照等待', t.map((x) => (x.before_wait_ns + x.after_wait_ns) / 1e6)],
            ],
            'ms',
            (i) => inspect(t[i], 'tool-calls.jsonl'),
          ),
          '两种耗时单独展示。点击柱形可查看命令与返回码。',
        ) +
        box(
          '各轮 Token 用量',
          bars(
            labels,
            token.map(([n, k]) => [n, a.map((x) => x[k] ?? null)]),
            'tokens',
            (i) => inspect(a[i], 'model-requests.jsonl'),
          ),
        ) +
        box(
          '阶段耗时',
          table(
            ['阶段', '累计时间 s', '相对运行时间'],
            Object.entries(r.trace.phase_union_ns || {})
              .sort((a, b) => b[1] - a[1])
              .map(([k, v]) => [esc(phases[k] || k), fmt(v / 1e9, 3), pct(v / 1e9 / r.wall)]),
          ),
          '阶段可重叠，包含收尾阶段，占比不可相加。',
        ),
    })
  );
}
function timelinePage(r) {
  const e = focus && r.events.find((x) => x.line === focus[2]);
  const events = r.events.filter((x) => !focus || (x.b >= focus[0] && x.a <= focus[1]));
  return (
    (e ? eventDetail(r, e, false) : '') +
    timeline(r) +
    '<div id="eventTable"></div>' +
    box(
      '事件明细',
      table(
        ['事件', '开始 s', '结束 s', '耗时 ms', '状态', '定位'],
        events.map((e) => [
          esc(phases[e.phase] || e.phase),
          fmt(e.a, 3),
          e.open ? '—' : fmt(e.b, 3),
          e.open ? '—' : fmt((e.b - e.a) * 1000),
          inspectButton(r, e),
          stepJump(e) + ref('events.jsonl', e.line),
        ]),
      ),
      '点击状态或整行查看异常详情、关联请求和工具输出。',
      filterErrors(events),
    )
  );
}
async function compareLoad() {
  let selected = Array.from(chosen);
  try {
    for (let e of selected) {
      if (page !== 5 || !records.includes(e)) return;
      if (!e.run) await load(e);
    }
    if (page === 5) render();
  } catch (e) {
    if (page === 5)
      view.innerHTML =
        '<h1>实验对比</h1>' +
        message(
          '无法读取所选归档',
          esc(e.message),
          button('调整选择', pickComparison) + button('重试', compareLoad),
        );
  }
}
function compare() {
  const selected = Array.from(chosen),
    loaded = selected.filter((x) => x.run);
  const picker =
    '<div class="flex pageTitle"><h1>实验对比</h1><span class="muted">已选 ' +
    selected.length +
    ' / 8 条</span><span class="fill"></span>' +
    actionIcon('filter', '选择运行', pickComparison, 'primary') +
    '</div>';
  if (!selected.length) return picker + empty('选择要参与对比的运行，最多八条。');
  if (selected.length !== loaded.length) return picker + empty('正在读取所选运行的资源样本…');
  const keys = new Set();
  for (let x of loaded)
    for (let [s, d] of Object.entries(x.run.data)) for (let k in d.series) keys.add(s + '.' + k);
  if (!keys.has(comparison)) comparison = [...keys][0] || '';
  let [s, k] = comparison.split(/\.(.*)/);
  const lines = loaded.map((x, i) => ({
    name: i + 1 + ' · ' + label(x),
    data: x.run.data[s]?.series[k],
    unit: k ? unit(k) : '',
  }));
  const menu =
    '<select aria-label="指标" id="compareKey">' +
    [...keys]
      .map((v) => {
        let [s, k] = v.split(/\.(.*)/);
        return (
          '<option value="' +
          esc(v) +
          '" ' +
          (v === comparison ? 'selected' : '') +
          '>' +
          esc(names[s] + ' · ' + title(k)) +
          '</option>'
        );
      })
      .join('') +
    '</select>';
  const name = (x, i) => button(i + 1 + ' · ' + (x.run.task || short(x)) + ' / ' + label(x), () => openRun(x));
  const summary = table(
    ['运行', '执行', '独立评分', '耗时 s', 'Harness PSS 峰值 MiB', '容器峰值 MiB', '模型请求', '工具执行'],
    loaded.map((x, i) => {
      const r = x.run;
      return [
        name(x, i),
        badge(r.execution),
        scoreBadge(x.scores),
        fmt(r.wall),
        fmt(r.data.host?.summary.pss?.max),
        fmt(r.data.container?.summary.memory?.max),
        esc(r.trace.model_request_count ?? r.requests.length),
        esc(r.trace.tool_execution_count ?? r.tools.length),
      ];
    }),
  );
  return (
    picker +
    box('核心指标', summary) +
    box(
      '曲线叠加',
      lineChart(lines, Math.max(...loaded.map((x) => x.run.end)), null, '', 390),
      '各运行以自身归档锚点为零点。缺失该指标的运行不绘制。',
      keys.size ? menu : '',
    ) +
    '<details class="box"><summary>核对实验条件与采集质量</summary>' +
    table(
      ['运行', '模型', '采集档位', '容器 mCPU / MiB', '采集', 'Harness 覆盖率', '采集器 CPU s', '最大间隔 ms'],
      loaded.map((x, i) => {
        const r = x.run,
          h = r.data.host;
        return [
          name(x, i),
          esc(r.model || x.meta.model),
          esc(r.profile),
          esc(r.limits?.cpu_millis) + ' / ' + esc(r.limits?.memory_mib),
          badge(r.status),
          pct(h?.coverage),
          fmt(h?.receipt?.collector_cpu_ns / 1e9, 3),
          fmt(h?.maxGap),
        ];
      }),
    ) +
    '</details>'
  );
}
view.onchange = (e) => {
  const el = e.target;
  if (['unit', 'track'].includes(el.id)) {
    panels[el.id] = el.value;
    render();
  }
  if (el.id === 'compareKey') {
    comparison = el.value;
    render();
  }
};
function render() {
  if ($('dialog').open) {
    $('dialog').onclose = () => {
      $('dialog').onclose = null;
      render();
    };
    return;
  }
  for (let c of plots) {
    if (c.group) echarts.disconnect(c.group);
    c.dispose();
  }
  plots = [];
  actions = [];
  mounts = [];
  const r = current?.run;
  navigation();
  // Keep the search field focused while rebuilding tables after input or indexing.
  const searching = document.activeElement === $('#find');
  const caret = $('#find').selectionStart;
  if (page === 7 || page === 6) {
    view.innerHTML = page === 7 ? scorePage() : batchPage();
    $('#searchSlot').append(searchBar);
    if (searching) {
      $('#find').focus({ preventScroll: true });
      $('#find').setSelectionRange(caret, caret);
    }
  } else if (page === 5) view.innerHTML = compare();
  else if (!current) {
    view.innerHTML = welcome();
    $('#importSlot').append(pickerBar);
    $('.target').onclick = (e) => {
      if (!e.target.closest('#importControls')) $('#add').click();
    };
  } else if (!r) {
    const p = current.partial || current.preview;
    view.innerHTML =
      '<h1>' +
      esc(p?.task || current.meta.task || label(current)) +
      '</h1>' +
      empty('正在解析运行归档…') +
      (p ? finding(p) : '');
  } else {
    view.innerHTML = runTitle(r) + [overview, timelinePage, resource, diagnostics, agent][page](r);
  }
  for (const mount of mounts) mount();
}
$('#export').onclick = () => {
  const entries = page === 5 ? [...chosen].filter((x) => x.run) : [current];
  const data =
    page === 7
      ? scoreSearch()
          .filter((g) => scoreMatch(g, scoreFilter))
          .map(scoreSummary)
      : entries.map(({ run: r, scores }) => ({
          scores: scoreSummary(scores).scores,
          run_id: r.id,
          task_id: r.task,
          diagnosis: {
            group: r.diagnosis.group,
            event_line: r.diagnosis.primary?.line,
            turn: r.diagnosis.primary?.turn,
            exit_code: r.diagnosis.code,
          },
          harness: r.name,
          experiment: r.experiment,
          execution: r.execution,
          validation: r.validation,
          collection: r.status,
          ebpf: r.ebpf?.report,
          wall_s: r.wall,
          issues: r.issues,
          notes: r.notes,
          gaps: r.gaps,
          model_requests: r.requests.length,
          tools: r.tools.length,
          metrics: Object.fromEntries(
            Object.entries(r.data).map(([k, d]) => [
              k,
              {
                summary: d.summary,
                coverage: d.coverage,
                max_gap_ms: d.maxGap,
                collector_cpu_ns: d.receipt?.collector_cpu_ns,
              },
            ]),
          ),
        }));
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
  a.download = 'runtime-summary.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
};
window.onresize = () => plots.forEach((c) => c.resize());
/*GUIDE*/
render();
function decodeBytes(value) {
  if (Uint8Array.fromBase64) return Uint8Array.fromBase64(value);
  const text = atob(value),
    bytes = new Uint8Array(text.length);
  for (let i = 0; i < text.length; i++) bytes[i] = text.charCodeAt(i);
  return bytes;
}
function loadEmbedded() {
  const node = $('#archive'),
    embedded = node.textContent.trim();
  node.remove();
  if (embedded.startsWith('['))
    addFiles(
      JSON.parse(embedded).map(([k, v, time]) => [
        k,
        new File([decodeBytes(v)], k.split('/').at(-1), { lastModified: time || 0 }),
      ]),
    );
}
loadEmbedded();
