"""
Platform-agnostic inbound view — stage 2 of the QQ-official worktree plan.

Entry adapters (adapters/onebot.py now, adapters/qq_official.py in stage 4)
convert platform events into ``InboundMessage`` before calling into
agent/turn.py. The turn kernel only reads view fields; platform-specific
work happens on the adapter side:

  - ``reply_context``  — quoted text in groups, pre-formatted quote in private
  - ``resolver``       — lazy attachment fetching, triggered by
    ``await view.load_attachments()`` at the exact point where the old
    code walked ``event.message`` segments

Deviation from the plan doc (§5.1), deliberate for G3 behavior parity:
``Attachment`` carries an ``error`` field because the turn kernel records
failed downloads too (``_recent_files`` + context parts, so quoting a
message whose attachment failed still tells the LLM about it); and
``load_attachments()`` caches via an explicit flag instead of list
truthiness (an all-failed... actually an *empty* resolve result would
otherwise re-run on every call).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from .group_announcements import Reader


# The official route may supply either generation of encoded member tags.
QQ_MEMBER_MENTION = re.compile(
    r'<@!?(?!all>)([\w.-]+)>|<qqbot-at-user\s+id="([\w.-]+)"\s*/>',
    re.ASCII | re.IGNORECASE,
)


@dataclass
class Attachment:
    """An inbound attachment fetched to local disk (or the failure to)."""
    kind: str                     # "image" | "file" | "voice"
    path: str = ""                # local absolute path ("" when failed)
    name: str = ""                # semantic name used in prompts/_recent_files
    content_type: str = ""
    error: str = ""               # download failure reason ("" on success)
    quoted: bool = False          # came from the *quoted* message rather than
                                  # this turn's upload (official: msg_elements)
    explicit_quote: bool = False      # attachment belongs to the exact referenced message

    def __post_init__(self) -> None:
        if not self.name and self.path:
            self.name = self.path.rsplit("/", 1)[-1]


class AttachmentResolver(Protocol):
    """Platform-specific attachment fetching.

    OneBot: ``bot.call_api("get_file"/"get_record", ...)`` (NapCat) with
    HTTP/base64 fallbacks; QQ official: download ``attachments[].url``.
    """

    async def resolve(self, view: "InboundMessage") -> list[Attachment]: ...


@dataclass
class InboundMessage:
    """Platform-agnostic view of one inbound message."""
    user_id: str
    is_group: bool = False
    group_id: str = ""
    text: str = ""                    # stripped plaintext
    message_id: str = ""
    self_id: str = ""
    mentioned: bool = False           # @-bot / always True in private (entry layer)
    reply_context: str = ""           # quote-context prompt (entry layer)
    attachments: list[Attachment] = field(default_factory=list)
    attachments_loaded: bool = field(default=False, repr=False)
    resolver: AttachmentResolver | None = None
    platform: str = "unknown"         # "onebot" | "qq_official"
    actor_role: str = "member"
    reply_to_bot: bool = False
    author_is_bot: bool = False
    received_at: float = field(default_factory=time.time)
    raw: Any = None                   # original event (escape hatch)

    attachment_kinds: tuple[str, ...] = ()
    reply_message_id: str = ""
    image_batch_started_bare: bool = False
    reply_author_id: str = ""
    has_image_quote: bool = False
    is_sticker: bool = False
    explicit_mention: bool | None = None
    other_mentions: tuple[str, ...] = ()  # display names, empty when QQ only identifies the target
    sender_name: str = ""
    sender_avatar: str = ""
    mentioned_ids: tuple[str, ...] = ()
    mentioned_names: tuple[tuple[str, str], ...] = ()
    shared_card: object | None = None
    quoted_card: object | None = None
    card_message_refs: tuple[str, ...] = ()
    card_quote_refs: tuple[str, ...] = ()
    card_preview_ref: str = ""
    full_group_event: bool = False
    announcement_reader: Reader | None = field(default=None, repr=False)
    member_events_enabled: bool | None = None
    reply_author_name: str = ""

    @property
    def addressed_elsewhere(self) -> bool:
        explicit = self.mentioned if self.explicit_mention is None else self.explicit_mention
        return bool(self.other_mentions) and not (explicit or self.reply_to_bot)

    def mention_summary(self, member_tags=()) -> str:
        if not self.other_mentions:
            return ""
        names = [" ".join(name.split())[:40] for name in self.other_mentions[:5]]
        labels = []
        for i, name in enumerate(names):
            if name:
                labels.append(f"「{name}」")
            elif i < len(member_tags):
                labels.append(f"成员[{member_tags[i]}]")
            else:
                labels.append("昵称未知的成员")
        targets = "、".join(labels)
        if len(self.other_mentions) > len(names):
            targets += f"等共 {len(self.other_mentions)} 位成员"
        return f"[此消息 @ 了其他群成员：{targets}]"

    def media_summary(self):
        kinds=self.attachment_kinds or tuple(a.kind for a in self.attachments)
        labels={'image':'图片','voice':'语音','video':'视频','file':'文件','face':'表情','other':'非文本消息'}
        return ' '.join(f'[{labels.get(kind,"非文本消息")}×{kinds.count(kind)}]' for kind in dict.fromkeys(kinds))

    async def load_attachments(self) -> list[Attachment]:
        if self.attachments_loaded or self.resolver is None:
            return self.attachments
        self.attachments = await self.resolver.resolve(self)
        self.attachments_loaded = True
        return self.attachments
