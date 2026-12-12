"""aiohttp reverse proxy mirroring desktop/nginx/nginx.conf.template and docker-entrypoint.sh."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import WSMsgType, web
from multidict import CIMultiDict

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_NGINX_TEMPLATE = REPO_ROOT / "desktop" / "nginx" / "nginx.conf.template"
DEFAULT_STATIC_DIR = REPO_ROOT / "desktop" / "build" / "web"

_API_LOCATION_RE = re.compile(
    r"location\s+~\s+(\S+)\s*\{[^}]*proxy_pass\s+http://proxy_backend\s*;",
    re.DOTALL,
)

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)


def parse_nginx_api_regex(template_path: Path | None = None) -> re.Pattern[str]:
    """Parse the API location regex directly from ``desktop/nginx/nginx.conf.template``.

    Raises ``FileNotFoundError`` if the template is missing and ``ValueError`` if the
    API ``location ~`` block proxying to ``http://proxy_backend`` cannot be parsed.
    """
    path = Path(template_path) if template_path is not None else DEFAULT_NGINX_TEMPLATE
    if not path.is_file():
        raise FileNotFoundError(f"nginx template not found: {path}")

    content = path.read_text(encoding="utf-8")
    match = _API_LOCATION_RE.search(content)
    if match is None:
        raise ValueError(
            f"Could not parse API `location ~ <regex> {{ ... proxy_pass http://proxy_backend; }}` "
            f"block from {path}"
        )
    try:
        return re.compile(match.group(1))
    except re.error as exc:
        raise ValueError(
            f"Invalid API location regex {match.group(1)!r} in {path}: {exc}"
        ) from exc


def _filter_headers(
    headers: Any,
    *,
    extra_skip: set[str] | None = None,
    preserve_host: bool = False,
    preserve_content_length: bool = False,
) -> CIMultiDict[str]:
    """Filter hop-by-hop headers while preserving multi-valued headers."""
    skip = set(_HOP_BY_HOP_HEADERS)
    if preserve_host:
        skip.discard("host")
    if preserve_content_length:
        skip.discard("content-length")
    if extra_skip:
        skip.update(h.lower() for h in extra_skip)

    # Honour RFC 7230 Connection header tokens (there may be multiple Connection headers)
    if hasattr(headers, "getall"):
        conn_vals = headers.getall("Connection", [])
    else:
        raw_conn = headers.get("Connection", "")
        conn_vals = [raw_conn] if raw_conn else []
    for conn_val in conn_vals:
        for token in conn_val.split(","):
            tok = token.strip().lower()
            if tok:
                skip.add(tok)

    filtered: CIMultiDict[str] = CIMultiDict()
    for k, v in headers.items():
        if k.lower() not in skip:
            filtered.add(k, v)
    return filtered


def _build_upstream_headers(
    request: web.Request, *, extra_skip: set[str] | None = None
) -> CIMultiDict[str]:
    """Build upstream request headers matching nginx.conf.template forwarding rules."""
    headers = _filter_headers(request.headers, extra_skip=extra_skip, preserve_host=True)
    if "Host" not in headers and request.host:
        headers["Host"] = request.host

    remote = request.remote or ""
    if remote:
        headers["X-Real-IP"] = remote
        existing_xff = ", ".join(request.headers.getall("X-Forwarded-For", []))
        headers["X-Forwarded-For"] = f"{existing_xff}, {remote}" if existing_xff else remote

    headers["X-Forwarded-Proto"] = request.scheme
    return headers


def _encode_close_reason(extra: Any) -> bytes:
    if isinstance(extra, bytes):
        return extra
    if isinstance(extra, str):
        return extra.encode("utf-8")
    return b""


class SrpWebProxyServer:
    """Async/threaded aiohttp reverse proxy matching the production nginx web container.

    Supports:
    - All 17 SOME/IP service HTTP prefixes + ``/save`` parsed from ``nginx.conf.template``
    - ``/socket.io/`` HTTP long-polling AND bidirectional WebSocket upgrades
    - ``/config.json`` returning ``{"adminPassword": "<configured_password>"}``
    - Static file serving from ``desktop/build/web`` with SPA fallback to ``index.html``
    """

    def __init__(
        self,
        backend_base_url: str,
        static_dir: Path | None = None,
        admin_password: str = "srp-admin",
        host: str = "127.0.0.1",
        port: int = 0,
        nginx_template_path: Path | None = None,
    ) -> None:
        self.backend_base_url = backend_base_url.rstrip("/")
        self.static_dir = (
            Path(static_dir).resolve() if static_dir is not None else DEFAULT_STATIC_DIR.resolve()
        )
        self.admin_password = admin_password
        self.host = host
        self._requested_port = port
        self.port: int = port
        self.api_regex = parse_nginx_api_regex(nginx_template_path)

        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._client_session: aiohttp.ClientSession | None = None
        self._active_websockets: set[web.WebSocketResponse] = set()
        self._active_upstream_websockets: set[aiohttp.ClientWebSocketResponse] = set()

        # Threaded sync lifecycle state
        self._thread: threading.Thread | None = None
        self._thread_loop: asyncio.AbstractEventLoop | None = None
        self._thread_stop_event: asyncio.Event | None = None
        self._stop_requested = threading.Event()

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _upstream_http_url(self, request: web.Request) -> str:
        return f"{self.backend_base_url}{request.raw_path}"

    def _upstream_ws_url(self, request: web.Request) -> str:
        if self.backend_base_url.startswith("https://"):
            ws_base = "wss://" + self.backend_base_url[len("https://") :]
        elif self.backend_base_url.startswith("http://"):
            ws_base = "ws://" + self.backend_base_url[len("http://") :]
        else:
            ws_base = self.backend_base_url
        return f"{ws_base}{request.raw_path}"

    async def _proxy_http(self, request: web.Request) -> web.StreamResponse:
        assert self._client_session is not None
        upstream_url = self._upstream_http_url(request)
        req_headers = _build_upstream_headers(request)
        body = b"" if request.method == "HEAD" else await request.read()

        try:
            async with self._client_session.request(
                method=request.method,
                url=upstream_url,
                headers=req_headers,
                data=body if body else None,
                allow_redirects=False,
            ) as upstream_resp:
                if request.method == "HEAD":
                    resp_headers = _filter_headers(
                        upstream_resp.headers, preserve_content_length=True
                    )
                    resp = web.StreamResponse(
                        status=upstream_resp.status,
                        headers=resp_headers,
                    )
                    await resp.prepare(request)
                    await resp.write_eof()
                    return resp

                resp_body = await upstream_resp.read()
                resp_headers = _filter_headers(upstream_resp.headers)
                return web.Response(
                    status=upstream_resp.status,
                    headers=resp_headers,
                    body=resp_body,
                )
        except aiohttp.ClientError as exc:
            raise web.HTTPBadGateway(text=f"Upstream HTTP error: {exc}") from exc

    async def _proxy_websocket(self, request: web.Request) -> web.WebSocketResponse:
        assert self._client_session is not None
        raw_protocols = request.headers.get("Sec-WebSocket-Protocol", "")
        protocols = tuple(p.strip() for p in raw_protocols.split(",") if p.strip())

        ws_headers = _build_upstream_headers(
            request,
            extra_skip={
                "sec-websocket-key",
                "sec-websocket-version",
                "sec-websocket-extensions",
                "sec-websocket-protocol",
            },
        )
        upstream_url = self._upstream_ws_url(request)

        try:
            upstream_ws = await self._client_session.ws_connect(
                upstream_url,
                headers=ws_headers,
                protocols=protocols,
                autoping=True,
                heartbeat=None,
            )
        except aiohttp.ClientError as exc:
            raise web.HTTPBadGateway(text=f"Upstream WebSocket error: {exc}") from exc

        self._active_upstream_websockets.add(upstream_ws)
        downstream_ws: web.WebSocketResponse | None = None

        try:
            selected_protocols = (upstream_ws.protocol,) if upstream_ws.protocol else ()
            downstream_ws = web.WebSocketResponse(protocols=selected_protocols, autoping=True)
            await downstream_ws.prepare(request)
            self._active_websockets.add(downstream_ws)

            async def _client_to_upstream() -> None:
                assert downstream_ws is not None
                while True:
                    msg = await downstream_ws.receive()
                    if msg.type == WSMsgType.TEXT:
                        await upstream_ws.send_str(msg.data)
                    elif msg.type == WSMsgType.BINARY:
                        await upstream_ws.send_bytes(msg.data)
                    elif msg.type == WSMsgType.CLOSE:
                        if not upstream_ws.closed:
                            code = msg.data or downstream_ws.close_code or aiohttp.WSCloseCode.OK
                            await upstream_ws.close(
                                code=code,
                                message=_encode_close_reason(msg.extra),
                            )
                        break
                    elif msg.type in (WSMsgType.CLOSING, WSMsgType.CLOSED):
                        if not upstream_ws.closed:
                            await upstream_ws.close(
                                code=downstream_ws.close_code or aiohttp.WSCloseCode.OK
                            )
                        break
                    elif msg.type == WSMsgType.ERROR:
                        logger.debug(
                            "Downstream WebSocket error on %s: %s",
                            request.path,
                            downstream_ws.exception(),
                        )
                        break

            async def _upstream_to_client() -> None:
                assert downstream_ws is not None
                while True:
                    msg = await upstream_ws.receive()
                    if msg.type == WSMsgType.TEXT:
                        await downstream_ws.send_str(msg.data)
                    elif msg.type == WSMsgType.BINARY:
                        await downstream_ws.send_bytes(msg.data)
                    elif msg.type == WSMsgType.CLOSE:
                        if not downstream_ws.closed:
                            code = msg.data or upstream_ws.close_code or aiohttp.WSCloseCode.OK
                            await downstream_ws.close(
                                code=code,
                                message=_encode_close_reason(msg.extra),
                            )
                        break
                    elif msg.type in (WSMsgType.CLOSING, WSMsgType.CLOSED):
                        if not downstream_ws.closed:
                            await downstream_ws.close(
                                code=upstream_ws.close_code or aiohttp.WSCloseCode.OK
                            )
                        break
                    elif msg.type == WSMsgType.ERROR:
                        logger.debug(
                            "Upstream WebSocket error on %s: %s",
                            request.path,
                            upstream_ws.exception(),
                        )
                        break

            c2u = asyncio.create_task(_client_to_upstream())
            u2c = asyncio.create_task(_upstream_to_client())
            try:
                done, pending = await asyncio.wait(
                    {c2u, u2c}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                for task in pending:
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        logger.debug("WebSocket relay pending task error: %s", exc)
                for task in done:
                    try:
                        task.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        logger.debug("WebSocket relay task error: %s", exc)
            finally:
                for task in (c2u, u2c):
                    if not task.done():
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await task
        finally:
            self._active_upstream_websockets.discard(upstream_ws)
            if downstream_ws is not None:
                self._active_websockets.discard(downstream_ws)
            if not upstream_ws.closed:
                with contextlib.suppress(Exception):
                    await upstream_ws.close()
            if downstream_ws is not None and not downstream_ws.closed:
                with contextlib.suppress(Exception):
                    await downstream_ws.close()

        return downstream_ws

    def _serve_static(self, request: web.Request) -> web.StreamResponse:
        if request.method not in ("GET", "HEAD"):
            raise web.HTTPMethodNotAllowed(request.method, ["GET", "HEAD"])

        rel_path = request.path.lstrip("/")
        static_root = self.static_dir

        if rel_path:
            candidate = (static_root / rel_path).resolve()
            if not candidate.is_relative_to(static_root):
                raise web.HTTPForbidden()
            if candidate.is_file():
                return web.FileResponse(candidate)
            if candidate.is_dir():
                dir_index = candidate / "index.html"
                if dir_index.is_file():
                    return web.FileResponse(dir_index)

        index_html = static_root / "index.html"
        if index_html.is_file():
            return web.FileResponse(index_html)
        raise web.HTTPNotFound(text=f"Static file not found: {request.path}")

    async def _handle_request(self, request: web.Request) -> web.StreamResponse:
        path = request.path

        if path == "/config.json" and request.method in ("GET", "HEAD"):
            return web.json_response({"adminPassword": self.admin_password})

        is_ws_upgrade = request.headers.get("Upgrade", "").lower() == "websocket"

        if path.startswith("/socket.io/"):
            if is_ws_upgrade:
                return await self._proxy_websocket(request)
            return await self._proxy_http(request)

        if self.api_regex.match(path):
            if is_ws_upgrade:
                return await self._proxy_websocket(request)
            return await self._proxy_http(request)

        return self._serve_static(request)

    async def astart(self) -> SrpWebProxyServer:
        """Start the aiohttp reverse proxy on the current asyncio event loop."""
        if self._runner is not None:
            return self

        try:
            self._client_session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=0),
                cookie_jar=aiohttp.DummyCookieJar(),
                timeout=aiohttp.ClientTimeout(total=None),
                auto_decompress=False,
            )
            self._app = web.Application()
            self._app.router.add_route("*", "/{path_info:.*}", self._handle_request)

            self._runner = web.AppRunner(
                self._app, access_log=None, shutdown_timeout=1.0
            )
            await self._runner.setup()
            self._site = web.TCPSite(
                self._runner, host=self.host, port=self._requested_port
            )
            await self._site.start()

            server = self._site._server
            if server is not None and getattr(server, "sockets", None):
                self.port = int(server.sockets[0].getsockname()[1])

            return self
        except BaseException:
            await self.astop()
            raise

    async def astop(self) -> None:
        """Stop the aiohttp reverse proxy started via :meth:`astart`.

        Shutdown order:
        1. Stop listening site so no new requests arrive.
        2. Close all active client and upstream WebSocket connections.
        3. Run ``runner.cleanup()`` to finalize in-flight handlers.
        4. Close ``ClientSession`` last so handlers' ``finally`` blocks can close cleanly.
        """
        if self._site is not None:
            with contextlib.suppress(Exception):
                await self._site.stop()
            self._site = None

        for ws in list(self._active_websockets):
            with contextlib.suppress(Exception):
                await ws.close(code=aiohttp.WSCloseCode.GOING_AWAY)
        self._active_websockets.clear()

        for uws in list(self._active_upstream_websockets):
            with contextlib.suppress(Exception):
                await uws.close(code=aiohttp.WSCloseCode.GOING_AWAY)
        self._active_upstream_websockets.clear()

        if self._runner is not None:
            with contextlib.suppress(Exception):
                await self._runner.cleanup()
            self._runner = None

        if self._client_session is not None:
            with contextlib.suppress(Exception):
                await self._client_session.close()
            self._client_session = None

        self._app = None

    def start(self) -> SrpWebProxyServer:
        """Start the reverse proxy in a dedicated background thread with its own event loop."""
        if self._thread is not None and self._thread.is_alive():
            return self

        self._stop_requested.clear()
        ready = threading.Event()
        startup_error: list[BaseException] = []

        def _thread_main() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._thread_loop = loop
            stop_event = asyncio.Event()
            self._thread_stop_event = stop_event

            async def _serve() -> None:
                try:
                    await self.astart()
                except BaseException as exc:
                    startup_error.append(exc)
                    ready.set()
                    return
                ready.set()
                if self._stop_requested.is_set():
                    stop_event.set()
                await stop_event.wait()
                await self.astop()

            try:
                loop.run_until_complete(_serve())
            finally:
                loop.close()
                self._thread_loop = None
                self._thread_stop_event = None

        self._thread = threading.Thread(
            target=_thread_main, name="srp-web-proxy", daemon=True
        )
        self._thread.start()
        ready.wait(timeout=10.0)
        if startup_error:
            self.stop()
            raise startup_error[0]
        if not ready.is_set():
            self.stop()
            raise TimeoutError("Timed out starting SrpWebProxyServer background thread")
        return self

    def stop(self) -> None:
        """Stop the threaded reverse proxy cleanly."""
        self._stop_requested.set()
        loop = self._thread_loop
        stop_event = self._thread_stop_event
        thread = self._thread
        if loop is not None and stop_event is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(stop_event.set)
        if thread is not None:
            thread.join(timeout=10.0)
        self._thread = None

    def __enter__(self) -> SrpWebProxyServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    async def __aenter__(self) -> SrpWebProxyServer:
        return await self.astart()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.astop()
