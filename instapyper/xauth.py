"""Exchange a username and password for an access token, while Instapaper still allows it.

Instapaper turns xAuth off on 2027-09-30. Until then, the v1 ``oauth_token`` it returns works
as a v2 bearer token, so this is a bridge for people who have no personal access token yet.
This module is deleted in the first release after that date.

The one request it makes is signed with OAuth 1.0a HMAC-SHA1 (RFC 5849), implemented here
with the standard library so the bridge needs no OAuth dependency.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
import urllib.parse
import warnings
from typing import TYPE_CHECKING

import httpx
from instapaper import APIError, AuthenticationError, InstapaperConnectionError

if TYPE_CHECKING:
    from collections.abc import Mapping

XAUTH_URL = "https://www.instapaper.com/api/1.1/oauth/access_token"
XAUTH_SHUTDOWN = "2027-09-30"


def _encode(value: str) -> str:
    """RFC 5849 section 3.6 percent-encoding: everything but unreserved characters."""
    return urllib.parse.quote(value, safe="~")


def oauth1_signature(
    method: str,
    url: str,
    params: Mapping[str, str],
    consumer_secret: str,
    token_secret: str = "",
) -> str:
    """The HMAC-SHA1 signature of a request (RFC 5849 section 3.4).

    ``params`` holds the oauth_* protocol parameters and any form body parameters. Query
    parameters are taken from ``url``.
    """
    parts = urllib.parse.urlsplit(url)
    pairs = [*urllib.parse.parse_qsl(parts.query, keep_blank_values=True), *params.items()]
    normalized = "&".join(f"{k}={v}" for k, v in sorted((_encode(k), _encode(v)) for k, v in pairs))

    host = parts.hostname or ""
    port = parts.port
    if port and not (
        (parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443)
    ):
        host = f"{host}:{port}"
    base_url = f"{parts.scheme.lower()}://{host.lower()}{parts.path or '/'}"

    base_string = "&".join((method.upper(), _encode(base_url), _encode(normalized)))
    key = f"{_encode(consumer_secret)}&{_encode(token_secret)}"
    digest = hmac.new(key.encode(), base_string.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def _authorization_header(
    url: str, consumer_key: str, consumer_secret: str, form: Mapping[str, str]
) -> str:
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_version": "1.0",
    }
    oauth["oauth_signature"] = oauth1_signature("POST", url, {**oauth, **form}, consumer_secret)
    return "OAuth " + ", ".join(f'{_encode(k)}="{_encode(v)}"' for k, v in oauth.items())


def xauth_access_token(
    consumer_key: str,
    consumer_secret: str,
    username: str,
    password: str,
    *,
    timeout: float = 30.0,
) -> str:
    """Log in with a username and password and return an access token for API v2.

    Deprecated: Instapaper turns xAuth off on 2027-09-30. Generate a personal access token on
    your application's page instead, or use the OAuth 2 flow (``instapyper.OAuth``).

    Raises:
        AuthenticationError: The username, password, or consumer credentials were rejected.
        APIError: Instapaper answered with another error status.
        InstapaperConnectionError: Instapaper could not be reached.
    """
    warnings.warn(
        f"xAuth is turned off on {XAUTH_SHUTDOWN}. Use a personal access token or OAuth 2 instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    if not consumer_key or not consumer_secret:
        raise ValueError("consumer_key and consumer_secret are required")

    form = {
        "x_auth_mode": "client_auth",
        "x_auth_username": username,
        "x_auth_password": password,
    }
    headers = {
        "Authorization": _authorization_header(XAUTH_URL, consumer_key, consumer_secret, form)
    }
    try:
        response = httpx.post(XAUTH_URL, data=form, headers=headers, timeout=timeout)
    except httpx.TransportError as error:
        raise InstapaperConnectionError(f"Could not reach Instapaper: {error}") from error

    if response.status_code in (401, 403):
        # Instapaper doesn't document which of the two means a wrong password, and a 403 can also
        # mean the consumer key isn't enabled for xAuth, so say so and pass on its own words.
        if response.status_code == 401:
            message = "Invalid username or password"
        else:
            message = (
                "Login refused: check the username and password, "
                "and that this consumer key is allowed to use xAuth"
            )
        detail = response.text.strip()
        if password:
            detail = detail.replace(password, "***")  # never let an echoed password into a message
        if detail:
            message = f"{message} (Instapaper said: {detail[:200]})"
        raise AuthenticationError(response.status_code, message, response.text or None)
    if response.status_code != 200:
        raise APIError(
            response.status_code,
            f"xAuth login failed with status {response.status_code}",
            response.text or None,
        )

    token = urllib.parse.parse_qs(response.text).get("oauth_token", [""])[0]
    if not token:
        raise APIError(response.status_code, "The xAuth response had no oauth_token", response.text)
    return token
