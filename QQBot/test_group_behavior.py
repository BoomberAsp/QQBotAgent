"""Offline group isolation and delivery regressions: python -m unittest test_group_behavior -v."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from agent.inbound import InboundMessage
from agent.group_chatter import split_chatter
from agent.group_state import GroupStore, scope_for, identity_for, parse_media_reply
from agent import group_runtime as runtime


def view(user='a', group='g', message='m', **kw):
    return InboundMessage(user_id=user, group_id=group, is_group=bool(group),
                          self_id='bot', platform='qq_official', message_id=message,
                          mentioned=True, text='你好', **kw)


class ChatterTests(unittest.TestCase):
    def test_split_at_sentence_boundaries_and_keep_content(self):
        text = "哈哈！它还知道把柜门关上。看这熟练度，估计不是第一次了。"
        first = "哈哈！它还知道把柜门关上。"
        self.assertEqual(split_chatter(text, 3), [first, text[len(first):]])
        self.assertEqual(split_chatter(text, 1), [text])
        self.assertEqual(split_chatter(text, 3, mention_every_part=True), [text])

    def test_preserve_quotes_links_and_structured_content(self):
        text = "它说「你又偷吃了吗？我都看到了！」笑死我了。看它那副理直气壮的样子。"
        pieces = split_chatter(text, 3)
        self.assertEqual(len(pieces), 2)
        self.assertIn("你又偷吃了吗？我都看到了！", pieces[0])
        for protected in (
            "第一句够长可以切开。来源 https://example.com。",
            "这里是代码块。"+chr(10)+chr(96)+"example"+chr(96),
            "这里是说明。"+chr(10)+"1. 按原顺序使用。",
        ):
            self.assertEqual(split_chatter(protected, 3), [protected])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = GroupStore(self.tmp.name)

    def test_generation_and_group_isolation(self):
        s = self.store
        a,b = scope_for(view()),scope_for(view(group='other'))
        gen = s.group(a)['generation']
        self.assertTrue(s.commit(a,gen,'one','A','hello','world'))
        self.assertEqual(s.history(b),[])
        s.configure(a,persona='roxy',receive_all=True)
        self.assertEqual(len(s.history(a)),2)
        self.assertFalse(s.commit(a,gen,'old','A','stale','result'))
        self.assertTrue(s.group(a)['config']['receive_all'])
        self.assertEqual(s.group(a)['config']['persona'],'roxy')

    def test_legacy_history_hides_encoded_mention_ids(self):
        scope = scope_for(view())
        generation = self.store.group(scope)["generation"]
        self.store.commit(scope, generation, "old", "member", "<@old_openid> 来领票", "好")
        for limit in (0, 20):
            history = json.dumps(self.store.history(scope, limit=limit), ensure_ascii=False)
            self.assertIn("[提及了群成员] 来领票", history)
            self.assertNotIn("old_openid", history)

    def test_sticker_markers_in_old_answers_are_not_replayed(self):
        scope = scope_for(view())
        generation = self.store.group(scope)["generation"]
        self.store.commit(scope, generation, "old", "member", "来张图", "好呀\n**[[STICKER:old]]**")
        self.assertEqual(self.store.history(scope)[-1]["content"], "好呀")
        summary = json.loads(self.store.history(scope, limit=0)[0]["content"].split("\n", 1)[1])
        self.assertEqual(summary[0]["answer_excerpt"], "好呀")
        self.assertFalse(summary[0]["image_sent"])
        self.assertEqual(self.store.recent_answer(scope, generation, "member", 0), "好呀")

    def test_sticker_formatting_and_fragment_cleanup(self):
        asset = "sticker_" + "a" * 32
        marker = "[[STICKER:" + asset + "]]"
        for wrapped in (marker, "**" + marker + "**", "_" + marker + "_", "\x60" + marker + "\x60",
                        "\x60\x60\x60\n" + marker + "\n\x60\x60\x60",
                        r"\[\[sticker：sticker\_" + "a" * 32 + r"\]\]"):
            with self.subTest(wrapped=wrapped):
                reply = parse_media_reply(wrapped + "\n备用文字", {asset})
                self.assertTrue(reply.sticker_first)
                self.assertEqual(reply.sticker_id, asset)
                self.assertEqual(reply.text, "备用文字")
        for fragment in (marker[:-1], "[STICKER:old]", asset + "]", "stick_" + "b" * 20):
            with self.subTest(fragment=fragment):
                reply = parse_media_reply("正文\n" + fragment, {asset})
                self.assertEqual(reply.text, "正文")
                self.assertFalse(reply.sticker_id)
        paragraph = "第一段。\n\n第二段。"
        self.assertEqual(parse_media_reply(paragraph + "\n" + marker).text, paragraph)
        self.assertEqual(parse_media_reply("开头" + marker + "\n下一行").text, "开头\n下一行")
        self.assertEqual(parse_media_reply("开头[[STICKER:old 后面的文字").text, "开头 后面的文字")
        ordinary = "普通的 **加粗**、[链接](https://example.com) 和 sticker_pack"
        self.assertEqual(parse_media_reply(ordinary).text, ordinary)

    def test_media_history_uses_delivery_records_instead_of_legacy_text(self):
        scope = scope_for(view())
        generation = self.store.group(scope)["generation"]
        receipt = "[已投递图片：stick_old]"
        self.store.commit(scope, generation, "text-only", "member", "来张图", receipt)
        self.store.delivery(scope, "text-only", "sent")
        self.store.commit(scope, generation, "real-image", "member", "第二张", "这张也行\n" + receipt)
        self.store.delivery(scope, "real-image:media", "sent")

        history = self.store.history(scope)
        self.assertEqual([entry["content"] for entry in history if entry["role"] == "assistant"], ["这张也行"])
        self.assertEqual([entry["role"] for entry in history], ["user", "user", "assistant", "system"])
        self.assertIn("发送了图片", history[-1]["content"])
        summary = json.loads(self.store.history(scope, limit=0)[0]["content"].split("\n", 1)[1])
        self.assertEqual([turn["image_sent"] for turn in summary], [False, True])
        self.assertNotIn("stick_old", json.dumps(history + summary, ensure_ascii=False))

    def bind(self):
        s=self.store
        g,p=s.identity(view()),s.identity(view(user='dm',group=''))
        scope=scope_for(view())
        code=s.begin_binding(g['identity'],scope)
        nonce=s.claim_binding(code,p['identity'])
        with self.assertRaises(ValueError):
            s.confirm_binding(g['identity'],'wrong',code,nonce)
        s.confirm_binding(g['identity'],scope,code,nonce)
        return s.resolve(g['identity']),p,scope

    def test_binding_visibility_unlink_and_tombstones(self):
        s=self.store
        g,p,scope=self.bind()
        self.assertEqual(g['bond_user'],'dm')
        s.group(scope)
        s.add_fact(g['identity'],scope,'a','我喜欢Python','source_group',g['revision'],0)
        s.add_fact(p['identity'],'private','b','私有事实','private',p['revision'])
        self.assertEqual(len(s.facts(p['identity'],'private')),2)
        self.assertEqual(len(s.facts(g['identity'],'group',scope)),1)
        self.assertEqual(s.facts(g['identity'],'group','other'),[])
        stranger=s.identity(view(user='stranger',group=''))
        self.assertEqual(s.facts(stranger['identity'],'private'),[])
        fid=s.facts(g['identity'],'group',scope)[0]['id']
        self.assertTrue(s.change_fact(p['identity'],fid,public=True))
        self.assertEqual(len(s.facts(g['identity'],'group','other')),1)
        self.assertTrue(s.change_fact(p['identity'],fid,delete=True))
        self.assertFalse(s.add_fact(g['identity'],scope,'later','旧任务','source_group',g['revision']))
        s.unlink(g['identity'])
        self.assertNotEqual(s.resolve(g['identity'])['bond_user'],'dm')
        self.assertEqual(s.facts(g['identity'],'private'),[])

    def test_clear_blocks_old_fact_writer_and_duplicate_event(self):
        s=self.store; v=view(); scope=scope_for(v); i=s.identity(v)
        s.group(scope)
        self.assertTrue(s.claim(scope,'event'))
        self.assertFalse(s.claim(scope,'event'))
        self.assertTrue(s.claim(scope_for(view(group='other')),'event'))
        s.reset(scope,clear=True)
        self.assertFalse(s.add_fact(i['identity'],scope,'e','我喜欢猫','source_group',i['revision'],0))

    def test_quota_is_durable(self):
        s=self.store; scope=scope_for(view()); config=s.group(scope)['config']
        self.assertTrue(s.reserve_auto(scope,config,100000))
        self.assertFalse(GroupStore(self.tmp.name).reserve_auto(scope,config,100001))
        self.assertTrue(s.reserve_auto(scope,config,100181))

    def test_onebot_identity_shared_without_nickname_matching(self):
        a,b=view(),view(group='')
        a.platform=b.platform='onebot'
        self.assertEqual(self.store.identity(a),self.store.identity(b))
        a.platform=b.platform='qq_official'
        self.assertNotEqual(self.store.identity(a)['canonical'],self.store.identity(b)['canonical'])

    def test_bond_group_does_not_refresh_private_contact(self):
        from agent.bond import BondManager
        b=BondManager(base_dir=str(Path(self.tmp.name)/'bonds'),config_path=str(Path(self.tmp.name)/'missing'))
        b.settle_turn('a','rubi',event_id='dm')
        last=b.get_state('a','rubi')['stats']['last_seen']
        result=b.settle_turn('a','rubi',event_id='g',channel='group')
        self.assertEqual(last,b.get_state('a','rubi')['stats']['last_seen'])
        self.assertTrue(b.settle_turn('a','rubi',event_id='g',channel='group')['duplicate'])
        self.assertEqual(b.get_state('a','rubi')['exp'],result['exp'])


class PrivateImageSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_caption_merges_without_offering_reverse_search(self):
        from agent import image_context
        from agent.inbound import Attachment
        from tools.image_source_tools import prepare

        with tempfile.TemporaryDirectory() as workspace:
            path = Path(workspace) / "photo.png"
            path.touch()
            photo = InboundMessage(user_id="a", self_id="bot", message_id="p", platform="onebot",
                                   attachments=[Attachment("image", str(path))])
            caption = InboundMessage(user_id="a", self_id="bot", message_id="c", platform="onebot",
                                     text="它怎么趴键盘上了")
            waiting = asyncio.create_task(image_context.coalesce_private_images(photo, "private"))
            await asyncio.sleep(0)
            self.assertIsNone(await image_context.coalesce_private_images(caption, "private"))
            grouped = await waiting
            attachments = await grouped.load_attachments()
            self.assertEqual(grouped.text, caption.text)
            self.assertEqual([att.path for att in attachments], [str(path)])
            with patch.dict("os.environ", {"FIND_SOURCE_ENABLED": "on"}):
                offer = prepare(grouped, workspace, attachments, "", text=grouped.text)
            self.assertEqual(offer.question, "")
            self.assertFalse(offer.authorized)

    async def test_private_source_intent_needs_no_command_or_confirmation(self):
        from contextlib import ExitStack
        from agent import survey_flow
        from agent.cognitive_state import current_scope
        from agent.inbound import Attachment
        from lib.reverse_search import service, source_verification
        from lib.reverse_search.source_evidence import SourceEvidence
        from lib.reverse_search.vlm import parse_clues
        from tools import image_source_followup, image_source_tools

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            dirs = ("USER_DATA_ROOT", "CHARACTERS_DIR", "BONDS_DIR",
                    "MAILBOX_DIR", "MEMORY_DIR", "ASSETS_DIR")
            stack.enter_context(patch.dict("os.environ", {
                key: str(Path(tmp) / key.lower()) for key in dirs
            }))
            from agent import turn

            path = Path(tmp) / "photo.png"
            data = b"\x89PNG\r\n\x1a\n" + bytes(1000)
            path.write_bytes(data)
            pm = NS(resolve_effective_personality=lambda *args: "assistant",
                    get_mode=lambda persona: "unified", get_short_name=lambda persona: "Roxy")
            model = NS(flash_client=NS(), classify_complexity=AsyncMock(return_value="simple"))

            async def run(*args, allowed_tools, **kwargs):
                if "find_image_source" in allowed_tools:
                    self.assertEqual(allowed_tools, {"find_image_source"})
                    await turn._tool_registry.execute("find_image_source", {})
                    return "模型误称找不到来源"
                return "普通回复"

            stack.enter_context(patch.dict("os.environ", {"FIND_SOURCE_ENABLED": "on"}))
            stack.enter_context(patch.object(survey_flow, "try_handle", AsyncMock(return_value=False)))
            model_run = AsyncMock(side_effect=run)
            stack.enter_context(patch.multiple(
                turn,
                _workspace_manager=NS(ensure_dirs=MagicMock(), get_workspace=lambda user: tmp),
                _special_sessions=NS(get_active=lambda user: None),
                _session_manager=NS(message_count=lambda user: 0),
                _handle_cleanup_flow=AsyncMock(return_value=False),
                _quota_warning=lambda user: "",
                _record_session_file=MagicMock(),
                _record_file=MagicMock(),
                _any_vision_client=lambda: False,
                _build_render_context=lambda mode: "",
                get_character_registry=lambda: pm,
                _model_router=model,
                _story_persona_allowed=lambda persona: False,
                _safe_send=AsyncMock(return_value=True),
                _send_response=AsyncMock(),
                agent=NS(run=model_run),
            ))
            profile_url = "https://x.com/ChocoQAQ"
            search = stack.enter_context(patch.object(service, "run", AsyncMock(
                return_value=service.FindResult(
                    vlm_text="查到图片来源。", visual=parse_clues('{"watermarks":["@ChocoQAQ"]}'),
                    sources=[SourceEvidence("https://vgen.co/ChocoQAQ", match="watermark"),
                             SourceEvidence("https://mobile.twstalker.com/ChocoQAQ", match="watermark"),
                             SourceEvidence(profile_url, kind="profile", match="watermark"),
                             SourceEvidence("https://x.com/ChocoQAQ/status/123", kind="post", match="watermark")]))))
            read = stack.enter_context(patch.object(source_verification, "read_public_profile",
                                    AsyncMock(side_effect=asyncio.TimeoutError)))
            lookup = stack.enter_context(patch.object(source_verification, "lookup_watermark", AsyncMock()))
            stack.callback(image_source_followup._recent.clear)
            token = current_scope.set("private-test")
            stack.callback(current_scope.reset, token)

            async def send(text, message, image=False):
                v = view(user="private-user", group="", message=message)
                v.text = text
                if image:
                    v.attachments = [Attachment("image", str(path))]
                await turn.handle_agent_turn(v)

            await send("", "first", image=True)
            self.assertNotIn("要帮你查", turn._safe_send.await_args.args[0])
            await send("不用了", "no")
            await send("可以", "unrelated-yes")
            search.assert_not_awaited()
            await send("", "second", image=True)
            await send("查来源", "natural-intent")
            search.assert_awaited_once_with(data, image_path=str(path), user_id="private-user")
            self.assertIn("https://x.com/ChocoQAQ/status/123", turn._send_response.await_args.args[0])
            model_run.reset_mock()
            await send("帮我去抓取一下那个账号", "profile-followup")
            self.assertIn(profile_url, turn._safe_send.await_args.args[0])
            self.assertIn("原图出处待核实", turn._safe_send.await_args.args[0])
            self.assertNotIn("超时", turn._safe_send.await_args.args[0])
            model_run.assert_not_awaited()
            read.assert_awaited_once_with(profile_url)
            lookup.assert_not_awaited()
            search.assert_awaited_once()
            await send("帮我查这张图的出处", "explicit", image=True)
            self.assertEqual(search.await_count, 2)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import agent
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=GroupStore(self.tmp.name)
        self.sender=NS(send_group_text=AsyncMock(return_value='sent'))
        self.calls=[]
        async def run(*args,**kwargs):
            self.calls.append(runtime.current_group_run.get())
            return '公开回答'
        self.fake=NS(default_sender=self.sender,agent=NS(run=run),
            _perm_manager=NS(get_role=lambda u:NS(value='regular'),get_allowed_tools=lambda r:{'get_time','read_file'}),
            get_group_features=lambda:NS(refresh=lambda:None,get_disabled_tools=lambda g:set()),
            _bond_manager=NS(get_level=lambda *a:2,settle_turn=MagicMock()),
            _model_router=NS(flash_client=NS(chat_completion=AsyncMock(return_value='{}'))),
            set_usage_context=lambda *a:None)
        pm=NS(is_builtin=lambda p:True,load=lambda p:'群人格',get_mode=lambda p:'split')
        for p in (patch.object(runtime,'_store',self.store),
                  patch.object(agent,'turn',self.fake,create=True),
                  patch.dict('sys.modules',{'agent.turn':self.fake}),
                  patch('agent.character_registry.get_character_registry',return_value=pm)):
            p.start(); self.addCleanup(p.stop)
        for name in ('_locks','_buffers','_follow','_jobs','_confirmations'):
            getattr(runtime,name).clear()

    async def test_judge_before_reply_gate_and_after_command_and_delivery_filters(self):
        from agent import group_judge
        request = view(message="received")
        request.mentioned = False
        scope = scope_for(request)
        self.store.configure(scope, receive_all=True, mode="mention", features={"judge": True})
        with patch.object(group_judge, "observe") as observe, patch("agent.growth_profiles.schedule"):
            await runtime.run_group_turn(request, self.sender)
            await runtime.run_group_turn(request, self.sender)
            command = view(message="command")
            command.text = "/淫乱榜 加入"
            await runtime.run_group_turn(command, self.sender)
            self.assertIn("已加入", self.sender.send_group_text.await_args.args[0])
            self.assertEqual(observe.call_count, 1)
            self.assertFalse(self.calls)
            self.store.configure(scope, features={"judge": False})
            request.message_id = "disabled"
            await runtime.run_group_turn(request, self.sender)
            self.assertEqual(observe.call_count, 1)

    async def test_group_cache_greeting_and_followup_keep_reference_context(self):
        first = view(message="first")
        self.store.configure(scope_for(first), receive_all=True)
        self.fake._perm_manager.get_allowed_tools = lambda role: {"story_search"}
        with (patch("lib.story_router.make_scope", return_value=None),
              patch("agent.group_resources.retrieve", return_value="reference") as search):
            await runtime.run_group_turn(first, self.sender)
            search.assert_not_called()
            self.assertEqual(self.calls[-1].event_limit, 1)
            followup = view(message="second", reply_message_id="first", actor_role="owner")
            followup.text = "刚才那条说了什么？"
            await runtime.run_group_turn(followup, self.sender)
            search.assert_called_once()
        run = self.calls[-1]
        self.assertEqual(run.event_limit, 5)
        self.assertIn("reference", run.context)
        self.assertIn("你好", str(run.history))
        self.assertNotIn("你好", run.context)
        self.assertEqual(run.command_help, self.calls[0].command_help)
        self.assertNotIn("/群功能 ", self.calls[0].restricted_help)
        self.assertIn("/群功能 ", run.restricted_help)

    async def test_command_catalog_uses_registry_and_group_permissions(self):
        from agent import group_commands as commands, growth_media
        extra = commands.GroupCommand("/示例测试", "any", "注册即显示", example="输入", requires_confirmation=True)
        flags = {"image": True, "wallet": True, "bond": False, "gacha": False}
        with patch.object(commands, "COMMANDS", (*commands.COMMANDS, extra)), \
                patch.object(growth_media.media_gen, "is_image_available", return_value=True), \
                patch.dict("os.environ", {"PROFILE_EDITOR_URL": "", "SURVEY_ENABLED": "0"}):
            def catalog(role="regular", actor_role="member"):
                return commands.command_prompt({"features": flags}, role, actor_role)

            member = catalog()
            self.assertIn("/示例测试 注册即显示。示例 /示例测试 输入（需本人确认）", member)
            self.assertIn("/生图 尺寸=16:9 雨夜书店", member)
            self.assertIn("/排行榜", member)
            self.assertIn("/群签到 ", member)
            self.assertIn("/抽卡记录 ", member)
            for name in ("/群操作", "/群功能", "/群人格", "/抽卡 ", "/抽卡预览", "/十连抽",
                         "/确认抽卡", "/群好感", "/主页授权", "/问卷 ", "/问卷答案", "/邮件"):
                self.assertNotIn(name, member)
            self.assertIn("/群功能 ", catalog(actor_role="owner"))
            self.assertNotIn("/群人格 ", catalog(actor_role="admin"))
            self.assertIn("/群人格 ", catalog(role="admin"))
            flags.update(gacha=True)
            self.assertIn("/抽卡 ", catalog())
            flags.update(wallet=False)
            self.assertNotIn("/群签到 ", catalog())
            self.assertNotIn("/抽卡 ", catalog())
            self.assertNotIn("/兑换生图", catalog())
            flags.update(bond=True, image=False)
            self.assertIn("/群签到 ", catalog())
            self.assertIn("/群好感 ", catalog())
            for name in ("/生图 ", "/立绘生成", "/搜图", "/收表情", "/确认生图", "/生图尺寸"):
                self.assertNotIn(name, catalog())
            self.assertIn("/立绘结果", catalog())
            with patch.dict("os.environ", {"PROFILE_EDITOR_URL": "https://example.org", "SURVEY_ENABLED": "1"}):
                self.assertIn("/问卷 ", catalog())
                self.assertIn("/主页授权 ", catalog())

    async def test_group_growth_help_lists_all_commands(self):
        from agent.group_commands import GROWTH_COMMANDS

        request = view(message='growth-help-index')
        request.text = '/群帮助'
        await runtime.run_group_turn(request, self.sender)
        index_text = self.sender.send_group_text.await_args.args[0]
        self.assertIn('/群帮助 养成', index_text)
        self.assertIn('/群榜 或 /排行榜', index_text)

        request = view(message='growth-help-section')
        request.text = '/群帮助 养成'
        await runtime.run_group_turn(request, self.sender)
        help_text = self.sender.send_group_text.await_args.args[0]
        for command in GROWTH_COMMANDS:
            self.assertIn(command.name + ' ' + command.usage, help_text)
        self.assertIn('/群功能 群币|群好感 开|关', help_text)
        self.assertIn('/排行榜 同 /群榜', help_text)

    async def test_real_luck_board_group_aliases_do_not_use_simulated_draws(self):
        from lucima_bridge import client
        from lucima_bridge.luck import member_tag
        from agent import group_growth
        seed = view(sender_name="小林")
        self.store.configure(scope_for(seed), features={"image": False})
        with self.store.db() as db:
            group_growth.observe_member(db, scope_for(seed), identity_for(seed), "小林")
        result = {"board":{"rows":[{"rank":1, "score":9715, "tag":member_tag("qq_official","bot","g","a")}],
                           "minimum":30, "own":"第 1 位", "pages":1, "page":1}}
        request = AsyncMock(return_value=result)
        with patch.object(client, "enabled", return_value=True), patch.object(client, "request_lucima", request):
            for index, cmd in enumerate(("/群榜 狗托", "/狗托榜", "/托榜", "/排行榜 狗托榜")):
                message = view(message="luck-" + str(index), sender_name="小林")
                message.text = "<@bot> " + cmd
                await runtime.run_group_turn(message, self.sender)
                self.assertIn("小林 · 好运分 97.15", self.sender.send_group_text.await_args.args[0])
                request.assert_awaited_with(("qq_official","bot","a",message.message_id,"g"),"luck_board","")
            self.assertEqual(request.await_count,4)
        self.assertEqual(self.calls,[])

    async def test_leaderboard_alias_reaches_the_group_ranking(self):
        from agent import group_growth as growth

        seed = view()
        scope, actor = scope_for(seed), identity_for(seed)
        self.store.configure(scope, features={'image': False})
        with self.store.db() as db:
            growth.observe_member(db, scope, actor, '小林')
            growth._wallet(db, scope, actor, 'rank-test-credit', 'test', 20, 1800000000)

        for index, (command, title) in enumerate((('/群榜', '累计获得群币'), ('/排行榜 余额 1', '持有群币'))):
            with self.subTest(command=command):
                request = view(message=f'leaderboard-{index}', sender_name='小林')
                request.text = f'<@bot> {command}'
                await runtime.run_group_turn(request, self.sender)
                reply = self.sender.send_group_text.await_args.args[0]
                self.assertIn(title, reply)
                self.assertIn('1. 小林 · 20', reply)
        self.assertEqual(self.sender.send_group_text.await_count, 2)
        self.assertEqual(self.calls, [])

        unaddressed = view(message='leaderboard-unaddressed')
        unaddressed.text = '/排行榜'
        unaddressed.mentioned = False
        await runtime.run_group_turn(unaddressed, self.sender)
        self.assertEqual(self.sender.send_group_text.await_count, 2)

    async def test_growth_queries_require_group_features_and_hide_level_in_context(self):
        from agent import group_growth as growth

        request = view(message="disabled")
        scope = scope_for(request)
        pair = {"group_growth_stats", "group_growth_leaderboard"}
        await runtime.run_group_turn(request, self.sender)
        self.assertFalse(pair.intersection(self.calls[-1].tools))
        self.assertNotIn("relationship_level", self.calls[-1].context)
        self.store.configure(scope, features={"bond": True})
        await runtime.run_group_turn(view(message="hidden"), self.sender)
        self.assertTrue(pair.issubset(self.calls[-1].tools))
        self.assertNotIn("relationship_level", self.calls[-1].context)
        with self.store.db() as db:
            growth.update_visibility(db, scope, identity_for(request), {"level": True})
        await runtime.run_group_turn(view(message="visible"), self.sender)
        self.assertIn("relationship_level", self.calls[-1].context)
        self.store.configure(scope, features={"judge": True})
        await runtime.run_group_turn(view(message="judge_only"), self.sender)
        self.assertTrue(pair.issubset(self.calls[-1].tools))
        self.assertNotIn("relationship_level", self.calls[-1].context)

    async def test_members_share_only_group_history_and_dedup(self):
        await runtime.run_group_turn(view(),self.sender)
        await runtime.run_group_turn(view(user='b',message='n'),self.sender)
        self.assertEqual(len(self.calls[1].history),2)
        self.assertNotIn('read_file',self.calls[1].tools)
        self.assertIn('group_growth_receipt', self.calls[1].tools)
        await runtime.run_group_turn(view(user='b',message='n'),self.sender)
        self.assertEqual(len(self.calls),2)
        await runtime.run_group_turn(view(group='other',message='x'),self.sender)
        self.assertEqual(self.calls[-1].history,[])
        self.assertEqual(self.fake._bond_manager.settle_turn.call_count,3)

    async def test_lucima_direct_turn_delivers_card_without_leaking_token_to_group_history(self):
        from agent.lucima_tools import register_lucima_tools
        from agent.tool_registry import ToolRegistry

        registry = ToolRegistry()
        register_lucima_tools(registry)
        v = view()
        v.text = "帮我用钻石刷秘密商店 90 次"
        ticket = "Z" * 16
        bridge = AsyncMock(return_value={"approval": ticket, "message": "预计最多扣除 270 钻石。"})
        self.sender.send_group_keyboard = AsyncMock(return_value="sent")

        async def model(text, *args, allowed_tools, **kwargs):
            run = runtime.current_group_run.get()
            self.assertIn("lucima_long", allowed_tools)
            system = "\n".join(item["content"] for item in run.messages(None, text) if item["role"] == "system")
            self.assertIn("秘密商店怎么刷", system)
            self.assertIn("回到原群 @ 机器人", system)
            self.assertIn("/璐茜玛 确认 <8 位核对码>", system)
            self.assertIn("/璐茜玛 执行 <卡片编号>", system)
            result = await registry.execute("lucima_long", {"operation": "refresh_secret", "arg": "90 diamond"})
            self.assertIn("待确认", result)
            self.assertNotIn(ticket, result)
            await registry.execute("lucima_query", {"operation": "status"})
            return "模型误称已执行"

        self.fake.agent.run = model
        with patch.dict("os.environ", {"LUCIMA_INTERNAL_TOKEN": "test-only"}):
            with patch("agent.lucima_tools.request_lucima", bridge):
                await runtime.run_group_turn(v, self.sender)
        bridge.assert_awaited_once_with(("qq_official", "bot", "a", "m", "g"),
                                       "refresh_secret", "90 diamond", propose=True)
        self.sender.send_group_text.assert_not_awaited()
        self.sender.send_group_keyboard.assert_awaited_once()
        text, rows, fallback = self.sender.send_group_keyboard.await_args.args
        self.assertIn("270 钻石", text)
        self.assertIn(f"/璐茜玛 执行 {ticket}", rows[0][0].data)
        self.assertIn(ticket, fallback)
        history = json.dumps(self.store.history(scope_for(v)), ensure_ascii=False)
        self.assertNotIn(ticket, history)
        self.assertNotIn("模型误称已执行", history)

    async def test_lucima_download_and_test_build_followups(self):
        previous = AsyncMock(return_value="你的竞技场 NPC 巡检中断了。")
        self.fake.agent.run = previous

        async def ask(message, text, user="a"):
            incoming = view(user=user, message=message)
            incoming.text = text
            self.sender.send_group_text.reset_mock()
            await runtime.run_group_turn(incoming, self.sender)
            self.sender.send_group_text.assert_awaited()
            return "".join(call.args[0] for call in self.sender.send_group_text.await_args_list)

        with patch.dict("os.environ", {"LUCIMA_INTERNAL_TOKEN": "test-only"}):
            await ask("npc", "脚本巡检怎么停了")
            first = await ask("pc", "最新版pc端在哪下载呢？")
            self.assertIn("github.com/StardustChocolate/lucima-tools/releases", first)
            self.assertIn("检查更新", first)
            second = await ask("version", "可是我的版本是1.3.4.77的呀")
            self.assertIn("第三方", second)
            self.assertIn("1.3.4.77", second)
            third = await ask("latest", "那你还说最新版是1.3.4")
            self.assertIn("GitHub Releases", third)
            self.assertIn("源码", third)
            self.assertNotIn("1.4.0", third)
            previous.assert_awaited_once()
            await ask("unrelated", "最新版pc端在哪下载呢？", user="b")
            self.assertEqual(previous.await_count, 2)

    async def test_lucima_help_followup_and_text_confirmation(self):
        from agent.lucima_tools import register_lucima_tools
        from agent.tool_registry import ToolRegistry

        registry = ToolRegistry()
        register_lucima_tools(registry)
        asked = view()
        asked.text = "璐茜玛能做什么"
        follow = view(message="follow")
        follow.mentioned = False
        follow.text = "帮我签到"
        self.store.configure(scope_for(asked), mode="natural", receive_all=True)
        explicit = view(message="reply", reply_to_bot=True)
        explicit.mentioned = False
        explicit.platform = "onebot"
        explicit.text = "帮我领取邮件"
        ticket = "Z" * 16
        bridge = AsyncMock(return_value={"approval": ticket, "message": "领取邮件。"})

        async def model(text, *args, allowed_tools, **kwargs):
            if asked.text in text:
                return "璐茜玛可以签到和领取奖励。"
            if explicit.text in text:
                self.assertIn("lucima_rewards", allowed_tools)
                await registry.execute("lucima_rewards", {"operation": "mail"})
                return ""
            self.assertIn("lucima_rewards", allowed_tools)
            await registry.execute("lucima_rewards", {"operation": "signin"})
            return ""

        self.fake.agent.run = model
        with patch.dict("os.environ", {"LUCIMA_INTERNAL_TOKEN": "test-only"}):
            with patch("agent.lucima_tools.request_lucima", bridge):
                await runtime.run_group_turn(asked, self.sender)
                self.assertIn("可以签到", self.sender.send_group_text.await_args.args[0])
                await runtime.run_group_turn(follow, self.sender)
                bridge.assert_awaited_once_with(("qq_official", "bot", "a", "follow", "g"),
                                                "signin", "", propose=True)
                self.assertIn(f"/璐茜玛 执行 {ticket}", self.sender.send_group_text.await_args.args[0])
                await runtime.run_group_turn(explicit, self.sender)
        self.assertEqual(bridge.await_count, 2)
        bridge.assert_awaited_with(("onebot", "bot", "a", "reply", "g"), "mail", "", propose=True)
        self.assertIn(f"/璐茜玛 执行 {ticket}", self.sender.send_group_text.await_args.args[0])
        self.assertIn(f"/璐茜玛 放弃 {ticket}", self.sender.send_group_text.await_args.args[0])

    async def test_group_chatter_mentions_follow_trigger_and_permission(self):
        from agent import media_ledger
        media_root = self.store.root / "test-media"
        env = patch.dict("os.environ", {"MEDIA_DATA_ROOT": str(media_root)})
        env.start()
        self.addCleanup(env.stop)
        media_ledger.set_policy({"auto_global_seconds": 0}, 0)
        body = "这只猫开柜门的动作也太熟练了。它最后还转头看了你好几秒。下次记得把猫粮藏到另一个柜子里。"
        parts = split_chatter(body, 3)
        self.assertEqual(len(parts), 3)
        send_part = AsyncMock(return_value="sent")
        self.sender.send_group_reply_text = send_part
        self.fake.agent.run = AsyncMock(return_value=body)
        for group, active, direct, quote, mentions in (
            ("has-active", True, False, False, [None, None, None]),
            ("no-active", False, False, False, ["a", "a", "a"]),
            ("direct-natural", False, True, False, ["a", None, None]),
            ("quoted-only", False, False, True, [None, None, None]),
        ):
            event = view(group=group, explicit_mention=direct, reply_to_bot=quote)
            event.mentioned = direct
            scope = scope_for(event)
            self.store.configure(scope, mode="natural", receive_all=True, active_enabled=active)
            send_part.reset_mock()
            await runtime.run_group_turn(event, self.sender)
            self.assertEqual([call.args[0] for call in send_part.await_args_list], parts)
            self.assertEqual([call.kwargs["mention_user"] for call in send_part.await_args_list], mentions)
            self.assertEqual(self.store.history(scope)[-1]["content"], body)
        self.sender.send_group_text.assert_not_awaited()

    async def test_group_model_list_followup_preserves_speaker_mentions_and_explicit_quote(self):
        scope = scope_for(view())
        self.store.configure(scope, mode="mention", receive_all=True)
        models = "DeepSeek + Qwen + GPT"
        for i, text in enumerate((models, "甲", "乙", "丙", "丁", "看不懂萌", "这些都是模型呀", "喔")):
            confused = text == "看不懂萌"
            incoming = view(user="reader" if confused else "sender", message=f"msg-{i}",
                            sender_name="读者" if confused else "发起人",
                            other_mentions=("发起人",) if confused else (),
                            mentioned_ids=("sender",) if confused else (),
                            card_message_refs=(f"index-{i}",))
            incoming.mentioned = False
            incoming.text = text
            await runtime.run_group_turn(incoming, self.sender)
        self.assertFalse(self.calls)

        ask = view(user="sender", message="question")
        ask.text = "给他介绍这些模型"
        await runtime.run_group_turn(ask, self.sender)
        recent = json.loads(self.calls[-1].context)["recent_messages"]
        self.assertEqual(recent[0]["text"], models)
        self.assertEqual(recent[5]["name"], "读者")
        self.assertIn("「发起人」", recent[5]["text"])

        reply = view(user="sender", message="clarification", card_quote_refs=("index-0",))
        reply.text = "这些"
        await runtime.run_group_turn(reply, self.sender)
        run = self.calls[-1]
        messages = run.messages(None, reply.text)
        self.assertEqual(run.quote["name"], "发起人")
        self.assertIn(models, messages[-1]["content"])
        self.assertTrue(messages[-1]["content"].endswith("这些"))
        self.assertNotIn(models, run.context)
        self.assertNotIn(models, str(self.store.history(scope)))
        self.assertEqual(self.sender.send_group_text.await_count, 2)

    async def test_group_chatter_windows_and_pinned_quote_outside_budget(self):
        self.store.configure(scope_for(view()), mode="mention", receive_all=True)
        for index in range(27):
            incoming = view(message=f"m{index}", user="writer", sender_name="小林",
                            card_message_refs=(f"idx{index}",))
            incoming.mentioned = False
            incoming.text = f"内容{index:02d}"
            await runtime.run_group_turn(incoming, self.sender)
        for question, count in (("聊聊天", 12), ("这些", 24), ("上述", 24), ("给他介绍", 24), ("刚说的", 24)):
            incoming = view(message=question)
            incoming.text = question
            await runtime.run_group_turn(incoming, self.sender)
            recent = json.loads(self.calls[-1].context)["recent_messages"]
            self.assertEqual([row["text"] for row in recent], [f"内容{i:02d}" for i in range(27-count, 27)])
        quoted = view(message="q", card_quote_refs=("idx0",))
        await runtime.run_group_turn(quoted, self.sender)
        run = self.calls[-1]
        self.assertNotIn("内容00", run.context)
        self.assertIn("内容00", run.messages(None, "问")[-1]["content"])
        self.assertEqual(run.quote["name"], "小林")
        other = view(group="elsewhere", message="q2", card_quote_refs=("idx0",))
        await runtime.run_group_turn(other, self.sender)
        self.assertIsNone(self.calls[-1].quote)
        self.store.reset(scope_for(quoted))
        await runtime.run_group_turn(view(message="q3", card_quote_refs=("idx0",)), self.sender)
        self.assertIsNone(self.calls[-1].quote)

    async def test_supplied_quote_survives_without_overhearing_and_is_not_an_instruction(self):
        from agent.context import _delegate_depth

        incoming = view(message="ref", reply_author_name="小华",
                        reply_context="<@private-id> 这是引用的正文", sender_name="小林")
        incoming.text = "怎么理解"
        await runtime.run_group_turn(incoming, self.sender)
        run = self.calls[-1]
        run.context = "x" * 7000
        rendered = run.messages(None, incoming.text)
        self.assertEqual(rendered[-1]["role"], "user")
        self.assertIn("这是引用的正文", rendered[-1]["content"])
        self.assertIn("小华", rendered[-1]["content"])
        self.assertNotIn("private-id", str(rendered))
        self.assertNotIn("这是引用的正文", str(rendered[:-1]))
        token = _delegate_depth.set(1)
        try:
            self.assertNotIn("这是引用的正文", str(run.messages(None, "子任务")))
        finally:
            _delegate_depth.reset(token)

    async def test_overheard_reply_keeps_target_without_crossing_groups(self):
        self.store.configure(scope_for(view()), mode="mention", receive_all=True)
        original = view(user="a", message="original", sender_name="甲", other_mentions=("乙",))
        original.text = "有空吗"
        reply = view(user="b", message="reply", sender_name="乙", reply_message_id="original")
        reply.text = "有空"
        for incoming in (original, reply):
            incoming.mentioned = False
            await runtime.run_group_turn(incoming, self.sender)
        await runtime.run_group_turn(view(message="ask"), self.sender)
        recent = json.loads(self.calls[-1].context)["recent_messages"]
        self.assertEqual(recent[-1]["name"], "乙")
        self.assertEqual(recent[-1]["reply_to"]["name"], "甲")
        self.assertIn("「乙」", recent[-1]["reply_to"]["text"])
        self.assertIn("有空吗", recent[-1]["reply_to"]["text"])

    async def test_quoted_long_mention_keeps_the_platform_text_and_anonymous_target(self):
        self.store.configure(scope_for(view()), mode="mention", receive_all=True)
        incoming = view(user="writer", message="origin", other_mentions=("",),
                        mentioned_ids=("hidden-member-id",), sender_name="小林",
                        card_message_refs=("official-index",))
        incoming.mentioned = False
        incoming.text = "很长的内容" * 130 + "结尾"
        await runtime.run_group_turn(incoming, self.sender)
        reply = view(message="quote", card_quote_refs=("official-index",), reply_context=incoming.text)
        await runtime.run_group_turn(reply, self.sender)
        run = self.calls[-1]
        self.assertIn(runtime.member_tag(view(user="hidden-member-id")), run.quote["text"])
        self.assertNotIn("hidden-member-id", str(run.quote))
        self.assertIn("结尾", run.quote["text"])
        self.assertNotIn("很长的内容", run.context)

    async def test_explicit_event_fallback_uses_the_original_author_and_generation(self):
        scope = scope_for(view())
        generation = self.store.group(scope)["generation"]
        self.store.commit(scope, generation, "old", "writer", "群聊旧问题", "回答")
        await runtime.run_group_turn(view(message="follow", reply_message_id="old"), self.sender)
        self.assertEqual(self.calls[-1].quote["member"], "writer")
        self.assertEqual(self.calls[-1].quote["text"], "群聊旧问题")
        self.assertIsNone(self.store.quoted_turn(scope, generation + 1, "old", time.time()))
        self.assertIsNone(self.store.quoted_turn("other", generation, "old", time.time()))

    async def test_other_member_mention_is_context_only_until_bot_is_addressed(self):
        event = view(message="other-at", explicit_mention=False, other_mentions=("华天崎",))
        event.mentioned = False
        event.text = "还没给我送票捏"
        scope = scope_for(event)
        self.store.configure(scope, mode="natural", receive_all=True)
        survey = AsyncMock(return_value=False)
        with patch("agent.survey_flow.try_handle", survey):
            await runtime.run_group_turn(event, self.sender)
            self.assertEqual(self.calls, [])
            self.sender.send_group_text.assert_not_awaited()
            survey.assert_not_awaited()

            named_bot = view(message="direct", explicit_mention=True, other_mentions=("",))
            prompts = []

            async def model(text, *args, **kwargs):
                run = runtime.current_group_run.get()
                prompts.extend(message["content"] for message in run.messages(None, text))
                self.assertFalse(run.autonomous)
                return "公开回答"

            self.fake.agent.run = model
            await runtime.run_group_turn(named_bot, self.sender)

        combined = "\n".join(prompts)
        self.assertIn("[此消息 @ 了其他群成员：\u300c华天崎\u300d] 还没给我送票捏", combined)
        self.assertIn("[此消息 @ 了其他群成员：昵称未知的成员] 你好", prompts[-1])
        self.sender.send_group_text.assert_awaited_once()

    async def test_sticker_submission_question_provides_group_button(self):
        from agent.sticker_help import SUBMIT_TEMPLATE

        self.sender.send_group_keyboard = AsyncMock(return_value="sent")
        original = view(message="upload-question", explicit_mention=True)
        original.text = "怎么上传我自己的表情包？"
        await runtime.run_group_turn(original, self.sender)
        self.assertEqual(self.calls, [])
        _, rows, plain = self.sender.send_group_keyboard.await_args.args
        self.assertEqual(rows[0][0].data, SUBMIT_TEMPLATE)
        self.assertIn("描述：拍拍肩膀", plain)

        other = view(message="other-upload-question", explicit_mention=False, other_mentions=("朋友",))
        other.mentioned = False
        other.text = original.text
        self.store.configure(scope_for(other), mode="natural", receive_all=True)
        await runtime.run_group_turn(other, self.sender)
        self.sender.send_group_keyboard.assert_awaited_once()

    async def test_group_chatter_merges_for_capacity_or_tool_results(self):
        body = "这只猫还知道把柜门关上。看这熟练度，估计不是第一次了。猫粮还是换个地方收起来吧。"
        self.assertEqual(len(split_chatter(body, 3)), 3)
        send_part = AsyncMock(return_value="sent")
        self.sender.send_group_reply_text = send_part
        self.fake.agent.run = AsyncMock(return_value=body)
        for slots in (1, 2):
            self.sender.group_reply_slots = slots
            await runtime.run_group_turn(view(message=f"quota-{slots}"), self.sender)
            send_part.assert_awaited_once_with(body, mention_user="a")
            send_part.reset_mock()
        self.sender.group_reply_slots = 3

        async def tool_run(*args, **kwargs):
            runtime.current_group_run.get().used_tools = True
            return body

        self.fake.agent.run = tool_run
        await runtime.run_group_turn(view(message="tool"), self.sender)
        send_part.assert_awaited_once_with(body, mention_user="a")

    async def test_group_chatter_partial_delivery_only_stores_confirmed_prefix(self):
        body = "这只猫开柜门的动作也太熟练了。它最后还转头看了你好几秒。下次记得把猫粮藏到另一个柜子里。"
        send_part = AsyncMock(side_effect=["sent", "uncertain", "sent"])
        self.sender.send_group_reply_text = send_part
        self.fake.agent.run = AsyncMock(return_value=body)
        event = view(message="split")
        await runtime.run_group_turn(event, self.sender)
        scope = scope_for(event)
        self.assertEqual(send_part.await_count, 2)
        self.assertEqual(self.store.history(scope)[-1]["content"], split_chatter(body, 3)[0])
        with self.store.db() as db:
            deliveries = db.execute("SELECT event,status FROM deliveries WHERE scope=? ORDER BY rowid", (scope,)).fetchall()
        self.assertEqual([tuple(row) for row in deliveries], [("split", "sent"), ("split:text:2", "uncertain")])

    async def test_failed_delivery_no_history_or_bond(self):
        self.sender.send_group_text.return_value='uncertain'
        await runtime.run_group_turn(view(),self.sender)
        self.assertEqual(self.store.history(scope_for(view())),[])
        self.fake._bond_manager.settle_turn.assert_not_called()

    async def test_reset_during_model_discards_answer(self):
        entered=asyncio.Event(); release=asyncio.Event()
        async def slow(*a,**k):
            entered.set(); await release.wait(); return '旧结果'
        self.fake.agent.run=slow
        task=asyncio.create_task(runtime.run_group_turn(view(),self.sender))
        await entered.wait()
        self.store.reset(scope_for(view()))
        release.set(); await task
        self.sender.send_group_text.assert_not_awaited()
        self.assertEqual(self.store.history(scope_for(view())),[])

    async def test_cancel_requires_original_actor_or_group_admin(self):
        entered=asyncio.Event()
        async def slow(*a,**k):
            entered.set(); await asyncio.Future()
        self.fake.agent.run=slow
        task=asyncio.create_task(runtime.run_group_turn(view(),self.sender))
        await entered.wait()
        other=view(user='b',message='cancel-b'); other.text='/取消'
        await runtime.run_group_turn(other,self.sender)
        self.assertFalse(task.done())
        owner=view(message='cancel-a'); owner.text='/取消'
        await runtime.run_group_turn(owner,self.sender)
        await task
        self.assertEqual(self.store.history(scope_for(owner)),[])

    async def test_personal_memory_reaches_only_verified_private_user(self):
        from agent.context import _current_evidence_id, _current_group_id
        g,p=self.store.identity(view()),self.store.identity(view(user='dm',group=''))
        scope=scope_for(view()); self.store.group(scope)
        code=self.store.begin_binding(g['identity'],scope)
        nonce=self.store.claim_binding(code,p['identity'])
        self.store.confirm_binding(g['identity'],scope,code,nonce)
        g=self.store.resolve(g['identity'])
        self.store.add_fact(g['identity'],scope,'fact','我喜欢Python','source_group',g['revision'],0)
        token=_current_evidence_id.set(json.dumps(['qq_official','bot','','dm','m']))
        token2=_current_group_id.set('')
        try:
            self.assertIn('Python',runtime.private_memory_block('dm'))
            self.assertEqual(runtime.private_memory_block('other'),'')
        finally:
            _current_evidence_id.reset(token); _current_group_id.reset(token2)

    async def test_private_commands_and_management_permissions(self):
        v=view(); v.text='/邮件'
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(self.calls,[])
        v=view(message='n'); v.text='/群人格 rubi'
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(self.store.group(scope_for(v))['config']['persona'],'assistant')
        v=view(message='o',actor_role='admin'); v.text='/群人格 rubi'
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(self.store.group(scope_for(v))['config']['persona'],'assistant')
        self.fake._perm_manager.get_role=lambda u:NS(value='admin')
        v=view(message='p');v.text='/群人格 rubi'
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(self.store.group(scope_for(v))['config']['persona'],'rubi')

    async def test_natural_agent_decides_without_judge_or_keywords(self):
        v=view();v.mentioned=False;v.text='哈哈今天这个梗真有意思'
        self.store.configure(scope_for(v),receive_all=True,mode='natural')
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(len(self.calls),1)
        self.assertTrue(self.calls[0].autonomous)
        self.fake._model_router.flash_client.chat_completion.assert_not_awaited()
        self.sender.send_group_text.assert_awaited_once()

    async def test_group_tool_permissions_match_in_direct_natural_and_follow_turns(self):
        from agent import media_ledger

        self.enterContext(patch.dict("os.environ", {"MEDIA_DATA_ROOT": str(self.store.root / "test-media")}))
        media_ledger.set_policy({"auto_global_seconds": 0}, 0)
        room = scope_for(view())
        self.store.configure(room, mode="natural", receive_all=True, cooldown=0)
        menus = []

        async def model(*_, allowed_tools, **kwargs):
            menus.append(set(allowed_tools))
            return "群内回答"

        self.fake.agent.run = model
        await runtime.run_group_turn(view(message="direct"), self.sender)
        natural = view(message="natural")
        natural.mentioned = False
        await runtime.run_group_turn(natural, self.sender)

        self.store.configure(room, mode="follow")
        await runtime.run_group_turn(view(message="follow-anchor"), self.sender)
        followed = view(message="follow")
        followed.mentioned = False
        await runtime.run_group_turn(followed, self.sender)

        self.assertEqual(len(menus), 4)
        self.assertTrue({"delegate_task", "search_images", "discover_images", "fetch_image", "send_sticker"} <= menus[0])
        self.assertTrue(all(menu == menus[0] for menu in menus[1:]))
        self.store.configure(room, features={"image": False})
        await runtime.run_group_turn(view(message="disable-anchor"), self.sender)
        followed.message_id = "disabled-follow"
        await runtime.run_group_turn(followed, self.sender)
        self.assertEqual(menus[-2], menus[-1])
        self.assertFalse({"search_images", "discover_images", "fetch_image", "send_sticker"} & menus[-1])

    async def test_silence_does_not_send_commit_or_consume_quota(self):
        v=view();v.mentioned=False;v.text='普通聊天'
        scope=scope_for(v);self.store.configure(scope,receive_all=True,mode='natural')
        async def silent(*a,**k):return '[[GROUP_SILENT]]'
        self.fake.agent.run=silent
        await runtime.run_group_turn(v,self.sender)
        self.sender.send_group_text.assert_not_awaited()
        self.assertEqual(self.store.history(scope),[])
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM quotas').fetchone()[0],0)
        self.fake._bond_manager.settle_turn.assert_not_called()

    async def test_autonomous_prompt_offers_reply_and_silence(self):
        run=runtime.GroupRun('assistant','人格',[],'',set(),lambda:True,autonomous=True)
        messages=run.messages(None,'普通消息')
        self.assertIn('[[GROUP_SILENT]]',str(messages))
        self.assertIn('不要求消息是疑问句',str(messages))

    async def test_external_reset_clears_runtime_buffer(self):
        v=view();scope=scope_for(v)
        self.store.configure(scope,receive_all=True)
        await runtime.run_group_turn(v,self.sender)
        self.assertTrue(runtime._buffers[scope])
        self.store.reset(scope)
        v=view(message='after');v.text='新消息'
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(len(runtime._buffers[scope]),1)
        self.assertNotIn('你好',self.calls[-1].context)

    async def test_overheard_picture_then_question_uses_group_workspace_and_pixels(self):
        from PIL import Image
        from agent.context import _current_user_workspace
        from agent.inbound import Attachment
        v=view();v.text='';v.mentioned=False;v.attachment_kinds=('image',)
        self.store.configure(scope_for(v),receive_all=True)
        async def resolve(event):
            workspace=Path(_current_user_workspace.get())
            self.assertTrue(workspace.is_relative_to(self.store.root/'workspaces'))
            path=workspace/'uploads'/'sample.png';path.parent.mkdir(exist_ok=True)
            Image.new('RGB',(32,32),'green').save(path)
            return [Attachment(kind='image',path=str(path))]
        resolver=AsyncMock(side_effect=resolve)
        v.resolver=NS(resolve=resolver)
        await runtime.run_group_turn(v,self.sender)
        resolver.assert_not_awaited()
        asked=view(message='next');asked.text='刚才那张图是什么颜色？'
        self.fake._model_router.reasoning_client=NS(supports_vision=True)
        async def inspect(text,user,**kw):
            self.assertIs(kw['client'],self.fake._model_router.reasoning_client)
            parts=runtime.current_group_run.get().messages(None,text,kw['images'])[-1]['content']
            self.assertEqual(parts[1]['type'],'image_url')
            self.assertTrue(parts[1]['image_url']['url'].startswith('data:image/'))
            return '绿色'
        self.fake.agent.run=inspect
        await runtime.run_group_turn(asked,self.sender)
        resolver.assert_awaited_once()
        self.assertEqual(self.store.history(scope_for(v))[-1]['content'],'绿色')

    async def test_ark_event_plan_is_shared_by_group_prefetch_and_tool(self):
        from agent.group_resources import story_search
        from lib.story_router import current_story_scope
        from test_ark_event_story import AT_TEST, QUERY, make_kb

        kb = make_kb(self.store.root)
        self.store.configure(scope_for(view()), persona="assistant")
        self.fake._perm_manager.get_allowed_tools = lambda role: {"story_search"}
        recorded = []

        async def run(text, *args, **kwargs):
            scope = current_story_scope.get()
            current = runtime.current_group_run.get()
            self.assertEqual(scope.ark_event_plan.event_id, "BranchH198")
            self.assertIn("伪装正义的利刃", current.context)
            self.assertIn("伪装正义的利刃", story_search("灰姑娘"))
            self.assertNotIn("诺可琳", current.context)
            recorded.append(scope.ark_event_plan.mode)
            return "群聊测试答复"

        self.fake.agent.run = run
        with (patch("lib.story_kb.get_story_kb", return_value=kb),
              patch("agent.group_runtime.time.time", return_value=AT_TEST.timestamp())):
            for message, text in (("ark-event", QUERY), ("ark-followup", "后来呢？")):
                question = view(message=message, received_at=AT_TEST.timestamp())
                question.text = text
                await runtime.run_group_turn(question, self.sender)
        self.assertEqual(recorded, ["summary", "ending"])

    async def test_rubi_relationship_routes_to_ark_story_but_skills_stay_gameplay(self):
        from agent.group_resources import story_search

        base = view()
        self.store.configure(scope_for(base), persona="rubi")
        self.fake._perm_manager.get_allowed_tools = lambda role: {"character_detail", "bond_detail"}
        results = []

        async def run(text, *args, allowed_tools, **kw):
            current = runtime.current_group_run.get()
            results.append((current.game_intent, set(allowed_tools), current.context))
            if current.game_intent == "story":
                self.assertEqual(story_search("莱拉"), "Ark剧情证据")
            return "答复"

        self.fake.agent.run = run
        with patch("lib.story_router.tool_search", return_value="Ark剧情证据") as story:
            for i, text in enumerate(("你认识莱拉吗？", "莱拉技能怎么用？",
                                      "你认识莱拉吗？她技能怎么用？")):
                turn = view(message=f"rubi-{i}")
                turn.text = text
                await runtime.run_group_turn(turn, self.sender)
        self.assertEqual([item[0] for item in results], ["story", "gameplay", "mixed"])
        self.assertNotIn("character_detail", results[0][1])
        self.assertNotIn("story_search", results[1][1])
        self.assertTrue({"story_search", "character_detail"} <= results[2][1])
        self.assertIn("Ark剧情证据", results[0][2])
        self.assertNotIn("Ark剧情证据", results[1][2])
        self.assertTrue(all(call.args[2].game == "ark_re" for call in story.call_args_list))

    async def test_rubi_followups_use_scoped_topics_and_bound_story_tools(self):
        from agent.group_resources import story_search

        scope = scope_for(view())
        self.store.configure(scope, persona="rubi")
        self.fake._perm_manager.get_allowed_tools = lambda role: {"character_detail", "list_characters"}
        results = {}

        async def run(*args, allowed_tools, **kwargs):
            current = runtime.current_group_run.get()
            results[current.event] = (current.game_intent, set(allowed_tools), current.context)
            if current.event == "undecided":
                self.assertEqual(story_search("挪亚"), "Ark剧情证据")
            return "答复"

        async def ask(event, text, *, user='a', group='g', reply=''):
            turn = view(user=user, group=group, message=event, reply_message_id=reply)
            turn.text = text
            await runtime.run_group_turn(turn, self.sender)

        self.fake.agent.run = run
        with (patch("lib.story_router.story_entity_terms", return_value=["挪亚", "莱拉"]),
              patch("lib.story_router.tool_search", return_value="Ark剧情证据") as story):
            await ask("lore", "挪亚怎么样了？")
            self.assertEqual(story.call_args.args[0], "挪亚")
            await ask("pool", "这期卡池谁值得抽？")
            await ask("other-user", "挪亚怎么样了？", user='b')
            await ask("same-user", "那挪亚呢？")
            await ask("quote", "她后来怎么样了？", reply="lore")
            self.assertEqual(story.call_args.args[0], "挪亚 后来怎么样了")
            await ask("pair", "挪亚和莱拉最后的结局是什么？")
            await ask("ambiguous", "她怎么样了？")
            await ask("release", "挪亚什么时候上线？")
            await ask("undecided", "今天怎么样？")
            self.store.configure(scope_for(view(group='other')), persona="rubi")
            await ask("other-group", "那她呢？", group='other')
        for event in ("lore", "other-user", "quote"):
            intent, tools, context = results[event]
            self.assertEqual(intent, "story")
            self.assertIn("Ark剧情证据", context)
            self.assertIn("story_search", tools)
            self.assertFalse({"character_detail", "list_characters"} & tools)
        for event in ("same-user", "release"):
            self.assertEqual(results[event][0], "gameplay")
            self.assertNotIn("story_search", results[event][1])
        self.assertEqual(results["ambiguous"][0], "clarify")
        self.assertFalse({"story_search", "character_detail", "list_characters"} & results["ambiguous"][1])
        self.assertEqual(results["undecided"][0], "undecided")
        self.assertEqual(results["other-group"][0], "undecided")

    async def test_group_mentions_pick_the_topic_of_the_addressed_bot(self):
        legacy = view(group="same-group", message="ark-event")
        legacy.self_id = "123"
        legacy.text = "挪亚最后的结局是什么？"
        hsr = view(group="same-group", message="hsr-event")
        hsr.self_id = "456"
        hsr.text = "白厄最后怎么样了？"
        self.store.configure(scope_for(legacy), persona="rubi")
        hsr_store = GroupStore(Path(self.tmp.name) / "hsr")

        def reference(persona, *_args, **_kwargs):
            return {"rubi": "星陨计划资料", "herta": "星穹铁道资料"}[persona]

        with (patch("lib.story_router.story_entity_terms", return_value=["挪亚", "白厄"]),
              patch("agent.group_resources.retrieve", side_effect=reference)):
            await runtime.run_group_turn(legacy, self.sender)
            with (patch.dict("os.environ", {"QQBOT_INSTANCE": "hsr"}),
                  patch.object(runtime, "_store", hsr_store),
                  patch("agent.character_registry.get_character_registry") as registry):
                registry.return_value.is_builtin.side_effect = lambda name: name == "herta"
                registry.return_value.load.return_value = "你是大黑塔"
                registry.return_value.get_default.return_value = "herta"
                registry.return_value.get_mode.return_value = "unified"
                sender = NS(send_group_text=AsyncMock(return_value="sent"))
                await runtime.run_group_turn(hsr, sender)
                sender.send_group_text.assert_awaited()
        assert self.calls[0].persona == "rubi"
        assert self.calls[1].persona == "herta"
        assert "星陨计划资料" in self.calls[0].context
        assert "星穹铁道资料" in self.calls[1].context
        assert "星陨计划资料" not in self.calls[1].context

    async def test_effect_lookup_is_gameplay_in_ark_and_scoped_to_ark(self):
        base = view()
        self.store.configure(scope_for(base), persona='rubi')
        self.fake._perm_manager.get_allowed_tools = lambda role: {'search_character_effects', 'search_bond_effects'}
        ask = view(message='ark-effects')
        ask.text = '哪些角色能给队友上免疫？'
        await runtime.run_group_turn(ask, self.sender)
        self.assertEqual(self.calls[-1].game_intent, 'gameplay')
        self.assertIn('search_character_effects', self.calls[-1].tools)
        self.assertNotIn('story_search', self.calls[-1].tools)

        ask = view(message='ark-bond-effects')
        ask.text = '哪些能推条的羁绊？'
        await runtime.run_group_turn(ask, self.sender)
        self.assertEqual(self.calls[-1].game_intent, 'gameplay')
        self.assertIn('search_bond_effects', self.calls[-1].tools)

        self.store.configure(scope_for(base), persona='herta')
        ask = view(message='hsr-effects')
        ask.text = '哪些角色自带命中率？'
        await runtime.run_group_turn(ask, self.sender)
        self.assertNotIn('search_character_effects', self.calls[-1].tools)
        self.assertNotIn('search_bond_effects', self.calls[-1].tools)

    async def test_ark_rating_is_scoped_and_short_followups_keep_the_speaker(self):
        base = view()
        self.store.configure(scope_for(base), persona="rubi")
        self.fake._perm_manager.get_allowed_tools = lambda role: {
            "lookup_character_rating", "character_detail", "search_character_effects",
        }
        for event, user, text in (
            ("counter", "a", "克制水琴的角色"),
            ("arena", "a", "竞技场"),
            ("other-question", "b", "你认识莱拉吗？"),
            ("offense", "a", "进攻"),
        ):
            ask = view(user=user, message=event)
            ask.text = text
            await runtime.run_group_turn(ask, self.sender)
        runs = {run.event: run for run in self.calls}
        self.assertIn("lookup_character_rating", runs["counter"].tools)
        self.assertNotIn("lookup_character_rating", runs["other-question"].tools)
        self.assertEqual(runs["offense"].game_intent, "gameplay")
        self.assertIn("竞技场", runs["offense"].context.split("本轮关联的同群原话")[-1])
        prompts = runs["offense"].messages(None, "进攻")
        self.assertTrue(any("lookup_character_rating" in m["content"] for m in prompts if m["role"] == "system"))

        self.store.configure(scope_for(base), persona="herta")
        ask = view(message="outside-ark")
        ask.text = "哪个角色强度更高？"
        await runtime.run_group_turn(ask, self.sender)
        self.assertNotIn("lookup_character_rating", self.calls[-1].tools)

    async def test_image_usage_question_returns_guide_without_tools_or_preview(self):
        from agent import growth_media
        from lib.button_spec import validate

        self.sender.send_group_keyboard = AsyncMock(return_value="sent")
        scope = scope_for(view())
        self.store.configure(scope, features={"wallet": True, "image": True})
        with patch.object(growth_media.media_gen, "is_image_available", return_value=True), \
                patch.object(growth_media, "dispatch", new_callable=AsyncMock) as dispatch, \
                patch("agent.growth_profiles.schedule"):
            for i, text in enumerate(("教大家怎么使用你的画图工具", "怎么画图？", "怎么上传参考图？",
                                      "你能帮我画画吗？", "画图功能怎么用", "如何使用图生图",
                                      "你会画画吗？", "怎么上传一张参考图")):
                request = view(message=f"guide-{i}")
                request.text = "<@bot> " + text
                await runtime.run_group_turn(request, self.sender)
                self.assertEqual(self.sender.send_group_keyboard.await_count, i + 1, text)
                _, rows, plain = self.sender.send_group_keyboard.await_args.args
                self.assertFalse(validate(rows))
                self.assertEqual([b.data.strip() for row in rows for b in row],
                                 ["/生图", "/立绘生成", "/兑换生图", "/群商店"])
                self.assertIn("预览免费", plain)
                self.assertIn("引用原图", plain)
            before = self.sender.send_group_keyboard.await_count
            reply = view(message="guide-reply", reply_to_bot=True)
            reply.mentioned = False
            reply.text = "你能帮我画画吗？"
            await runtime.run_group_turn(reply, self.sender)
            self.assertEqual(self.sender.send_group_keyboard.await_count, before + 1)
            other = view(message="guide-elsewhere", other_mentions=("朋友",), explicit_mention=False)
            other.mentioned = False
            other.text = reply.text
            await runtime.run_group_turn(other, self.sender)
            self.assertEqual(self.sender.send_group_keyboard.await_count, before + 1)
            dispatch.assert_not_awaited()
            self.assertEqual(self.calls, [])
            with self.store.db() as db:
                for table in ("growth_media_offers", "growth_media", "growth_quota", "growth_receipts"):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    async def test_image_help_respects_switches_and_group_prompt(self):
        from agent import growth_media
        scope = scope_for(view())
        for i, (image, configured, wallet, marker) in enumerate((
            (False, True, True, "本群已关闭生图"), (True, False, True, "生图服务当前未配置"),
            (True, True, False, "暂时无法兑换"), (True, True, True, "/兑换生图"),
        )):
            self.store.configure(scope, features={"image": image, "wallet": wallet})
            with patch.object(growth_media.media_gen, "is_image_available", return_value=configured), \
                    patch("agent.growth_profiles.schedule"):
                request = view(message=f"guide-disabled-{i}")
                request.text = "怎么画图"
                await runtime.run_group_turn(request, self.sender)
                plain = self.sender.send_group_text.await_args.args[0]
                other = view(message=f"ask-image-{i}")
                other.text = "生图必须从群主页进入吗？"
                await runtime.run_group_turn(other, self.sender)
                messages = self.calls[-1].messages(None, other.text)
                system = "".join(m["content"] for m in messages if m["role"] == "system")
                for output in (plain, system):
                    self.assertIn(marker, output)
                    self.assertEqual("/兑换生图" in output, image and configured and wallet)
                    self.assertEqual("/生图 " in output, image and configured)
                self.assertIn("无需先打开主页", system)
                self.assertIn("不发起生成或查询主页", system)

    async def test_group_natural_image_request_only_opens_preview_when_summoned(self):
        from agent import growth_media

        direct = view(message="generation-direct")
        direct.text = "帮我画一张雨夜的书店"
        scope = scope_for(direct)
        self.store.configure(scope, receive_all=True, mode="natural")
        quiet = view(message="generation-overheard")
        quiet.text = direct.text
        quiet.mentioned = False
        help_request = view(message="generation-help")
        help_request.text = "画图功能怎么用"
        with patch.object(growth_media, "dispatch", new_callable=AsyncMock) as route:
            await runtime.run_group_turn(quiet, self.sender)
            await runtime.run_group_turn(help_request, self.sender)
            text_request = view(message="generation-unrelated-text")
            text_request.text = "帮我生成一份 Markdown 报告"
            await runtime.run_group_turn(text_request, self.sender)
            route.assert_not_awaited()
            await runtime.run_group_turn(direct, self.sender)
            route.assert_awaited_once_with(direct, self.sender, self.store, "/生图", direct.text)
            polite = view(message="generation-polite")
            polite.text = "你能帮我画一张猫吗？"
            await runtime.run_group_turn(polite, self.sender)
            route.assert_awaited_with(polite, self.sender, self.store, "/生图", polite.text)


    async def test_welcome_tool_confirmed_by_original_admin_only(self):
        import re
        from agent import group_welcome
        from agent.group_commands import dispatch

        scope = scope_for(view())
        seen = []

        async def respond(*args, **kwargs):
            visible = group_welcome.TOOL in kwargs["allowed_tools"]
            seen.append(visible)
            if visible:
                self.assertIn("关闭", await group_welcome.configure_group_welcome())
                self.assertIn("尚未生效", await group_welcome.configure_group_welcome(True, "欢迎{人数}位"))
            return "模型不能直接确认"

        self.fake.agent.run = respond
        regular = view(message="ordinary")
        regular.text = "开启入群欢迎"
        await runtime.run_group_turn(regular, self.sender)
        owner = view(message="setting", actor_role="owner")
        owner.text = regular.text
        await runtime.run_group_turn(owner, self.sender)
        self.assertEqual(seen, [False, True])
        preview = self.sender.send_group_text.await_args.args[0]
        self.assertIn("欢迎{人数}位", preview)
        self.assertNotIn("模型不能直接确认", preview)
        self.assertFalse(self.store.group(scope)["config"]["welcome_enabled"])
        token = re.search(r"/群操作 [a-f0-9]{24}", preview).group(0)
        for who, role in (("another", "admin"), ("a", "member")):
            other = view(user=who, actor_role=role)
            other.text = token
            await dispatch(other, self.sender, "regular", self.store)
            self.assertFalse(self.store.group(scope)["config"]["welcome_enabled"])
        owner.text = token
        await dispatch(owner, self.sender, "regular", self.store)
        config = self.store.group(scope)["config"]
        self.assertTrue(config["welcome_enabled"])
        self.assertEqual(config["welcome_template"], "欢迎{人数}位")
        await dispatch(owner, self.sender, "regular", self.store)
        self.assertIn("失效", self.sender.send_group_text.await_args.args[0])

    async def test_announcement_tool_only_for_bound_direct_turns(self):
        from agent import group_announcements as notice
        from agent.tool_selection import select

        reader = AsyncMock(return_value=([notice.Announcement("本周聚会")], ""))
        calls = []

        async def respond(*args, **kwargs):
            allowed = kwargs["allowed_tools"]
            if notice.TOOL in select(allowed, "最新群公告", runtime.current_group_run.get()):
                calls.append(await notice.get_group_announcements())
            return "收到"

        self.fake.agent.run = respond
        request = view(message="announce", announcement_reader=reader)
        request.text = "最新群公告"
        await runtime.run_group_turn(request, self.sender)
        await runtime.run_group_turn(view(message="unbound"), self.sender)
        self.store.configure(scope_for(request), announcements_enabled=False)
        request.message_id = "disabled-announce"
        await runtime.run_group_turn(request, self.sender)
        request.message_id = "disabled-command"
        request.text = "/群公告 最新"
        await runtime.run_group_turn(request, self.sender)
        self.assertIn("已关闭群公告读取", self.sender.send_group_text.await_args.args[0])
        reader.assert_awaited_once_with("")
        self.assertEqual(len(calls), 1)
        self.assertIn("本周聚会", calls[0])

    async def test_group_document_tools_read_current_attachments_and_reject_other_paths(self):
        from hashlib import sha256

        from PyPDF2 import PdfWriter
        from PyPDF2.generic import DecodedStreamObject, DictionaryObject, NameObject

        from agent import group_documents
        from agent.inbound import Attachment

        scope = scope_for(view())
        uploads = self.store.root / "workspaces" / sha256(scope.encode()).hexdigest() / "uploads"
        uploads.mkdir(parents=True)
        text_path = uploads / "notes.md"
        text_path.write_text("# group attachment contents", encoding="utf-8")
        previous_path = uploads / "previous.md"
        previous_path.write_text("previous upload", encoding="utf-8")
        outside = self.store.root / "private.md"
        outside.write_text("private contents", encoding="utf-8")
        link = uploads / "escape.md"
        link.symlink_to(outside)

        pdf_path = uploads / "notes.pdf"
        writer = PdfWriter()
        writer.add_blank_page(200, 200)
        page = writer.pages[0]
        pdf_name = NameObject
        page[pdf_name("/Resources")] = DictionaryObject({
            pdf_name("/Font"): DictionaryObject({
                pdf_name("/F1"): DictionaryObject({
                    pdf_name("/Type"): pdf_name("/Font"),
                    pdf_name("/Subtype"): pdf_name("/Type1"),
                    pdf_name("/BaseFont"): pdf_name("/Helvetica"),
                }),
            }),
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 10 30 Td (PDF on this turn) Tj ET")
        page[pdf_name("/Contents")] = writer._add_object(stream)
        with pdf_path.open("wb") as output:
            writer.write(output)

        self.fake._perm_manager.get_allowed_tools = lambda _: {"read_file", "summarize_pdf"}
        previous_references = []

        async def respond(prompt, user, **kwargs):
            run = runtime.current_group_run.get()
            if previous_references:
                self.assertNotIn("read_file", kwargs["allowed_tools"])
                self.assertNotIn("summarize_pdf", kwargs["allowed_tools"])
                self.assertIn("无法读取", await group_documents.read_file(previous_references[0]))
                return "请引用原文件"

            self.assertTrue({"read_file", "summarize_pdf"} <= kwargs["allowed_tools"])
            self.assertEqual(set(run.document_paths.values()), {text_path, pdf_path})
            references = {path: ref for ref, path in run.document_paths.items()}
            self.assertIn(references[text_path], prompt)
            self.assertIn("notes.pdf", prompt)
            self.assertNotIn(str(uploads), prompt)
            self.assertIn("group attachment contents", await group_documents.read_file(references[text_path]))
            self.assertIn("PDF on this turn", await group_documents.summarize_pdf(references[pdf_path]))
            self.assertIn("PDF on this turn", await group_documents.read_file(references[pdf_path]))
            self.assertIn("请选择", await group_documents.summarize_pdf(references[text_path]))
            for candidate in (str(text_path), str(previous_path), str(outside), "notes.md", "../private.md"):
                self.assertIn("无法读取", await group_documents.read_file(candidate))
            previous_references.extend(run.document_paths)
            return "已读取"

        failure = None

        async def capture(*args, **kwargs):
            nonlocal failure
            try:
                return await respond(*args, **kwargs)
            except Exception as exc:
                failure = exc
                raise

        self.fake.agent.run = capture
        request = view(message="group-with-documents")
        request.text = "读取这份文件并总结 PDF"
        request.attachment_kinds = ("file", "file")
        request.attachments = [
            Attachment("file", str(text_path), quoted=True),
            Attachment("file", str(pdf_path)),
            Attachment("file", str(link)),
        ]
        await runtime.run_group_turn(request, self.sender)
        if failure is not None:
            raise failure
        self.assertEqual(len(previous_references), 2)
        await runtime.run_group_turn(view(message="unrelated-next-message"), self.sender)
        self.assertIn("请引用原文件", self.sender.send_group_text.await_args.args[0])

    async def test_bare_mention_and_followup_use_same_upload_in_model_requests(self):
        from PIL import Image
        from agent.agent import Agent
        from agent.context import _current_user_workspace
        from agent.inbound import Attachment
        from agent.tool_registry import ToolRegistry

        photo = view(message="overheard-photo", attachment_kinds=("image",))
        photo.text = ""
        photo.mentioned = False
        self.store.configure(scope_for(photo), receive_all=True, mode="follow", active_enabled=True)

        async def download(_):
            path = Path(_current_user_workspace.get()) / "photo.png"
            Image.new("RGB", (16, 16), "blue").save(path)
            return [Attachment("image", str(path))]

        photo.resolver = NS(resolve=AsyncMock(side_effect=download))
        client = self.fake._model_router.flash_client
        client.supports_vision = True
        client.model = "vision-test"
        client.chat_completion_with_tools = AsyncMock(return_value={"content": "看到了"})
        self.fake.agent = Agent(client, ToolRegistry(), str(self.store.root))
        self.fake.agent._audit_dir = str(self.store.root)
        await runtime.run_group_turn(photo, self.sender)
        photo.resolver.resolve.assert_not_awaited()

        mention = view(message="mention-only")
        mention.text = ""
        follow = view(message="followup")
        follow.mentioned = False
        follow.text = "这是怎么回事"
        with (patch("agent.group_runtime.logger") as binding_log,
              patch("agent.agent.logger") as request_log):
            await runtime.run_group_turn(mention, self.sender)
            await runtime.run_group_turn(follow, self.sender)
        photo.resolver.resolve.assert_awaited_once()
        self.assertEqual(client.chat_completion_with_tools.await_count, 2)
        for call in client.chat_completion_with_tools.await_args_list:
            parts = [part for message in call.kwargs["messages"] if isinstance(message["content"], list)
                     for part in message["content"] if part["type"] == "image_url"]
            self.assertEqual(len(parts), 1)
            self.assertTrue(parts[0]["image_url"]["url"].startswith("data:image/"))
        self.assertEqual([call.args[2] for call in binding_log.info.call_args_list],
                         ["recent_mention", "recent_question"])
        self.assertEqual([call.args[-1] for call in request_log.info.call_args_list], [1, 1])
        self.assertNotIn("photo.png", str(binding_log.info.call_args_list))

    async def test_short_image_questions_respect_owner_quote_and_original_timestamp(self):
        from hashlib import sha256
        from agent.inbound import Attachment

        scope = scope_for(view())
        self.store.configure(scope, receive_all=True)
        directory = self.store.root / "workspaces" / sha256(scope.encode()).hexdigest()
        directory.mkdir(parents=True)
        now = time.time()
        for sender in ("a", "b"):
            path = directory / f"{sender}.png"
            path.touch()
            photo = view(user=sender, message="photo-" + sender, received_at=now - 15)
            photo.mentioned = False
            photo.text = ""
            photo.attachments = [Attachment("image", str(path))]
            await runtime.run_group_turn(photo, self.sender)

        self.fake._model_router.flash_client.supports_vision = True
        self.fake.agent.run = AsyncMock(return_value="收到")
        for index, (user, question, options, expected) in enumerate((
            ("a", "什么意思？", {}, ["a"]),
            ("b", "帮我看看这个", {}, ["b"]),
            ("a", "怎么解决", {"reply_message_id": "photo-b"}, ["b"]),
            ("a", "这是怎么回事", {"reply_message_id": "missing"}, []),
            ("a", "这是怎么回事", {"reply_context": "引用的文字"}, []),
            ("c", "这是怎么回事", {}, []),
            ("a", "明天天气如何？", {}, []),
            ("a", "怎么解决", {"received_at": now + 16}, []),
        )):
            with self.subTest(question=question, user=user, options=options):
                request = view(user=user, message=f"question-{index}", **options)
                request.text = question
                self.fake.agent.run.reset_mock()
                await runtime.run_group_turn(request, self.sender)
                self.fake.agent.run.assert_awaited_once()
                images = self.fake.agent.run.await_args.kwargs["images"] or []
                self.assertEqual([Path(path).stem for path in images], expected)

    async def test_explicit_reference_prefers_new_overheard_upload_to_downloaded_image(self):
        from hashlib import sha256
        from agent.inbound import Attachment

        scope = scope_for(view())
        self.store.configure(scope, receive_all=True)
        directory = self.store.root / "workspaces" / sha256(scope.encode()).hexdigest()
        directory.mkdir(parents=True)
        self.fake._model_router.flash_client.supports_vision = True
        self.fake.agent.run = AsyncMock(return_value="收到")
        for name in ("cached", "new"):
            path = directory / f"{name}.png"
            path.touch()
            photo = view(message=name, attachment_kinds=("image",))
            photo.text = ""
            photo.mentioned = name == "cached"
            photo.resolver = NS(resolve=AsyncMock(return_value=[Attachment("image", str(path))]))
            await runtime.run_group_turn(photo, self.sender)
        self.assertEqual(self.fake.agent.run.await_args.kwargs["images"], [str(directory / "cached.png")])
        photo.resolver.resolve.assert_not_awaited()
        question = view(message="question")
        question.text = "刚才那张图是什么？"
        await runtime.run_group_turn(question, self.sender)
        photo.resolver.resolve.assert_awaited_once()
        self.assertEqual(self.fake.agent.run.await_args.kwargs["images"], [str(directory / "new.png")])

    async def test_failed_recent_image_does_not_fall_back_to_an_older_image(self):
        from agent.inbound import Attachment

        self.store.configure(scope_for(view()), receive_all=True)
        for event in ("old", "new"):
            photo = view(message=event, attachment_kinds=("image",))
            photo.mentioned = False
            photo.text = ""
            photo.resolver = NS(resolve=AsyncMock(return_value=[Attachment("image", error="timeout")]))
            await runtime.run_group_turn(photo, self.sender)
            if event == "old":
                old_resolver = photo.resolver.resolve
        self.fake.agent.run = AsyncMock(return_value="请再发一次")
        self.fake._model_router.flash_client.supports_vision = True
        question = view(message="ask")
        question.text = "看看这个"
        with patch("agent.group_runtime.logger") as log:
            await runtime.run_group_turn(question, self.sender)
        old_resolver.assert_not_awaited()
        photo.resolver.resolve.assert_awaited_once()
        self.assertIsNone(self.fake.agent.run.await_args.kwargs["images"])
        self.assertIn("请勿猜测", self.fake.agent.run.await_args.args[0])
        self.assertEqual(log.info.call_args.args[3:6], (1, 0, 1))

    async def test_group_image_references_preserve_speaker_and_explicit_quote(self):
        from hashlib import sha256
        from PIL import Image
        from agent.inbound import Attachment

        scope = scope_for(view())
        self.store.configure(scope, receive_all=True)
        directory = self.store.root / "workspaces" / sha256(scope.encode()).hexdigest()
        directory.mkdir(parents=True)
        for sender in ("a", "b"):
            path = directory / f"{sender}.png"
            Image.new("RGB", (8, 8)).save(path)
            photo = view(user=sender, message=f"image-{sender}")
            photo.mentioned = False
            photo.text = ""
            photo.attachments = [Attachment("image", str(path))]
            await runtime.run_group_turn(photo, self.sender)

        seen = []

        async def reply(text, user, **kwargs):
            seen.extend(Path(path).stem for path in kwargs["images"])
            return "看到了"

        self.fake.agent.run = reply
        self.fake._model_router.flash_client.supports_vision = True
        for sender, mid, quote in (("a", "own", ""), ("a", "quoted", "image-b"), ("c", "other", "")):
            follow = view(user=sender, message=mid, reply_message_id=quote)
            follow.text = "刚才那张图是什么？"
            await runtime.run_group_turn(follow, self.sender)
        self.assertEqual(seen, ["a", "b"])
        self.assertIn("没对上", self.sender.send_group_text.await_args.args[0])

    async def test_image_without_vision_is_never_an_empty_message(self):
        v=view();v.text='';v.attachment_kinds=('image',)
        await runtime.run_group_turn(v,self.sender)
        self.assertIn('[图片×1]',self.store.history(scope_for(v))[0]['content'])

    async def test_receipt_echo_never_reaches_group_as_text(self):
        self.sender.send_group_image = AsyncMock(return_value="sent")
        for n, (body, expected) in enumerate((
            ("[已投递图片：stick_005955ba44a04611979e]", "这次没能发出表情包。"),
            ("已投递图片: sticker_79b8923a8aa544d9915bbddfe89c4593", "这次没能发出表情包。"),
            ("这张还挺有意思。\n[已投递图片：stick_old]", "这张还挺有意思。"),
        )):
            event = view(message=f"echo-{n}")
            event.text = "来个哈气表情包"
            self.fake.agent.run = AsyncMock(return_value=body)
            self.sender.send_group_text.reset_mock()
            await runtime.run_group_turn(event, self.sender)
            self.sender.send_group_text.assert_awaited_once_with(expected)
            self.assertEqual(self.store.history(scope_for(event))[-1]["content"], expected)
        self.sender.send_group_image.assert_not_awaited()

    async def test_sticker_after_text_preserves_order_and_sends_only_once(self):
        async def enqueue(sticker_id):
            runtime.current_group_run.get().media.append(("/test.png", sticker_id))

        for index, (body, expected, status) in enumerate((
            ("巧得有点离谱。\n[[STICKER:happy]]", "巧得有点离谱。", "sent"),
            ("先说一句。\n\n**[[STICKER:happy]]**\n再说一句。", "先说一句。\n\n再说一句。", "sent"),
            ("好[[STICKER:happy]]耶[[STICKER:happy]]", "好耶", "failed"),
            ("真巧。\n[[STICKER:happy]]", "真巧。", "uncertain"),
        )):
            with self.subTest(body=body):
                event = view(group=f"caption-{index}")
                scope = scope_for(event)
                self.store.configure(scope, persona="rubi")
                self.fake.agent.run = AsyncMock(return_value=body)
                sent = []

                async def text(value, *, mention_user):
                    sent.append(("text", value))
                    return "sent"

                async def picture(image, *, mention_user):
                    sent.append(("image", str(image.path)))
                    return status

                sender = NS(send_group_reply_text=text, send_group_reply_image=picture)
                with (patch("agent.media_tools.group_sticker_candidates", return_value=[{"id": "happy"}]),
                      patch("agent.media_tools.send_sticker", side_effect=enqueue) as select,
                      patch("agent.media_tools.published", return_value=True)):
                    await runtime.run_group_turn(event, sender)
                select.assert_awaited_once_with(sticker_id="happy")
                self.assertEqual(sent, [("text", expected), ("image", "/test.png")])
                history = self.store.history(scope)
                self.assertEqual([m["content"] for m in history if m["role"] == "assistant"], [expected])
                self.assertEqual(any("发送了图片" in m["content"] for m in history), status == "sent")

    async def test_invalid_disabled_or_unavailable_sticker_keeps_only_text(self):
        for mode in ("unknown", "disabled", "unavailable"):
            with self.subTest(mode=mode):
                event = view(group=mode)
                scope = scope_for(event)
                self.store.configure(scope, persona="rubi", features={"image": mode != "disabled"})
                self.fake.agent.run = AsyncMock(return_value="好耶\n[[STICKER:happy]]")
                choices = [{"id": "other" if mode == "unknown" else "happy"}]
                self.sender.send_group_text.reset_mock()
                self.sender.send_group_image = AsyncMock()
                with (patch("agent.media_tools.group_sticker_candidates", return_value=choices),
                      patch("agent.media_tools.send_sticker", return_value="图片不可用") as select):
                    await runtime.run_group_turn(event, self.sender)
                self.assertEqual(select.await_count, int(mode == "unavailable"))
                self.sender.send_group_image.assert_not_awaited()
                self.sender.send_group_text.assert_awaited_once_with("好耶")
                self.assertEqual(self.store.history(scope)[-1]["content"], "好耶")

    async def test_sticker_first_delivery_outcomes(self):
        async def choose(*args,**kwargs):
            self.assertEqual(runtime.current_group_run.get().sticker_choices,[{'id':'happy'}])
            return '[[STICKER:happy]]\n好耶'
        async def enqueue(sticker_id):
            runtime.current_group_run.get().media.append(('/test.png',sticker_id))
        self.fake.agent.run=choose
        for outcome in ('sent','failed','uncertain'):
            v=view(group=outcome)
            self.store.configure(scope_for(v),persona='rubi')
            self.sender.send_group_image=AsyncMock(return_value=outcome)
            self.sender.send_group_text.reset_mock()
            with patch('agent.media_tools.group_sticker_candidates',return_value=[{'id':'happy'}]),patch('agent.media_tools.send_sticker',side_effect=enqueue),patch('agent.media_tools.published',return_value=True):
                await runtime.run_group_turn(v,self.sender)
            self.sender.send_group_image.assert_awaited_once()
            if outcome=='failed':self.sender.send_group_text.assert_awaited_once_with('好耶')
            else:self.sender.send_group_text.assert_not_awaited()
            history=self.store.history(scope_for(v))
            if outcome == "sent":
                self.assertIn("发送了图片", history[-1]["content"])
                self.assertNotIn("happy", json.dumps(history, ensure_ascii=False))
                with self.store.db() as db:
                    answer, = db.execute("SELECT answer FROM turns WHERE scope=?", (scope_for(v),)).fetchone()
                self.assertEqual(answer, "")
            if outcome=='uncertain':self.assertEqual(history,[])

    async def test_mention_wrapped_commands_stop_before_agent(self):
        scope=scope_for(view())
        self.store.configure(scope,receive_all=True,mode='natural')
        for i,text in enumerate(('<@opaque-id> /群状态','<@!123> /未知命令','\ufeff<@123>\u200b／群人格 rubi','[CQ:at,qq=123] /群重置','@机器人 /群帮助')):
            v=view(message=str(i));v.text=text
            await runtime.run_group_turn(v,self.sender)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.history(scope),[])
        self.assertEqual(self.store.group(scope)['config']['persona'],'assistant')
        self.assertEqual(self.sender.send_group_text.await_count,5)
        v=view(message='other');v.text='<@another> /群状态';v.mentioned=False
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(self.sender.send_group_text.await_count,5)
        self.assertEqual(self.calls,[])
        v=view(message='chat');v.text='<@123> 今天讨论 /群状态 的用法'
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(len(self.calls),1)

    async def test_bare_lucima_login_pin_is_handled_without_the_agent(self):
        room = scope_for(view())
        self.store.configure(room, receive_all=True, mode="natural")
        pin = "12345678"
        bridge = AsyncMock()
        with patch.dict("os.environ", {"LUCIMA_INTERNAL_TOKEN": "test-only"}), \
                patch("agent.lucima_tools.request_lucima", bridge):
            for i, text in enumerate((f"确认 {pin}", f"<@bot> 确认{pin}", f"／确认 {pin}")):
                v = view(message=f"bare-pin-{i}")
                v.text = text
                await runtime.run_group_turn(v, self.sender)
                answer = self.sender.send_group_text.await_args.args[0]
                self.assertIn("回到原群", answer)
                self.assertIn("/璐茜玛 确认 <8 位核对码>", answer)
                self.assertNotIn(pin, answer)

            v = view(message="bare-pin-by-other")
            v.text = f"<@another> 确认 {pin}"
            v.mentioned = False
            await runtime.run_group_turn(v, self.sender)
            bridge.assert_not_awaited()
        self.assertEqual(self.sender.send_group_text.await_count, 3)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.store.history(room), [])

    async def test_lucima_manual_is_discoverable_and_answers_mentions(self):
        with patch.dict("os.environ", {"BOT_PUBLIC_SITE_URL": "https://bot.example/", "LUCIMA_INTERNAL_TOKEN": ""}):
            help_view = view(message="manual-help")
            help_view.text = "<@bot> /群帮助"
            await runtime.run_group_turn(help_view, self.sender)
            self.assertIn("/lucima 使用手册", self.sender.send_group_text.await_args.args[0])

            for i, command in enumerate(("/lucima 使用手册", "/LUCIMA  使用手册", "/璐茜玛 使用手册",
                                         "/璐西玛 使用手册", "/露西玛 使用手册")):
                v = view(message=f"manual-{i}")
                v.text = "<@bot> " + command
                await runtime.run_group_turn(v, self.sender)
                self.assertIn("Lucima QQ 使用手册", self.sender.send_group_text.await_args.args[0])
                self.assertIn("https://bot.example/lucima/", self.sender.send_group_text.await_args.args[0])

            v = view(message="manual-no-mention")
            v.text = "<@another> /lucima 使用手册"
            v.mentioned = False
            await runtime.run_group_turn(v, self.sender)

        self.assertEqual(self.sender.send_group_text.await_count, 6)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.store.history(scope_for(v)), [])

    async def test_public_group_commands_use_system_handlers(self):
        from agent.context import _turn_sender,_current_group_id
        from agent.public_commands import PUBLIC_COMMANDS
        for command in PUBLIC_COMMANDS:
            for spelling in (command.name,*command.aliases):
                with self.subTest(command=spelling):
                    async def handle(text,user,**opts):
                        self.assertIs(_turn_sender.get(),self.sender)
                        self.assertEqual(_current_group_id.get(),'g')
                        self.assertEqual(text,command.name+' 3')
                        if command.renders_image:self.assertFalse(opts['allow_images'])
                        return True
                    mock=AsyncMock(side_effect=handle)
                    setattr(self.fake,command.handler,mock)
                    v=view(message=spelling);v.text='<@123> '+spelling+' 3'
                    self.store.configure(scope_for(v),features={'image':False})
                    if command.name == "/问卷":
                        # A survey needs the full inbound view and owns its own dispatch.
                        # Stop before creating a pending link or accessing SurveyCake.
                        with patch("agent.survey_flow.enabled", return_value=True), \
                                patch("agent.survey_flow._cmd_start", new_callable=AsyncMock, return_value=True) as start:
                            await runtime.run_group_turn(v, self.sender)
                            start.assert_awaited_once()
                            self.assertEqual(start.await_args.args[:2], (v, "3"))
                            self.assertIs(start.await_args.args[-1], self.sender)
                            mock.assert_not_awaited()
                    else:
                        await runtime.run_group_turn(v,self.sender)
                        mock.assert_awaited_once()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.history(scope_for(v)),[])
        for spelling in ('/反馈','/邮件','/清除形象','/刷新角色数据'):
            v=view(message=spelling);v.text=spelling
            await runtime.run_group_turn(v,self.sender)
            self.assertIn('私聊',self.sender.send_group_text.await_args.args[0])
        self.assertEqual(self.calls,[])

    async def test_find_source_group_command_gets_view_and_aliases(self):
        handler=AsyncMock(return_value=True)
        self.fake._handle_find_source_command=handler
        cases=(('/找图','/找图'),('/找源','/找图'),('/找作者','/找图'),
               ('/找图帮助','/找图帮助'),('/找图 https://x/y.png','/找图 https://x/y.png'))
        for spelling,expected in cases:
            with self.subTest(command=spelling):
                v=view(message=spelling);v.text='<@123> '+spelling
                await runtime.run_group_turn(v,self.sender)
                handler.assert_awaited_once_with(expected,'a',view=v)
                handler.reset_mock()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.history(scope_for(v)),[])

    async def test_image_source_agent_requires_intent_and_preserves_member_scope(self):
        from hashlib import sha256
        from agent.inbound import Attachment
        from lib.reverse_search import service, source_verification
        from lib.reverse_search.source_evidence import SourceEvidence
        from lib.reverse_search.vlm import parse_clues
        from tools import image_source_followup, image_source_tools

        self.addCleanup(image_source_followup._recent.clear)
        photo = view(message="photo")
        scope = scope_for(photo)
        workspace = self.store.root / "workspaces" / sha256(scope.encode()).hexdigest()
        workspace.mkdir(parents=True)
        path = workspace / "test.png"
        data = b"\x89PNG\r\n\x1a\n" + bytes(1000)
        path.write_bytes(data)
        photo.attachments = [Attachment("image", str(path))]
        photo.attachment_kinds = ("image",)
        photo.text = "<@bot>"
        self.fake._perm_manager.get_allowed_tools = lambda role: {"find_image_source"}

        observed = []

        async def run(*args, allowed_tools, **kwargs):
            can_search = "find_image_source" in allowed_tools
            observed.append(can_search)
            if can_search:
                self.assertEqual(allowed_tools, {"find_image_source"})
                await image_source_tools.find_image_source()
                return "模型误称找不到来源"
            return "看到了。"

        self.fake.agent.run = run
        profile = "https://x.com/ChocoQAQ"
        search = AsyncMock(return_value=service.FindResult(
            vlm_text="找到来源。", visual=parse_clues('{"watermarks":["@ChocoQAQ"]}'),
            sources=[SourceEvidence(profile, kind="profile", match="watermark")]))
        read = AsyncMock(return_value=source_verification.PublicProfile("公开账号", "公开简介示例"))
        with patch.object(service, "run", search), patch.object(source_verification, "read_public_profile", read), \
             patch.dict("os.environ", {"FIND_SOURCE_ENABLED": "on"}):
            await runtime.run_group_turn(photo, self.sender)
            self.assertNotIn("要帮你查", self.sender.send_group_text.await_args.args[0])
            for user, group, mid in (("b", "g", "other-member"), ("a", "other", "other-group")):
                reply = view(user=user, group=group, message=mid)
                reply.text = "<@bot> 可以"
                await runtime.run_group_turn(reply, self.sender)
            search.assert_not_awaited()
            yes = view(message="confirm")
            yes.text = "查来源"
            await runtime.run_group_turn(yes, self.sender)
            search.assert_awaited_once_with(data, image_path=str(path), user_id="a")
            self.assertIn("https://x.com/ChocoQAQ", self.sender.send_group_text.await_args.args[0])
            again = view(message="confirm-again")
            again.text = "可以"
            await runtime.run_group_turn(again, self.sender)
            search.assert_awaited_once()
            for user, group, mid in (("b", "g", "followup-other-user"), ("a", "other", "followup-other-group")):
                other = view(user=user, group=group, message=mid)
                other.text = "帮我查那个账号"
                await runtime.run_group_turn(other, self.sender)
            read.assert_not_awaited()
            followup = view(message="followup-owner")
            followup.text = "帮我查那个账号"
            await runtime.run_group_turn(followup, self.sender)
            read.assert_awaited_once_with(profile)
            self.assertIn("公开简介示例", self.sender.send_group_text.await_args.args[0])
            self.store.reset(scope, clear=True)
            after_reset = view(message="followup-after-reset")
            after_reset.text = "帮我查那个账号"
            await runtime.run_group_turn(after_reset, self.sender)
            read.assert_awaited_once()
        self.assertEqual(observed, [False, False, False, True, False, False, False, False])

    async def test_group_game_owner_followup_and_direct_calculation(self):
        from agent.group_games import _pending
        self.addCleanup(_pending.clear)
        async def say(user,text,mid,direct=True):
            v=view(user=user,message=mid);v.text=text;v.mentioned=direct
            await runtime.run_group_turn(v,self.sender)
        self.store.configure(scope_for(view()),receive_all=True)
        await say('a','/luansu','a1')
        await say('b','190 200','b1',False)
        self.assertEqual(self.sender.send_group_text.await_count,1)
        await say('a','<@bot> 190 200','a2')
        reply = self.sender.send_group_text.await_args.args[0]
        self.assertIn('乱速概率', reply)
        self.assertIn('190 速先于 200 速行动的概率为 0%', reply)
        await say('a','/测速\n我方\n兔子 0 100 220\n敌方\n目标 0 88','a3')
        self.assertIn('193.6',self.sender.send_group_text.await_args.args[0])
        self.store.configure(scope_for(view()), features={"wallet": True})
        with patch('agent.growth_commands.recruit', new_callable=AsyncMock) as preview, \
             patch('agent.growth_profiles.schedule'):
            await say('a','/十连抽','a4')
            await say('a','几率UP','a5',False)
            await say('a','UP 夏妮','a6',False)
            preview.assert_awaited_once()
            self.assertEqual(preview.call_args.args[-3:], ('几率up招募', '夏妮', 10))
            self.assertTrue(preview.call_args.kwargs['confirm'])
        self.store.configure(scope_for(view()), features={})
        await say('a','/测速','a7')
        await say('a','/取消','a8',False)
        self.assertFalse(_pending)
        self.assertFalse(self.calls)

    async def test_group_speed_screenshots_with_reference_directly_return_brief(self):
        from agent.context import _current_user_workspace
        from agent.group_games import _pending
        from agent.inbound import Attachment
        from test_battle_action_gauge import speed_report
        from tools.speed_check import _recent

        self.addCleanup(_pending.clear)
        self.addCleanup(_recent.clear)
        request = view(message='speed-pair')
        request.text = '/测速 全量 米德速度228'
        request.attachment_kinds = ('image',)

        async def attachments(event):
            workspace = Path(_current_user_workspace.get())
            paths = [workspace / name for name in ('pre.png', 'post.png')]
            for path in paths:
                path.touch()
            return [Attachment('image', str(path)) for path in paths]

        request.resolver = NS(resolve=AsyncMock(side_effect=attachments))
        with patch('tools.battle_parser.parse_battle_screenshots', new_callable=AsyncMock,
                   return_value=json.dumps(speed_report())) as parse:
            await runtime.run_group_turn(request, self.sender)
            brief = self.sender.send_group_text.await_args.args[0]
            self.assertIn('257.16', brief)
            self.assertIn('米德 228 速', brief)
            self.assertNotIn('111%', brief)
            self.assertNotIn('确认', brief)
            self.assertFalse(_pending)
            self.assertEqual(parse.await_args.kwargs['mode'], 'full')

            other = view(user='b', message='speed-other-owner')
            other.text = '/测速 详情'
            await runtime.run_group_turn(other, self.sender)
            self.assertIn('没有可回查', self.sender.send_group_text.await_args.args[0])

            details = view(message='speed-details')
            details.text = '详情'
            await runtime.run_group_turn(details, self.sender)
            self.assertIn('猫祭 4% → 111%', self.sender.send_group_text.await_args.args[0])
            parse.assert_awaited_once()
            self.assertFalse(self.calls)

    async def test_group_natural_speed_uses_owned_uploads_and_scoped_details(self):
        from agent.context import _current_user_workspace
        from agent.inbound import Attachment
        from test_battle_action_gauge import speed_report
        from tools.speed_check import _recent, battle_screenshot_tool

        self.addCleanup(_recent.clear)
        self.fake._perm_manager.get_allowed_tools = lambda _: {
            "calculate_speed", "parse_battle_screenshots",
        }
        request = view(message="natural-speed")
        request.text = "帮我给这两张团战截图测速，米德速度228"
        request.attachment_kinds = ("image",)
        uploaded = []

        async def attachments(_):
            root = Path(_current_user_workspace.get())
            for name in ("pre.png", "post.png"):
                path = root / name
                path.touch()
                uploaded.append(str(path.resolve()))
            return [Attachment("image", path) for path in uploaded]

        request.resolver = NS(resolve=AsyncMock(side_effect=attachments))

        async def run(text, *args, allowed_tools, images, **kwargs):
            self.assertTrue({"calculate_speed", "parse_battle_screenshots"} <= allowed_tools)
            self.assertIn("本轮已绑定 2 张本人图片", text)
            self.assertIsNone(images)
            reply = json.loads(await battle_screenshot_tool(reference_speeds={"米德": 228}))
            self.assertTrue(reply["details_available"])
            return reply["summary"]

        self.fake.agent.run = run
        with patch("tools.speed_check.parse_battle_screenshots", new_callable=AsyncMock,
                   return_value=json.dumps(speed_report())) as parse:
            await runtime.run_group_turn(request, self.sender)
            self.assertTrue(any(
                "257.16" in call.args[0] for call in self.sender.send_group_text.await_args_list
            ))
            parse.assert_awaited_once_with(uploaded, mode="full", repair_paths=False)

            details = view(message="natural-speed-detail")
            details.text = "/测速 详情"
            await runtime.run_group_turn(details, self.sender)
            self.assertIn("猫祭 4% → 111%", self.sender.send_group_text.await_args.args[0])
            parse.assert_awaited_once()

            async def other_run(*args, **kwargs):
                denied = json.loads(await battle_screenshot_tool(paths=uploaded))
                self.assertIn("本人截图", denied["error"])
                cached = json.loads(await battle_screenshot_tool(detail=True))
                self.assertIn("没有可回查", cached["error"])
                return denied["error"]

            self.fake.agent.run = other_run
            other = view(user="b", message="quoted-speed")
            other.text = "帮我测速"
            other.reply_message_id = request.message_id
            other.attachments = [Attachment("image", path, quoted=True) for path in uploaded]
            await runtime.run_group_turn(other, self.sender)
            self.assertIn("本人截图", self.sender.send_group_text.await_args.args[0])
            parse.assert_awaited_once()

            async def reuse(*args, **kwargs):
                reply = json.loads(await battle_screenshot_tool(reference_speeds={"米德": 228}))
                return reply["summary"]

            self.fake.agent.run = reuse
            followup = view(message="natural-speed-reference")
            followup.text = "用刚才上传的截图再帮我测速"
            followup.reply_message_id = request.message_id
            self.sender.send_group_text.reset_mock()
            await runtime.run_group_turn(followup, self.sender)
            self.assertTrue(any(
                "257.16" in call.args[0] for call in self.sender.send_group_text.await_args_list
            ))
            self.assertEqual(parse.await_count, 2)

    async def test_spoken_full_uses_full_parser_and_preserves_reference(self):
        from agent.context import _current_user_workspace
        from agent.group_games import _pending
        from agent.inbound import Attachment
        from test_battle_action_gauge import speed_report
        from tools.speed_check import _recent

        self.addCleanup(_pending.clear)
        self.addCleanup(_recent.clear)
        request = view(message="speed-with-shorthand")
        request.text = "/测速 轻量 我方贝儿118"
        request.attachment_kinds = ("image",)

        async def attachments(_):
            workspace = Path(_current_user_workspace.get())
            files = [workspace / "first.png", workspace / "second.png"]
            for path in files:
                path.touch()
            return [Attachment("image", str(path)) for path in files]

        request.resolver = NS(resolve=AsyncMock(side_effect=attachments))

        async def parse_result(paths, mode, **kwargs):
            report = speed_report()
            report["analysis_mode"] = mode
            report["characters"][0]["name"] = "贝儿"
            return json.dumps(report)

        with patch("tools.battle_parser.parse_battle_screenshots",
                   new_callable=AsyncMock, side_effect=parse_result) as parse:
            await runtime.run_group_turn(request, self.sender)
            self.assertIn("贝儿 118 速", self.sender.send_group_text.await_args.args[0])
            self.assertIn("轻量估算", self.sender.send_group_text.await_args.args[0])

            full = view(message="spoken-full")
            full.text = "全量测速"
            await runtime.run_group_turn(full, self.sender)
            full_reply = self.sender.send_group_text.await_args.args[0]
            self.assertIn("贝儿 118 速", full_reply)
            self.assertNotIn("轻量估算", full_reply)
            self.assertEqual([c.kwargs["mode"] for c in parse.await_args_list], ["light", "full"])
            self.assertEqual(parse.await_args_list[0].args, parse.await_args_list[1].args)

            repeated = view(message="spoken-full-again")
            repeated.text = "测速 全量"
            await runtime.run_group_turn(repeated, self.sender)
            self.assertEqual(self.sender.send_group_text.await_args.args[0], full_reply)
            self.assertEqual(parse.await_count, 2)

            other = view(user="b", message="other-spoken-full")
            other.text = "全量测速"
            await runtime.run_group_turn(other, self.sender)
            self.assertIn("请发送跑条前和跑条后的截图", self.sender.send_group_text.await_args.args[0])
            self.assertEqual(parse.await_count, 2)
            self.assertFalse(self.calls)

    async def test_unmentioned_default_no_agent(self):
        v=view(); v.mentioned=False
        await runtime.run_group_turn(v,self.sender)
        self.assertEqual(self.calls,[])
        self.sender.send_group_text.assert_not_awaited()

    async def test_extract_failures_and_attribution(self):
        v=view(); v.text='B说A喜欢猫'; ident=self.store.identity(v)
        self.store.group(scope_for(v))
        client=NS(chat_completion=AsyncMock(side_effect=RuntimeError('backend unavailable')))
        await runtime.extract_self_fact(self.store,v,ident,0,client)
        client.chat_completion.assert_not_awaited()
        v.text='我喜欢猫'
        await runtime.extract_self_fact(self.store,v,ident,0,client)
        self.assertEqual(self.store.facts(ident['identity'],'private'),[])


class PromptTests(unittest.IsolatedAsyncioTestCase):
    def test_ark_battle_rules_shared_by_private_and_group_turns(self):
        from agent.agent import Agent
        from agent.session import Session
        from agent.tool_registry import ToolRegistry
        from lib.game_intent import GAMEPLAY_TOOLS, game_intent
        from lib.story_router import current_story_scope

        agent = Agent(MagicMock(), ToolRegistry(), str(Path(__file__).parent / "agent" / "config"))
        session = Session(user_id="speaker")
        tool = "compare_speed_probability"
        self.assertIn(tool, GAMEPLAY_TOOLS)
        self.assertNotIn(tool, runtime.allowed_group_tools(set()))
        group = runtime.GroupRun("rubi", "", [], "{}", runtime.allowed_group_tools({tool}), lambda: True)
        question = "行动条是什么？乱速 220 250 谁先动？"
        self.assertEqual(game_intent(question), "gameplay")
        rules = agent._configs["ark_battle_rules"].strip()
        self.assertIn("111%", rules)
        self.assertIn("低速方先动", rules)
        self.assertIn(tool, rules)
        for run in (None, group):
            token = runtime.current_group_run.set(run)
            try:
                with self.subTest(group=bool(run)):
                    messages = agent._build_messages(session, question)
                    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
                    self.assertEqual(system.count(rules), 1)
                    self.assertNotIn(rules, str(agent._build_messages(session, "你好")))
                    scope = current_story_scope.set(NS(game="hsr", valid=lambda: False))
                    try:
                        self.assertNotIn(rules, str(agent._build_messages(session, question)))
                    finally:
                        current_story_scope.reset(scope)
            finally:
                runtime.current_group_run.reset(token)

    async def test_real_agent_never_reads_private_stores(self):
        from agent.agent import Agent
        from agent.tool_registry import ToolRegistry
        from test_agent import MockDeepSeekClient
        with tempfile.TemporaryDirectory() as tmp:
            client=MockDeepSeekClient()
            sessions=MagicMock()
            sessions.get_or_create.side_effect=AssertionError('private session read')
            special=MagicMock()
            special.get_active.side_effect=AssertionError('private special read')
            special.get_context_window.return_value=128000
            a=Agent(client,ToolRegistry(),tmp,session_manager=sessions,special_session_manager=special)
            run=runtime.GroupRun('assistant','群人格',[],json.dumps({'visible':'公开事实'},ensure_ascii=False),set(),lambda:True)
            tok=runtime.current_group_run.set(run)
            try:
                await a.run('你好','private-user',session_type='special')
            finally:
                runtime.current_group_run.reset(tok)
            sessions.get_or_create.assert_not_called()
            special.get_active.assert_not_called()
            self.assertTrue(client.chat_calls)
            _,messages,tools=client.chat_calls[0]
            self.assertEqual(tools,[])
            self.assertIn('公开事实',str(messages))

    async def test_tool_calls_cannot_escalate_group_permissions(self):
        from agent.agent import Agent
        from agent.session import Session
        from agent.tool_registry import ToolRegistry
        from test_agent import MockDeepSeekClient
        with tempfile.TemporaryDirectory() as tmp:
            registry=ToolRegistry()
            registry.execute=AsyncMock(return_value='ok')
            a=Agent(MockDeepSeekClient(),registry,tmp)
            run=runtime.GroupRun('assistant','群人格',[],'',{'get_time'},lambda:True)
            tok=runtime.current_group_run.set(run)
            try:
                calls=[dict(id='x',function=dict(name='read_file',arguments='{}'))]
                result=await a._execute_tool_calls(calls,Session(user_id='group'),'group',{'read_file','get_time'})
                registry.execute.assert_not_awaited()
                self.assertIn('Permission',str(result))
                run.valid=lambda:False
                calls[0]['function']['name']='get_time'
                await a._execute_tool_calls(calls,Session(user_id='group'),'group',{'get_time'})
                registry.execute.assert_not_awaited()
                run.valid = lambda: True
                run.reserve_reply = MagicMock(return_value=False)
                result = await a._execute_tool_calls(calls, Session(user_id='group'), 'group', {'get_time'})
                run.reserve_reply.assert_called_once_with()
                registry.execute.assert_not_awaited()
                self.assertIn("群聊回复额度", str(result))
            finally:
                runtime.current_group_run.reset(tok)


if __name__=='__main__':
    unittest.main()
