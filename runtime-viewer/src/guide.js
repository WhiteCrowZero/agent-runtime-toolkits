const tips = {
  'Harness 进程树':
    '从启动进程开始追踪其后代，包括 uv、Python、Docker CLI 等。Runner、外部采集器、Docker 服务和任务容器通常在树外。工具回放时这里跟踪回放工作进程。',
  宿主机: '整台 Linux 机器或虚拟机，包括 Harness、容器、采集器及其他程序。它与另外两个范围重叠，不能把三者相加。',
  任务容器: '按任务容器 cgroup 统计，包括容器内运行的命令和工具。容器外的 Docker CLI 计入 Harness 进程树。',
  运行时间: '归档中的 run_wall_ns，换算为秒。新版通常到监督结束为止，时间轴还包括终态读取和清理。',
  PSS: '共享内存按共享进程数分摊。看 Harness 占了多少物理内存，优先看 PSS。每个点先汇总进程，再计算峰值。',
  RSS: '常驻物理内存。多个进程共用的页会被重复统计，进程树 RSS 可能偏大。',
  USS: '进程独占的物理内存，反映私有内存占用。',
  Swap: '已换出到交换空间的内存。结合内存压力和缺页情况判断。',
  'CPU 使用率': 'Harness 和容器按单核计，150% 约为占用 1.5 个核。宿主机按全部逻辑核计，100% 代表整机满载。',
  内存使用: '宿主机为总内存减可用内存。容器使用 memory.current，含计入 cgroup 的缓存，口径不同于进程 PSS。',
  容器采样峰值: '测量窗口内 memory.current 的最大采样值。两次采样间的短峰可能更高。',
  P95: '把有效采样值升序排列，取第 95 百分位。配合峰值查看尖峰与常见高负载的差距。',
  峰值: '所有有效采样点的最大值。点击右侧时间可查看对应原始行。',
  平均: '按有效采样点做算术平均，不按持续时间加权。',
  有效点: '当前字段有可用数值的采样点数。速率至少需要两个采样点。',
  覆盖率: '测量窗口内实测点数除以预期点数，最多 100%。低于 95% 会告警。覆盖率达标仍可能有局部超限。',
  '实测 / 预期': '各来源的测量窗口不同。容器往往启动较晚，所以预期点数可能较少。',
  '首 / 尾空窗 ms': '窗口开始到首个点、最后一个点到窗口结束的时长。任一超过三个周期都可能触发部分采集。',
  '最大间隔 ms': '相邻采样开始时间的最大差值。超过 3 倍请求周期就会告警，等于阈值仍达标。',
  '周期 ms': '采集器期望的采样间隔。200 ms 表示每秒约 5 个点。',
  '采集 CPU s': '采集器实际占用处理器的累计秒数，不是 Harness 的 CPU 时间，也不能直接当作任务变慢的秒数。',
  '累计读取 s': '每次读取的墙钟耗时之和，可能包含调度等待，不同采集器可同时运行。',
  模型请求: '实际请求尝试次数，含重试。同一个 Agent 轮次可以发出多次请求。',
  工具执行: '实际执行的工具调用数。一次工具调用可能包含多条命令。',
  '输入 tokens': '模型请求携带的上下文用量。多轮重复发送的内容会重复计算。',
  '输出 tokens': '模型生成的用量，以服务返回的统计为准。',
  '缓存命中 tokens': '输入中命中服务缓存的部分，不能再叠加到输入总数。',
  '推理 tokens': '服务上报的推理用量，未报告时显示横线。',
  返回码: '通常 0 表示命令正常退出。是否满足任务要求还取决于最终验证。',
  'CPU 节流累计': '容器因 CPU 配额限制而被节流的累计次数。持续上升时可结合 CPU 曲线和配额判断。',
  'OOM Kill 累计': 'cgroup 记录的内存不足杀进程次数。结合终态和任务退出原因判断。',
  缺页: '每秒新增主缺页和次缺页合计，缺页不一定发生磁盘读取。',
  上下文切换: '进程自愿和非自愿切换次数的每秒增量估算，进程进出可能影响结果。',
  PSI: '过去 10 秒内至少一个任务因对应资源不足而等待的时间比例。值越高，资源争用越明显。',
  'CPU 增量 s': '同一进程最后与首次观测的 CPU 时间差，只有一个采样点时无法估算。',
  观测区间: '首次和最后一次被采样的相对时间，不等于精确的进程生存时间。',
};
function explain(text) {
  let k = Object.hasOwn(tips, text)
    ? text
    : ['PSS', 'RSS', 'CPU 使用率', 'PSI', 'P95', '采集 CPU s'].find((x) => text.includes(x));
  if (!k || !tips[k]) return esc(text);
  return (
    '<span class="helpword" tabindex="0" data-tip="' +
    esc(tips[k]) +
    '" aria-label="' +
    esc(text + '。' + tips[k]) +
    '">' +
    esc(text) +
    '<i>?</i></span>'
  );
}
const bubble = document.createElement('div');
bubble.className = 'bubble';
bubble.hidden = true;
document.body.append(bubble);
function showTip(e) {
  const el = e.target.closest?.('[data-tip]');
  bubble.hidden = !el;
  if (!el) return;
  bubble.textContent = el.dataset.tip;
  const b = el.getBoundingClientRect();
  bubble.style.left = Math.max(8, Math.min(innerWidth - bubble.offsetWidth - 10, b.left)) + 'px';
  bubble.style.top =
    (b.bottom + bubble.offsetHeight + 15 > innerHeight
      ? Math.max(6, b.top - bubble.offsetHeight - 8)
      : b.bottom + 8) + 'px';
}
for (let kind of ['mouseover', 'focusin', 'click']) document.addEventListener(kind, showTip);
for (let kind of ['scroll', 'focusout', 'mouseleave', 'keydown'])
  document.addEventListener(kind, () => (bubble.hidden = true), true);
function guide(r) {
  const rows = [
    [
      '分别检查执行、验证和采集',
      '执行完成、任务验证通过和数据采集完整是三个独立结果。' +
        (r.gaps.length ? '从采集诊断定位超限时正在运行的阶段。' : '点击资源监控查看各范围的曲线。'),
    ],
    [
      '沿同一时刻向下看',
      '上方色条是执行阶段，下方曲线展示同时发生的资源变化。拖动底部滑块放大，双击恢复。红色竖线标出异常间隔起点。',
    ],
    [
      '先选择观测范围',
      '研究 Agent 框架开销选 Harness 进程树，研究工具命令选任务容器，排查整机压力选宿主机。点峰值右侧行号可追溯原始样本。有 eBPF 回执时，可在内核事件中查看进程、OOM、回收和调度等待。',
    ],
    [
      '先检查覆盖率和最大间隔',
      '缺少采样或局部超限都可能导致 partial。读取耗时反映单点采集用了多久，采样间隔反映相邻两点相隔多久。',
    ],
    [
      '按轮次追踪请求与工具',
      '先看哪次模型请求或工具执行耗时最长，再从表格定位到时间轴。横线表示没有可用记录，不能当成零。',
    ],
    [
      '尽量控制比较条件',
      '选择相同任务、模型、采集档位与资源预算的运行。先比较 PSS 峰值和采集 CPU 时间，再用曲线定位差异。',
    ],
  ][page];
  return '<section class="guide"><h3>' + rows[0] + '</h3><p>' + rows[1] + '</p></section>';
}
function scopeStats(r, s) {
  const d = r.data[s],
    a = d.summary,
    host = s === 'host';
  const summary = cards([
    ['平均 CPU 使用率', fmt(a.cpu?.avg), '%'],
    ['P95 CPU 使用率', fmt(a.cpu?.p95), '%'],
    [host ? 'Harness 峰值 PSS' : '内存采样峰值', fmt(a[host ? 'pss' : 'memory']?.max), 'MiB'],
    ['最大间隔 ms', fmt(d.maxGap)],
    ['覆盖率', pct(d.coverage)],
  ]);
  return (
    summary +
    (s === 'container'
      ? '<details class="box"><summary>内核计数与峰值</summary>' +
        cards([
          ['内核记录内存峰值', fmt(d.receipt?.kernel_memory_peak_bytes / 1048576), 'MiB'],
          ['容器采样峰值', fmt(a.memory?.max), 'MiB'],
          ['CPU 节流累计', fmt(a.throttle?.max, 0), '次'],
          ['OOM Kill 累计', fmt(a.oom?.max, 0), '次'],
        ]) +
        '</details>'
      : '')
  );
}
function processList(d) {
  return (
    '<details class="box"><summary>Harness 进程明细 · ' +
    d.processes.length +
    ' 个进程</summary>' +
    table(
      ['进程名', 'PID', '观测区间', '样本数', 'CPU 增量 s', 'RSS 峰值 MiB', 'PSS 峰值 MiB', '峰值记录'],
      [...d.processes]
        .sort((x, y) => (y.pss || 0) - (x.pss || 0))
        .map((x) => [
          esc(x.name),
          esc(x.pid),
          fmt(x.first) + ' ~ ' + fmt(x.last) + ' s',
          x.count,
          x.count > 1 ? fmt(x.cpu, 3) : '—',
          fmt(x.rss),
          fmt(x.pss),
          x.line ? jump(x.peak) + ref(d.file, x.line) : '—',
        ]),
    ) +
    '<p class="hint">按 PSS 峰值排列。各进程的峰值可能发生在不同时刻，不能直接相加。</p></details>'
  );
}
