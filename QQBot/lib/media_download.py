"""Bounded HTTPS download with DNS pinning and an optional explicit proxy."""
import asyncio
import ipaddress
import json
import os
import re
import socket
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit, urljoin

import aiohttp
from yarl import URL


class MediaError(ValueError):
    pass


class MediaHTTPError(MediaError):
    def __init__(self, status):
        super().__init__("来源返回错误或限流")
        self.status = status


_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def valid_domain(host):
    return (isinstance(host, str) and 0 < len(host) <= 253
            and all(_DNS_LABEL.fullmatch(label) for label in host.split(".")))


def _public_ip(ip):
    address = getattr(ip, "ipv4_mapped", None) or ip
    return address.is_global and not address.is_multicast and not address.is_reserved


def validate_url(url, blocked_hosts=()):
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise MediaError("URL 无效或过长")
    if "\\" in url or any(ord(ch) <= 32 or ord(ch) == 127 for ch in url):
        raise MediaError("URL 包含无效字符")
    try:
        parsed = URL(url)
        host = (parsed.raw_host or "").lower().rstrip(".")
        supported = (
            parsed.scheme == "https" and host and "@" not in parsed.raw_authority
            and parsed.password is None and parsed.port == 443
        )
    except (ValueError, UnicodeError) as exc:
        raise MediaError("URL 格式无效") from exc
    if not supported:
        raise MediaError("仅支持无凭据的 HTTPS 默认端口")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not valid_domain(host) or "." not in host or host.rsplit(".", 1)[-1].isdigit():
            raise MediaError("URL 的公网域名格式无效")
    else:
        if not _public_ip(ip):
            raise MediaError("禁止访问非公网地址")
    if any(host == blocked or host.endswith("." + blocked) for blocked in blocked_hosts):
        raise MediaError("域名在黑名单中")
    return host


class PublicResolver(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        rows = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        result = []
        for fam, _, _, _, addr in rows:
            if not _public_ip(ipaddress.ip_address(addr[0])):
                raise MediaError("禁止访问非公网地址")
            result.append(dict(hostname=host, host=addr[0], port=port, family=fam, proto=0, flags=socket.AI_NUMERICHOST))
        if not result:
            raise MediaError("DNS未返回公网地址")
        return result

    async def close(self):
        pass


_PROXY_DNS_ENDPOINT = "https://1.1.1.1/dns-query"


def _configured_proxy():
    value = os.environ.get("MEDIA_DOWNLOAD_PROXY", "").strip()
    if not value:
        return None
    try:
        proxy = URL(value)
        if (proxy.scheme == "http" and proxy.raw_host and proxy.user is None
                and proxy.path in ("", "/") and not proxy.query_string and not proxy.fragment):
            return proxy
    except (ValueError, UnicodeError):
        pass
    raise MediaError("MEDIA_DOWNLOAD_PROXY 必须是无凭据的 HTTP 代理地址")


async def _proxy_target(session, host, proxy):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        return str(address)

    # Resolve on the proxy's network, then pin CONNECT to a checked public IP.
    # This avoids relying on the bot's direct DNS answers for proxied domains.
    for record_type, record_number in (("A", 1), ("AAAA", 28)):
        async with session.get(
            _PROXY_DNS_ENDPOINT, proxy=proxy, allow_redirects=False,
            headers={"Accept": "application/dns-json", "Accept-Encoding": "identity"},
            params={"name": host, "type": record_type}, timeout=aiohttp.ClientTimeout(total=5),
        ) as response:
            if response.status != 200:
                raise MediaError("代理 DNS 查询失败")
            body = bytearray()
            async for chunk in response.content.iter_chunked(4096):
                body.extend(chunk)
                if len(body) > 16384:
                    raise MediaError("代理 DNS 响应超限")
        try:
            answer = json.loads(body)
            if answer.get("Status") != 0:
                raise MediaError("代理 DNS 未能解析域名")
            ips = [ipaddress.ip_address(record["data"]) for record in answer.get("Answer", [])
                   if record["type"] == record_number]
        except MediaError:
            raise
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise MediaError("代理 DNS 响应无效") from error
        if any(not _public_ip(ip) for ip in ips):
            raise MediaError("禁止访问非公网地址")
        if ips:
            return str(ips[0])
    raise MediaError("代理 DNS 未返回公网地址")


async def download(url, blocked_hosts=(), max_bytes=8*1024*1024, before_request=None, *, report=None):
    proxy = _configured_proxy()
    async with asyncio.timeout(20):
        if proxy is None:
            connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
        else:
            # Different names can resolve to the same IP. Each tunnel gets its own TLS/SNI.
            connector = aiohttp.TCPConnector(force_close=True)
        async with aiohttp.ClientSession(connector=connector, trust_env=False, auto_decompress=False,
                                         cookie_jar=aiohttp.DummyCookieJar()) as session:
            for hop in range(4):
                try:
                    host = validate_url(url, blocked_hosts)
                except MediaError as error:
                    if report:
                        try:
                            rejected_host = (urlsplit(url).hostname or "")[:253]
                        except (TypeError, ValueError, AttributeError):
                            rejected_host = ""
                        report("url_rejected", hop=hop, host=rejected_host, reason=str(error))
                    raise
                if before_request is not None:
                    await before_request(url)
                now = time.monotonic()
                for deadlines in (_next_request, _paused):
                    if len(deadlines) >= 1024:
                        for expired in [name for name, deadline in deadlines.items() if deadline <= now]:
                            del deadlines[expired]
                if _paused.get(host, 0) > now:
                    raise MediaError("来源处于限流退避期")
                due = max(now, _next_request.get(host, now))
                _next_request[host] = due + 0.5
                await asyncio.sleep(max(0, due-now))
                headers = {"Accept-Encoding": "identity", "User-Agent": "QQBotAgent-Media/1.0"}
                if host == "i.pximg.net":
                    headers["Referer"] = "https://www.pixiv.net/"
                request_url = url
                options = {}
                if report:
                    report("request", host=host, hop=hop, route="proxy" if proxy else "direct")
                if proxy:
                    origin = URL(url)
                    ip = await _proxy_target(session, host, proxy)
                    request_url = origin.with_host(ip)
                    headers["Host"] = origin.raw_authority
                    options = {"proxy": proxy, "server_hostname": host}
                async with session.get(request_url, allow_redirects=False, headers=headers, **options) as response:
                    mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    if report:
                        report("http_response", host=host, hop=hop, status=response.status, mime=mime[:100])
                    if response.status in (301, 302, 303, 307, 308):
                        if hop == 3:
                            raise MediaError("重定向过多")
                        if not response.headers.get("Location"):
                            raise MediaError("重定向缺少目标")
                        url = urljoin(url, response.headers["Location"])
                        continue
                    if response.status in (429, 567):
                        _paused[host] = time.monotonic() + 60
                    if response.status != 200:
                        raise MediaHTTPError(response.status)
                    if response.headers.get("Content-Encoding", "identity") != "identity":
                        raise MediaError("不接受压缩传输")
                    if response.content_length and response.content_length > max_bytes:
                        raise MediaError("响应超限")
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > max_bytes:
                            raise MediaError("响应超限")
                    return bytes(data), mime, url
    raise MediaError("下载失败")


async def read_source_page(url, blocked_page_hosts=(), *, report=None, site=""):
    """Get a public page and check robots for each redirect origin."""
    from urllib.parse import urlunsplit
    from urllib.robotparser import RobotFileParser

    validate_url(url, blocked_page_hosts)
    policies = {}

    def reporting(kind):
        if report is None:
            return {}
        return {"report": lambda stage, **details: report(stage, kind=kind, **details)}

    async def check_site(target):
        if site:
            host = (urlsplit(target).hostname or "").rstrip(".")
            if host != site and not host.endswith("." + site):
                raise MediaError("来源页跳转到指定网站之外")

    async def robots_check(target):
        await check_site(target)
        parsed = urlsplit(target)
        robots = urlunsplit((parsed.scheme, parsed.netloc, "/robots.txt", "", ""))
        if robots not in policies:
            robot = RobotFileParser()
            try:
                rules, mime, _ = await download(robots, blocked_page_hosts, 256 * 1024, before_request=check_site,
                                                **reporting("robots"))
            except MediaHTTPError as error:
                if error.status not in (404, 410):
                    raise
                robot.parse([])
            else:
                if report and mime in ("text/html", "application/xhtml+xml"):
                    report("robots_html", host=parsed.hostname, bytes=len(rules))
                robot.parse(rules.decode("utf-8", errors="replace").splitlines())
            policies[robots] = robot
        if not policies[robots].can_fetch("QQBotAgent-Media", target):
            raise MediaError("robots denied")

    await robots_check(url)
    return await download(url, blocked_page_hosts, 1024 * 1024, before_request=robots_check, **reporting("page"))


class Candidates(HTMLParser):
    def __init__(self, base, allow_url=None):
        super().__init__()
        self.base = base
        self.allow_url = allow_url
        self.urls = []
        self.descriptions = {}
        self.has_script = False
        self.has_page_markup = False

    @property
    def script_only(self):
        return self.has_script and not self.has_page_markup

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        values = []
        if tag == "script":
            self.has_script = True
        elif tag not in {"html", "head", "body", "meta", "style", "link"}:
            self.has_page_markup = True
        if tag == "meta" and a.get("property") == "og:image":
            values.append(a.get("content", ""))
        if tag == "img":
            values.extend([a.get("src", ""), a.get("data-src", ""), a.get("data-original", "")])
        if tag in ("source", "img"):
            values.extend(item.strip().split()[0] for item in (a.get("srcset") or "").split(",") if item.strip())
        for value in values:
            if not value:
                continue
            try:
                url = urljoin(self.base, value)
            except ValueError:
                continue
            if url not in self.urls and len(self.urls) < 6:
                if self.allow_url is None or self.allow_url(url):
                    self.urls.append(url)
                    self.descriptions[url] = (a.get("alt") or a.get("title") or "")[:300]


_next_request = {}
_paused = {}
