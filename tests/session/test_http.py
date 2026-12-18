from __future__ import annotations

from contextlib import closing, nullcontext
from socket import AF_INET, AF_INET6
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock, PropertyMock, call

import freezegun
import pytest
from curl_cffi import CurlOpt
from curl_cffi.requests.exceptions import Timeout

from streamlink.exceptions import PluginError, StreamlinkDeprecationWarning
from streamlink.packages.requests_file import FileAdapter
from streamlink.session.http import HTTPSession, SSLContextAdapter, TLSNoDHAdapter, TLSSecLevel1Adapter
from streamlink.session.http_models import HTTPAdapter, Request, Response
from streamlink.session.http_useragents import DEFAULT
from tests import http_mock as rm


if TYPE_CHECKING:
    from pathlib import Path


does_not_raise = nullcontext()


class TestURLEncoding:
    # noinspection PyNestedDecorators
    @pytest.fixture(scope="class")
    @classmethod
    def httpsession(cls) -> HTTPSession:
        return HTTPSession()

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            pytest.param(
                "https://foo/bar%3F?baz%21",
                "https://foo/bar%3F?baz%21",
                id="keep-encoded-reserved-characters",
            ),
            pytest.param(
                "https://foo/%62%61%72?%62%61%7A",
                "https://foo/bar?baz",
                id="decode-encoded-unreserved-characters",
            ),
            pytest.param(
                "https://foo/bär?bäz",
                "https://foo/b%C3%A4r?b%C3%A4z",
                id="encode-other-characters",
            ),
            pytest.param(
                "https://foo/b%c3%a4r?b%c3%a4z",
                "https://foo/b%c3%a4r?b%c3%a4z",
                id="keep-percent-encodings-with-lowercase-characters",
            ),
            pytest.param(
                "https://foo/b%C3%A4r?b%C3%A4z",
                "https://foo/b%C3%A4r?b%C3%A4z",
                id="keep-percent-encodings-with-uppercase-characters",
            ),
            pytest.param(
                "https://foo/%?%",
                "https://foo/%25?%25",
                id="empty-percent-encodings-without-valid-encodings",
            ),
            pytest.param(
                "https://foo/%0?%0",
                "https://foo/%250?%250",
                id="incomplete-percent-encodings-without-valid-encodings",
            ),
            pytest.param(
                "https://foo/%zz?%zz",
                "https://foo/%25zz?%25zz",
                id="invalid-percent-encodings-without-valid-encodings",
            ),
            pytest.param(
                "https://foo/%3F%?%3F%",
                "https://foo/%253F%25?%253F%25",
                id="empty-percent-encodings-with-valid-encodings",
            ),
            pytest.param(
                "https://foo/%3F%0?%3F%0",
                "https://foo/%253F%250?%253F%250",
                id="incomplete-percent-encodings-with-valid-encodings",
            ),
            pytest.param(
                "https://foo/%3F%zz?%3F%zz",
                "https://foo/%253F%25zz?%253F%25zz",
                id="invalid-percent-encodings-with-valid-encodings",
            ),
        ],
    )
    def test_encode_invalid_chars(self, httpsession: HTTPSession, url: str, expected: str):
        req = Request(method="GET", url=url)
        prep = httpsession.prepare_request(req)
        assert prep.url == expected


class TestHTTPSession:
    def test_session_init(self):
        session = HTTPSession()
        assert session.headers.get("User-Agent") == DEFAULT
        assert session.timeout == 20.0  # ruff: ignore[float-equality-comparison]
        assert "file://" in session.adapters.keys()

    @pytest.mark.parametrize("verb", ["get", "post", "head", "options", "put", "patch", "delete"])
    def test_http_verbs(self, requests_mock: rm.Mocker, verb: str):
        mocked = requests_mock.register_uri(verb, "http://localhost", text="OK")
        session = HTTPSession()
        method = getattr(session, verb)
        assert callable(method)
        res = method("http://localhost")
        assert isinstance(res, Response)
        assert res.text == "OK"
        assert mocked.call_count == 1

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            pytest.param(
                {"one": "three", "foo": "bar"},
                "http://localhost/path?one=two&foo=bar",
                id="mapping",
            ),
            pytest.param(
                [("one", "three"), ("foo", "bar")],
                "http://localhost/path?one=two&foo=bar",
                id="list",
            ),
            pytest.param(
                (("one", "three"), ("foo", "bar")),
                "http://localhost/path?one=two&foo=bar",
                id="tuple",
            ),
            pytest.param(
                "one=three&foo=bar",
                "http://localhost/path?one=two",
                id="str",
            ),
            pytest.param(
                b"one=three&foo=bar",
                "http://localhost/path?one=two",
                id="bytes",
            ),
        ],
    )
    def test_session_keyword(self, requests_mock: rm.Mocker, params: Any, expected: str):
        session_one = HTTPSession()
        session_two = HTTPSession()
        requests_mock.register_uri("GET", "http://localhost/path")
        session_two.headers.update({"User-Agent": "foo"})
        session_two.params.update({"one": "two"})  # type: ignore[union-attr, ty:missing-union-attribute]
        res = session_one.get(
            "http://localhost/path",
            headers={"User-Agent": "bar", "X-Foo": "bar"},
            params=params,
            session=session_two,
        )
        assert res.request is not None
        assert res.request.headers["User-Agent"] == "foo"
        assert res.request.headers["X-Foo"] == "bar"
        assert res.request.url == expected

    def test_read_timeout(self, monkeypatch: pytest.MonkeyPatch):
        mock_sleep = Mock()
        mock_request = Mock(side_effect=Timeout("timeout", 0))
        monkeypatch.setattr("streamlink.session.http.time", SimpleNamespace(sleep=mock_sleep))
        monkeypatch.setattr("streamlink.session.http.HTTPSession._request_following_redirects", mock_request)

        session = HTTPSession()
        with pytest.raises(PluginError, match=r"^Unable to open URL: http://localhost/") as err:
            session.get("http://localhost/", timeout=123, retries=3, retry_backoff=2, retry_max_backoff=5)
        oerr = getattr(err.value, "err", None)
        assert isinstance(oerr, Timeout)
        assert err.value.__context__ is oerr

        assert mock_request.call_count == 4
        assert all(item.kwargs["timeout"] == 123 for item in mock_request.call_args_list)
        assert mock_sleep.call_args_list == [
            call(2),
            call(4),
            call(5),
        ]

    @pytest.mark.parametrize("encoding", ["UTF-32BE", "UTF-32LE", "UTF-16BE", "UTF-16LE", "UTF-8"])
    def test_determine_json_encoding(self, recwarn: pytest.WarningsRecorder, encoding: str):
        data = "Hello world, Γειά σου Κόσμε, こんにちは世界".encode(encoding)  # ruff: ignore[ambiguous-unicode-character-string]
        assert HTTPSession.determine_json_encoding(data) == encoding
        assert [(record.category, str(record.message)) for record in recwarn.list] == [
            (StreamlinkDeprecationWarning, "Deprecated HTTPSession.determine_json_encoding() call"),
        ]

    @pytest.mark.parametrize(
        ("encoding", "override"),
        [
            ("utf-32-be", None),
            ("utf-32-le", None),
            ("utf-16-be", None),
            ("utf-16-le", None),
            ("utf-8", None),
            # With byte order mark (BOM)
            ("utf-16", None),
            ("utf-32", None),
            ("utf-8-sig", None),
            # Override
            ("utf-8", "utf-8"),
            ("cp949", "cp949"),
        ],
    )
    def test_json(self, monkeypatch: pytest.MonkeyPatch, encoding: str, override: str | None):
        mock_content = PropertyMock(return_value='{"test": "Α and Ω"}'.encode(encoding))  # ruff: ignore[ambiguous-unicode-character-string]
        monkeypatch.setattr("streamlink.session.http_models.Response.content", mock_content)

        res = Response()
        res.encoding = override

        assert HTTPSession.json(res) == {"test": "Α and Ω"}  # ruff: ignore[ambiguous-unicode-character-string]

    @pytest.mark.parametrize(
        ("content_type", "encoding", "content", "expected"),
        [
            pytest.param(
                "text/html",
                None,
                b"B\xe4r",
                "ISO-8859-1",
                id="default-iso-8859-1-charset-for-text",
            ),
            pytest.param(
                "application/json",
                None,
                b"B\xc3\xa4r",
                "utf-8",
                id="default-utf-8-charset-for-json",
            ),
            pytest.param(
                'text/html; charset="ISO-8859-1"',
                None,
                b"B\xe4r",
                "ISO-8859-1",
                id="declared-iso-8859-1-charset",
            ),
            pytest.param(
                'text/html; charset="utf-8"',
                None,
                b"B\xc3\xa4r",
                "utf-8",
                id="declared-utf-8-charset",
            ),
            pytest.param(
                "text/html",
                "utf-8",
                b"B\xc3\xa4r",
                "utf-8",
                id="override-missing-charset",
            ),
            pytest.param(
                'text/html; charset="ISO-8859-1"',
                "utf-8",
                b"B\xc3\xa4r",
                "utf-8",
                id="override-incorrect-charset",
            ),
            pytest.param(
                'text/html; charset="utf-8"',
                "utf-8",
                b"B\xc3\xa4r",
                "utf-8",
                id="override-same-charset",
            ),
        ],
    )
    @pytest.mark.parametrize("method", ["get", "post", "head", "put", "patch", "delete"])
    def test_encoding_override(
        self,
        requests_mock: rm.Mocker,
        method: str,
        content_type: str,
        encoding: str,
        content: bytes,
        expected: str,
    ):
        requests_mock.register_uri(rm.ANY, "http://mocked", headers={"Content-Type": content_type}, content=content)
        httpsession = HTTPSession()
        res = getattr(httpsession, method)("http://mocked", encoding=encoding)
        assert res.encoding == expected
        assert res.text == "Bär"

    @pytest.mark.parametrize(
        ("interface", "expected"),
        [
            pytest.param(None, None, id="none"),
            pytest.param("", None, id="empty"),
            pytest.param("0.0.0.0", "host!0.0.0.0", id="ipv4"),
            pytest.param("::1", "host!::1", id="ipv6"),
            pytest.param("my-interface", "if!my-interface", id="iface", marks=pytest.mark.posix_only),
            pytest.param("if!my-interface", "if!my-interface", id="iface-prefix"),
            pytest.param("host!foo", "host!foo", id="host-prefix"),
            pytest.param("ifhost!my-interface!0.0.0.0", "ifhost!my-interface!0.0.0.0", id="ifhost-prefix"),
            pytest.param("my-interface", "host!my-interface", id="win32-iface", marks=pytest.mark.windows_only),
        ],
    )
    def test_set_interface(self, interface: str | None, expected: str | None):
        session = HTTPSession()
        session.set_interface(interface=interface)
        assert session.interface == expected
        session.set_interface(interface=None)
        assert session.interface is None

    def test_set_address_family(self):
        session = HTTPSession()
        assert CurlOpt.IPRESOLVE not in session.curl_options
        session.set_address_family(family=AF_INET)
        assert session.curl_options[CurlOpt.IPRESOLVE] == 1
        session.set_address_family(family=AF_INET6)
        assert session.curl_options[CurlOpt.IPRESOLVE] == 2
        session.set_address_family(family=None)
        assert CurlOpt.IPRESOLVE not in session.curl_options

    def test_disable_dh(self):
        session = HTTPSession()
        assert type(session.adapters["https://"]) is HTTPAdapter
        session.disable_dh(disable=True)
        assert type(session.adapters["https://"]) is TLSNoDHAdapter
        session.disable_dh(disable=False)
        assert type(session.adapters["https://"]) is HTTPAdapter


class TestRedirect:
    @pytest.mark.parametrize(
        ("source", "target", "location", "raises"),
        [
            pytest.param("http://foo", "http://foo/bar", "bar", does_not_raise, id="no-scheme"),
            pytest.param("http://foo", "http://foo/bar", "/bar", does_not_raise, id="no-scheme2"),
            pytest.param("http://foo", "http://bar", "//bar", does_not_raise, id="same-scheme"),
            pytest.param("http://foo", "http://bar", None, does_not_raise, id="http-to-http"),
            pytest.param("https://foo", "https://bar", None, does_not_raise, id="https-to-https"),
            pytest.param("file://foo", "file://bar", None, does_not_raise, id="file-to-file"),
            pytest.param("http://foo", "https://bar", None, does_not_raise, id="http-to-https"),
            pytest.param("custom://foo", "https://bar", None, does_not_raise, id="custom-to-https"),
            pytest.param(
                "https://foo/abc",
                "http://bar/xyz",
                None,
                pytest.raises(PluginError, match=r"Disallowed redirection to http:// URL from https://foo/abc"),
                id="https-to-http",
            ),
            pytest.param(
                "custom://foo/abc",
                "http://bar/xyz",
                None,
                pytest.raises(PluginError, match=r"Disallowed redirection to http:// URL from custom://foo/abc"),
                id="custom-to-http",
            ),
            pytest.param(
                "http://foo/abc",
                "file://bar/xyz",
                None,
                pytest.raises(PluginError, match=r"Disallowed redirection to file:// URL from http://foo/abc"),
                id="http-to-file",
            ),
            pytest.param(
                "https://foo/abc",
                "file://bar/xyz",
                None,
                pytest.raises(PluginError, match=r"Disallowed redirection to file:// URL from https://foo/abc"),
                id="https-to-file",
            ),
        ],
    )
    def test_scheme(
        self,
        requests_mock: rm.Mocker,
        source: str,
        target: str,
        location: str | None,
        raises: nullcontext,
    ):
        session = HTTPSession()
        requests_mock.get(target, text="data")
        requests_mock.get(source, status_code=301, headers={"Location": location or target})
        with raises:
            assert session.get(source).text == "data"

    @pytest.mark.parametrize("target", ["http", "file"])
    def test_two_hops(self, requests_mock: rm.Mocker, target: str):
        session = HTTPSession()
        mocked = requests_mock.get(f"{target}://three/", text="data")
        requests_mock.get("https://two/", status_code=301, headers={"Location": f"{target}://three/"})
        requests_mock.get("https://one/", status_code=301, headers={"Location": "https://two/"})
        with pytest.raises(PluginError, match=rf"Disallowed redirection to {target}:// URL from https://two/"):
            session.get("https://one/")
        assert mocked.call_count == 0

    @pytest.mark.parametrize(
        ("target", "has_next"),
        [
            pytest.param("http", False, id="http"),
            pytest.param("https", True, id="https"),
            pytest.param("file", False, id="file"),
        ],
    )
    def test_allow_redirects_false(self, requests_mock: rm.Mocker, target: str, has_next: bool):
        session = HTTPSession()
        mocked = requests_mock.get(f"{target}://two/", text="data")
        requests_mock.get("https://one/", status_code=301, text="redirect", headers={"Location": f"{target}://two/"})
        resp = session.get("https://one/", allow_redirects=False)
        assert resp.text == "redirect"
        assert (resp.next is not None) is has_next
        assert mocked.call_count == 0

    def test_no_redirect_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.chdir(tmp_path)
        one = tmp_path / "one"
        two = tmp_path / "two"
        one.symlink_to(two)
        two.write_bytes(b"data")

        session = HTTPSession()
        assert isinstance(session.adapters.get("file://"), FileAdapter)
        for file in ("one", "two"):
            with closing(session.get(f"file://./{file}")) as resp:
                assert not resp.is_redirect
                assert resp.content == b"data"


class TestHTTPCookies:
    def test_invalid_file(self, tmp_path: Path):
        session = HTTPSession()
        cookies_file = tmp_path / "invalid-file"
        with pytest.raises(FileNotFoundError, match=r" is not a valid cookies file path$"):
            session.set_cookies_from_file(cookies_file)
        assert session.cookies == {}

    def test_invalid_format(self, tmp_path: Path):
        session = HTTPSession()
        cookies_file = tmp_path / "invalid-file"
        cookies_file.write_text("""foo\nbar\n""")
        with pytest.raises(Exception, match=r" does not look like a Netscape format cookies file$"):
            session.set_cookies_from_file(cookies_file)
        assert session.cookies == {}

    @freezegun.freeze_time("2000-01-01T00:00:00Z")
    def test_cookies(self, tmp_path: Path, requests_mock: rm.Mocker):
        session = HTTPSession()
        cookies_file = tmp_path / "cookies.txt"
        content = "".join([
            "# Netscape HTTP Cookie File\n",
            "host.local	FALSE	/a	FALSE	946684801	foo	bar\n",
            "host.local	FALSE	/b	FALSE	946684801	baz	qux\n",
            "host.local	FALSE	/	FALSE	946684799	expired	1\n",
            ".host.tld	TRUE	/	TRUE	946684801	abc	def\n",
        ])
        cookies_file.write_text(content)
        session.set_cookies_from_file(cookies_file)
        assert session.cookies.get_dict(domain="host.local") == {
            "foo": "bar",
            "baz": "qux",
        }
        assert session.cookies.get_dict(domain="host.local", path="/a") == {
            "foo": "bar",
        }
        assert session.cookies.get_dict(domain=".host.tld") == {
            "abc": "def",
        }

        matcher = requests_mock.register_uri(rm.ANY, rm.ANY, status_code=200)

        # domain, path, expired
        assert session.get("http://host.local/a").status_code == 200
        assert matcher.request_history[-1]._request.headers.get("cookie") == "foo=bar"
        assert session.get("http://host.local/b").status_code == 200
        assert matcher.request_history[-1]._request.headers.get("cookie") == "baz=qux"
        assert session.get("http://foo.host.local/").status_code == 200
        assert matcher.request_history[-1]._request.headers.get("cookie") is None

        # subdomain, secure
        assert session.get("https://sub.host.tld/").status_code == 200
        assert matcher.request_history[-1]._request.headers.get("cookie") == "abc=def"
        assert session.get("http://sub.host.tld/").status_code == 200
        assert matcher.request_history[-1]._request.headers.get("cookie") is None

    @freezegun.freeze_time("2000-01-01T00:00:00Z")
    def test_cookies_override(self, tmp_path: Path):
        session = HTTPSession()
        file_a = tmp_path / "a"
        file_b = tmp_path / "b"
        file_a.write_text(
            "".join([
                "# Netscape HTTP Cookie File\n",
                "host.local	FALSE	/	FALSE	946684801	foo	bar\n",
                "host.local	FALSE	/	FALSE	946684801	abc	def\n",
            ]),
        )
        file_b.write_text(
            "".join([
                "# Netscape HTTP Cookie File\n",
                "host.local	FALSE	/	FALSE	946684801	foo	baz\n",
            ]),
        )

        assert session.cookies.get_dict(domain="host.local") == {}
        session.set_cookies_from_file(file_a)
        assert session.cookies.get_dict(domain="host.local") == {
            "foo": "bar",
            "abc": "def",
        }
        session.set_cookies_from_file(file_b)
        assert session.cookies.get_dict(domain="host.local") == {
            "foo": "baz",
            "abc": "def",
        }


class TestHTTPAdapters:
    @pytest.mark.parametrize(
        ("adapter", "expected"),
        [
            pytest.param(HTTPAdapter, {}, id="default"),
            pytest.param(SSLContextAdapter, {CurlOpt.SSL_CIPHER_LIST: "ALL:!SHA1:!aPSK"}, id="sslcontext"),
            pytest.param(TLSNoDHAdapter, {CurlOpt.SSL_CIPHER_LIST: "ALL:!SHA1:!aPSK:!DHE"}, id="no-dh"),
            pytest.param(TLSSecLevel1Adapter, {CurlOpt.SSL_CIPHER_LIST: "ALL:!aPSK"}, id="seclevel1"),
        ],
    )
    def test_curl_options(self, adapter: type[HTTPAdapter], expected: dict):
        assert adapter().get_curl_options() == expected
