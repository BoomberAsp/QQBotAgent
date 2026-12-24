"""Compact screenshot speed checks and short-lived, scoped drill-down."""
from __future__ import annotations

import json
import re
import time

from .battle_parser import parse_battle_screenshots

_RECENT_TTL = 300
_recent: dict[tuple, tuple[float, dict]] = {}
_FIXED_PERCENT = re.compile(r"(\d+(?:\.\d+)?)%")


def recent_battle(key: tuple | None) -> dict | None:
    entry = _recent.get(key) if key else None
    if entry and entry[0] > time.monotonic():
        return entry[1]
    if entry:
        _recent.pop(key, None)
    return None


def remember_battle(key: tuple | None, result: dict, *, paths: list[str] | None = None) -> bool:
    if not key:
        return False
    _recent.pop(key, None)
    now = time.monotonic()
    for expired in [key for key, (expires, _) in _recent.items() if expires <= now]:
        _recent.pop(expired)
    if result.get("mode") != "pair" or result.get("error"):
        return False
    if len(_recent) >= 512:
        _recent.pop(next(iter(_recent)))
    if paths is not None:
        result["_source_paths"] = tuple(paths)
    _recent[key] = (now + _RECENT_TTL, result)
    return True


def compact_battle(result: dict) -> dict:
    """One roster and actionable evidence for the agent; keep the full data for drill-down."""
    compact = {key: result[key] for key in (
        "error", "fallback", "paths", "mode", "analysis_mode", "phase",
        "screenshot_phases", "pre_valid", "pre_valid_reasons", "note",
    ) if key in result}
    if "characters" in result:
        compact["characters"] = [
            {key: row[key] for key in (
                "name", "side", "action_value", "init_action_value", "current_action_value",
                "effective_current_action_value", "acting", "aliases", "name_status",
            ) if key in row}
            for row in result["characters"]
        ]
    warnings = [
        warning for warning in result.get("warnings", [])
        if not warning.startswith(("[shadow]", "已自动调换截图顺序", "提示（时序/养成）"))
        and warning not in result.get("pre_valid_reasons", [])
    ]
    if warnings:
        compact["warnings"] = warnings

    hypothesis = result.get("ag_trigger_hypothesis")
    if hypothesis and hypothesis.get("first_actor_skill"):
        compact["ag_trigger_hypothesis"] = {
            key: hypothesis[key] for key in (
                "first_actor", "first_actor_skill", "first_skill_observed",
                "first_skill_can_grant_extra_turn", "observed_evidence",
            ) if key in hypothesis
        }
        for bucket in ("chain", "uncertain"):
            effects = [
                {key: effect[key] for key in (
                    "char", "side", "skill", "skill_name", "trigger", "direction",
                    "magnitude", "target", "confirmed", "evidence", "window_feasible",
                    *(("note",) if bucket == "uncertain" else ()),
                ) if key in effect}
                for effect in hypothesis.get(bucket, [])
                if effect.get("direction") in {"pull", "push"} or bucket == "uncertain"
            ]
            if effects:
                compact["ag_trigger_hypothesis"][bucket] = effects
    elif result.get("action_gauge_skills"):
        by_name = {item["name"]: item for item in result["action_gauge_skills"]}
        compact["action_gauge_skills"] = list(by_name.values())
    return compact


def _recipients(effect: dict, roster: set[tuple[str, str]]) -> tuple[set, bool]:
    """Return possible recipient rows and whether all recipients are known."""
    side, name, target = effect.get("side"), effect.get("char"), effect.get("target")
    if side not in {"ally", "enemy"}:
        return roster, False
    own = {(side, name)}
    allies = {row for row in roster if row[0] == side}
    enemies = {row for row in roster if row[0] != side}
    if target == "self":
        return own, True
    if target == "all_allies":
        return allies, bool(allies)
    if target == "allies_except_self":
        return allies - own, bool(allies)
    if target == "all_enemies":
        return enemies, bool(allies)
    if target == "single_ally":
        return allies, len(allies) == 1
    if target in {"single_enemy", "highest_ag_enemy"}:
        return enemies, len(enemies) == 1
    return roster, False


def estimate_battle(result: dict, references: dict[str, int]) -> tuple[str, str]:
    """Calculate when the reference rows and relevant corrections are settled."""
    if result.get("mode") != "pair" or result.get("screenshot_phases") != ["pre", "post"]:
        return "", "请补齐跑条前、跑条后两张截图。"
    if result.get("pre_valid") is False:
        reasons = "；".join(result.get("pre_valid_reasons", []))
        return "", f"跑条前截图需要核对。{reasons}"
    rows = result.get("characters", [])
    for row in rows:
        name = row["name"]
        if row.get("name_status") == "uncertain":
            return "", f"请核对「{name}」的角色名。"
        if row.get("side") not in {"ally", "enemy"}:
            return "", f"请确认「{name}」的阵营。"
        if row.get("init_action_value") is None or row.get("current_action_value") is None:
            return "", f"请核对「{name}」两张图的行动值。"
        if row.get("acting") and row.get("effective_current_action_value") is None:
            return "", "请确认第二张图里哪一行是当前行动者。"
    if not references:
        return "", "请补一名已知速度的我方角色，例如「米德速度228」。"

    roster = {(row["side"], row["name"]): row for row in rows}
    speeds = {}
    for name, speed in references.items():
        if type(speed) is not int or speed <= 0:
            return "", f"请提供{name}的正整数速度。"
        exact = ("ally", name)
        matches = [exact] if exact in roster else [
            key for key, row in roster.items() if key[0] == "ally"
            and name.casefold() in {alias.casefold() for alias in row.get("aliases", [])}
        ]
        if len(matches) != 1:
            return "", f"请确认「{name}」对应哪个我方角色。"
        key = matches[0]
        if key in speeds and speeds[key] != speed:
            return "", f"请确认「{key[1]}」的速度。"
        speeds[key] = speed
    relevant = speeds.keys() | {key for key in roster if key[0] == "enemy"}

    adjustments: dict = {}
    if result.get("analysis_mode") == "full":
        hypothesis = result.get("ag_trigger_hypothesis") or {}
        if not hypothesis.get("first_actor_skill"):
            return "", "首动技能证据不足，请核对第二张图的当前行动行。"
        for bucket in ("chain", "uncertain"):
            for effect in hypothesis.get(bucket, []):
                if effect.get("window_feasible") is False:
                    continue
                direction = effect.get("direction")
                if bucket == "chain" and direction not in {"pull", "push"}:
                    continue
                recipients, exact = _recipients(effect, set(roster))
                affected = recipients & relevant
                if not affected:
                    continue
                label = " ".join(filter(None, (effect.get("char"), effect.get("skill"))))
                if bucket == "uncertain" or not effect.get("confirmed"):
                    return "", f"请确认「{label}」的效果是否在这个窗口触发。"
                if not exact:
                    return "", f"请确认「{label}」本次影响了哪个角色。"
                magnitude = _FIXED_PERCENT.fullmatch(effect.get("magnitude") or "")
                if not magnitude:
                    return "", f"请确认「{label}」本次改变了多少行动值。"
                signed = float(magnitude[1]) * (1 if direction == "pull" else -1)
                for key in affected:
                    if roster[key].get("acting"):
                        return "", f"请确认「{label}」作用于行动者归零前还是归零后。"
                    adjustments[key] = adjustments.get(key, 0) + signed

    from .legacy_tools import summarize_speed

    allies, enemies = [], []
    for key, row in roster.items():
        side, name = key
        current = row.get("effective_current_action_value", row["current_action_value"])
        entry = {
            "name": name, "init": row["init_action_value"],
            "current": current - adjustments.get(key, 0),
        }
        if side == "ally":
            allies.append({**entry, "speed": speeds.get(key)})
        else:
            enemies.append(entry)
    summary = summarize_speed(allies, enemies)
    if summary.startswith("[Speed"):
        return "", summary.split("] ", 1)[-1]
    if result.get("analysis_mode") == "light":
        summary += "\n轻量估算，未作技能修正。"
    if adjustments:
        notes = [f"{name} {delta:+g}%" for (_, name), delta in adjustments.items()]
        summary += "\n已扣除技能影响：" + "、".join(notes) + "。"
    return summary, ""


def format_battle_details(result: dict) -> str:
    labels = {"ally": "我方", "enemy": "敌方", "unknown": "阵营待定"}
    lines = ["行动值（跑条前 → 后）"]
    for row in sorted(result.get("characters", []), key=lambda row: row["side"]):
        before, after = (row.get(key) for key in ("init_action_value", "current_action_value"))
        fmt = lambda value: f"{value:g}%" if value is not None else "未识别"
        acting = "（行动者，按 100% 折算）" if row.get("effective_current_action_value") else ""
        lines.append(f"{labels.get(row['side'], '阵营待定')} {row['name']} {fmt(before)} → {fmt(after)}{acting}")
    hypothesis = result.get("ag_trigger_hypothesis") or {}
    if hypothesis.get("first_actor_skill"):
        evidence = "冷却已确认" if hypothesis.get("first_skill_observed") else "推测"
        lines.append(f"首动 {hypothesis['first_actor']} {hypothesis['first_actor_skill']}（{evidence}）")
    for effect in hypothesis.get("chain", []) + hypothesis.get("uncertain", []):
        if effect.get("direction") not in {"pull", "push"}:
            continue
        direction = "拉条" if effect["direction"] == "pull" else "推条"
        target = "自身" if effect.get("target") == "self" else "目标"
        evidence = "已确认" if effect.get("confirmed") else "待确认"
        lines.append(
            f"{effect['char']} {effect.get('skill', '')} {target}{direction}"
            f" {effect.get('magnitude') or '幅度未知'}（{evidence}）"
        )
    lines.extend(result.get("pre_valid_reasons", []))
    if result.get("summary"):
        lines.append(result["summary"])
    return "\n".join(lines)


def _battle_error(message: str) -> str:
    return json.dumps({"error": message}, ensure_ascii=False)


async def battle_screenshot_tool(
    paths: list[str] | None = None,
    mode: str = "full",
    reference_speeds: dict[str, int] | None = None,
    detail: bool = False,
) -> str:
    from agent.context import _current_platform, _current_user_id
    from agent.cognitive_state import current_generation, current_scope
    from agent.group_runtime import current_group_run

    group = current_group_run.get()
    if group is None:
        user, scope = _current_user_id.get(), current_scope.get()
        key = ("agent", _current_platform.get(), user, scope, current_generation.get()) if user and scope else None
    else:
        if not group.valid() or group.battle_key is None:
            return _battle_error("当前群聊测速请求已失效。")
        key = group.battle_key
        if paths and any(path not in group.battle_paths for path in paths):
            return _battle_error("测速只能使用本轮绑定的本人截图。")
        if not paths and group.battle_paths:
            if len(group.battle_paths) > 2:
                return _battle_error("绑定了多于两张截图，请单独发送要测速的两张战报。")
            paths = list(group.battle_paths)

    if paths:
        from services.bridge import current_call
        rpc = current_call.get()
        if rpc:
            import asyncio
            from agent.context import _current_user_workspace
            from services.resources import snapshot
            from tools.battle_parser import _resolve_screenshot_path
            from tools.builtin_tools import _validate_path
            if not _current_user_workspace.get() or len(paths) > 2:
                return _battle_error("请提供工作区内的一至两张截图。")
            files = []
            for path in paths:
                safe, error = _validate_path(path, must_exist=False)
                if not error and group is None:
                    safe, _ = _resolve_screenshot_path(safe)
                    safe, error = _validate_path(safe)
                if error:
                    return _battle_error("战报图片不可用。")
                try:
                    files.append(await asyncio.to_thread(snapshot, safe, _current_user_workspace.get()))
                except (OSError, ValueError):
                    return _battle_error("战报图片不可用或超过 20 MiB。")
            result = json.loads(await rpc(files=files, mode=mode))
        else:
            result = json.loads(await parse_battle_screenshots(paths, mode=mode, repair_paths=group is None))
        if group is not None and not group.valid():
            return _battle_error("当前群聊测速请求已失效。")
        remember_battle(key, result, paths=paths if group is not None else None)
    else:
        result = recent_battle(key)
        if result is None:
            if group is not None and not detail:
                return _battle_error("未找到本人的战报，请上传跑条前、后两张截图。")
            return _battle_error("当前会话没有可回查的测速截图。")
    if detail:
        return format_battle_details(result) if result.get("mode") == "pair" else json.dumps(
            compact_battle(result), ensure_ascii=False, separators=(",", ":"),
        )

    reply = compact_battle(result)
    if reference_speeds and result.get("mode") == "pair":
        if group is not None:
            result["_reference_speeds"] = dict(reference_speeds)
        summary, clarification = estimate_battle(result, reference_speeds)
        if summary:
            result["summary"] = summary
            return json.dumps({"summary": summary, "details_available": bool(key)},
                              ensure_ascii=False, separators=(",", ":"))
        reply["clarification"] = clarification
    if key and result.get("mode") == "pair":
        reply["details_available"] = True
    return json.dumps(reply, ensure_ascii=False, separators=(",", ":"))
