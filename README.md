# QQBot Agent

基于 **NoneBot2** 构建的智能 QQ 机器人，采用 **LLM Agent 架构**（Think → Act → Observe → Respond），支持工具调用、用户画像、三层长期记忆与角色养成。

**双协议渠道**支持 NapCat / OneBot V11（QQ 号）和 QQ 官方机器人 API（openid）。两条渠道共用消息处理逻辑，身份和权限名单独立。星陨计划与星穹铁道可分实例运行，工具、剧情库和群配置按实例生效。

[命令速查](QQBot/agent/config/HELP.md) · [功能一览](QQBot/agent/config/FEATURES.md) · [群公告与入群欢迎](#群公告与入群欢迎) · [智能体配置](#智能体配置) · [MCP 工具服务](QQBot/DOCUMENTATION.md#mcp-info)

## 特性

- **智能体架构** — Markdown 配置驱动，OpenAI 兼容 Function Calling，最多 20 轮工具调用
- **多模型路由** — 轻量 FLASH 模型处理简单任务，强力 REASONING 模型处理复杂推理，MULTIMODAL 模型理解图片，AUDIO 模型分析语音，OCR 模型识别战斗截图，IMAGE_GEN / TTS 模型负责画图与语音合成
- **直连识图（Direct Vision）** — 模型段开启 `supports_vision` 后，本轮上传/引用的图片以 `image_url` content part 直接进主模型（最长边 1568px、GIF 取首帧、≤4 张/轮、编码后 ≤5MB），不再绕道视觉模型
- **双平面路由** — 角色人格下，闲聊由角色本人回应；搜索/计算/文件等任务委派给任务面（agent-as-tool：隔离上下文、按角色过滤工具、单层嵌套防递归），结果再由角色口吻转述
- **角色养成（羁绊）** — 好感度 10 级（只涨不掉）+ 心情值（随时间回归基线）+ 陪伴统计；送礼、戳一戳、称呼演化、随等级解锁角色档案；剧情场景分幕演绎与纪念卡；久别重逢与相识 30/100/365 天里程碑
- **自创角色（UGC）** — `/创建角色` 访谈式创作（姓名/性格/语气/外观/初始羁绊），可设参考立绘与声纹，保存为仅自己可见的角色卡，`/人格切换` 后即可养成
- **影音生成与记忆** — Lv4 起可要图、Lv5 起可要语音，形象与声线保持一致；生成的图/语音落「资产卡」（文本卡是本体、二进制是可淘汰缓存），支持按记忆召回、事件蒸馏与 LRU 淘汰
- **原作剧情知识库** — 本地 SQLite/FTS5 语料（约 5 万句对白，中英 bigram 索引 + RRF 重排），角色扮演时按人格白名单注入相关剧情，也可由 `story_search` 工具主动检索
- **官方渠道主动互动** — 仅在官方单聊：**角色信箱**每日 10:00–22:00 发一封「信封」摘要（沉默 ≥24h 且羁绊 Lv≥5 的角色各写一句 ≤60 字留言，markdown + 展开按钮，失败逐档降级纯文本；`/邮件` 回看，信件保留 28 天）、Lv7+ 偶发主动发图/发语音；两类主动消息同日互斥不双发，发送经令牌桶限速（c2c 10 条/秒），用户点「拒收」自动停发（`C2C_MSG_REJECT`/`RECEIVE` 事件驱动）；管理员可在面板邮件管理页勾选用户发送**系统邮件**或撤回信件（拒收用户自动发送失败不入账）
- **官方渠道原生渲染** — 仅在 QQ 官方路由（OneBot 恒纯文本）：unified 人格回复与 `/帮助`/`/兑换码` 走原生 markdown（msg_type=2）；消息按钮（指令按钮替用户打字 + 回调按钮毫秒级本地操作，如会话列表/删除），不支持时自动降级为纯文本命令清单；**流式消息**（仅单聊）让工具进度「⏳ …」与回答逐字上屏（替代「输入中状态」），开流失败/中途断裂自动回退缓冲全文，内容不丢。三者各有熔断器 + 热读开关（`QQ_OFFICIAL_MARKDOWN` / `QQ_OFFICIAL_BUTTONS` / `QQ_OFFICIAL_STREAM`）
- **特殊会话** — 每用户至多 10/3/1 个（按角色），快照+增量双层存储，读时分层截断适配模型上下文窗口；`/压缩会话` 可将长会话早期历史浓缩为摘要（≥85% 窗口时人格化主动建议，≥95% 紧急截断保护）；**剧情/角色创作会话豁免此配额**（剧情完结自动封档、可回看，总量上限 `MAX_SCENE_ARCHIVES`，默认 20）
- **用户工作区** — 每用户独立文件空间，配额管理（3 级策略），跨会话隔离
- **独立群会话** — 群内共享上下文，默认仅响应 @ 或回复机器人。可配置有限跟随、自然参与和安静时段
- **群聊养成** — 群签到、群币与好感、收藏抽卡、群榜、个人主页与徽章墙。支持参考图生图、预览确认和本人回执查询
- **自托管搜索** — SearXNG 聚合搜索 + `web_fetch` 直接抓取网页（搜索无结果时的 fallback）；完整结果自动存档（7 天/每用户 50 条），上下文折叠后可经 `recall_search_result` 按 id 取回，无需重搜
- **代码执行** — 三层安全隔离（模式匹配 + `python3 -I` 隔离 + 资源限制，分级限制：管理员 60s，会员 15s；输出上限统一 16KB）
- **文件与分享卡片** — 私聊在个人工作区内阅读文件。群聊可读本次上传或引用的文本和 PDF，按序号看图，解析 B 站分享卡片
- **图片搜索** — `/搜图` 支持按描述搜索、Pixiv 筛选和审核后投递。需打码的图片按区域遮挡，保留区域之间的画面，成图复检通过后才发送。`/图片进度` 可查进度
- **找图反查** — `/找图`（别名 `/找源` `/找作者`）以图找出处：SauceNAO/IQDB/ascii2d 反查画作出处与画师/社交账号、trace.moe 认番剧作品与集数、**Google Lens**（无头 Chrome 裸 CDP + 代理上传，/goto 卡片解链）反查真人/coser 社交账号；**同名共识**（名字在 ≥2 条命中出现，或高相似度+作者主页链接，或 Lens 作者主页单独命中才采纳）过滤低置信账号，pixiv 标注「画师（非 coser 本人）」；配额（20/人/天、100/全服/天、30s 冷却）+ 同图 30 天缓存。HTTP 引擎直传无需图床；Lens 连续被拦截（验证码/静默限制）自动熔断 10 分钟。热读开关 `FIND_SOURCE_ENABLED` / `FIND_SOURCE_LENS` / `FIND_SOURCE_LENS_COOKIE`（可选真人 cookie 注入）
- **璐茜玛（Lucima）星陨账号工具** — `/璐茜玛`（别名 `/璐西玛` `/露西玛` `/lucima`）命令族在智能体之前拦截（priority=0，零 token）：扫码绑定（二维码 5 分钟 + 网页 8 位核对码，密码只在网页填写；临时授权 15 分钟，「记住登录」Fernet 加密保存 30 天）、九宫格大厅（每会话最多 5 个账号槽）、签到/领邮件/领基地/兑换、进阶任务（派遣/成就/佣兵团/免费招募/装备筛选）、长任务（活动推进/虚构深渊/批量购买/秘密商店与星源商店刷新，命中装备按档确认购买）与每日托管（北京时间定时，14 类任务）；任务完成回传文字 + PNG 回执（短任务 1 小时 / 长任务 24 小时内可取回）。自然语言经 5 个智能体工具（`lucima_manual` / `lucima_rewards` / `lucima_account` / `lucima_query` / `lucima_long`）**只准备待确认卡、不直接执行**，由发起人在原会话 5 分钟内点按钮或发编号命令确认；群聊按成员隔离、回执发回原群。独立桥接进程 `python -m lucima_bridge`（127.0.0.1:8092，全站单执行槽 + 5 条队列），`LUCIMA_INTERNAL_TOKEN` 未配置时整族静默关闭。部署与完整命令见 [LUCIMA.md](LUCIMA.md)
- **公开站人格试聊** — `bot.oneweblog.cn/try/` 访客自带 DeepSeek / OpenAI 的模型 ID 与 API Key，先「测试连接」（复用面板的最小真实探测 + 对话响应校验）再与 4 个内置人格（助手 Roxy / 角色 Roxy / 露比 / 大黑塔）纯文字试聊；验证票据 HMAC 签名 30 分钟有效，密钥与对话只留在当前页面、服务端按请求转发（可能按服务商规则计费）；无工具/记忆/QQ 能力。独立进程 `public_try.py`（127.0.0.1:8093），nginx 限流 10 次/分钟
- **用户系统** — 三层记忆引擎（SHORT / MEDIUM / LONG，`TieredMemory`）+ LLM 驱动用户画像提取（含确定性事实过滤 `fact_filter`）
- **Web 管理面板** — FastAPI 后台（`webui/`）：进程管理、配置热编辑（提示词/人格/.env/模型结构化表单+API 可用性探测）、记忆/画像编辑（与 bot 内存缓存 mtime 一致性校验）、**角色管理（用户自创角色的 card.md / meta.json 分区编辑 + 静态体检 + 版本回滚 + 立绘上传 + 注入预览）**、Wiki 别名管理（详情列表合并解包数据中 wiki 未收录的新角色，待补录含官方名占用冲突一键拆分）、Token 用量看板、反馈处理、更新记录/公告编辑与双渠道群发、**邮件管理（用户信箱只读查看 + 勾选发送系统邮件 + 信件撤回，经文件队列由 bot 执行回写状态）**、Playground、**模型广场**（百炼 token plan 全模型直连测试：文本/推理/视觉/决策对话 SSE 流式 + 图像/视频生成 + 语音识别/合成，临时 API key 内存槽 + 零成本校验，内置模型目录可面板增删改，详见 [docs/model-plaza.md](docs/model-plaza.md)）
- **更新记录与公告** — 结构化更新日志（版本/日期/分类变更条目），用户经 `/更新日志 [d]`、`/update record [d]` 或自然语言查询；管理员在面板编辑**更新记录**与**自由公告**，并可双渠道群发（OneBot 群 + QQ 官方群，图片卡片/markdown 呈现，官方群按登记表预检、退群自动标记）；更新内容自动同步到公开使用站点 `bot.oneweblog.cn`（使用说明+演示+人格试聊+Lucima 使用手册）
- **游戏工具** — 角色与羁绊资料、觉醒技能、效果反查、社区评级、活动剧情、团战截图测速与乱速概率。璐茜玛支持装备适配、换装比较和版本排障
- **地图服务** — 地址↔坐标转换、实时天气、POI搜索、路线规划（高德地图）
- **群管理** — 按群管理抽卡、图片、语音、群币、好感和榜单。WebUI 可分别控制[群公告读取与入群欢迎](#群公告与入群欢迎)，编辑并预览欢迎模板
- **人格切换** — 内置人格（助手 Roxy / 角色 Roxy / 露比）+ 用户自创角色；人格绑定在**会话**上（特殊会话各自记住自己的人格，切换会话自动切换人格），并支持用户级与群级默认（`/toggle personality`）；切换后可选择保留历史或清空上下文
- **安全设计** — 工作区隔离、路径验证防穿越、Git URL 注入防护；两条渠道各自的身份表（QQ 号 / openid）与私密数据隔离

## 技术栈

| 层 | 技术 |
|---|---|
| QQ 协议 | NapCat (NT QQ, OneBot V11) + QQ 官方机器人 API（`nonebot-adapter-qq`） |
| 机器人框架 | NoneBot2 + FastAPI |
| 协议适配 | OneBot V11（反向 WebSocket，QQ 号身份）/ QQ 官方（WebSocket 网关，openid 身份） |
| AI 后端 | OpenAI 兼容接口：REASONING / FLASH / MULTIMODAL / AUDIO / OCR 五段路由；IMAGE_GEN / TTS 走 DashScope 原生接口 |
| 图像与语音生成 | DashScope `qwen-image`（文生图/图生图）+ `qwen-audio-tts`（TTS，支持声纹） |
| 剧情检索 | SQLite + FTS5（bigram 中文索引 + BM25/RRF），离线构建于 `scripts/build_story_kb.py` |
| 搜索引擎 | SearXNG (Docker 自托管) |
| 管理面板 | FastAPI + Jinja2 模板（`webui/`，独立进程，scrypt 登录） |
| 运行时 | Python 3.12+ |

## 快速开始

### 前置条件

- Ubuntu 22.04+ / Debian 12+（其他 Linux 发行版需手动安装依赖）
- Python 3.12+
- Docker（用于 SearXNG 搜索服务）
- QQ 账号

### 1. 克隆项目

```bash
git clone <repo-url>
cd QQBotAgent
```

### 2. 一键安装

```bash
bash setup.sh
```

脚本会自动完成：系统依赖安装 → Python 虚拟环境创建 → pip 包安装 → `.env` 模板创建 → SearXNG 容器启动。

### 3. 配置密钥

`QQBot/.env.example` 是 `.env` 的**说明文档 + 模板**（逐行注释每个变量）。首次配置直接复制并填写：

```bash
cp QQBot/.env.example QQBot/.env
```

核心配置项：

```ini
# ── NoneBot 服务 ──
DRIVER=~fastapi+~httpx+~websockets   # 官方渠道需要 httpx + websockets
HOST=0.0.0.0
PORT=8081

# ── OneBot / NapCat 渠道 ──
ONEBOT_ACCESS_TOKEN=你的Token        # 与 NapCat WebUI 中的 Token 一致
COMMAND_START=["/", ""]
COMMAND_SEP=[" "]

# ── QQ 官方机器人渠道（可选，与 OneBot 并存）──
# QQ_BOTS=[{"id":"appid","secret":"secret","use_websocket":true,"intent":{"c2c_group_at_messages":true}}]
# 需要入群欢迎时，在已有 intent 内增加 "group_members":true，保留其他订阅。

# ── 权限（两条渠道各自独立名单）──
SUPERUSERS=["管理员的QQ号1","管理员的QQ号2"]
VIP_USERS=["VIP用户的QQ号1"]
# QQ_OFFICIAL_SUPERUSERS=["openid1"]   # 官方渠道管理员（openid）
# QQ_OFFICIAL_VIP_USERS=["openid2"]

# ── 模型凭据（models_settings.json 留空时回退）──
DEEPSEEK_API_KEY=sk-xxxxxxxx
DEEPSEEK_API_BASE=https://api.deepseek.com
AMAP_API_KEY=你的高德Key              # 可选，地图/天气工具

# ── 数据与工作区 ──
USER_DATA_ROOT=/path/to/store/users/data           # 用户数据根目录
# STORY_KB_DIR=...        # 原作剧情库（默认 $USER_DATA_ROOT/story_kb）
# CHARACTERS_DIR=...      # UGC 角色卡（生产建议与 USER_DATA_ROOT 同盘）
# BONDS_DIR=... / MEMORY_DIR=... / ASSETS_DIR=...
MAX_SPECIAL_SESSIONS=3                 # 默认值，实际按角色（10/3/1）
USER_WORKSPACE_QUOTA_MB=500            # 默认值，实际按角色（2GB/500MB/100MB）

# ── 性能 / 可选服务 ──
BUFF_DETECTOR_WORKERS=2                # 团战测速 buff 图标匹配并行线程数
# SEARXNG_ENDPOINT=http://localhost:8082
# NAPCAT_HTTP_BASE=http://127.0.0.1:6099
# BOT_PUBLIC_SITE_URL=https://bot.oneweblog.cn   # 更新公告里的指路短链

# ── 兑换码自动源（可选，默认关闭）──
# REDEEM_CODE_X=on                     # X 官方推文自动更新（SearXNG 发现 + syndication 抓取，
#                                      #   需 REDEEM_CODE_PROXY 可达 X；详见 .env.example）
# REDEEM_CODE_PROXY=http://127.0.0.1:1081

# ── Lucima 桥接（可选，部署见 LUCIMA.md）──
# LUCIMA_INTERNAL_TOKEN=...            # 与桥接服务共用的接口密钥；未设置时 /璐茜玛 命令族与智能体工具静默关闭
# LUCIMA_INTERNAL_URL=http://127.0.0.1:8092   # 桥接私有地址（默认值）
```

> 完整清单（含兑换码抓取代理、`web_fetch` 反爬浏览器、`WIKI_PROXY` 等可选段）见 `QQBot/.env.example` 的逐行注释。

**多模型配置（可选）**：编辑 `QQBot/config/models_settings.json` 配置各模型（REASONING/FLASH/MULTIMODAL/AUDIO/OCR），留空则回退到 `.env` 的 DeepSeek 默认配置。参考 `QQBot/config/models_settings_example.json` 格式。也可在 Web 管理面板「配置热管理 → 模型」中用结构化表单逐段编辑：保存前会以最小真实调用探测 API 可用性（仅验证通过的配置才落盘），保存后 bot 约 10 秒内自动热重载，无需重启。

### 4. 安装 NapCat（QQ 协议适配）

```bash
bash napcat.sh --docker n
```

或参考 [NapCat 官方文档](https://github.com/NapNeko/NapCatQQ) 手动安装。

**关键配置**：在 NapCat WebUI（`http://localhost:6099`）中设置：
- 反向 WebSocket 地址：`ws://127.0.0.1:8081/onebot/v11/ws`
- Access Token：与 `.env` 中的 `ONEBOT_ACCESS_TOKEN` 一致

### 5. 启动

```bash
bash start.sh
```

启动后：
- NoneBot API：`http://localhost:8081`
- SearXNG 搜索：`http://localhost:8082`
- NapCat WebUI：`http://localhost:6099`

### 6. 验证

私聊发送 `/status` 检查运行状态，再发 `/帮助` 查看命令。群聊中 @ 机器人发送 `/群状态` 或 `/群帮助`。群内 `/status` 是 `/群状态` 的别名。

**官方渠道**（如已配置 `QQ_BOTS`）：把机器人添加到群或发起单聊后发 `/status`，并观察日志里的 `[qq_official] c2c message / group message` 行；WebUI 仪表盘的「QQ 官方路由」卡片会显示连接状态与消息计数。

### QQ 命令一览

私聊直接发送命令。群里先 @ 机器人或回复机器人，以 `/群帮助` 和 `/群帮助 养成` 为准。私聊的特殊会话、个人工作区和角色信箱在群中不可用。

**会话管理**

| 命令 | 说明 |
|------|------|
| `/新会话 [名称]` | 创建特殊会话 (留空由 LLM 自动命名)；创建时快照当前生效人格，绑定到该会话 |
| `/切换会话 <名称>` | 切换到指定会话（自动切换到该会话绑定的人格，系统发提示消息） |
| `/会话列表` 或 `/会话` | 列出所有特殊会话（普通会话 / 剧情归档 / 角色创作分组，含消息数、绑定人格与封档状态；绑定失效显示「已失效→跟随默认」） |
| `/重命名会话 <旧名> <新名>` | 重命名会话 |
| `/删除会话 <名称>` | 删除指定会话（回复「确认删除 <名称>」二次确认，60 秒内有效；删除前会列出将被清理的关联文件） |
| `/压缩会话` | 将当前特殊会话早期历史浓缩为结构化摘要，仅保留最近 10 条原文（回复「确认压缩会话」二次确认，60 秒内有效；仅私聊；剧情归档/角色创作会话不支持；上下文达模型窗口 85% 时机器人会以人格口吻主动建议，95% 触发紧急截断保护） |
| `/保存为会话 [名称]` | 将当前临时对话保存为特殊会话（同样快照当前人格绑定到新会话） |
| `/结束会话` 或 `/退出特殊会话` 或 `/退出会话` 或 `/临时会话` | 退出特殊会话，回到临时模式（提示回落后的人格）；剧情中途退出保留进度、可 `/剧情 <同标题>` 恢复，已完结剧情退出即封档 |
| `/帮助` 或 `/help` 或 `/命令` | 私聊显示命令速查，群聊显示本群命令 |

**人格切换**

| 命令 | 说明 |
|------|------|
| `/personality` 或 `/人格切换` | 查看当前人格、生效来源（剧情钉住/剧情归档/会话绑定/个人设置/群默认/全局默认）与可用人格列表 |
| `/personality <名称>` 或 `/人格切换 <名称>` | 切换人格（支持模糊匹配，如「露比」「Rubi」）；切换后会追问**保留历史**还是**清空上下文**。**特殊会话内只改本会话的绑定**（你的默认人格不变）；临时会话内则修改用户默认；剧情/角色创作会话内拒绝切换 |
| `/人格切换 <名称> --全局` | 逃生门：在特殊会话内修改**用户默认人格**（会话绑定不动，退出本会话后生效） |
| `/toggle personality <名称>` | **仅超级用户 + 群聊**：把该人格设为「本群默认人格」 |
| `/toggle personality 默认` | 清除本群默认人格，回落到全局默认 |

**角色养成（羁绊）**（仅 `split` 模式角色人格下生效；数据按 用户 × 角色 隔离）

| 命令 | 说明 |
|------|------|
| `/好感度`、`#好感度` 或 `/bond` | 查看等级/称号/心情/陪伴统计（零 token） |
| `/剧情` | 列出当前角色的剧情场景（Lv 解锁与完成状态） |
| `/剧情 <标题>` | 进入该剧情场景（**仅私聊**；**不占特殊会话配额**，`/结束会话` 中途退出保留进度、再发 `/剧情 <同标题>` 可恢复；走到结局自动封档、`/切换会话` 回看） |
| `/设好感 <1-10>` | 把**你与当前角色**的羁绊等级直接设为指定值（可升可降，只作用于本人） |
| `/创建角色` | 访谈式自创角色（姓名/性格/语气/外观/初始羁绊 Lv1–5）；**不占特殊会话配额**，中途退出后再发 `/创建角色` 可恢复访谈，创建成功后该会话自动删除 |
| `/删除角色 [名称]` | 不带名称列出你的自创角色；带名称删除（回复「确认删除角色 <名称>」二次确认）；删除时解除用户默认/群默认对该角色的引用（提示「已解除 N 处」），会话内绑定失效自动回落，好感数据保留 |
| `/设形象 [角色名]` | 把图片设为自创角色的参考立绘（`/形象` 查看、`/清除形象` 撤销；内置人格仅管理员可改） |
| `/邮件` | 查看角色信箱（**仅官方单聊**）：不带参数列出信件（分页，`●` 为未读，系统邮件带【系统】前缀）、列表附逐封展开、上一页/下一页及刷新按钮；`下一页`/`上一页`/`p2` 翻页、`MM-DD` 按日期查看（支持 `MM-DD p2`）、信件编号看全文并标记已读；面板删除过的信件显示「已被撤回」（零 token，不带免责尾） |

**群聊常用命令**

| 命令 | 用途 | 可用范围 |
|---|---|---|
| `/群状态`、`/群帮助`、`/群帮助 养成` | 查询本群设置与命令 | 群成员 |
| `/群公告`、`/群公告 最新`、`/群公告 活动` | 查看本群公告，查最新或搜索正文 | 开启读取的群 |
| `/群签到`、`/群好感`、`/抽卡`、`/十连抽`、`/群榜` | 签到、养成、收藏和排名 | 按本群功能开关 |
| `/主页`、`/主页编辑`、`/收藏`、`/生图` | 查看或编辑展示内容，预览生图 | 按本群功能和个人配额 |
| `/群面板` 或 `/toggle` | 管理参与模式、接收范围和功能开关 | 群主、群管理员、机器人管理员 |
| `/群欢迎 状态`、`/群欢迎 开`、`/群欢迎 模板 欢迎{人数}位新朋友！` | 设置本群自动欢迎，详见[配置说明](#群公告与入群欢迎) | 同上 |
| `/群人格 <内置名或默认>` | 切换本群人格 | 机器人管理员 |
| `/取消` 或 `/结束` | 取消自己的当前任务，管理员可取消本群当前任务 | 群成员 |

**游戏工具**（直接返回，零 token，不经智能体）

| 命令 | 说明 |
|------|------|
| `/兑换码` 或 `/redeem-code` | 查询当前有效游戏兑换码（含 7 天内刚过期；自动刷新，逐条单发方便复制） |
| `/长期兑换码` | 查询长期有效（无过期时间）的兑换码 |
| `/角色详情 <名称>` | 查询角色详情，渲染卡片图片返回（如 `/角色详情 夏妮`） |
| `/羁绊详情 <名称>` | 查询羁绊详情，渲染卡片图片返回（如 `/羁绊详情 驰骋的快感`） |
| `/刷新角色数据` | **仅管理员**：强制后台刷新角色/羁绊数据库（抓取+翻译+图片下载+卡片重渲染） |

群里也可直接提问。例如“哪些技能同时有净化和加速？”“这个角色觉醒后技能怎么变？”“上个月上线了哪些活动剧情？”团战测速请附战斗截图并说明己方参考角色和速度。默认先看估速简报，可追问“详情”查看依据。

**找图反查**（直接返回，零 token，不经智能体；私聊与群聊均可用，群聊需 @机器人，配额共用）

| 命令 | 说明 |
|------|------|
| `/找图` 或 `/找源` 或 `/找作者` | 图片 + 命令一起发（或引用那张图再发命令，或 `/找图 <图片URL>`）反查出处：二次元画作/插画的出处与画师账号（SauceNAO/IQDB/ascii2d）、番剧截图的作品与集数（trace.moe）、真人/coser 社交账号（Google Lens 视觉匹配）；同名共识过滤低置信账号。每人 20 次/天、全服 100 次/天、30 秒冷却，同图 30 天内重查走缓存。图片最大 20MB，大图自动压缩后再送引擎（不影响匹配精度）。⚠️ 图片会上传第三方引擎（含 Google Lens），勿发隐私图。热读开关 `FIND_SOURCE_ENABLED`（默认 on）、`FIND_SOURCE_LENS`（默认 on） |
| `/找图帮助` | 查看找图用法、限额与第三方上传告知 |

也可以直接发一张图。私聊发图，或在群里 @ 机器人发图后，可以直接说「查这张图的来源」，群里请回复机器人或 @ 它，无须额外确认。带图直接说「帮我查这张图的出处」也可以。自然语言找图与命令共用配额和缓存。Lens 可在同一会话补查完全匹配，回复区分同图页面和待核实线索。智能体可以在同一轮按候选页做有限复查。结果保留五分钟，在同一会话可继续问「帮我查那个账号」或「继续查原帖」。续查有 20 秒预算，最多读取两个候选页面。

**璐茜玛（Lucima 星陨账号工具）**（命令在智能体之前执行，零 token；私聊直接发，群聊先 @机器人；需部署桥接服务并配置 `LUCIMA_INTERNAL_TOKEN`，详见 [LUCIMA.md](LUCIMA.md)）

| 命令 | 说明 |
|------|------|
| `/璐茜玛`（别名 `/璐西玛` `/露西玛` `/lucima`） | 打开九宫格大厅（基本信息/自动任务/主动任务/佣兵团/工具箱/运行日志/退出账号/切换明暗/切换账号）；官方渠道显示原生按钮，OneBot 显示文字命令 |
| `/lucima 使用手册` | 返回概览 + 完整版网页手册入口（阅读无需授权）；智能体也可按章节查阅回答用法问题 |
| `/璐茜玛 登录` | 扫码绑定：二维码/链接 5 分钟有效，发起人在原会话发网页显示的 `/璐茜玛 确认 <8位核对码>`；账号密码只在网页填写。临时授权 15 分钟，勾选「记住登录」加密保存 30 天 |
| `/璐茜玛 签到` / `领邮件` / `领基地` / `兑换 <兑换码>` | 为当前绑定的星陨游戏账号签到、领取奖励或兑换，按确认卡执行。QQ 群养成的群币和好感经验用 `/群签到` 领取。公开兑换码用 `/兑换码` 查询 |
| `/璐茜玛 图鉴 <角色名>` | 读取内置星陨角色图鉴，无需登录 |
| `/璐茜玛 进阶` | 派遣/成就/佣兵团/免费招募/关卡查询/装备筛选入口（`领派遣` `领成就` `团签到` `团周奖` `捐赠金币` `捐赠证明` `免费招募` `讨伐关卡` `元素关卡` `筛装备 [套装名]`） |
| `/璐茜玛 推荐装备 85 戒指`、`/璐茜玛 装备推荐 <短码> 换装` | 先查询背包装备短码，再比较换装收益。其他维度包括综合、利用率和适配 |
| `/lucima 使用手册` | 获取网页版使用手册入口 |
| `/璐茜玛 长任务` | 活动推进（≤3 关）/虚构深渊（单层）/批量购买（1–5 档）/秘密商店刷新（1–200 次，免费或钻石 3/次，按金币价自动购买契约芯片，可 `目标=…` 指定）/星源商店刷新（免费，命中装备每件 5 彩虹星源确认购买）；`长任务查询 活动\|深渊\|商店` 免登录查报价 |
| `/璐茜玛 托管 <任务> <HH:MM>` | 每日托管（北京时间，需「记住登录」，逐项确认）；`托管状态` / `停止托管` 查询与撤销 |
| `/璐茜玛 状态` / `取消` / `回执 [编号]` | 全站单执行槽 + 5 条队列、每身份 1 项待处理；短任务回执 1 小时、长任务/托管回执 24 小时内可取回（PNG 凭证） |
| `/璐茜玛 添加账号` / `切换账号 <1-5>` / `退出账号 确认` / `解绑` | 每会话最多 5 个账号槽；同一游戏账号全站只能占一个槽，换群/转私聊先在原会话解绑；解绑删除绑定与保存的授权 |

也可以直接用自然语言：私聊直接说、群聊 @机器人或引用回复机器人。问「璐茜玛能做什么」「秘密商店怎么刷」会直接解释；说「帮我领星陨邮件」「用钻石刷秘密商店 90 次」会收到**待确认卡**（5 分钟有效，绑定发起人/原会话/当前账号），点「确认执行」或发送卡上 `/璐茜玛 执行 <编号>` 才真正执行；只说「确认」不会批准。两个商店命中装备后在原会话发装备摘要 + 购买按钮（`购买命中 <回执编号> <档位>` / `确认命中 <回执编号>`，5 分钟内仅发起人可操作）。

仅询问装备适合谁时，直接发送面板图或属性即可，无需绑定账号或提供短码。遇到报错、功能入口缺失或更新异常时，提供平台、版本号、下载渠道及脱敏报错。比较升级差异时请给出两个版本。璐茜玛排障只读资料，每轮最多 1 次，每位用户每小时最多 5 次，需启用 `support` 服务。

**其他**

| 命令 | 说明 |
|------|------|
| `/clear` 或 `清除上下文` 或 `新对话` | 清理工作上下文与任务状态，保留长期事实和人格绑定 |
| `/status` | 私聊查看运行状态，群聊查看本群状态 |
| `/功能` 或 `/features` | 渲染 `FEATURES.md` 为功能卡片图片返回（零 token） |
| `/更新日志 [d]` 或 `/update record [d]` | 查看机器人最近 d 条更新记录（默认 3，最多 20）；也可自然语言询问「最近有什么更新」（落入 `get_changelog` 工具） |
| `/管理工作区` | 触发智能体调用 `get_user_info` 展示工作区快照并引导清理（落入 Agent 处理，非拦截命令） |
| `/免责声明` | 查看免责尾状态；`/免责声明 关` 关闭对话回复末尾的免责声明追加（所有用户可用，按渠道独立记录；主动信件本就不带免责尾） |

**反馈 & Bug 报告**（零 token 消耗，直达开发者）

| 命令 | 说明 |
|------|------|
| `#反馈 <内容>` | 提交使用反馈，自动附用户上下文 |
| `#bug <描述>` | 提交 Bug 报告，自动附用户上下文 |
| `#建议 <内容>` | 提交改进建议，自动附用户上下文 |

## 启动脚本

### 双 Bot

星陨计划实例继续读取 `QQBot/.env`，沿用现有数据和 NapCat 入口。星穹铁道实例只连接 QQ 官方网关，从本机忽略文件 `QQBot/config/second_bot.json` 读取 `BotID` 和 `BotSecret`。两组 BotID 必须不同。

- 在同一个 WebUI 的「进程管理」里分别启停、重启两个 Bot。「星穹铁道 Bot」管理新实例的默认人格、QQ 官方权限和群配置，并查看临时会话。「日志查看」可以选择任一实例。
- 新实例默认监听 `127.0.0.1:8083`，用 `QQBOT_HSR_PORT` 可覆盖。持久数据在 `data/bots/hsr/`，用 `QQBOT_INSTANCES_DIR` 可指定实例目录的上一级。启动时从当前检出生成独立的运行目录，重启会使用最新源码。模型配置和公开剧情资料可复用，星穹铁道的记忆、会话、群数据、权限和连接状态均独立保存。
- 部署和本机运行都需要先放置注册表所指向的星穹铁道剧情库和同目录的 `manifest.json`。`QQBOT_HSR_STORY_KB_REGISTRY` 可以为该实例指定注册表，默认使用仓库的 `config/story_kb_registry.json`。`QQBOT_HSR_STORY_KB_ROOT` 可以指定发布根目录，省略时依次检查旧配置的知识库根目录、用户数据根目录和 `QQBot/data`。相对路径以 `QQBot/` 为基准。
- 也可用 `bash start_bot.sh hsr` 前台启动，通过 WebUI 或 Ctrl+C 停止。原有 `start.sh` 和 `stop.sh` 中的 Bot 操作指向星陨计划实例。

| 脚本 | 用途 |
|------|------|
| `setup.sh` | 一键安装所有依赖（系统库 + Python 环境 + SearXNG） |
| `start.sh` | 启动所有服务（SearXNG + NoneBot + NapCat 检查） |
| `stop.sh` | 停止所有服务（NoneBot + SearXNG），并同步 WebUI 看门狗状态 |
| `start_bot.sh` | 仅启动 NoneBot（SearXNG & NapCat 已运行时使用） |
| `start_webui.sh` | Web 管理面板 启动/停止/重启/状态（`start\|stop\|restart\|status`，默认绑定 `127.0.0.1:8090`，经 SSH 隧道访问） |
| `test.sh` | 运行测试套件：12 个认知/群/媒体 unittest 模块 + `test_agent.py` + `test_workspace.py` + `test_story_kb.py` + 记忆 benchmark + `test/` 下 21 个离线测试脚本 |

> ⚠️ **测试脚本说明**：`test.sh` 调用的 21 个 `test/*.py` 离线测试位于仓库根 `test/` 目录，该目录被 `.gitignore` 忽略（`.gitignore` 中 `/test/`），仅存在于开发机、不随仓库分发。clone 后直接 `bash test.sh` 会因缺少这些文件而报错；CI/新环境请先确认 `test/` 是否存在，或仅运行 `cd QQBot && python test_agent.py`。

## 目录结构

```
QQBotAgent/
├── setup.sh / start.sh / stop.sh / start_bot.sh   # 安装 / 启动 / 停止 / 仅启动 NoneBot
├── start_webui.sh              # Web 管理面板 启动|停止|重启|状态（127.0.0.1:8090）
├── test.sh                     # 测试调度：12 个 unittest 模块 + 3 个主测试 + 记忆 benchmark + 21 个离线脚本
├── bot.py                      # NoneBot 备用入口（仅注册 OneBot 适配器；生产用 `cd QQBot && nb run`）
├── main.py                     # PyCharm 占位入口（非实际入口）
├── docker-compose.yml          # Docker 编排（searxng + qqbot 两服务）
├── Dockerfile / docker-entrypoint.sh
├── vllm-start.sh               # 手动拉起 vLLM 推理服务（可选，非 compose 服务）
├── napcat.sh                   # NapCat 安装脚本（Rootless / Docker）
├── deploy_public_site.sh       # 公开站点发布脚本（含 lucima/ 手册与 try/ 试聊页）
├── public_try.py               # ★ 公开站人格试聊 API（FastAPI 独立进程，127.0.0.1:8093）
├── scripts/export_lucima_manual.py  # 从桥接手册源导出 public_site/lucima/ 静态页
├── LUCIMA.md                   # Lucima 桥接部署与使用手册（命令/授权/长任务/托管）
├── searxng/settings.yml        # SearXNG 搜索引擎配置（国内可用引擎）
│
├── webui/                      # ★ Web 管理面板（FastAPI 独立进程）
│   ├── main.py                 #   入口（109 个 /api/ 端点 + 21 个页面路由 + 2 个 WebSocket）
│   ├── auth.py                 #   登录鉴权（scrypt 口令哈希 + 内存会话）
│   ├── process_manager.py      #   启停 bot / 看门狗状态持久化
│   ├── config_editor.py        #   提示词 / 人格 / .env / JSON 配置热编辑（密钥脱敏 + 原子写）
│   ├── model_probe.py          #   模型 API 可用性探测（最小真实调用 + 分级判定）
│   ├── data_reader.py          #   记忆/画像/会话/Wiki 别名/兑换码/更新记录 数据读写
│   ├── log_viewer.py / audit.py / hardware_monitor.py / playground.py / napcat_login.py
│   ├── model_plaza.py          #   模型广场（/api/plaza/*：目录 CRUD / 会话 key / 对话 SSE / 图像 / 视频 job / ASR / TTS）
│   ├── official_status.py      #   QQ 官方路由状态（只读 official_status.json，mtime 判新鲜度）
│   ├── config.py               #   面板配置（从 QQBot/.env 读 USER_DATA_ROOT 等）
│   ├── templates/ static/      #   24 个页面模板与静态资源
│   └── data/                   #   面板运行时数据（webui.pid / logs / watchdog_state.json / backups）
│
├── public_site/                # ★ 公开使用站点（bot.oneweblog.cn，静态页 + 独立试聊 API）
│   ├── index.html / style.css / app.js  # 单页：介绍/使用说明/案例/命令/更新日志/反馈/招募
│   ├── lucima/                 #   Lucima 使用手册静态导出（scripts/export_lucima_manual.py）
│   ├── try/                    #   人格试聊页（调 public_try.py 的 /try/api/probe|chat）
│   └── changelog.json          #   面板保存更新记录时自动导出的脱敏快照（勿手改）
├── docs/                       # 开发文档
│   ├── qqbot-api-v2-full-docs.md          #   官方 API v2 离线全量文档（192 章）
│   ├── qqbot-official-buttons-design.md   #   官方渠道按钮交互设计（功能盘点 + 接入方案）
│   ├── 更新日志.md / aliyun_models_api.md / COMPARISON-QQBOTAGENT.md
│   └── QQBOTAGENT-IMPROVEMENT-PLAN.md / openrubi_migration_plan.md / bot-site-nginx.md
├── test/                       # 离线测试与实验脚本（gitignore，仅开发机；test.sh 调用其中 21 个）
├── evidence/                   # 验证证据 / 截图
├── *.md                        # 设计与计划文档（Bond / Story-KB / Voice / Cache-Hit-Rate / Memory 等）
│
└── QQBot/                      # NoneBot 机器人主体
    ├── .env / .env.example     # 环境配置（密钥）与逐行注释模板
    ├── requirements.txt / pyproject.toml
    ├── config.yml              # 历史遗留的 go-cqhttp 配置（与 NoneBot 无关，可忽略）
    ├── test_agent.py           # 主测试套件（60 个 Test 类 / 378 个用例）
    ├── test_workspace.py       # 工作区 / 会话文件测试（11 个类）
    ├── test_story_kb.py        # 剧情知识库检索测试（37 个用例，无网络）
    ├── test_lucima_bridge.py / test_lucima_tools.py  # Lucima 桥接/提案工具离线测试（虚拟凭证+受控子进程）
    ├── test_public_try.py      # 公开试聊 API 离线测试（mock transport）
    ├── DOCUMENTATION.md / PLAN.md / README.md
    │
    ├── agent/                  # 智能体核心
    │   ├── turn.py             #   ★ 平台无关内核：命令分发、回合编排、发送/进度、权限上下文
    │   ├── agent.py            #   Think→Act→Observe→Respond 主循环
    │   ├── inbound.py / outbound.py        # 入站视图 / 出站契约（Sender、OutImage/OutAudio/OutProgress）
    │   ├── tool_registry.py    #   工具注册（OpenAI JSON Schema）
    │   ├── context.py          #   contextvars：用户/角色/工作区/平台/Sender/人格/记忆注入 …
    │   ├── permissions.py      #   三层角色 + 按平台身份表 + 工具过滤 + 配额
    │   ├── session.py / special_session.py / continuous_session.py
    │   ├── memory.py           #   MemorySystem（Markdown）+ TieredMemory（SHORT/MEDIUM/LONG）
    │   ├── fact_filter.py / profile.py     # 画像提取流水线（LLM + 确定性过滤 + 批量调度）
    │   ├── personality.py / character_registry.py   # 内置人格 + UGC 角色叠加层
    │   ├── bond.py / bond_content.py       # 好感度 / 心情 / 送礼 / 戳一戳 / 剧情场景 / 重逢 / 纪念日
    │   ├── asset_memory.py     #   多模态资产卡（文本化本体 + 去重 + 检索 + LRU）
    │   ├── delegation.py       #   双平面路由：任务面委派 + 角色口吻转述
    │   ├── greeting.py         #   主动消息候选索引 + 配额簿记（官方渠道；日上限共享，无月配额）
    │   ├── mailbox.py          #   角色信箱存储：每用户信件/摘要 JSON（28 天保留 + 200 封上限）
    │   ├── rate_limit.py       #   主动消息令牌桶（c2c 10/s、group 1/s，按渠道复用）
    │   ├── group_registry.py   #   官方群登记表（GROUP_AT 入站纯记账，60s 节流）
    │   ├── portrait.py         #   参考立绘校验 / 规整 / 描述
    │   ├── hardware.py / workspace.py / workspace_snapshot.py / quota_cleanup.py
    │   │                       #   硬件检测（bootstrap 时注入约束）/ 工作区配额 / 目录快照 / 清理协议
    │   ├── task_record.py / search_archive.py / group_features.py
    │   ├── lucima_tools.py     #   Lucima 智能体工具：手册查阅 + 4 组操作提案（只准备确认卡，contextvar 回合门控）
    │   └── config/             #   SOUL/IDENTITY/AGENTS/MEMORY（注入）+ TOOLS/BOOTSTRAP/SESSION（加载）
    │                           #   + HELP/FEATURES（命令时读取）+ personalities/ + portraits/
    │
    ├── adapters/               # 平台入口适配器
    │   ├── onebot.py           #   OneBot V11：事件→InboundMessage、附件下载、OneBotSender
    │   ├── qq_official.py      #   QQ 官方：build_view、附件解析、QQOfficialSender（缓冲+合并+配额+流式能力位）、主动消息（含 markdown+按钮信封阶梯降级）
    │   ├── qq_official_buttons.py  # 官方键盘 wire 格式 + 回调编解码 + 交互回执发送器 + 点击遥测
    │   └── qq_official_stream.py   # 官方 c2c 流式消息：MessageStreamer 双流传输 + 熔断器 + stream_snapshot
    │
    ├── lucima_bridge/          # ★ Lucima 桥接服务（独立进程 `python -m lucima_bridge`，127.0.0.1:8092）
    │   ├── web.py              #   FastAPI：登录页/手册 + /api/claim|session|login + /internal/(group-)command|propose
    │   ├── service.py          #   Bridge/Vault（Fernet 凭证+SQLite）/Worker（单执行槽+队列）/授权与任务状态机
    │   ├── long_tasks.py       #   长任务（活动/深渊/批购/商店刷新）+ 每日托管计划 + 24h 回执
    │   ├── menu.py / accounts_ui.py  # 九宫格大厅页面树 / 每会话 5 账号槽与主题偏好
    │   ├── filters.py / receipt.py   # 装备方案（桌面格式）/ PNG 回执渲染（明暗主题）
    │   ├── manual.py           #   公开使用手册（QQ 命令、网页 /manual、智能体 lucima_manual 共用）
    │   ├── proposals.py / client.py  # 智能体可提案操作集 / bot 侧 HTTP 传输 + 确认卡
    │   └── login.html / login.js / login.css / manual.css  # 网页登录与手册样式
    │
    ├── plugins/                # NoneBot 插件
    │   ├── agent_router.py     #   OneBot 入口 + 配置看门狗 + 更新记录/公告双渠道群发 + 群列表导出（OneBot+官方）
    │   ├── qq_official.py      #   官方入口 + 每日主动循环（角色信箱信封 + 主动发媒体，双向互斥）+ 拒收/恢复事件 + 状态心跳 + 邮件管理队列 worker（面板删信/系统邮件）
    │   ├── qq_official_buttons.py  # 官方 INTERACTION_CREATE 回调入口（幂等+限频+审计）
    │   ├── lucima.py           #   /璐茜玛 命令族（priority=0 拦截，双渠道；二维码/回执 PNG/按钮菜单/登录与任务轮询）
    │   ├── pullingMonitor.py / check_redeem_code.py / ruyipage_fetch.py / offline_logger.py
    │   └── group.py / speed.py / photos.py / test.py / utils.py（旧插件，仅保留个别工具函数）
    │
    ├── tools/                  # Agent 工具实现
    │   ├── builtin_tools.py    #   搜索/抓取/代码/Shell/Git/PDF/时间/系统负载/删除文件/搜索存档召回
    │   ├── file_tools.py       #   文本 / PDF / 图片 / 音频读取与分析
    │   ├── map_tools.py        #   地理编码 / 天气 / POI / 路径规划
    │   ├── legacy_tools.py     #   抽卡 / 抽卡动画 / 测速 / 乱速 / 代码解释 / 翻译
    │   ├── social_tools.py     #   画图 / 语音 / 资产召回 / 送礼（养成工具）
    │   ├── creation_tools.py   #   自创角色
    │   ├── character_detail.py / bond_detail.py / card_renderer.py
    │   ├── battle_parser.py / ocr_name_matcher.py
    │   ├── ag_skill_index.py / ag_trigger_engine.py / ag_llm_resolver.py / buff_vocab_dump.py
    │   ├── wiki_scraper.py / wiki_glossary.py / name_resolver.py
    │   └── changelog.py        #   更新记录 + 公告读写/格式化/群发队列/群列表快照（纯 IO）
    │
    ├── lib/                    # 自定义库
    │   ├── deepseek_client.py / model_router.py / multimodal_client.py
    │   ├── token_ledger.py     #   Token 用量记账（面板看板数据源）
    │   ├── media_gen.py        #   DashScope 图像生成 + TTS（并发闸 / 硬超时 / 优雅失败）
    │   ├── image_parts.py      #   Direct Vision：图片 → OpenAI image_url part 编码
    │   ├── story_kb.py         #   原作剧情检索（SQLite FTS5 + BM25/RRF）
    │   ├── ocr_engine.py / buff_alias.py / status_icons.py
    │   ├── browser_fetch.py    #   ruyiPage 无头浏览器抓取共享运行器
    │   ├── reverse_search/     #   找图反查（net/engines/accounts/consensus/quota/vlm/render/service + browser/lens）
    │   ├── status_heartbeat.py #   状态文件原子读写（面板↔bot 文件 IPC）
    │   ├── errors.py           #   错误分类 + 诊断编号
    │   └── amap_client.py
    │
    ├── scripts/                # 运维脚本
    │   ├── build_story_kb.py           # 离线构建剧情知识库（story.db）
    │   ├── migrate_memory_p1.py        # 旧记忆 → 三层结构
    │   ├── migrate_memory_p2_categories.py  # 记忆条目类型化（schema v2）
    │   └── cleanup_profile_facts.py    # 画像事实存量清理
    │
    ├── benchmarks/memory/      # 记忆引擎 benchmark（场景流 / 端到端 / personas / 基线报告）
    ├── images/                 # 抽卡动画、测速样本、buff 图标
    ├── logs/                   # 运行日志（loguru）
    ├── docs/                   # 机器人侧开发文档
    │
    ├── config/                 # 配置（部分 git-ignored）
    │   ├── models_settings.json / models_settings_example.json  # 7 段模型 + task_routing
    │   ├── multimodal.json     # 旧版多模态配置（已被 models_settings 取代）
    │   ├── gacha_data.json     # 抽卡数据
    │   ├── story_personas.json # 剧情 KB 人格白名单 / 角色映射
    │   ├── translation_glossary.json  # 翻译对照表
    │   ├── characters/         # 角色/羁绊别名字典（面板可编辑）
    │   ├── font/               # 卡片渲染字体
    │   └── ocr_digit_templates/
    │
    └── data/                   # 运行时数据（生产环境由 USER_DATA_ROOT 等 env 指向数据盘）
        ├── sessions/           #   临时会话持久化
        ├── memory/             #   三层记忆（tiers/{uid}.json + long/ 快照 + 旧版 Markdown）
        ├── users/              #   用户画像
        ├── workspace/          #   用户工作区（代码/仓库/上传/输出）
        ├── bonds/              #   好感度/心情/陪伴（按用户 × 角色）
        ├── characters/         #   UGC 角色卡（card.md + meta.json）
        ├── assets/             #   影音资产卡 + 二进制（可 LRU 淘汰）+ 去重索引 + 审计
        ├── story_kb/           #   剧情知识库（story.db + 构建报告 + 原始语料）
        ├── token_usage/        #   Token 用量
        ├── audit/              #   工具调用审计（JSONL）
        ├── feedback/           #   用户反馈 / Bug 报告
        ├── name_index/         #   角色名索引缓存
        ├── wiki_cache/         #   Wiki 爬取缓存与卡片图
        ├── redeem_code/        #   兑换码缓存
        ├── personality_config.json / personality_settings.json / group_personality.json
        ├── official_status.json #  官方路由状态（面板仪表盘读取；按需生成）
        ├── task_log/           #   子任务结构化日志（按需创建）
        ├── search_cache/       #   搜索存档（按需创建，7 天 TTL + 每用户 50 份）
        ├── mailboxes/          #   角色信箱（每用户一 JSON；bot 单写、面板只读）
        ├── mail_admin/         #   面板邮件管理队列（queue/processing/status；面板写、bot 认领执行回写）
        ├── bond_greet_targets.json  # c2c 联系人登记表（每个私聊回合落库；面板用户列表并集来源）
        └── changelog/          #   更新记录 + 公告 + 群发/群列表文件队列（按需创建）
```

> 说明：`data/` 下多数目录在首次使用时才创建；生产环境建议把 `USER_DATA_ROOT` 与 `CHARACTERS_DIR`/`BONDS_DIR`/`MAILBOX_DIR`/`MEMORY_DIR`/`ASSETS_DIR`/`STORY_KB_DIR` 一起指向数据盘（见 `.env.example`），便于整盘备份与迁移。

## 核心架构

### Agent 主循环

```
QQ 消息
  ├─ OneBot 渠道（QQ 号）      adapters/onebot.py      ─┐
  └─ 官方渠道（openid）        adapters/qq_official.py  ─┤
                                                         ▼
                          plugins/lucima.py（priority=0：/璐茜玛 命令族先行拦截，
                            零 token 直达桥接服务，不进智能体与记忆管线）
                                                         ▼
                                   agent/turn.py（平台无关内核）
   ├── 平台化身份：_current_platform → PermissionManager（SUPERUSERS/VIP_USERS 或 QQ_OFFICIAL_*）
   ├── 直连命令（零 token）：会话 / 人格 / 养成 / 游戏 / 群管理 / 反馈 …
   └── 自然语言 → run_agent_turn
         ├── ModelRouter.classify_complexity() → "simple"(FLASH) / "complex"(REASONING)
         ├── 构建消息：L1–L3 系统提示词 + 历史 + L4 易变尾（时间/画像/MEDIUM 记忆/剧情块）
         └── Think→Act→Observe→Respond 循环（最多 20 轮）
               ├── think：LLM 决定是否调用工具
               ├── act：ToolRegistry.execute()（权限已在 schema 与执行层双层过滤）
               ├── observe：工具结果回灌对话
               └── respond：无工具调用时产出最终回复
                     └── Sender 出站（文本/图片/语音/进度；官方渠道缓冲合并 + 被动回复配额）
```

私聊主循环默认最多 20 轮工具调用，思考超时 180 秒，单次处理总超时 300 秒。群聊响应由独立的群参与设置控制。

### 双协议入口与出站契约

| 层 | 入口适配器 | 内核 |
|---|---|---|
| 入站 | `adapters/onebot.py` / `adapters/qq_official.py`：把平台事件转成 `agent/inbound.py::InboundMessage`（统一 `user_id / is_group / group_id / text / message_id / reply_context / resolver`） | `agent/turn.py` 只读视图字段，不碰平台对象 |
| 出站 | `OneBotSender` / `QQOfficialSender` 实现 `agent/outbound.py::Sender`（`send_text / send_image / send_audio / send_progress`） | 内核用 `_safe_send()` 表达语义，仅对 `SendFailed` 重试 |
| 差异 | 官方渠道无「读本地文件」能力（图片/语音走 base64 上传）；被动回复配额 单聊 4 次/60min、群 5 次/5min，超出直接丢弃并告警；「正在思考…」是唯一值得即时占用配额的进度行 | — |

### 群聊如何响应消息

`agent/turn.py` 将群消息交给 `agent/group_runtime.py`。群命令由 `agent/group_commands.py` 解析并校验身份。直接召唤、跟随和自然参与共享本群历史，使用各自允许的工具。

| 参与模式 | 触发条件 |
|---|---|
| 仅召唤（默认） | @ 机器人或回复机器人 |
| 跟随 | 直接对话后，在限定时间和次数内继续响应同一成员。默认 120 秒内最多跟随 2 次 |
| 自然 | 对可接收的普通消息判断是否适合参与，受安静时段、冷却和配额限制 |

后两种模式需要平台实际投递普通消息，并在本群开启 `/群接收 开`。公告查询与欢迎设置工具只在直接召唤时提供，自动欢迎独立监听成员加入事件。

### 多模型路由

参考 Claude Code 的模型分层策略：

```
用户消息
  │
  ├── FLASH_MODEL 分类: "simple" 或 "complex"
  │
  ├── simple → FLASH_MODEL 直接回复（低成本）
  └── complex → REASONING_MODEL + 工具调用（强力推理）
  │
  ├── 图片 → MULTIMODAL_MODEL（read_file 懒分析）或主模型直连识图（supports_vision）
  ├── 音频 → AUDIO_MODEL（转写 + 情绪 + 声线 + 背景）
  ├── 战斗截图 → OCR_MODEL
  └── 画图 / 语音 → IMAGE_GEN_MODEL / TTS_MODEL（DashScope 原生接口）
```

配置在 `QQBot/config/models_settings.json`（7 段模型 + `task_routing`），留空自动回退到 `.env` 默认。也可在 Web 面板「配置热管理 → 模型」用结构化表单编辑：保存前先对改动过的段做最小真实调用探测（`POST {api_base}/chat/completions`，max_tokens=8；401/403→密钥无效，连接失败→不可达，AUDIO/OCR 段对 400/422 宽判为「凭据有效但模型不接受纯文本探测」），仅验证通过的配置才写盘；写盘后 bot 侧 watcher（5s 轮询 mtime）触发 `ModelRouter.reload()` / `MultimodalClient.reload()` 并重挂固化引用，约 10 秒生效，无需重启。

### 双平面路由（角色人格）

角色人格（`split` 模式：露比、自创角色等）下，一次对话会被分到两个平面：

```
用户消息
  ├── 角色面（social）   —— 只有社交工具（delegate_task / give_gift / create_image / send_voice / recall_asset / send_sticker / fetch_image / discover_images）+ lucima_manual（如已启用）
  │     └── 角色自己以人设回应；要搜索/算数/读文件时调用 delegate_task
  └── 任务面（task）     —— delegate_task 以 Roxy 中立人格、隔离上下文（persist=False）运行，
                            按用户角色过滤工具、单层嵌套防递归；结果由 revoice_task_result 用角色口吻转述
```

- 目的：把「人设表达」与「工具执行」解耦，避免角色卡的安全约束与工具输出要求互相打架；
- `unified` 人格（助手 Roxy）不拆分，直接走任务面；
- 委派深度由 `_delegate_depth` 守卫，禁止递归委派。

### 角色养成与影音

- **好感度（Bond）**：10 级（陌生 → 灵魂伴侣），只涨不掉；心情值 0–100 围绕基线回落，影响加经验系数与提示词语气；陪伴统计含相识天数/消息数/礼物数。
- **互动动作**：送礼（喜爱/普通/讨厌三档，每日上限）、戳一戳（QQ 双击头像，每日上限）、称呼演化、按等级解锁角色档案。
- **剧情场景**：`/剧情 <标题>` 进入一对一演绎（仅私聊，**不占特殊会话配额**），分幕推进，收尾结算经验/心情、发「羁绊纪念卡」并**自动封档**（会话保留、可 `/切换会话` 回看；同标题再进为恢复而非新建）。
- **久别重逢 / 纪念日**：≥14 天未聊触发重逢语气；相识 30/100/365 天等里程碑提一句。
- **画图与语音**：Lv4 起可要图（`create_image`，支持参考立绘做图生图）、Lv5 起可要语音（`send_voice`，角色声纹）；每日配额按角色：admin 50 / vip 10 / regular 3；资产磁盘配额 1GB / 300MB / 100MB。
- **影音记忆**：每次生成/上传落「资产卡」（markdown + frontmatter 文本化本体），二进制可被 LRU 淘汰；`recall_asset` 支持「再发一次那张图」式召回，久远资产保留文字记忆。

### 原作剧情知识库（Story KB）

- 离线构建：`python scripts/build_story_kb.py` → `data/story_kb/story.db`（当前约 11.7 MB，约 5 万句对白）；
- 检索：SQLite FTS5（中文 bigram + 英文 unicode61）+ BM25 → RRF 融合 → 场景/角色加权重排，无需 embedding 依赖；
- 注入：角色扮演时按**人格白名单**（`config/story_personas.json`）把相关剧情块注入 L4 尾层（不进缓存前缀）；非白名单人格不注入；
- 主动检索：`story_search` 工具（schema 层按人格裁剪），供「第一次方舟战争发生了什么」这类问题；
- 测试：`test_story_kb.py`（37 个用例，无网络）。

## 核心类

### Agent (`agent/agent.py`)

```python
class Agent:
    # 构造（除前三项外均可选）
    def __init__(self, deepseek_client, tool_registry, config_dir,
                 session_manager=None, memory_system=None, tiered_memory=None,
                 profile_manager=None, hardware_detector=None,
                 workspace_manager=None, special_session_manager=None,
                 asset_memory=None,
                 max_tool_iterations=20, thinking_timeout=180.0)

    # 核心方法
    async def run(self, user_message, user_id, client=None,
                  progress_callback=None, session_type="temporary",
                  allowed_tools=None, user_role=None,
                  images=None) -> str
    def build_system_prompt(self) -> str    # SOUL + IDENTITY + AGENTS + MEMORY + 硬件信息
    def reload_configs(self)                # 清缓存并重读配置（配置看门狗调用）
    def get_status(self) -> dict            # 活跃会话数 + 全部已注册工具名
    def clear_user_session(self, user_id)   # 清除临时会话
```

- `client` 支持运行时模型切换（ModelRouter 传入不同 `DeepSeekClient`）
- `images` 仅在所选模型段开启 `supports_vision` 时由 `turn.py` 传入（Direct Vision：本轮图片以 `image_url` part 直接进主模型）
- `run()` 返回最终回复文本，内部管理 Session / Memory / Profile / 资产记忆注入；异常统一走 `lib/errors.py` 诊断编号

### DeepSeekClient (`lib/deepseek_client.py`)

```python
class DeepSeekClient:
    def __init__(self, api_key=None, api_base=None, model=None)
    async def chat_completion(self, message, history, timeout=180.0) -> str
    async def chat_completion_with_tools(self, messages, tools, timeout=180.0) -> dict
```

可选参数支持多实例（不同模型不同端点），用于 ModelRouter；`reasoning_content` 全链路保留（thinking mode 模型要求原样回传）。

### ModelRouter (`lib/model_router.py`)

```python
class ModelRouter:
    async def classify_complexity(self, user_message) -> str   # "simple" | "complex"
    def get_client(self, task_type) -> DeepSeekClient           # triage/simple/complex/multimodal
    @property reasoning_client / flash_client / multimodal_client
    def reload(self)                                            # 重读 models_settings.json 并原地重建 client（配置看门狗调用）
```

> 图像生成与 TTS 不走 ModelRouter：`lib/media_gen.py` 每次调用现读 `models_settings.json` 的 `IMAGE_GEN_MODEL` / `TTS_MODEL` 段，天然跟随面板热重载。

### ToolRegistry (`agent/tool_registry.py`)

默认主实例登记 67 项工具，其中 26 项交由 `info`、`ark`、`web`、`media`、`document`、`support`、`growth` 七个 MCP stdio 服务，41 项在主进程处理。除 `info` 外按需启动。星穹铁道实例保留本地工具集。

升级前在项目虚拟环境执行 `python -m pip install -r QQBot/requirements.txt` 和 `python -m pip check`。地图沿用 `AMAP_API_KEY`。设置 `QQBOT_MCP=off` 并重启可关闭 MCP，依赖 `support` 的璐茜玛排障随之不可用。工具精简默认仅统计，设置 `QQBOT_TOOL_SELECTION=on` 可启用。详见[工具服务配置与故障处理](QQBot/DOCUMENTATION.md#mcp-info)。

```python
class ToolRegistry:
    def register(self, name, func, description, parameters)    # 注册工具
    def get_schemas_for(allowed_names) -> list                 # 按权限过滤的 schema
    async def execute(self, name, arguments) -> str            # 执行工具
```

### 群会话与群管理

`GroupStore`（`agent/group_state.py`）保存每个群的配置和历史。`GroupService` 校验管理权限、配置版本和操作令牌。`group_announcements.py` 通过当前渠道读取本群公告，`group_welcome.py` 处理欢迎设置预览和入群事件。

### Session / Memory / Profile

| 类 | 文件 | 功能 |
|---|---|---|
| `Session` | `session.py` | per-user 对话上下文（最多 20 条 + 4 条迟滞缓冲，减少修剪对前缀缓存的破坏），持久化到 `data/sessions/`；缓存命中时按文件 `st_mtime_ns` 重校验——面板「清除临时会话」等外部删改优先于内存缓存，不会被陈旧写回复活 |
| `MemorySystem` | `memory.py` | 旧版长期记忆（Markdown + frontmatter），`search()` 按关键词子串匹配返回**全部**命中；user 类记忆自 P1 起由 `TieredMemory` 接管，本类仍服务 knowledge/system 类与面板编辑（无内存缓存，每次直读盘） |
| `TieredMemory` | `memory.py` | 三层记忆引擎：SHORT（容量 50，不注入，count≥3 晋升）/ MEDIUM（容量 60，注入 top 15 条 ≤600 字符，count>10 晋升 LONG，age>30 降级回 SHORT）/ LONG（长期对象，索引行注入 L4 尾部，`recall_memory` 按 id 取回快照）；schema v2 引入 `category` 与 `last_confirmed_ts`（写入时类型化 + 时效标注）；每用户 `extraction_count` 逻辑时钟驱动 age；存储 `data/memory/tiers/{uid}.json`（原子写）+ `tiers/long/{uid}/{id}.md` |
| `ProfileManager` | `profile.py` | 用户画像（昵称/兴趣/偏好槽位；`facts` P0 起休眠）。Layer 1 LLM 提取（石蕊测试 + few-shot 反例）+ Layer 2 `fact_filter` 确定性过滤 + Layer 3 批量调度（`observe_turn` 每 5 轮一次合并 extract+judge）；持久化 `data/users/`；`get()` 命中缓存按 mtime 重校验 |

### 其他核心类（养成 / 多模态 / 官方渠道）

| 类 | 文件 | 功能 |
|---|---|---|
| `BondManager` | `agent/bond.py` | 好感度（EXP→10 级，只涨不掉）+ 心情（0–100，向基线回归）+ 陪伴统计；送礼/戳一戳/称呼演化/档案解锁/剧情场景/重逢/纪念日；每日媒体配额与资产配额；每用户一 JSON（`data/bonds/`），缓存按 mtime 校验 |
| `BondContent` | `agent/bond_content.py` | 角色卡解析：外观锚点、称呼演化、档案分层、剧情场景定义 |
| `CharacterRegistry` | `agent/character_registry.py` | 内置人格 + UGC 角色叠加层：UGC 落 `data/characters/{id}/card.md + meta.json`，按作者可见性隔离；解析 `split`/`unified` 模式、显示名、声纹。单点人格解析链 **剧情钉住 > 会话绑定 > 个人设置 > 群默认 > 全局默认**（活跃特殊会话经 `set_session_provider` 注入，绑定 key 失效懒校验穿透），`resolve_effective_source` 返回来源标签（含已封档剧情的「剧情归档」） |
| `PersonalityManager` | `agent/personality.py` | 内置人格目录 + 用户级/群级绑定 + 模糊匹配 + 切换标记（CharacterRegistry 的基类） |
| `AssetMemory` | `agent/asset_memory.py` | 资产卡（markdown+frontmatter 为本体，二进制可淘汰）：建卡/检索/召回计数/prompt_hash 去重/事件蒸馏/LRU 淘汰/审计 |
| `Delegation` | `agent/delegation.py` | 双平面路由执行核心：`SOCIAL_TOOLS` 白名单、`run_delegated_task`（隔离上下文 + 权限过滤 + 单层嵌套）、`revoice_task_result`（角色口吻转述） |
| `GreetingState` | `agent/greeting.py` | 官方渠道主动消息簿记：候选索引（仅 c2c 入站）+ 日/月配额 + 冷却 + 概率 + 批量上限（纯函数可单测） |
| `MailboxManager` | `agent/mailbox.py` | 角色信箱：每用户一 JSON（`data/mailboxes/`），信件/摘要落库、幂等 digest、28 天 + 200 封裁剪、预览/全角转义纯函数 |
| `GroupRegistry` | `agent/group_registry.py` | 官方群登记表（`data/group_registry.json`）：GROUP_AT 入站 upsert（60s 节流）、left/unknown 状态机、active_enabled 开关 |
| `StoryKB` | `lib/story_kb.py` | 原作剧情检索：SQLite FTS5（中文 bigram / 英文 unicode61）+ BM25 → RRF → 场景/角色加权重排 |
| `QQOfficialSender` | `adapters/qq_official.py` | 官方渠道 Sender：缓冲 + 合并 + 配额控制、图片/语音 base64 上传、语音被拒降级文件卡、`/正在思考/` 即时进度 |
| `TokenLedger` | `lib/token_ledger.py` | Token 用量记账（按日聚合，WebUI 看板数据源） |

## 已注册工具（67 个）

> 默认主实例的注册总数由 [test_mcp_contract.py](QQBot/test_mcp_contract.py) 校验。每轮实际可见工具还受会话、权限、功能开关、可用附件和服务状态限制。

**信息与通用（public）**

| 工具 | 说明 |
|------|------|
| `search_web` | SearXNG 聚合搜索（结果自动存档，返回 `[存档] id`） |
| `get_time` | 当前日期时间 |
| `read_file` | 读取工作区文件（文本 / PDF / 图片分析 / 音频分析，支持分段 offset） |
| `summarize_pdf` | PDF 提取 + 总结 |
| `delete_workspace_file` | 删除工作区文件/空目录（释放磁盘） |
| `get_user_info` | 用户信息快照（权限/会话/工作区/工具范围） |
| `recall_search_result` | 按 id 取回本人数日内的搜索/抓取存档 |
| `get_changelog` | 查询机器人更新记录（与 `/更新日志` 共用 `tools/changelog.py`） |
| `survey_status` | 当前问卷任务只读快照（无问卷上下文时返回 active=false） |

**地图与天气（public）**：`geocode`、`reverse_geocode`、`get_weather`、`search_poi`、`plan_route`

**游戏工具（public）**：`gacha_pull`、`play_gacha_animation`、`calculate_speed`、`compare_speed_probability`、`parse_battle_screenshots`、`character_detail`、`bond_detail`、`redeem_code`、`list_characters`、`lookup_character_rating`、`search_character_effects`、`search_bond_effects`

**文本工具（public）**：`explain_code`、`translate_text`

**图片获取（public）**：`search_images`、`fetch_image`（用 HTTPS 图片直链或候选编号取图，自动审核并按批次投递）、`discover_images`（批准静态网页发现候选）、`find_image_source`（找图反查续查：首查/水印检索/同图核验，仅在用户已同意反查的回合下发）

**会员工具（vip，4 个）**：`web_fetch`、`download_repo`、`get_system_load`、`execute_code`

**管理员工具（admin，1 个）**：`shell_exec`

**记忆与编排（public）**：`begin_task`、`finalize_subtask`、`recall_memory`、`recall_conversation_event`、`story_search`

**养成 / 多模态 / 群（动态下发）**：`delegate_task`、`give_gift`、`create_image`、`send_voice`、`recall_asset`、`send_sticker`（人格已审核表情包）、`complete_scene`、`create_character`、`end_continuous_mode`、`group_media`（群已发布图片/表情包）、`resolve_shared_card`、`group_growth_receipt`、`group_growth_profile`、`group_growth_recruit`、`group_growth_stats`、`group_growth_leaderboard`

**群公告与欢迎** — `get_group_announcements` 只读本群公告，`configure_group_welcome` 供管理员查询或生成待确认的欢迎配置。两项均由群运行时按需授权。

**璐茜玛（7 项）** — `lucima_manual` 查手册，`lucima_gear_match` 分析装备面板，`lucima_diagnose` 只读排障。`lucima_rewards`、`lucima_account`、`lucima_query`、`lucima_long` 准备奖励、账号、查询或长任务提案，须发起人在原会话确认后执行。

> 默认主实例的基础权限集合为普通用户 37 项、会员 41 项、管理员 42 项。另有 23 项按场景授权。
> 群聊按独立白名单、功能开关和本轮附件过滤。普通成员在群聊可使用 `web_fetch`。角色面 `SOCIAL_TOOLS` 有 10 项，其中 4 项与公共集合重叠。
> `story_search` 虽属 public，但只对剧情白名单人格出现在 schema 中（非白名单人格看不到、也用不了）。

## 智能体配置

配置目录为 `QQBot/agent/config/`。私聊基础提示词与群聊提示词分别组装。群聊由 `GroupRun.messages()` 结合当前人格、本群设置和当轮权限生成指引，群命令以 `group_commands.py` 的注册表为准。

**① 注入系统提示词（`build_system_prompt()` 拼接，共 4 个）**

| 文件 | 用途 |
|------|------|
| [SOUL.md](QQBot/agent/config/SOUL.md) | 各人格共用的行为规则、能力和隐私边界 |
| `IDENTITY.md` | 身份声明 & 技术栈 & 能力 |
| [AGENTS.md](QQBot/agent/config/AGENTS.md) | 工具选择、群聊与私聊范围、操作确认、排障及异常处理 |
| `MEMORY.md` | 记忆和上下文使用规则 |

**② 加载但不注入提示词（`_load_configs()` 读入 `_configs`，仅作引用/文档，共 3 个）**

| 文件 | 用途 |
|------|------|
| `TOOLS.md` | 全部工具的参数文档（供查阅，不进提示词） |
| `BOOTSTRAP.md` | 启动序列说明 |
| `SESSION.md` | 会话参数说明 |

**③ 命令触发时读取的文档**

| 文件 | 用途 |
|------|------|
| [HELP.md](QQBot/agent/config/HELP.md) | 私聊 `/帮助` 的命令速查。官方渠道优先使用 Markdown，帮助卡读取二级标题和列表行 |
| [FEATURES.md](QQBot/agent/config/FEATURES.md) | `/功能` 卡片只读取“直接命令一览”前的功能表格 |

**④ 未被代码加载（文档遗留 / 已失效）**

| 文件 | 说明 |
|------|------|
| `WORKSPACE.md` | 早期安全/资源约束文档；其硬件约束已由 `HardwareDetector` 取代，文件本身不再加载 |
| `USER.md` / `HEARTBEAT.md` | 代码中无引用，为历史遗留文件 |
| `personalities/` | 人格定义目录（assistant / roxy_character / rubi），由 `personality.py` 按需加载；`mode: split` 的角色另有任务面语音等元数据 |
| `portraits/` | 内置人格的出厂参考立绘（`roxy_character.png` / `rubi.png` + README），供图生图与 `/形象` 使用 |

> 📝 **热重载实况**：`plugins/agent_router.py` 的配置看门狗每 5 秒轮询三组文件的 mtime（各自独立 5 秒冷却）：
> 1. **`agent/config/*.md`（含 `personalities/`）** → `reload_configs()`。它只重新读取 ① ② 类共 7 个文件并重建提示词，因此**只有修改 ① 类（SOUL/IDENTITY/AGENTS/MEMORY）才会即时改变 Agent 行为**；修改 ③ 类（HELP/FEATURES）在下次触发对应命令时生效；修改 ④ 类无效。
> 2. **Wiki 别名字典（`config/characters/character_dic.json` / `bonds_search_dic.json`）** → `NameResolver.reload()` + 详情缓存失效。面板「Wiki 缓存」页可直接编辑别名，保存后 bot 侧自动跟随。
> 3. **`config/models_settings.json`** → `model_router.reload()`（含模块级单例与 `MultimodalClient`）并重挂固化 client 引用（`agent.client` / `_profile_manager` / `_special_sessions`）。面板保存模型配置后约 10 秒内生效。
>
> 配合 WebUI 面板的配置热编辑，以上修改均无需重启 bot。

> 📝 **硬件上下文说明**：`agent/hardware.py` 的检测在 `Agent.bootstrap()` 中触发并把硬件约束并入 L1；当前入口（`turn.py`）未调用 `bootstrap()`，所以该段默认不注入。需要按机型给出「高负载任务拒绝」话术时，在启动处调用一次 `agent.bootstrap()` 即可。

## 添加新工具

在 `QQBot/tools/` 下创建工具函数，然后在 `agent/turn.py` 的 `_build_tool_registry()` 中注册：

```python
async def my_tool(param: str) -> str:
    # 工具逻辑
    return result

# 在 agent/turn.py 的 _build_tool_registry() 中:
registry.register(
    "my_tool", my_tool,
    "工具描述（中文）",
    {
        "type": "object",
        "properties": {
            "param": {"type": "string", "description": "参数描述"},
        },
        "required": ["param"],
    },
)
```

同时：
1. 到 `agent/permissions.py` 把工具名加入 `_PUBLIC_TOOLS` / `_VIP_TOOLS` / `_ADMIN_TOOLS`（否则 schema 过滤阶段就看不到它）；
2. 更新 `agent/config/TOOLS.md` 补充工具文档；
3. 只在特定场景可用的工具按当轮条件授权。私聊检查 `turn.py` 的 `allowed_tools`，群聊检查 `group_runtime.py` 的群权限与资源范围。

## 测试

```bash
bash test.sh
# 或
cd QQBot && python test_agent.py
```

`test_agent.py` 共 **60 个测试套件 / 378 个用例**（全部离线，mock client，无网络），`test_workspace.py` 另有 11 个类，`test_story_kb.py` 6 个类 / 37 个用例：

| 分组 | 套件 |
|---|---|
| 基础架构（15） | `TestToolRegistry`、`TestSessionManager`、`TestMemorySystem`、`TestAgentCore`、`TestUserProfile`、`TestProfileExtraction`、`TestDeepSeekClientParsing`、`TestBuiltinTools`、`TestSearchArchive`、`TestPersonality`、`TestTokenLedger`、`TestCacheStability`、`TestTieredMemory`、`TestMergedExtraction`、`TestMemoryMigration` |
| 养成与角色 / 会话人格（15） | `TestBondManager`、`TestBondContent`、`TestBondGiftPoke`、`TestBondEvents`、`TestBondScene`、`TestSceneSession`、`TestSceneArchive`、`TestBondReunionAnniversary`、`TestInitialBond`、`TestCharacterRegistry`、`TestSessionPersonaBinding`、`TestCreateCharacterTool`、`TestCharCreationInterview`、`TestPersonalityMeta`、`TestReferencePortrait` |
| 渠道 / 多模态 / 面板（22） | `TestQQOfficialQuoteParsing`、`TestOfficialMarkdown`、`TestOfficialButtons`、`TestOfficialStream`、`TestOfficialStatusHeartbeat`、`TestWebuiOfficialStatus`、`TestMediaGen`、`TestProactiveMedia`、`TestMediaQuota`、`TestAnchorVoiceId`、`TestDirectVision`、`TestDelegation`、`TestAgentPersist`、`TestActiveGreeting`、`TestModelRouterClassify`、`TestPersonalityMarkerPersistence`、`TestWebuiPermissionsEditor`、`TestWebuiModelSections`、`TestProactiveMail`、`TestMailAdmin`、`TestAnnouncementBroadcast`、`TestWebuiWorkspace` |
| 资产记忆 / 剧情（7） | `TestAssetCardsP4`、`TestAssetSearch`、`TestAssetRecall`、`TestUploadTextualization`、`TestEpisodeDistill`、`TestAssetEvictionInjection`、`TestStoryKbInjectionGate` |
| 会话压缩（1） | `TestSessionCompression` |

`test.sh` 还会跑 12 个 unittest 模块（记忆可靠性 / P2-P3 认知 / P4 经验 / 旧记忆迁移 / 邮件按钮 / 群行为 / 找图反查 / 群管理 / 群资源 / 媒体运行时 / 官方抽卡）、`benchmarks/memory/bench_engine.py`（确定性场景流的记忆引擎 benchmark）与 `test/` 下 21 个离线脚本（测速管线、别名、卡片渲染、兑换码/X 自动源、web_fetch、问卷、找图反查/Lens、资源管理、群 WebUI 等）。

Lucima 与公开试聊的离线测试**不在 `test.sh` 中**，单独运行：

```bash
cd QQBot && python -m unittest test_lucima_bridge test_lucima_tools -v
# 试聊测试在仓库根运行（public_try.py 与 webui/ 都在根目录）：
PYTHONPATH=QQBot python -m unittest test_public_try -v
# 群聊璐茜玛确认卡回归在 test_group_behavior 中（已含于 test.sh）
```

## 安全模型

| 边界 | 规则 |
|------|------|
| 权限系统 | 三层角色（管理员/会员/普通），按平台选身份表（`SUPERUSERS`/`VIP_USERS` 或 `QQ_OFFICIAL_SUPERUSERS`/`QQ_OFFICIAL_VIP_USERS`），schema 过滤 + 执行层硬拦截纵深防御 |
| 代码执行 | `python3 -I` 隔离 + 正则匹配 + AST 白名单三层过滤，分级限制（管理员 60s/16KB/256MB，会员 15s/16KB/128MB） |
| 文件访问 | 只在用户工作区内，拒绝路径遍历（`..`, `~`, `/etc/`）；配额 80% 预警、超限进入清理协议 |
| 网络 | 仅通过预定义工具（SearXNG、`web_fetch` 内置 SSRF 防护 + 可选浏览器兜底、`download_repo` 仅 HTTPS） |
| 生成内容 | 画图/语音台词先过 LLM 内容审查；TTS 有字符硬顶与计费上限；资产按角色配额与 LRU 淘汰 |
| 隐私 | per-user 隔离，本地存储，不上传第三方（除模型 API 调用），工具调用审计 JSONL |
| 双渠道身份 | 官方渠道用不透明 openid 与独立权限表，不会与 QQ 号身份串号；私密数据（会话/好感/角色）只在私聊渲染 |

### 权限系统

通过环境变量配置用户层级；官方渠道读另一套 openid 名单：

| 角色 | 配置方式 | 权限范围 |
|------|---------|---------|
| **管理员** | `SUPERUSERS` / `QQ_OFFICIAL_SUPERUSERS` | 42 个静态工具（含 `shell_exec`），`execute_code` 60s/16KB/256MB，2GB 工作区，10 个特殊会话，10 个自创角色，每日画图/语音各 50，影音资产 1GB |
| **会员** | `VIP_USERS` / `QQ_OFFICIAL_VIP_USERS` | 41 个（含 `web_fetch`、`download_repo`、受限 `execute_code`），500MB 工作区，3 个特殊会话，3 个自创角色，每日画图/语音各 10，影音资产 300MB |
| **普通用户** | 默认 | 37 个基础工具（搜索/天气/地图/文件/娱乐/养成查询），100MB 工作区，1 个特殊会话，1 个自创角色，每日画图/语音各 3，影音资产 100MB |

工具权限通过请求时的 schema 过滤和执行时的权限检查共同控制。角色、创作、剧情、群聊等场景另按本轮条件授权。

详见 `QQBot/agent/config/WORKSPACE.md`、`AGENTS.md` 与 `QQBot/agent/permissions.py`。

## 安装 NapCat（详细）

```bash
bash napcat.sh --docker n     # Rootless Shell 安装（推荐）
bash napcat.sh --docker y     # Docker 安装
```

安装后：
1. 在 NapCat WebUI 登录 QQ
2. 配置反向 WebSocket：`ws://127.0.0.1:8081/onebot/v11/ws`
3. 设置 Access Token 与 `.env` 一致

## Docker 部署

```bash
# 启动 SearXNG + QQBot 两个服务
docker compose up -d

# 仅 SearXNG
docker compose up -d searxng
```

Docker Compose 包含两个服务：
- `searxng` — 搜索引擎（容器 8080 → 宿主 8082）
- `qqbot` — NapCat + NoneBot 主服务（8080/8081/6099 等端口）

> vLLM 不是 compose 服务：`vllm-start.sh` 只是手动拉起 vLLM 推理服务的脚本（默认 8000 端口），需要本地推理时再单独执行。

## 常见问题

### Docker 安装失败（国内云服务器）

**现象**：在腾讯云、阿里云等国内云服务器上执行 `bash napcat.sh --docker y` 或 `get-docker.sh` 时，出现 `Connection reset by peer` 或下载超时。

**原因**：Docker 官方安装脚本从 `download.docker.com`（AWS/Akamai 海外 CDN）下载 GPG 密钥和软件包，国内云服务器的网络出口受 GFW 限制，TCP 连接会被重置。

**解决方法（任选一种）**：

方法一：直接使用系统包管理器安装（推荐）
```bash
# Ubuntu/Debian（腾讯云 apt 镜像已包含 Docker）
sudo apt-get install -y docker.io docker-compose-v2
sudo systemctl enable docker --now
```

方法二：使用 Aliyun 镜像安装
```bash
sudo curl -fsSL https://get.docker.com -o get-docker.sh
sudo sh get-docker.sh --mirror Aliyun
```

方法三：手动配置 Docker 镜像源
```bash
# 先通过 apt 安装 docker，再配置国内镜像加速
sudo apt-get install -y docker.io
sudo tee /etc/docker/daemon.json <<EOF
{
  "registry-mirrors": [
    "https://docker.1ms.run",
    "https://docker.xuanyuan.me"
  ]
}
EOF
sudo systemctl restart docker
```

> **注意**：`napcat.sh` 对 Docker Hub 镜像拉取（`docker pull`）已内置代理测速（`docker.1ms.run` 等），但 Docker 本身的安装步骤（`get-docker.sh`）未走代理。如果遇到安装失败，先用上述方法手动安装 Docker，再运行 `napcat.sh`。

---

### NapCat 反向 WebSocket 403 错误

**现象**：
- NoneBot 日志：`WebSocket /` 返回 403
- NapCat 报错：`ws://localhost:8081` 连接失败 (403)

**原因分析**：

1. **路径不匹配（首要原因）**：NoneBot 的 OneBot 适配器将反向 WebSocket 端点注册在 `/onebot/v11/ws/`，而非根路径 `/`。NapCat 如果配置为 `ws://localhost:8081`（即请求 `/`），FastAPI 找不到对应路由，返回 403。

2. **Access Token 未传递或错误**：即使路径正确，如果 NapCat 没有携带 `ONEBOT_ACCESS_TOKEN`（通过 `Authorization: Bearer <token>` 请求头或 `?access_token=<token>` 查询参数），NoneBot 也会因鉴权失败返回 403。

**解决方法**：

**步骤 1**：修改 NapCat 的反向 WebSocket 地址为正确路径
```
ws://127.0.0.1:8081/onebot/v11/ws/
```

**步骤 2**：在 URL 中携带 access token（两种方式任选一种）

方式 A — 查询参数：
```
ws://127.0.0.1:8081/onebot/v11/ws/?access_token=你的ONEBOT_ACCESS_TOKEN
```

方式 B — 单独配置 token 字段（如果 NapCat WebUI 支持）：
- WebSocket 地址：`ws://127.0.0.1:8081/onebot/v11/ws/`
- Access Token：与 `.env` 中 `ONEBOT_ACCESS_TOKEN` 一致

**步骤 3**：确认 NoneBot 已加载 OneBot 适配器
```bash
nb plugin list
```
应能看到 `nonebot_adapter_onebot`。检查 `bot.py` 确保已注册适配器：
```python
from nonebot.adapters.onebot.v11 import Adapter as OneBotV11Adapter
driver.register_adapter(OneBotV11Adapter)
```

**步骤 4**：检查 NoneBot 启动日志
成功加载适配器后，启动日志应打印：
```
OneBot V11 | WebSocket Server listening on ws://0.0.0.0:8081/onebot/v11/ws/
```
确保 NapCat 的地址与此日志中的路径完全一致。

**步骤 5**：验证 Token 一致性
确保 `QQBot/.env` 中的 `ONEBOT_ACCESS_TOKEN` 与 NapCat 配置的 token **完全一致**（注意无多余空格、换行）。Token 中的 `~` 等特殊字符在 URL 中是安全的，直接使用即可。

---

### SearXNG 容器启动 / 搜索失败

**现象一：`docker pull searxng/searxng:latest` 超时或 `Connection reset by peer`**

**原因**：与 Docker 安装类似，GFW 阻断了对 Docker Hub（海外 CDN）的访问。

**解决**：给 Docker 配置镜像加速器（任选一种）：

方案 A — 全局配置 registry-mirrors（推荐，一劳永逸）：
```bash
sudo tee /etc/docker/daemon.json <<'EOF'
{
  "registry-mirrors": [
    "https://docker.1ms.run",
    "https://docker.xuanyuan.me",
    "https://docker.mybacc.com",
    "https://dytt.online"
  ]
}
EOF
sudo systemctl restart docker
```
配置后直接 `docker pull searxng/searxng:latest` 即可，Docker 会自动按顺序重试各个镜像。

方案 B — 手动通过代理拉取：
```bash
docker pull docker.xuanyuan.me/searxng/searxng:latest && \
docker tag docker.xuanyuan.me/searxng/searxng:latest searxng/searxng:latest
```

> **注意**：单个代理（如 `docker.1ms.run`）可能没缓存特定镜像，换一个试试。如果都不行，用方案 A 让 Docker 自动重试。

**现象二：容器运行中但搜索无结果 / 超时**

```bash
# 检查容器状态
docker logs searxng --tail 50

# 测试 API
curl "http://localhost:8082/search?format=json&q=test"
```

**原因**：SearXNG 默认引擎（Google / DuckDuckGo / Wikipedia 等）在国内全部不可用，`settings.yml` 中已只启用 Bing。但 Bing 在国内有时也会间歇性超时。

**解决**：等几分钟重试；或者编辑 `searxng/settings.yml` 添加国内可用的搜索引擎（如百度），然后 `docker compose restart searxng`。

**现象三：容器退出 / 反复重启**

```bash
docker compose up searxng   # 前台运行看报错
docker compose run --rm searxng cat /etc/searxng/settings.yml  # 验证挂载
```

常见原因：`settings.yml` YAML 格式错误（缩进必须用空格不能用 tab）、端口 8082 被占用。

**QQ 消息发送超时 (retcode 1200)？**
- 已内置重试机制 + 智能拆分（300 字符 / 块 + 1s 间隔）
- 如仍出现，增大 `.env` 中的间隔时间或减小 chunk 大小

**模型路由不生效？**
- 检查 `QQBot/config/models_settings.json` 中 model 字段非空
- 留空则所有模型回退到 `.env` 的 DeepSeek 默认配置

**图片分析不可用？**
- 编辑 `models_settings.json` 的 `MULTIMODAL_MODEL` 部分
- 填入支持 OpenAI 兼容 vision API 的服务（如 GPT-4V, Claude Vision）
- 未配置时图片仅返回尺寸 / 格式等基本信息

**音频/语音分析不可用？**
- 编辑 `models_settings.json` 的 `AUDIO_MODEL` 部分
- 配置支持音频的多模态模型（如 qwen3-omni-flash，通过 DashScope 原生 API）
- 需要 `ffmpeg` 和 `pilk`（SILK 解码）已安装
- 未配置时音频仅返回元数据（格式/时长/采样率）

**画图 / 语音生成不可用？**
- 编辑 `models_settings.json` 的 `IMAGE_GEN_MODEL` / `TTS_MODEL` 段（DashScope 原生接口）
- 需要先在阿里云百炼开通 `qwen-image` 与 `qwen-audio-tts` 权限
- 生成受好感等级门（图 Lv4 / 语音 Lv5）与每日配额（3/10/50）约束

**官方渠道收不到消息 / 发不出消息？**
- 检查 `.env` 的 `QQ_BOTS` 是否配置，且 `intent` 里 `c2c_group_at_messages` 已开启（官方渠道只投递单聊与群 @ 消息）
- 官方渠道被动回复有配额（单聊 4 次/60 分钟、群 5 次/5 分钟），超出的消息会被丢弃并打 WARNING；「正在思考…」会独立占用一次
- 面板仪表盘「QQ 官方路由」卡片可看连接状态 / 消息计数；状态文件是 `QQBot/data/official_status.json`

## 📖 扩展阅读

**设计与实施文档（仓库根目录）**

- [LUCIMA.md](LUCIMA.md) — Lucima（璐茜玛）星陨账号工具：桥接部署、扫码授权、命令/自然语言确认卡、长任务与每日托管、商店刷新与命中购买
- [Bond-System-Design.md](Bond-System-Design.md) — 角色养成 / 双平面路由 / 影音与剧情（P0–P5 全阶段已实施）
- [Story-Knowledge-Base-Design.md](Story-Knowledge-Base-Design.md) — 原作剧情知识库（构建、检索、注入门控）
- [Voice-System-Design.md](Voice-System-Design.md) — 三层音色架构（设计稿）
- [Cache-Hit-Rate-Plan.md](Cache-Hit-Rate-Plan.md) — 提示词分层与缓存命中率优化
- [Memory-Optimization-Plan.md](Memory-Optimization-Plan.md) / [Profile-Fact-Extraction-Plan.md](Profile-Fact-Extraction-Plan.md) — 记忆与画像抽取
- [Web-UI-Plan.md](Web-UI-Plan.md) — 管理面板设计

**开发文档**

- [DOCUMENTATION.md](QQBot/DOCUMENTATION.md) — 完整项目文档（架构 / 内核分层 / 模块详解 / 数据流 / 多模态 / 模型 / 面板 / 演进历史）
- [PLAN.md](QQBot/PLAN.md) — Agent 架构设计决策记录
- [docs/qqbot-official-buttons-design.md](docs/qqbot-official-buttons-design.md) — QQ 官方渠道消息按钮：功能盘点 + 接入设计（**设计稿，尚未实施**）
- [docs/qqbot-api-v2-full-docs.md](docs/qqbot-api-v2-full-docs.md) — QQ 官方 API v2 离线全量文档（192 章）
- [docs/更新日志.md](docs/更新日志.md) — 按提交日期汇总的开发者更新日志
- [WORKSPACE.md](QQBot/agent/config/WORKSPACE.md) — 安全模型与能力边界
- [AGENTS.md](QQBot/agent/config/AGENTS.md) — Agent 编排规则


### 记忆与上下文可靠性（2026-11-02）

- 特殊会话压缩使用原子 committed_context.json，提交前保留原历史；压缩期间历史变化则取消本次写回。
- Agent 每次工具循环请求均检查消息、工具定义、输出预留和多模态估算预算；按完整用户轮次缩减历史，无法安全容纳时明确返回提示。
- 画像抽取保留未确认队列和固定批次边界，成功后才移除；批次 ID 与证据 ID 持久化去重，避免重叠窗口强化。解析失败有限重试；启动恢复扫描无需新消息，失败按持久化退避重试。
- 用户在抽取期间编辑画像或记忆时丢弃旧结果，避免覆盖修正。
- 验证入口：`cd QQBot && python -m unittest test_context_memory_phase1 -v`，另运行 `python test_agent.py` 和 `python benchmarks/memory/bench_engine.py`。
- 当前边界：单个机器人实例拥有抽取队列，支持 WebUI 并发画像编辑；Linux/WSL advisory locks、内容版本检查和恢复日志保护已接入写入口。精确供应商 tokenizer 仍待后续阶段。图片预算为保守估算，不保证所有供应商的精确计数。旧版本回滚前应先导出压缩后的会话，因为旧加载器不认识 committed_context.json。

#### P0/P1 验收与恢复

- 平台来源 ID 由 platform/self_id/group_id/user_id/message_id 组成，贯穿抽取队列；缺少消息 ID 的内部调用使用独立生成 ID。
- 画像和 tiers 使用预写事务日志；部分提交在重放前恢复，外部非协调编辑冲突则停止恢复并告警，不覆盖新数据。
- 启动后每 30 秒扫描待处理队列，失败冷却从 60 秒递增到最多 1800 秒；`_profile_recovery_status.json` 记录积压、在途及最老等待时间。
- 日常 `bash test.sh` 已包含可靠性测试。离线基线：`cd QQBot && python benchmarks/reliability/run.py /tmp/p01-result.json`；已保存 `benchmarks/reliability/baseline_p01.json`，含源码 SHA-256 和解释器版本。
- 基线只证明离线正确性与受控场景约束保留，不表示真实模型问答质量改善；现有低频事件 canary 仍待后续阶段。
- 本实现使用 Linux/WSL 的 fcntl，暂不支持直接在原生 Windows Python 运行；不支持多个 bot 实例同时消费同一用户抽取队列。


## 记忆与上下文 P2/P3（2026-11-02）

新运行时按用户、平台/机器人、群聊、角色及特殊会话隔离记忆；支持 `/记忆 列表`、`历史 <id>`、`修正 <id> <内容>`、`删除 <id>`、`清空 确认`、`暂停/恢复`。纠正与遗忘会使旧抽取和本范围派生上下文失效。`/clear` 清理工作上下文和任务状态，保留长期事实。

新增持久 TaskState、独立分段摘要、相关历史回读和可选资料共享注入预算。旧记忆不自动迁入；删除命令不删除旧档案、影音、任务日志和备份。详细行为、验收命令和上线边界见 `docs/P2-P3实施验收记录.md`（本地文档）；确定性回归入口为 `QQBot/test_cognition_p23.py`。


### 旧记忆迁移

提供 `scripts/migrate_legacy_cognition.py`，默认只读预览，`--apply` 才备份并建立新库；必须显式提供用户范围映射。支持 P2/P3 启用前的幂等重跑与补迁，新库被运行时修改后拒绝覆盖。服务器已完成一次全量快照迁移，旧机器人继续运行，正式发布前需停写并再次补迁。操作与实测结果见本地 `docs/旧记忆迁移操作与验收.md`，测试为 `QQBot/test_legacy_migration.py`。


### P4 私有任务经验（开发机实现）

新增可信工具观察 → 私有候选 → 操作员复核 → 版本发布 → 受控检索闭环。默认 `EXPERIENCE_MODE=shadow`，只记录和审计，不影响回答；未验证的模型成功声明不会自动发布。经验与用户/角色/会话范围绑定，支持撤回、回滚、到期清理及与遗忘联动。

管理入口为 `scripts/experience_admin.py`，持久数据位于 `{USER_DATA_ROOT}/_experience/`。`mode off` 可关闭运行中已初始化的经验服务；`inject` 需先复核发布，最多注入 2 条、800 字符，并服从共享上下文预算。离线验收入口：`QQBot/test_experience_p4.py` 和 `QQBot/benchmarks/experience/run.py`；详细操作见本地 `docs/P4实施验收记录.md`。本阶段未部署服务器，合成检索成绩不代表真实模型任务效果。


## 群公告与入群欢迎

在 WebUI 的「群管理」选择目标群，进入「群公告与入群欢迎」即可分别切换群公告读取和入群欢迎，编辑欢迎模板并预览。点击「保存配置」后仅对当前群生效。星穹铁道实例在「星穹铁道 Bot → 群配置」中独立设置。

群公告读取默认开启，关闭后同时停用本群的公告命令和自然语言查询。入群欢迎默认关闭，关闭时仍保留模板。模板支持单行纯文本，最多 200 字。留空或点击「恢复默认」并保存即可使用默认欢迎语。

在目标群 @ 机器人或回复机器人后发送以下命令。只读当前群的 QQ 群公告。`/更新日志` 则读取 WebUI 维护的 `QQBot/data/changelog/changelog.json`，提交代码不会自动新增更新记录。

| 命令 | 用途 | 谁可以用 |
| --- | --- | --- |
| `/群公告` | 查看至多 3 条公告和入群须知 | 群成员 |
| `/群公告 最新` | 查看最新一条普通公告 | 群成员 |
| `/群公告 入群须知`、`/群公告 置顶` | 单独查看入群须知或置顶公告，限 QQ 官方渠道 | 群成员 |
| `/群公告 活动` | 按正文关键词“活动”筛选 | 群成员 |
| `/群欢迎 开`、`/群欢迎 关`、`/群欢迎 状态` | 管理本群自动欢迎，默认关闭 | 群主、群管理员、机器人管理员 |
| `/群欢迎 模板 欢迎{人数}位新朋友，请先阅读群公告。` | 设置单行纯文本，最长 200 字，自动提及新人 | 同上 |
| `/群欢迎 重置` | 恢复默认欢迎语，保留开关 | 同上 |

也可以直接问“帮我总结最新群公告”。模型通过 `get_group_announcements` 读取本群资料。腾讯渠道一次最多检索三页，每页 20 条，入群须知仅出现在首页。NapCat 通过 `_get_group_notice` 读取当前接口返回的普通公告，可能遗漏入群须知。长文会标明节选，图片只报告数量。

管理员可用自然语言要求“帮我开启入群欢迎，欢迎语设为欢迎加入攻略群”。`configure_group_welcome` 无参数时查询当前设置，修改时只生成预览。发起人需在本群 10 分钟内使用确认按钮或卡片中的 `/群操作` 命令，确认时重新核对权限和配置版本。上表的管理命令直接生效。

- **腾讯 QQ 机器人**需获群成员事件权限。在主实例 `QQBot/.env` 的 `QQ_BOTS` 对应账号内，将 `intent.group_members` 设为 `true`，保留已有订阅。星穹铁道实例在同一文件独立设置 `HSR_QQ_GROUP_MEMBERS=on`。修改订阅后重启对应实例。群主或管理员还需允许机器人主动发送消息。无需开启全量消息接收。
- **NapCat / OneBot V11** 监听批准或邀请入群后的 `group_increase` 通知，机器人需可在群里发言。
- 入群欢迎由真实成员加入事件触发。3 秒内的新人合并为一条，超过 5 人不逐一提及。官方渠道关闭 Markdown 时发送纯文本。遵守群安静时段、群和全局自动回复冷却及每日限额，跳过重复、过期或无法确认主动消息权限的事件，不补发。

接口参考 [腾讯群公告](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_announces.get.html)、[成员加入事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_member_add.html)、[机器人群内状态](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_bot_state.get.html)、[NapCat 接口表](https://napcat.napneko.icu/develop/)和 [OneBot 通知](https://github.com/botuniverse/onebot-11/blob/master/event/notice.md)。

## 独立群会话

群聊使用本群共享上下文，隔离个人特殊会话、私人画像原文、邮件和个人工作区。群主、群管理员和机器人管理员可以管理本群设置，切换内置人格仅限机器人管理员。

开启群接收后，机器人会参考最近 12 条旁听消息。遇到「这些」「上述」「给他介绍」「刚说的」等说法或明确引用时，最多参考 24 条，长消息仍受上下文字数限制。仅 @ 其他群友的消息可以作为上下文，不会单独触发机器人回复。能取得的引用原文会单独提供给模型，即使原消息已经超出旁听窗口。

- 群内 @机器人：`/群帮助`、`/群状态`、`/群人格 rubi`、`/群参与 仅召唤|跟随|自然`、`/群接收 开|关`、`/群安静 22:00-08:00|关`。
- 管理员用 `/群记忆` 查看公共记忆，`/群记忆 添加 内容` 或 `/群记忆 清空 确认` 管理。`/群重置` 和 `/群清除数据` 需在 10 分钟内通过按钮或 `/群操作` 令牌确认。清除群数据撤销本群来源事实，保留个人好感度。
- `/群功能 群币 开`、`/群功能 群好感 开` 分别启用群币和好感。收藏抽卡还需开启抽卡。`/群功能 淫乱榜 开` 开启玩梗统计，启用前请向成员说明会向百炼发送可接收的群聊文本和少量上文。开启后成员默认加入，达标后公开排名。点击「退出榜单」或发送 `/淫乱榜 退出` 隐藏本群各期名次，退出后仍能查榜并继续计分。`/淫乱榜 加入` 可恢复展示。
- 群聊智能体可以主动查询本群公开的群币、好感、淫乱度和榜单。成员通过 `/主页隐私` 或主页编辑器控制授权。智能体仅对可见成员重新排名。`/群榜` 和 `/淫乱榜` 的原有规则保留。
- `/群币`、`/群好感`、`/我的淫乱度` 由本人直接发送，结果会在群内回复。隐藏指标后，即使本人请求，智能体也不能代查该项。
- `/淫乱榜 近7天` 查看跨周排名，`/淫乱榜 规则` 查看条件，`/我的淫乱度` 在群内公开回复本人的分数和达标进度。榜单和主页会放大低分区间的差异，仍按原始分排名。
- WebUI「群管理」→「判官监控」按群和周期展示成绩分布、上榜人数、初筛与复判、请求耗时、重试、异常和已报告的 Token 用量。批次监控从升级后开始记录，不记录发言原文或成员身份。
- **升级提醒**　首次升级到默认加入版本时，旧版成员（包括曾退出者）会统一加入，保留的历史成绩按原周期参与排名。请提前告知群成员退出方式。升级后本人选择退出将持续生效，重启不会重置。群开关和主页隐私保持原设置。
- OneBot 同一 QQ 身份自动共用同人格好感度。官方渠道需在群中 `/绑定身份`，私聊 `/绑定群身份 绑定码`，由原群成员回群 `/确认绑定 绑定码 确认码`；10 分钟过期。关联使用私聊关系状态，临时关系保留且不相加。`/解除身份绑定` 可撤销。
- `/记住 我……` 显式记录本人事实；群中的明确自述还会保守抽取。私聊 `/个人记忆` 查看最近条目，`/删除记忆 编号` 删除，`/公开记忆 编号 确认` 授权跨群使用。群来源默认仅限来源群及本人私聊；旧私人画像和记忆继续私有，不自动迁移为公开。

`GROUP_DATA_ROOT` 默认是 `USER_DATA_ROOT` 的同级 `groups_store/`。SQLite 保存群配置、最近参与历史、群公共记忆、身份映射、带来源的共享用户事实、投递和去重记录；工作区位于该目录下的作用域哈希目录。备份时同时备份用户数据和群数据。旧群人格配置不自动导入，需管理员重新设定。

平台需实际投递普通消息，本群的接收开关才有效。自动参与遵守安静时段、冷却及每日限额。发送结果不确定时不会自动重发。

### 群聊图片、文件与分享卡片

- **看图**时可附图或引用图片后 @ 机器人，多图时指定“第二张”。机器人已收到同一成员刚发的图时，30 秒内可尝试结合简短追问识图。未收到原图时请明确引用或重新上传。
- **读文件**时附上文本或 PDF，或引用原文件后 @ 机器人说“总结这份 PDF”。`read_file` 和 `summarize_pdf` 仅能处理本轮获准的附件，不能浏览历史群文件列表。PDF 提取最多返回 8000 个字符，扫描件需要文字层。
- **分享与检索**支持引用 B 站分享卡片提问。缺少可用链接时会尝试核对预览图，无法确定作品时可补发原链接。群内可抓取公开 HTTPS 网页，按人格和实例使用剧情库及已发布的群媒体。

离线回归可在项目虚拟环境中执行 `cd QQBot && PYTHONPATH=..:. python -m pytest -q test_group_behavior.py test_group_notices.py test_mcp_contract.py ../test/test_group_webui.py`。


### WebUI资源管理

侧栏提供“知识库管理”和“人格表情包”：知识库支持JSON发布、人格绑定和已注册库的只读SQL；表情包支持按人格上传静态图片、预览、下架。两者复用WebUI管理员登录。资源与机器人共用PERSONA_RESOURCE_REGISTRY（推荐绝对路径），默认QQBot/data/persona_resources/registry.json。上传图片需确认人工审核与发布权限；下架只撤销引用，保留底层文件。完整方案的实际完成度见docs/sticker-and-story-kb-design.md的当前实现状态表。


### 图片与表情包

新增send_sticker、fetch_image、discover_images；WebUI“人格表情包”可配置精确来源域、审核抓取图片、查看投递记录、启用官方私聊主动贴图。群主动贴图由管理员通过 `/群主动贴图 开|关` 设置，默认关闭。新图必须人工批准，未知投递结果不自动重发。下载动图规整为静态首帧。详见docs/sticker-and-story-kb-design.md文末实施补充。
