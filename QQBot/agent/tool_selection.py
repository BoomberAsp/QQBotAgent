"""Choose only subsets of the final turn policy. Never infer permissions from text."""
import os
import re
import time

from lib.game_intent import GAMEPLAY_TOOLS

# Preserve dependencies and use the registry's order when serializing.
WEB = {"search_web", "web_fetch", "recall_search_result", "resolve_shared_card"}
MEDIA = {"search_images", "discover_images", "fetch_image"}
DOCS = {"read_file", "summarize_pdf"}
RULES = (
    (r"群公告|群规|入群须知|本群.{0,6}公告", {"get_group_announcements"}),
    (r"入群欢迎|群欢迎|欢迎语|欢迎新", {"configure_group_welcome"}),
    (r"天气|气温|下雨|降雨|气象", {"get_weather", "get_time", "geocode"}),
    (r"几点了|现在几点|今天几号|当前时间|星期几|周几", {"get_time"}),
    (r"路线|公交|导航|经纬度|附近|怎么走|驾车|步行",
     {"geocode", "reverse_geocode", "search_poi", "plan_route"}),
    (r"兑换码|礼包码", {"redeem_code"}),
    (r"乱速|测速|行动值|战报", {"parse_battle_screenshots", "calculate_speed", "compare_speed_probability"}),
    (r"羁绊|图鉴|角色强度|角色技能|配队|角色评级", GAMEPLAY_TOOLS),
    (r"图片来源|反查图|这张图出自", {"find_image_source"}),
    (r"搜图|找.*图|发.*图|图片搜索|pixiv", MEDIA),
    (r"pdf|读.*文件|附件|文档", DOCS),
    (r"联网|网页|网址|https?://|新闻|网上搜|搜索引擎", WEB),
)


def select(allowed, message, group=None, reference=None):
    allowed = set(allowed)
    if len(allowed) < 8 or not isinstance(message, str):
        return allowed
    text = message.strip()
    if not text or len(text) > 180 or "\n" in text:
        return allowed
    if getattr(group, "game_intent", "") in ("story", "mixed", "clarify"):
        return allowed
    matches = [set(names) for pattern, names in RULES if re.search(pattern, text, re.I)]
    if re.search(r"lucima|璐茜玛|璐西玛|露西玛|报错|闪退|异常|无法登录", text, re.I):
        # Troubleshooting can also require the manual, gear matching or a quote.
        matches.append({name for name in allowed if name.startswith("lucima_")})
        if re.search(r"github|releases?", text, re.I):
            matches.append(WEB)
    if reference:
        matches.append(WEB)
    if getattr(group, "document_paths", None):
        matches.append(DOCS)
    if getattr(group, "battle_paths", None):
        matches.append({"parse_battle_screenshots", "calculate_speed"})
    if getattr(group, "game_intent", "") == "gameplay":
        matches.append(GAMEPLAY_TOOLS)
    if not matches or any(not allowed.intersection(names) for names in matches):
        return allowed
    # Never remove local workflow controls, but don't narrow an ambiguous compound task.
    if re.search(r"再帮|顺便|同时|然后|以及|另外|并且|还要|还有|顺带|并帮|和.*(?:写|算|画|做)", text):
        return allowed
    keep = {"end_continuous_mode", "delegate_task", "recall_conversation_event", "send_sticker"}
    if group is not None and re.search(r"群币|好感|淫乱|群榜|排行榜|收藏榜|好运榜|余额|名次", text):
        keep.update(("group_growth_stats", "group_growth_leaderboard"))
    return allowed.intersection(keep.union(*matches))


async def prepare(registry, allowed, message, group, reference, audit):
    started = time.monotonic()
    mode = os.getenv("QQBOT_TOOL_SELECTION", "shadow").strip().lower()
    if mode not in {"shadow", "on"}:
        mode = "off"
    candidate = select(allowed, message, group, reference) if mode != "off" else allowed
    selected = candidate if mode == "on" else allowed
    await registry.prepare(selected)
    visible = {n for n in selected if registry.available(n)}
    if mode != "off":
        audit("tool_selection", {
            "mode": mode, "allowed": len(allowed), "selected": len(candidate),
            "visible": len(visible), "baseline_bytes": registry.schema_bytes(allowed),
            "candidate_bytes": registry.schema_bytes(candidate),
            "visible_bytes": registry.schema_bytes(visible),
            "prepare_ms": round((time.monotonic() - started) * 1000),
        })
    return visible
