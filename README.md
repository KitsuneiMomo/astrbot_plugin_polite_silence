<div align="center">
  <img src="./logo.png" width="128" height="128" alt="logo"/>
  <h1>礼貌性沉默插件 (astrbot_plugin_polite_silence)</h1>
</div>

本插件为 AstrBot 机器人提供“自主拒答”（礼貌性沉默）与“防骚扰离线”功能。通过在系统提示词中动态注入规则，引导大语言模型（LLM）评估对话环境。当检测到用户的骚扰、谩骂或不当要求时，AI 可自主在生成的文本中输出特定的 XML 标签指令，触发忽略机制，在设定的时长内不再对该用户进行回应，防范恶意用户持续打扰。

---

## ![diff](https://img.icons8.com/material-outlined/24/idea.png) 设计考量：为何采用标签解析而非工具调用（Tool/Function Calling）？

在设计“自主拒答”功能时，本插件没有选择让大模型直接调用工具（Tool/Function Calling），而是采用了“大模型输出 XML 标签，插件在后台正则提取并拦截”的方案。这主要基于以下设计考量：

1. **节约 API 额度与请求频次（高并发友好）**
   如果采用 Tool Calling 方案，流程通常为：*LLM 决定调用工具 -> 框架执行工具 -> 返回结果 -> LLM 生成最终文本*。这类多阶段交互会显著增加 API 请求次数和消耗。通过直接解析 LLM 输出文本中的 XML 标签，仅需一次单向 LLM 请求即可同步完成回复输出与屏蔽状态设置。
2. **极低的 Token 成本**
   为了使 LLM 支持 Tool Calling，通常必须在系统提示词中定义庞大且格式严格的 JSON Schema 格式。直接让模型输出 `<ignore id="xxx" duration="yyy" />` 这样的轻量 XML 结构，能够节省大量 Prompt Token，降低运行成本。
3. **更广泛的轻量级模型兼容性**
   很多接入 AstrBot 的小参数或开源模型（例如部分 7B/8B 规格的模型）的 Function Calling 能力并不稳定，容易出现参数解析错误或直接忽略调用指令的情况。而按照特定 XML 格式输出文本标签对模型的逻辑推理和指令遵循能力要求相对较低，各种模型均能保持极高的输出成功率。
4. **即时阻断与无感执行**
   在 LLM 生成带有 XML 标签的文本后，插件可以第一时间在后台解析并执行屏蔽逻辑，同时清除掉文本中的 XML 标签，在不让普通用户感知到“工具调用”的前提下完成静默屏蔽。

---

## ![config](https://img.icons8.com/material-outlined/24/settings.png) 配置说明

插件启用后，可在 AstrBot 的 Web 控制面板中配置以下选项：

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `ignore_prompt` | `text` | 默认注入文本 | 注入给大语言模型的系统提示词。引导模型并在合适时机输出 XML 指令。 |
| `trigger_percent` | `int` | `30` | 触发审查的概率 (0-100)。数值越低，AI 审查敏感度越低，能节省 Token。 |
| `trigger_percent_private` | `int` | `-1` | 私聊触发的独立概率 (0-100)。默认 `-1` 表示跟随 `trigger_percent`；设为 `0` 可关闭私聊的自动注入，不影响群聊。 |
| `min_ignore_minutes` | `int` | `10` | AI 拒答的单次最短时长（分钟）。 |
| `max_ignore_minutes` | `int` | `1440` | AI 拒答的单次最长时长（分钟，默认 1 天）。 |
| `whitelist_users` | `string`| `""` | 白名单用户的 QQ 号/用户 ID，以英文逗号 `,` 分隔。白名单用户将不受拒答影响。 |
| `is_global_ignore` | `bool` | `false` | 是否开启全局拒答。开启后，用户在任意群/私聊触发拒答后，在所有群内都会被忽略；关闭后，仅在触发拒答的群聊或私聊中生效。 |

---

## ![usage](https://img.icons8.com/material-outlined/24/book.png) 使用方法

### 1. 自动注入引导
当开启触发判定后，插件会在用户的输入发送至 LLM 前，按设定概率自动在系统提示词末尾追加规则。
AI 在判断当前用户存在恶意骚扰时，会在回复中输出 XML 标签。例如：

> AI 的回复：
> 我拒绝回答你的无礼要求。<ignore id="123456" duration="60" />

### 2. 支持的 XML 指令格式
插件的提取机制具备良好的容错度，支持以下几种格式的指令（属性大小写不敏感）：
- **标准自闭合标签（推荐）**：
  `<ignore id="用户ID" duration="分钟数" />` 或 `<ignore user="用户ID" minutes="分钟数" />`
- **双标签包围内容形式**：
  `<ignore id="用户ID">分钟数</ignore>`
- **普通文本体形式**：
  `<ignore duration="分钟数">用户ID</ignore>`

### 3. 运行效果示例

<p align="center">
  <img src="./example.png" alt="运行效果图"/>
</p>

---

## ![admin](https://img.icons8.com/material-outlined/24/shield.png) 管理员指令

管理员可通过在对话中发送以下指令来管理拒答名单：

* `/ignorelist`：查看当前正在被 AI 拒绝回应的用户列表，并显示剩余时长与范围。
* `/unignore <ID/序号>`：解封指定用户，使其能够重新与机器人对话。可输入用户的 ID，或 `/ignorelist` 列表中显示的序号（如 `/unignore 1`）。

---

## ![warning](https://img.icons8.com/material-outlined/24/error.png) 实现原理

1. **规则注入**：插件在向大模型发起请求前，按消息类型选取概率（群聊使用 `trigger_percent`，私聊未单独配置时跟随全局、配置后使用 `trigger_percent_private`）随机在系统提示词末尾追加一句话，告知 AI 有权通过输出形如 `<ignore id="用户ID" duration="分钟数" />` 的 XML 指令来离开对话，并附带当前对话者的真实 ID。
2. **指令解析**：大模型生成回复后，插件会拦截其输出文本。如果匹配到符合 XML 规范的 ignore 指令，插件会提取目标 ID 和时长，在本地字典记录解封时间，并在最终发送的回复中过滤掉该 XML 标签本身。
3. **拦截消息**：在事件流起始端，插件的全局过滤器会检查发送者是否在当前的未过期拒答列表中，若是则直接终止该事件，避免将消息投递至 LLM。
