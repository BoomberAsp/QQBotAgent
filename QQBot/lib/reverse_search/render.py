"""Render a short source list shared by commands and the agent tool."""
from __future__ import annotations

from .accounts import Account, page_key
from .source_evidence import SourceEvidence, source_order


def render_reply(*, accounts: list[Account], rejected: list[Account],
                 work: dict | None, vlm_text: str | None,
                 engine_errors: dict[str, str], elapsed_s: float,
                 engines: list[str], cached: bool = False,
                 sources: list[SourceEvidence] | None = None,
                 watermark_text: list[str] | None = None, lens_overview: str = "") -> str:
    """Keep the legacy keyword interface while displaying source evidence only."""
    rows = sorted(sources or [], key=source_order)
    if work and work.get("url"):
        rows.append(SourceEvidence(work["url"], title=work.get("title", ""),
                                   kind="work", match="indexed"))
    rows.extend(SourceEvidence(account.url, title=account.name, kind="profile")
                for account in accounts if account.url)
    links = {}
    for source in rows:
        key = page_key(source.url)
        if key and key not in links:
            links[key] = source
    if not links:
        return "暂未找到来源，可以换一张更清晰的原图再试。"
    lines = []
    for source in list(links.values())[:3]:
        if source.verification == "same_image":
            label = "同图页面"
        elif source.match == "exact":
            label = "完全匹配候选（待核实）"
        elif source.match == "similar_art":
            label = "相似画作（待核实）"
        else:
            label = "来源候选（待核实）"
        lines.append(f"{label}\n{source.url}")
    return "\n\n".join(lines)
