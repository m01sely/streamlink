import socket
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict, overload

from curl_cffi.requests import Session
from typing_extensions import Unpack

from streamlink.plugin.api.validate import Schema
from streamlink.session.http_models import (
    BaseAdapter,
    Cookies,
    Headers,
    PreparedRequest,
    Request,
    Response,
    SSLContextAdapter as SSLContextAdapter,
    TLSNoDHAdapter as TLSNoDHAdapter,
    TLSSecLevel1Adapter as TLSSecLevel1Adapter,
)

class _CommonKwargs(TypedDict, total=False):
    headers: Mapping[str, str | bytes] | None
    cookies: Any
    files: Any
    auth: tuple[str, str] | None
    timeout: float | tuple[float, float] | None
    allow_redirects: bool
    proxies: dict[str, str] | None
    hooks: Mapping[str, Any]
    stream: bool | None
    verify: bool | str
    cert: str | tuple[str, str] | None

class _GetOnlyKwargs(_CommonKwargs, total=False):
    data: Any
    json: Any

class _BaseKwargs(_CommonKwargs, total=False):
    params: Any
    data: Any
    json: Any

class _StreamlinkKwargs(TypedDict, total=False):
    acceptable_status: Sequence[int] | None
    encoding: str | None
    exception: type[Exception]
    raise_for_status: bool
    retries: float
    retry_backoff: float
    retry_max_backoff: float
    session: HTTPSession

class _SchemaKwargs(TypedDict):
    schema: Schema

class _RequestKwargs(_BaseKwargs, _StreamlinkKwargs): ...
class _RequestKwargsWithSchema(_BaseKwargs, _StreamlinkKwargs, _SchemaKwargs): ...
class _GetKwargs(_GetOnlyKwargs, _StreamlinkKwargs): ...
class _GetKwargsWithSchema(_GetOnlyKwargs, _StreamlinkKwargs, _SchemaKwargs): ...

class _PostKwargs(_CommonKwargs, _StreamlinkKwargs, total=False):
    params: Any

class _PostKwargsWithSchema(_CommonKwargs, _StreamlinkKwargs, _SchemaKwargs): ...

class _DataKwargs(_CommonKwargs, _StreamlinkKwargs, total=False):
    json: Any
    params: Any

class _DataKwargsWithSchema(_DataKwargs, _SchemaKwargs): ...

# ----

def is_supported_impersonate_target(target: str) -> bool: ...

class HTTPSession(Session):
    headers: Headers  # type: ignore[assignment]
    params: dict
    timeout: float
    adapters: dict[str, BaseAdapter]
    hooks: dict[str, list]
    @property
    def cookies(self) -> Cookies: ...
    @cookies.setter
    def cookies(self, cookies: Any) -> None: ...
    def mount(self, prefix: str, adapter: BaseAdapter) -> None: ...
    def get_adapter(self, url: str) -> BaseAdapter: ...
    def get_redirect_target(self, resp: Response) -> str | None: ...
    def prepare_request(self, request: Request) -> PreparedRequest: ...
    def send(self, request: PreparedRequest, *, cookies: Any = None, hooks: Any = None, **kwargs: Any) -> Response: ...
    @classmethod
    def determine_json_encoding(cls, sample: bytes) -> str: ...
    @classmethod
    def json(
        cls,
        res: Response,
        name: str | None = ...,
        exception: type[Exception] | None = ...,
        schema: Schema | None = ...,
        *args,
        **kwargs,
    ) -> Any: ...
    @classmethod
    def xml(
        cls,
        res: Response,
        ignore_ns: bool | None = ...,
        invalid_char_entities: bool | None = ...,
        name: str | None = ...,
        exception: type[Exception] | None = ...,
        schema: Schema | None = ...,
        *args,
        **kwargs,
    ) -> Any: ...
    def set_impersonate(self, target: str | None) -> None: ...
    def set_interface(self, interface: str | None) -> None: ...
    def set_address_family(self, family: socket.AddressFamily | None = None) -> None: ...
    def disable_dh(self, disable: bool = True) -> None: ...
    def set_cookies_from_file(self, path: Path | str) -> None: ...
    def resolve_url(self, url: str) -> str: ...
    @staticmethod
    def valid_request_args(**req_keywords) -> dict[str, Any]: ...
    def prepare_new_request(self, **req_keywords) -> PreparedRequest: ...
    @overload  # type: ignore[override]
    def request(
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
    ) -> Any: ...
    @overload
    def request(  # type: ignore[ty:incompatible-method-override]
        self,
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
        session: HTTPSession | None = None,
    ) -> Response: ...
    @overload  # type: ignore[override]
    def get(
        self,
        url: str | bytes,
        params: Any = None,
        **kwargs: Unpack[_GetKwargsWithSchema],
    ) -> Any: ...
    @overload
    def get(  # type: ignore[ty:incompatible-method-override]
        self,
        url: str | bytes,
        params: Any = None,
        **kwargs: Unpack[_GetKwargs],
    ) -> Response: ...
    @overload  # type: ignore[override]
    def options(
        self,
        url: str | bytes,
        **kwargs: Unpack[_RequestKwargsWithSchema],
    ) -> Any: ...
    @overload
    def options(  # type: ignore[ty:incompatible-method-override]
        self,
        url: str | bytes,
        **kwargs: Unpack[_RequestKwargs],
    ) -> Response: ...
    @overload  # type: ignore[override]
    def head(
        self,
        url: str | bytes,
        **kwargs: Unpack[_RequestKwargsWithSchema],
    ) -> Any: ...
    @overload
    def head(  # type: ignore[ty:incompatible-method-override]
        self,
        url: str | bytes,
        **kwargs: Unpack[_RequestKwargs],
    ) -> Response: ...
    @overload  # type: ignore[override]
    def post(
        self,
        url: str | bytes,
        data: Any = None,
        json: Any = None,
        **kwargs: Unpack[_PostKwargsWithSchema],
    ) -> Any: ...
    @overload
    def post(  # type: ignore[ty:incompatible-method-override]
        self,
        url: str | bytes,
        data: Any = None,
        json: Any = None,
        **kwargs: Unpack[_PostKwargs],
    ) -> Response: ...
    @overload  # type: ignore[override]
    def put(
        self,
        url: str | bytes,
        data: Any = None,
        **kwargs: Unpack[_DataKwargsWithSchema],
    ) -> Any: ...
    @overload
    def put(  # type: ignore[ty:incompatible-method-override]
        self,
        url: str | bytes,
        data: Any = None,
        **kwargs: Unpack[_DataKwargs],
    ) -> Response: ...
    @overload  # type: ignore[override]
    def patch(
        self,
        url: str | bytes,
        data: Any = None,
        **kwargs: Unpack[_DataKwargsWithSchema],
    ) -> Any: ...
    @overload
    def patch(  # type: ignore[ty:incompatible-method-override]
        self,
        url: str | bytes,
        data: Any = None,
        **kwargs: Unpack[_DataKwargs],
    ) -> Response: ...
    @overload  # type: ignore[override]
    def delete(  # type: ignore[override]
        self,
        url: str | bytes,
        **kwargs: Unpack[_RequestKwargsWithSchema],
    ) -> Any: ...
    @overload
    def delete(  # type: ignore[ty:incompatible-method-override]
        self,
        url: str | bytes,
        **kwargs: Unpack[_RequestKwargs],
    ) -> Response: ...
