# 库存记录与两个生产消费者

库存维护者需要长期保留规范化的库位数量，供可读清单和总量统计使用。标准化结果是生产者的正式输出。两个消费者依赖同一输出 Port，并以各自的程序真正使用其值。独立 Checker 从原始 CSV 自行计算预期，核对发布结果。

## 运行

安装 Core、Host 的当前工作环境。指定尚不存在的输出目录。运行器使用正式公开 CLI ，只执行本地调用。

```powershell
$env:PYTHONPATH = 'D:/VeriArbor/src'
python -X utf8 D:/VeriArbor/examples/stock_ports/run_example.py --host F:/CGKN-LeanLoop-V1-20261101 --output "$env:TEMP/va-stock-example"
```

运行器 [run_example.py](run_example.py) 会写入批准配置、完整 packet、组件包、每次 CLI 响应、真实业务产物和原 Run。示例控制器作为本地项目方，直接声明批准范围和单独的 [Checker](checker.py)。换用你的项目时由实际有权的一方确认相应内容。

## 只看需要的步骤

| 问题 | 实际生成的文件及代码 |
| --- | --- |
| 怎样从空能力树启动和提出近目标 | `01-preflight.json`、`03-empty.json` 和 `04-plan-packet.json`。计划提案保留根目标，增加要独立观察的稳定库存记录。 |
| 怎样创建生产者及其输入输出 Port | [标准化程序](normalize.py)、运行器的 `package()`、`package-producer.json` 和 `06-produce-and-consume-packet.json`。组件用 JSON stdin/stdout，输入 Port 声明 Draft 2020-12，import 只登记候选。 |
| 怎样把正式值交给下游 | [清单程序](report.py) 的 `stock` 输入与生产者 `stock` 一致。提案用 `depends_on` 和 `bindings.stock` 将其连上，输出存为 `lines.json`。 |
| 怎样加第二个消费者且保留生产结果 | `08-extend.json`、`09-extended.json`、`11-add-consumer-packet.json` 和 `11-add-consumer.json`。新增 [总量程序](total.py)，Checker 对应扩展目标。看 `actual_executions`、`reused_nodes` 与两轮的 `normalize.receipt_id`。 |
| 怎样确认不兼容数据无法连入 | `10-incompatible-port-packet.json` 与对应响应故意将对象接到语义不同的数组 Port。按实际拒绝结果修正，原生产回执保持。 |
| 怎样更新合法业务输入以及恢复 | `13-revise.json`、`14-revised.json` 和 `15-current-production-packet.json`。授权登记库存源身份后再发布新数据，更新真正变化的生产输入并重试。最后 `16-resumed.json` 在同一 Run 核对新的回执和当前验收。 |

## 结构生命周期

使用新输出目录运行同一示例的 `--lifecycle` 分支。

```powershell
python -X utf8 D:/VeriArbor/examples/stock_ports/run_example.py --host F:/CGKN-LeanLoop-V1-20261101 --output "$env:TEMP/va-stock-lifecycle" --lifecycle
```

项目方预先批准 [兼容测试](compatibility_check.py) 及其观察对象。它运行两个实现，检查边界样本和已发布结果。依次查看 `10a-produce-candidates`、`10b-verify-compatibility`、`10c-rebind-consumer`、`10d-retire-optional` 和 `10e-restore-by-addition` 的 packet、响应及对应 status。清单消费者显式重绑并重新接受独立检查。备用总量叶退役后保留历史，再次添加后获得新的执行回执。默认运行覆盖授权输入换版。边界及非兼容迁移方法见[使用手册](../../docs/VERIARBOR_USAGE_ZH.md#替换版本与分支边界)。

中间提案可已提交并执行，同时因 R3 仍待独立验收返回退出码 3。查看响应中的 `actual_executions` 与最新 `proposal_base`，确认树版本、当前资格和归档。运行器在 R3 的独立验收完成后以 0 退出。
