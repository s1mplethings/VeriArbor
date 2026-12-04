## 使用 VeriArbor

VeriArbor Core 位于 `<CORE>`，Host 位于 `<HOST>`，本项目的正式配置为 `<CONFIG>`。开始或恢复正式工作时，读取 `<CORE>/.agents/skills/veriarbor-usage/SKILL.md`。按需查阅 `<CORE>/docs/VERIARBOR_USAGE_ZH.md`。

在配置好的 Python 环境中运行 `python <HOST>/scripts/run_goal_driven.py status --agent-context --config <CONFIG>`。尚无 Run 时，按手册准备项目方确认的配置与独立 Checker，先用 `preflight --local` 和 `start --local`。已有业务目录可用批准配置中的 `inputs_and_workspace.workspace_mode` 设置 `existing`。已有 Run 直接通过原配置定位，依据当前要求、能力、回执、失败与额度选择工作。普通业务工作使用现有 Runtime。

正式本地变更使用 `resume --config <CONFIG> --proposal <PACKET> --source "<实际来源>"`，其中 `PACKET` 包含刚读取的 `proposal_base` 和提案。通过原配置继续已有 Run。若存在未确认的执行效果或资源问题，保留原证据和账本，走既有授权或对账入口。以当前独立 Checker 回执和要求验收状态判断交付。
