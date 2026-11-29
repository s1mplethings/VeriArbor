# Persona Memory Engine — 使用说明（VeriArbor 正式入口）

本文件说明如何用 VeriArbor 启动、查看和继续这个项目。业务交付物（`memory_engine.py`、
`README.md`、`example.py`）由业务 Agent 生成，本文件只记录正式命令。

## 工作区

- Core：`D:/VeriArbor`
- Host：`F:/CGKN-LeanLoop-V1-20261101`
- Gateway：`D:/cgkn-provider-api-lab`
- 本项目：`D:/VeriArbor/examples/persona_memory/`，原 Run `persona-memory/continuous-one`
- 正式产物工作区：`.../runs/experiment-001/product/`
- 正式 RunStore：`.../runs/experiment-001/run/store/persona-memory/continuous-one/`

## 启动一个新项目

```powershell
$env:PYTHONPATH="D:/VeriArbor/src;F:/CGKN-LeanLoop-V1-20261101"
D:/anaconda/python.exe -X utf8 examples/persona_memory/prepare.py --destination <新目录> [--authorization <授权.json>]
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py preflight --config <新目录>/config.json
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py start --config <新目录>/config.json
```

真实派发前需先启动本地 Gateway（见 `orchestrate_resume.py`：加载 `deepseek` Provider +
keyring 凭据，导出 `CGKN_PROVIDER_GATEWAY_BASE_URL/TOKEN/API_METHOD` 环境变量）。

## 查看状态 / 验收

```powershell
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py status --config config.json
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py report --config config.json --output report.json
```

`status` 输出当前 `current_acceptance`（8 项 obligation 的 verdict）与节点状态；`report`
把完整状态写入 JSON。

## 继续原项目（恢复）

```powershell
# 1. 若 Host/Core 源码身份有变化，先登记（离线）
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py revise-sources --config config.json --revision <source-revision-proof.json>
# 2. 登记新阶段授权（离线，需用户批准的额度）
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py authorize-budget --config config.json --authority-reference <stage-authorization.json>
# 3. 真实续行（付费，业务 Agent 完成剩余产物）
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py resume --config config.json
# 4. 独立验收（离线，运行 checker.py 对已提交产物）
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py observe --config config.json --observation-checker checker.py --authority-reference <引用>
```

## 正式产物与候选在哪里

- 候选（未提交）：`.../continuous-one/candidates/work-49accd5a23fdbd527267/attempt-0008/memory_engine.py`
  （sha256 `270a9e48…`，已由冻结 checker 实测 8/8）。
- 正式产物（提交后）：`.../runs/experiment-001/product/`（`memory_engine.py`、`README.md`、`example.py`）。

## 复用已保存的能力

```powershell
# 导出已验收能力（可移植包）
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py export-component --config config.json --package <manifest.json> --output <out.json>
# 导入到其他项目
D:/anaconda/python.exe -X utf8 scripts/run_goal_driven.py import-component --config config.json --package <manifest.json>
```

未验收候选仍保持候选身份，不得自动升级为可信能力；复用须经原候选/事务机制。

## 快速验收一个候选（离线，不碰原 Run）

```powershell
D:/anaconda/python.exe -c "import checker; print(checker.check('<含 memory_engine.py 的临时目录>', 1))"
```

以上命令均来自实际 CLI（`run_goal_driven.py --help` 与 `main()` 的参数表），未编造参数。
