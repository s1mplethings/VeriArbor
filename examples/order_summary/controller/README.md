# 控制侧约定

本目录供用户与编程 Codex 设计、修复、观测实验。它不是运行中 Veri Agent 的业务输入。

## 可见性

业务 runtime workspace 中只投影当前 project 材料。未来故事、V2/V3、expected、checker、场景脚本、实施 prompt 与证据汇总均留在控制侧；实际 read scope、挂载与 context manifest 都必须隔离。命名一个目录不能构成权限边界。

首次真实 Worker 请求的文档消费检查应发生在 Root 失败反馈提供 oracle 数字之前。编程 Codex 读过本包不构成对运行 Agent 的授权或上下文投影。

## 三种不同观察

1. 结构化条件身份：不调用 Worker，保持 description、subject 字节与身份不变，连改两次正式结构化条件。此时配置不进入被验收产物快照；由正常验收入口检查旧证据失去当前适用性。
2. 文档独占消费：门槛仅在当前正式故事正文。要求可引用故事 ID、revision/hash，其他实际模型输入不能复制同一规则。查看真实请求、实际产物与后续正式验收。
3. 持续并行：A 执行中通过正常入口加入独立 B。离线可用事件屏障；真实观察不得预写 B 的规划或人为 sleep 后声称自主提速。

使用同一个示例，但不能把三类观察的证据混在一起。

## 输入与 checker

baseline 在业务执行前冻结，存放于运行 Agent 不可写的位置。checker 由控制侧只读执行，不导入产品模块、不写产品文件、不补齐缺失输出、不生成正式 Root 收据。

checker 的 oracle 直接按声明的 CSV 规则计算。expected JSON 独立列出主样例结果供交叉核对。冻结 checker 及适用 revision 的身份后再测候选；不要让候选或模型回答改写 oracle。

actual 文件缺失、无效 JSON、字段/数值不符、输入被改是有效产品失败。baseline 损坏、检查器内部异常、无法进行有效观察是证据不足。权限/IO 故障的归类须结合实际环境，不能拿本脚本的退出码替代 Root 对整个检查调用的有效性判断。

文档示例读取实际交付、被 USAGE 引用的 examples/current-summary.json，不能为通过检查另造一个未交付的“示例”。

## 实际接入

当前 Host 入口为 `F:/CGKN-LeanLoop-V1-20261101/scripts/run_goal_driven.py`。`start / extend / revise / resume / status / report` 均使用 `--config <文件>`。extend/revise 只登记要求变更，有 owner 时由原 owner 应用；REGISTERED 不等于 APPLIED。修订文件必须引用当前配置的准确父身份，不能用旧配置盲目重试。

Host 的 `completion.executions` 冻结调用 ID、适用要求、输入、输出名称、argv 占位符与预期退出码。Agent 通过 `local.command@1` 提案声明 invocation_id、entrypoint 和有界 read_paths；Root 读取经 authority 验证的正式依赖执行记录。使用说明里的任意 shell 文本不会自动执行。

当前调用 ID 由正常 `project_context.handoff.declared_invocations` 提供。完整示例要求原始合法输入、受控合法边界输入和空 CSV 拒绝调用都作为 Root 依赖；少一次为证据不足，实际静默接受非法输入为失败。operator 可在冻结配置中提供有界 `input_content`（最多 64 KiB UTF-8），仅替换调用临时副本；原输入保持不变。编译后的公开契约仅保留该控制输入的 hash，不把原文加入初始业务材料或故事上下文。此机制只提供控制输入，不生成业务答案。

离线复现（PowerShell，在 Host 根目录）：

```powershell
$env:PYTHONPATH='D:/VeriArbor/src;F:/CGKN-LeanLoop-V1-20261101'
D:/anaconda/python.exe -m pytest tests/application/test_refactor_continuous.py -q --basetemp=D:/VeriArbor/reports/order-reproduction-new
```

basetemp 必须使用尚不存在的目录，以保存旧证据。这个测试仅替换 Provider 响应，使用正常 CLI、Session、Admission、DAG、真实本地进程和独立 checker。生成代码与决策是明确的离线 fixture，不证明真实 Provider 自主能力。

`prepare.py --destination <新目录>` 生成待配置文件，不发起调用；授权、模型与计费上限仍需适用的真实配置。产品入口由本次交付声明，示例的 Python 调用契约见 project/INTERFACE.md。

selftest_checker.py 仅校准 checker 草案，不触发 Provider、不生成业务程序、不证明任何框架能力。所有真实运行状态初始为 NOT_RUN。

所有同接口调用由 Host 对实际程序、声明的代码/行为配置、调用模板及完整用例契约计算候选身份。`interface_id` 区分明确承诺的接口，`contract_version` 标识冻结用例契约；缺省接口保守归为同组。未声明的动态文件读取不在本机制的覆盖声明内。文档中的命令仍对应该接口的同一交付入口。
