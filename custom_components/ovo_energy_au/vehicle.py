"""Read-only Kaluza vehicle API support for OVO Energy Australia.

The MyOVO EV dashboard uses a short-lived Firebase/Kaluza token obtained from
the authenticated OVO account.  This module mirrors the dashboard's GET-only
requests and deliberately removes identifiers and location data before the
result reaches Home Assistant.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

import aiohttp
import jwt

from .const import (
    API_BASE_URL,
    AU_TIMEZONE,
    AUTH_BASE_URL,
    MAX_CONCURRENT_REQUESTS,
    VEHICLE_REQUEST_TIMEOUT_SECONDS,
)

FLEX_API_BASE_URL = "https://d2v.api.aus-se1.flex.kaluza.com"
FIRESTORE_BASE_URL = (
    "https://firestore.googleapis.com/v1/projects/"
    "flex-aus-se1-firebase-prod/databases/(default)/documents"
)
KALUZA_AUTH_BASE_URL = "https://kaluza-customer.ovoenergy.com.au"
KALUZA_AUTHORIZE_URL = f"{KALUZA_AUTH_BASE_URL}/authorize"
KALUZA_TOKEN_URL = f"{KALUZA_AUTH_BASE_URL}/oauth/token"
KALUZA_CLIENT_ID = "hF6I8TSUBXeMsyRQDv3mCCqRxHAYPtQ8"
KALUZA_AUDIENCE = "kaluza-external-api"
KALUZA_CONNECTION = "oea-customer-oidc"
KALUZA_REDIRECT_URI = f"{API_BASE_URL}?login=kapi"
KALUZA_SCOPES = ("openid", "profile", "email", "offline_access")

_VEHICLE_TIMEOUT = aiohttp.ClientTimeout(
    total=VEHICLE_REQUEST_TIMEOUT_SECONDS, connect=10
)
_MAX_SSO_REDIRECTS = 10

RateLimiter = Callable[[], Awaitable[None]]


class OVOVehicleApiError(Exception):
    """Base error for the optional vehicle data source."""


class OVOVehicleAuthenticationError(OVOVehicleApiError):
    """The short-lived Kaluza/Firebase token was rejected."""


class OVOVehicleCommunicationError(OVOVehicleApiError):
    """A vehicle endpoint could not be reached or decoded."""


class OVOVehicleAuthorizationUnavailable(OVOVehicleCommunicationError):
    """Separate vehicle authorization failed after one recovery attempt."""


def _token_cache_expiry(expires_in: Any) -> datetime:
    """Validate the lifetime before caching, with room for proactive refresh."""
    try:
        lifetime = int(expires_in)
        if isinstance(expires_in, bool) or lifetime <= 0:
            raise ValueError
        # A short-lived token must not remain cached beyond its actual expiry.
        buffer_seconds = min(60, lifetime / 2)
        return datetime.now(UTC) + timedelta(seconds=lifetime - buffer_seconds)
    except (TypeError, ValueError, OverflowError):
        raise OVOVehicleCommunicationError("Invalid vehicle token lifetime") from None


def decode_firestore_value(value: dict[str, Any] | None) -> Any:
    """Decode one Firestore REST value into ordinary Python data."""
    if not isinstance(value, dict):
        return None
    if "nullValue" in value:
        return None
    if "booleanValue" in value:
        return bool(value["booleanValue"])
    if "integerValue" in value:
        try:
            return int(value["integerValue"])
        except (TypeError, ValueError):
            return None
    if "doubleValue" in value:
        try:
            return float(value["doubleValue"])
        except (TypeError, ValueError):
            return None
    for key in ("stringValue", "timestampValue"):
        if key in value:
            return value[key]
    if "arrayValue" in value:
        values = (value.get("arrayValue") or {}).get("values") or []
        return [decode_firestore_value(item) for item in values]
    if "mapValue" in value:
        fields = (value.get("mapValue") or {}).get("fields") or {}
        return {key: decode_firestore_value(item) for key, item in fields.items()}
    return None


def decode_firestore_documents(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Decode Firestore documents while retaining IDs only for local matching."""
    documents: list[dict[str, Any]] = []
    rows = (payload or {}).get("documents", [])
    if not isinstance(rows, list) or (payload and "documents" not in payload):
        raise OVOVehicleCommunicationError("Invalid vehicle collection")
    for document in rows:
        if not isinstance(document, dict) or not isinstance(document.get("fields", {}), dict):
            raise OVOVehicleCommunicationError("Invalid vehicle document")
        fields = {
            key: decode_firestore_value(value)
            for key, value in (document.get("fields") or {}).items()
        }
        name = document.get("name")
        fields["_document_id"] = name.rsplit("/", 1)[-1] if isinstance(name, str) else ""
        documents.append(fields)
    return documents


def _epoch_to_iso(value: Any) -> str | None:
    """Convert a seconds-or-milliseconds epoch to a UTC ISO timestamp."""
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return None
    if timestamp > 10_000_000_000:
        timestamp /= 1000
    try:
        return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _device_hash(account_id: str, device_id: str) -> str:
    """Return a stable opaque entity identifier, never the Kaluza device ID."""
    return hashlib.sha256(f"{account_id}:{device_id}".encode()).hexdigest()[:16]


def _normalise_cost(cost: Any) -> float | None:
    if isinstance(cost, dict):
        cost = cost.get("value")
    try:
        return round(float(cost), 2)
    except (TypeError, ValueError):
        return None


def _normalise_energy_block(block: Any) -> dict[str, Any]:
    """Keep the useful, non-identifying portion of a KAPI energy block."""
    if not isinstance(block, dict):
        return {}
    imported = (((block.get("totals") or {}).get("total") or {}).get("imported") or {})
    rates = []
    for item in imported.get("rates") or []:
        if not isinstance(item, dict):
            continue
        rate = item.get("rate") or {}
        rates.append(
            {
                "timing_category": rate.get("timingCategory"),
                "kwh": item.get("kwh"),
                "cost_aud": _normalise_cost(item.get("cost")),
            }
        )
    source_mix = []
    for item in imported.get("energySourceMix") or []:
        if isinstance(item, dict):
            source_mix.append({"source": item.get("source"), "kwh": item.get("kwh")})
    return {
        "inclusive_start": block.get("inclusiveStartDate"),
        "exclusive_end": block.get("exclusiveEndDate"),
        "granularity": block.get("granularity"),
        "kwh": imported.get("kwh"),
        "cost_aud": _normalise_cost(imported.get("cost")),
        "rates": rates,
        "energy_source_mix": source_mix,
    }


def _normalise_monthly_energy(document: dict[str, Any] | None) -> dict[str, Any]:
    if not document:
        return {}
    result = _normalise_energy_block(document)
    result["periods"] = [
        _normalise_energy_block(period)
        for period in document.get("periods") or []
        if isinstance(period, dict)
    ]
    return result


def _safe_charge_plan(payload: dict[str, Any] | None) -> dict[str, Any]:
    payload = payload or {}
    intervals = []
    for interval in payload.get("chargePlan") or []:
        if not isinstance(interval, dict):
            continue
        intervals.append(
            {
                "start": interval.get("startTimeInclusive"),
                "end": interval.get("endTimeExclusive"),
                "should_charge": interval.get("shouldCharge"),
                "charge_limit_percent": interval.get("chargeLimitPercent"),
                "predicted_final_battery_percent": interval.get(
                    "predictedFinalBatteryPercent"
                ),
                "reason": interval.get("reason"),
            }
        )
    return {"updated_at": payload.get("updatedAt"), "intervals": intervals}


def _safe_charging_times(payload: dict[str, Any] | None) -> dict[str, Any]:
    payload = payload or {}
    periods = []
    for period in payload.get("tariffRateChargingPeriods") or []:
        if isinstance(period, dict):
            periods.append(
                {
                    "timing_category": period.get("timingCategory"),
                    "advanced_charge_limit_percent": period.get(
                        "advancedChargeLimitPercent"
                    ),
                    "selected_in_basic": period.get("isSelectedInBasic"),
                }
            )
    return {
        "mode": payload.get("chargingTimesMode"),
        "demand_period_charging_enabled": payload.get(
            "demandPeriodChargingEnabled"
        ),
        "tariff_configured": bool(payload.get("tariffID")),
        "periods": periods,
    }


def _safe_preferences(preferences: dict[str, Any] | None) -> dict[str, Any]:
    preferences = preferences or {}
    weekdays = {
        day: preferences.get(day)
        for day in (
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        )
        if preferences.get(day) is not None
    }
    tariff_periods = []
    for period in preferences.get("tariffPeriods") or []:
        if isinstance(period, dict):
            tariff_periods.append(
                {
                    "start": period.get("timeStart"),
                    "end": period.get("timeEnd"),
                    "rate": period.get("ratePence"),
                }
            )
    return {
        "maximum_charge_power_w": preferences.get("assetMaxRateOfChargeWatts"),
        "minimum_charge_power_w": preferences.get("assetMinRateOfChargeWatts"),
        "battery_capacity_wh": preferences.get("batteryCapacityWh"),
        "minimum_soc_percent": preferences.get("minBatterySocPercent"),
        "maximum_soc_percent": preferences.get("maxBatterySocPercent"),
        "optimisation_type": preferences.get("optimisationType"),
        "energy_supplier": preferences.get("energySupplierName"),
        "tariff": preferences.get("tariff"),
        "weekdays": weekdays,
        "tariff_periods": tariff_periods,
        "updated_at": _epoch_to_iso(preferences.get("ts")),
    }


def build_vehicle_data(
    account_id: str,
    registrations: list[dict[str, Any]],
    vehicle_documents: list[dict[str, Any]],
    energy_documents: list[dict[str, Any]],
    charge_plans: dict[str, dict[str, Any]],
    charging_times: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build the privacy-filtered vehicle data returned to Home Assistant."""
    registrations_by_device = {
        str(item.get("virtualDeviceId")): item
        for item in registrations
        if item.get("virtualDeviceId")
    }
    vehicles_by_device = {
        str(item.get("_document_id")): item
        for item in vehicle_documents
        if item.get("_document_id")
    }
    # A registration can arrive before the vehicle telemetry document.
    for device_id in registrations_by_device:
        vehicles_by_device.setdefault(device_id, {})

    energy_by_device = {
        str(item.get("_document_id")): item
        for item in energy_documents
        if item.get("_document_id")
    }
    # Some accounts return one monthly document without a device-matching ID.
    # Use that fallback only when there is also exactly one vehicle; otherwise
    # it would duplicate one vehicle's energy across a multi-vehicle account.
    single_energy = (
        energy_documents[0]
        if len(energy_documents) == 1 and len(vehicles_by_device) == 1
        else None
    )

    result = []
    for device_id, vehicle in vehicles_by_device.items():
        registration = registrations_by_device.get(device_id, {})
        telemetry = vehicle.get("latestTelemetry") or {}
        vendor_tesla = ((vehicle.get("vendorSpecific") or {}).get("tesla") or {})
        make = vehicle.get("vehicleMake") or registration.get("vehicleMake")
        model = vehicle.get("vehicleModel") or registration.get("vehicleModel")
        energy = energy_by_device.get(device_id) or single_energy

        # VIN, latitude/longitude, home-presence flags, account/user/device IDs,
        # optimisation signal IDs, and certificate-install URLs are intentionally
        # never copied into this returned structure.
        result.append(
            {
                "id": _device_hash(account_id, device_id),
                "name": " ".join(str(value) for value in (make, model) if value)
                or "Electric Vehicle",
                "make": make,
                "model": model,
                "status": (
                    "Deauthorised"
                    if vehicle.get("hasInvalidCredentials") is True
                    else "Registered"
                ),
                "control_ready": registration.get("controlReady"),
                "integration": registration.get("integration"),
                "timezone": registration.get("timeZoneName"),
                "battery_soc_percent": telemetry.get("batterySocPercent"),
                "estimated_range_km": telemetry.get("estimatedRangeKm"),
                "cable_state": telemetry.get("cableState"),
                "charge_limit_percent": telemetry.get("chargeLimit"),
                "mode": telemetry.get("mode"),
                "is_boosting": telemetry.get("isBoosting"),
                "battery_capacity_kwh": (
                    round(float(telemetry["batteryCapacityWattHours"]) / 1000, 2)
                    if telemetry.get("batteryCapacityWattHours") is not None
                    else None
                ),
                "telemetry_updated_at": _epoch_to_iso(telemetry.get("ts")),
                "estimated_charge_start": _epoch_to_iso(
                    vehicle.get("estimatedChargeStartTime")
                ),
                "vehicle_updated_at": _epoch_to_iso(vehicle.get("ts")),
                "certificate_installed": vendor_tesla.get("isCertificateInstalled"),
                "preferences": _safe_preferences(vehicle.get("chargingPreferences")),
                "charge_plan": _safe_charge_plan(charge_plans.get(device_id)),
                "charging_times": _safe_charging_times(charging_times.get(device_id)),
                "monthly_energy": _normalise_monthly_energy(energy),
            }
        )
    return result


class OVOVehicleApiClient:
    """GET-only client for the Kaluza vehicle endpoints used by MyOVO."""

    def __init__(self, session: aiohttp.ClientSession, rate_limiter: RateLimiter) -> None:
        self._session = session
        self._rate_limiter = rate_limiter
        self._token_cache: dict[str, tuple[str, str, datetime]] = {}
        self._kaluza_tokens: dict[
            str, tuple[str, str | None, datetime]
        ] = {}
        self._kaluza_auth_lock = asyncio.Lock()
        self._customer_by_account: dict[str, str] = {}
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    @staticmethod
    def _pkce_value() -> str:
        """Return a URL-safe random OAuth state, nonce, or verifier."""
        return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")

    def _store_kaluza_tokens(
        self,
        account_id: str,
        token_data: dict[str, Any],
        previous_refresh_token: str | None = None,
    ) -> str:
        """Cache one account-scoped Kaluza access token and its refresh token."""
        access_token = token_data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise OVOVehicleCommunicationError(
                "Kaluza authorization response was incomplete"
            )
        refresh_token = token_data.get("refresh_token") or previous_refresh_token
        if refresh_token is not None and not isinstance(refresh_token, str):
            raise OVOVehicleCommunicationError("Invalid Kaluza refresh token response")
        expires = _token_cache_expiry(token_data.get("expires_in", 3600))
        self._kaluza_tokens[account_id] = (access_token, refresh_token, expires)
        return access_token

    async def _refresh_kaluza_token(
        self, account_id: str, refresh_token: str
    ) -> str:
        """Refresh Kaluza without repeating either interactive sign-in flow."""
        await self._rate_limiter()
        payload = {
            "grant_type": "refresh_token",
            "client_id": KALUZA_CLIENT_ID,
            "refresh_token": refresh_token,
        }
        try:
            async with self._session.post(
                KALUZA_TOKEN_URL,
                json=payload,
                allow_redirects=False,
                timeout=_VEHICLE_TIMEOUT,
            ) as response:
                if 300 <= response.status < 400:
                    raise OVOVehicleCommunicationError("Unexpected redirect from Kaluza token endpoint")
                if response.status in (400, 401, 403):
                    raise OVOVehicleAuthenticationError(
                        "Kaluza refresh token was rejected"
                    )
                response.raise_for_status()
                token_data = await response.json()
        except OVOVehicleApiError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
            raise OVOVehicleCommunicationError(
                "Could not refresh vehicle authorization"
            ) from None
        if not isinstance(token_data, dict):
            raise OVOVehicleCommunicationError(
                "Kaluza refresh response was incomplete"
            )
        return self._store_kaluza_tokens(account_id, token_data, refresh_token)

    async def _authorize_kaluza(self, account_id: str, customer_id: str) -> str:
        """Use the existing MyOVO SSO session to obtain a Kaluza OAuth token."""
        verifier = self._pkce_value()
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).decode().rstrip("=")
        state = self._pkce_value()
        nonce = self._pkce_value()
        params = {
            "client_id": KALUZA_CLIENT_ID,
            "response_type": "code",
            "redirect_uri": KALUZA_REDIRECT_URI,
            "scope": " ".join(KALUZA_SCOPES),
            "audience": KALUZA_AUDIENCE,
            "connection": KALUZA_CONNECTION,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "account_id": str(account_id),
            "customer_id": str(customer_id),
        }
        try:
            await self._rate_limiter()
            final_url = await self._follow_kaluza_authorize(
                f"{KALUZA_AUTHORIZE_URL}?{urlencode(params)}"
            )
            query = parse_qs(urlparse(final_url).query)

            callback_state = query.get("state", [None])[0]
            if not isinstance(callback_state, str) or not hmac.compare_digest(
                callback_state, state
            ):
                raise OVOVehicleAuthenticationError(
                    "Kaluza OAuth callback state validation failed"
                )
            authorization_code = query.get("code", [None])[0]
            if not isinstance(authorization_code, str):
                raise OVOVehicleAuthenticationError(
                    "Kaluza single sign-on did not return an authorization code"
                )

            await self._rate_limiter()
            payload = {
                "grant_type": "authorization_code",
                "client_id": KALUZA_CLIENT_ID,
                "code": authorization_code,
                "redirect_uri": KALUZA_REDIRECT_URI,
                "code_verifier": verifier,
            }
            async with self._session.post(
                KALUZA_TOKEN_URL,
                json=payload,
                allow_redirects=False,
                timeout=_VEHICLE_TIMEOUT,
            ) as response:
                if 300 <= response.status < 400:
                    raise OVOVehicleCommunicationError("Unexpected redirect from Kaluza token endpoint")
                if response.status in (400, 401, 403):
                    raise OVOVehicleAuthenticationError(
                        "Kaluza authorization code was rejected"
                    )
                response.raise_for_status()
                token_data = await response.json()
        except OVOVehicleApiError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
            raise OVOVehicleCommunicationError(
                "Could not complete vehicle authorization"
            ) from None

        if not isinstance(token_data, dict):
            raise OVOVehicleCommunicationError(
                "Kaluza authorization response was incomplete"
            )
        try:
            claims = jwt.decode(
                token_data["id_token"], options={"verify_signature": False}
            )
        except (KeyError, jwt.PyJWTError):
            raise OVOVehicleAuthenticationError(
                "Could not validate the Kaluza ID token nonce"
            ) from None
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce, nonce
        ):
            raise OVOVehicleAuthenticationError(
                "Kaluza ID token nonce validation failed"
            )
        return self._store_kaluza_tokens(account_id, token_data)

    async def _get_kaluza_token(
        self, account_id: str, customer_id: str, *, force: bool = False
    ) -> str:
        """Return a valid account-scoped Kaluza token, preferring refresh."""
        cached = self._kaluza_tokens.get(account_id)
        if not force and cached and datetime.now(UTC) < cached[2]:
            return cached[0]
        if cached and cached[1]:
            try:
                return await self._refresh_kaluza_token(account_id, cached[1])
            except OVOVehicleAuthenticationError:
                self._kaluza_tokens.pop(account_id, None)
        return await self._authorize_kaluza(account_id, customer_id)

    async def _follow_kaluza_authorize(self, authorize_url: str) -> str:
        """Follow Kaluza SSO redirects and stop at the MyOVO callback URL."""
        kaluza_url = urlparse(KALUZA_AUTH_BASE_URL)
        auth_url = urlparse(AUTH_BASE_URL)
        redirect_url = urlparse(KALUZA_REDIRECT_URI)
        trusted_origins = {
            (kaluza_url.scheme, kaluza_url.netloc),
            (auth_url.scheme, auth_url.netloc),
        }
        redirect_origin = (redirect_url.scheme, redirect_url.netloc)

        current_url = authorize_url
        for _ in range(_MAX_SSO_REDIRECTS):
            async with self._session.get(
                current_url, allow_redirects=False, timeout=_VEHICLE_TIMEOUT
            ) as response:
                if 300 <= response.status < 400:
                    location = response.headers.get("Location")
                    if not location:
                        raise OVOVehicleCommunicationError(
                            "Kaluza authorization redirect had no destination"
                        )
                    next_url = urljoin(current_url, location)
                    parsed = urlparse(next_url)
                    target_origin = (parsed.scheme, parsed.netloc)
                    if target_origin == redirect_origin:
                        return next_url
                    if target_origin not in trusted_origins:
                        raise OVOVehicleCommunicationError(
                            "Unexpected redirect during vehicle authorization"
                        )
                    current_url = next_url
                    continue
                response.raise_for_status()
                return str(response.url)
        raise OVOVehicleCommunicationError(
            "Too many redirects during vehicle authorization"
        )

    async def _get_json(
        self, url: str, bearer_token: str, *, optional: bool = False
    ) -> dict[str, Any]:
        headers = {
            "accept": "application/json",
            "authorization": f"Bearer {bearer_token}",
            "origin": API_BASE_URL,
            "referer": f"{API_BASE_URL}/EV",
        }
        try:
            async with self._semaphore:
                await self._rate_limiter()
                async with self._session.get(
                    url,
                    headers=headers,
                    allow_redirects=False,
                    timeout=_VEHICLE_TIMEOUT,
                ) as response:
                    if 300 <= response.status < 400:
                        raise OVOVehicleCommunicationError("Unexpected redirect from vehicle API")
                    if response.status in (401, 403):
                        raise OVOVehicleAuthenticationError(
                            "Vehicle data authorization was rejected"
                        )
                    if response.status == 404 and optional:
                        return {}
                    response.raise_for_status()
                    data = await response.json()
                    if not isinstance(data, dict):
                        raise OVOVehicleCommunicationError("Invalid vehicle API response")
                    return data
        except OVOVehicleApiError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
            raise OVOVehicleCommunicationError(
                "Could not retrieve vehicle data"
            ) from None

    async def _get_flex_token(
        self, account_id: str, kaluza_access_token: str, *, force: bool = False
    ) -> tuple[str, str]:
        cached = self._token_cache.get(account_id)
        if not force and cached and datetime.now(UTC) < cached[2]:
            return cached[0], cached[1]

        account = quote(str(account_id), safe="")
        payload = await self._get_json(
            f"{FLEX_API_BASE_URL}/v1.0/api/account/{account}/token",
            kaluza_access_token,
        )
        token = payload.get("idToken")
        user_id = payload.get("userId")
        if not isinstance(token, str) or not token or not isinstance(user_id, str) or not user_id:
            raise OVOVehicleCommunicationError(
                "Vehicle authorization response was incomplete"
            )
        expires = _token_cache_expiry(payload.get("expiresIn", 900))
        self._token_cache[account_id] = (token, user_id, expires)
        return token, user_id

    async def _fetch_with_token(
        self, account_id: str, customer_id: str, *, force: bool = False
    ) -> list[dict[str, Any]]:
        # A refreshed contact can identify a different customer. Bind both
        # grants to that identity together, before any telemetry is requested.
        async with self._kaluza_auth_lock:
            previous = self._customer_by_account.get(account_id)
            if previous is not None and previous != customer_id:
                self._kaluza_tokens.pop(account_id, None)
                self._token_cache.pop(account_id, None)
            self._customer_by_account[account_id] = customer_id
            kaluza_access_token = await self._get_kaluza_token(
                account_id, customer_id, force=force
            )
            token, user_id = await self._get_flex_token(
                account_id, kaluza_access_token, force=force
            )
        user = quote(user_id, safe="")
        root = f"{FIRESTORE_BASE_URL}/users/{user}"
        registration_raw, vehicles_raw = await asyncio.gather(
            self._get_json(f"{root}/registration", token, optional=True),
            self._get_json(f"{root}/vehicles", token, optional=True),
        )

        registrations = decode_firestore_documents(registration_raw)
        vehicles = decode_firestore_documents(vehicles_raw)
        device_ids = {
            str(item.get("_document_id"))
            for item in vehicles
            if item.get("_document_id")
        } | {
            str(item.get("virtualDeviceId"))
            for item in registrations
            if item.get("virtualDeviceId")
        }

        if not device_ids:
            # Only a complete, empty collection can justify a day without discovery.
            if registrations or vehicles or registration_raw.get("nextPageToken") or vehicles_raw.get("nextPageToken"):
                raise OVOVehicleCommunicationError("Incomplete vehicle discovery")
            return []

        # An unavailable schedule must not take battery and range offline.
        # Only the failed section is marked unavailable. A valid empty plan
        # (including an optional 404) is distinct from a failed request.
        issues: dict[str, list[str]] = {
            _device_hash(account_id, device_id): [] for device_id in device_ids
        }

        async def read_optional(url: str, section: str, keys: list[str]) -> dict[str, Any]:
            try:
                data = await self._get_json(url, token, optional=True)
                if section == "charge_plan" and data:
                    intervals = data.get("chargePlan")
                    if not isinstance(intervals, list) or not all(isinstance(i, dict) for i in intervals):
                        raise OVOVehicleCommunicationError("Invalid charge plan")
                return data
            except OVOVehicleApiError as err:
                if isinstance(err, OVOVehicleAuthenticationError) and not force:
                    raise  # Allow the single token refresh before degrading.
                for key in keys:
                    issues[key].append(section)
                return {}

        month = datetime.now(AU_TIMEZONE).strftime("%Y-%m")
        sorted_device_ids = sorted(device_ids)
        optional_tasks = [
            read_optional(
                f"{root}/energy_consumption_monthly_kapi/{month}/devices",
                "monthly_energy",
                list(issues),
            )
        ]
        for device_id in sorted_device_ids:
            device = quote(device_id, safe="")
            keys = [_device_hash(account_id, device_id)]
            optional_tasks.append(
                read_optional(
                    f"{FLEX_API_BASE_URL}/v1/users/{user}/devices/{device}/charge-plan",
                    "charge_plan",
                    keys,
                )
            )
            optional_tasks.append(
                read_optional(
                    f"{FLEX_API_BASE_URL}/v2/users/{user}/devices/{device}/charging-times",
                    "charging_times",
                    keys,
                )
            )
        optional_results = await asyncio.gather(*optional_tasks)
        energy_raw = optional_results[0]
        try:
            energy = decode_firestore_documents(energy_raw)
        except (OVOVehicleCommunicationError, AttributeError, TypeError, ValueError):
            energy = []
            for failed_sections in issues.values():
                failed_sections.append("monthly_energy")
        plans: dict[str, dict[str, Any]] = {}
        times: dict[str, dict[str, Any]] = {}
        for index, device_id in enumerate(sorted_device_ids):
            plans[device_id] = optional_results[1 + 2 * index]
            times[device_id] = optional_results[2 + 2 * index]

        result = build_vehicle_data(
            account_id, registrations, vehicles, energy, plans, times
        )
        for vehicle in result:
            if failed := issues[vehicle["id"]]:
                vehicle["unavailable_sections"] = failed
        return result

    async def async_get_vehicle_data(
        self, account_id: str, customer_id: str
    ) -> list[dict[str, Any]]:
        """Return all privacy-filtered vehicle data, refreshing once on 401."""
        try:
            return await self._fetch_with_token(account_id, customer_id)
        except OVOVehicleAuthenticationError:
            self._token_cache.pop(account_id, None)
            # A rejected Firebase token does not invalidate the independent
            # Kaluza refresh grant. Force renewal before falling back to SSO.
            try:
                return await self._fetch_with_token(
                    account_id, customer_id, force=True
                )
            except OVOVehicleAuthenticationError:
                self._token_cache.pop(account_id, None)
                raise OVOVehicleAuthorizationUnavailable(
                    "Vehicle data authorization is unavailable"
                ) from None
