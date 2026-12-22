## Experiment XXX

### 异常表现
描述 Agent 在任务中出现的具体异常行为（如重复搜索、参数校验失败、压缩后忘记约束、误调用无关工具等）。

### Trace 分析
- 对应 Trace 文件：`experiments/results/<exp>/<version>/traces/<run_id>.jsonl`
- 关键步骤时间线（例如：第 3 步已获得目标文件位置，第 6 步仍重复执行全目录搜索）。

### 原因假设
提出可验证的根因假设（例如：工具返回结果在上下文压缩阶段被遗漏）。

### 修改方案
说明针对 Harness 的具体代码或配置改动（例如：在 `StructuredTaskState` 中保留关键文件路径）。

### 对照实验
在相同模型、相同任务集、相同采样参数与预算下，分别运行对照组与实验组版本（每题重复 3 次）。

### 结论
根据实际评测指标（Task Success Rate、Pass^3、Token 消耗、Constraint Retention、Recovery Rate 等）判断假设是否成立。
