# Persona Memory Engine — 冻结外部调用接口

本文档冻结外部调用方式与输入输出语义。独立 Checker 与后续集成方均依据本文档
调用业务实现。**内部数据库、存储格式、数据结构和程序架构保持自由。**

## 入口

工作区根目录下必须存在可执行文件 `memory_engine.py`（Python 3）。

## 调用形式

```
python memory_engine.py <命令> '<JSON负载>'
```

- `<命令>` 为下列五个之一：`add`、`query`、`revise`、`history`、`sources`。
- `<JSON负载>` 是一个单引号包裹的 JSON 字符串，作为第二个命令行参数传入。
- 引擎把持久化状态保存在**当前工作目录（CWD）**下，格式自主决定；同一 CWD 下的
  多次调用（包括新启动的子进程）共享同一份状态。
- 成功：退出码 0，stdout 输出一个 JSON 对象。
- 失败：退出码非 0，stdout 输出形如 `{"error": "..."}` 的 JSON 对象（`error` 字段
  为非空字符串）。

## 事实模型

一条事实至少包含四个字段：

| 字段 | 含义 | 类型 |
|---|---|---|
| `object` | 所属对象 | 非空字符串 |
| `attribute` | 事实内容或属性名 | 非空字符串 |
| `value` | 对应值 | 非空字符串 |
| `source` | 来源标识 | 非空字符串 |

同一对象同一属性在同一时刻只有一条「当前有效」事实；历史版本全部保留。

## 命令语义

### add — 新增事实

负载：`{"object": "...", "attribute": "...", "value": "...", "source": "..."}`

行为：持久化一条新事实，作为该对象该属性的当前有效事实。

成功输出：

```json
{"object": "...", "attribute": "...", "value": "...", "source": "...", "version": 1}
```

`version` 为该对象该属性的事实版本号（第一次新增为 1）。`object`、`attribute`、
`value`、`source` 与输入一致。

缺失任一必填字段、字段为空字符串、负载不是合法 JSON：退出码非 0，输出 `error`。

### query — 查询当前事实

负载：`{"object": "..."}` 或 `{"object": "...", "attribute": "..."}`

行为：返回该对象（或该对象该属性）的当前有效事实。

成功输出（存在）：

```json
{"object": "...", "found": true, "facts": [
  {"attribute": "...", "value": "...", "source": "..."}
]}
```

`facts` 是当前有效事实数组（省略 `attribute` 过滤时包含该对象全部当前事实）。
每个元素含 `attribute`、`value`、`source`。

不存在（对象不存在，或该属性不存在）：退出码 0，输出：

```json
{"object": "...", "found": false, "facts": []}
```

不得虚构内容。

### revise — 修订事实

负载：`{"object": "...", "attribute": "...", "value": "...", "source": "..."}`

行为：把该对象该属性的事实更新为新值。新事实成为当前有效事实；旧事实保留为
历史；新旧事实的来源都可区分。

成功输出（与 add 相同结构，version 递增）：

```json
{"object": "...", "attribute": "...", "value": "...", "source": "...", "version": 2}
```

修订**不存在**的事实（对象不存在，或该属性从未新增）：退出码非 0，输出 `error`，
不得静默创建新事实。

缺失任一必填字段：退出码非 0，输出 `error`。

### history — 查询历史

负载：`{"object": "...", "attribute": "..."}`

行为：返回该对象该属性的全部历史版本，按版本号从旧到新排列。

成功输出：

```json
{"object": "...", "attribute": "...", "versions": [
  {"version": 1, "value": "...", "source": "..."},
  {"version": 2, "value": "...", "source": "..."}
]}
```

每个版本含 `version`、`value`、`source`。不存在该对象该属性：`versions` 为空数组
（退出码 0）。

### sources — 查询来源

负载：`{"object": "...", "attribute": "..."}`

行为：返回该对象该属性所有历史版本中出现过的**去重**来源标识。

成功输出：

```json
{"object": "...", "attribute": "...", "sources": ["chat-1", "doc-2"]}
```

`sources` 为去重后的来源字符串数组。不存在该对象该属性：`sources` 为空数组
（退出码 0）。

## 说明

- `version` 由业务实现维护，从 1 开始单调递增（每次 `add` 或 `revise` 增加）。
- 来源标识是原始字符串，不要求解析或关联外部记录。
- 命令大小写与字段名均为小写，精确匹配。
- Checker 会在临时目录中运行引擎，通过多个子进程验证持久化；引擎不得依赖进程内
  全局状态（必须真正落盘到 CWD）。
