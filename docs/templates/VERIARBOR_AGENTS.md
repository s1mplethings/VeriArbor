## 使用 VeriArbor

项目配置为 `<CONFIG>`。你判断影响、研发方向、测试需求及是否达到交付条件，使用现有 Runtime 工作。已掌握所需信息时直接继续。资源消耗是取得成果的成本。Agent 可按真实进展和观测选择工作方法，将有证据的经验留在项目中；用户目标、质量和预算授权继续生效。

用普通 `status` 定位，已知目标、节点或工作 ID 时用 `--focus` 直接取得细节，确需完整状态时用 `--full`。大结果用 `--output` 保存并按需读原件。已有同范围、同明细的快照时可用 `--since`。

阶段结果或暂停断点写入同一项目记录。Runtime 支持时，可从项目配置和任务启动独立工作上下文。并行子 Agent 按需接收相关约束与证据入口，向上交付决策所需结论和原件位置。

`python -m veriarbor record --config <CONFIG> --record <JSON>` 将 Agent 结论、反馈或能力留在本项目。普通研发无需提案、Checker 或回执。独立验收采用明确请求的 `--audit`。产品源码、运行边界和用户授权按项目原有规则维护。

用 `python -m veriarbor.onboarding --output <新目录>` 导出官方 Skill、配置示例及 `docs/VERIARBOR_USAGE_ZH.md`。
