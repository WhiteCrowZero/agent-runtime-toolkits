# Linux eBPF 采集器

外部 Harness 的 standard 和 diagnostic 在任务容器限额核验通过后、工具放行前启动一个本机读取器。周期采样仍按原配置执行，默认 200 ms。basic 和 off 不启动。每次运行只加载一次探针，读取器无需 Python、bpftrace 或运行时编译。

## 构建和启用

目标是带 BTF、cgroup v2、tracefs 和所需 tracepoint 的 Linux 主机。运行器必须能看到 Docker 守护端的 PID 与 cgroup。已在 Ubuntu 24.04、内核 6.8、libbpf 1.3 的 x86-64 虚拟机上验证。编译机需要 make、C 编译器、支持 BPF 的 clang、Linux UAPI 头文件、libbpf-dev 和 xxd。运行机需要兼容的 libbpf.so.1。

在仓库根目录执行以下命令。可用 CLANG=clang-18 指定编译器。编译产物内嵌探针对象，使用目标机内核 BTF 重定位。

```bash
make -C ebpf
export ART_EBPF_HELPER="$PWD/.build/ebpf/art-ebpf"
```

读取器需要加载 BPF、挂载 tracepoint 和访问 tracefs 的权限。请使用有相应权限的本机账户或由管理员部署受控读取器。保持 Harness 和 Docker 任务使用原身份。不要给可被其他人修改的文件授予特权。

普通用户在有 sudo 权限的专用实验机上，也可以显式选择以下方式。先检查代码，将编译产物安装到由 root 管理的目录，只在当前终端验证 sudo。包装脚本仅调用固定的读取器，凭据过期时立即失败。项目自身不调用 sudo，不保存密码。

```bash
sudo install -D -o root -g root -m 0755 .build/ebpf/art-ebpf /usr/local/libexec/art-ebpf
printf '%s\n' '#!/bin/sh' 'exec sudo -n -- /usr/local/libexec/art-ebpf "$@"' > .build/ebpf/run-local
chmod 700 .build/ebpf/run-local
export ART_EBPF_HELPER="$PWD/.build/ebpf/run-local"
sudo -v
.venv/bin/python scripts/measure_overhead.py --harness pi --variants standard200 --pairs 0
```

最后一行是可选的离线检查，需要项目的 Pi 和本地任务镜像。检查录制和回放两份 result.json 中的 coverage.ebpf。未设置变量时查找 PATH 中的 art-ebpf。显式设置空值可关闭，例如 `export ART_EBPF_HELPER=`。变量从启动运行器的终端读取。用完临时 sudo 授权可执行 `sudo -k`。

## 范围和故障

- 查看器入口为「资源监控 → 内核事件 · eBPF」。原始记录和可用性约定见[数据契约](../docs/data-contract.md#ebpf-内核事件)。
- 启动握手上限 2 秒。helper_missing 表示找不到可执行文件，load_failed 常见于内核权限或 BTF 不足，attach_failed 表示未能挂齐全部探针。sudo 缓存过期等其他启动失败可能显示 startup_failed。使用相同账户检查权限和内核事件。运行器不会自动安装软件或尝试提权。
- 线程状态表上限 4096 项，环形缓冲区 256 KiB，每次运行最多输出 32768 条记录。线程退出时写出已完成的调度等待统计，停止时补写存活线程。标准输入关闭后释放探针。内核丢失、未配对的回收、达到输出上限都使回执标为 partial。
- 只记录短进程名，不记录命令参数、文件内容或环境变量。进程名中非可打印 ASCII、引号和反斜杠由问号替代。读取器局限于可信本机实验，只有管理员信任的人员应获得内核观测权限。
