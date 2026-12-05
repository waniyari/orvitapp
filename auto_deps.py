# -*- coding: utf-8 -*-
# ONLY DEV ABIR PRESENTS - Auto-Dependency Checker & Fallback Engine

import asyncio
import importlib
import importlib.util
import json
import mimetypes
import os
import shutil
import ssl
import subprocess
import sys
import types
import urllib.error
import urllib.parse
import urllib.request

_DONE = False

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_INDEX_PATH = os.path.join(CURRENT_DIR, "templates", "index.html")
ROOT_INDEX_PATH = os.path.join(CURRENT_DIR, "index.html")


def _is_termux() -> bool:
    prefix = os.environ.get("PREFIX", "")
    return "com.termux" in prefix or os.path.exists("/data/data/com.termux")


def _has_module(mod_name: str) -> bool:
    try:
        return importlib.util.find_spec(mod_name) is not None
    except Exception:
        try:
            importlib.import_module(mod_name)
            return True
        except Exception:
            return False


def _run_cmd(cmd, timeout=180) -> bool:
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
        return res.returncode == 0
    except Exception:
        return False


def _termux_pkg_install(pkg_names) -> bool:
    if not _is_termux() or not shutil.which("pkg"):
        return False
    pkgs = [p for p in pkg_names if p]
    if not pkgs:
        return False
    return _run_cmd(["pkg", "install", "-y"] + pkgs, timeout=240)


def _pip_install(pip_name: str) -> bool:
    base_cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--prefer-binary", pip_name]
    if _run_cmd(base_cmd, timeout=180):
        return True
    if _run_cmd(base_cmd + ["--break-system-packages"], timeout=180):
        return True
    return False


def _install_urllib3_fallback():
    mod = types.ModuleType("urllib3")
    exceptions_mod = types.ModuleType("urllib3.exceptions")
    util_mod = types.ModuleType("urllib3.util")
    retry_mod = types.ModuleType("urllib3.util.retry")

    class InsecureRequestWarning(Warning):
        pass

    class Retry:
        def __init__(self, *a, **k):
            pass

    exceptions_mod.InsecureRequestWarning = InsecureRequestWarning
    retry_mod.Retry = Retry
    util_mod.retry = retry_mod
    mod.exceptions = exceptions_mod
    mod.util = util_mod
    mod.disable_warnings = lambda *a, **k: None
    sys.modules["urllib3"] = mod
    sys.modules["urllib3.exceptions"] = exceptions_mod
    sys.modules["urllib3.util"] = util_mod
    sys.modules["urllib3.util.retry"] = retry_mod


def _install_google_play_scraper_fallback():
    mod = types.ModuleType("google_play_scraper")
    mod.app = lambda app_id, lang="en", country="us": {
        "version": "1.134.14" if "ffi" in str(app_id) else "1.132.21",
        "appId": app_id,
    }
    sys.modules["google_play_scraper"] = mod


def _install_protobuf_decoder_fallback():
    pkg = types.ModuleType("protobuf_decoder")
    sub = types.ModuleType("protobuf_decoder.protobuf_decoder")

    class _Field:
        def __init__(self, field_id, wire_type, data):
            self.field = field_id
            self.id = field_id
            self.wire_type = wire_type
            self.data = data
            self.value = data

    class _ParsedList(list):
        @property
        def results(self):
            return self

    class Parser:
        def _read_varint(self, buf, off):
            val, shift = 0, 0
            while off < len(buf):
                b = buf[off]
                off += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    return val, off
                shift += 7
                if shift > 64:
                    break
            return None, off

        def parse(self, raw):
            if isinstance(raw, str):
                try:
                    buf = bytes.fromhex(raw)
                except Exception:
                    buf = raw.encode("utf-8", errors="ignore")
            else:
                buf = bytes(raw or b"")
            out, off, n = _ParsedList(), 0, len(buf)
            while off < n:
                tag, off = self._read_varint(buf, off)
                if not tag:
                    break
                fn, wt = tag >> 3, tag & 0x07
                if fn == 0:
                    break
                if wt == 0:
                    v, off = self._read_varint(buf, off)
                    out.append(_Field(fn, "varint", v if v is not None else 0))
                elif wt == 2:
                    ln, off = self._read_varint(buf, off)
                    if ln is None or off + ln > n:
                        break
                    chunk = buf[off:off + ln]
                    off += ln
                    try:
                        s = chunk.decode("utf-8")
                        if s and all(31 < ord(c) < 127 or ord(c) in (9, 10, 13) for c in s):
                            out.append(_Field(fn, "string", s))
                        else:
                            nested = self.parse(chunk)
                            out.append(_Field(fn, "length_delimited", nested) if nested else _Field(fn, "bytes", chunk.hex()))
                    except Exception:
                        nested = self.parse(chunk)
                        out.append(_Field(fn, "length_delimited", nested) if nested else _Field(fn, "bytes", chunk.hex()))
                elif wt == 5:
                    off += 4
                elif wt == 1:
                    off += 8
                else:
                    break
            return out

    sub.Parser = Parser
    pkg.protobuf_decoder = sub
    sys.modules["protobuf_decoder"] = pkg
    sys.modules["protobuf_decoder.protobuf_decoder"] = sub


def _sync_http_request(method, url, headers=None, data=None, params=None, timeout=15.0):
    if params:
        q = urllib.parse.urlencode(params)
        url = f"{url}{'&' if '?' in url else '?'}{q}"
    if isinstance(data, str):
        body = data.encode("utf-8")
    elif isinstance(data, dict):
        body = urllib.parse.urlencode(data).encode("utf-8")
    else:
        body = data
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method.upper())
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=float(timeout or 15.0), context=ctx) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        return e.code, dict(getattr(e, "headers", {}) or {}), raw


def _install_requests_fallback():
    mod = types.ModuleType("requests")
    adapters_mod = types.ModuleType("requests.adapters")

    class _Resp:
        def __init__(self, status, headers, content):
            self.status_code, self.headers, self.content = status, headers, content

        @property
        def text(self):
            return self.content.decode("utf-8", errors="replace")

        def json(self):
            return json.loads(self.text)

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class Session:
        def __init__(self):
            self.verify = False
            self.headers = {}

        def mount(self, *a, **k):
            pass

        def request(self, method, url, headers=None, data=None, json=None, params=None, timeout=15, **kw):
            h = dict(self.headers)
            if headers:
                h.update(headers)
            if json is not None and data is None:
                data = json.dumps(json, separators=(",", ":")).encode("utf-8")
                h.setdefault("Content-Type", "application/json")
            st, rh, raw = _sync_http_request(method, url, headers=h, data=data, params=params, timeout=timeout)
            return _Resp(st, rh, raw)

        def get(self, url, **kw):
            return self.request("GET", url, **kw)

        def post(self, url, **kw):
            return self.request("POST", url, **kw)

        def head(self, url, **kw):
            return self.request("HEAD", url, **kw)

        def close(self):
            pass

    class HTTPAdapter:
        def __init__(self, *a, **k):
            pass

    adapters_mod.HTTPAdapter = HTTPAdapter
    mod.Session = Session
    mod.get = lambda url, **kw: Session().get(url, **kw)
    mod.post = lambda url, **kw: Session().post(url, **kw)
    mod.adapters = adapters_mod
    sys.modules["requests"] = mod
    sys.modules["requests.adapters"] = adapters_mod


def _install_httpx_fallback():
    mod = types.ModuleType("httpx")

    class Limits:
        def __init__(self, *a, **k):
            pass

    class _Resp:
        def __init__(self, status, headers, content):
            self.status_code, self.headers, self.content = status, headers, content

        @property
        def text(self):
            return self.content.decode("utf-8", errors="replace")

        def json(self):
            return json.loads(self.text)

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class AsyncClient:
        def __init__(self, timeout=15.0, verify=False, limits=None, **kw):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def _req(self, method, url, headers=None, data=None, content=None, params=None, timeout=None):
            body = content if content is not None else data
            t = timeout if timeout is not None else self.timeout
            st, rh, raw = await asyncio.to_thread(_sync_http_request, method, url, headers, body, params, t)
            return _Resp(st, rh, raw)

        async def get(self, url, **kw):
            return await self._req("GET", url, **kw)

        async def post(self, url, **kw):
            return await self._req("POST", url, **kw)

        async def head(self, url, **kw):
            return await self._req("HEAD", url, **kw)

    mod.Limits = Limits
    mod.AsyncClient = AsyncClient
    mod.get = lambda url, params=None, headers=None, timeout=15.0, verify=False, **kw: _Resp(*_sync_http_request("GET", url, headers=headers, params=params, timeout=timeout))
    sys.modules["httpx"] = mod


def _install_aiohttp_fallback():
    mod = types.ModuleType("aiohttp")
    web = types.ModuleType("aiohttp.web")

    class ClientTimeout:
        def __init__(self, total=15.0, connect=None, sock_read=None):
            self.total = total or 15.0

    class _ClientResponse:
        def __init__(self, status, headers, raw):
            self.status, self.headers, self._raw = status, headers, raw

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def read(self):
            return self._raw

        async def text(self):
            return self._raw.decode("utf-8", errors="replace")

        async def json(self, content_type=None):
            return json.loads(await self.text())

    class ClientSession:
        def __init__(self, timeout=None, **kw):
            self._timeout = getattr(timeout, "total", 15.0) if timeout else 15.0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        def _do(self, method, url, headers=None, data=None, params=None, timeout=None, **kw):
            t = getattr(timeout, "total", timeout) if timeout else self._timeout

            class _Ctx:
                async def __aenter__(_s):
                    st, rh, raw = await asyncio.to_thread(_sync_http_request, method, url, headers, data, params, t)
                    return _ClientResponse(st, rh, raw)

                async def __aexit__(_s, *a):
                    pass

            return _Ctx()

        def get(self, url, **kw):
            return self._do("GET", url, **kw)

        def post(self, url, **kw):
            return self._do("POST", url, **kw)

    class Response:
        def __init__(self, text="", body=None, status=200, content_type="text/plain", charset="utf-8"):
            self.status, self.content_type, self.charset = status, content_type, charset
            self.body = body if body is not None else (text.encode(charset or "utf-8") if isinstance(text, str) else text)
            ct = content_type if "charset=" in content_type else f"{content_type}; charset={charset}"
            self.headers = {"Content-Type": ct}
            self._cookies = []

        def set_cookie(self, name, value, max_age=None, httponly=True, samesite=None):
            c = f"{name}={value}; Path=/"
            if max_age is not None:
                c += f"; Max-Age={max_age}"
            if httponly:
                c += "; HttpOnly"
            self._cookies.append(c)

        def del_cookie(self, name):
            self._cookies.append(f"{name}=; Path=/; Max-Age=0")

    def json_response(data, status=200):
        return Response(text=json.dumps(data, default=str, ensure_ascii=False), status=status, content_type="application/json")

    class _RelURL:
        def __init__(self, path, query):
            self.path, self.query = path, query

    class Request:
        def __init__(self, method, path, query, headers, cookies, body_bytes):
            self.method, self.path, self.rel_url = method, path, _RelURL(path, query)
            self.headers, self.cookies, self._body = headers, cookies, body_bytes

        async def json(self):
            return json.loads(self._body.decode("utf-8") or "{}")

        async def text(self):
            return self._body.decode("utf-8", errors="replace")

    class _Router:
        def __init__(self):
            self.routes, self.statics = {}, []

        def add_get(self, path, handler):
            self.routes[("GET", path)] = handler
            self.routes[("HEAD", path)] = handler

        def add_post(self, path, handler):
            self.routes[("POST", path)] = handler

        def add_static(self, prefix, directory, name=None):
            self.statics.append((prefix, directory))

    class Application:
        def __init__(self):
            self.router = _Router()
            self.on_startup = []
            self.on_cleanup = []

    async def _handle_http_client(app, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
            lines = head.decode("latin1").split("\r\n")
            if not lines or len(lines[0].split(" ")) < 2:
                return
            parts = lines[0].split(" ")
            method, raw_target = parts[0].upper(), parts[1]
            parsed = urllib.parse.urlsplit(raw_target)
            query = dict(urllib.parse.parse_qsl(parsed.query))
            path = urllib.parse.unquote(parsed.path)
            hdrs = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()
            clen = int(hdrs.get("content-length", "0") or 0)
            body = await reader.readexactly(clen) if clen > 0 else b""
            cookies = {}
            for item in hdrs.get("cookie", "").split(";"):
                if "=" in item:
                    ck, cv = item.strip().split("=", 1)
                    cookies[ck] = cv
            req = Request(method, path, query, hdrs, cookies, body)
            handler = app.router.routes.get((method, path))
            if handler:
                resp = await handler(req)
            else:
                resp = None
                for prefix, directory in app.router.statics:
                    if path.startswith(prefix):
                        rel_path = path[len(prefix):].lstrip("/") or "index.html"
                        fp = os.path.join(directory, rel_path)
                        if os.path.abspath(fp).startswith(os.path.abspath(directory)) and os.path.isfile(fp):
                            with open(fp, "rb") as f:
                                resp = Response(body=f.read(), content_type=mimetypes.guess_type(fp)[0] or "application/octet-stream")
                            break
                if resp is None and path in ("/", "/index.html"):
                    for p in (TEMPLATES_INDEX_PATH, ROOT_INDEX_PATH):
                        if os.path.isfile(p):
                            with open(p, "rb") as f:
                                resp = Response(body=f.read(), content_type="text/html")
                            break
                if resp is None:
                    resp = Response(text="404 Not Found", status=404)
            out_body = b"" if method == "HEAD" else resp.body
            out = [f"HTTP/1.1 {resp.status} OK", f"Content-Length: {len(resp.body)}", "Connection: close"]
            for hk, hv in resp.headers.items():
                out.append(f"{hk}: {hv}")
            for ck in resp._cookies:
                out.append(f"Set-Cookie: {ck}")
            writer.write(("\r\n".join(out) + "\r\n\r\n").encode("latin1") + out_body)
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    class AppRunner:
        def __init__(self, app):
            self.app, self._server = app, None

        async def setup(self):
            for cb in getattr(self.app, "on_startup", []):
                await cb(self.app)

        async def cleanup(self):
            if self._server:
                self._server.close()

    class TCPSite:
        def __init__(self, runner, host="0.0.0.0", port=20000):
            self.runner, self.host, self.port = runner, host, int(port)

        async def start(self):
            self.runner._server = await asyncio.start_server(lambda r, w: _handle_http_client(self.runner.app, r, w), self.host, self.port)

    async def _run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 20000)), print=None):
        runner = AppRunner(app)
        await runner.setup()
        site = TCPSite(runner, host, port)
        await site.start()
        async with runner._server:
            await runner._server.serve_forever()

    web.Application, web.Response, web.json_response = Application, Response, json_response
    web.AppRunner, web.TCPSite, web.run_app = AppRunner, TCPSite, _run_app
    mod.ClientSession, mod.ClientTimeout, mod.web = ClientSession, ClientTimeout, web
    sys.modules["aiohttp"] = mod
    sys.modules["aiohttp.web"] = web


def ensure_all_modules():
    global _DONE
    if _DONE:
        return
    _DONE = True

    modules = [
        ("urllib3", "urllib3", ["python-urllib3"], _install_urllib3_fallback),
        ("requests", "requests", ["python-requests"], _install_requests_fallback),
        ("httpx", "httpx", [], _install_httpx_fallback),
        ("aiohttp", "aiohttp", ["python-aiohttp"], _install_aiohttp_fallback),
        ("Crypto", "pycryptodome", ["python-pycryptodome", "python-cryptography"], None),
        ("google.protobuf", "protobuf", ["python-protobuf"], None),
        ("protobuf_decoder", "protobuf-decoder", [], _install_protobuf_decoder_fallback),
        ("google_play_scraper", "google-play-scraper", [], _install_google_play_scraper_fallback),
        ("colorama", "colorama", [], None),
    ]

    missing = [m for m in modules if not _has_module(m[0])]
    if not missing:
        return

    print("\n  [ABIR AUTO-SETUP] Checking & installing missing modules...", flush=True)
    if _is_termux():
        t_pkgs = [p for _, _, tp, _ in missing for p in tp]
        if t_pkgs:
            _termux_pkg_install(list(dict.fromkeys(t_pkgs)))

    for import_name, pip_name, _, fallback_fn in missing:
        if _has_module(import_name):
            continue
        if _pip_install(pip_name) and _has_module(import_name):
            continue
        if import_name == "Crypto" and _pip_install("pycryptodomex"):
            try:
                import Cryptodome
                sys.modules["Crypto"] = Cryptodome
                continue
            except Exception:
                pass
        if fallback_fn is not None:
            fallback_fn()
            print(f"  [BYPASS] {pip_name} fallback activated", flush=True)


ensure_all_modules()