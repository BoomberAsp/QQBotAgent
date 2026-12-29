"""Single group command registry, exact aliases and per-command authorization."""
import re
from dataclasses import dataclass,replace

from lucima_bridge.manual import MANUAL_ALIASES, MANUAL_COMMAND, is_manual_command, manual_qq_reply
from .group_state import scope_for,identity_for,Conflict
from .group_service import GroupService
from .group_reply import GroupReply
from .sticker_help import GUIDE_COMMAND, SUBMIT_COMMAND, submission_guide
from .public_commands import PUBLIC_COMMANDS, PRIVATE_ONLY, dispatch_public

@dataclass(frozen=True)
class GroupCommand:
    name:str
    who:str='group_or_bot'
    usage:str=''
    aliases:tuple=()
    # Presentation only. Execution still checks permissions, switches and live orders.
    requires: tuple[str, ...] = ()
    requires_any: tuple[str, ...] = ()
    agent_visible: bool = True
    requires_confirmation: bool = False
    example: str = ""

    def description(self, *, for_agent=False):
        line = f"{self.name} {self.usage}".rstrip()
        if for_agent:
            aliases = [name for name in self.aliases if name.startswith("/") and not name.isascii()]
            if aliases:
                line += "（也可用 " + "、".join(aliases) + "）"
            if self.example:
                line += f"。示例 {self.name} {self.example}"
            if self.requires_confirmation:
                line += "（需本人确认）"
        return line

IMAGE_JOB_COMMANDS = (
    GroupCommand('/搜图', 'any', '[张数] 关键词，搜索并发送图片', requires=('image',)),
    GroupCommand('/图片进度', 'any', '[编号]，查询自己的搜图进度', requires=('image',)),
    GroupCommand('/发送已通过', 'any', '[编号]，发送自己的搜图结果', requires=('image',)),
)

GROWTH_COMMANDS = (
 GroupCommand('/抽卡','any','[卡池] [UP角色]，单抽',('/单抽',), requires=('wallet','gacha')),
 GroupCommand('/十连抽','any','[卡池] [UP角色]', requires=('wallet','gacha')),
 GroupCommand('/群签到','any','领取本群每日养成奖励（群币或好感经验）', requires_any=('wallet','bond')),
 GroupCommand('/群币','any','在群内回复自己的群币余额与累计所得',('/我的群币',), requires=('wallet',)),
 GroupCommand('/群好感','any','查看当前群人格的好感',('/好感度',), requires=('bond',)),
 GroupCommand('/抽卡记录','any','查看本群最近抽卡'),
 GroupCommand('/确认抽卡','any','<订单>，提交抽卡', requires=('wallet','gacha')),
 GroupCommand('/抽卡预览','any','<1|10> <卡池> [UP角色]', requires=('wallet','gacha'), requires_confirmation=True),
 GroupCommand('/主页','any','[昵称或 @成员]，查看群主页',('/徽章墙',)),
 GroupCommand('/主页确认','any','<候选编号>，确认同名成员'),
 GroupCommand('/主页编辑','any','编辑徽章和展示立绘',('/编辑徽章墙',), requires_confirmation=True),
 GroupCommand('/主页授权','any','<网页配对码>，授权正在打开的浏览器', requires=('editor',), requires_confirmation=True),
 GroupCommand('/发布主页','any','<预览编号>'),
 GroupCommand('/群榜','any','[余额|累计|好感|收藏|好运|狗托|淫乱] [页码]',('/排行榜',)),
 GroupCommand('/淫乱榜','any','[本周|近7天|今日|上周|本月] [页码]，默认加入，可用「规则」「退出」「加入」', requires=('judge',)),
 GroupCommand('/我的淫乱度','any','[周期]，在本群公开回复本人分数和上榜进度', requires=('judge',)),
 GroupCommand('/主页隐私','any','[群币|好感经验|好感等级|淫乱度|抽卡榜 显示|隐藏]'),
 GroupCommand('/狗托榜','any','[加入|刷新|退出|页码] 星陨真实抽卡',('/托榜',)),
 GroupCommand('/收藏','any','[分类 页码 星级] 或 [藏品名称 立绘槽位]'),
 GroupCommand('/收藏编辑','any','<藏品名称> <槽位> <改名|封面|删除> [名称]'),
 GroupCommand('/群商店','any','查看媒体配额和价格'),
 GroupCommand('/兑换生图','any','[确认 报价编号]，兑换一次生图配额', requires=('generation','wallet'), requires_confirmation=True),
 GroupCommand('/生图','any','[描述] [尺寸=比例或宽x高]，留空看指引，预览免费，确认扣配额', requires=('generation',), requires_confirmation=True, example='尺寸=16:9 雨夜书店'),
 GroupCommand('/立绘生成','any','<藏品名称> <参考槽位> <场景>', requires=('generation',), requires_confirmation=True, example='藏品名 0 雨夜书店'),
 GroupCommand('/立绘改词','any','<预览编号> <新提示词>', requires=('generation',)),
 GroupCommand('/生图尺寸','any','<预览编号> <比例或宽x高>', requires=('generation',)),
 GroupCommand('/确认生图','any','<预览编号>，使用 1 次配额', requires=('generation',)),
 GroupCommand('/取消生图','any','<预览编号>，取消待确认生图'),
 GroupCommand('/立绘结果','any','<作业编号>'),
 GroupCommand('/保存立绘','any','<作业编号> [槽位]，可先查看槽位'),
)

COMMANDS = (*IMAGE_JOB_COMMANDS, *GROWTH_COMMANDS,
 GroupCommand('/乱速','any','[速度1 速度2]，计算开场低速方先行动的概率，同速各半',('/luansu',)),
 GroupCommand('/测速','any','[行动值模板或两张截图]',('/测个速','/cesu','/compute speed')),
 GroupCommand('/群状态','any','查看本群状态',('/status','/群信息','/groupinfo','/ginfo')),GroupCommand('/群帮助','any','[养成]，查看群命令',('/帮助','/help','/命令','/介绍','/hello','/Hello','/你是谁')),
 GroupCommand(MANUAL_COMMAND,'any','查看 Lucima 概览与完整版手册',MANUAL_ALIASES),
 GroupCommand('/群人格','admin','内置名|默认',('/toggle personality',)),
 GroupCommand('/群面板','group_or_bot','打开管理卡片',('/toggle',)),
 GroupCommand('/群功能',usage='gacha|image|voice|wallet|bond|淫乱榜 开|关'),GroupCommand('/群参与',usage='仅召唤|跟随|自然'),
 GroupCommand('/群接收',usage='开|关'),GroupCommand('/群安静',usage='22:00-08:00|关'),
 GroupCommand('/群公告','any','[最新|入群须知|置顶|关键词]，读取本群公告'),
 GroupCommand('/群欢迎',usage='开|关|状态|模板 文字|重置，管理入群欢迎'),
 GroupCommand('/群卡片预览',usage='开|关，全量群自动附上原站和预览'),
 GroupCommand('/卡片','any','引用分享卡片并 @ 机器人，查看原站和预览'),
 GroupCommand('/群主动贴图',usage='开|关', requires=('image',)),
 GroupCommand(SUBMIT_COMMAND,'any','[用途] [描述：文字]，附一张图或引用自己发的图投稿', requires=('image',)),
 GroupCommand(GUIDE_COMMAND,'any','查看表情包投稿用法'),
 GroupCommand('/撤回表情','any','<投稿编号>，撤回本人投稿'),
 GroupCommand('/我的表情','any','查看本人在本群的最近投稿编号和状态'),
 GroupCommand('/群自动收表情',usage='开|关，群成员还需各自同意', requires=('image',)),
 GroupCommand('/表情投稿','any','开|关，允许自动投稿本人发送的平台表情包', requires=('image',)),
 GroupCommand('/群记忆',usage='[添加 内容|清空 确认]'),GroupCommand('/群重置',usage='重置历史（确认后执行）', requires_confirmation=True),
 GroupCommand('/群清除数据',usage='清除群历史、记忆和来源事实（确认后执行）', requires_confirmation=True),
 GroupCommand('/取消','any','取消自己的当前任务',('/结束',)),GroupCommand('/群操作','any','操作令牌', agent_visible=False),
 GroupCommand('/问卷答案','any','查看当前问卷草稿', requires=('survey',)),
 GroupCommand('/问卷详情','any','查看问卷审阅卡', requires=('survey',)),
 GroupCommand('/确认提交','any','提交当前问卷', requires=('survey',)),
 GroupCommand('/取消问卷','any','放弃当前问卷草稿',('/退出问卷',), requires=('survey',)),
 GroupCommand('/重试提交','any','[确认] 重试提交', requires=('survey',)),
 GroupCommand('/问卷选','any','<草稿> <题号> <选项号>', requires=('survey',)),
 GroupCommand('/问卷跳过','any','[草稿] [题号]', requires=('survey',)),
 GroupCommand('/问卷释放','admin','释放本群问卷锁', requires=('survey',)),
 GroupCommand('/问卷诊断','any','问卷命令诊断'),
)
COMMANDS += tuple(GroupCommand(c.name, 'any', c.usage, c.aliases,
                               requires=('survey',) if c.name == '/问卷' else ())
                  for c in PUBLIC_COMMANDS)
IDENTITY_COMMANDS=('/绑定身份','/绑定群身份','/确认绑定','/解除身份绑定','/个人记忆','/记住','/删除记忆','/公开记忆')

# QQ can leave the mention in event.content even on a genuine group-@ event.
# Stripping a textual envelope classifies the message; it never grants permission.
_MENTION_PREFIX = (
    r"^[\s\u200b\ufeff]*(?:(?:<@!?[\w.-]+>|\[CQ:at,[^\]\r\n]+\]|@[^\s/／＃#<>]+(?=\s|$))"
    r"[\s\u200b\ufeff]*)*"
)
_COMMAND_START = re.compile(_MENTION_PREFIX + r"([/／#＃])")


def without_mention_prefix(text):
    return re.sub(_MENTION_PREFIX, "", text, count=1)


def command_text(text):
    match = _COMMAND_START.match(text)
    if match is None:
        return None
    return '/' + text[match.end():].strip()

def parse(text):
    text=text.strip()
    if text.startswith('#'):text='/'+text[1:]
    if text.startswith('/toggle '):
        parts=text.split()
        if len(parts)==3 and parts[1] in ('gacha','image','voice') and parts[2] in ('on','off'):
            return next(c for c in COMMANDS if c.name=='/群功能'),parts[1]+' '+('开' if parts[2]=='on' else '关'),True
    for prefix,command in sorted([(p,c) for c in COMMANDS for p in (c.name,*c.aliases)],key=lambda item:len(item[0]),reverse=True):
        if text==prefix or (text.startswith(prefix) and text[len(prefix):len(prefix)+1].isspace()):return command,text[len(prefix):].strip(),prefix.startswith('/toggle')
    return None,'',False

def authorized(who,role,actor_role):return who=='any' or role=='admin' or (who=='group_or_bot' and actor_role in ('owner','admin'))

def command_prompt(config, role, actor_role):
    """Describe the current sender's commands without granting any tool access."""
    return "\n".join(filter(None, command_prompt_parts(config, role, actor_role)))


def command_prompt_parts(config, role, actor_role):
    """Separate common help from the current speaker's authorized extras."""
    restricted = []
    from . import growth_media, profile_editor, survey_flow
    from .group_state import DEFAULTS

    flags = {**DEFAULTS["features"], **config.get("features", {})}
    flags["survey"] = survey_flow.enabled()
    try:
        flags["editor"] = bool(profile_editor.editor_origin())
    except ValueError:
        flags["editor"] = False
    image_error = growth_media.image_unavailable_reason(config)
    flags["generation"] = not image_error
    lines = [
        "本群系统命令由成员在原群 @ 机器人发送。以下仅供说明，用法咨询不代为执行。"
        "确认编号、金额和状态以实际预览、报价或回执为准，不能编造或代确认。"
        "不要把命令当成已调用的工具。只说明与问题相关的用法。",
        "本群功能 " + "、".join(label + ("开" if flags.get(key) else "关") for key, label in (
            ("image", "图片"), ("wallet", "群币"), ("bond", "群好感"), ("judge", "淫乱榜"), ("gacha", "抽卡"), ("voice", "语音"))),
    ]
    if not config.get("announcements_enabled", True):
        lines.append("本群已关闭群公告读取。询问公告时请引导成员在 QQ 中查看，不根据历史推测。")
    for command in COMMANDS:
        if command.name == "/群公告" and not config.get("announcements_enabled", True):
            continue
        if not command.agent_visible or not authorized(command.who, role, actor_role):
            continue
        if not all(flags.get(key) for key in command.requires):
            continue
        if command.requires_any and not any(flags.get(key) for key in command.requires_any):
            continue
        target = lines if command.who == "any" else restricted
        target.append(command.description(for_agent=True))
    if flags.get("judge"):
        lines.append("淫乱度仅是本群成人向玩梗指数。全员后台统计，默认加入，达标后上榜。"
                     "用 /淫乱榜 退出 隐藏各期排名，退出后仍可查看榜单，用 /淫乱榜 加入 恢复。"
                     "可用 /淫乱榜 近7天 查看跨周排名，/淫乱榜 规则 查看上榜条件。「公开查分」会在群内回复本人得分和进度。主页淫乱度默认隐藏，和群命令榜单独立。不要推断成员性格或编造分数。")
    if not flags.get("wallet"):
        lines.append("群币未开启，不能进行群币抽卡或兑换。")
    if flags["editor"]:
        lines.append("发送 /主页编辑 可打开网页编辑器。")
    lines.append(growth_media.image_help_prompt(config, image_error))
    return "\n".join(lines), "\n".join(restricted)


_FEATURES = {"image": "图片", "gacha": "抽卡", "voice": "语音",
             "wallet": "群币", "bond": "群好感", "judge": "淫乱榜"}


def _feature_enabled(config, key):
    from .group_state import DEFAULTS
    return config["features"].get(key, DEFAULTS["features"].get(key, False))


def _judge_notice():
    from .judge_model import api_key
    notice = "本群收到的有效发言会分批交给百炼评估成人向玩梗。全员默认加入，达标后在群里展示昵称、头像和分数。" \
             "用 /淫乱榜 退出 隐藏排名，仍可查榜并继续计分。用 /淫乱榜 加入 恢复，主页另行设置。"
    if not api_key():
        notice += "当前缺少百炼凭据，暂无法计分。"
    return notice


def status(config):
    return [f"人格：{config['persona']}",f"参与：{dict(mention='仅召唤',follow='跟随',natural='自然')[config['mode']]}",
            '非 @ 上下文接收：'+('开启' if config['receive_all'] else '关闭'),
            '平台全量事件：'+{'unknown':'未知/尚未观测','on':'已观测到全量消息','off':'已关闭'}.get(config.get('platform_full_events','unknown'),'未知'),
            '群主需在机器人设置中开启全量推送；本地开关无法代替。',
            '安静时段：'+(config['quiet'] or '未设置'),
            '群公告读取：'+('开启' if config.get('announcements_enabled', True) else '关闭'),
            '入群欢迎：'+('开启' if config.get('welcome_enabled') else '关闭'),
            '卡片自动预览：'+('开启' if config['card_auto_preview'] else '关闭'),
            '功能策略：'+ '、'.join(name+('开' if _feature_enabled(config, key) else '关')
                                  for key, name in _FEATURES.items()),
            *([_judge_notice()] if _feature_enabled(config, "judge") else []),
            '功能策略开启不代表尚未接入的工具已可用；私人会话与邮箱请私聊。']

def operation_button(service,scope,actor,label,action,revision,callback=False):
    from lib.button_spec import Btn
    token=service.token(scope,actor,action,revision)
    return Btn(label=label,data='qb1:group.apply:'+token if callback else '/群操作 '+token,action='cb' if callback else 'cmd',reply=True,modal='确认清空本群历史？' if action.get('choice')=='clear' and callback else '')

def panel(service,scope,actor,role,state):
    from lib.button_spec import Btn
    rows=[];rev=state['config_revision'];c=state['config']
    for key, name in _FEATURES.items():
        enable = not _feature_enabled(c, key)
        label = ("开启" if enable else "关闭") + name
        action = dict(kind='patch', patch={'features': {key: enable}})
        if not rows or len(rows[-1]) == 3:
            rows.append([])
        rows[-1].append(operation_button(service, scope, actor, label, action, rev))
    rows.append([Btn('参与模式','/群参与 ',enter=False,reply=True),Btn('接收开','/群接收 开',reply=True),Btn('接收关','/群接收 关',reply=True)])
    if role=='admin':rows.append([Btn('切换人格','/群人格 ',enter=False,reply=True),operation_button(service,scope,actor,'恢复默认',dict(kind='persona',patch={'persona':'默认','history':'keep'}),rev,True),operation_button(service,scope,actor,'关闭',dict(kind='close'),rev,True)])
    return GroupReply('群管理面板',status(c)+['/群功能 image|gacha|voice|wallet|bond|淫乱榜 开|关；/群参与 仅召唤|跟随|自然；/群接收 开|关', '/群欢迎 开|关；/群安静 22:00-08:00|关；/群帮助 查看全部命令。']+([] if role=='admin' else ['人格修改需机器人管理员权限。']),rows)

def switch_reply(service,scope,actor,state):
    p=state['config'].get('persona_pending')
    if not p:return GroupReply('设置已更新',['人格未变化或已完成选择。'])
    rows=[[operation_button(service,scope,actor,'保留历史',dict(kind='history',operation=p['operation_id'],choice='keep'),state['config_revision'],True),operation_button(service,scope,actor,'清空历史',dict(kind='history',operation=p['operation_id'],choice='clear'),state['config_revision'],True)]]
    # Text fallback must remain actionable without keyboards.
    keep=service.token(scope,actor,dict(kind='history',operation=p['operation_id'],choice='keep'))
    clear=service.token(scope,actor,dict(kind='history',operation=p['operation_id'],choice='clear'))
    return GroupReply('已切换为 '+state['config']['persona'],['历史已保留并立即注入切换提示。10分钟内可选择；过期保留。','清空仅删除本群对话，不删除公共记忆、成员事实或好感。','保留：/群操作 '+keep,'清空：/群操作 '+clear],rows)

async def dispatch(view,sender,role,store):
    from . import group_runtime as runtime
    text = command_text(view.text)
    from .group_games import GAMES,dispatch_game
    if text is None:
        return await dispatch_game(view,sender,store)
    if text == "/卡片" or text.split(maxsplit=1)[0] in {command.name for command in IMAGE_JOB_COMMANDS}:
        return False  # The group turn applies participation and reply quotas.
    if not(view.mentioned or view.reply_to_bot):
        if text=='/取消' and store.group(scope_for(view))['config']['receive_all']:
            await dispatch_game(view,sender,store,'/取消')
        return True
    # Survey commands need the full view (group/scope/sender) — the generic
    # dispatch_public path only passes text+user_id and cannot start a draft.
    from . import survey_flow
    if survey_flow.is_survey_command(text):
        # command_text() already removed the <@openid>/CQ:at prefix that
        # QQ official group content keeps; pass that cleaned text on.
        if await survey_flow.try_handle(replace(view, text=text), sender):
            return True
        await GroupReply('问卷功能当前未启用',
                         ['请管理员开启 SURVEY_ENABLED=1 后重启机器人。']).send(sender)
        return True
    if text.partition(' ')[0] in IDENTITY_COMMANDS:
        await runtime.manage_identity(replace(view,text=text),sender);return True
    if text.split()[0].lower() in PRIVATE_ONLY and text.split()[0] != '/好感度':
        await GroupReply('此命令请在私聊中使用',['群内可用命令见 /群帮助。']).send(sender)
        return True
    cmd,rest,alias=parse(MANUAL_COMMAND if is_manual_command(text) else text)
    if cmd is None:
        await GroupReply('未知命令',['发送 /群帮助 查看本群可用命令。']).send(sender);return True
    if survey_flow.is_survey_command(cmd.name):
        # Defence in depth for registered survey commands: never let them
        # fall through to the generic service.patch() branch.
        rewritten=cmd.name+((' '+rest) if rest else '')
        if await survey_flow.try_handle(replace(view,text=rewritten), sender):
            return True
        await GroupReply('问卷功能当前未启用',
                         ['请管理员开启 SURVEY_ENABLED=1 后重启机器人。']).send(sender)
        return True
    if not authorized(cmd.who,role,view.actor_role):
        await GroupReply('权限不足',['此操作需要机器人管理员权限。' if cmd.who=='admin' else '此操作需要群主、群管理员或机器人管理员权限。']).send(sender);return True
    if cmd.name in {'/群签到', '/群币', '/群好感', '/抽卡记录', '/确认抽卡', '/抽卡预览',
                     '/主页', '/主页确认', '/主页编辑', '/主页授权', '/发布主页', '/群榜', '/狗托榜', '/收藏', '/收藏编辑',
                     '/淫乱榜', '/我的淫乱度', '/主页隐私'}:
        from . import growth_commands
        try:
            await growth_commands.dispatch(view, sender, store, cmd.name, rest)
        except ValueError as exc:
            reply = GroupReply('操作未完成', [str(exc)])
            operation = {'/确认抽卡': 'draw', '/抽卡预览': 'draw', '/发布主页': 'profile'}.get(cmd.name)
            if operation:
                from . import growth_receipts
                await growth_receipts.reject(store, view, operation, reply, sender, exc)
            else:
                await reply.send(sender)
        return True
    if cmd.name in {'/群商店', '/兑换生图', '/生图', '/立绘生成', '/立绘改词', '/生图尺寸', '/确认生图', '/取消生图', '/立绘结果', '/保存立绘'}:
        from . import growth_media
        try:
            await growth_media.dispatch(view, sender, store, cmd.name, rest)
        except ValueError as exc:
            reply = GroupReply('操作未完成', [str(exc)])
            if cmd.name in {'/兑换生图', '/生图', '/立绘生成', '/立绘改词', '/生图尺寸', '/确认生图'}:
                from . import growth_receipts
                operation = 'quota' if cmd.name == '/兑换生图' else 'image'
                await growth_receipts.reject(store, view, operation, reply, sender, exc)
            else:
                await reply.send(sender)
        return True
    if cmd.name == GUIDE_COMMAND or (cmd.name == SUBMIT_COMMAND and not (
        view.attachments or view.attachment_kinds or view.has_image_quote or view.reply_message_id
    )):
        enabled = store.group(scope_for(view))["config"]["features"].get("image", True)
        await submission_guide(group=True, image_enabled=enabled).send(sender)
        return True
    if cmd.name in {SUBMIT_COMMAND, "/撤回表情", "/我的表情", "/群自动收表情", "/表情投稿"}:
        from . import sticker_group, sticker_intake
        scope = scope_for(view)
        owner = sticker_intake.owner_key(scope, view.user_id)
        try:
            if cmd.name == SUBMIT_COMMAND:
                result = await sticker_group.submit(view, store, store.group(scope), rest)
            elif cmd.name == "/撤回表情":
                result = ("已撤回，本群的候选和可发送列表已更新。"
                          if sticker_intake.withdraw(rest, scope, owner) else "找不到可撤回的本人投稿。")
            elif cmd.name == "/我的表情":
                labels = {"pending": "待审核", "published": "已发布", "rejected": "已拒绝", "withdrawn": "已撤回"}
                rows = sticker_intake.submissions(scope, owner)
                result = "\n".join(f"{ident} · {labels.get(status, status)}" for ident, status in rows) or "你在本群还没有表情包投稿。"
            else:
                who = "" if cmd.name == "/群自动收表情" else owner
                enabled = sticker_intake.consent(scope, who, onoff(rest))
                result = ("自动投稿已开启。只有本群和投稿者都开启才会收录，审核后仅本群可用。"
                          if enabled else "自动投稿已关闭。此前的投稿可以用 /撤回表情 撤回。")
        except (ValueError, OSError) as error:
            result = str(error) if isinstance(error, ValueError) else "表情包库暂时不可用。"
        await runtime.send_text(sender, result)
        return True
    if cmd.name == MANUAL_COMMAND:
        await runtime.send_text(sender, manual_qq_reply() if not rest else "用法 " + MANUAL_COMMAND)
        return True
    if cmd.name in GAMES or cmd.name=='/取消':
        if await dispatch_game(view,sender,store,cmd.name,rest):
            return True
    public=next((c for c in PUBLIC_COMMANDS if c.name==cmd.name),None)
    if public is not None:
        from .context import _turn_sender,_current_group_id
        token=_turn_sender.set(sender)
        group_token=_current_group_id.set(view.group_id)
        try:
            images=store.group(scope_for(view))['config']['features'].get('image',True)
            if not await dispatch_public(public,rest,view.user_id,allow_images=images,view=view):
                await GroupReply('命令参数有误',[cmd.name+' '+cmd.usage]).send(sender)
        finally:
            _current_group_id.reset(group_token)
            _turn_sender.reset(token)
        return True
    service=GroupService(store);scope=scope_for(view);actor=identity_for(view)
    effective='admin' if role=='admin' else 'group_or_bot' if view.actor_role in ('owner','admin') else 'any'
    service.expire_pending(scope);state=store.group(scope);rev=state['config_revision'];name=cmd.name
    reply=GroupReply('设置已更新')
    try:
        if name == '/群帮助':
            if rest == '养成':
                lines = [c.description() for c in GROWTH_COMMANDS]
                lines.extend(['/排行榜 同 /群榜', '/群功能 群币|群好感 开|关（群管理员）',
                              '/群功能 淫乱榜 开|关（群管理员），开启后全员默认加入，退出后仍可查榜并继续计分。',
                              '看群友主页时发送 @机器人 /主页 @群成员。'])
                reply = GroupReply('群聊养成命令', lines)
            else:
                lines = ['/群帮助 养成 · 签到、抽卡、主页、收藏、排行及生图',
                         '/群榜 或 /排行榜 · 查看本群排行榜']
                lines.extend(c.description() + ('（仅机管）' if c.who == 'admin' else '')
                             for c in COMMANDS if c not in GROWTH_COMMANDS and c.name != '/群操作')
                lines.append('身份与个人事实可用 /绑定身份 和 /记住 我……。管理个人记忆请私聊。')
                reply = GroupReply('群命令', lines)
        elif name == '/群公告':
            if not state["config"]["announcements_enabled"]:
                await runtime.send_text(sender, "本群已关闭群公告读取，请在 QQ 群公告中查看。")
                return True
            from .group_announcements import command
            result = await command(view, rest)
            current = store.group(scope)
            if current["generation"] == state["generation"] and current["config"]["status"] == "active":
                await runtime.send_text(sender, "【本群公告】\n" + result)
            return True
        elif name == '/群欢迎':
            from .group_welcome import DEFAULT_TEXT
            if rest in ("开", "关"):
                changes = {"welcome_enabled": onoff(rest)}
            elif rest == "重置":
                changes = {"welcome_template": ""}
            elif rest.startswith("模板 ") and rest[3:].strip():
                changes = {"welcome_template": rest[3:].strip()}
            elif rest in ("", "状态"):
                changes = {}
            else:
                raise ValueError("用法：/群欢迎 开|关|状态|模板 文字|重置")
            if changes:
                state = service.patch(scope, changes, actor, effective, rev)
            cfg = state["config"]
            lines = ["欢迎语：" + (cfg["welcome_template"] or DEFAULT_TEXT),
                     "使用 /群欢迎 模板 文字 自定义，可用 {人数}。/群欢迎 重置 恢复默认文案。"]
            if view.platform == "qq_official":
                if view.member_events_enabled is False:
                    lines.append("本实例尚未订阅群成员事件，请机器人管理员开启 group_members 并重启。")
                lines.append("请在 QQ 群设置中允许机器人主动发送消息。")
            reply = GroupReply("入群欢迎已" + ("开启" if cfg["welcome_enabled"] else "关闭"), lines)
        elif name=='/群状态':
            reply=GroupReply('本群状态',status(state['config']))
            if not service.personas.is_builtin(state['config']['persona']):reply.lines.append('配置人格无效，运行时使用assistant；请机器人管理员重新设置。')
        elif name=='/群面板':reply=panel(service,scope,actor,role,state)
        elif name=='/取消':
            job=runtime._jobs.get(scope)
            if job and (job[0]==actor or effective in ('admin','group_or_bot')):job[1].cancel();reply.lines=['已取消群任务。']
            else:reply.lines=['没有可由你取消的群任务。']
        elif name=='/群操作':
            changed=service.consume(scope,actor,rest,effective)
            reply=switch_reply(service,scope,actor,changed) if changed['config'].get('persona_pending') else GroupReply('操作已完成')
            if not _feature_enabled(state["config"], "judge") and _feature_enabled(changed["config"], "judge"):
                reply.lines.append(_judge_notice())
        elif name=='/群人格':
            changed=service.patch(scope,{'persona':rest,'history':'keep'},actor,effective,rev,prompt=True)
            reply=switch_reply(service,scope,actor,changed)
        elif name in ('/群重置','/群清除数据'):
            action=dict(kind='reset',clear=name=='/群清除数据');token=service.token(scope,actor,action)
            from lib.button_spec import Btn
            reply=GroupReply('请确认',['将清除群对话'+('、公共记忆及本群来源事实' if action['clear'] else '')+'；共享好感保留。','10分钟内发送 /群操作 '+token],[[Btn('确认操作','/群操作 '+token,reply=True)]])
        elif name=='/群记忆':
            if not rest:reply=GroupReply('群公共记忆',state['memory'] or ['暂无记录'])
            elif rest=='清空 确认':store.memory(scope,clear=True,expected=rev)
            elif rest.startswith('添加 '):store.memory(scope,'管理员确认：'+rest[3:].strip(),expected=rev)
            else:raise ValueError('用法：/群记忆 添加 内容 或 /群记忆 清空 确认')
        else:
            if name=='/群功能':
                feature, flag = rest.split()
                feature = {'群币': 'wallet', '群好感': 'bond', '抽卡': 'gacha', '生图': 'image', '淫乱榜': 'judge', '淫乱度': 'judge'}.get(feature, feature)
                patch = {'features': {feature: onoff(flag)}}
            elif name=='/群参与':patch={'mode':{'仅召唤':'mention','跟随':'follow','自然':'natural'}[rest]}
            elif name=='/群接收':patch={'receive_all':onoff(rest)}
            elif name=='/群卡片预览':patch={'card_auto_preview':onoff(rest)}
            elif name=='/群主动贴图':patch={'proactive_stickers':onoff(rest)}
            elif name=='/群安静':patch={'quiet':'' if rest=='关' else rest}
            service.patch(scope,patch,actor,effective,rev)
            if patch.get('features', {}).get('judge'):
                reply.lines.append(_judge_notice())
    except (ValueError,KeyError,PermissionError,TypeError) as exc:
        reply=GroupReply('操作未完成',[str(exc) if isinstance(exc,(ValueError,PermissionError)) else '参数错误，请查看 /群帮助'])
    if alias:reply.lines.append('旧命令已更名：'+cmd.name+'；兼容期后将移除。')
    await reply.send(sender)
    return True

def onoff(value):
    if value not in ('开','关'):raise ValueError('请输入 开 或 关')
    return value=='开'
