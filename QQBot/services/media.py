"""Search cores without access to the Host's candidate ledger, quotas or sender."""
import asyncio
import json
import os
from dataclasses import asdict
from datetime import date

from .resources import consume


async def execute(name, args):
    if name == "search_images":
        if args["pixiv"] is None:
            results, missing = await asyncio.to_thread(image_results, args["query"], args["test_mode"])
            return {"results": results[:60], "missing": missing}
        from agent import pixiv_search
        filters = args["pixiv"]
        for key in ("start_date", "end_date"):
            filters[key] = date.fromisoformat(filters[key]) if filters[key] else None
        try:
            found = await pixiv_search.search(args["query"], pixiv_search.Filters(**filters), args["limit"])
            return asdict(found)
        except pixiv_search.RestrictedSearch:
            return {"restricted": True}
    if name == "discover_images":
        from lib.media_download import Candidates, read_source_page
        raw, mime, final = await read_source_page(args["url"], set(args["pages"]), site=args["site"])
        from agent.image_sources import permits, is_source_page
        from lib.media_download import validate_url
        seen = set()
        images = set(args["images"])

        def accept(image):
            if image in seen:
                return False
            seen.add(image)
            try:
                validate_url(image, images)
            except ValueError:
                return False
            return not is_source_page(image) and permits(args["site"], final, image)

        parser = Candidates(final, allow_url=accept)
        if mime in {"text/html", "application/xhtml+xml"}:
            parser.feed(raw.decode("utf-8", errors="replace"))
        return dict(final=final, mime=mime, urls=parser.urls, size=len(raw),
                    detected=len(seen), script_only=parser.script_only)

    from lib.reverse_search import source_verification
    if args["action"] == "lookup_watermark":
        return [asdict(c) for c in await source_verification.lookup_watermark(args["target"])]
    path, = consume(name, args["ticket"])
    image = path.read_bytes()
    if args["action"] == "verify_source":
        return asdict(await source_verification.verify_source(args["target"], image))
    from lib.reverse_search.service import query_engines
    return (await query_engines(image)).to_payload()


def image_results(query, test_mode, *, report=None):
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    endpoint = os.environ.get("SEARXNG_ENDPOINT", "http://localhost:8082").rstrip("/")
    params = urlencode({"q": query, "format": "json", "categories": "images",
                        "language": "zh-CN", "safesearch": "0" if test_mode else "2"})
    request = Request(f"{endpoint}/search?{params}", headers={"Accept": "application/json"})
    with urlopen(request, timeout=12) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("图片搜索响应超限")
        data = json.loads(raw)
        results = data.get("results", [])
        unresponsive = len(data.get("unresponsive_engines") or ())
        if report:
            report("search_response", http_status=response.status, results=len(results),
                   unresponsive_engines=unresponsive)
    return results, unresponsive
