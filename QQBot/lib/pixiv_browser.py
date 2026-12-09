"""Read-only Pixiv AJAX fallback in an isolated ruyiPage session."""
import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlencode, urlsplit

ORIGIN = "https://www.pixiv.net"
MAX_BYTES = 2 * 1024 * 1024
# The worker wraps the response in JSON, which can expand control characters.
_MAX_LINE = MAX_BYTES * 6 + 1024
_PATH = re.compile(r"/ajax/(?:search/artworks/[^/]+|illust/[0-9]{1,16})")
_CHALLENGE = (
    "just a moment", "checking your browser", "verify you are human",
    "verify you are a human", "challenge-platform", "enable javascript and cookies",
)
_SNAPSHOT = r"""(() => ({
    url: location.href,
    challenged: !!document.querySelector(
        '#challenge-form, script[src*="/cdn-cgi/challenge-platform/"]'
    ),
    title: document.title,
    text: document.body?.textContent?.slice(0, 2097153) ?? ''
}))()"""


class BrowserError(Exception):
    """Stable failure code safe to report without browser or session data."""


def enabled():
    engine = os.environ.get("PIXIV_BROWSER", os.environ.get("WEB_FETCH_BROWSER", ""))
    return engine.strip().lower() == "ruyipage"


class Session:
    """Start at most one worker per search, when HTTP reports a challenge."""

    def __init__(self, cookie, proxy):
        self._config = {"cookie": cookie, "proxy": str(proxy or "")}
        self._lock = asyncio.Lock()
        self._resources = contextlib.AsyncExitStack()
        self._process = None
        self._reader = asyncio.StreamReader(limit=_MAX_LINE)
        self._failure = ""
        self.active = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self._resources.aclose()

    async def _start(self):
        from lib.browser_fetch import _sem, resolve_python

        xvfb = shutil.which("xvfb-run")
        if not xvfb:
            raise BrowserError("browser_unavailable")
        await self._resources.enter_async_context(_sem())
        profile = self._resources.enter_context(tempfile.TemporaryDirectory(prefix="pixiv_browser_"))
        env = os.environ.copy()
        env.pop("PIXIV_PHPSESSID", None)
        # xvfb-run merges stderr into stdout. Give the worker a separate result pipe.
        read_fd, write_fd = os.pipe()
        read_pipe = self._resources.enter_context(os.fdopen(read_fd, "rb"))
        try:
            loop = asyncio.get_running_loop()
            transport, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(self._reader), read_pipe,
            )
            self._resources.callback(transport.close)
            self._process = await asyncio.create_subprocess_exec(
                xvfb, "-a", resolve_python(), "-B", os.path.abspath(__file__), str(write_fd),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
                pass_fds=(write_fd,), env=env,
            )
        finally:
            os.close(write_fd)
        self._resources.push_async_callback(self._stop)
        await self._send(self._config | {"profile": profile})

    async def _stop(self):
        process = self._process
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()

    async def _send(self, value):
        self._process.stdin.write(json.dumps(value).encode() + b"\n")
        await self._process.stdin.drain()

    async def get(self, path, params):
        async with self._lock:
            if self._failure:
                raise BrowserError(self._failure)
            try:
                async with asyncio.timeout(20):
                    if self._process is None:
                        await self._start()
                    await self._send({"path": path, "query": urlencode(params)})
                    response = json.loads(await self._reader.readline())
            except (ValueError, OSError, TimeoutError) as exc:
                self._failure = "browser_timeout" if isinstance(exc, TimeoutError) else "browser_unavailable"
                raise BrowserError(self._failure) from exc
            if "error" in response:
                code = response["error"]
                if code in {"browser_unavailable", "browser_challenge", "browser_timeout",
                            "browser_network", "login_required"}:
                    self._failure = code
                raise BrowserError(code)
            self.active = True
            return response["text"]


def _launch(config):
    from ruyipage import FirefoxOptions, FirefoxPage, resolve_firefox_path

    binary = resolve_firefox_path()
    if not binary:
        raise BrowserError("browser_unavailable")
    options = FirefoxOptions()
    options.set_browser_path(binary)
    options.set_profile(config["profile"])
    options.set_random_port(True)
    options.enable_marionette(False)
    options.set_timeouts(page_load=6, script=3)
    options.set_pref("devtools.jsonview.enabled", False)
    options.set_pref("network.http.http3.enabled", False)
    if config["proxy"]:
        options.set_proxy(config["proxy"])
        options.set_pref("network.proxy.failover_direct", False)
    return FirefoxPage(options)


def _request(page, request):
    path, query = request["path"], request["query"]
    if (not _PATH.fullmatch(path) or any(c in path for c in "?#\\")
            or path.rsplit("/", 1)[-1] in {".", ".."}):
        raise BrowserError("invalid_response")
    url = ORIGIN + path + "?" + query
    expected = urlsplit(url)
    expected_params = parse_qs(query, keep_blank_values=True)
    page.get(url, wait="interactive", timeout=6)
    deadline = time.monotonic() + 6
    failure = "browser_timeout"
    while True:
        current = urlsplit(page.url)
        if current.scheme == "about":
            if current.path not in {"blank", "newtab", "home"}:
                raise BrowserError("browser_network")
        elif current.scheme == "https" and current.netloc == "accounts.pixiv.net":
            raise BrowserError("login_required")
        elif current[:3] != expected[:3]:
            raise BrowserError("invalid_response")
        else:
            snapshot = page.run_js(_SNAPSHOT, timeout=3)
            # The page may have refreshed between checking the URL and reading it.
            if isinstance(snapshot, dict) and urlsplit(snapshot["url"]) == current:
                body = snapshot["text"]
                if body.lstrip().startswith("{"):
                    actual_params = parse_qs(current.query, keep_blank_values=True)
                    if any(actual_params.get(key) != values for key, values in expected_params.items()):
                        raise BrowserError("invalid_response")
                    if len(body.encode("utf-8")) > MAX_BYTES:
                        raise BrowserError("response_too_large")
                    return {"text": body}
                title_and_text = f"{snapshot['title']} {body[:4096]}".lower()
                challenge = snapshot["challenged"] or any(marker in title_and_text for marker in _CHALLENGE)
                failure = "browser_challenge" if challenge else "invalid_response"
        if time.monotonic() >= deadline:
            raise BrowserError(failure)
        time.sleep(0.25)


def _serve(out):
    page = None
    try:
        config = json.loads(sys.stdin.readline())
        page = _launch(config)
        if config["cookie"]:
            page.set_cookies({
                "name": "PHPSESSID", "value": config["cookie"], "domain": "www.pixiv.net",
                "path": "/", "secure": True, "httpOnly": True,
            })
        for line in sys.stdin:
            try:
                response = _request(page, json.loads(line))
            except BrowserError as exc:
                response = {"error": str(exc)}
            except Exception:
                response = {"error": "browser_unavailable"}
            print(json.dumps(response), file=out, flush=True)
    except (ValueError, OSError, ImportError, RuntimeError, BrowserError):
        print('{"error":"browser_unavailable"}', file=out, flush=True)
    finally:
        if page is not None:
            page.quit(timeout=2, force=True)


if __name__ == "__main__":
    result_fd = int(sys.argv[1])
    os.set_inheritable(result_fd, False)
    with os.fdopen(result_fd, "w", encoding="utf-8") as result:
        _serve(result)
