"""SSRF-hardened aiohttp connector/resolver, manual redirect wrapper, and local egress proxy."""

import asyncio
import ipaddress
import logging
import os
import socket
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urljoin, urlparse

import aiohttp
from aiohttp.resolver import DefaultResolver

from media.state import DEFAULT_USER_AGENT
from media.urls import BLOCKED_HOST_SUFFIXES, is_public_ip, validate_public_url

logger = logging.getLogger("caim.network")

REDIRECT_STATUSES = (301, 302, 303, 307, 308)
MAX_PROXY_HEADER_BYTES = 64 * 1024
PROXY_HEADER_TIMEOUT = 15.0
PROXY_CONNECT_TIMEOUT = 15.0

YTDLP_SAFE_ARGS: tuple[str, ...] = ("--ies", "default,-generic")


class SSRFBlockedError(aiohttp.ClientError):
    """Raised when an outbound request or redirect targets a non-public host or IP."""


def _is_blocked_hostname(host: str) -> bool:
    cleaned = (host or "").strip().lower().rstrip(".")
    if not cleaned:
        return True
    if cleaned == "localhost" or cleaned.endswith(BLOCKED_HOST_SUFFIXES):
        return True
    return False


class SafePublicResolver(DefaultResolver):
    """Async DNS resolver that rejects any hostname resolving to a non-public IP address."""

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: int = socket.AF_UNSPEC,
    ) -> list[dict[str, Any]]:
        if _is_blocked_hostname(host):
            raise SSRFBlockedError(f"Blocked non-public hostname: {host!r}")

        results = await super().resolve(host, port, family=family)
        if not results:
            raise SSRFBlockedError(f"Hostname resolved to no addresses: {host!r}")

        for entry in results:
            resolved_ip = str(entry.get("host") or "")
            if not is_public_ip(resolved_ip):
                raise SSRFBlockedError(
                    f"Blocked non-public resolved IP {resolved_ip!r} for host {host!r}"
                )
        return results


class SafePublicTCPConnector(aiohttp.TCPConnector):
    """TCPConnector that enforces public-IP checks on both IP literals and resolved hostnames."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("resolver", SafePublicResolver())
        super().__init__(*args, **kwargs)

    async def _resolve_host(
        self, host: str, port: int, traces: Any = None
    ) -> list[dict[str, Any]]:
        clean_host = (host or "").strip().strip("[]").rstrip(".")
        if _is_blocked_hostname(clean_host):
            raise SSRFBlockedError(f"Blocked non-public hostname: {host!r}")

        # aiohttp.TCPConnector._resolve_host bypasses self._resolver for IP literals.
        try:
            ipaddress.ip_address(clean_host.split("%", 1)[0])
        except ValueError:
            pass
        else:
            if not is_public_ip(clean_host):
                raise SSRFBlockedError(f"Blocked non-public IP literal: {host!r}")

        addrs = await super()._resolve_host(host, port, traces=traces)
        for entry in addrs:
            resolved_ip = str(entry.get("host") or "")
            if not is_public_ip(resolved_ip):
                raise SSRFBlockedError(
                    f"Blocked non-public resolved IP {resolved_ip!r} for host {host!r}"
                )
        return addrs


def create_safe_http_session(
    *, headers: dict[str, str] | None = None
) -> aiohttp.ClientSession:
    """Creates an aiohttp ClientSession backed by SafePublicTCPConnector."""
    return aiohttp.ClientSession(
        connector=SafePublicTCPConnector(),
        headers=headers if headers is not None else {"User-Agent": DEFAULT_USER_AGENT},
    )


def _get_location_header(headers: Any) -> str | None:
    if not headers:
        return None
    loc = headers.get("Location") or headers.get("location")
    if loc:
        return str(loc)
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == "location" and v:
                return str(v)
    return None


@asynccontextmanager
async def safe_request(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    max_redirects: int = 8,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    timeout: aiohttp.ClientTimeout | None = None,
    **kwargs: Any,
):
    """Performs an HTTP request while validating every redirect hop before dialing it."""
    if not await validate_public_url(url):
        raise SSRFBlockedError(f"Blocked non-public URL: {url}")

    current_url = url
    req_method = method.upper()
    req_headers = dict(headers) if headers is not None else None
    req_cookies = dict(cookies) if cookies is not None else None
    extra_kwargs = dict(kwargs)
    extra_kwargs.pop("allow_redirects", None)

    for _ in range(max_redirects + 1):
        req_fn = getattr(session, req_method.lower())
        call_kwargs: dict[str, Any] = dict(extra_kwargs)
        call_kwargs["allow_redirects"] = False
        if req_headers is not None:
            call_kwargs["headers"] = req_headers
        if req_cookies is not None:
            call_kwargs["cookies"] = req_cookies
        if timeout is not None:
            call_kwargs["timeout"] = timeout

        req_cm = req_fn(current_url, **call_kwargs)
        resp = await req_cm.__aenter__()

        if resp.status in REDIRECT_STATUSES:
            location = _get_location_header(getattr(resp, "headers", None))
            if location:
                await req_cm.__aexit__(None, None, None)
                next_url = urljoin(current_url, location)
                if not await validate_public_url(next_url):
                    raise SSRFBlockedError(
                        f"Blocked redirect from {current_url} to non-public URL {next_url}"
                    )

                if (
                    urlparse(next_url).netloc.lower()
                    != urlparse(current_url).netloc.lower()
                ):
                    req_cookies = None
                    if req_headers is not None:
                        req_headers = {
                            k: v
                            for k, v in req_headers.items()
                            if k.lower() not in ("cookie", "authorization")
                        }

                if resp.status == 303 or (
                    resp.status in (301, 302) and req_method == "POST"
                ):
                    req_method = "GET"
                    extra_kwargs.pop("data", None)
                    extra_kwargs.pop("json", None)

                current_url = next_url
                continue

        try:
            yield resp
        finally:
            await req_cm.__aexit__(None, None, None)
        return

    raise SSRFBlockedError(f"Too many redirects for {url}")


async def _resolve_public_target(host: str, port: int) -> str:
    """Resolves host to a validated public IP address (rejecting if any DNS record is non-public)."""
    if not (1 <= port <= 65535):
        raise SSRFBlockedError(f"Invalid port: {port}")

    clean_host = (host or "").strip().strip("[]").rstrip(".")
    if _is_blocked_hostname(clean_host):
        raise SSRFBlockedError(f"Blocked non-public hostname: {host!r}")

    ip_candidate = clean_host.split("%", 1)[0]
    try:
        ipaddress.ip_address(ip_candidate)
    except ValueError:
        pass
    else:
        if not is_public_ip(ip_candidate):
            raise SSRFBlockedError(f"Blocked non-public IP literal: {host!r}")
        return ip_candidate

    try:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(clean_host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SSRFBlockedError(f"DNS lookup failed for {host!r}: {exc}") from exc

    resolved_ips = [info[4][0] for info in infos if info and info[4]]
    if not resolved_ips:
        raise SSRFBlockedError(f"Hostname resolved to no addresses: {host!r}")
    if not all(is_public_ip(ip) for ip in resolved_ips):
        raise SSRFBlockedError(
            f"Blocked non-public resolved IP for host {host!r}: {resolved_ips}"
        )
    return resolved_ips[0]


def _parse_connect_target(target: str) -> tuple[str, int] | None:
    target = target.strip()
    if not target:
        return None
    if target.startswith("["):
        end = target.find("]")
        if end == -1:
            return None
        host = target[1:end]
        rest = target[end + 1 :]
        if not rest:
            return host, 443
        if not rest.startswith(":"):
            return None
        try:
            port = int(rest[1:])
        except ValueError:
            return None
        return host, port

    if ":" in target:
        host, port_str = target.rsplit(":", 1)
        try:
            port = int(port_str)
        except ValueError:
            return None
        return host, port
    return target, 443


async def _pipe_stream(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            if not writer.is_closing():
                writer.close()
                await writer.wait_closed()
        except (ConnectionError, OSError):
            pass


async def _send_proxy_error(
    writer: asyncio.StreamWriter, status_line: str
) -> None:
    try:
        writer.write(
            f"HTTP/1.1 {status_line}\r\n"
            "Content-Length: 0\r\n"
            "Connection: close\r\n\r\n".encode("ascii")
        )
        await writer.drain()
    except (ConnectionError, OSError):
        pass


class LocalSSRFProxy:
    """Loopback-only HTTP/HTTPS CONNECT proxy that blocks egress to non-public IPs."""

    def __init__(self, port: int | None = None) -> None:
        if port is None:
            env_port = os.getenv("CAIM_PROXY_PORT", "").strip()
            if env_port:
                try:
                    parsed_port = int(env_port)
                    port = parsed_port if 0 <= parsed_port <= 65535 else 0
                except ValueError:
                    logger.warning(
                        f"[Network] Invalid CAIM_PROXY_PORT={env_port!r}; using ephemeral port."
                    )
                    port = 0
            else:
                port = 0
        self._requested_port = port
        self._server: asyncio.AbstractServer | None = None
        self.port: int | None = None
        self.proxy_url: str | None = None
        # The task of each open connection, with its writers to the client and the server
        self._connections: dict[asyncio.Task, list[asyncio.StreamWriter]] = {}

    async def start(self) -> str:
        if self._server is not None and self.proxy_url is not None:
            return self.proxy_url
        self._server = await asyncio.start_server(
            self._accept,
            host="127.0.0.1",
            port=self._requested_port,
        )
        sockets = self._server.sockets or ()
        if not sockets:
            raise RuntimeError("LocalSSRFProxy failed to bind a loopback socket")
        self.port = int(sockets[0].getsockname()[1])
        self.proxy_url = f"http://127.0.0.1:{self.port}"
        logger.info(f"[Network] Local SSRF egress proxy listening on {self.proxy_url}")
        return self.proxy_url

    async def close(self) -> None:
        """Stops listening and ends all open connections, however long they would still run."""
        if self._server is not None:
            self._server.close()
            while self._connections:
                for task, writers in self._connections.items():
                    for writer in writers:
                        writer.transport.abort()  # close() would wait until all data is sent
                    task.cancel()
                # Repeated because Python 3.11 can miss a cancellation just as a connection opens
                await asyncio.wait(self._connections, timeout=1)
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None
        self.port = None
        self.proxy_url = None

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle_client(reader, writer))
        self._connections[task] = [writer]
        task.add_done_callback(self._connections.pop)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            raw_headers = bytearray()
            while True:
                line = await asyncio.wait_for(
                    reader.readline(), timeout=PROXY_HEADER_TIMEOUT
                )
                if not line:
                    return
                raw_headers.extend(line)
                if len(raw_headers) > MAX_PROXY_HEADER_BYTES:
                    await _send_proxy_error(writer, "431 Request Header Fields Too Large")
                    return
                if line in (b"\r\n", b"\n"):
                    break

            lines = raw_headers.decode("latin-1").splitlines()
            if not lines:
                return
            parts = lines[0].split(" ", 2)
            if len(parts) < 3:
                await _send_proxy_error(writer, "400 Bad Request")
                return
            method, target, version = parts[0], parts[1], parts[2]
            header_lines = [ln for ln in lines[1:] if ln]

            if method.upper() == "CONNECT":
                parsed_target = _parse_connect_target(target)
                if parsed_target is None:
                    await _send_proxy_error(writer, "400 Bad Request")
                    return
                host, port = parsed_target
                try:
                    validated_ip = await _resolve_public_target(host, port)
                except SSRFBlockedError as exc:
                    logger.warning(f"[Network] Proxy blocked CONNECT {target}: {exc}")
                    await _send_proxy_error(writer, "403 Forbidden")
                    return

                try:
                    upstream_reader, upstream_writer = await asyncio.wait_for(
                        asyncio.open_connection(validated_ip, port),
                        timeout=PROXY_CONNECT_TIMEOUT,
                    )
                    self._connections[asyncio.current_task()].append(upstream_writer)
                except (OSError, asyncio.TimeoutError):
                    await _send_proxy_error(writer, "502 Bad Gateway")
                    return

                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(
                    _pipe_stream(reader, upstream_writer),
                    _pipe_stream(upstream_reader, writer),
                )
                return

            parsed = urlparse(target)
            if parsed.scheme.lower() != "http" or not parsed.hostname:
                await _send_proxy_error(writer, "403 Forbidden")
                return
            if parsed.username is not None or parsed.password is not None:
                await _send_proxy_error(writer, "403 Forbidden")
                return

            try:
                port = parsed.port if parsed.port is not None else 80
            except ValueError:
                await _send_proxy_error(writer, "400 Bad Request")
                return

            try:
                validated_ip = await _resolve_public_target(parsed.hostname, port)
            except SSRFBlockedError as exc:
                logger.warning(f"[Network] Proxy blocked HTTP {target}: {exc}")
                await _send_proxy_error(writer, "403 Forbidden")
                return

            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(validated_ip, port),
                    timeout=PROXY_CONNECT_TIMEOUT,
                )
                self._connections[asyncio.current_task()].append(upstream_writer)
            except (OSError, asyncio.TimeoutError):
                await _send_proxy_error(writer, "502 Bad Gateway")
                return

            origin_path = parsed.path or "/"
            if parsed.query:
                origin_path = f"{origin_path}?{parsed.query}"

            filtered_headers: list[str] = []
            content_length = 0
            for hline in header_lines:
                if ":" not in hline:
                    continue
                hname, hval = hline.split(":", 1)
                hlower = hname.strip().lower()
                if hlower in ("proxy-connection", "proxy-authorization", "connection"):
                    continue
                if hlower == "content-length":
                    try:
                        content_length = max(0, int(hval.strip()))
                    except ValueError:
                        content_length = 0
                filtered_headers.append(f"{hname.strip()}: {hval.strip()}")
            filtered_headers.append("Connection: close")

            req_head = (
                f"{method} {origin_path} {version}\r\n"
                + "\r\n".join(filtered_headers)
                + "\r\n\r\n"
            ).encode("latin-1")
            upstream_writer.write(req_head)
            if content_length > 0:
                remaining = content_length
                while remaining > 0:
                    chunk = await asyncio.wait_for(
                        reader.read(min(65536, remaining)),
                        timeout=PROXY_HEADER_TIMEOUT,
                    )
                    if not chunk:
                        break
                    upstream_writer.write(chunk)
                    remaining -= len(chunk)
            await upstream_writer.drain()

            await _pipe_stream(upstream_reader, writer)
        except (ConnectionError, OSError, asyncio.TimeoutError, asyncio.CancelledError):
            pass
        finally:
            if upstream_writer is not None and not upstream_writer.is_closing():
                upstream_writer.close()
                try:
                    await upstream_writer.wait_closed()
                except (ConnectionError, OSError):
                    pass
            if not writer.is_closing():
                writer.close()
                try:
                    await writer.wait_closed()
                except (ConnectionError, OSError):
                    pass


def build_proxy_subprocess_env(proxy_url: str | None) -> dict[str, str] | None:
    """Returns a subprocess env forcing HTTP/HTTPS traffic through proxy_url with no bypasses."""
    if not proxy_url:
        return None
    env = dict(os.environ)
    env["HTTP_PROXY"] = proxy_url
    env["HTTPS_PROXY"] = proxy_url
    env["http_proxy"] = proxy_url
    env["https_proxy"] = proxy_url
    env["NO_PROXY"] = ""
    env["no_proxy"] = ""
    return env
