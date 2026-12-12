"""Tests for the deprecated xAuth bridge."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote

import httpx
import pytest

from instapyper import APIError, AuthenticationError, InstapaperConnectionError, xauth_access_token
from instapyper.xauth import XAUTH_URL, oauth1_signature

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def test_returns_oauth_token_and_signs_request(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=XAUTH_URL,
        method="POST",
        text="oauth_token=tok%2Fen&oauth_token_secret=sec",
    )

    token = xauth_access_token("ck", "cs", "me@example.com", "pw")

    assert token == "tok/en"
    request = httpx_mock.get_request()
    assert request is not None
    form = parse_qs(request.content.decode())
    assert form == {
        "x_auth_mode": ["client_auth"],
        "x_auth_username": ["me@example.com"],
        "x_auth_password": ["pw"],
    }
    auth = request.headers["Authorization"]
    assert auth.startswith("OAuth ")
    header = {k: unquote(v) for k, v in re.findall(r'(\w+)="([^"]*)"', auth)}
    assert header["oauth_consumer_key"] == "ck"
    assert header["oauth_signature_method"] == "HMAC-SHA1"
    signature = header.pop("oauth_signature")
    signed = {**header, **{k: v[0] for k, v in form.items()}}
    assert signature == oauth1_signature("POST", XAUTH_URL, signed, "cs")


def test_signature_known_vector() -> None:
    """The example request from Twitter's OAuth 1.0a guide. The expected value was checked
    against authlib's RFC 5849 implementation."""
    params = {
        "status": "Hello Ladies + Gentlemen, a signed OAuth request!",
        "include_entities": "true",
        "oauth_consumer_key": "xvz1evFS4wEEPTGEFPHBog",
        "oauth_nonce": "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg",
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": "1318622958",
        "oauth_token": "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
        "oauth_version": "1.0",
    }
    signature = oauth1_signature(
        "POST",
        "https://api.twitter.com/1.1/statuses/update.json",
        params,
        "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
        "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE",
    )
    assert signature == "hCtSmYh+iHYCEqBWrE7C7hYmtUk="


@pytest.mark.parametrize(
    ("url", "extra"),
    [
        ("HTTPS://Example.COM:443/p", {}),  # default port dropped, scheme and host lowercased
        ("https://example.com/p?b=2&a=1", {"a": "1", "b": "2"}),  # query joins the params
    ],
)
def test_signature_normalizes_url(url: str, extra: dict[str, str]) -> None:
    base = {"oauth_consumer_key": "k", **extra}
    assert oauth1_signature("GET", url, {"oauth_consumer_key": "k"}, "s") == oauth1_signature(
        "GET", "https://example.com/p", base, "s"
    )


def test_signature_encodes_reserved_characters() -> None:
    """Values with characters that urlencode leaves alone (or turns into '+') must differ."""
    plain = oauth1_signature("POST", XAUTH_URL, {"x": "a b"}, "s")
    assert plain != oauth1_signature("POST", XAUTH_URL, {"x": "a+b"}, "s")
    assert oauth1_signature("POST", XAUTH_URL, {"x": "it's"}, "s'") != oauth1_signature(
        "POST", XAUTH_URL, {"x": "its"}, "s"
    )


def test_warns_deprecated(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=XAUTH_URL, text="oauth_token=t&oauth_token_secret=s")
    with pytest.warns(DeprecationWarning, match="2027-09-30"):
        xauth_access_token("ck", "cs", "u", "p")


def test_bad_credentials(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=XAUTH_URL, status_code=401, text="Invalid xAuth credentials.")
    with pytest.raises(AuthenticationError, match="Invalid username or password") as info:
        xauth_access_token("ck", "cs", "u", "wrong")
    assert info.value.status == 401
    assert "Instapaper said: Invalid xAuth credentials." in str(info.value)


def test_forbidden_mentions_the_consumer_key(httpx_mock: HTTPXMock) -> None:
    # A 403 can mean the consumer key isn't enabled for xAuth, which no password fixes.
    httpx_mock.add_response(url=XAUTH_URL, status_code=403, text="Not allowed.")
    with pytest.raises(AuthenticationError, match="consumer key is allowed to use xAuth") as info:
        xauth_access_token("ck", "cs", "u", "p")
    assert info.value.status == 403
    assert "Instapaper said: Not allowed." in str(info.value)


def test_error_never_repeats_the_password(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=XAUTH_URL, status_code=401, text="Bad password hunter2 for u")
    with pytest.raises(AuthenticationError) as info:
        xauth_access_token("ck", "cs", "u", "hunter2")
    assert "hunter2" not in str(info.value)
    assert "Bad password *** for u" in str(info.value)


def test_error_without_body(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=XAUTH_URL, status_code=401)
    with pytest.raises(AuthenticationError) as info:
        xauth_access_token("ck", "cs", "u", "p")
    assert str(info.value).endswith("Invalid username or password")


def test_other_error_status(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=XAUTH_URL, status_code=500, text="oops")
    with pytest.raises(APIError) as info:
        xauth_access_token("ck", "cs", "u", "p")
    assert info.value.status == 500
    assert not isinstance(info.value, AuthenticationError)


def test_response_without_token(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=XAUTH_URL, text="something=else")
    with pytest.raises(APIError, match="no oauth_token"):
        xauth_access_token("ck", "cs", "u", "p")


def test_connection_error(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_exception(httpx.ConnectError("down"))
    with pytest.raises(InstapaperConnectionError):
        xauth_access_token("ck", "cs", "u", "p")


def test_requires_consumer_credentials() -> None:
    with pytest.raises(ValueError, match="consumer_key and consumer_secret"):
        xauth_access_token("", "cs", "u", "p")
