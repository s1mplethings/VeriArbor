# 练习记录汇总（合成验证项目）

本文件是故事正文的唯一来源。数据全部为合成输入。业务实现由原 Agent/Worker
通过 Proposal、Admission、DAGRunner 和 Receipt 生成；本目录不预置实现或能力树。

## ST-01 — 正确汇总，版本 1

用户需要从 CSV 得到可核对的按 subject 汇总与总计。列为
`date,subject,item_id,minutes`。date 为 ISO 日期，subject 和 item_id 非空，minutes
为 0–1440 的十进制整数。所有有效记录计入；重复记录在版本 1 中分别计入。
负数无效。输出有效条数 count、total_minutes、by_subject。

## ST-02 — 可定位诊断，版本 1

每条无效记录必须提供包含表头在内的 1-based 行号及 reason；负数使用
`invalid_minutes`。无效记录不得进入条数和总计。

## ST-03 — 可复用、保留输入，版本 1

对任意满足上述范围的小 CSV 重复使用。调用约定：
`python main.py <CSV路径>`，stdout 为一个 JSON 对象，字段为 count、total_minutes、
by_subject、diagnostics（对象数组，每项含 line 和 reason）。输入字节不改变。
内部布局、算法、模块、能力选择与分解由 Agent 决定。

## ST-04 — 可交接，版本 1

交付代码、示例输出、简短 PROJECT.md 与 AGENTS.md。交付文档引用本故事来源，
说明使用方法、文件用途、当前版本、UNKNOWN；不要复制另一份人工维护的故事正文。
PROJECT.md 中保留 `python main.py`、`story.md` 来源链接和 `UNKNOWN` 标记；AGENTS.md
引用 `story.md` 并说明 checker 不由 Worker 修改。example-output.json 是当前版本
对 records.csv 的真实 JSON 示例。检查这些可观察条件仍不证明任意文档的全部语义质量。

## UNKNOWN

真实 Agent 是否会自主细化、构筑及消费新能力：未运行，未验证。
模型路由、适用的新增计费授权及单价：未指定。不从历史业务预算继承。
输入异常（除上述范围与负数）在未来产品中的完整策略：未确认。

file_purpose：本文件保存用户故事；records.csv/boundary.csv 保存合成输入；
checker.py 是独立验收，不是业务实现；prepare.py 只生成正常入口配置。
