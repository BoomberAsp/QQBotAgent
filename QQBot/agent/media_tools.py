"""Scoped sticker selection, image discovery and reviewed image delivery."""
import asyncio,hashlib,json,os,re,secrets,subprocess,sys,time
from collections import Counter

from loguru import logger
from pathlib import Path
from . import image_moderation, image_sources as sources, media_ledger as ledger, pixiv_search
from .group_resources import registry,local_file
from .group_runtime import current_group_run

NORMALIZER='''import io,sys,resource
resource.setrlimit(resource.RLIMIT_AS,(536870912,536870912))
resource.setrlimit(resource.RLIMIT_CPU,(8,8))
from PIL import Image,ImageOps
raw=sys.stdin.buffer.read(8388609)
if len(raw)>8388608:raise ValueError()
with Image.open(io.BytesIO(raw)) as im:
 if len(sys.argv)>1 and sys.argv[1] and {'PNG':'image/png','JPEG':'image/jpeg','WEBP':'image/webp','GIF':'image/gif'}.get(im.format)!=sys.argv[1]:raise ValueError()
 if im.format not in ('PNG','JPEG','WEBP','GIF') or im.width*im.height>20000000 or getattr(im,'n_frames',1)>100:raise ValueError()
 if im.width*im.height*getattr(im,'n_frames',1)>100000000:raise ValueError()
 im.seek(0);im.load();im=ImageOps.exif_transpose(im);im.thumbnail((1536,1536))
 im=im.convert('RGBA')
 if sys.argv[2]=='opaque':
  background=Image.new('RGB',im.size,'white')
  background.paste(im,mask=im.getchannel('A'))
  im=background
 im.save(sys.stdout.buffer,format='PNG')
'''

def normalize(raw,mime="",*,opaque=False):
 mode='opaque' if opaque else 'alpha'
 p=subprocess.run([sys.executable,'-c',NORMALIZER,mime,mode],input=raw,capture_output=True,timeout=10)
 if p.returncode or len(p.stdout)>8*1024*1024:raise ValueError('图片解码失败或超限')
 return p.stdout

def context():
 from .context import _current_evidence_id,_current_user_id,_current_personality
 run=current_group_run.get()
 if run:
  return run.scope,run.actor,run.persona,run.event,run.valid
 evidence=json.loads(_current_evidence_id.get())
 platform,bot,group,user,event=evidence
 if group or not event:raise ValueError('缺少可信私聊上下文')
 from .group_runtime import get_store
 from types import SimpleNamespace
 ident=get_store().identity(SimpleNamespace(platform=platform,self_id=bot,group_id='',is_group=False,user_id=user))
 return json.dumps([platform,bot,'private',user]),ident['canonical'],_current_personality.get(),event,lambda:get_store().resolve(ident['identity'])['revision']==ident['revision']

def published(persona,scope,asset,path):
 data,base=registry()
 if asset.startswith('image:'):
  digest=asset[6:]
  return data.get('approved_hashes',{}).get(digest)==data.get('review_policy','v1') and Path(path).is_file() and hashlib.sha256(Path(path).read_bytes()).hexdigest()==digest
 for a in data.get('media',[]):
  if a.get('id')!=asset or persona not in a.get('personas',[]):continue
  if a.get('visibility')!='public' and scope not in a.get('scopes',[]):continue
  if a.get('review_status')!='approved' or a.get('rights_status')!='approved':return False
  try:return local_file(base,a['path'])==Path(path) and hashlib.sha256(Path(path).read_bytes()).hexdigest()==a.get('sha256')
  except (OSError,ValueError,KeyError):return False
 return False

async def deliver(path,asset,repeat=False,*,report=None):
 scope,actor,persona,event,valid=context()
 if not valid() or not published(persona,scope,asset,path):
  if report: report('delivery', state='no_longer_eligible')
  return '资源未批准、已下架或文件发生变化。'
 ticket=ledger.reserve(scope,actor,persona,event,asset,repeat)
 if not ticket:
  if report: report('delivery', state='quota_or_repeat')
  return '媒体冷却、重复或额度限制，本次未发送。'
 run=current_group_run.get()
 if run:
  if asset in run.media_tickets:ledger.outcome(ticket,'dropped');return '本轮已选择这张图片。'
  run.media.append((path,asset));run.media_tickets[asset]=ticket
  if report: report('delivery', state='queued', ticket=ticket)
  return '已排队，尚未确认投递；不要声称已发送。'
 from .context import _turn_sender
 from .outbound import OutImage
 from . import turn
 sender=_turn_sender.get() or turn.default_sender
 try:
  if not valid() or not published(persona,scope,asset,path):status='dropped'
  elif hasattr(sender,'send_media_confirmed'):status=await sender.send_media_confirmed(OutImage(path=path))
  else:await sender.send_image(OutImage(path=path));status='sent'
 except asyncio.CancelledError:
  ledger.outcome(ticket,'uncertain');raise
 except Exception:status='uncertain'
 ledger.outcome(ticket,status)
 if report: report('delivery', state=status, ticket=ticket)
 return {'sent':'图片已由平台确认接受。','uncertain':'发送结果不确定，不自动重试。'}.get(status,'图片未发送。')

def sticker_candidates(persona, scope, text="", *, use="", mood="", include_cooling=False):
    from lib.sticker_usage import asset_uses, infer_uses, parse_uses

    data, base = registry()
    requested = set(parse_uses(use)) if use else set(infer_uses(text))
    eligible = [
        item for item in data.get("media", [])
        if persona in item.get("personas", [])
        and (item.get("visibility") == "public" or scope in item.get("scopes", []))
        and item.get("review_status") == item.get("rights_status") == "approved"
        and (not mood or mood in item.get("mood", []))
        and (not use or requested & asset_uses(item))
    ]
    if not eligible:
        return [], base
    with ledger.db() as conn:
        last, cooling, recent = ledger.sticker_history(conn, scope, persona)

    def rank(asset):
        ident = asset["id"]
        matches = asset_uses(asset) & requested
        scoped = asset.get("visibility") == "scoped"
        return (not matches, ident in recent, not scoped, last.get(ident, 0), ident)

    return sorted((item for item in eligible if include_cooling or item["id"] not in cooling), key=rank), base


def group_sticker_candidates(persona, scope, text=""):
    from lib.sticker_usage import USE_LABELS, asset_uses

    assets, _ = sticker_candidates(persona, scope, text)
    return [
        {"id": item["id"], "description": str(item.get("description", ""))[:120],
         "mood": item.get("mood", [])[:8],
         "uses": [USE_LABELS[key] for key in sorted(asset_uses(item)) if key in USE_LABELS]}
        for item in assets[:24]
    ]


async def send_sticker(sticker_id="", mood="", repeat=False, use=""):
    try:
        scope, _, persona, _, _ = context()
        assets, base = sticker_candidates(
            persona, scope, use=use, mood=mood, include_cooling=bool(sticker_id or repeat))
        if not sticker_id and not mood and not use:
            return json.dumps(group_sticker_candidates(persona, scope), ensure_ascii=False)[:3800]
        for asset in assets:
            ident = asset["id"]
            if sticker_id and ident != sticker_id:
                continue
            try:
                path = str(local_file(base, asset["path"]))
            except (OSError, ValueError, KeyError):
                continue
            if not published(persona, scope, ident, path):
                continue
            result = await deliver(path, ident, repeat)
            if sticker_id or "限制" not in result:
                return result
        return "当前人格没有符合条件且已批准的表情包。"
    except (ValueError, KeyError, OSError, TypeError):
        return "表情包上下文或资源不可用。"


def eligible_url(url, blocked_hosts, rejected=None):
    from lib.media_download import validate_url

    if not isinstance(url, str) or not url:
        return ""
    try:
        validate_url(url, blocked_hosts)
    except ValueError as error:
        if rejected is not None:
            rejected[str(error)] += 1
        return ""
    return url


def _diagnostic(tool):
    trace_id = secrets.token_hex(6)
    start = time.monotonic()

    def report(stage, **details):
        logger.info("[图片工具] id={} tool={} stage={} elapsed_ms={} {}", trace_id, tool, stage,
                    round((time.monotonic()-start)*1000), json.dumps(details, ensure_ascii=False))
    return report


def _finish(report, outcome, result, **details):
    report("result", outcome=outcome, **details)
    return result


def _error_details(error):
    from lib.media_download import MediaError

    details = {"error_type": type(error).__name__}
    status = getattr(error, "status", getattr(error, "code", None))
    if isinstance(status, int):
        details["http_status"] = status
    if isinstance(error, MediaError):
        details["reason"] = str(error)
    return details


def download_error(error):
    import socket

    import aiohttp
    from lib.media_download import MediaError, MediaHTTPError

    if isinstance(error, TimeoutError):
        return {"error_code": "timeout", "reason": "下载超时"}
    if (isinstance(error, socket.gaierror) or
            isinstance(getattr(error, "os_error", None), socket.gaierror)):
        return {"error_code": "dns", "reason": "DNS 解析失败"}
    if isinstance(error, aiohttp.ClientHttpProxyError):
        return {"error_code": "proxy_http", "http_status": error.status,
                "reason": f"代理返回 HTTP {error.status}"}
    if isinstance(error, MediaHTTPError):
        message = {401: "来源要求身份验证", 403: "来源拒绝访问", 404: "来源文件不存在",
                   429: "来源限流", 567: "来源限流"}.get(error.status, "来源返回错误")
        return {"error_code": "http_status", "http_status": error.status,
                "reason": f"{message}（HTTP {error.status}）"}
    if isinstance(error, MediaError):
        reason = str(error)
        code = ("dns" if "DNS" in reason else "rate_limited" if "限流" in reason else "fetch_policy")
        return {"error_code": code, "reason": reason}
    if isinstance(error, (OSError, aiohttp.ClientError)):
        return {"error_code": "network", "reason": "网络连接或传输失败"}
    return {"error_code": "unexpected", "reason": "取图处理失败"}


def _image_search_results(query, *, report=None):
    from services.media import image_results
    return image_results(query, image_moderation.test_mode(), report=report)


async def search_images(query="", limit=4, site="", filters=None):
    """Find direct image candidates and source pages, optionally for one site."""
    from .image_jobs import current_selection

    if not isinstance(query, str):
        return "[Error] 请提供图片搜索关键词。"
    selection = current_selection.get()
    try:
        site = sources.normalize_site(site) if site else sources.requested_site(query)
    except ValueError as error:
        return f"[Error] {error}。"
    if selection is not None:
        if site and selection.site and site != selection.site:
            return f"[Error] 本轮查找范围为 {selection.site}，请保留该来源。"
        selection.site = selection.site or site
        site = selection.site
    options = {"filters": filters} if filters is not None else {}
    result = await _search_images(query, limit, site=site, **options)
    if result.startswith("[") and selection is not None:
        selection.search_query = sources.search_terms(query, site)
        selection.remember_candidates(result)
    return _tool_candidates(result)


def _tool_candidates(result):
    try:
        entries = json.loads(result)
    except (TypeError, ValueError):
        return result
    if not isinstance(entries, list):
        return result
    return json.dumps([
        {"candidate_id": entry.get("candidate_id") or entry["source_ref"],
         "kind": entry.get("kind", "image"),
         "title": sources.public_title(entry.get("title", "")),
         "source_host": sources.host(entry.get("source_url") or entry.get("image_url") or entry.get("url")),
         **({"pixiv": entry["pixiv"]} if "pixiv" in entry else {})}
        for entry in entries
        if isinstance(entry, dict) and (entry.get("candidate_id") or entry.get("source_ref"))
    ], ensure_ascii=False)


def image_search_unavailable(site):
    text = ("Pixiv 站内图片搜索服务暂时异常，这次没拿到可核验的结果。"
            if site == "pixiv.net" else "图片搜索服务暂时异常，这次没拿到可用结果。")
    if site:
        text += f"目前还无法确认 {site} 上有没有相关图片。"
    return text + "可以稍后再试。"


async def _search_images(query, limit, *, delivery_scope=None, site="", report=None, filters=None):
    report = report or _diagnostic("search_images")
    query = query.strip()
    if not query:
        return _finish(report, "missing_query", "请提供图片搜索关键词。")
    site = site or sources.requested_site(query)
    if site == "pixiv.net" and len(query) > 300:
        return _finish(report, "invalid_filters", "Pixiv 搜图关键词和筛选条件合计请控制在 300 字内。", site=site)
    pixiv_filters = None
    if site == "pixiv.net":
        try:
            keyword, pixiv_filters = pixiv_search.parse(sources.site_keywords(query, site), filters)
        except ValueError as error:
            return _finish(report, "invalid_filters", f"Pixiv 搜图参数有误。{error}。", site=site)
    elif filters is not None or re.search(r"(?:^|\s)--(?:days|from|to|sort|min-likes|min-bookmarks|rating)(?=\s|=|$)", query):
        return _finish(report, "invalid_filters", "这些筛选条件需要指定 Pixiv。", site=site)
    query = sources.search_terms(query, site)
    async with _download_slots:
        try:
            scope, _, _, _, valid = delivery_scope or context()
            data, _ = registry()
            pages = set(data.get("blocked_page_hosts", []))
            images = set(data.get("blocked_image_hosts", []))
            if not valid() or not ledger.attempt(scope):
                return _finish(report, "quota_or_scope", "图片搜索暂不可用，或已达到本会话的图片处理额度。")
            limit = max(1, min(int(limit), 6))
            pixiv_stats = {}
            from services.bridge import current_call
            rpc = current_call.get()
            if pixiv_filters is None and rpc:
                payload = await rpc(query=query, limit=limit, pixiv=None, test_mode=image_moderation.test_mode())
                results, unresponsive = payload["results"], payload["missing"]
                report("search_response", results=len(results), unresponsive_engines=unresponsive)
            elif pixiv_filters is None:
                results, unresponsive = await asyncio.to_thread(_image_search_results, query, report=report)
            else:
                from lib.media_download import validate_url

                validate_url("https://www.pixiv.net/", pages)
                if rpc:
                    payload = await rpc(query=keyword, limit=limit, pixiv=pixiv_filters.summary(), test_mode=False)
                    if payload.get("restricted"):
                        raise pixiv_search.RestrictedSearch(pixiv_search.RESTRICTED_EMPTY)
                    found = pixiv_search.Results(**payload)
                else:
                    found = await pixiv_search.search(keyword, pixiv_filters, limit)
                results, unresponsive = found.entries, 0
                pixiv_stats = {"provider": "pixiv", "scanned": found.scanned,
                               "metadata_unavailable": found.metadata_unavailable,
                               "rank_scope": found.rank_scope, "filters": pixiv_filters.summary()}
                report("search_response", results=len(results), **pixiv_stats)
            if not valid():
                return _finish(report, "invalid_scope", "图片搜索会话已失效。")

            direct, source_pages = [], []
            seen_images, seen_sources, direct_sources = set(), set(), set()
            rejected_images, rejected_sources = Counter(), Counter()
            off_site = 0
            for item in results[:60]:
                if not isinstance(item, dict):
                    continue
                source = eligible_url(item.get("url"), pages, rejected_sources)
                if site and item.get("url") and not sources.permits(site, source=item["url"]):
                    off_site += 1
                    continue
                image = ""
                for url in (item.get("img_src"), item.get("image")):
                    if sources.is_source_page(url):
                        source = source or eligible_url(url, pages, rejected_sources)
                    elif url:
                        image = eligible_url(url, images, rejected_images)
                        if image:
                            break
                if site and not sources.permits(site, source, image):
                    image = ""
                    if not sources.permits(site, source):
                        off_site += 1
                        continue
                item_title = str(item.get("title") or "图片结果")[:150]
                if image and image not in seen_images:
                    seen_images.add(image)
                    if source:
                        direct_sources.add(source)
                    entry = {"title": item_title, "image_url": image, "kind": "image"}
                    if pixiv_filters is not None:
                        entry["pixiv"] = item["pixiv"] | {"rank_scope": pixiv_stats["rank_scope"]}
                    if source:
                        entry["source_url"] = source
                    direct.append(entry)
                elif not image and source and source not in seen_sources:
                    seen_sources.add(source)
                    source_pages.append({"title": item_title, "source_url": source, "kind": "source_page"})

            # Source pages cannot displace a matching direct result or duplicate it.
            source_pages = [entry for entry in source_pages if entry["source_url"] not in direct_sources]
            candidates = (direct + source_pages)[:limit]
            stats = dict(scanned=min(60, len(results)), direct=len(direct), source_only=len(source_pages),
                         site=site, off_site=off_site, unresponsive_engines=unresponsive,
                         image_rejections=dict(rejected_images),
                         source_rejections=dict(rejected_sources)) | pixiv_stats
            if not candidates:
                if pixiv_filters is not None and not results:
                    if found.metadata_unavailable:
                        return _finish(report, "upstream_unavailable", image_search_unavailable(site), **stats)
                    if pixiv_filters.rating != "all-ages" and not found.scanned:
                        return _finish(report, "pixiv_restricted", pixiv_search.RESTRICTED_EMPTY, **stats)
                    return _finish(report, "filters_no_results", "本轮 Pixiv 搜索未找到符合条件的作品。", **stats)
                if unresponsive:
                    return _finish(report, "upstream_unavailable", image_search_unavailable(site), **stats)
                note = (f"这次限定 {site} 的搜索没有找到可用候选。如需扩大范围，请先询问用户。"
                        if site else "这次图片搜索没有找到可用候选。")
                return _finish(report, "no_results", note, **stats)
            for entry in candidates:
                if "image_url" in entry:
                    entry["candidate_id"] = ledger.candidate(scope, entry["image_url"])
                else:
                    entry["source_ref"] = ledger.candidate(scope, entry["source_url"])
            from .conversation_events import remember_image_search
            remember_image_search(query, candidates)
            outcome = "direct_candidates" if direct else "source_only"
            return _finish(report, outcome, json.dumps(candidates, ensure_ascii=False),
                           returned=len(candidates), **stats)
        except pixiv_search.RestrictedSearch as error:
            return _finish(report, "pixiv_restricted", str(error) + "。", site=site)
        except pixiv_search.Unavailable as error:
            return _finish(report, "search_failed", image_search_unavailable(site), site=site, error_code=str(error))
        except (OSError, ValueError, TypeError, AttributeError, TimeoutError) as error:
            return _finish(report, "search_failed", image_search_unavailable(site), site=site,
                           **_error_details(error))


async def discover_images(url="", candidate_id=""):
    from .image_jobs import current_selection

    selection = current_selection.get()
    if candidate_id:
        entry = selection.metadata.get(candidate_id, {}) if selection and isinstance(candidate_id, str) else {}
        if entry.get("kind") != "source_page":
            return "[Error] 请提供本轮搜索返回的来源页编号。"
        url = entry["source_url"]
    result = await _discover_scoped_images(url, site=selection.site if selection else "")
    if selection is not None:
        selection.remember_candidates(result)
    return _tool_candidates(result)


async def _discover_scoped_images(url, *, delivery_scope=None, site="", report=None):
    async with _download_slots:
        return await _discover_images(url, delivery_scope=delivery_scope, site=site, report=report)


async def _discover_images(url="", *, delivery_scope=None, site="", report=None):
    from lib.media_download import Candidates, read_source_page, validate_url

    report = report or _diagnostic("discover_images")
    if not site and sources.is_source_page(url):
        site = "pixiv.net"
    try:
        scope, _, _, _, valid = delivery_scope or context()
        data, _ = registry()
        pages = set(data.get("blocked_page_hosts", []))
        images = set(data.get("blocked_image_hosts", []))
        try:
            host = validate_url(url, pages)
        except ValueError as error:
            return _finish(report, "source_url_rejected", "来源页地址不可用，可能命中网页黑名单或 URL 限制。",
                           **_error_details(error))
        report("source", host=host)
        if site and not sources.permits(site, source=url):
            return _finish(report, "out_of_site", f"来源页不属于本轮指定网站 {site}。")
        if not valid() or not ledger.attempt(scope):
            return _finish(report, "quota_or_scope", "图片处理额度已用完，或会话已失效。")

        from services.bridge import current_call
        rpc = current_call.get()
        if rpc:
            payload = await rpc(url=url, site=site, pages=sorted(pages), images=sorted(images))
            final = payload["final"]
            if not eligible_url(final, pages) or (site and not sources.permits(site, source=final)):
                return _finish(report, "out_of_site", "来源页跳转超出允许范围。")
            if payload["mime"] not in ("text/html", "application/xhtml+xml"):
                return _finish(report, "not_html", "来源不是 HTML 页面。")
            urls = [image for image in payload["urls"][:6] if eligible_url(image, images)
                    and not sources.is_source_page(image) and sources.permits(site, final, image)]
            script_only, detected = payload["script_only"], payload["detected"]
            stats = dict(bytes=payload["size"], detected=detected, usable=len(urls), script_only=script_only)
        else:
            options = {"site": site} if site else {}
            raw, mime, final = await read_source_page(url, pages, report=report, **options)
            if site and not sources.permits(site, source=final):
                return _finish(report, "out_of_site", f"来源页跳转到了 {site} 之外。")
            if mime not in ("text/html", "application/xhtml+xml"):
                return _finish(report, "not_html", "来源不是 HTML 页面。", mime=mime[:100], bytes=len(raw))
            rejected = Counter()
            seen = set()

            def accept(image):
                if image in seen:
                    return False
                seen.add(image)
                return (not sources.is_source_page(image) and sources.permits(site, final, image)
                        and bool(eligible_url(image, images, rejected)))

            parser = Candidates(final, allow_url=accept)
            parser.feed(raw.decode("utf-8", errors="replace"))
            stats = dict(bytes=len(raw), detected=len(seen), usable=len(parser.urls),
                         rejected=dict(rejected), script_only=parser.script_only)
            urls, script_only, detected = parser.urls, parser.script_only, len(seen)
        if not valid():
            return _finish(report, "invalid_scope", "图片搜索会话已失效。", **stats)
        if not urls:
            if detected:
                return _finish(report, "all_candidates_rejected", "找到了图片地址，但都未通过图片域名或 URL 校验。", **stats)
            if script_only:
                return _finish(report, "script_only_page", "来源只返回脚本页。请换用搜索中的图片直链或候选编号。", **stats)
            return _finish(report, "no_static_images", "该页面没有可提取的静态图片地址。请换一个来源。", **stats)
        return _finish(report, "direct_candidates", json.dumps([
            {"candidate_id": ledger.candidate(scope, image), "url": image, "source_url": final, "kind": "image"}
            for image in urls
        ], ensure_ascii=False), **stats)
    except Exception as error:
        failure = download_error(error)
        return _finish(report, "page_fetch_failed", "无法获取来源页。" + failure["reason"] + "。",
                       **failure)


_download_slots=asyncio.Semaphore(4)
