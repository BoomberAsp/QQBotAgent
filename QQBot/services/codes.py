"""Format a bounded cache snapshot. No refresh, account access or messaging."""


def format_codes(scope, active, recent_expired, lt, counts):
    MAX_TOOL_CODES = 30
    lines = []
    if scope in ("time_limited", "all"):
        shown_active = active[:MAX_TOOL_CODES]
        lines.append(f"【限时兑换码】当前有效 {counts[0]} 条:")
        for entry in shown_active:
            line = f"  {entry.get('code', '')}"
            if entry.get("content"):
                line += f" — 兑换内容: {entry['content']}"
            if entry.get("valid"):
                line += f" (有效期至: {entry['valid']})"
            else:
                line += " (过期时间未知，尽快兑换)"
            lines.append(line)
        if counts[0] > MAX_TOOL_CODES:
            lines.append(f"  …另有 {counts[0] - MAX_TOOL_CODES} 条未列出")
        if recent_expired:
            lines.append(f"  （另有 {counts[1]} 条限时码已于 7 天内过期："
                         + "、".join(e.get("code", "") for e in recent_expired[:10])
                         + ("…" if counts[1] > 10 else "") + "）")
    if scope in ("long_term", "all"):
        lines.append(f"【长期兑换码】无过期时间，共 {counts[2]} 条:")
        for entry in lt[:MAX_TOOL_CODES]:
            line = f"  {entry.get('code', '')}"
            if entry.get("content"):
                line += f" — 兑换内容: {entry['content']}"
            lines.append(line)
        if counts[2] > MAX_TOOL_CODES:
            lines.append(f"  …另有 {counts[2] - MAX_TOOL_CODES} 条未列出")
    return lines
