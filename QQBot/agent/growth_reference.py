"""Read a single reference from the current upload or an explicit group quote."""

import asyncio
import re
import secrets
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from .context import _current_user_workspace
from .profile_editor import UPLOAD_LIMIT, normalize_upload
from .growth_render import save_png

REFERENCE_ID = re.compile(r"(?:upload|quote)-[a-f0-9]{32}")
REQUEST = re.compile(
    r"^(?:(?:你能不能|你能否|你可以|你能)(?=帮我|给我))?"
    r"(?:(?:请|麻烦|能不能|能否|可以|帮我|给我|请你|帮忙|我想让你)[\s，,]*)*"
    r"(?:画(?:一(?:张|幅)|个|一下)?|绘制|生图|生成(?:[一两二三四五六七八九十0-9]+\s*(?:张|幅)|\s*(?:图片|图像|插画|立绘|海报|头像|壁纸|照片))|"
    r"(?:把|将|给)(?:这|那)(?:一)?(?:张|幅)(?:图|图片|照片|参考图)[^。！？]{0,18}?(?:改|换|重画)|"
    r"(?:根据|参考|用|照着|按照)(?:这|那)(?:一)?(?:张|幅)(?:参考图|图片|照片|图)[，,\s]*(?:帮我|给我|重新)?(?:画|生成|改|换|重画))",
)
HELP = re.compile(r"^(?:怎么|怎样|如何|请问|想问)|(?:怎么|如何)(?:用|生图|画图)|使用说明|"
                  r"(?:生图|画图|图生图)(?:功能|工具|配额|上限|价格|收费|怎么)")
WANTS_REFERENCE = re.compile(
    r"(?:根据|参考|照着|按照|以|用|把|将|给)\s*(?:这|那|(?:我)?(?:刚发|上传|引用)的|上面那)"
    r"(?:一)?(?:张|幅|份)?(?:参考图|图片|照片|原图|图)|(?:根据|照着|按照|用)参考图|图生图|保留原图"
)
IMAGE_SUFFIXES = frozenset({".png", ".jpeg", ".jpg", ".webp"})


# Explicit help and bare capability questions only. Keep the subject of a real
# drawing request, receipt queries and unrelated conversations out of this path.
_HELP_TOPIC = (r"(?:文生图|图生图|生图|画图|绘图|画画|生成图片|生成图像|生成立绘|立绘生成|"
               r"(?:上传|添加|用)(?:一张|自定义)?参考图)")
_IMAGE_HELP = re.compile(
    r"(?:请问|请|麻烦|能不能|可以|能否|想问一下|我想知道|你能不能|你能|你可以|你会不会|你会|你能否)*"
    r"(?:教(?:教)?(?:我|我们|大家|群友)?|介绍(?:一下)?|说说|讲讲)?"
    r"(?:在群里|群里|群聊|你们?的?|机器人|这个|一下|怎么|怎样|如何|咋|哪里|在哪儿?|使用|用|开启|调用|让你|帮我|给我|帮忙)*"
    + _HELP_TOPIC +
    r"(?:工具|功能|命令|指令|入口|教程|帮助|用法|使用说明|的方法)?"
    r"(?:怎么用|如何用|怎么使用|如何使用|怎么操作|怎么弄|在哪里|在哪儿?|有哪些|是什么|可以吗)?"
    r"[呀啊呢吗嘛么吧]?[？?！!。～~]*"
)


def is_image_help(text):
    if not text or len(text) > 120:
        return False
    question = re.sub(r"[\s，,]", "", text)
    return bool(_IMAGE_HELP.fullmatch(question) and re.search(
        r"怎么|怎样|如何|咋|哪|教|介绍|说说|讲讲|说明|帮助|用法|入口|命令|指令|能|可以|会|吗|么|[?？]", question
    ))


_IMAGE_FOLLOWUP = re.compile(
    r"^(?:生图|画图|绘图)\s*(?:必须|是不是|是否|只能|需要|要从|能不能|可以|在哪|从哪|"
    r"进度|状态|结果|失败|报错|卡住|成功|完成|好了|扣费|扣币|还没|为什么|为啥|有问题|"
    r"多少钱|多少币|多少群币|要多少|收费|配额|限额|价格|次数|尺寸怎么|尺寸如何)"
)


def natural_request(text):
    text = text.strip()
    if not REQUEST.match(text) or HELP.search(text) or _IMAGE_FOLLOWUP.match(text) or is_image_help(text):
        return ""
    return text


def path_for(store, ident):
    if not isinstance(ident, str) or not REFERENCE_ID.fullmatch(ident):
        raise ValueError("参考图不可用，请重新上传并发起生图")
    return store.root / "growth_image_inputs" / (ident + ".png")


def _is_image(attachment):
    return (attachment.kind == "image"
            or attachment.kind == "file" and Path(attachment.name).suffix.casefold() in IMAGE_SUFFIXES)


def _snapshot(store, attachment, workspace):
    path = Path(attachment.path).resolve()
    if attachment.error or not attachment.path or path.parent != workspace / "uploads" or not path.is_file():
        raise ValueError("参考图无法下载，请重新上传原图")
    with path.open("rb") as source:
        raw = source.read(UPLOAD_LIMIT + 1)
    if len(raw) > UPLOAD_LIMIT:
        raise ValueError("参考图不能超过 10 MB")
    return save_input(store, raw, quoted=attachment.quoted)


def save_input(store, raw, *, quoted=False):
    ident = ("quote-" if quoted else "upload-") + secrets.token_hex(16)
    with normalize_upload(raw) as image:
        save_png(image, path_for(store, ident))
    return ident


async def capture(store, view, brief):
    expects_reference = bool(WANTS_REFERENCE.search(brief) or view.has_image_quote
                             or "image" in view.attachment_kinds or any(_is_image(att) for att in view.attachments))
    if not (view.attachment_kinds or view.attachments or view.has_image_quote or view.reply_message_id):
        if expects_reference:
            raise ValueError("本轮未收到参考图，请上传一张图片或引用原图后 @ 机器人")
        return ""

    with TemporaryDirectory(prefix="growth-reference-", dir=store.root) as folder:
        workspace = Path(folder)
        token = _current_user_workspace.set(str(workspace))
        try:
            # A reply can expose its images only through the resolver. Keep temporary
            # download paths out of the original event's attachment cache.
            source = replace(view, attachments=[], attachments_loaded=False) if view.resolver else view
            attachments = await source.load_attachments()
        except (OSError, RuntimeError) as exc:
            raise ValueError("参考图暂时无法下载，请重新上传原图") from exc
        finally:
            _current_user_workspace.reset(token)
        images = [att for att in attachments if _is_image(att) and (not att.quoted or att.explicit_quote)]
        # An attached picture takes precedence over a quoted picture.
        uploads = [att for att in images if not att.quoted]
        chosen = uploads or images
        if len(chosen) > 1:
            raise ValueError("一次生图可用一张参考图，请单独发送或引用要使用的那张图")
        if not chosen:
            if expects_reference or any(_is_image(att) for att in attachments):
                raise ValueError("本轮未取得可用参考图，请重新上传静态 PNG、JPEG 或 WebP")
            return ""
        try:
            return await asyncio.to_thread(_snapshot, store, chosen[0], workspace)
        except OSError as exc:
            raise ValueError("参考图暂时无法保存，请稍后重新发起") from exc
