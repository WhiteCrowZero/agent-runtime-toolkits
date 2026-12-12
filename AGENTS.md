# Agent Runtime Toolkits 工作约定

本项目的当前工作范围由用户当次任务决定，不再按旧版任务卡、里程碑或固定实施顺序自动领取任务。

1. 开工前阅读 [README](README.md)、[当前进度与历史记录](docs/progress.md)，并按任务需要查阅 [实现说明](docs/implementation-spec.md)、[数据契约](docs/data-contract.md)、[实验方法](docs/experiment-method.md) 和 [Harness 接入指南](docs/harness-integration.md)。
2. 按用户当前要求修改代码、配置、测试和文档。不要自行扩展为旧路线中的后续任务。
3. 只有用户要求或当前任务确有验证需要时才运行任务、测试或构建；说明实际执行的命令和结果。
4. 更新文档时区分当前支持的行为与历史运行记录。历史记录可保留作证据，但不代表相关命令或功能仍然存在。
5. 保留用户已有改动；若接口、数据格式或实验范围变化，同步更新直接相关的文档。
