"""Scoped sticker selection, image discovery and reviewed image delivery."""
import asyncio,hashlib,json,os,secrets,subprocess,sys,time
from collections import Counter

from loguru import logger
from pathlib import Path
from . import media_ledger as ledger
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
 im.seek(0);im.load();im=ImageOps.exif_transpose(im);im.thumbnail((1536,1536));im.convert('RGBA').save(sys.stdout.buffer,format='PNG')
'''

def normalize(raw,mime=""):
 p=subprocess.run([sys.executable,'-c',NORMALIZER,mime],input=raw,capture_output=True,timeout=10)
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


def _image_search_results(query, *, report=None):
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    endpoint = os.environ.get("SEARXNG_ENDPOINT", "http://localhost:8082").rstrip("/")
    params = urlencode({"q": query, "format": "json", "categories": "images",
                        "language": "zh-CN", "safesearch": "2"})
    request = Request(f"{endpoint}/search?{params}", headers={"Accept": "application/json"})
    with urlopen(request, timeout=12) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("图片搜索响应超限")
        data = json.loads(raw)
        results = data.get("results", [])
        if report:
            report("search_response", http_status=response.status, results=len(results),
                   unresponsive_engines=len(data.get("unresponsive_engines") or ()))
    return results


async def search_images(query="", limit=4):
    """Find direct image candidates before source-only pages."""
    return await _search_images(query, limit)


async def _search_images(query, limit, *, delivery_scope=None):
    report = _diagnostic("search_images")
    query = query.strip()[:300]
    if not query:
        return _finish(report, "missing_query", "请提供图片搜索关键词。")
    async with _download_slots:
        try:
            scope, _, _, _, valid = delivery_scope or context()
            data, _ = registry()
            pages = set(data.get("blocked_page_hosts", []))
            images = set(data.get("blocked_image_hosts", []))
            if not valid() or not ledger.attempt(scope):
                return _finish(report, "quota_or_scope", "图片搜索暂不可用，或已达到本会话的图片处理额度。")
            results = await asyncio.to_thread(_image_search_results, query, report=report)
            if not valid():
                return _finish(report, "invalid_scope", "图片搜索会话已失效。")

            direct, sources = [], []
            seen_images, seen_sources, direct_sources = set(), set(), set()
            rejected_images, rejected_sources = Counter(), Counter()
            limit = max(1, min(int(limit), 6))
            for item in results[:60]:
                if not isinstance(item, dict):
                    continue
                source = eligible_url(item.get("url"), pages, rejected_sources)
                image = eligible_url(item.get("img_src"), images, rejected_images)
                if not image:
                    image = eligible_url(item.get("image"), images, rejected_images)
                item_title = str(item.get("title") or "图片结果")[:150]
                if image and image not in seen_images:
                    seen_images.add(image)
                    if source:
                        direct_sources.add(source)
                    entry = {"title": item_title, "image_url": image}
                    if source:
                        entry["source_url"] = source
                    direct.append(entry)
                elif not image and source and source not in seen_sources:
                    seen_sources.add(source)
                    sources.append({"title": item_title, "source_url": source})

            # Source pages cannot displace a matching direct result or duplicate it.
            sources = [entry for entry in sources if entry["source_url"] not in direct_sources]
            candidates = (direct + sources)[:limit]
            stats = dict(scanned=min(60, len(results)), direct=len(direct), source_only=len(sources),
                         image_rejections=dict(rejected_images), source_rejections=dict(rejected_sources))
            if not candidates:
                return _finish(report, "no_results", "没有可用的图片直链或来源页。", **stats)
            for entry in candidates:
                if "image_url" in entry:
                    entry["candidate_id"] = ledger.candidate(scope, entry["image_url"])
            outcome = "direct_candidates" if direct else "source_only"
            return _finish(report, outcome, json.dumps(candidates, ensure_ascii=False),
                           returned=len(candidates), **stats)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            return _finish(report, "search_failed", "图片搜索暂时失败，可以换关键词或提供来源页。",
                           **_error_details(error))


async def discover_images(url=""):
    return await _discover_scoped_images(url)


async def _discover_scoped_images(url, *, delivery_scope=None):
    async with _download_slots:
        return await _discover_images(url, delivery_scope=delivery_scope)


async def _discover_images(url="", *, delivery_scope=None):
    from lib.media_download import Candidates, read_source_page, validate_url

    report = _diagnostic("discover_images")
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
        if not valid() or not ledger.attempt(scope):
            return _finish(report, "quota_or_scope", "图片处理额度已用完，或会话已失效。")

        raw, mime, final = await read_source_page(url, pages, report=report)
        if mime not in ("text/html", "application/xhtml+xml"):
            return _finish(report, "not_html", "来源不是 HTML 页面。", mime=mime[:100], bytes=len(raw))
        rejected = Counter()
        seen = set()

        def accept(image):
            if image in seen:
                return False
            seen.add(image)
            return bool(eligible_url(image, images, rejected))

        parser = Candidates(final, allow_url=accept)
        parser.feed(raw.decode("utf-8", errors="replace"))
        stats = dict(bytes=len(raw), detected=len(seen), usable=len(parser.urls),
                     rejected=dict(rejected), script_only=parser.script_only)
        if not valid():
            return _finish(report, "invalid_scope", "图片搜索会话已失效。", **stats)
        if not parser.urls:
            if seen:
                return _finish(report, "all_candidates_rejected", "找到了图片地址，但都未通过图片域名或 URL 校验。", **stats)
            if parser.script_only:
                return _finish(report, "script_only_page", "来源只返回脚本页。请换用搜索中的图片直链或候选编号。", **stats)
            return _finish(report, "no_static_images", "该页面没有可提取的静态图片地址。请换一个来源。", **stats)
        return _finish(report, "direct_candidates", json.dumps([
            {"candidate_id": ledger.candidate(scope, image), "url": image, "source_url": final}
            for image in parser.urls
        ], ensure_ascii=False), **stats)
    except Exception as error:
        return _finish(report, "page_fetch_failed", "无法获取来源页，请换用其他来源或图片直链。",
                       **_error_details(error))


async def fetch_image(url="", candidate_id=""):
    async with _download_slots:
        return await _fetch_image(url, candidate_id)


async def _fetch_image(url="", candidate_id=""):
    from lib.media_download import download, validate_url

    report = _diagnostic("fetch_image")
    try:
        scope, _, _, _, valid = context()
        data, _ = registry()
        policy = data.get("review_policy", "v1")
        blocked = set(data.get("blocked_image_hosts", []))
        if candidate_id:
            url = ledger.candidate_url(scope, candidate_id)
            if not url:
                return _finish(report, "invalid_candidate", "候选已过期或不属于当前会话。")
        try:
            host = validate_url(url, blocked)
        except ValueError as error:
            return _finish(report, "image_url_rejected", "图片地址不可用，可能命中图片黑名单或 URL 限制。",
                           **_error_details(error))
        report("image", host=host, source="candidate" if candidate_id else "url")
        if not valid() or not ledger.attempt(scope):
            return _finish(report, "quota_or_scope", "图片处理额度已用完，或会话已失效。")
        key = hashlib.sha256(json.dumps(["denylist", scope, url, sorted(blocked)]).encode()).hexdigest()
        async with _locks.setdefault(key, asyncio.Lock()):
            with ledger.db() as conn:
                cached = conn.execute("SELECT path,hash,expires,policy FROM cache WHERE key=?", (key,)).fetchone()
            if cached and cached[2] > time.time() and cached[3] == policy and Path(cached[0]).is_file():
                if data.get("approved_hashes", {}).get(cached[1]) != policy:
                    return _finish(report, "cached_pending_review",
                                   "图片已进入人工审核队列，批准前不会发送。审核编号：" + cached[1])
                return await deliver(cached[0], "image:" + cached[1], report=report)

            raw, mime, final = await download(url, blocked, report=report)
            if mime in ("text/html", "application/xhtml+xml"):
                return _finish(report, "page_used_as_image",
                               "这个地址返回的是网页。请用图片候选编号或直链；若要提取该页，请先用网页取图工具。",
                               mime=mime, bytes=len(raw))
            if mime not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                return _finish(report, "unsupported_image_mime", "响应不是支持的图片类型。",
                               mime=mime[:100], bytes=len(raw))
            try:
                content = await asyncio.to_thread(normalize, raw, mime)
            except (ValueError, subprocess.TimeoutExpired) as error:
                return _finish(report, "image_decode_failed", "响应无法解码为可用图片。", mime=mime,
                               bytes=len(raw), **_error_details(error))
            current, _ = registry()
            if (not valid() or set(current.get("blocked_image_hosts", [])) != blocked
                    or current.get("review_policy", "v1") != policy):
                return _finish(report, "policy_changed", "图片策略或会话已变化，请重新选图。")
            validate_url(final, blocked)
            digest = hashlib.sha256(content).hexdigest()
            folder = ledger.root() / "images"
            folder.mkdir(exist_ok=True)
            if sum(path.stat().st_size for path in folder.glob("*.png")) + len(content) > 512*1024*1024:
                return _finish(report, "cache_full", "图片缓存已满，请管理员清理。")
            path = folder / (digest + ".png")
            tmp = folder / (digest + "." + secrets.token_hex(6) + ".part")
            try:
                tmp.write_bytes(content)
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
            with ledger.db() as conn:
                conn.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?)",
                             (key, str(path), digest, time.time()+86400, policy))
            if current.get("approved_hashes", {}).get(digest) != policy:
                return _finish(report, "pending_review", "图片已进入人工审核队列，批准前不会发送。审核编号：" + digest)
            return await deliver(str(path), "image:" + digest, report=report)
    except Exception as error:
        return _finish(report, "image_fetch_failed", "图片处理失败，未发送。可换一个图片候选。", **_error_details(error))


import weakref
_locks=weakref.WeakValueDictionary()

_download_slots=asyncio.Semaphore(4)
