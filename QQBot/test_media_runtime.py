import asyncio,hashlib,io,json,os,socket,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch,AsyncMock,MagicMock
from PIL import Image
from agent import media_ledger as ledger
from agent import media_tools as media
from agent.group_runtime import GroupRun,current_group_run
from lib.media_download import validate_url,PublicResolver,MediaError,Candidates

class MediaTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.reg=self.root/'registry.json'
  self.data={'media':[],'image_hosts':['legacy.example'],'review_policy':'v1'}
  self.save()
  p=patch.dict(os.environ,MEDIA_DATA_ROOT=str(self.root/'runtime'),PERSONA_RESOURCE_REGISTRY=str(self.reg));p.start();self.addCleanup(p.stop)
  self.run=GroupRun('hero','',[],'',set(),lambda:True,scope='g',actor='a',event='e')
  token=current_group_run.set(self.run);self.addCleanup(current_group_run.reset,token)
 def save(self):self.reg.write_text(json.dumps(self.data))
 def sticker(self):
  raw=io.BytesIO();Image.new('RGB',(8,8),'red').save(raw,'PNG');p=self.root/'s.png';p.write_bytes(raw.getvalue())
  self.data['media']=[dict(id='s',path='s.png',personas=['hero'],visibility='public',mood=['happy'],review_status='approved',rights_status='approved',sha256=hashlib.sha256(raw.getvalue()).hexdigest())];self.save();return p
 async def test_proactive_sticker_uncertain_no_retry(self):
  import ast
  from types import SimpleNamespace
  from unittest.mock import MagicMock
  self.sticker();self.data['media'][0]['mood']=['greeting'];self.save()
  source=(Path(__file__).parent/'plugins/qq_official.py').read_text()
  fn=next(n for n in ast.parse(source).body if isinstance(n,ast.AsyncFunctionDef) and n.name=='_try_proactive_sticker')
  greeting=MagicMock();mail=MagicMock();mail.load_user.return_value={'active_enabled':True}
  ns=dict(json=json,time=time,Path=Path,greeting=greeting,_GREET_QUOTA_FILE='quota',_GREET_TARGETS_FILE='targets',_mailbox_manager=mail,MessageSegment=SimpleNamespace(file_image=lambda p:str(p)))
  exec(compile(ast.Module(body=[fn],type_ignores=[]),'proactive_fixture','exec'),ns)
  bot=SimpleNamespace(self_id='bot',send_to_c2c=AsyncMock(side_effect=TimeoutError()))
  store=MagicMock();store.identity.return_value={'canonical':'private-a'}
  with patch('agent.group_runtime.get_store',return_value=store):
   self.assertTrue(await ns['_try_proactive_sticker'](bot,'a','hero'))
  bot.send_to_c2c.assert_awaited_once();greeting.record_active_send.assert_called_once();greeting.mark_greeted.assert_not_called()
  with ledger.db() as c:self.assertEqual(c.execute('SELECT status FROM tickets').fetchone()[0],'uncertain')
 async def test_group_feature_off_filters_all_media(self):
  from agent.group_features import GroupFeatureManager
  manager=GroupFeatureManager(str(self.root/'features'));manager.set_feature('g','image',False)
  self.assertTrue({'send_sticker','search_images','fetch_image','discover_images','group_media'}<=manager.get_disabled_tools('g'))
 async def test_url_constraints(self):
  blocked = {"blocked.example"}
  for url in ("http://images.example/a", "https://u:p@images.example/a", "https://images.example:444/a",
              "https://blocked.example/a", "https://sub.blocked.example./a",
              "https://127.1/a", "https://2130706433/a", "https://[::ffff:127.0.0.1]/a",
              "https://224.0.0.1/a", "https://localhost/a"):
   with self.subTest(url=url), self.assertRaises(MediaError):
    validate_url(url, blocked)
  self.assertEqual(validate_url("https://images.example/a", blocked), "images.example")
  self.assertEqual(validate_url("https://notblocked.example/a", blocked), "notblocked.example")
 async def test_dns_rejects_private_mixed_and_mapped(self):
  loop=asyncio.get_running_loop()
  for ip in ['127.0.0.1','10.0.0.1','169.254.169.254','::ffff:127.0.0.1']:
   with patch.object(loop,'getaddrinfo',AsyncMock(return_value=[(socket.AF_INET,socket.SOCK_STREAM,0,'',(ip,443))])):
    with self.assertRaises(MediaError):await PublicResolver().resolve('images.example',443)
 async def test_catalog_id_and_tamper(self):
  p=self.sticker()
  self.assertIn('"id": "s"',await media.send_sticker())
  self.assertIn('没有',await media.send_sticker('wrong'))
  self.assertFalse(self.run.media)
  p.write_bytes(b'changed');self.assertIn('没有',await media.send_sticker('s'))
 async def test_mood_queue_and_sent_ring(self):
  self.sticker();self.assertIn('排队',await media.send_sticker(mood='happy'))
  ticket=self.run.media_tickets['s'];ledger.outcome(ticket,'sent')
  ledger.outcome(ticket,'dropped')
  with ledger.db() as c:self.assertEqual(c.execute('SELECT status FROM tickets WHERE id=?',(ticket,)).fetchone()[0],'sent')
  self.assertEqual(ledger.reserve('g','b','hero','e2','s'),'')
 async def test_quota_failed_release_and_uncertain_hold(self):
  t=ledger.reserve('g','a','hero','e','x');self.assertTrue(t)
  ledger.outcome(t,'failed');t2=ledger.reserve('g','a','hero','e','x');self.assertTrue(t2)
  ledger.outcome(t2,'uncertain');self.assertFalse(ledger.reserve('g','a','hero','e','x'))
 async def test_candidates_scope_expiry(self):
  token=ledger.candidate('g','https://images.example/a')
  self.assertEqual(ledger.candidate_url('other',token),'')
  with ledger.db() as c:c.execute('UPDATE candidates SET expires=0')
  self.assertEqual(ledger.candidate_url('g',token),'')
 async def test_discovery_never_sends_and_denied_robots(self):
  with patch('lib.media_download.download', AsyncMock(return_value=(
      b'User-agent: *\nDisallow: /', 'text/plain', 'https://images.example/robots.txt'
  ))), patch.object(media, "logger") as log:
   result = await media.discover_images("https://images.example/page")
  self.assertIn("无法获取", result)
  self.assertIn("robots denied", str(log.info.call_args_list))
  self.assertFalse(self.run.media)
 async def test_search_prioritizes_direct_images_and_registers_only_scoped_candidates(self):
  self.data["blocked_page_hosts"] = ["blocked-pages.example"]
  self.data["blocked_image_hosts"] = ["outside.example"]
  self.save()
  results = [
   {"title": "只有页面", "url": "https://pages.example/other", "img_src": "https://cdn.outside.example/art.png"},
   {"title": "全部拦截", "url": "https://blocked-pages.example/post", "img_src": "https://outside.example/art.png"},
   {"title": "合法图片", "url": "https://pages.example/post", "img_src": "https://images.example/art.png"},
  ]
  with patch.object(media, "_image_search_results", return_value=(results, 0)), patch.object(media, "deliver", AsyncMock()) as deliver, patch.object(media, "logger") as log:
   self.assertEqual(json.loads(await media.search_images("不应记录的私聊关键字", limit=1))[0]["title"], "合法图片")
   out = json.loads(await media.search_images("不应记录的私聊关键字"))
  self.assertEqual([x["title"] for x in out], ["合法图片", "只有页面"])
  self.assertIn("direct_candidates", str(log.info.call_args_list))
  self.assertNotIn("不应记录的私聊关键字", str(log.info.call_args_list))
  self.assertEqual(out[0]['source_host'],'pages.example')
  self.assertNotIn('source_url',out[0]);self.assertNotIn('image_url',out[0])
  self.assertEqual(ledger.candidate_url('g',out[0]['candidate_id']),'https://images.example/art.png')
  self.assertEqual(ledger.candidate_url('other',out[0]['candidate_id']),'')
  self.assertNotIn('image_url',out[1]);deliver.assert_not_awaited()

 async def test_search_uses_native_pixiv_and_only_exposes_scoped_candidate_refs(self):
  page = "https://www.pixiv.net/artworks/12345"
  direct = "https://i.pximg.net/img-original/12345_p0.png"
  stats = {"id": "12345", "rating": "all-ages", "likes": 120, "bookmarks": 66}
  fixture = media.pixiv_search.Results([{"url": page, "img_src": direct, "title": "作品", "pixiv": stats}],
                                       8, 0, "pixiv_order")
  with (patch.object(media.pixiv_search, "search", AsyncMock(return_value=fixture)) as pixiv,
        patch.object(media, "_image_search_results") as legacy):
   out = json.loads(await media.search_images("向日葵 pixiv", site="pixiv.net", filters={"min_likes": 100}))
  legacy.assert_not_called()
  self.assertEqual(pixiv.await_args.args, ("向日葵", media.pixiv_search.Filters(min_likes=100), 4))
  self.assertEqual(out[0]["pixiv"]["likes"], 120)
  self.assertNotIn("image_url", out[0])
  self.assertNotIn("source_url", out[0])
  self.assertEqual(ledger.candidate_url(self.run.scope, out[0]["candidate_id"]), direct)
  self.assertIn("来源必须是公网网站域名", await media.search_images("向日葵", site="https://pixiv.net"))

 async def test_fetch_preserves_original_search_rank_when_the_model_passes_a_later_candidate(self):
  from agent import image_jobs
  urls = [f"https://cdn.example/{i}.png" for i in range(3)]
  with image_jobs.collect_candidates() as selection:
   with patch.object(media,"_image_search_results",return_value=([{"img_src":url} for url in urls],0)):
    result = json.loads(await media.search_images("长城"))
   self.assertIn("内容审核", await image_jobs.fetch_image(candidate_id=result[-1]["candidate_id"]))
   ranked, fallback = selection.delivery_candidates()
  self.assertFalse(fallback)
  self.assertEqual([ledger.candidate_url(self.run.scope, item["candidate_id"]) for item in ranked], urls)

 async def test_search_distinguishes_upstream_errors_from_a_healthy_empty_result(self):
  with patch.object(media, "_image_search_results", return_value=([], 5)):
   failed = await media.search_images("挽昼", site="photos.example")
  with patch.object(media, "_image_search_results", return_value=([], 0)):
   empty = await media.search_images("挽昼", site="photos.example")
  self.assertIn("搜索服务暂时异常", failed)
  self.assertIn("无法确认 photos.example", failed)
  self.assertIn("这次限定 photos.example 的搜索没有找到可用候选", empty)
  with patch.object(media, "_image_search_results", return_value=([
      {"url": "https://photos.example/artworks/123", "img_src": "https://images.example/image.png"},
  ], 5)):
   result = json.loads(await media.search_images("挽昼", site="photos.example"))
  self.assertEqual(len(result), 1)

 async def test_discovery_preserves_scope_on_source_page_redirect(self):
  from lib.media_download import MediaError

  class RedirectResponse:
   status = 302
   headers = {"Location": "https://outside.example/page"}
   async def __aenter__(self): return self
   async def __aexit__(self, *args): pass

  calls = []
  class Session:
   async def __aenter__(self): return self
   async def __aexit__(self, *args): pass
   def get(self, url, **kwargs):
    calls.append(str(url))
    return RedirectResponse()

  from lib.media_download import read_source_page
  with (patch("aiohttp.ClientSession", return_value=Session()), patch("aiohttp.TCPConnector"),
        patch.dict("os.environ", {"MEDIA_DOWNLOAD_PROXY": ""})):
   with self.assertRaisesRegex(MediaError, "指定网站之外"):
    await read_source_page("https://www.pixiv.net/artworks/1", site="pixiv.net")
  self.assertEqual(calls, ["https://www.pixiv.net/robots.txt"])

 async def test_page_and_image_domains_are_independent(self):
  from lib.media_download import MediaHTTPError
  self.data["blocked_page_hosts"] = ["images.example"]
  self.data["blocked_image_hosts"] = ["outside.example"]
  self.save()
  page=b'<img src="https://outside.example/a.png">'*7+b'<img src="https://images.example/allowed.png">'
  download=AsyncMock(side_effect=[MediaHTTPError(404),(page,'text/html','https://pages.example/post')])
  with patch('lib.media_download.download',download):
   out=json.loads(await media.discover_images('https://pages.example/post'))
  self.assertNotIn('url',out[0])
  self.assertEqual(ledger.candidate_url(self.run.scope,out[0]['candidate_id']),'https://images.example/allowed.png')
  self.assertEqual(download.await_args_list[0].args[1], {"images.example"})

 async def test_discover_logs_script_page_before_domain_filter_and_does_not_create_candidate(self):
  page = "https://huaban.com/pins/example?private-token=secret"
  with patch("lib.media_download.read_source_page", AsyncMock(return_value=(
      b"<script>location.replace('/welcome')</script>", "text/html", page
  ))), patch.object(media, "logger") as log:
   result = await media.discover_images(page)
  report = str(log.info.call_args_list)
  self.assertIn("脚本页", result)
  self.assertIn("script_only_page", report)
  self.assertIn('"detected": 0', report)
  self.assertNotIn("private-token", report)
  with ledger.db() as conn:
   self.assertEqual(conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0], 0)

 async def test_fetch_tool_rejects_foreign_candidates_and_blocked_direct_urls(self):
  from agent import image_jobs

  owned = ledger.candidate(self.run.scope, "https://images.example/a")
  foreign = ledger.candidate("other-scope", "https://images.example/b")
  self.data["blocked_image_hosts"] = ["blocked.example"]
  self.save()
  with image_jobs.collect_candidates() as selection:
   self.assertIn("图片黑名单", await image_jobs.fetch_image("https://blocked.example/a"))
   self.assertIn("属于其他会话", await image_jobs.fetch_image(candidate_id=foreign))
   self.assertFalse(selection.candidates)
   self.assertIn("内容审核", await image_jobs.fetch_image(candidate_id=owned))
   self.assertEqual(list(selection.candidates), ["https://images.example/a"])
  self.assertIn("没有可发送图片的聊天回合", await image_jobs.fetch_image(candidate_id=owned))

 async def test_decode_invalid_and_mime(self):
  self.sticker();raw=(self.root/'s.png').read_bytes()
  with self.assertRaises(ValueError):await asyncio.to_thread(media.normalize,b'not image')
  with self.assertRaises(ValueError):await asyncio.to_thread(media.normalize,raw,'image/jpeg')
 async def test_candidate_parser_bound(self):
  p=Candidates('https://images.example/page');p.feed(''.join('<img src="/'+str(n)+'.png">' for n in range(20)))
  self.assertEqual(len(p.urls),6);self.assertEqual(p.urls[0],'https://images.example/0.png')

class PackTests(unittest.TestCase):
 def test_pack_approval_hash_and_immutable_version(self):
  from lib.sticker_library import publish
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);raw=io.BytesIO();Image.new('RGB',(8,8),'red').save(raw,'PNG');(root/'s.png').write_bytes(raw.getvalue())
   manifest={'schema':2,'pack_id':'hero_pack','persona':'hero','version':'1','stickers':[dict(id='hero_happy',file='s.png',sha256=hashlib.sha256(raw.getvalue()).hexdigest(),width=8,height=8,bytes=len(raw.getvalue()),mood=['happy'],rights_status='pending',review_status='approved',source_id='self',author='uploader',license='permission')]}
   path=root/'manifest.json';path.write_text(json.dumps(manifest));reg=root/'published/registry.json'
   with self.assertRaises(ValueError):publish(path,reg)
   manifest['stickers'][0]['rights_status']='approved';path.write_text(json.dumps(manifest))
   self.assertEqual(publish(path,reg),1)
   self.assertEqual(publish(path,reg),1)
   (root/'s.png').write_bytes(b'changed')
   with self.assertRaises(ValueError):publish(path,reg)

class TransportTests(unittest.IsolatedAsyncioTestCase):
 async def test_redirect_to_loopback_or_blocked_subdomain_never_requested(self):
  from lib.media_download import download
  class Response:
   status = 302
   async def __aenter__(self):return self
   async def __aexit__(self,*args):pass
  for target in ("https://127.0.0.1/private", "https://cdn.blocked.example/asset"):
   calls, reports = [], []
   response = Response()
   response.headers = {"Location": target}
   class Session:
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    def get(self,url,**kwargs):calls.append(url);return response
   with self.subTest(target=target), patch("aiohttp.ClientSession", return_value=Session()), patch("aiohttp.TCPConnector"):
    with self.assertRaises(MediaError):
     await download("https://images.example/a", {"blocked.example"},
                    report=lambda stage, **details: reports.append((stage, details)))
    self.assertEqual(calls, ["https://images.example/a"])
    self.assertEqual([stage for stage, _ in reports], ["request", "http_response", "url_rejected"])
    self.assertEqual(reports[-1][1]["hop"], 1)
 async def test_stream_limit_without_length(self):
  from lib.media_download import download
  class Content:
   async def iter_chunked(self,n):yield b'x'*5;yield b'y'*6
  class Response:
   status=200;headers={'Content-Type':'image/png'};content_length=None;content=Content()
   async def __aenter__(self):return self
   async def __aexit__(self,*args):pass
  class Session:
   async def __aenter__(self):return self
   async def __aexit__(self,*args):pass
   def get(self,*a,**k):return Response()
  with patch('aiohttp.ClientSession',return_value=Session()),patch('aiohttp.TCPConnector'):
   with self.assertRaises(MediaError):await download('https://images.example/a', max_bytes=10)


class ProxiedTransportTests(unittest.IsolatedAsyncioTestCase):
    def response(self, body=b"", *, status=200, headers=None):
        chunks = MagicMock()
        async def iter_chunks(_):
            yield body
        chunks.iter_chunked = iter_chunks
        response = MagicMock(status=status, headers=headers or {}, content_length=len(body), content=chunks)
        response.__aenter__ = AsyncMock(return_value=response)
        return response

    def dns_response(self, *addresses):
        return self.response(json.dumps({
            "Status": 0,
            "Answer": [{"type": 1, "data": address} for address in addresses],
        }).encode())

    async def test_proxy_pins_each_redirect_and_preserves_origin_tls(self):
        from lib.media_download import download

        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.get.side_effect = [
            self.dns_response("172.64.145.17"),
            self.response(status=302, headers={"Location": "https://cdn.example/image.jpg"}),
            self.dns_response("104.18.42.239"),
            self.response(b"picture", headers={"Content-Type": "image/jpeg"}),
        ]
        proxy = "http://127.0.0.1:1081"
        with (patch.dict(os.environ, MEDIA_DOWNLOAD_PROXY=proxy),
              patch("aiohttp.ClientSession", return_value=session), patch("aiohttp.TCPConnector")):
            self.assertEqual(await download("https://images.example/start?a=b"),
                             (b"picture", "image/jpeg", "https://cdn.example/image.jpg"))

        dns, initial, redirect_dns, final = session.get.call_args_list
        self.assertEqual(dns.kwargs["params"], {"name": "images.example", "type": "A"})
        self.assertEqual(redirect_dns.kwargs["params"], {"name": "cdn.example", "type": "A"})
        self.assertEqual(str(initial.args[0]), "https://172.64.145.17/start?a=b")
        self.assertEqual(str(final.args[0]), "https://104.18.42.239/image.jpg")
        self.assertEqual(initial.kwargs["server_hostname"], "images.example")
        self.assertEqual(final.kwargs["headers"]["Host"], "cdn.example")
        self.assertTrue(all(str(call.kwargs["proxy"]) == proxy and not call.kwargs["allow_redirects"]
                            for call in session.get.call_args_list))

    async def test_proxy_blocks_nonpublic_dns_result_before_opening_target_tunnel(self):
        from lib.media_download import download

        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.get.return_value = self.dns_response("172.64.145.17", "10.0.0.1")
        with (patch.dict(os.environ, MEDIA_DOWNLOAD_PROXY="http://127.0.0.1:1081"),
              patch("aiohttp.ClientSession", return_value=session), patch("aiohttp.TCPConnector")):
            with self.assertRaisesRegex(MediaError, "禁止访问非公网地址"):
                await download("https://images.example/start")
        session.get.assert_called_once()
        self.assertEqual(session.get.call_args.kwargs["params"]["name"], "images.example")

if __name__=='__main__':unittest.main()
