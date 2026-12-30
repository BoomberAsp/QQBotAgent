"""Single source for OpenAI tool definitions used by both Host and workers."""
from tools.character_rating import SCOPES as RATING_SCOPES

effect_properties = {
    "effect": {"type": "string", "enum": ["immunity", "hit_rate", "effect_hit", "status", "dispel",
                                                  "action_gauge", "cooldown", "status_duration"],
               "description": "要查的效果；可只传 status"},
    "operation": {"type": "string", "enum": ["auto", "grant", "increase", "decrease", "remove", "dispel", "any"]},
    "target": {"type": "string", "enum": ["any", "self", "allies", "team", "enemy"], "description": "allies 包含能覆盖队友的单体或群体效果"},
    "activation": {"type": "string", "enum": ["any", "constant", "conditional"]},
    "status": {"type": "string", "description": "状态名称或内部 ID"},
    "keywords": {"type": "array", "items": {"type": "string"},
                 "description": "原文同一句都要包含的词或短语。可只传此项或与 any_keywords 组合。"},
    "any_keywords": {"type": "array", "items": {"type": "string"},
                     "description": "原文同一句至少包含其中一个词或短语，适合同义说法。"},
    "polarity": {"type": "string", "enum": ["any", "positive", "negative", "unclassified"], "default": "any"},
    "release_status": {"type": "string", "enum": ["released", "unreleased", "unknown", "all"], "default": "released"},
    "offset": {"type": "integer", "minimum": 0, "default": 0},
    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
}

GROWTH_PERIOD = {"type": "string", "enum": ["本周", "近7天", "今日", "上周", "本月"],
                 "description": "仅用于淫乱度，默认本周。"}
GROWTH_RANKS = ["余额", "累计", "好感", "收藏", "好运", "淫乱"]

PUBLIC = {
    "group_growth_stats": (
        "只读查询本群一位成员已公开的群币（余额和累计）、群好感（经验与等级独立授权）或淫乱度。"
        "真实 @ 优先，其次精确昵称，均无则查当前发言人。即使查本人也不返回隐藏字段。不会发消息。",
        {"type": "object", "additionalProperties": False, "required": ["metric"], "properties": {
            "metric": {"type": "string", "enum": ["群币", "好感", "淫乱度"]},
            "nickname": {"type": "string", "maxLength": 80, "description": "本群精确昵称，不要传账号或 ID。"},
            "period": GROWTH_PERIOD,
        }},
    ),
    "group_growth_leaderboard": (
        "只读查询本群智能体可见榜，每页 8 人，按公开成员重新排名，可能与 /群榜 不同。"
        "好感按当前群人格经验排名，收藏和好运仅指本群抽卡，淫乱榜还需达标且未退出。不会向群里推送榜单。",
        {"type": "object", "additionalProperties": False, "required": ["category"], "properties": {
            "category": {"type": "string", "enum": GROWTH_RANKS},
            "page": {"type": "integer", "minimum": 1, "maximum": 9999},
            "period": GROWTH_PERIOD,
        }},
    ),
    "lucima_diagnose": (
        "委派只读技术支持子代理排查 Lucima Tools 的报错或异常。先整理脱敏后的现象、报错原文和操作步骤，"
        "只传短文本，不含截图链接、账号、密码、令牌或原始日志。普通用法先查 lucima_manual。"
        "查最新版、下载渠道、四段测试版时也先用本工具，完整保留第四段，不把它填作 build_id。"
        "GitHub Releases 和源码最高版本均不能证明用户可更新的版本。"
        "也用于版本差异、功能缺失或更新后异常。platform 指使用工具的平台，群聊中问电脑版填 windows，只有机器人功能才填 qq。"
        "version 是 Lucima 版本，不填游戏或系统版本。根据本人描述或截图提供版本和渠道，不确定就留空，不能默认为服务器版。"
        "结果只转述适用版本、可能原因和步骤。用户版本不明应按条件回答，不展示内部路径。",
        {"type": "object", "additionalProperties": False, "required": ["question"], "properties": {
            "question": {"type": "string", "minLength": 3, "maxLength": 600},
            "platform": {"type": "string", "enum": ["qq", "windows", "android", "ios", "web", "unknown"]},
            "edition": {"type": "string", "enum": ["official", "enhanced", "bot", "unknown"]},
            "build_id": {"type": "string", "pattern": "^(?:[0-9a-fA-F]{7,40})?$",
                         "description": "仅填关于页明确标注的源码提交号，禁止传入用户标识。"},
            "version_source": {"type": "string", "enum": ["user", "screenshot", "log", "context", "inferred", "unknown"]},
            "compare_version": {"type": "string", "pattern": r"^(?:[vV]?[0-9]{1,3}(?:\.[0-9]{1,4}){2,3})?$",
                                "description": "用户明确对比两个官方版本时，version 填主版本，这里填参照版本。"},
            "version": {"type": "string", "pattern": r"^(?:[vV]?[0-9]{1,3}(?:\.[0-9]{1,4}){1,3})?$"},
        }},
    ),
    "search_web": (
        "搜索互联网获取信息（天气、新闻、百科等），通过SearXNG聚合多引擎结果",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词。支持中文和英文。查天气请包含'天气'+城市名"},
                "num_results": {"type": "integer", "description": "返回结果数量，默认5条", "default": 5},
            },
            "required": ["query"],
        },
    ),
    "web_fetch": (
        "抓取指定网页URL的内容并提取纯文本。仅支持HTTPS。当搜索无结果或需要完整页面内容时使用。",
        {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要抓取的网页URL（必须是HTTPS链接）"},
            },
            "required": ["url"],
        },
    ),
    "calculate_speed": (
        "根据战斗行动值数据计算敌方速度。输入可为「模版文本」或 parse_battle_screenshots 的返回结果。"
        "当用户没有截图、或不愿上传截图时，引导用户按以下模版文本格式粘贴战斗数据：\n"
        "我方\n角色名1 初始行动值 结束行动值 速度\n角色名2 初始行动值 结束行动值 速度\n"
        "（至少一名我方角色需提供速度）\n"
        "敌方\n敌方名1 初始行动值 结束行动值\n敌方名2 初始行动值 结束行动值\n"
        "⚠️ 速度填0表示未知。示例：\n"
        "我方\n兔子 0 100 220\n盖儿 3 56 0\n敌方\n金人司阍 0 88\n丰饶灵兽 0 77",
        {
            "type": "object",
            "properties": {"battle_data": {"type": "string", "description": "战斗数据(含我方/敌方行动值)，模版文本或 parse_battle_screenshots 输出"}},
            "required": ["battle_data"],
        },
    ),
    "compare_speed_probability": (
        "《星陨计划》开场乱速。给出两名角色的速度并询问谁先动、抢先概率时调用。"
        "双方独立均匀获得 0%～5% 的初始行动值，仅按速度自然跑条，忽略技能、装备等额外干预。"
        "返回较慢一方先于较快一方行动的概率，参数顺序任意。同速各 50%，快速方速度达到慢速方的 20/19 时为 0%。",
        {
            "type": "object",
            "properties": {
                "speed_1": {"type": "integer", "minimum": 1, "description": "第一名角色的正整数速度"},
                "speed_2": {"type": "integer", "minimum": 1, "description": "第二名角色的正整数速度"},
            },
            "required": ["speed_1", "speed_2"],
        },
    ),
    "list_characters": (
        "筛选 Ark Re:Code 角色列表。回答哪些角色属于某属性或职业、最近上线、以及未上线角色时使用。"
        "同字段多选为任一匹配，属性和职业同时匹配。"
        "问最近上线时传 release_status=released；结果已排序，未上线同权置顶。"
        "根据返回的 ID 查询单个角色详情。",
        {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "按名称、别名或角色 ID 搜索"},
                "element": {"type": "array", "items": {
                    "type": "string", "enum": ["火", "水", "木", "光", "暗", "未知"],
                }},
                "job": {"type": "array", "items": {
                    "type": "string", "enum": ["战士", "术士", "重装", "医疗", "狙击", "先锋", "未知"],
                }},
                "release_status": {"type": "string", "enum": ["unreleased", "released", "unknown"]},
                "sort": {"type": "string", "enum": ["release_desc", "release_asc"], "default": "release_desc"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            },
        },
    ),
    "search_character_effects": (
        "按技能原文或结构化效果反查 Ark Re:Code 角色。未收录为独立效果的机制用原文关键词。"
        "例如禁止反击用 keywords=[反击]、any_keywords=[无法,禁止,不会被,不能]。"
        "原文模式可按角色和上线状态筛选，省略 effect/status 和其他结构化筛选。"
        "用命中原句核对作用范围和条件，区分敌方无法反击与单次攻击不会被反击。"
        "普通阵容建议只列已上线角色。查机制是否存在且已上线结果没有直接证据时，可用 release_status=all，注明上线状态。"
        "状态索引没有结果时改查原文，避免将通用驱散当作专门限制。"
        "已收录的技能、被动、觉醒和特殊 Buff 可用结构化参数。"
        "问哪些角色能给队友上免疫，使用 effect=immunity,operation=grant,target=allies；"
        "问自带命中率用 effect=hit_rate,target=self，效果命中用 effect=effect_hit。"
        "具体正负状态用 effect=status,status=状态名或ID；施加用 grant，解除用 remove。"
        "通用驱散正向状态或净化负向状态用 effect=dispel 和 polarity=positive 或 negative。"
        "拉条/推条用 effect=action_gauge 加 increase/decrease；延长技能冷却用 effect=cooldown，"
        "延长状态回合用 effect=status_duration，两项都传 increase。"
        "按证据给出条件与来源。目标未知时说明；公式和条件型加成按原条件表述。",
        {"type": "object", "properties": {**effect_properties,
         "role": {"type": "string", "description": "可选，核对单个角色的名称、别名或 ID"}}},
    ),
    "lookup_character_rating": (
        "查询星陨角色的社区综合强度，用于比较、抽取养成和给已核对机制的配队或反制候选排序。"
        "传角色全名、别名或 ID，可同时查多位。省略角色只能得到综合候选。"
        "标明返回的来源和日期。当前只有综合评级，不能把它当作某玩法评级、克制证据或自动战斗表现。"
        "未收录不能推断为低强度，别名歧义时核对角色。只问技能或剧情时不用。",
        {"type": "object", "additionalProperties": False, "properties": {
            "roles": {"type": "array", "minItems": 1, "maxItems": 12,
                      "items": {"type": "string", "minLength": 1, "maxLength": 64},
                      "description": "角色名、别名或 ID。省略时列出少量综合候选。"},
            "scope": {"type": "string", "enum": list(RATING_SCOPES), "default": "overall",
                      "description": "问题的玩法场景，用于提示综合评级与场景评级的区别。"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 12, "default": 8,
                      "description": "省略 roles 时最多返回多少候选。"},
        }},
    ),
    "search_bond_effects": (
        "按装备效果原文或结构化效果反查 Ark Re:Code 的神器／羁绊。"
        "用 keywords 传同一句必含词，any_keywords 传同一句择一的近义词。"
        "原文模式可按装备名称和上线状态筛选，省略结构化效果参数。"
        "用原文核对触发条件和对象，状态索引没有结果时也可查原文。"
        "免疫用 immunity；普通命中率用 hit_rate，效果命中用 effect_hit。"
        "指定正负状态用 effect=status 加状态名称或 ID；施加用 grant，解除用 remove。"
        "驱散敌方增益用 dispel,target=enemy,polarity=positive；净化我方减益用 dispel,polarity=negative。"
        "拉条/推条用 action_gauge 加 increase/decrease；技能冷却用 cooldown，状态回合用 status_duration。"
        "self 指装备者。注明触发条件、概率、随机选择和装备职业；带强化参数时按基础效果表述。"
        "默认只查已确认上线的羁绊。若有结果因上线状态被过滤，回答时说明筛选范围。"
        "查单个已知羁绊的图鉴详情用 bond_detail。",
        {"type": "object", "properties": {**effect_properties,
         "bond": {"type": "string", "description": "可选，核对单个羁绊的名称、别名或 ID"}}},
    ),
    "character_detail": (
        "查询 Ark Re:Code（星陨计划）的公开角色图鉴。用来查询单个角色的技能、倍率、属性、天赋和潜能。"
        "只发角色名时，先结合上下文确认是在查询本游戏图鉴。剧情关系和世界观优先用本轮可用的 story_search。"
        "用户问怎样拿技能卡时，告知私聊发送 /角色详情 角色名，群里 @ 机器人后发送同一命令，例如 /角色详情 夏妮。"
        "技能包含在这张角色卡内。私聊要机器人直接发卡时调用本工具，以工具的发送回执为准。只有文字结果时，按实际结果回答并提供取卡命令。"
        "群聊中本工具返回文字资料，需要图片时让用户发上述命令。群图片功能关闭时，命令返回文字。",
        {
            "type": "object",
            "properties": {
                "character_name": {"type": "string", "description": "角色名或别名"},
            },
            "required": ["character_name"],
        },
    ),
    "bond_detail": (
        "查询 Ark Re:Code 羁绊（Bond/神器）的详细资料（类别、星级、攻击/生命、羁绊技能、"
        "获取方式、出售价格、经验值、上线时间）。"
        "当用户只发送一个羁绊名/别名（如「驰骋的快感」「复活甲」「Pleasure of Exploration」）"
        "而没有其他请求时，调用此工具返回该羁绊详情。",
        {
            "type": "object",
            "properties": {
                "bond_name": {"type": "string", "description": "羁绊名或别名"},
            },
            "required": ["bond_name"],
        },
    ),
    "redeem_code": (
        "查询游戏兑换码。默认返回当前有效的限时兑换码（含兑换内容与有效期）"
        "及 7 天内刚过期的限时码；scope=long_term 返回长期有效（无过期时间）"
        "的兑换码；scope=all 返回两类。当用户询问兑换码相关问题时使用此工具，"
        "用户明确提到「长期兑换码」「永久码」时用 scope=long_term。",
        {
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": ["time_limited", "long_term", "all"],
                    "description": "time_limited=限时兑换码（默认）；long_term=长期兑换码；all=全部",
                    "default": "time_limited",
                },
            },
            "required": [],
        },
    ),
}
