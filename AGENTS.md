# Agent Runtime Toolkits 实施入口

本项目把现有 Harness、Linux 观测工具和 Benchmark 组织成可复跑的研究工具集。当前用户任务决定实施范围。

1. 先读 [项目入口](README.md) 和 [当前进度](docs/progress.md)，按 [任务卡](docs/implementation-tasks.md) 的依赖领取下一个未验收任务。
2. 开工前查该任务引用的 [实现规格](docs/implementation-spec.md)、[数据契约](docs/data-contract.md) 和 [验收规范](docs/acceptance.md)。研究边界和变量控制见 [需求](docs/requirements.md) 与 [实验方法](docs/experiment-method.md)。
3. 完成本任务的代码、配置、说明和可保留证据，执行对应的验证。更新进度中的状态、实际命令、产物或运行 ID、验证结果与缺口。在授权范围内继续下一个可执行任务。
4. 区分合成校准、真实云端、离线 Replay、WSL2 功能验证和 Linux 真机实测。拿到对应证据后更新为通过。失败的尝试保留记录。
5. 优先使用已验证的上游能力。版本、工具接口或环境能力存疑时，先在目标环境用最小用例验证，再冻结选择。需求和验收语义的变更同步更新对应文档。
