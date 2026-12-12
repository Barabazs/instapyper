"""Tests for the deprecated xAuth bridge."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import parse_qs

import httpx
import pytest

from instapyper import APIError, AuthenticationError, InstapaperConnectionError, xauth_access_token
from instapyper.xauth import XAUTH_URL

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
    assert 'oauth_consumer_key="ck"' in auth
    assert "oauth_signature=" in auth


def test_warns_deprecated(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=XAUTH_URL, text="oauth_token=t&oauth_token_secret=s")
    with pytest.warns(DeprecationWarning, match="2027-09-30"):
        xauth_access_token("ck", "cs", "u", "p")


@pytest.mark.parametrize("status", [401, 403])
def test_bad_credentials(httpx_mock: HTTPXMock, status: int) -> None:
    httpx_mock.add_response(url=XAUTH_URL, status_code=status, text="Invalid xAuth credentials.")
    with pytest.raises(AuthenticationError, match="Invalid username or password") as info:
        xauth_access_token("ck", "cs", "u", "wrong")
    assert info.value.status == status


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
