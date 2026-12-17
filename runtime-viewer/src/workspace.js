// The directory picker and search input move with the active view to keep their state.
const icons = {
  folder: 'M2.5 6a2 2 0 0 1 2-2H9l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z M3 10h18',
  help: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4.8 2.4Q12 12.5 12 14m0 3h.01',
  clear: 'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
  download: 'M12 3v12m5-5-5 5-5-5M4 15v5h16v-5',
  filter: 'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0m6 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  clock: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2',
  files: 'M5 3h10l4 4v14H5zM14 3v5h5M9 12h6m-6 4h6',
  arrow: 'M9 6l6 6-6 6',
  check: 'M4 12l5 5L20 6',
  warning: 'M12 8v5m0 3v.1M12 3 2 21h20z',
  layers: 'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  terminal: 'M3 5h18v14H3zM7 9l3 3-3 3m6 0h4',
};
function icon(name, size = 17) {
  return (
    '<svg aria-hidden="true" width="' +
    size +
    '" height="' +
    size +
    '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' +
    (icons[name] || paths[name]) +
    '"/></svg>'
  );
}
function actionIcon(name, text, fn, style = '') {
  return button(text, fn, style).replace('>', '>' + icon(name));
}
const pickerBar = $('#importControls'),
  searchBar = $('#search');
for (const [id, key] of Object.entries({ help: 'help', clear: 'clear', search: 'search', export: 'download' }))
  $('#' + id).insertAdjacentHTML('afterbegin', icon(key));

function welcome() {
  return `<div class="welcome">
  <div class="intro"><h1>实验工作区</h1><p>导入本地归档，查看运行结果、资源消耗与独立评分。</p></div>
  <section class="target">
    <svg class="illustration" aria-hidden="true" viewBox="0 0 420 168" fill="none">
     <defs>
      <linearGradient id="paper" x2=".3" y2="1"><stop stop-color="#fff"/><stop offset="1" stop-color="#edeaff"/></linearGradient>
      <linearGradient id="front" x2=".25" y2="1"><stop stop-color="#a59bff"/><stop offset="1" stop-color="#6051e7"/></linearGradient>
      <linearGradient id="trace"><stop stop-color="#cbc4ff" stop-opacity="0"/><stop offset=".3" stop-color="#aaa0fc"/><stop offset=".7" stop-color="#aaa0fc"/><stop offset="1" stop-color="#cbc4ff" stop-opacity="0"/></linearGradient>
      <radialGradient id="shadow"><stop stop-color="#6755ed" stop-opacity=".21"/><stop offset="1" stop-color="#6755ed" stop-opacity="0"/></radialGradient>
     </defs>
     <ellipse cx="210" cy="143" rx="114" ry="17" fill="url(#shadow)"/>
     <path stroke="url(#trace)" stroke-width="2" stroke-linejoin="round" d="M0 93h58l7-12 10 24 14-44 12 32h20l8-13 9 13h153l9-22 12 42 16-64 13 44h79"/>
     <g fill="white" stroke="#a99dfa" stroke-width="2"><circle cx="89" cy="61" r="3.5"/><circle cx="328" cy="49" r="3.5"/></g>
     <path d="M139 57q-1-9 9-9h39l12 12h69q10 0 10 10l-6 66H147Z" fill="#5142cc"/>
     <rect x="164" y="24" width="97" height="94" rx="7" fill="#ddd9ff" stroke="#c0baff" transform="rotate(8 212 71)"/>
     <rect x="159" y="25" width="98" height="95" rx="7" fill="url(#paper)" stroke="#bcb5ff" transform="rotate(-7 208 72)"/>
     <path d="M173 46l36-4m-35 13 61-7m-60 16 45-5" stroke="#c7c1ff" stroke-width="4" stroke-linecap="round"/>
     <path d="M142 81q-2-10 8-10h124q10 0 8 10l-9 54q-1 8-10 8H160q-9 0-10-8Z" fill="url(#front)" stroke="#796af0"/>
     <path d="M194 108h9l5-11 7 21 5-10h9" stroke="white" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>
     <path d="M120 33h10m-5-5v10m160-12h14m-7-7v14m16 95h9m-4-5v10" stroke="#aca2ff" stroke-width="2" stroke-linecap="round"/>
    </svg>
    <h2>拖入运行或评分目录</h2>
    <p>支持多个目录，也可以选择它们的共同父目录</p>
    <div id="importSlot"></div>
  </section>
  <div class="examples">${[
    ['terminal', '运行归档', 'runs', '查看执行状态、时间轴和资源曲线', '可选单次运行、整个实验或 runs 目录。'],
    [7, '独立评分', 'scores', '核对通过率、测试明细和重评记录', '可选单份评分或 scores 目录，之后再追加运行。'],
    [
      'layers',
      '合并查看',
      'runs + scores',
      '按实验 ID 与运行 ID 自动关联',
      '选择两者的共同父目录，或将两个目录一起拖入页面。',
    ],
  ]
    .map(
      ([key, name, path, desc, tip]) =>
        `<details><summary>${icon(key, 20)}${name}${icon('arrow', 15)}</summary><p><code>${path}</code> · ${tip}</p><div>${desc}</div></details>`,
    )
    .join('')}</div>
  <p class="privacy">数据仅在此页面处理，关闭页面后自动清空。</p>
 </div>`;
}

function navigation() {
  const single = current && page < 5,
    home = !scoreGroups.size;
  document.body.classList.toggle('single', !!single);
  document.body.classList.toggle('home', home);
  $('aside').hidden = !single;
  $('#clear').hidden = home;
  $('#export').hidden =
    home ||
    page === 6 ||
    (page === 5 ? !chosen.size || [...chosen].some((x) => !x.run) : page !== 7 && !current?.run);
  $('#add').innerHTML = icon('folder') + (home ? '选择本地目录' : '添加目录');
  $('#nav').innerHTML = home
    ? ''
    : [6, 7, 5].map((i) => navButton(i, page === i || (i === 6 && single), !records.length && i !== 7)).join('');
  if (!home && pickerBar.parentElement !== $('header')) $('header').insertBefore(pickerBar, $('#clear'));
  const find = $('#find'),
    scoring = page === 7;
  if (scoring !== find.classList.contains('scoring')) {
    if (scoring) runQuery = find.value;
    find.classList.toggle('scoring', scoring);
    find.value = scoring ? scoreQuery : runQuery;
    find.placeholder = scoring ? '搜索任务、运行或评分 ID' : '搜索任务、运行或错误';
    find.setAttribute('aria-label', find.placeholder);
  }
  if (page < 6) {
    if (searchBar.parentElement !== $('aside')) $('aside').insertBefore(searchBar, $('#list'));
    if (single) {
      $('#back').textContent = '返回' + pages[returnPage];
      list();
    }
  }
}
function navButton(i, active, disabled = false) {
  return (
    '<button data-page="' +
    i +
    '" ' +
    (active ? 'aria-current="page" class="active" ' : '') +
    (disabled ? 'disabled' : '') +
    '>' +
    icon(i) +
    pages[i] +
    '</button>'
  );
}
function runTitle(r) {
  return (
    '<div class="flex pageTitle"><h1>' +
    esc(r.task || current.meta.task || short(current)) +
    '</h1>' +
    badge(r.execution) +
    '<span class="fill"></span>' +
    actionIcon('files', '运行信息与文件', () => runInfo(r)) +
    '</div>' +
    '<div class="runMeta">' +
    [
      filterLabel('harness', r.name || label(current)),
      r.model || current.meta.model,
      current.meta.workload,
      r.experiment,
      runStamp(current),
    ]
      .filter(Boolean)
      .map(esc)
      .join('<i></i>') +
    '</div>' +
    '<nav class="sections">' +
    [0, 1, 2, 4, 3].map((i) => navButton(i, page === i)).join('') +
    '</nav>'
  );
}
function runInfo(r) {
  const d = r.diagnosis;
  const fields = [
    ['运行 ID', r.id || current.path],
    ['执行状态', tags[r.execution] || r.execution],
    ['目录', current.path],
    ['实例', current.instance],
    ['实验', r.experiment],
    ['批次', r.batch],
    ['模型', r.model || current.meta.model],
    ['采集档位', r.profile],
    ['归档布局', r.layout],
    ['任务时限 (s)', d.deadline],
    ['步数上限', d.limit],
    ['容器 CPU (mCPU)', r.limits?.cpu_millis],
    ['容器内存 (MiB)', r.limits?.memory_mib],
    ['宿主机逻辑核', r.cpus],
    ['退出原因', d.exit],
    ['退出码', d.code],
    ['归档内得分', current.meta.reward],
  ];
  const files = Object.entries(current.files).sort(([a], [b]) => a.localeCompare(b));
  dialog(
    '运行信息与文件',
    '<div class="flex">' +
      runHeader(r) +
      '<span class="fill"></span>' +
      button('复制运行 ID', () => copyText(r.id || current.path)) +
      '</div>' +
      factList(fields) +
      '<h3>已识别文件 · ' +
      files.length +
      '</h3>' +
      files
        .map(
          ([k, f]) =>
            '<div class="flex row"><code>' +
            esc(k) +
            '</code><span class="fill"></span>' +
            fmt(f.size / 1024, 1) +
            ' KiB ' +
            ref(k, k.endsWith('jsonl') ? 1 : null, k.endsWith('jsonl') ? '首行' : '查看') +
            '</div>',
        )
        .join(''),
  );
}
function switchPage(i) {
  const restore = page < 5 && i === returnPage;
  if (i === 6) indexRuns(records);
  go(i);
  if (restore) window.scrollTo(0, returnY);
  if (i === 5) compareLoad();
}
$('#back').onclick = () => switchPage(returnPage);
document.addEventListener('click', (e) => {
  const dest = e.target.closest('[data-page]');
  if (dest) switchPage(+dest.dataset.page);
});
document.addEventListener('keydown', (e) => {
  if ($('dialog').open || e.ctrlKey || e.metaKey || e.altKey || e.target.matches('input,select,textarea')) return;
  if (e.key === '/' && searchBar.offsetWidth) {
    e.preventDefault();
    $('#find').focus();
  }
  if (e.key === 'Escape' && current && page < 5) switchPage(returnPage);
});
function sections(key, items) {
  const names = Object.keys(items);
  if (!names.includes(panels[key])) panels[key] = names[0];
  return (
    '<div class="tabs">' +
    names
      .map((name) =>
        button(
          name,
          () => {
            panels[key] = name;
            render();
          },
          panels[key] === name ? 'active' : '',
        ),
      )
      .join('') +
    '</div>' +
    items[panels[key]]()
  );
}
const panels = {};
function breakdown(data) {
  return (
    '<div class="breakdown">' +
    data
      .map(
        ([label, value, width, color]) =>
          '<div><span>' +
          esc(label) +
          '</span><b>' +
          esc(value) +
          '</b><div class="track"><i style="width:' +
          Math.min(100, Math.max(0, width)) +
          '%;background:' +
          color +
          '"></i></div></div>',
      )
      .join('') +
    '</div>'
  );
}
function overview(r) {
  const d = r.diagnosis,
    counts = r.trace;
  const lines = [series(r, 'host', 'pss', colors[0]), series(r, 'container', 'memory', colors[1])];
  const spans = Object.entries(counts.phase_union_ns || {})
    .filter(([key, v]) => key !== 'harness' && num(v) && v > 0)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 4);
  const phasesView = spans.length
    ? breakdown(
        spans.map(([key, v], i) => [
          phases[key] || key,
          fmt(v / 1e9) + ' s',
          (100 * v) / (r.wall * 1e9 || spans[0][1]),
          colors[i],
        ]),
      )
    : '';
  const notice = r.gaps.length + r.notes.length + r.issues.length;
  const findings = d.level === 'ok' ? '' : finding(r);
  return (
    '<div class="flex verdict">' +
    runHeader(r) +
    '<span class="fill"></span>' +
    (notice ? button('采集提示 ' + notice + ' ›', () => go(3), 'inspect issue') : '') +
    '</div>' +
    findings +
    cards([
      ['运行时间', fmt(r.wall), 's'],
      ['Harness 峰值 PSS', fmt(r.data.host?.summary.pss?.max), 'MiB'],
      ['容器采样峰值', fmt(r.data.container?.summary.memory?.max), 'MiB'],
      ['模型请求', counts.model_request_count ?? r.requests.length, '次'],
      ['工具执行', counts.tool_execution_count ?? r.tools.length, '次'],
    ]) +
    '<div class="overviewPlots">' +
    box(
      '内存趋势',
      lineChart(lines, r.end, null, '', 233),
      '',
      button('资源监控 →', () => go(2)),
    ) +
    box(
      '阶段耗时',
      phasesView || empty('归档无阶段统计'),
      spans.length ? '按阶段区间并集排序，各阶段可能重叠。' : '',
      button('时间轴 →', () => go(1)),
    ) +
    '</div>' +
    trail(r) +
    (d.level === 'ok' ? finding(r) : '')
  );
}

// Edit a draft, so closing the selector preserves the current comparison.
function pickComparison() {
  const draft = new Set(chosen);
  const apply = () => {
    chosen = draft;
    $('dialog').close();
    render();
    if (chosen.size) compareLoad();
  };
  dialog(
    '选择对比运行',
    '<div class="flex"><input id="compareSearch" type="search" placeholder="搜索任务、模型、Harness 或运行 ID" aria-label="搜索对比运行"><span class="fill"></span>' +
      button('清除选择', () => {
        draft.clear();
        update();
      }) +
      '<b id="compareCount"></b>' +
      button('应用选择', apply, 'primary') +
      '</div><div class="compareList scroll"></div>',
  );
  const input = $('#compareSearch'),
    list = $('.compareList');
  const count = () => ($('#compareCount').textContent = draft.size + ' / 8');
  function update() {
    const query = input.value.trim().toLowerCase();
    list.innerHTML =
      orderedRecords(records)
        .filter((x) =>
          [x.path, x.instance, x.meta.model, x.meta.task, x.meta.harness, x.meta.id]
            .join(' ')
            .toLowerCase()
            .includes(query),
        )
        .map(
          (x) =>
            '<label class="row"><input type="checkbox" data-check="' +
            x.key +
            '" ' +
            (draft.has(x) ? 'checked' : '') +
            '><b>' +
            esc(x.meta.task || short(x)) +
            '</b><small title="' +
            esc(x.path) +
            '">' +
            esc([label(x), x.meta.model, runStamp(x), short(x)].filter(Boolean).join(' · ')) +
            '</small></label>',
        )
        .join('') || empty('无匹配记录');
    count();
  }
  list.onchange = (e) => {
    const el = e.target,
      x = records[el.dataset.check];
    if (el.checked && draft.size === 8) {
      el.checked = false;
      $('#compareCount').textContent = '最多选择 8 次运行';
      return;
    }
    el.checked ? draft.add(x) : draft.delete(x);
    count();
  };
  input.oninput = update;
  update();
  input.focus();
}
