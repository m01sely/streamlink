from __future__ import annotations

import os
import re
import socket
import time
import warnings
from base64 import b64encode
from datetime import timedelta
from http.cookiejar import MozillaCookieJar
from ipaddress import ip_address
from netrc import NetrcParseError, netrc
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, runtime_checkable
from urllib.parse import urljoin, urlsplit
from urllib.request import getproxies

from curl_cffi import CurlHttpVersion, CurlOpt
from curl_cffi.requests import BrowserType, Session
from curl_cffi.requests.exceptions import InvalidSchema, InvalidURL, TooManyRedirects
from curl_cffi.requests.impersonate import resolve_latest_browser_type

import streamlink.session.http_useragents as useragents
from streamlink.compat import is_win32
from streamlink.exceptions import PluginError, StreamlinkDeprecationWarning
from streamlink.logger import TRACE, getLogger
from streamlink.packages.requests_file import FileAdapter
from streamlink.session import http_transport
from streamlink.session.http_models import (
    DEFAULT_ACCEPT_ENCODING,
    BaseAdapter,
    Cookies,
    Headers,
    HTTPAdapter,
    PreparedRequest,
    Request,
    Response,
    SSLContextAdapter,
    TLSNoDHAdapter,
    TLSSecLevel1Adapter,
    cookie_header,
    encode_body,
    encode_url,
    merge_headers,
    requote_uri,
)
from streamlink.session.http_transport import ConnectionPool
from streamlink.utils.parse import parse_json, parse_xml


if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from streamlink.validate import Schema


_KT_co = TypeVar("_KT_co", covariant=True)
_VT_co = TypeVar("_VT_co", covariant=True)


@runtime_checkable
class SupportsItems(Protocol[_KT_co, _VT_co]):
    def items(self) -> Iterable[tuple[_KT_co, _VT_co]]: ...  # pragma: no cover


log = getLogger(".".join(__name__.split(".")[:-1]))

# libcurl debug info types which get logged: informational text, received headers and sent headers, but no body data
_CURL_DEBUG_PREFIXES = {0: "*", 1: "<", 2: ">"}


def _log_curl_debug(kind: int, data: bytes) -> None:
    if prefix := _CURL_DEBUG_PREFIXES.get(kind):
        for line in data.decode("utf-8", errors="backslashreplace").splitlines():
            if line:
                log.trace(f"{prefix} {line}")


_DEFAULT_HEADERS = {
    "User-Agent": useragents.DEFAULT,
    "Accept-Encoding": DEFAULT_ACCEPT_ENCODING,
    "Accept": "*/*",
    "Connection": "keep-alive",
}

_REDIRECT_STATUS_CODES = (301, 302, 303, 307, 308)

_IMPERSONATE_TARGETS = frozenset(item.value for item in BrowserType)

_IPRESOLVE_V4 = 1
_IPRESOLVE_V6 = 2

# percent-encodings with lowercase characters, which libcurl converts to uppercase
_RE_LOWERCASE_PERCENT_ENCODING = re.compile(r"%(?:[a-f][0-9a-fA-F]|[0-9A-F][a-f])")


def is_supported_impersonate_target(target: str) -> bool:
    return resolve_latest_browser_type(target) in _IMPERSONATE_TARGETS


def _set_basic_auth(headers: Headers, username: str, password: str) -> None:
    credentials = b64encode(f"{username}:{password}".encode("latin-1")).decode("ascii")
    headers["Authorization"] = f"Basic {credentials}"


def _netrc_auth(url: str) -> tuple[str, str] | None:
    """Credentials from the ``NETRC`` file, ``~/.netrc`` or ``~/_netrc``, like requests does"""
    netrc_env = os.environ.get("NETRC")
    for name in (netrc_env,) if netrc_env is not None else ("~/.netrc", "~/_netrc"):
        path = Path(name).expanduser()
        if path.exists():
            break
    else:
        return None

    try:
        host = urlsplit(url).hostname
        entry = netrc(path).authenticators(host) if host else None
    except (NetrcParseError, OSError):
        return None
    if not entry:
        return None

    login, account, password = entry

    return (login or account or ""), (password or "")


def _request_target(url: str, proxies: Mapping[str, str], trust_env: bool) -> str | None:
    """
    The exact request target which libcurl needs to send, or ``None`` if the URL doesn't need to be preserved.
    Some sites compare request URLs byte by byte and return different responses depending on the percent-encodings.
    """
    if not _RE_LOWERCASE_PERCENT_ENCODING.search(url):
        return None

    parsed = urlsplit(url)
    # resolve dot segments, like libcurl does
    path = urlsplit(urljoin("http://host", f"/{parsed.path.lstrip('/')}")).path
    target = f"{path}?{parsed.query}" if parsed.query else path

    # plain HTTP proxies require the absolute URL, while HTTPS is tunneled
    if parsed.scheme == "http":
        proxy = proxies.get("http") or proxies.get("all") or trust_env and getproxies().get("http")
        if proxy and not proxy.startswith("socks"):
            return f"http://{parsed.netloc.rpartition('@')[2]}{target}"

    return target


class InvalidRedirectURL(InvalidURL):
    pass


# Request.__init__ keywords
_VALID_REQUEST_ARGS = {"method", "url", "headers", "files", "data", "params", "auth", "cookies", "json"}


class HTTPSession(Session):
    def __init__(self):
        super().__init__(response_class=Response)
        self._pool = ConnectionPool()

        # CA bundles from env vars are applied per request, depending on trust_env
        self.verify = True

        self.headers = Headers(_DEFAULT_HEADERS)
        self.params: dict = {}
        self.cookies = Cookies()
        self.hooks: dict[str, list] = {"response": []}
        self.timeout = 20.0

        self.adapters: dict[str, BaseAdapter] = {}
        self.mount("https://", HTTPAdapter())
        self.mount("http://", HTTPAdapter())
        self.mount("file://", FileAdapter())

    @property
    def cookies(self) -> Cookies:
        return self._cookies  # type: ignore[return-value, ty:invalid-explicit-return]

    @cookies.setter
    def cookies(self, cookies) -> None:
        self._cookies = Cookies(cookies)

    def close(self) -> None:
        self._pool.clear()
        super().close()

    def set_impersonate(self, target: str | None) -> None:
        """
        Impersonate the TLS and HTTP fingerprints of a web browser, e.g. ``chrome`` or ``firefox147``.
        ``None`` or ``"none"`` disables impersonation.
        """
        if target is not None and target.lower() == "none":
            target = None
        if target is not None:
            target = target.lower()
            if not is_supported_impersonate_target(target):
                raise ValueError(f"Unsupported impersonation target: {target!r}")

        self.impersonate = target  # type: ignore[assignment]
        self._pool.clear()

    @classmethod
    def determine_json_encoding(cls, sample: bytes):
        """
        Determine which Unicode encoding the JSON text sample is encoded with

        RFC4627 suggests that the encoding of JSON text can be determined
        by checking the pattern of NULL bytes in first 4 octets of the text.
        https://datatracker.ietf.org/doc/html/rfc4627#section-3

        :param sample: a sample of at least 4 bytes of the JSON text
        :return: the most likely encoding of the JSON text
        """
        warnings.warn("Deprecated HTTPSession.determine_json_encoding() call", StreamlinkDeprecationWarning, stacklevel=1)
        data = int.from_bytes(sample[:4], "big")

        if data & 0xFFFFFF00 == 0:
            return "UTF-32BE"
        elif data & 0xFF00FF00 == 0:
            return "UTF-16BE"
        elif data & 0x00FFFFFF == 0:
            return "UTF-32LE"
        elif data & 0x00FF00FF == 0:
            return "UTF-16LE"
        else:
            return "UTF-8"

    @classmethod
    def json(cls, res, *args, **kwargs):
        """Parses JSON from a response."""
        if res.encoding is None:
            # encoding is unknown: let ``json.loads`` figure it out from the bytes data via ``json.detect_encoding``
            return parse_json(res.content, *args, **kwargs)
        else:
            # encoding is explicitly set: get the decoded string value and let ``json.loads`` parse it
            return parse_json(res.text, *args, **kwargs)

    @classmethod
    def xml(cls, res, *args, **kwargs):
        """Parses XML from a response."""
        return parse_xml(res.text, *args, **kwargs)

    def set_interface(self, interface: str | None) -> None:
        """
        Bind to a network interface or address, using libcurl's ``CURLOPT_INTERFACE`` syntax:
        ``if!name``, ``host!address`` or ``ifhost!name!address``. Plain values are either addresses or interface names.
        """
        if interface and "!" not in interface:
            if is_win32:
                interface = f"host!{interface}"
            else:
                try:
                    interface = f"host!{ip_address(interface)}"
                except ValueError:
                    interface = f"if!{interface}"

        self.interface = interface or None
        self._pool.clear()

    def mount(self, prefix: str, adapter: BaseAdapter) -> None:
        self.adapters[prefix] = adapter

    def get_adapter(self, url: str) -> BaseAdapter:
        for prefix in sorted(self.adapters, key=len, reverse=True):
            if url.lower().startswith(prefix.lower()):
                return self.adapters[prefix]

        raise InvalidSchema(f"No connection adapters were found for {url!r}", 0)

    def set_address_family(self, family: socket.AddressFamily | None = None) -> None:
        if family is None:
            self.curl_options.pop(CurlOpt.IPRESOLVE, None)
        elif family == socket.AF_INET:
            self.curl_options[CurlOpt.IPRESOLVE] = _IPRESOLVE_V4
        elif family == socket.AF_INET6:  # pragma: no branch
            self.curl_options[CurlOpt.IPRESOLVE] = _IPRESOLVE_V6
        self._pool.clear()

    def disable_dh(self, disable: bool = True) -> None:
        self.mount("https://", TLSNoDHAdapter() if disable else HTTPAdapter())

    def set_cookies_from_file(self, file: Path | str):
        path = Path(file).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Error while loading cookies from file: '{path}' is not a valid cookies file path")

        try:
            cookiejar = MozillaCookieJar(filename=str(path), delayload=False)
            cookiejar.load()
        except Exception as err:
            raise OSError(f"Error while loading cookies from file: {err}") from err
        self.cookies.update(cookiejar)

    def get_redirect_target(self, resp: Response) -> str | None:
        if resp.status_code not in _REDIRECT_STATUS_CODES or "Location" not in resp.headers:
            return None

        target = resp.headers["Location"]
        # header values are decoded as latin-1, but the URL may be UTF-8 encoded
        try:
            target = str(target).encode("latin-1").decode("utf-8")
        except UnicodeError:
            pass

        assert resp.request is not None
        source = resp.request.url
        target = urljoin(source, target)
        scheme_source = urlsplit(source).scheme.lower()
        scheme_target = urlsplit(target).scheme.lower()

        # Only permit same-scheme redirections
        # or redirections to https:// from any other protocol (including protocols with custom adapters)
        if scheme_target == scheme_source or scheme_target == "https":
            return target

        raise InvalidRedirectURL(f"Disallowed redirection to {scheme_target}:// URL from {source}", 0)

    def resolve_url(self, url):
        """Resolves any redirects and returns the final URL."""
        return self.get(url, stream=True).url

    @staticmethod
    def valid_request_args(**req_keywords) -> dict:
        return {k: v for k, v in req_keywords.items() if k in _VALID_REQUEST_ARGS}

    def prepare_request(self, request: Request) -> PreparedRequest:
        """Prepare a request with the session context, which might add params, headers, cookies, etc."""
        prepared, cookies = self._prepare(request)

        jar = Cookies(self.cookies)
        if cookies:
            jar.update(cookies)
        if "Cookie" not in prepared.headers and (value := cookie_header(jar.jar, prepared.url)):
            prepared.headers["Cookie"] = value

        return prepared

    def _prepare(self, request: Request) -> tuple[PreparedRequest, Any]:
        params = request.params
        if isinstance(params, (str, bytes)):
            url = encode_url(encode_url(request.url, self.params), params)
        else:
            if params is not None and not isinstance(params, dict):
                params = dict(params.items() if isinstance(params, SupportsItems) else params)
            url = encode_url(request.url, {**(self.params or {}), **(params or {})})

        headers = merge_headers(self.headers, request.headers)
        method = request.method.upper()
        body = encode_body(request.data, request.json, headers)
        if body is not None:
            headers["Content-Length"] = str(len(body))
        elif method in ("POST", "PUT", "PATCH"):
            headers["Content-Length"] = "0"
        prepared = PreparedRequest(method, url, headers, body)

        if auth := request.auth or self.auth:
            _set_basic_auth(prepared.headers, *auth)
        else:
            self._apply_netrc_auth(prepared)

        return prepared, request.cookies

    def _apply_netrc_auth(self, request: PreparedRequest) -> None:
        if self.trust_env and (auth := _netrc_auth(request.url)):
            _set_basic_auth(request.headers, *auth)

    def prepare_new_request(self, **req_keywords) -> PreparedRequest:
        valid_args = self.valid_request_args(**req_keywords)
        valid_args.setdefault("method", "GET")

        return self.prepare_request(Request(**valid_args))

    def _send_curl(
        self,
        request: PreparedRequest,
        adapter: HTTPAdapter,
        *,
        cookies: Any,
        stream: bool,
        timeout: Any,
        verify: Any,
        cert: Any,
        proxies: dict[str, str],
    ) -> Response:
        """Send a single request via libcurl, without following any redirects"""
        # libcurl supports many more protocols, like file:// or ftp://
        if urlsplit(request.url).scheme not in ("http", "https"):
            raise InvalidSchema(f"Unsupported URL scheme: {request.url!r}", 0)
        if verify is True and self.trust_env:
            verify = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or True

        headers = Headers(request.headers)
        impersonate = self.impersonate
        if impersonate:
            # let curl-impersonate set the browser's headers, unless they've been changed
            for name, default in _DEFAULT_HEADERS.items():
                if headers.get(name) == default:
                    del headers[name]
        elif "Accept" not in headers:
            # prevent curl from adding a default value
            headers["Accept"] = None
        if "Content-Type" not in headers and (request.body is not None or request.method in ("POST", "PUT", "PATCH")):
            # prevent curl and curl_cffi from adding a default content type
            headers["Content-Type"] = None

        # like requests, apply the timeout to connecting and to stalled transfers, not to the total transfer duration
        connect_timeout, read_timeout = timeout if isinstance(timeout, tuple) else (timeout, timeout)
        adapter_options = adapter.get_curl_options(verify)
        if impersonate:
            # these would change the browser's TLS fingerprint
            for option in (CurlOpt.SSL_CIPHER_LIST, CurlOpt.SSL_ENABLE_TICKET):
                adapter_options.pop(option, None)
        options = (
            self.curl_options
            | adapter_options
            | {
                CurlOpt.CONNECTTIMEOUT_MS: int((connect_timeout or 0) * 1000),
            }
        )

        # browsers use HTTP/2, but keep using HTTP/1.1 otherwise
        http_version = None if impersonate else CurlHttpVersion.V1_1
        if not impersonate and (target := _request_target(request.url, proxies, self.trust_env)):
            options[CurlOpt.REQUEST_TARGET] = target

        if log.isEnabledFor(TRACE):
            log.trace(f"* {request.method} {request.url} (impersonate: {impersonate or 'none'})")
            options[CurlOpt.VERBOSE] = 1
            options.setdefault(CurlOpt.DEBUGFUNCTION, _log_curl_debug)

        parsed = urlsplit(request.url)

        return http_transport.send(
            self,
            self._pool,
            f"{parsed.scheme}://{parsed.netloc}",
            stream=stream,
            read_timeout=read_timeout,
            method=request.method,
            url=request.url,
            content=request.body,
            params_list=[None, None],
            headers_list=[None, headers],
            cookies_list=[self.cookies, cookies],
            timeout=None,
            allow_redirects=False,
            proxies_list=[None, proxies],
            proxy_auth=self.proxy_auth,
            trust_env=self.trust_env,
            verify_list=[None, verify],
            cert=cert,
            accept_encoding=headers.get("Accept-Encoding") or DEFAULT_ACCEPT_ENCODING,
            impersonate=impersonate,
            default_headers=bool(impersonate),
            quote=False,
            http_version=http_version,
            interface=self.interface,
            curl_options=options,
        )

    def send(self, request: PreparedRequest, *, cookies: Any = None, hooks: Any = None, **kwargs) -> Response:
        """Send a single prepared request, using the transport adapter mounted for its URL"""
        adapter = self.get_adapter(request.url)
        start = perf_counter()

        if isinstance(adapter, HTTPAdapter):
            response = self._send_curl(request, adapter, cookies=cookies, **kwargs)
        else:
            response = adapter.send(request, **kwargs)

        response.elapsed = timedelta(seconds=perf_counter() - start)
        response.request = request  # type: ignore[assignment, ty:invalid-assignment]

        response_hooks = [*self.hooks.get("response", [])]
        if hook := (hooks or {}).get("response"):
            response_hooks = [hook] if callable(hook) else list(hook)
        for func in response_hooks:
            response = func(response, **kwargs) or response

        return response

    def _request_following_redirects(
        self,
        request: Request,
        allow_redirects: bool,
        hooks: Any,
        stream: bool,
        **kwargs,
    ) -> Response:
        prepared, cookies = self._prepare(request)
        history: list[Response] = []

        while True:
            response = self.send(prepared, cookies=cookies, hooks=hooks, stream=stream, **kwargs)

            try:
                target = self.get_redirect_target(response)
            except InvalidRedirectURL:
                if allow_redirects:
                    response.close()
                    raise
                break

            if target is None:
                break

            redirected = self._redirect_request(prepared, response.status_code, target)
            if not allow_redirects:
                response.next = redirected
                break

            if len(history) >= self.max_redirects:
                response.close()
                raise TooManyRedirects(f"Exceeded {self.max_redirects} redirects.", 0, response)

            # consume the response body, so that the connection can be reused
            response.drain()
            response.close()
            history.append(response)

            # don't send request cookies to other hosts
            if urlsplit(target).hostname != urlsplit(prepared.url).hostname:
                cookies = None
            self._apply_netrc_auth(redirected)
            prepared = redirected

        response.history = history  # type: ignore[assignment, ty:invalid-assignment]
        if not stream:
            _ = response.content

        return response

    @staticmethod
    def _redirect_request(request: PreparedRequest, status_code: int, url: str) -> PreparedRequest:
        redirected = request.copy()
        # like requests, don't add an empty path to redirect targets
        redirected.url = requote_uri(url)

        if status_code == 303 and request.method != "HEAD" or status_code in (301, 302) and request.method == "POST":
            redirected.method = "GET"
            redirected.body = None
            for header in ("Content-Length", "Content-Type", "Transfer-Encoding"):
                redirected.headers.pop(header, None)

        redirected.headers.pop("Cookie", None)
        redirected.headers.pop("Host", None)

        # strip credentials when redirecting to a different origin, except when upgrading from http to https
        old, new = urlsplit(request.url), urlsplit(redirected.url)
        upgrade = (old.scheme, old.port, new.scheme, new.port) in (("http", None, "https", None), ("http", 80, "https", 443))
        if old.hostname != new.hostname or not upgrade and (old.scheme, old.port) != (new.scheme, new.port):
            redirected.headers.pop("Authorization", None)

        return redirected

    def request(  # type: ignore[override, ty:incompatible-method-override]
        self,
        method: str,
        url: str | bytes,
        params: Any = None,
        data: Any = None,
        headers: Mapping[str, str | bytes] | None = None,
        cookies: Any | None = None,
        files: Any = None,
        auth: tuple[str, str] | None = None,
        timeout: float | tuple[float, float] | None = None,
        allow_redirects: bool = True,
        proxies: dict[str, str] | None = None,
        hooks: Mapping[str, Any] | None = None,
        stream: bool | None = None,
        verify: bool | str | None = None,
        cert: str | tuple[str, str] | None = None,
        json: Any = None,
        # streamlink options
        acceptable_status: Sequence[int] | None = None,
        encoding: str | None = None,
        exception: type[Exception] | None = None,
        raise_for_status: bool = True,
        retries: int = 0,
        retry_backoff: float = 0.3,
        retry_max_backoff: float = 10.0,
        schema: Schema | None = None,
        session: HTTPSession | None = None,
    ) -> Any:
        acceptable_status = acceptable_status or []
        exception = exception or PluginError
        timeout = timeout or self.timeout

        if session:
            headers = dict(headers or {}) | dict(session.headers or {})  # type: ignore[ty:invalid-assignment]
            if isinstance(params, SupportsItems):
                params = dict(params.items()) | session.params
            elif params and not isinstance(params, (str, bytes)):
                params = dict(params) | session.params
            else:
                params = session.params

        attempt = 0
        while True:
            try:
                res = self._request_following_redirects(
                    Request(
                        method=method,
                        url=url,  # type: ignore[ty:invalid-argument-type]
                        params=params,
                        data=data,
                        headers=headers,
                        cookies=cookies,
                        files=files,
                        auth=auth,
                        json=json,
                    ),
                    allow_redirects=allow_redirects,
                    hooks=hooks,
                    stream=bool(stream),
                    timeout=timeout,
                    proxies=dict(self.proxies) | (proxies or {}),
                    verify=self.verify if verify is None else verify,
                    cert=cert or self.cert,
                )
                if raise_for_status and res.status_code not in acceptable_status:
                    res.raise_for_status()
                break
            except KeyboardInterrupt:
                raise
            except Exception as rerr:
                if attempt >= retries:
                    err = exception(f"Unable to open URL: {url} ({rerr})")
                    err.err = rerr  # type:ignore[attr-defined, ty:missing-attribute]
                    raise err from rerr
                attempt += 1
                # back off retrying, but only to a maximum sleep time
                delay = min(retry_max_backoff, retry_backoff * (2 ** (attempt - 1)))
                time.sleep(delay)

        if encoding is not None:
            res.encoding = encoding

        if schema:
            res = schema.validate(res.text, name="response text", exception=PluginError)

        return res

    # the verb methods of curl_cffi's Session call self.request(), but with a different default for HEAD requests
    def head(self, url, **kwargs):
        kwargs.setdefault("allow_redirects", False)
        return self.request("HEAD", url, **kwargs)

    def get(self, url, params=None, **kwargs):
        return self.request("GET", url, params=params, **kwargs)

    def post(self, url, data=None, json=None, **kwargs):
        return self.request("POST", url, data=data, json=json, **kwargs)

    def put(self, url, data=None, **kwargs):
        return self.request("PUT", url, data=data, **kwargs)

    def patch(self, url, data=None, **kwargs):
        return self.request("PATCH", url, data=data, **kwargs)


__all__ = ["HTTPSession", "SSLContextAdapter", "TLSNoDHAdapter", "TLSSecLevel1Adapter"]
