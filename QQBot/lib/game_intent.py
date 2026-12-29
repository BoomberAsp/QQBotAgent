"""Intent for questions addressed to a persona with a bound game."""
import re


GAMEPLAY_TOOLS = frozenset({
    "character_detail", "list_characters", "bond_detail", "calculate_speed", "parse_battle_screenshots",
    "compare_speed_probability",
    "search_character_effects", "search_bond_effects", "lookup_character_rating",
})
_ARK_BATTLE = re.compile(
    r"乱速|亂速|luansu|行动条|行动值|跑条|拉条|推条|团战测速|/测速|抢速|首动|"
    r"(?:速度|\d+速).{0,24}(?:谁先|先手|先动)|(?:谁先|先手|先动).{0,24}(?:速度|\d+速)",
    re.I,
)


def ark_battle_topic(text):
    return isinstance(text, str) and bool(_ARK_BATTLE.search(text))


_MECHANICS = re.compile(
    r"玩法|攻略|游戏机制|配队|配装|装备推荐|抽不抽|值得抽|值得养|怎么养|怎么打|怎么配|强度|倍率|"
    r"面板|词条|材料|升星|培养|突破|数值|属性|战意|速度阈值|伤害计算|遗器|光锥推荐"
)
_SKILL = re.compile(r"技能|羁绊效果")
_EFFECT = re.compile(r"免疫|命中率|效果命中|状态命中|基础命中|普通命中|驱散|净化|推条|拉条|行动值|冷却|"
                     r"[正负]向状态|增益|减益|眩晕|晕眩|沉睡|沉默|沉眠|灼烧|中毒|流血|禁疗|护盾|无敌|潜伏|反[击擊]|追[击擊]|"
                     r"状态(?:回合|持续时间)|技能延长|\b(?:de)?buffs?\b", re.I)
_EFFECT_LOOKUP = re.compile(r"(?:哪些|哪个|哪件|哪张|什么|有哪|有没有|筛选).{0,24}(?:角色|羁绊|神器)|"
                            r"(?:角色|羁绊|神器).{0,24}(?:哪些|有谁|有吗)|"
                            r"谁.{0,12}(?:能|会|可以|自带|有|推条|拉条|驱散|净化)|反查|免疫\s*buff", re.I)
_STATUS_OPERATION = re.compile(r"施加|附加|驱散|净化|延长.{0,8}(?:技能|状态)")
_ARK_RECOMMENDATION = re.compile(
    r"克制.{0,16}(?:角色|阵容|的|吗)|反制.{0,16}(?:谁|角色|阵容|的|吗)|(?:怎么|如何)(?:克制|反制)|"
    r"(?:谁|哪个|哪位).{0,4}(?:更强|更好用|值得练)|先练谁|轮椅|"
    r"全自动|不(?:用|吃|去)操作|自动(?:进攻|防守|阵容|队)|"
    r"^\s*(?:竞技场|JJC|GVG|RTA|PvE)(?:进攻|防守)?[？?\s]*$",
    re.I,
)
_ARK_FOLLOWUP = re.compile(r"(?:竞技场)?(?:进攻|防守)|自动|挂机|全角色都有")
_ARK_RATING_GUIDANCE = (
    "问星陨角色强度、抽取、克制或阵容时，用 lookup_character_rating 查角色或已筛出的候选，"
    "引用表名和日期。表中只有社区综合评级，场景不匹配时注明，未收录不代表弱。"
    "克制先确认角色别名，然后用 character_detail 和可用的效果工具核对目标触发条件，"
    "按能打断的机制筛人，再参考评级排序。属性克制不足以推出角色克制，技能没有核实就不要报数值或断言。"
    "群聊按本轮发问人和引用保留进攻/防守、角色库、手动/自动限制，已说明的条件不要再问。"
    "全自动进攻要说明适合打的对手、AI首轮、装备门槛或翻车点。只推荐机制能核实的候选，"
    "资料不足时说明阵容待验证，不能因为角色评级高或都有被动就称为万能队。"
)
_BOND_STATUS_LOOKUP = re.compile(r"(?:哪些|什么|有没有|有无).{0,6}(?:自带|附带|带有|带|提供).{1,20}的(?:羁绊|神器)")
_RELEASE = re.compile(r"卡池|复刻|上线时间|实装时间|(?:何时|什么时候|几号)(?:上线|实装|出(?=[？?\s]|$))|上线了吗|实装了吗")
_STORY = re.compile(r"剧情|世界观|主线|支线|身世|设定|经历|结局|后来发生|人物关系|台词|对白|出场")
_RELATIONSHIP = re.compile(
    r"(?:认识|认得|见过|听说过)(?P<name>[\w·・ -]{2,24}?)(?:吗|么|嘛|[?？]|$)"
    r"|(?:和|跟).{2,20}(?:什么关系|怎么认识|熟吗)"
)
_GENERIC_TARGETS = {"我们", "自己", "你们", "大家", "他们", "她们", "这人", "我吗", "你吗"}
_QUESTION_END = re.compile(
    r"(?:最近|现在|如今|后来|最后|目前)?(?:过得)?"
    r"(?:怎么样了?|如何|咋样了?|怎么了|还好吗|还活着吗|在哪(?:里)?|去哪了|是谁|是什么样的人|有消息吗|呢)$"
)
_TIME_CUE = re.compile(r"最近|现在|如今|后来|最后|目前")
_REFERENCE = {"他", "她", "它", "这人", "那人", "这位", "那位", "这件事", "那件事", "这个角色", "那个角色"}
_ORDINARY_SUBJECT = {"我", "你", "大家", "我们", "你们", "今天", "明天", "昨天", "天气", "今天天气"}


def game_intent(text, *, in_character=True, game='ark_re'):
    """Classify explicit game cues and in-character relationship questions."""
    text = (text or "").strip()
    if not text or text.startswith(("/", "#", "／")):
        return ""
    story = False
    gameplay = False
    for clause in re.split(r"[。！!；;\n]|[？?](?=\s*\S)", text):
        match = _RELATIONSHIP.search(clause) if in_character else None
        relationship = match and (match["name"] or "") not in _GENERIC_TARGETS
        story_clause = bool(_STORY.search(clause) or relationship)
        story |= story_clause
        effect_lookup = (game == 'ark_re' and (
            ark_battle_topic(clause) or _BOND_STATUS_LOOKUP.search(clause)
            or (_EFFECT_LOOKUP.search(clause) and (_EFFECT.search(clause) or _STATUS_OPERATION.search(clause)))
        ))
        gameplay |= bool(_MECHANICS.search(clause) or effect_lookup
                         or (not story_clause and (_SKILL.search(clause) or _RELEASE.search(clause)
                             or (game == "ark_re" and _ARK_RECOMMENDATION.search(clause)))))
    if story and gameplay:
        return "mixed"
    return "story" if story else "gameplay" if gameplay else ""


def _mentioned_entities(text, entities):
    """Keep distinct mentions and prefer a full title over an overlapping short name."""
    found, spans = set(), []
    text = text.casefold()
    for name in sorted(entities, key=lambda item: (-len(item), item)):
        pattern = re.escape(name)
        if name.isascii():
            pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
        for match in re.finditer(pattern, text):
            start, end = match.span()
            if not any(start < right and end > left for left, right in spans):
                spans.append((start, end))
                found.add(entities[name])
    return found


def classify_group_followup(text, *, entity_terms, related_context, game='ark_re'):
    """Resolve undecided turns using the bound corpus and one scoped conversation anchor."""
    phrase = re.sub(r"^(?:请问|想问(?:一下)?|你觉得)[：:\s]*", "", text.strip()).rstrip("？?。！! ")
    if not phrase or len(phrase) > 80 or phrase.startswith(("/", "#", "／")):
        return "undecided", text
    if game == "ark_re" and _ARK_FOLLOWUP.fullmatch(phrase):
        prior = game_intent(related_context(), in_character=False, game=game)
        return ("gameplay" if prior in {"gameplay", "mixed"} else "undecided"), text
    suffix = _QUESTION_END.search(phrase)
    subject = (phrase[:suffix.start()] if suffix else phrase).strip(" 「」『』《》\"“”")
    stripped = re.sub(r"^那(?:么)?\s*", "", subject)
    if subject in _ORDINARY_SUBJECT or stripped in _ORDINARY_SUBJECT:
        return "undecided", text

    entities = {name.casefold(): name for name in entity_terms() if len(name) >= 2}
    target = entities.get(subject.casefold()) or entities.get(stripped.casefold())
    reference = bool(suffix and (stripped in _REFERENCE or (not stripped and phrase.endswith("呢"))))
    if not (target or reference):
        return "undecided", text

    time_cue = _TIME_CUE.match(suffix[0]) if suffix else None
    time_context = f" {suffix[0]}" if time_cue else ""
    anchor = related_context()
    if target:
        same_target = target.casefold() in anchor.casefold()
        continuation = (stripped != subject and target.casefold() != subject.casefold()) or phrase.endswith("呢")
        if (same_target or continuation) and game_intent(anchor, in_character=False, game=game) == "gameplay":
            return "gameplay", text
        return "story", target + time_context

    if not anchor:
        return "undecided", text
    # Without a story entity or explicit game signal this may be an ordinary
    # conversation about a real person. Keep the ordinary model path in that case.
    matches = _mentioned_entities(anchor, entities)
    prior = game_intent(anchor, in_character=False, game=game)
    if len(matches) != 1:
        return ("clarify" if matches or prior else "undecided"), text
    return ("gameplay" if prior == "gameplay" else "story"), next(iter(matches)) + time_context


def game_reply_rule(intent, *, rating_available=False):
    advice = " " + _ARK_RATING_GUIDANCE if rating_available else ""
    if intent == "story":
        return (
            "本轮问的是原作人物、关系或剧情。以当前角色口吻先回应人物身份、关系或剧情经历，"
            "需要核对时查绑定作品的 story_search。技能、属性、配队和抽卡信息留给玩法问题。"
            "资料有明确在场证据才说自己认识或经历过；查不到就说不确定，避免编造交情或剧情。"
        )
    if intent == "gameplay":
        return "本轮问的是游戏玩法。先给技能、数值或实际操作的答案，可用玩法工具核实并保持当前语气。" + advice
    if intent == "mixed":
        return "本轮同时问剧情和玩法。按用户问题顺序分别回答，标明哪些是原作世界观，哪些是游戏机制。" + advice
    if intent == "undecided":
        return ("如果确实在聊作品，先按人物或事件的剧情理解。结合被回复的消息或当前发言人的紧邻追问判断；"
                "同一话题明确在聊玩法时按玩法理解。对象或话题有歧义时，先问一句再使用相应的工具。普通聊天照常回应。") + advice
    if intent == "clarify":
        return "这条游戏追问所指的人物或事件还不明确。先用一句话确认对象，等用户确认再查资料。"
    return ""
