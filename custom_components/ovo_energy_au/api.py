"""API client for OVO Energy Australia."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import logging
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import aiohttp
import jwt

from .const import (
    API_BASE_URL,
    API_REQUEST_TIMEOUT_SECONDS,
    AUTH_BASE_URL,
    GRAPHQL_URL,
    MAX_CONCURRENT_REQUESTS,
    MIN_REQUEST_INTERVAL_SECONDS,
    OAUTH_AUDIENCE,
    OAUTH_AUTHORIZE_URL,
    OAUTH_CLIENT_ID,
    OAUTH_CONNECTION,
    OAUTH_LOGIN_URL,
    OAUTH_REDIRECT_URI,
    OAUTH_SCOPES,
    OAUTH_TOKEN_URL,
    TOKEN_REFRESH_BUFFER_PERCENT,
    TOKEN_REFRESH_MAX_BUFFER_SECONDS,
    TOKEN_REFRESH_MIN_BUFFER_SECONDS,
)
from .graphql.queries import (
    GET_ACCOUNT_EXTRAS,
    GET_BILLING_OVERVIEW,
    GET_CONTACT_INFO,
    GET_HOURLY_DATA,
    GET_INTERVAL_DATA,
    GET_PRODUCT_AGREEMENTS,
    GET_STATEMENTS,
    GET_USAGE_INFO,
)
from .vehicle import OVOVehicleApiClient

_LOGGER = logging.getLogger(__name__)

_API_TIMEOUT = aiohttp.ClientTimeout(total=API_REQUEST_TIMEOUT_SECONDS, connect=10)
_MAX_OAUTH_REDIRECTS = 10
_MAX_RETRY_AFTER_SECONDS = 5.0


class OVOEnergyAUApiClientError(Exception):
    """General API error."""


class OVOEnergyAUApiClientAuthenticationError(OVOEnergyAUApiClientError):
    """Authentication error."""


class OVOEnergyAUApiClientCommunicationError(OVOEnergyAUApiClientError):
    """Communication error."""


class OVOEnergyAUApiClient:
    """API client for OVO Energy Australia."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        """Initialize the API client."""
        self._session = session
        self._username = username
        self._password = password
        self._access_token: str | None = None
        self._id_token: str | None = None
        self._refresh_token: str | None = None
        self._token_expires_at: datetime | None = None
        self._token_created_at: datetime | None = None
        self._refresh_lock = asyncio.Lock()
        self._last_request_time: float | None = None
        self._rate_limit_lock = asyncio.Lock()
        self._graphql_semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        self._vehicle_last_request_time: float | None = None
        self._vehicle_rate_limit_lock = asyncio.Lock()
        self._vehicle_client = OVOVehicleApiClient(session, self._vehicle_rate_limit)

    # ─── Token management ────────────────────────────────────────────

    @property
    def is_authenticated(self) -> bool:
        """Return True if the client has a valid token."""
        return self._access_token is not None and not self.token_expired

    @property
    def token_expired(self) -> bool:
        """Return True if the token has actually expired (no buffer)."""
        if self._token_expires_at is None:
            return True
        return datetime.now(UTC) >= self._token_expires_at

    @property
    def should_refresh(self) -> bool:
        """Return True if the token should be proactively refreshed."""
        if self._token_expires_at is None:
            return True

        now = datetime.now(UTC)
        if self._token_created_at:
            token_lifetime = (self._token_expires_at - self._token_created_at).total_seconds()
            buffer_seconds = max(
                TOKEN_REFRESH_MIN_BUFFER_SECONDS,
                min(
                    token_lifetime * TOKEN_REFRESH_BUFFER_PERCENT,
                    TOKEN_REFRESH_MAX_BUFFER_SECONDS,
                ),
            )
            # Never let the buffer consume the whole lifetime — a short-lived
            # token would otherwise trigger re-auth on every single request
            if token_lifetime > 0:
                buffer_seconds = min(buffer_seconds, token_lifetime / 2)
        else:
            buffer_seconds = TOKEN_REFRESH_MIN_BUFFER_SECONDS

        return now >= (self._token_expires_at - timedelta(seconds=buffer_seconds))

    def set_tokens(
        self,
        access_token: str,
        id_token: str,
        refresh_token: str | None = None,
        expires_in: int | None = None,
    ) -> None:
        """Set authentication tokens."""
        if (
            not isinstance(access_token, str)
            or not access_token
            or not isinstance(id_token, str)
            or not id_token
            or (refresh_token is not None and not isinstance(refresh_token, str))
        ):
            raise OVOEnergyAUApiClientCommunicationError("Incomplete token response")
        created_at = datetime.now(UTC)

        if expires_in is not None:
            try:
                expires_at = created_at + timedelta(seconds=expires_in)
            except (TypeError, ValueError, OverflowError):
                raise OVOEnergyAUApiClientCommunicationError("Invalid token lifetime") from None
            if isinstance(expires_in, bool) or expires_at <= created_at:
                raise OVOEnergyAUApiClientCommunicationError("Invalid token lifetime")
        else:
            try:
                decoded = jwt.decode(access_token, options={"verify_signature": False})
                exp_timestamp = decoded.get("exp")
                if exp_timestamp:
                    expires_at = datetime.fromtimestamp(exp_timestamp, tz=UTC)
                else:
                    expires_at = created_at + timedelta(hours=1)
            except Exception:
                expires_at = created_at + timedelta(hours=1)

        # Validate the entire response before replacing last-known-good tokens.
        self._access_token = access_token
        self._id_token = id_token
        self._refresh_token = refresh_token
        self._token_created_at = created_at
        self._token_expires_at = expires_at
        token_lifetime = (expires_at - created_at).total_seconds()
        _LOGGER.debug(
            "Tokens set. Lifetime: %d seconds (%.1f hours)",
            token_lifetime,
            token_lifetime / 3600,
        )

    # ─── Authentication ──────────────────────────────────────────────

    async def authenticate_with_password(self, username: str, password: str) -> dict[str, Any]:
        """Authenticate using username and password via Auth0 PKCE flow."""
        code_verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
        code_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode()).digest()
        ).decode().rstrip("=")
        state = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
        nonce = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")

        try:
            # Step 1: Authorize → get auth state
            authorize_params = {
                "client_id": OAUTH_CLIENT_ID,
                "response_type": "code",
                "redirect_uri": OAUTH_REDIRECT_URI,
                "scope": " ".join(OAUTH_SCOPES),
                "audience": OAUTH_AUDIENCE,
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
            authorize_url = OAUTH_AUTHORIZE_URL + "?" + urlencode(authorize_params)

            async with self._session.get(
                authorize_url, allow_redirects=False, timeout=_API_TIMEOUT
            ) as response:
                if response.status in [302, 303]:
                    location = response.headers.get("Location", "")
                    query_params = parse_qs(urlparse(location).query)
                    auth_state = query_params.get("state", [state])[0]
                else:
                    auth_state = state

            # Step 2: Submit credentials
            login_payload = {
                "client_id": OAUTH_CLIENT_ID,
                "redirect_uri": OAUTH_REDIRECT_URI,
                "tenant": "ovoenergyau",
                "response_type": "code",
                "scope": " ".join(OAUTH_SCOPES),
                "audience": OAUTH_AUDIENCE,
                "state": auth_state,
                "nonce": nonce,
                "username": username,
                "password": password,
                "connection": OAUTH_CONNECTION,
            }
            headers = {
                "content-type": "application/json",
                "origin": AUTH_BASE_URL,
                "referer": authorize_url,
            }

            async with self._session.post(
                OAUTH_LOGIN_URL,
                json=login_payload,
                headers=headers,
                allow_redirects=False,
                timeout=_API_TIMEOUT,
            ) as response:
                if 300 <= response.status < 400:
                    raise OVOEnergyAUApiClientCommunicationError("Unexpected redirect from OVO login endpoint")
                if response.status != 200:
                    # Don't include the response body — it may echo request
                    # context (the payload contains the cleartext password)
                    raise OVOEnergyAUApiClientAuthenticationError(
                        f"Login failed with HTTP status {response.status}"
                    )
                text = await response.text()

            # Step 3: Parse HTML form response
            action_match = re.search(r'action="([^"]+)"', text)
            if not action_match:
                raise OVOEnergyAUApiClientAuthenticationError(
                    "Could not find form action in response"
                )

            form_action = html.unescape(action_match.group(1))
            # The returned form contains an authentication ticket. Only submit
            # it to the configured HTTPS issuer, never an arbitrary HTML URL.
            action_url = urlparse(form_action)
            issuer_url = urlparse(AUTH_BASE_URL)
            if (action_url.scheme, action_url.netloc) != (issuer_url.scheme, issuer_url.netloc):
                raise OVOEnergyAUApiClientAuthenticationError("Unexpected OVO login form destination")
            form_data = {}
            for match in re.finditer(
                r'<input[^>]+type="hidden"[^>]+name="([^"]+)"[^>]+value="([^"]*)"',
                text,
                re.DOTALL,
            ):
                form_data[match.group(1)] = html.unescape(match.group(2))

            if not form_data:
                raise OVOEnergyAUApiClientAuthenticationError(
                    "No hidden fields found in login response"
                )

            # Step 4: Submit form → stop at the callback redirect without
            # downloading the MyOVO SPA HTML page.
            redirect_url = urlparse(OAUTH_REDIRECT_URI)
            final_url = await self._follow_oauth_callback(
                form_action,
                form_data,
                issuer_origin=(issuer_url.scheme, issuer_url.netloc),
                redirect_origin=(redirect_url.scheme, redirect_url.netloc),
            )
            query_params = parse_qs(urlparse(final_url).query)

            if "error" in query_params:
                raise OVOEnergyAUApiClientAuthenticationError(
                    "OVO authentication was rejected"
                )

            authorization_code = query_params.get("code", [None])[0]
            if not authorization_code:
                raise OVOEnergyAUApiClientAuthenticationError(
                    "Could not extract authorization code from callback"
                )

            # Step 5: Exchange code for tokens
            callback_state = query_params.get("state", [None])[0]
            if not callback_state or not hmac.compare_digest(callback_state, state):
                raise OVOEnergyAUApiClientAuthenticationError(
                    "OAuth callback state validation failed"
                )

            token_data = await self._exchange_code_for_tokens(
                authorization_code,
                OAUTH_REDIRECT_URI,
                code_verifier,
                expected_nonce=nonce,
            )
            _LOGGER.debug("Successfully authenticated with username/password")
            return token_data

        except OVOEnergyAUApiClientError:
            raise
        except (aiohttp.ClientError, TimeoutError):
            # Transport exceptions can contain callback URLs, codes or tokens.
            raise OVOEnergyAUApiClientCommunicationError("Unable to reach OVO authentication service") from None
        except Exception as err:
            # Static messages only — the login payload holds the cleartext
            # password, so never interpolate exception text into logs here
            _LOGGER.error("Authentication error (%s)", type(err).__name__)
            raise OVOEnergyAUApiClientAuthenticationError(
                "Authentication failed due to an unexpected error"
            ) from None

    async def _exchange_code_for_tokens(
        self,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        expected_nonce: str | None = None,
    ) -> dict[str, Any]:
        """Exchange authorization code for tokens."""
        data = {
            "grant_type": "authorization_code",
            "client_id": OAUTH_CLIENT_ID,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        try:
            async with self._session.post(
                OAUTH_TOKEN_URL, json=data, allow_redirects=False, timeout=_API_TIMEOUT
            ) as response:
                if 300 <= response.status < 400:
                    raise OVOEnergyAUApiClientCommunicationError("Unexpected redirect from OVO token endpoint")
                response.raise_for_status()
                token_data = await response.json()
                if not isinstance(token_data, dict):
                    raise OVOEnergyAUApiClientCommunicationError("Invalid token response")

                if expected_nonce:
                    try:
                        claims = jwt.decode(
                            token_data["id_token"],
                            options={"verify_signature": False},
                        )
                    except (KeyError, jwt.PyJWTError):
                        raise OVOEnergyAUApiClientAuthenticationError(
                            "Could not validate the ID token nonce"
                        ) from None
                    token_nonce = claims.get("nonce")
                    # OVO's Auth0 tenant intermittently omits the nonce claim
                    # from an otherwise valid authorization-code response. The
                    # callback state and PKCE verifier are still validated. If
                    # Auth0 does return a nonce, a mismatch remains fatal.
                    if token_nonce is None:
                        _LOGGER.warning(
                            "OVO ID token omitted its nonce claim; relying on "
                            "validated OAuth state and PKCE"
                        )
                    elif not isinstance(token_nonce, str) or not hmac.compare_digest(
                        token_nonce, expected_nonce
                    ):
                        raise OVOEnergyAUApiClientAuthenticationError(
                            "ID token nonce validation failed"
                        )

                self.set_tokens(
                    access_token=token_data["access_token"],
                    id_token=token_data["id_token"],
                    refresh_token=token_data.get("refresh_token"),
                    expires_in=token_data.get("expires_in"),
                )
                return token_data
        except OVOEnergyAUApiClientError:
            raise
        except (aiohttp.ClientError, TimeoutError):
            raise OVOEnergyAUApiClientCommunicationError(
                "Error communicating with Auth0"
            ) from None
        except Exception:
            raise OVOEnergyAUApiClientAuthenticationError(
                "Error exchanging code for tokens"
            ) from None

    async def refresh_tokens(self) -> dict[str, Any]:
        """Refresh tokens; only an explicit rejection permits password fallback."""
        if not self._refresh_token:
            raise OVOEnergyAUApiClientAuthenticationError("No refresh token available")
        data = {"grant_type": "refresh_token", "client_id": OAUTH_CLIENT_ID, "refresh_token": self._refresh_token}
        try:
            async with self._session.post(
                OAUTH_TOKEN_URL, json=data, allow_redirects=False, timeout=_API_TIMEOUT
            ) as response:
                if 300 <= response.status < 400:
                    raise OVOEnergyAUApiClientCommunicationError("Unexpected redirect from OVO token endpoint")
                if response.status in (401, 403):
                    raise OVOEnergyAUApiClientAuthenticationError("Refresh token rejected")
                if response.status == 400:
                    token_error = await response.json()
                    if isinstance(token_error, dict) and token_error.get("error") == "invalid_grant":
                        raise OVOEnergyAUApiClientAuthenticationError("Refresh token expired or revoked")
                response.raise_for_status()
                token_data = await response.json()
                if not isinstance(token_data, dict):
                    raise OVOEnergyAUApiClientCommunicationError("Invalid token response")
                access_token = token_data.get("access_token")
                id_token = token_data.get("id_token") or self._id_token
                refresh_token = token_data.get("refresh_token") or self._refresh_token
                if not isinstance(access_token, str) or not access_token or not isinstance(id_token, str) or not id_token:
                    raise OVOEnergyAUApiClientCommunicationError("Incomplete token response")
                self.set_tokens(access_token, id_token, refresh_token, token_data.get("expires_in"))
                return token_data
        except OVOEnergyAUApiClientError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
            raise OVOEnergyAUApiClientCommunicationError("Unable to refresh OVO tokens") from None

    # ─── Internal helpers ────────────────────────────────────────────

    async def _ensure_authenticated(self) -> None:
        """Ensure the client is authenticated, refreshing if needed."""
        async with self._refresh_lock:
            if not self._access_token:
                if self._refresh_token:
                    try:
                        await self.refresh_tokens()
                        return
                    except OVOEnergyAUApiClientAuthenticationError:
                        _LOGGER.debug(
                            "Refresh token rejected; falling back to credential login"
                        )
                if self._username and self._password:
                    await self.authenticate_with_password(self._username, self._password)
                    return
                raise OVOEnergyAUApiClientAuthenticationError("Not authenticated")

            if self.should_refresh:
                # Refresh tokens avoid submitting the account password on every
                # five-minute access-token rotation. Fall back to credentials
                # only when Auth0 explicitly rejects the refresh token.
                if self._refresh_token:
                    try:
                        await self.refresh_tokens()
                        return
                    except OVOEnergyAUApiClientAuthenticationError:
                        _LOGGER.debug(
                            "Refresh token rejected; falling back to credential login"
                        )

                if self._username and self._password:
                    await self.authenticate_with_password(self._username, self._password)
                    return
                raise OVOEnergyAUApiClientAuthenticationError(
                    "Token needs refresh but no refresh mechanism is available"
                )

    async def _follow_oauth_callback(
        self,
        form_action: str,
        form_data: dict[str, str],
        *,
        issuer_origin: tuple[str, str],
        redirect_origin: tuple[str, str],
    ) -> str:
        """Submit the Auth0 login form and stop at the callback redirect."""
        current_url = form_action
        method = "POST"
        for _ in range(_MAX_OAUTH_REDIRECTS):
            if method == "POST":
                request = self._session.post(
                    current_url,
                    data=form_data,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    allow_redirects=False,
                    timeout=_API_TIMEOUT,
                )
            else:
                request = self._session.get(
                    current_url,
                    allow_redirects=False,
                    timeout=_API_TIMEOUT,
                )
            async with request as response:
                if 300 <= response.status < 400:
                    location = response.headers.get("Location")
                    if not location:
                        raise OVOEnergyAUApiClientAuthenticationError(
                            "OAuth redirect did not include a destination"
                        )
                    next_url = urljoin(current_url, location)
                    parsed = urlparse(next_url)
                    target_origin = (parsed.scheme, parsed.netloc)
                    if target_origin == redirect_origin:
                        return next_url
                    if target_origin != issuer_origin:
                        raise OVOEnergyAUApiClientAuthenticationError(
                            "Unexpected OVO login redirect destination"
                        )
                    current_url = next_url
                    method = "GET"
                    continue
                return str(response.url)
        raise OVOEnergyAUApiClientAuthenticationError(
            "Too many redirects during OVO authentication"
        )

    async def _rate_limit(self) -> None:
        """Apply rate limiting between GraphQL API requests."""
        async with self._rate_limit_lock:
            if self._last_request_time is not None:
                elapsed = time.monotonic() - self._last_request_time
                if elapsed < MIN_REQUEST_INTERVAL_SECONDS:
                    await asyncio.sleep(MIN_REQUEST_INTERVAL_SECONDS - elapsed)
            self._last_request_time = time.monotonic()

    async def _vehicle_rate_limit(self) -> None:
        """Apply independent pacing to Kaluza/Firestore vehicle requests."""
        async with self._vehicle_rate_limit_lock:
            if self._vehicle_last_request_time is not None:
                elapsed = time.monotonic() - self._vehicle_last_request_time
                if elapsed < MIN_REQUEST_INTERVAL_SECONDS:
                    await asyncio.sleep(MIN_REQUEST_INTERVAL_SECONDS - elapsed)
            self._vehicle_last_request_time = time.monotonic()

    @staticmethod
    def _parse_retry_after(headers: Any) -> float:
        """Parse a bounded numeric Retry-After delay."""
        raw = headers.get("Retry-After") if headers else None
        if isinstance(raw, str):
            try:
                delay = float(raw.strip())
            except ValueError:
                return 1.0
            if delay > 0:
                return min(delay, _MAX_RETRY_AFTER_SECONDS)
        return 1.0

    def _graphql_headers(self, referer_path: str = "/") -> dict[str, str]:
        """Build standard GraphQL request headers.

        Note: OVO's API expects the raw access token without a "Bearer " prefix,
        matching the browser's behavior observed during reverse engineering.
        """
        if not self._access_token or not self._id_token:
            raise OVOEnergyAUApiClientAuthenticationError(
                "Cannot build request headers: not authenticated"
            )
        return {
            "accept": "*/*",
            "authorization": self._access_token,
            "content-type": "application/json",
            "myovo-id-token": self._id_token,
            "origin": API_BASE_URL,
            "referer": f"{API_BASE_URL}{referer_path}",
        }

    async def _graphql_request(
        self,
        operation_name: str,
        query: str,
        variables: dict[str, Any],
        result_key: str,
        referer_path: str = "/",
        allow_null_result: bool = False,
        _retried: bool = False,
    ) -> dict[str, Any] | None:
        """Execute a GraphQL request with unified error handling.

        This eliminates the 30-line copy-pasted error handling from each API method.

        Args:
            operation_name: GraphQL operation name
            query: GraphQL query string
            variables: Query variables
            result_key: Key to extract from data (e.g., "GetIntervalData")
            referer_path: Referer path for headers
            allow_null_result: If True, return {} instead of raising on null result

        Returns:
            The extracted result data

        Raises:
            OVOEnergyAUApiClientAuthenticationError: On auth failures
            OVOEnergyAUApiClientCommunicationError: On network failures
            OVOEnergyAUApiClientError: On GraphQL errors
        """
        await self._ensure_authenticated()

        payload = {
            "operationName": operation_name,
            "variables": variables,
            "query": query,
        }

        retry_after_delay: float | None = None
        try:
            async with self._graphql_semaphore:
                await self._rate_limit()
                async with self._session.post(
                    GRAPHQL_URL,
                    json=payload,
                    headers=self._graphql_headers(referer_path),
                    # aiohttp strips Authorization across origins, but retains our
                    # custom myovo-id-token header. Refuse forwarding credentials.
                    allow_redirects=False,
                    timeout=_API_TIMEOUT,
                ) as response:
                    if 300 <= response.status < 400:
                        raise OVOEnergyAUApiClientCommunicationError("Unexpected redirect from OVO API")
                    if response.status == 429 and not _retried:
                        retry_after_delay = self._parse_retry_after(
                            getattr(response, "headers", None)
                        )
                    else:
                        response.raise_for_status()

                        content_type = response.headers.get("Content-Type", "")
                        if "application/json" not in content_type:
                            raise OVOEnergyAUApiClientCommunicationError(
                                "OVO returned a non-JSON response"
                            )

                        data = await response.json()
                        if not isinstance(data, dict):
                            raise OVOEnergyAUApiClientError("Invalid GraphQL response")

                        # Check for GraphQL errors
                        if data.get("errors"):
                            raise OVOEnergyAUApiClientError("OVO returned GraphQL errors")

                        # Extract result
                        if not isinstance(data.get("data"), dict) or result_key not in data["data"]:
                            raise OVOEnergyAUApiClientError("Invalid response from API")

                        result = data["data"].get(result_key)
                        if result is None:
                            if allow_null_result:
                                _LOGGER.info(
                                    "%s returned null - data may not be available", result_key
                                )
                                return {}
                            raise OVOEnergyAUApiClientError(
                                f"Missing {result_key} in response"
                            )

                        if not isinstance(result, dict):
                            raise OVOEnergyAUApiClientError("Invalid GraphQL result")
                        return result

            if retry_after_delay is not None:
                _LOGGER.debug(
                    "Got 429 from OVO GraphQL (%s), retrying after %.1fs",
                    operation_name,
                    retry_after_delay,
                )
                await asyncio.sleep(retry_after_delay)
                return await self._graphql_request(
                    operation_name, query, variables, result_key,
                    referer_path, allow_null_result, _retried=True,
                )
            raise OVOEnergyAUApiClientCommunicationError("Error communicating with OVO API")

        except OVOEnergyAUApiClientError:
            raise
        except aiohttp.ClientResponseError as err:
            if err.status == 401 and not _retried:
                _LOGGER.debug("Got 401, refreshing token and retrying")
                self._access_token = None  # Force re-auth
                try:
                    await self._ensure_authenticated()
                except OVOEnergyAUApiClientError:
                    raise
                except Exception:
                    # A transport failure does not prove the credentials wrong.
                    raise OVOEnergyAUApiClientCommunicationError(
                        "Unable to refresh authentication after HTTP 401"
                    ) from None
                # Retry the request once
                return await self._graphql_request(
                    operation_name, query, variables, result_key,
                    referer_path, allow_null_result, _retried=True,
                )
            if err.status == 401:
                raise OVOEnergyAUApiClientAuthenticationError(
                    "Authentication failed"
                ) from None
            raise OVOEnergyAUApiClientCommunicationError(
                "Error communicating with OVO API"
            ) from None
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
            raise OVOEnergyAUApiClientCommunicationError(
                "Error communicating with OVO API"
            ) from None

    # ─── Public API methods ──────────────────────────────────────────

    async def get_contact_info(self) -> dict[str, Any]:
        """Get contact information and account details."""
        await self._ensure_authenticated()
        try:
            decoded_id = jwt.decode(self._id_token, options={"verify_signature": False})
            email = decoded_id.get("email")
            if not email:
                raise OVOEnergyAUApiClientError("Email not found in ID token")
        except OVOEnergyAUApiClientError:
            raise
        except Exception:
            raise OVOEnergyAUApiClientError("Error decoding ID token") from None

        return await self._graphql_request(
            operation_name="GetContactInfo",
            query=GET_CONTACT_INFO,
            variables={"input": {"email": email}},
            result_key="GetContactInfo",
        )

    async def get_account_ids(self) -> list[str]:
        """Get all active account IDs."""
        contact_info = await self.get_contact_info()
        accounts = contact_info.get("accounts", [])
        active = [a for a in accounts if not a.get("closed", False)]
        ids = [str(a["id"]) for a in active if a.get("id") is not None]
        if not ids:
            raise OVOEnergyAUApiClientError("No active accounts found")
        return ids

    async def get_account_id(self) -> str:
        """Get the primary active account ID."""
        ids = await self.get_account_ids()
        if len(ids) > 1:
            _LOGGER.warning(
                "Multiple active OVO accounts found (%d); using the first",
                len(ids),
            )
        return ids[0]

    async def get_interval_data(self, account_id: str) -> dict[str, Any]:
        """Get interval data (daily/monthly/yearly) for an account."""
        return await self._graphql_request(
            operation_name="GetIntervalData",
            query=GET_INTERVAL_DATA,
            variables={"input": {"accountId": account_id}},
            result_key="GetIntervalData",
            referer_path="/usage",
        )

    async def get_hourly_data(
        self, account_id: str, start_date: str, end_date: str
    ) -> dict[str, Any]:
        """Get hourly data for a date range (YYYY-MM-DD format)."""
        try:
            datetime.strptime(start_date, "%Y-%m-%d")
            datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError:
            raise OVOEnergyAUApiClientError(
                "Invalid date format (expected YYYY-MM-DD)"
            ) from None

        return await self._graphql_request(
            operation_name="GetHourlyData",
            query=GET_HOURLY_DATA,
            variables={
                "input": {
                    "accountId": account_id,
                    "dateRange": {"startDate": start_date, "endDate": end_date},
                }
            },
            result_key="GetHourlyData",
            referer_path="/usage",
            allow_null_result=True,
        )

    async def get_product_agreements(self, account_id: str) -> dict[str, Any]:
        """Get product agreements (plan information) for an account."""
        result = await self._graphql_request(
            operation_name="GetProductAgreements",
            query=GET_PRODUCT_AGREEMENTS,
            variables={"input": {"id": account_id, "system": "KALUZA"}},
            result_key="GetAccountInfo",
            referer_path="/usage",
        )
        _LOGGER.debug("Fetched product agreements")
        return result

    async def get_statements(self, account_id: str) -> dict[str, Any]:
        """Get billing statements (real bills) for an account."""
        return await self._graphql_request(
            operation_name="GetStatements",
            query=GET_STATEMENTS,
            variables={"input": {"id": account_id, "system": "KALUZA"}},
            result_key="GetAccountInfo",
            referer_path="/billing",
            allow_null_result=True,
        )

    async def get_account_extras(self, account_id: str) -> dict[str, Any]:
        """Get payments + refer-a-friend details for an account."""
        return await self._graphql_request(
            operation_name="GetAccountExtras",
            query=GET_ACCOUNT_EXTRAS,
            variables={"input": {"id": account_id, "system": "KALUZA"}},
            result_key="GetAccountInfo",
            referer_path="/billing",
            allow_null_result=True,
        )

    async def get_billing_overview(self, account_id: str) -> dict[str, Any]:
        """Get direct-debit and unbilled-charge summary for an account."""
        return await self._graphql_request(
            operation_name="GetBillingOverview",
            query=GET_BILLING_OVERVIEW,
            variables={"input": {"id": account_id, "system": "KALUZA"}},
            result_key="GetAccountInfo",
            referer_path="/bills",
            allow_null_result=True,
        )

    async def get_usage_info(self, account_id: str) -> dict[str, Any]:
        """Get usage info (timezone, meter type) for an account."""
        return await self._graphql_request(
            operation_name="GetUsageInfo",
            query=GET_USAGE_INFO,
            variables={"input": {"id": account_id, "system": "KALUZA"}},
            result_key="GetAccountInfo",
            referer_path="/usage",
            allow_null_result=True,
        )

    async def get_vehicle_data(
        self, account_id: str, customer_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Get privacy-filtered, read-only vehicle and charging data."""
        await self._ensure_authenticated()
        if not self._access_token:
            raise OVOEnergyAUApiClientAuthenticationError(
                "Vehicle data requires an authenticated account"
            )
        if customer_id is None:
            contact_info = await self.get_contact_info()
            accounts = contact_info.get("accounts") or []
            account = next(
                (
                    item
                    for item in accounts
                    if isinstance(item, dict)
                    and not item.get("closed", False)
                    and str(item.get("id")) == str(account_id)
                ),
                None,
            )
            customer_id = account.get("customerId") if account else None
        if not isinstance(customer_id, str) or not customer_id.strip():
            raise OVOEnergyAUApiClientError(
                "Vehicle data requires an OVO customer identifier"
            )
        return await self._vehicle_client.async_get_vehicle_data(
            account_id, customer_id
        )

    async def test_connection(self, account_id: str) -> bool:
        """Test the API connection."""
        try:
            await self.get_interval_data(account_id)
            return True
        except Exception as err:
            _LOGGER.error("Connection test failed (%s)", type(err).__name__)
            return False
