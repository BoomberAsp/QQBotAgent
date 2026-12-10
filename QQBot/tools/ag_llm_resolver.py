"""AG LLM Resolver — L4 narrow LLM fallback (Phase D).

Classifies the trigger of ``conditional`` / ``needs_context`` action-gauge
effects (the nested-subskill cases L1 cannot resolve) into the 15-class
taxonomy of ``docs/speedcheck-trigger-correction.md`` §4, using an
independent flash-model instance with a game-specialised prompt.  Called
**on demand only** (when such items exist) and degrades gracefully to
"keep for human confirmation" when the client/network is unavailable.

Window-feasibility is NOT decided by the model: the trigger class is mapped
deterministically onto ``window_feasible`` via the L1 tables.
"""

from __future__ import annotations

import json
import os
import re

import httpx

_L4_TIMEOUT = 60.0

# The side-aware taxonomy the model may answer with (must mirror
# ``ag_skill_index._TRIGGER_RULES``).
_TRIGGER_CLASSES = (
    "battle_start", "on_skill_use",
    "on_ally_attack", "on_ally_aoe", "on_ally_nonattack", "on_ally_skill",
    "on_ally_hit", "on_ally_extra_turn", "on_ally_turn_end", "on_ally_crit",
    "on_self_crit", "on_hit", "on_follow_up", "on_evade",
    "on_enemy_aoe", "on_enemy_nonattack_skill", "on_enemy_extra_turn",
    "on_enemy_turn_end", "on_kill", "on_death",
    "on_morale_full", "on_focus_full", "conditional",
)

_L4_SYSTEM = """\
你是《Ark Re:Code》技能文案分析引擎。任务：把给定技能文案中「行动值提升/下降」\
效果的触发条件归入下列 trigger 类之一。

测量口径是乱速后至首个正常行动对应的窗口，没有进入下一段自然跑条。首动可能属于任一阵营；\
攻击结算中可能出现受击、闪避、暴击、HP 变化或追加动作。输入是技能描述，\
以文案分类触发事件，并把本局是否满足条件保留为待核实。

trigger 类（「我方/敌方」按触发者阵营严格区分）：
- battle_start 战斗开始时生效
- on_skill_use 主动技能自身（攻击后/施展后）
- on_ally_attack 我方成员攻击命中后
- on_ally_aoe 我方成员施展全体攻击后
- on_ally_nonattack 我方成员施展非攻击技能（Buff/Heal）后
- on_ally_skill 我方成员施展技能后（无全体/非攻击限定）
- on_ally_hit 我方成员受到攻击后
- on_ally_extra_turn 我方成员产生追加回合时
- on_ally_turn_end 我方成员回合结束后
- on_ally_crit 我方成员暴击后
- on_self_crit 自身暴击时
- on_hit 自身受到攻击时
- on_follow_up 受到追加技能/反击/追击时
- on_evade 自身闪避时
- on_enemy_aoe 敌人施展全体攻击时
- on_enemy_nonattack_skill 敌人施展非攻击技能时
- on_enemy_extra_turn 敌人产生追加回合时
- on_enemy_turn_end 敌方成员回合结束时
- on_kill 消灭敌人时 / on_death 任一成员死亡时
- on_morale_full 战意达到最大值时 / on_focus_full 集中力达到最大值时
- conditional 纯条件（HP/状态/冷却，无明确事件触发）

规则：
1. 嵌套效果沿子技能回溯父技能：找实际触发事件、触发者阵营和前置条件。\
例如受击且 HP 低于门槛，仍按受击事件分类，HP 门槛写进 window_note。
2. AddRound 是追加回合。使用 on_follow_up 时，在 window_note 指明实际事件是追加施展、反击或追击。\
区分谁触发、谁获得行动值。觉醒、魂燃、命中、概率和资源门只写成需满足的条件。
3. window_note 写在窗口内可能成立的条件。没有本局证据时用「若…则可能」；\
仅有技能描述或缺少本局观测时，保持触发与结算结果待核实。
4. 只输出 JSON 数组，每项为 {"i": 编号, "trigger": 类名, "window_note": 一句话条件}。

示例：
输入：
1. 复制体芭索萝：自身受到伤害型技能攻击后，使我方全体行动值提升 10%。
2. 猫祭：敌人产生追加回合时，自己行动值提升 25%。
输出：
[{"i": 1, "trigger": "on_hit", "window_note": \
"若该角色在窗口内受到伤害型技能攻击则可能触发"},
 {"i": 2, "trigger": "on_enemy_extra_turn", "window_note": \
"若敌人在窗口内获得追加回合且被动可用则可能触发"}]
"""


def _flash_cfg() -> dict | None:
    """FLASH_MODEL section (or .env DeepSeek fallback); None when unconfigured."""
    try:
        from lib.multimodal_client import MultimodalClient
        section = MultimodalClient().get_section("FLASH_MODEL")
    except Exception:
        section = None
    if section and section.get("api_key") and section.get("api_base"):
        return {
            "api_key": section["api_key"],
            "api_base": section["api_base"],
            "model": section.get("model") or "deepseek-chat",
        }
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        return None
    return {
        "api_key": api_key,
        "api_base": os.getenv("DEEPSEEK_API_BASE", "https://api.deepseek.com/v1"),
        "model": "deepseek-chat",
    }


def _skill_text(index: dict, char: str, skill_name: str) -> str:
    ch = index.get(char) or {}
    for sk in ch.get("skills", []):
        # index values are Skill objects (dicts when loaded from JSON cache)
        name = getattr(sk, "name", None) or (sk.get("name")
                                              if isinstance(sk, dict) else "")
        if name == skill_name:
            return getattr(sk, "text", None) or (sk.get("text")
                                                 if isinstance(sk, dict)
                                                 else "") or ""
    return ""


async def resolve_uncertain(items: list[dict], index: dict) -> list[dict] | None:
    """L4-pass over *items* (uncertain hypothesis entries, trigger=conditional).

    Returns a list parallel to *items* with added ``l4_trigger`` /
    ``window_feasible`` / ``window_note``, or None when the LLM is
    unavailable / the answer is unparseable (callers keep the items as
    "human confirmation").
    """
    cfg = _flash_cfg()
    if not cfg or not items:
        return None

    lines = []
    for i, e in enumerate(items, 1):
        text = _skill_text(index, e.get("char", ""), e.get("skill_name", ""))
        lines.append(
            f"{i}. {e.get('char', '')}「{e.get('skill_name', '')}」"
            f"（{e.get('skill', '')}）：{text or e.get('note', '')}"
        )
    user = "输入：\n" + "\n".join(lines) + "\n输出："

    body = {
        "model": cfg["model"],
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": _L4_SYSTEM},
            {"role": "user", "content": user},
        ],
    }
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient() as http:
            resp = await http.post(
                f"{cfg['api_base']}/chat/completions",
                headers=headers, json=body, timeout=_L4_TIMEOUT,
            )
            resp.raise_for_status()
            result = resp.json()
            content = result["choices"][0]["message"]["content"] or ""
            try:
                from lib.token_ledger import extract_usage, token_ledger
                if token_ledger is not None:
                    token_ledger.record(
                        model=cfg["model"], purpose="ag_resolver",
                        usage=extract_usage(result),
                    )
            except Exception:
                pass  # Metering must never break the resolver
    except Exception:
        return None

    m = re.search(r"\[.*\]", content, re.S)
    try:
        answers = json.loads(m.group(0) if m else content)
    except (json.JSONDecodeError, TypeError, AttributeError):
        return None
    if not isinstance(answers, list):
        return None
    by_i = {
        a.get("i"): a for a in answers
        if isinstance(a, dict) and isinstance(a.get("i"), int)
    }

    from tools.ag_skill_index import _WINDOW_FEASIBLE

    out: list[dict] = []
    for i, e in enumerate(items, 1):
        a = by_i.get(i)
        trigger = (a or {}).get("trigger")
        if trigger not in _TRIGGER_CLASSES:
            return None  # model went off-taxonomy → treat whole pass as failed
        out.append({
            "char": e.get("char"),
            "skill": e.get("skill"),
            "skill_name": e.get("skill_name"),
            "l4_trigger": trigger,
            "window_feasible": trigger in _WINDOW_FEASIBLE,
            "window_note": str((a or {}).get("window_note", "")).strip(),
        })
    return out
