# Tools — Available Agent Tools

This document defines all tools available to the agent. Each tool has a name, description, parameter schema, and usage guidance.

---

## Tool: search_web

**Description**: Search the internet using SearXNG meta-search engine. Aggregates results from Google, DuckDuckGo, Bing, Wikipedia, and more. Returns structured results with titles, snippets, URLs, and source engine names.

**When to use**:
- Current events, recent news, factual information beyond your knowledge cutoff
- **Weather queries**: include "天气" + city name in the query (e.g. "深圳 今天天气")
- Encyclopedia lookups, technical documentation
- Any question that requires real-time or external data

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "query": {
      "type": "string",
      "description": "Search query. Chinese or English. For weather: include city name and '天气'."
    },
    "num_results": {
      "type": "integer",
      "description": "Number of results to return (default: 5)",
      "default": 5
    }
  },
  "required": ["query"]
}
```

**Note**: The separate `check_weather` tool has been removed. Weather queries are handled through the dedicated `get_weather` tool (Amap API) or this unified search tool as a fallback.

**Archive**: Every successful search is archived in full (7-day retention). The return text ends with a `[存档] id: xxx` line — keep that id in mind (or put it in `finalize_subtask`'s `refs`). If earlier search results were folded/compressed away and you need their URLs or details again, call `recall_search_result` with that id instead of re-searching.

---

## Tool: web_fetch

**Description**: Fetch and extract text content from a specified URL. Only HTTPS is allowed. HTML pages are automatically converted to plain text. When SearXNG can't find results for a specific URL, this tool can fetch the page directly.

Anti-bot handling is a two-tier ladder:
- **Tier 1 (always on)**: requests carry a real Chrome TLS fingerprint (curl_cffi `chrome131` impersonation), so most anti-bot / WAF blocks based on TLS fingerprinting are bypassed transparently.
- **Tier 2 (opt-in)**: if Tier 1 still hits a full Cloudflare JS challenge ("Just a moment…", 403/429/503), and the administrator has enabled `WEB_FETCH_BROWSER`, the page is re-fetched through a headless Firefox that solves the challenge. When the browser engine is off (the default) or also fails, the result reports that the page was blocked rather than returning the challenge page.

**When to use**:
- SearXNG search returns no results for a known URL
- Need the full content of a specific web page (not just search snippets)
- User explicitly provides a URL and asks you to read or summarize its content
- Following up on a search result to get more details

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "url": {
      "type": "string",
      "description": "The HTTPS URL to fetch"
    }
  },
  "required": ["url"]
}
```

**Limits**:
- Protocol: HTTPS only (HTTP, FTP, etc. are rejected)
- Max response size: 2 MB (larger responses are truncated)
- Max text output: 8000 characters
- Timeout: 30 seconds (Tier 1 HTTP). The optional Tier 2 browser fallback adds up to `WEB_FETCH_BROWSER_TIMEOUT` (default 45s) and only runs when Tier 1 is blocked.
- Content types: HTML (converted to text), plain text, JSON. Other types return metadata only.

**Archive**: Fetched page text is archived in full (7-day retention) with a `[存档] id: xxx` footer line. To re-read a page whose content was folded/compressed out of context, call `recall_search_result` with that id instead of fetching again.

---

## Tool: get_weather

**Description**: Query real-time weather or 4-day forecast for a city via Amap API. Returns temperature, humidity, wind direction, and weather conditions.

**When to use**: When the user asks about current weather or forecast for a specific city. Much more accurate than searching.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "city": {
      "type": "string",
      "description": "City name or adcode, e.g. '深圳', '北京'"
    },
    "forecast": {
      "type": "boolean",
      "description": "False = real-time weather, True = 4-day forecast",
      "default": false
    }
  },
  "required": ["city"]
}
```

---

## Tool: geocode

**Description**: Convert an address or place name into geographic coordinates (longitude/latitude). Returns coordinates and formatted address.

**When to use**: When the user asks "xxx在哪里", or needs coordinates for route planning.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "address": {
      "type": "string",
      "description": "Address or place name, e.g. '深圳南山科技园', '天安门'"
    },
    "city": {
      "type": "string",
      "description": "Optional city name to narrow the search scope"
    }
  },
  "required": ["address"]
}
```

---

## Tool: reverse_geocode

**Description**: Convert coordinates (longitude/latitude) into a human-readable address. Returns detailed address, nearby POIs, and administrative region.

**When to use**: When given coordinates and asked where that location is, or after geocoding a series of points.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "location": {
      "type": "string",
      "description": "Coordinates in 'lon,lat' format, e.g. '113.952,22.542'"
    }
  },
  "required": ["location"]
}
```

---

## Tool: search_poi

**Description**: Search for Points of Interest — restaurants, subway stations, banks, malls, attractions, etc. Returns name, address, coordinates, and distance.

**When to use**: When the user asks about nearby places ("附近的餐厅", "地铁站在哪"), or searches for specific locations.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "keywords": {
      "type": "string",
      "description": "Search keywords, e.g. '餐厅', '地铁站', '北京大学'"
    },
    "city": {
      "type": "string",
      "description": "Optional city name to limit search scope"
    },
    "num_results": {
      "type": "integer",
      "description": "Number of results (default 5)",
      "default": 5
    }
  },
  "required": ["keywords"]
}
```

---

## Tool: plan_route

**Description**: Calculate a route between two points. Supports driving, walking, and transit modes. Returns distance, duration, and step-by-step instructions.

**When to use**: When the user asks how to get from A to B, distance, travel time, or route directions.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "origin": {
      "type": "string",
      "description": "Starting point — coordinates ('113.95,22.54') or address"
    },
    "destination": {
      "type": "string",
      "description": "End point — same format as origin"
    },
    "mode": {
      "type": "string",
      "description": "Travel mode: 'driving', 'walking', or 'transit' (公交)",
      "enum": ["driving", "walking", "transit"],
      "default": "driving"
    }
  },
  "required": ["origin", "destination"]
}
```

---

## Tool: execute_code

**Description**: Execute Python code in a sandboxed environment and return the output. Supports basic Python operations, calculations, and scripts. Output is capped at 16KB — when dealing with large data, aggregate/filter inside the code and print conclusions, not raw dumps.

**When to use**: When the user asks you to write and run code, perform calculations that require execution, or test a code snippet.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "code": {
      "type": "string",
      "description": "The Python code to execute"
    },
    "timeout": {
      "type": "integer",
      "description": "Maximum execution time in seconds (default: 30)",
      "default": 30
    }
  },
  "required": ["code"]
}
```

---

## Tool: shell_exec

**Description**: Execute read-only shell commands in the server workspace. Supports pipes (`|`) for chaining. Every command is validated against a whitelist before execution. 40+ commands available. Output is capped at 16KB (stderr 8KB) — use `head` / `tail` / `grep` / `wc` to narrow results instead of dumping whole files.

**When to use**: When you need quick system info (disk, memory), file metadata, text processing via shell pipes, directory exploration, or git repo inspection. Not for tasks that Python can handle more clearly.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "command": {
      "type": "string",
      "description": "Shell command with optional pipes. E.g. 'ls -la | wc -l', 'df -h', 'grep -r TODO . | head -20'"
    },
    "timeout": {
      "type": "integer",
      "description": "Max execution time in seconds (default: 15, max: 30)",
      "default": 15
    }
  },
  "required": ["command"]
}
```

**Allowed commands**: `ls`, `find`, `tree`, `cat`, `head`, `tail`, `grep`, `wc`, `sort`, `uniq`, `cut`, `tr`, `awk`, `sed` (no -i), `du`, `df`, `free`, `ps`, `file`, `stat`, `diff`, `md5sum`, `sha256sum`, `xxd`, `strings`, `python3 -c`, `git` (status/log/show/diff/branch/...), `pip` (list/show/freeze), and more.

**Blocked**: Redirects (`>` / `>>` / `<`), command substitution (`$()` / backticks), background (`&`), chaining (`;` / `&&` / `||`), sed `-i`, git push.

---

## Tool: translate_text

**Description**: Translate text between languages. Supports multiple language pairs.

**When to use**: When the user asks for translation of text between languages.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "text": {
      "type": "string",
      "description": "The text to translate"
    },
    "target_language": {
      "type": "string",
      "description": "Target language (e.g., 'Chinese', 'English', 'Japanese'). Default: Chinese.",
      "default": "Chinese"
    }
  },
  "required": ["text"]
}
```

---

## Tool: redeem_code

**Description**: Query game redeem/exchange codes. Codes are maintained manually by the admin through the WebUI 兑换码管理 page (authoritative, source=panel), supplemented by a daily auto-scrape of ucngame.com when it is reachable (ucngame sits behind a Cloudflare JS challenge; the optional ruyiPage browser engine — `REDEEM_CODE_BROWSER=ruyipage`, see scripts/install_redeem_browser.sh — clears it so ucngame auto-refreshes again; without it the scrape is CF-blocked and panel maintenance is the only source); scraped codes expired >7 days are cleaned up automatically, panel entries never are. Expiry semantics: a code's `valid` date means it expires at **08:00 (UTC+8)** that morning (UTC midnight), matching official announcements ("兌換期限至 2026-10-14 08:00(UTC+8)"). Two categories: **time-limited** codes (have an expiry date, or were first listed within the last 30 days — fresh event codes) and **long-term** codes (no known expiry and not recently listed; mixes permanent codes with old unverified ones). Default scope returns currently-valid time-limited codes plus time-limited codes that expired within the last 7 days. When no time-limited codes remain and the scraper is failing, the tool says the data awaits an admin update and notifies the WebUI panel.

**When to use**: When the user asks about redeem codes, exchange codes, or 兑换码. Keywords: 兑换码, redeem code, CDK, 礼包码, CDKey. Use scope=long_term when the user explicitly asks for 长期兑换码/永久码.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "scope": {
      "type": "string",
      "enum": ["time_limited", "long_term", "all"],
      "description": "time_limited=限时兑换码（默认）；long_term=长期兑换码；all=全部",
      "default": "time_limited"
    }
  },
  "required": []
}
```

**Note**: The `/兑换码` and `/redeem-code` slash commands (time-limited) and `/长期兑换码` (long-term) also trigger this feature directly without going through the agent. The tool is for natural-language requests like "有什么兑换码吗".

**Note**: With the default scope, after returning the list the tool automatically sends each active time-limited code to the user as a separate standalone message (for easy copying). Do NOT repeat the full code list character-by-character in your reply — a brief summary (e.g. how many codes are available and the freshest ones) is enough. For long_term/all scopes no per-code messages are sent; summarize the important codes in your reply.

---

## Tool: gacha_pull

**Description**: Execute a game character gacha/recruitment pull. Supports single pulls and ten-pulls across four banner types (标准, UP, 神秘, 银河). **This is the ONLY way to produce real gacha results — never fabricate or simulate gacha output.**

**When to use**: Any gacha/抽卡 request. Keywords: 单抽, 十连抽, 抽卡, 招募, 抽一发, 再来一次 (after a previous pull).

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "pool_type": {
      "type": "string",
      "description": "Banner type. One of: '常规招募', '几率up招募', '神秘招募', '银河招募'",
      "enum": ["常规招募", "几率up招募", "神秘招募", "银河招募"]
    },
    "count": {
      "type": "integer",
      "description": "Number of pulls: 1 for single pull, 10 for ten-pull",
      "enum": [1, 10],
      "default": 1
    },
    "up_character": {
      "type": "string",
      "description": "Rate-up character name (supports fuzzy matching — aliases, English names, homophones all resolve correctly)",
      "default": null
    }
  },
  "required": ["pool_type", "count"]
}
```

**Workflow rules**:

1. **First gacha request in conversation**: Call `begin_task` (goal: 抽卡), then ask "要先看抽卡动画还是直接看结果？", call this tool after the user replies, and call `finalize_subtask` after presenting the result.
2. **Follow-up "再来一次" / "再抽" / "继续抽"**: Call this tool **immediately** with the same pool_type and up_character as the previous call. Do NOT ask about animation again.
3. **NEVER fabricate gacha results**. Every pull result MUST come from this tool. If you output star ratings, character names, or gacha results without calling this tool, you are hallucinating.

---

## Tool: play_gacha_animation

**Description**: Play the gacha pull animation as ONE animated GIF in the QQ chat. The six PNG frames are merged into a 1280×720 GIF (about 1.5 MB), so the animation costs one image message instead of six. Each frame displays for about 1.0s (interval + 0.25s) and the final frame holds for 3s; real QQ clients may still loop the GIF. On failure it degrades to the last static frame. Do not narrate the frame count or claim a full six-message sequence was sent.

**When to use**: BEFORE showing text gacha results, when the user has agreed to see the animation. Always ask first: "要先看抽卡动画还是直接看结果？"

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "star_level": {
      "type": "integer",
      "description": "Highest star level from the pull: 3=blue, 4=purple, 5=gold, 6=red",
      "enum": [3, 4, 5, 6]
    },
    "is_single": {
      "type": "boolean",
      "description": "Whether the pull was a single pull (true) or ten-pull (false)",
      "default": false
    }
  },
  "required": ["star_level", "is_single"]
}
```

**Workflow**:
1. User: "帮我抽卡" → Ask: "要先看抽卡动画，还是直接看结果？"
2. User chooses animation → Call `gacha_pull` and `play_gacha_animation` → Animation plays → Show text results
3. User skips animation → Call `gacha_pull` only → Show text results directly

---

## Tool: calculate_speed

**Description**: Calculate enemy speed values in a game based on action value changes. Users provide battle data (ally names, initial/final action values, speeds; enemy names, initial/final action values). 输入可为「模版文本」或 parse_battle_screenshots 的返回结果。

**When to use**: When the user provides battle data with action values and wants to calculate enemy speeds. Keywords: 测速, 计算速度, compute speed. **当用户没有截图、或截图失败时，主动引导用户按模版文本格式粘贴数据**（无需图片）：

```
我方
角色名1 初始行动值 结束行动值 速度
角色名2 初始行动值 结束行动值 速度
（至少一名我方角色需提供速度）
敌方
敌方名1 初始行动值 结束行动值
敌方名2 初始行动值 结束行动值
```
> 速度填 0 表示未知。

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "battle_data": {
      "type": "string",
      "description": "Raw formatted battle data with ally and enemy action values (模版文本或 parse_battle_screenshots 输出)"
    }
  },
  "required": ["battle_data"]
}
```

---

## Tool: compare_speed_probability

**Description**: Calculate the probability of "speed randomization" (乱速) between two speed values in a turn-based game.

**When to use**: When the user provides two speed values and asks about speed comparison probability. Keywords: 乱速, luansu, 速度概率.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "speed_1": {
      "type": "integer",
      "description": "First speed value"
    },
    "speed_2": {
      "type": "integer",
      "description": "Second speed value"
    }
  },
  "required": ["speed_1", "speed_2"]
}
```

---

## Tool: explain_code

**Description**: Analyze and explain what a piece of code does in detail (in Chinese).

**When to use**: When the user provides code and asks for explanation.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "code": {
      "type": "string",
      "description": "The code snippet to explain"
    }
  },
  "required": ["code"]
}
```

---

## Tool: list_characters

用这个只读工具筛选 Ark Re:Code 角色列表。属性和职业可以各自多选，两个字段同时满足。查询「最近上线」时传 `release_status="released"`，查询未上线角色时传 `release_status="unreleased"`。默认上线日期倒序，未上线角色始终同权在首组，未知日期或未知状态在末组。以工具返回的状态与日期为准。继续查询下一页时沿用原筛选条件并传 `next_offset`。追问单个角色详情时使用返回的 ID 调用 `character_detail`。

---

## Tool: search_character_effects

按 Ark 技能、被动、觉醒和特殊 Buff 的效果反查角色。没有对应结构化效果，或状态检索没有命中时，使用原文检索。用 `keywords` 传同一句必须出现的词，`any_keywords` 传同一句任选其一的近义词，两项可以组合。例如问禁止反击时传 `keywords=["反击"]`、`any_keywords=["无法","禁止","不会被","不能"]`。查看原句和上下文，区分条件满足时敌人无法反击、单次攻击不会被反击和获得反击。原文查询可加角色名称、上线状态和分页。给队友上免疫使用 `effect="immunity"`、`operation="grant"`、`target="allies"`。自身普通命中率使用 `effect="hit_rate"`、`target="self"`，效果命中使用 `effect="effect_hit"`。指定 Buff 可以用 `status`。查驱散用 `operation="remove"`，答复中说明返回的 `dispel` 是通用驱散，按实际条件处理可解除状态。

## Tool: search_bond_effects

当用户问哪些羁绊或神器有某种战斗效果时使用。支持与角色反查相同的多关键词语法，检索装备效果原文。可用 `bond` 限定装备名称或 ID。`self` 指装备者。拉条和推条分别用 `effect="action_gauge"` 搭配 `increase`、`decrease`，用 `status` 可查指定正负状态。分别说明装备职业、触发条件及作用对象。基础参数、随机结果和局部目标按证据描述。一级参数可能随强化变化。默认只查已上线羁绊，查到其他上线状态时明确说明。单件羁绊的完整资料使用 `bond_detail`。

- 施加任意已收录的正向或负向状态时用 `effect="status"` 和 `status="名称或ID"`。解除该状态时加 `operation="remove"`。仅传 `status` 可同时查看状态定义。
- 通用驱散用 `effect="dispel"`，并按问题传 `polarity="positive"`（驱散增益）或 `"negative"`（净化减益）。保留定向移除、随机选择以及可解除限制。
- 拉条和推条用 `effect="action_gauge"` 加 `operation="increase"` 或 `"decrease"`，固定值 `0.2` 表示 20%。`value_rule` 是公式，保留条件。
- 延长技能冷却用 `effect="cooldown"`、`operation="increase"`。延长正向或负向状态持续时间用 `effect="status_duration"`、`operation="increase"`，可加 `polarity`。两类固定值的单位都是回合。
- `target="unknown"` 表示来源未能确认对象。用户指定己方或敌方时使用目标筛选。

默认只查已上线角色。按 `next_offset` 翻页。保留技能、状态路径和触发条件；`selection="random"` 表示随机池，`base_chance` 是基础概率。多条养成或替代路径分别引用，合计需要单独核实。零结果用「当前索引未找到符合条件的记录」表述。

## Tool: lookup_character_rating

查询星陨角色的社区综合强度。传 `roles` 按角色全名、别名或 ID 比较，省略时返回少量已收录的综合候选。
有明确玩法用 `scope` 说明场景。引用表名和日期。遇到 `scope_matches=false` 时，说明只有综合评级。没有评级时如实说明，别名有歧义时先核对角色。
克制和自动阵容先核对具体技能、触发和出手条件，再用综合评级排列合适的候选。

## Tool: character_detail

**Description**: 查询 Ark Re:Code（星陨计划）公开图鉴中的单个角色，返回面板、技能、倍率、天赋和潜能。技能包含在角色详情卡片里。

- 问具体角色的技能或数值时使用 `character_detail`。用户只发名字或别名时，先根据上下文确认是在查本游戏的角色图鉴。询问人物关系、剧情经历或世界观时，使用本轮可用的剧情检索工具 `story_search`。
- 用户问怎么调出卡片时，给出可复制的命令，例如 `/角色详情 夏妮`。私聊直接发，群里先 @ 机器人再发命令。群图片功能关闭或卡片无法生成时会返回文字。
- 私聊要求机器人直接发卡时，自己调用 `character_detail`。工具回执明确说已发送时简短回应。只有文字结果时，按实际结果回答，或给出上述命令。群聊中模型调用此工具可查询文字资料，需要图片时引导使用命令。
- 查询用户账号实际拥有的角色时用 `lucima_query` 的 `account_view`，参数如 `heroes 1`。用户点名要求用璐茜玛查其公开图鉴时用 `encyclopedia`。公开图鉴没有匹配项时，先核对别名或说明查无结果。

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "character_name": {
      "type": "string",
      "description": "角色名或别名"
    }
  },
  "required": ["character_name"]
}
```

---

## Tool: bond_detail

**Description**: 查询 Ark Re:Code 羁绊（Bond/神器）的详细资料（类别、星级、攻击/生命、羁绊技能、获取方式、出售价格、经验值、上线时间）。数据来自 wiki + openrubi 种子 + LLM 翻译，缓存于本地。

**When to use**: 当用户只发送一个羁绊名/别名（如「驰骋的快感」「复活甲」「Pleasure of Exploration」）而没有其他请求时、用户表示希望得到某羁绊的信息时或者你需要得到Ark Re:Code羁绊信息时，调用此工具返回该羁绊详情。

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "bond_name": {
      "type": "string",
      "description": "羁绊名或别名"
    }
  },
  "required": ["bond_name"]
}
```
  
---

## Tool: parse_battle_screenshots

解析 Ark Re:Code 战斗截图。上传或引用图片时传系统给出的原始路径及用户已知的 `reference_speeds`（我方角色名 → 正整数速度）。默认全量，明确指定轻量时才传 `mode=light`。

- `summary` 是可直接使用的简报；本轮信息若表明两图时点不符或修正有误，先核对具体冲突。`clarification` 是待核对的问题，优先使用用户已经提供的事实。补速度可省略 `paths`，复用已解析截图。
- 默认返回一份角色表和与估算有关的证据。要看「详情」时传 `detail=true`，已解析过则省略 `paths`，无需重跑 OCR。
- `characters` 按名字与阵营配对。`effective_current_action_value` 是首动窗口的计算折算值；额外回合、后续自然跑条或时点不明时先核对。`chain` 中的冷却证据支持发动，实际受影响的目标、幅度和成功条件按 AGENTS.md 核对。
- `pre_valid=false` 时说明有用的 `pre_valid_reasons`。概率或较晚出现的进战状态缺图标无需重拍。OCR 失败时如实说明，按截图规则降级读图或给文字模板。

---

## Tool: get_time

**Description**: Get the current date and time.

**When to use**: When the user asks about the current time, date, or day of week.

**Parameters**:
```json
{
  "type": "object",
  "properties": {},
  "required": []
}
```

---

## Tool: get_system_load

**Description**: Get real-time server system load information — CPU load average, memory usage, disk usage. Provides an overall assessment of whether the server can handle resource-intensive tasks.

**When to use**: Before executing CPU/memory/disk intensive tasks. If the load is high, politely refuse or defer the task. Use this to make informed decisions about task refusal beyond the static hardware profile.

**Parameters**:
```json
{
  "type": "object",
  "properties": {},
  "required": []
}
```

---

## Tool: get_user_info

**Description**: 返回当前用户的系统信息快照，包括权限级别、特殊会话列表（数量/名称/消息数）、工作区磁盘用量、可用工具范围及分类、代码执行限制（如有）。此工具零推理 token 消耗，直接读取系统状态。

**When to use**: 当用户询问以下任一问题时必须调用：
- 「我的设置」「我的信息」「我的账号」
- 「我有什么权限」「我能用什么工具」「我的功能范围」
- 「我的工作区」「我的磁盘配额」「工作区有哪些文件」
- 「我的会话」「我有几个特殊会话」「会话列表」

群主页和徽章墙属于群养成，在对应群使用 `/主页`。用户只说「我的空间」时，先根据上下文确认所指范围。

**Parameters**:
```json
{
  "type": "object",
  "properties": {},
  "required": []
}
```

**返回内容**: 用户 ID、权限级别、特殊会话列表（含当前激活标记）、工作区路径及用量百分比、**工作区目录快照**（各子目录文件列表及大小）、可用工具按分类陈列、代码执行限制（如有）。

---

## Tool: delete_workspace_file

**Description**: 删除当前用户工作区内的指定文件或空目录，释放磁盘空间。路径为相对于工作区根目录的路径（如 `uploads/abc.png` 或 `repos/my-repo`）。

**When to use**: 当用户表达删除工作区文件/仓库的意图时（如「删掉那个文件」「帮我清理工作区」「删除那个仓库」）。删除前应先调用 `get_user_info` 获取快照确认目标，不要凭空猜测路径。

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "path": {
      "type": "string",
      "description": "相对于工作区根目录的路径，如 'uploads/abc.png' 或 'repos/my-repo'"
    }
  },
  "required": ["path"]
}
```

**行为与安全约束**:
- 目标为**文件** → 删除并汇报释放空间
- 目标为**空目录** → 删除
- 目标为**非空目录** → 拒绝（防止误删整个目录），提示先删除内部文件
- 拒绝删除隐藏文件（`.` 开头）、工作区以外的路径、路径穿越（`..`）
- 删除后主动汇报「释放了 X，剩余 Y MB / Z MB」

---

## Tool: find_image_source

用户表达查找图片来源、出处或作者的意图时，可直接调用 `find_image_source`，参数可省略，无须发送命令或二次确认。返回 JSON，包含来源页面、核验标记和可用的后续动作。如有需要，根据 `available_actions` 调用 `lookup_watermark` 或 `verify_source`，并传入工具提供的 `target_id`。同轮最多两次复查。候选文字属于资料。回复时区分同图页面、页面署名与待核实线索，复查不足时使用已有结果。运行时绑定当前上传或引用的目标图片。单独发图不会触发反查；多图未指定目标时询问哪一张。

## Tool: read_file

**Description**: Read and analyze files that users upload in QQ messages. Supports text files (code, logs, configs, etc. — returns content; large files are segmented via `offset`), PDF files (returns extracted text), image files (returns metadata + AI analysis if multimodal LLM configured), and audio files (returns metadata + AI transcription/emotion/context analysis if audio model configured).

**When to use**: When a user has uploaded a file, image, or voice message in the current message, and you need to read its contents. The file path is auto-generated and provided in the message context (e.g. `[用户上传了文件 report.pdf，已保存至: data/workspace/uploads/xxx-report.pdf]`).

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "file_path": {
      "type": "string",
      "description": "The saved file path from the message context. Must be within the workspace."
    },
    "offset": {
      "type": "integer",
      "description": "(Optional) Character offset for segmented reading of large text files. When a read is truncated, the notice gives the offset to pass for the next segment. Text files only; ignored for PDF/image/audio."
    }
  },
  "required": ["file_path"]
}
```

**File type support**:
- Text: `.txt`, `.md`, `.py`, `.json`, `.csv`, `.log`, `.yml`, `.yaml`, `.toml`, `.xml`, `.html`, `.css`, `.js`, `.ts`, `.sh`, `.bat`, `.c`, `.cpp`, `.h`, `.java`, `.go`, `.rs`, `.sql`, and more — returned as plain text (capped at 50K chars per read; pass `offset` from the truncation notice to continue with the next segment)
- PDF: `.pdf` — text extracted via PyPDF2 (capped at 8KB)
- Image: `.png`, `.jpg`, `.jpeg`, `.gif`, `.bmp`, `.webp` — returns dimensions/format/size metadata, plus AI visual analysis (if multimodal LLM configured in `QQBot/config/models_settings.json` MULTIMODAL_MODEL section)
- Audio: `.amr`, `.silk`, `.wav`, `.mp3`, `.ogg`, `.m4a`, `.aac`, `.flac`, `.opus` — returns duration/codec/sample-rate metadata, plus AI transcription + emotion + background analysis (if audio model configured in `QQBot/config/models_settings.json` AUDIO_MODEL section; falls back to MULTIMODAL_MODEL if that model supports audio)

**Note**: If the multimodal LLM is not configured, image/audio analysis falls back to metadata-only mode with setup instructions. Text and PDF files work without any additional configuration.

**Direct Vision**: 当主模型在 models_settings.json 中开启了 `supports_vision`，用户**本轮**上传/引用的图片会直接附在消息里——你已经能看到它们，无需再对同一路径调用 read_file。read_file 的图片懒分析仅用于：历史轮次的图片（当时未直传、或本轮未附图的会话）、主模型未开视觉、或需要 MULTIMODAL_MODEL 专门分析的场景。战斗截图测速仍应使用 parse_battle_screenshots（确定性 OCR，数值更可靠）。

---

## Tool: begin_task

**Description**: Mark the start of a multi-turn tool-based subtask (gacha, battle speed-check) and open a fold window. It also persists scoped TaskState (goal, explicit constraints and pending items). Finalization can fold the legacy conversation view; raw scoped history is stored separately. Do not treat the fold as deletion of all source data.

**When to use**: Exactly once, at the beginning of a tool task that REQUIRES a setup/clarifying question before execution (e.g. first gacha request → ask 动画 or 直接看结果; speed-check → ask 轻量 or 全量模式). Do NOT call it for tasks that need no clarification, and do NOT call it on follow-up repetitions ("再来一次" — the window is already closed).

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "goal": {
      "type": "string",
      "description": "子任务目标的简短描述，如「十连抽卡」「战斗截图测速」"
    },
    "constraints": {"type": "array", "items": {"type": "string"}, "description": "用户明确要求；不能推断授权"},
    "pending": {"type": "array", "items": {"type": "string"}, "description": "尚未完成的步骤或待澄清问题"}
  },
  "required": ["goal"]
}
```

**Workflow**:
1. Call `begin_task` → 2. Ask the setup question → 3. On the user's reply, run the real tools → 4. Present the result → 5. Call `finalize_subtask`.

---

## Tool: finalize_subtask

**Description**: Close a subtask opened by `begin_task` and submit its structured result. It updates scoped TaskState and produces a compact legacy-view record. Provided fields are logged; this does not guarantee that every raw tool result is stored in the record. Preserve real source references and unfinished items.

**When to use**: MANDATORY after completing a multi-turn tool task — once the final result has been presented to the user (gacha results shown, speed value computed via `calculate_speed`, ...). Fill `result` with a 1-3 sentence summary of the final outcome (the user already saw the full detail in chat), `params` with the key parameters actually used (卡池/次数/测速模式…), and `follow_ups` with any unfinished items or suggestions.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "goal": {"type": "string", "description": "子任务目标"},
    "result": {"type": "string", "description": "最终结果的精炼概括（1-3 句）"},
    "tool": {"type": "string", "description": "主要使用的工具名，如 gacha_pull / parse_battle_screenshots"},
    "params": {"type": "object", "description": "关键参数/约束，如 {pool_type, count, mode}"},
    "refs": {"type": "array", "items": {"type": "string"}, "description": "引用的角色名/文件路径/会话名等"},
    "status": {"type": "string", "enum": ["success", "partial", "failed"], "default": "success"},
    "failure": {"type": "string", "description": "失败类型（仅 status=failed 时填写）"},
    "follow_ups": {"type": "array", "items": {"type": "string"}, "description": "未完成事项或后续建议"}
  },
  "required": ["goal", "result"]
}
```

**Verification**: `status` reports the task outcome; it does not publish or validate an experience. Use `partial` or `failed` when appropriate and state what remains unknown in result/follow_ups. `reported_complete` is not independent verification. Do not pass invented verification fields or evidence IDs; use only the actual tool schema.

**Note**: Even without a prior `begin_task` (or if its 15-minute window expired), calling this tool still archives the record and folds the current turn — only the setup-turn removal is skipped. For tool-heavy turns where you forgot to call it, the system auto-compresses long results into a degraded record anyway, but explicit finalization always produces the better record.

---

## Tool: recall_search_result

**Description**: Retrieve the complete archived result of a previous `search_web` or `web_fetch` call by its archive id. Archives are kept for 7 days and are strictly per-user — you can only recall archives created by the current user's own tool calls.

**When to use**:
- Earlier search/fetch results were folded or compressed out of context, and you need their URLs, snippets or page text again
- A `finalize_subtask` record's `refs` contain an archive id you now need to expand
- Prefer this over re-searching when the archived content is what you already triaged; re-search instead when freshness matters (the recall output shows the archive age)

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "archive_id": {
      "type": "string",
      "description": "存档 id（12位十六进制，来自 search_web/web_fetch 返回末尾的 [存档] 行）"
    }
  },
  "required": ["archive_id"]
}
```

**Note**: The output header carries the archive timestamp and age in hours. For time-sensitive topics (news, prices, weather), weigh the age before reusing archived content — when in doubt, run a fresh `search_web`. If the id is invalid, expired, or belongs to another user, the tool says so; fall back to re-searching.

---

## Tool: recall_memory

**Description**: Retrieve facts and historical excerpts in the current trusted user/platform/bot/channel/persona/session scope. A LONG index is not required. This tool is read-only: it does not correct, delete, migrate or publish memories, and it does not retrieve P4 cases.

**When to use**:
- The user references an earlier agreement or event and the current context lacks details.
- A visible memory/fragment ID needs to be expanded, or a more specific topic may recover relevant history.
- Prefer checking available history before asking the user to repeat it, but do not cross scope boundaries when nothing matches.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "query": {"type": "string", "description": "完整记忆/片段 ID，或内容主题关键词"}
  },
  "required": ["query"]
}
```

**Result limits**: The scoped path returns up to 8 facts and 4 historical fragments; each fragment can be clipped to 2000 characters. Matching uses ID or keywords, not an assurance of semantic completeness. Do not promise ID-prefix lookup or complete raw snapshots. Legacy unscoped compatibility may still return LONG snapshots.

**Interpretation**: Distinguish current fact versions from historical or imported text. Old values, candidate observations and role-play are not automatically current reality. On no match, say “当前范围未找到”; refine the query or ask for missing context. Do not read old database/files to bypass this result.

---

## Tool: recall_asset

**Description**: If available in this turn’s tool list, recall an image/voice memory for the current user and character by keyword. Legacy assets lack group authorization metadata; group calls are refused. A missing original may leave only a text description, so do not promise successful re-sending until the tool reports it.

**Parameters**:
```json
{
  "type": "object",
  "properties": {"query": {"type": "string", "description": "要找回的图片或语音关键词"}},
  "required": ["query"]
}
```

Asset storage is separate from new fact memory. `/记忆 删除` or `/记忆 清空 确认` does not erase all audiovisual files.

## Task experience boundary

P4 candidates, review, publication, rollback and mode controls are managed by trusted runtime/operator code, not callable model tools. Only use a `历史任务经验 [case_id@revision]` block actually supplied this turn. Its steps are conditional historical guidance; current user constraints, permissions and live schemas prevail. Do not invent a `recall_experience` or publication tool, run an operator CLI, or equate tool success with independent task verification.

---

## Tool: story_search

查询当前来源人格绑定的原作资料库。注册表 `config/story_kb_registry.json` 控制作品与能力；委派继承来源人格。黑塔与博识尊使用 HSR；独立 assistant 与 rubi 保留 Ark。不能通过参数切库，缺库不回退其他作品。

用于剧情、人物经历、世界观、台词原文或解释的问题。参数 `query` 为完整检索问题，保留实体、任务名、现在/当时和原文要求；追问补全当前会话的对象。`limit` 为 1–8，默认 4。

HSR 结果包括中文资料、来源、条件、目标时间和覆盖状态；状态卡属于转述，不能冒充原文，也不证明后续无变化。Ark 可能返回英文对白，按用户语言转述。查不到可以改写一次，但不能丢掉时间条件再把旧结果当现状。

角色直接自然作答，原文保留说话者和出处；不要向用户复述内部字段、规则或流水。不将所有证据当成角色亲历，不捏造获知渠道。没有足够证据就说明可确认的范围。

---

## Tool: get_changelog

**Description**: Query the bot's own update records / changelog (更新记录 / 更新日志). Returns the most recent `count` entries (default 3, max 20) as structured plain text — each entry has a version, a date, and a list of typed change items (新增/修复/优化/调整/移除). The data is maintained by the admin through the WebUI 更新日志 page and read fresh from disk on every call, so it is always current. This is the bot's OWN changelog — not a game's or any third-party software's release notes.

**When to use**: When the user asks what the bot itself has updated recently. Keywords: 更新日志, 更新记录, 最近有什么更新, 有哪些新功能, 这版更新了什么, 机器人升级了什么, changelog, what's new. Do NOT use it for game/third-party version questions — use `search_web` for those.

**Parameters**:
```json
{
  "type": "object",
  "properties": {
    "count": {
      "type": "integer",
      "description": "返回最近多少条更新记录，默认3，最多20",
      "default": 3
    }
  },
  "required": []
}
```

**Note**: The `/更新日志 [d]`, `/update record [d]` and `/changelog [d]` slash commands also trigger this feature directly without going through the agent (zero token cost). The tool is for natural-language requests like "最近有什么更新". Summarize the returned entries in your reply; the text is already user-ready plain text.


---

## Tool: survey_status

**Description**: Read-only snapshot of the current user's Ark Re:Code anniversary survey task: draft id/title, answered and skipped counts, submission state, group time window, and whether real submission is enabled. It never modifies answers, cancels, or submits.

**When to use**: The user asks "问卷填到哪了", "还差什么", "提交成功了吗", "还有草稿吗", or otherwise asks about survey progress/status.

**Parameters**:
```json
{"type": "object", "properties": {}, "required": []}
```

**Safety**: owner-scoped. In a group, another member's draft is never returned. Real submission still requires the user's explicit `/确认提交`; this tool has no side effects.
