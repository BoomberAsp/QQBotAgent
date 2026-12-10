"""Short-lived group game dialogs keyed by the authenticated speaker and group."""
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from .group_state import identity_for, scope_for
from .group_reply import GroupReply

POOLS = ('常规招募','几率up招募','神秘招募','银河招募')
SPEED_FORMAT = '我方\n兔子 0 100 220\n敌方\n金人司阍 0 88'
GAMES = {'/抽卡','/十连抽','/测速','/乱速'}
_REFERENCE = re.compile(
    r"(?:我方\s*)?([^\d\s，,；;：:=%％][^\s，,；;：:=%％]{0,23}?)"
    r"\s*(?:速度|速)?\s*[=:：]?\s*(\d{1,5})(?:\s*速)?"
)
_NATURAL_SPEED = re.compile(r"(?:帮我)?(?:(全量|轻量)(?:团战)?测速|(?:团战)?测速(全量|轻量))(?:一下|吧)?")


def _speed_options(text):
    parts = text.split(maxsplit=1)
    mode = "light" if parts and parts[0] == "轻量" else "full"
    if parts and parts[0] in {"全量", "轻量"}:
        text = parts[1] if len(parts) == 2 else ""
    references = {}
    for part in re.split(r"[,，;；]|\s+(?=[^\s]+(?:速度|速|[=:：]))", text.strip()):
        if part:
            match = _REFERENCE.fullmatch(part.strip())
            if match is None:
                return mode, {}
            name, value = match.groups()
            speed = int(value)
            if name in references and references[name] != speed:
                return mode, {}
            references[name] = speed
    return mode, references


@dataclass
class Dialog:
    game: str
    generation: int
    expires: float
    pool: str = ''
    images: list = field(default_factory=list)
    speed_mode: str = "full"
    reference_speeds: dict = field(default_factory=dict)
    busy: bool = False


_pending = {}


async def dispatch_game(view,sender,store,command=None,argument=''):
    scope=scope_for(view)
    key=(scope,identity_for(view))
    now=time.monotonic()
    for expired in [k for k,d in _pending.items() if d.expires<=now]:
        _pending.pop(expired,None)
    dialog=_pending.get(key)
    text=argument.strip() if command else view.text.strip()
    if not command and (view.mentioned or view.reply_to_bot):
        text=re.sub(r'^(?:<@!?[\w.-]+>|\[CQ:at,[^\]\r\n]+\])\s*','',text)
    details = command in (None, '/测速') and text.rstrip("。？！?!") in {
        "详情", "测速详情", "查看测速详情",
    }
    spoken_mode = None
    if command is None and (view.mentioned or view.reply_to_bot):
        compact = "".join(text.rstrip("。？！?!").split())
        match = _NATURAL_SPEED.fullmatch(compact)
        if match:
            spoken_mode = match[1] or match[2]
        elif dialog and dialog.game == '/测速' and compact in {"全量", "轻量"}:
            spoken_mode = compact
    if spoken_mode is not None:
        command, text = '/测速', spoken_mode
    repeat_mode = command == '/测速' and text.split()[:1] in (["全量"], ["轻量"])
    if dialog is None and command not in GAMES and not details:
        return False
    state=store.group(scope)
    generation = state['generation']
    speed_key = ("group", *key, generation)
    if details and (command or view.mentioned or view.reply_to_bot or state['config']['receive_all']):
        from tools.speed_check import format_battle_details, recent_battle

        battle = recent_battle(speed_key)
        if battle or command:
            detail = format_battle_details(battle) if battle else "当前没有可回查的测速结果。"
            await GroupReply('测速详情', [detail]).send(sender)
            return True
    if dialog and dialog.generation!=generation:
        _pending.pop(key,None)
        dialog=None
    if (command=='/取消' or (not command and text=='取消')) and dialog:
        _pending.pop(key,None)
        await GroupReply('游戏任务已取消').send(sender)
        return True
    image = 'image' in view.attachment_kinds or any(a.kind == 'image' for a in view.attachments)
    if command in GAMES:
        previous = dialog
        dialog=Dialog(command,state['generation'],now+300)
        if repeat_mode and not image and previous and previous.game == '/测速':
            dialog.images = list(previous.images)
            dialog.reference_speeds = dict(previous.reference_speeds)
        _pending[key]=dialog
    elif command or not dialog or dialog.busy:
        return False
    elif not (view.mentioned or view.reply_to_bot or state['config']['receive_all']):
        return False

    from tools import legacy_tools
    game=dialog.game
    mode, references = _speed_options(text) if game == '/测速' else ("full", {})
    if command == '/测速':
        from tools.speed_check import remember_battle

        dialog.speed_mode = mode
        if not repeat_mode or image:
            remember_battle(speed_key, {})
    parts=text.split()
    pair=re.fullmatch(r'(\d{1,5})[\s,，]+(\d{1,5})',text)
    pool=next((p for p in POOLS if parts and parts[0].lower() in (p,p.removesuffix('招募'))),None)
    if parts and parts[0].lower() in {'常规up', '常规up招募'}:
        pool = '几率up招募'
    template=text.splitlines()[:1] in (['我方'],['我方成员'],['我方角色'])
    up_reply=dialog.pool and text.startswith('UP ') and bool(text[3:].strip())
    if not command and not ((game=='/乱速' and pair) or
            (game=='/测速' and (image or template or references)) or
            (game in ('/抽卡','/十连抽') and (pool or up_reply))):
        return False

    dialog.busy=True
    finished=False
    draw_rejection = False
    rows=[]
    try:
        if game in ('/抽卡','/十连抽'):
            if not state['config']['features'].get('gacha',True):
                result = '本群已关闭抽卡。'
                draw_rejection = finished = True
            elif not state['config']['features'].get('wallet'):
                result = '收藏抽卡需要本群开启群币。'
                draw_rejection = finished = True
            elif not pool and not up_reply:
                from lib.button_spec import Btn
                count = 10 if game == '/十连抽' else 1
                result = '请选择卡池，可发送 /抽卡预览 ' + str(count) + ' 卡池名 [UP角色]'
                rows = [[Btn(p, f'/抽卡预览 {count} {p} ',
                             enter=p not in ('几率up招募', '神秘招募'), reply=True)]
                        for p in POOLS]
            else:
                pool=pool or dialog.pool
                name=text[3:].strip() if up_reply else ' '.join(parts[1:])
                if pool in ('几率up招募','神秘招募') and not name:
                    dialog.pool=pool
                    result='请回复 UP 角色名，或重新选择卡池。'
                else:
                    from .growth_commands import recruit
                    try:
                        await recruit(view, sender, store, pool, name, 10 if game == '/十连抽' else 1,
                                      confirm=not bool(command))
                    except ValueError as exc:
                        from . import growth_receipts
                        await growth_receipts.reject(store, view, 'draw',
                                                     GroupReply('抽卡未完成', [str(exc)]), sender, exc)
                    if _pending.get(key) is dialog:
                        _pending.pop(key)
                    return True
        elif game=='/乱速':
            if pair and min(map(int,pair.groups()))>0:
                result=legacy_tools.compare_speed_probability(*map(int,pair.groups()))
                finished=True
            else:result='请回复两个正整数速度，例如 190 200。'
        elif template:
            result=legacy_tools.calculate_speed(text)
            finished=not result.startswith('[Speed')
        elif game == '/测速' and (image or references or repeat_mode):
            from tools.speed_check import estimate_battle, recent_battle, remember_battle

            previous_battle = recent_battle(speed_key) if repeat_mode or not command else None
            if previous_battle and not image:
                dialog.reference_speeds = {
                    **previous_battle.get("_reference_speeds", {}), **dialog.reference_speeds,
                }
            dialog.reference_speeds.update(references)
            parsed = previous_battle if not image else None
            repeat_paths = ()
            if repeat_mode and parsed and parsed.get("analysis_mode") != dialog.speed_mode:
                repeat_paths = parsed.get("_source_paths", ())
                parsed = None
            if image or (repeat_mode and parsed is None):
                from .context import _current_user_workspace
                from tools.battle_parser import parse_battle_screenshots

                workspace=store.root/'workspaces'/hashlib.sha256(scope.encode()).hexdigest()
                workspace.mkdir(parents=True,exist_ok=True)
                token=_current_user_workspace.set(str(workspace))
                try:
                    from . import image_context

                    if image:
                        attachments = [a for a in await view.load_attachments() if not a.quoted]
                        paths = [a.path for a in image_context.local_images(attachments, workspace)]
                    else:
                        candidates = repeat_paths
                        if not candidates and not dialog.images:
                            owned = image_context.recall((scope, generation, key[1]), uploads_only=True)
                            candidates = [a.path for a in owned]
                        paths = [path for path in candidates if Path(path).is_file()
                                 and Path(path).resolve().is_relative_to(workspace.resolve())]
                    for path in paths:
                        if path not in dialog.images and len(dialog.images) < 2:
                            dialog.images.append(path)
                    if len(dialog.images)==2:
                        source_paths = dialog.images[:]
                        parsed = json.loads(await parse_battle_screenshots(
                            source_paths, mode=dialog.speed_mode, repair_paths=False,
                        ))
                        dialog.images.clear()
                        if _pending.get(key) is dialog and generation == store.group(scope)['generation']:
                            remember_battle(speed_key, parsed, paths=source_paths)
                finally:
                    _current_user_workspace.reset(token)

            if parsed and not parsed.get("error"):
                parsed["_reference_speeds"] = dict(dialog.reference_speeds)
                summary, clarification = estimate_battle(parsed, dialog.reference_speeds)
                result = summary or clarification
                finished = bool(summary)
                if summary:
                    parsed["summary"] = summary
                elif dialog.reference_speeds:
                    result += "\n可发送修正后的测速模板继续。"
                if parsed.get("mode") == "pair":
                    result += "\n回复「详情」查看行动值和技能依据。"
            elif parsed:
                result = parsed["error"] + "。请重传截图或发送文字模板。"
            elif dialog.images:
                result = "已收到第一张，请再发送另一张跑条截图。"
            elif image:
                result = "未读取到本人上传的截图，请重新上传。"
            else:
                result = "请发送跑条前和跑条后的截图。"
        else:result='请输入战斗数据，或上传跑条前后两张截图。文字示例：\n'+SPEED_FORMAT
    except Exception:
        result='游戏查询未能完成，请重新发起命令。'
        finished=True
    finally:
        dialog.busy=False
    if _pending.get(key) is dialog and dialog.generation==store.group(scope)['generation'] and dialog.expires>time.monotonic():
        if finished:_pending.pop(key,None)
        else:result+='\n5分钟内由本人补充，或发送 /取消。未开启非 @ 接收时请 @机器人补充。'
        reply = GroupReply(game[1:], [result], rows=rows)
        if draw_rejection:
            from . import growth_receipts
            await growth_receipts.reject(store, view, 'draw', reply, sender, result)
        else:
            await reply.send(sender)
    return True
