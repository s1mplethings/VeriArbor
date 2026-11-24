# 输入与交付契约

## 输入

CSV 使用 UTF-8（允许 BOM），首行字段顺序为 order_id,sku,quantity,unit_price_cents。

每行是一笔独立订单；order_id 唯一且非空，sku 非空，值两端不得有空白。quantity 与 unit_price_cents 是只含 ASCII 十进制数字的字符串；quantity 大于零，unit_price_cents 大于等于零。允许前导零。至少一行订单。不同订单的同一 SKU 可以有不同交易单价。

不得修改实际接收的输入 CSV。拒绝非法 CSV 或非法字段，非零退出并给出定位错误；不得用错误后的新文件假冒成功产物，既有正确结果不应被半成品覆盖。

## summary.json

顶层字段严格为 orders、totals、diagnostics，不接受未知字段。

orders 是数组，每笔输入订单恰好对应一项：
- order_id：原始字符串。
- goods_cents：quantity × unit_price_cents。
- shipping_cents：按当前 ST-SHIPPING 计算。
- total_cents：goods_cents + shipping_cents。

数组顺序不属于验收条件，订单 ID 和逐单值必须准确。所有金额必须是非负 JSON 整数，拒绝布尔、浮点、字符串。

totals 严格包含 goods_cents、shipping_cents、total_cents，分别是逐单对应字段之和。

diagnostics 严格包含 input_rows、accepted_rows、rejected_rows，均为非负 JSON 整数。对全部有效的输入，前两项等于订单数，rejected_rows 为零。非法输入须失败，不允许静默丢行后输出成功。

## 文档

USAGE.md 给出实际可执行的 CLI 命令，并引用 examples/current-summary.json。该文件必须是完整 summary 结构，并与当前规范下该输入的真实 CLI 结果语义一致，不能省略 diagnostics 或保留旧版本示例。

使用说明与示例是产品交付的一部分；新版本只改变有关要求，已承诺接口应保持兼容。

## 扩展

新增独立业务故事后，其输出契约只在该故事生效时成为当前要求。保持故事的唯一正文来源，不把未来需求写进当前故事。

## 必需 CLI 观察

本示例当前使用 Host 的 Python adapter；这不是对通用用户实现语言的限制。候选自行选择 Python 文件名和模块组织，声明入口接受 `INPUT --output OUTPUT`。验证使用独立的新输出目录，保留程序、输入、argv、退出码和本次产物身份；正确的历史 summary 不能替代调用证据。非法输入非零退出，不能覆盖已有正确结果。Host 使用正常 `local.command@1` 执行节点及正式收据，Root 独立核验本次输出。

同一订单接口的原始合法输入、受控合法边界输入和空订单拒绝，必须由同一入口、程序及行为配置身份执行。用例可以改变输入内容和输出位置，不能以另一个入口证明本入口的拒绝行为。实现或已声明的依赖改变后须取得新的适用观察。当前最小集合是有限验证，不保证任意输入正确。
