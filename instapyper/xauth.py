"""Exchange a username and password for an access token, while Instapaper still allows it.

Instapaper turns xAuth off on 2027-09-30. Until then, the v1 ``oauth_token`` it returns works
as a v2 bearer token, so this is a bridge for people who have no personal access token yet.
This module is deleted in the first release after that date.
"""

from __future__ import annotations

import urllib.parse
import warnings

import httpx
from authlib.integrations.httpx_client import OAuth1Client
from instapaper import APIError, AuthenticationError, InstapaperConnectionError

XAUTH_URL = "https://www.instapaper.com/api/1.1/oauth/access_token"
XAUTH_SHUTDOWN = "2027-09-30"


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

    try:
        with OAuth1Client(
            client_id=consumer_key, client_secret=consumer_secret, timeout=timeout
        ) as client:
            response = client.post(
                XAUTH_URL,
                data={
                    "x_auth_mode": "client_auth",
                    "x_auth_username": username,
                    "x_auth_password": password,
                },
            )
    except httpx.TransportError as error:
        raise InstapaperConnectionError(f"Could not reach Instapaper: {error}") from error

    if response.status_code in (401, 403):
        raise AuthenticationError(
            response.status_code, "Invalid username or password", response.text or None
        )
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
