"""Startup concurrency, redirect-avoidance, timeout, and rate-limit regressions."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import jwt
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.ovo_energy_au import api as api_module
from custom_components.ovo_energy_au import coordinator as coordinator_module
from custom_components.ovo_energy_au import vehicle as vehicle_module
from custom_components.ovo_energy_au.api import (
    OVOEnergyAUApiClient,
    OVOEnergyAUApiClientAuthenticationError,
    OVOEnergyAUApiClientCommunicationError,
)
from custom_components.ovo_energy_au.const import AU_TIMEZONE, MAX_CONCURRENT_REQUESTS
from custom_components.ovo_energy_au.coordinator import (
    OVOEnergyAUDataUpdateCoordinator,
    UpdateFailed,
    dt_util,
)
from custom_components.ovo_energy_au.graphql.queries import GET_CONTACT_INFO
from custom_components.ovo_energy_au.models import PlanConfig
from custom_components.ovo_energy_au.vehicle import (
    OVOVehicleApiClient,
    OVOVehicleCommunicationError,
)


def test_contact_query_excludes_supply_address_pii():
    assert "supplyAddress" not in GET_CONTACT_INFO
    assert "streetName" not in GET_CONTACT_INFO
    assert "postcode" not in GET_CONTACT_INFO


@pytest.mark.asyncio
async def test_auth0_callback_stops_at_redirect_without_fetching_spa(monkeypatch):
    """Step 4 follows Auth0 redirects but never downloads the MyOVO SPA page."""
    spa_hits: list[str] = []
    captured_nonce: dict[str, str] = {}
    captured_state: dict[str, str] = {}

    spa_app = web.Application()

    async def spa_handler(request):
        spa_hits.append(str(request.url))
        return web.Response(text="<html>SPA</html>")

    spa_app.router.add_get("/", spa_handler)

    async with TestServer(spa_app) as spa_server:
        redirect_uri = f"{spa_server.make_url('/')}?login=oea"
        auth_app = web.Application()

        async def authorize(request):
            captured_nonce["value"] = request.query["nonce"]
            captured_state["value"] = request.query["state"]
            return web.Response(
                status=302,
                headers={"Location": f"/u/login?state={request.query['state']}"},
            )

        async def login(request):
            action = str(auth_server.make_url("/login/callback"))
            body = (
                f'<form action="{action}">'
                '<input type="hidden" name="wresult" value="synthetic-ticket">'
                "</form>"
            )
            return web.Response(text=body, content_type="text/html")

        async def callback(_request):
            return web.Response(
                status=302,
                headers={"Location": "/authorize/resume?state=resume-state"},
            )

        async def resume(_request):
            location = (
                f"{redirect_uri}&code=synthetic-auth-code"
                f"&state={captured_state['value']}"
            )
            return web.Response(status=302, headers={"Location": location})

        async def token(_request):
            return web.json_response(
                {
                    "access_token": "synthetic-access",
                    "id_token": jwt.encode(
                        {"nonce": captured_nonce["value"]}, key="", algorithm="none"
                    ),
                    "refresh_token": "synthetic-refresh",
                    "expires_in": 3600,
                }
            )

        auth_app.router.add_get("/authorize", authorize)
        auth_app.router.add_post("/usernamepassword/login", login)
        auth_app.router.add_post("/login/callback", callback)
        auth_app.router.add_get("/authorize/resume", resume)
        auth_app.router.add_post("/oauth/token", token)

        async with TestServer(auth_app) as auth_server:
            auth_base = str(auth_server.make_url("")).rstrip("/")
            monkeypatch.setattr(api_module, "AUTH_BASE_URL", auth_base)
            monkeypatch.setattr(
                api_module, "OAUTH_AUTHORIZE_URL", f"{auth_base}/authorize"
            )
            monkeypatch.setattr(
                api_module, "OAUTH_LOGIN_URL", f"{auth_base}/usernamepassword/login"
            )
            monkeypatch.setattr(
                api_module, "OAUTH_TOKEN_URL", f"{auth_base}/oauth/token"
            )
            monkeypatch.setattr(api_module, "OAUTH_REDIRECT_URI", redirect_uri)

            async with aiohttp.ClientSession() as session:
                client = OVOEnergyAUApiClient(session)
                tokens = await client.authenticate_with_password(
                    "person@example.com", "synthetic-password"
                )

    assert tokens["access_token"] == "synthetic-access"
    assert spa_hits == []


@pytest.mark.asyncio
async def test_auth0_callback_rejects_untrusted_redirect_host(monkeypatch):
    untrusted_hits: list[str] = []
    untrusted_app = web.Application()

    async def untrusted_handler(request):
        untrusted_hits.append(str(request.url))
        return web.Response(text="untrusted")

    untrusted_app.router.add_route("*", "/{tail:.*}", untrusted_handler)

    async with TestServer(untrusted_app) as untrusted_server:
        auth_app = web.Application()

        async def authorize(request):
            return web.Response(status=200)

        async def login(_request):
            action = str(auth_server.make_url("/login/callback"))
            return web.Response(
                text=f'<form action="{action}"><input type="hidden" name="t" value="1"></form>'
            )

        async def callback(_request):
            return web.Response(
                status=302,
                headers={"Location": str(untrusted_server.make_url("/steal"))},
            )

        auth_app.router.add_get("/authorize", authorize)
        auth_app.router.add_post("/usernamepassword/login", login)
        auth_app.router.add_post("/login/callback", callback)

        async with TestServer(auth_app) as auth_server:
            auth_base = str(auth_server.make_url("")).rstrip("/")
            monkeypatch.setattr(api_module, "AUTH_BASE_URL", auth_base)
            monkeypatch.setattr(
                api_module, "OAUTH_AUTHORIZE_URL", f"{auth_base}/authorize"
            )
            monkeypatch.setattr(
                api_module, "OAUTH_LOGIN_URL", f"{auth_base}/usernamepassword/login"
            )
            monkeypatch.setattr(
                api_module, "OAUTH_REDIRECT_URI", "https://my.ovoenergy.com.au?login=oea"
            )

            async with aiohttp.ClientSession() as session:
                client = OVOEnergyAUApiClient(session)
                with pytest.raises(OVOEnergyAUApiClientAuthenticationError):
                    await client.authenticate_with_password(
                        "person@example.com", "synthetic-password"
                    )

    assert untrusted_hits == []


@pytest.mark.asyncio
async def test_kaluza_authorize_stops_at_callback_without_fetching_spa(monkeypatch):
    spa_hits: list[str] = []
    captured_nonce: dict[str, str] = {}

    spa_app = web.Application()

    async def spa_handler(request):
        spa_hits.append(str(request.url))
        return web.Response(text="<html>SPA</html>")

    spa_app.router.add_get("/", spa_handler)

    async with TestServer(spa_app) as spa_server:
        redirect_uri = f"{spa_server.make_url('/')}?login=kapi"
        kaluza_app = web.Application()

        async def authorize(request):
            captured_nonce["value"] = request.query["nonce"]
            location = (
                f"{redirect_uri}&code=synthetic-kaluza-code"
                f"&state={request.query['state']}"
            )
            return web.Response(status=302, headers={"Location": location})

        async def token(_request):
            return web.json_response(
                {
                    "access_token": "synthetic-kaluza-token",
                    "refresh_token": "synthetic-kaluza-refresh",
                    "expires_in": 3600,
                    "id_token": jwt.encode(
                        {"nonce": captured_nonce["value"]}, key="", algorithm="none"
                    ),
                }
            )

        kaluza_app.router.add_get("/authorize", authorize)
        kaluza_app.router.add_post("/oauth/token", token)

        async with TestServer(kaluza_app) as kaluza_server:
            kaluza_base = str(kaluza_server.make_url("")).rstrip("/")
            monkeypatch.setattr(vehicle_module, "KALUZA_AUTH_BASE_URL", kaluza_base)
            monkeypatch.setattr(
                vehicle_module, "KALUZA_AUTHORIZE_URL", f"{kaluza_base}/authorize"
            )
            monkeypatch.setattr(
                vehicle_module, "KALUZA_TOKEN_URL", f"{kaluza_base}/oauth/token"
            )
            monkeypatch.setattr(vehicle_module, "KALUZA_REDIRECT_URI", redirect_uri)

            async with aiohttp.ClientSession() as session:
                client = OVOVehicleApiClient(session, AsyncMock())
                access_token = await client._authorize_kaluza("account", "customer")

    assert access_token == "synthetic-kaluza-token"
    assert spa_hits == []


@pytest.mark.asyncio
async def test_kaluza_authorize_rejects_untrusted_redirect_host(monkeypatch):
    untrusted_hits: list[str] = []
    untrusted_app = web.Application()

    async def untrusted_handler(request):
        untrusted_hits.append(str(request.url))
        return web.Response(text="untrusted")

    untrusted_app.router.add_route("*", "/{tail:.*}", untrusted_handler)

    async with TestServer(untrusted_app) as untrusted_server:
        kaluza_app = web.Application()

        async def authorize(_request):
            return web.Response(
                status=302,
                headers={"Location": str(untrusted_server.make_url("/steal"))},
            )

        kaluza_app.router.add_get("/authorize", authorize)

        async with TestServer(kaluza_app) as kaluza_server:
            kaluza_base = str(kaluza_server.make_url("")).rstrip("/")
            monkeypatch.setattr(vehicle_module, "KALUZA_AUTH_BASE_URL", kaluza_base)
            monkeypatch.setattr(
                vehicle_module, "KALUZA_AUTHORIZE_URL", f"{kaluza_base}/authorize"
            )
            monkeypatch.setattr(
                vehicle_module,
                "KALUZA_REDIRECT_URI",
                "https://my.ovoenergy.com.au?login=kapi",
            )

            async with aiohttp.ClientSession() as session:
                client = OVOVehicleApiClient(session, AsyncMock())
                with pytest.raises(OVOVehicleCommunicationError):
                    await client._authorize_kaluza("account", "customer")

    assert untrusted_hits == []


@pytest.mark.asyncio
async def test_graphql_retries_once_on_429_and_bounds_concurrency(monkeypatch):
    in_flight = 0
    max_seen = 0
    attempts = 0

    app = web.Application()

    async def graphql(request):
        nonlocal in_flight, max_seen, attempts
        payload = await request.json()
        op = payload["operationName"]
        if op == "RateLimited":
            attempts += 1
            if attempts == 1:
                return web.Response(status=429, headers={"Retry-After": "0.01"})
            return web.json_response({"data": {"Result": {"ok": True}}})
        in_flight += 1
        max_seen = max(max_seen, in_flight)
        await asyncio.sleep(0.03)
        in_flight -= 1
        return web.json_response({"data": {"Result": {"ok": True}}})

    app.router.add_post("/graphql", graphql)

    async with TestServer(app) as server:
        monkeypatch.setattr(api_module, "GRAPHQL_URL", str(server.make_url("/graphql")))
        monkeypatch.setattr(api_module, "MIN_REQUEST_INTERVAL_SECONDS", 0.0)
        async with aiohttp.ClientSession() as session:
            client = OVOEnergyAUApiClient(session)
            client.set_tokens("synthetic-access", "synthetic-id", "synthetic-refresh", 3600)

            retried = await client._graphql_request("RateLimited", "query {}", {}, "Result")
            assert retried == {"ok": True}
            assert attempts == 2

            results = await asyncio.gather(
                *(
                    client._graphql_request(f"Op{i}", "query {}", {}, "Result")
                    for i in range(6)
                )
            )
            assert len(results) == 6
            assert 1 < max_seen <= MAX_CONCURRENT_REQUESTS


@pytest.mark.asyncio
async def test_graphql_persistent_429_raises_communication_error(monkeypatch):
    app = web.Application()

    async def graphql(_request):
        return web.Response(status=429, headers={"Retry-After": "0.01"})

    app.router.add_post("/graphql", graphql)

    async with TestServer(app) as server:
        monkeypatch.setattr(api_module, "GRAPHQL_URL", str(server.make_url("/graphql")))
        monkeypatch.setattr(api_module, "MIN_REQUEST_INTERVAL_SECONDS", 0.0)
        async with aiohttp.ClientSession() as session:
            client = OVOEnergyAUApiClient(session)
            client.set_tokens("synthetic-access", "synthetic-id", "synthetic-refresh", 3600)
            with pytest.raises(OVOEnergyAUApiClientCommunicationError):
                await client._graphql_request("AlwaysLimited", "query {}", {}, "Result")


@pytest.mark.asyncio
async def test_vehicle_rate_limiter_is_independent_from_graphql_limiter():
    client = OVOEnergyAUApiClient(MagicMock())
    assert client._vehicle_client._rate_limiter != client._rate_limit
    # Holding the GraphQL rate-limit lock must not block vehicle requests.
    async with client._rate_limit_lock:
        await asyncio.wait_for(client._vehicle_client._rate_limiter(), timeout=1.0)


@pytest.mark.asyncio
async def test_vehicle_client_fetches_discovery_and_device_endpoints_concurrently():
    discovery_started = 0
    both_discovery_started = asyncio.Event()
    optional_started = 0
    all_optional_started = asyncio.Event()

    async def fake_get_json(url, _token, *, optional=False):
        nonlocal discovery_started, optional_started
        if url.endswith("/registration") or url.endswith("/vehicles"):
            discovery_started += 1
            if discovery_started == 2:
                both_discovery_started.set()
            await asyncio.wait_for(both_discovery_started.wait(), timeout=1.0)
            if url.endswith("/vehicles"):
                return {
                    "documents": [
                        {
                            "name": "projects/p/databases/d/documents/users/u/vehicles/dev1",
                            "fields": {"vehicleMake": {"stringValue": "Example"}},
                        }
                    ]
                }
            return {}
        optional_started += 1
        if optional_started == 3:
            all_optional_started.set()
        await asyncio.wait_for(all_optional_started.wait(), timeout=1.0)
        if url.endswith("/charge-plan"):
            return {"chargePlan": []}
        return {}

    client = OVOVehicleApiClient(MagicMock(), AsyncMock())
    client._get_kaluza_token = AsyncMock(return_value="kaluza-token")
    client._get_flex_token = AsyncMock(return_value=("flex-token", "user-id"))
    client._get_json = AsyncMock(side_effect=fake_get_json)

    vehicles = await client.async_get_vehicle_data("account", "customer")
    assert len(vehicles) == 1
    assert discovery_started == 2
    assert optional_started == 3


@pytest.mark.asyncio
async def test_coordinator_fetches_sources_concurrently_and_processes_intervals_once():
    """Verify independent GraphQL sources and chained vehicle discovery overlap."""
    started = 0
    all_independent_started = asyncio.Event()
    vehicle_ran_during_graphql = False
    yesterday = (dt_util.now(AU_TIMEZONE) - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    reading = {
        "periodFrom": yesterday.isoformat(),
        "consumption": 2,
        "charge": {"type": "DEBIT", "value": 0.5},
    }

    async def barrier(result):
        nonlocal started
        started += 1
        if started == 7:
            all_independent_started.set()
        await asyncio.wait_for(all_independent_started.wait(), timeout=1.0)
        return result

    async def fast_contact():
        return {
            "accounts": [
                {
                    "id": "account",
                    "customerId": "customer-1",
                    "customerOrientatedBalance": 0,
                    "hasSolar": False,
                }
            ]
        }

    async def vehicle_probe(_account_id, _customer_id):
        nonlocal vehicle_ran_during_graphql
        # If vehicles waited for all GraphQL sources sequentially, all 7 would
        # already have finished; arriving before the barrier releases proves overlap.
        if not all_independent_started.is_set():
            vehicle_ran_during_graphql = True
        return []

    async def fetch_interval(_a):
        return await barrier({"daily": {"export": [reading]}})

    async def fetch_agreements(_a):
        return await barrier(
            {
                "productAgreements": [
                    {
                        "product": {
                            "displayName": "The Free 3 Plan",
                            "standingChargeCentsPerDay": 100,
                            "unitRatesCentsPerKWH": {"peak": 36, "offPeak": 20},
                        }
                    }
                ]
            }
        )

    async def fetch_hourly(_a, _s, _e):
        return await barrier({"export": [{**reading, "charge": None}]})

    async def fetch_statements(_a):
        return await barrier(
            {
                "statements": [
                    {"periodFrom": "2026-12-17T00:00:00Z", "issueDate": "2026-12-18"}
                ]
            }
        )

    async def fetch_extras(_a):
        return await barrier(
            {
                "payments": [],
                "flex": {"hasOnboarded": False},
                "raf": {"referralCode": "example", "totalEarned": 0, "referrals": []},
            }
        )

    async def fetch_billing(_a):
        return await barrier(
            {
                "billingInformation": {"minimumDirectDebitAmount": 25},
                "unbilledCharges": {"billProgress": 0},
            }
        )

    async def fetch_usage(_a):
        return await barrier(
            {"usageV2": {"meterType": "smart", "timezone": "Australia/Sydney"}}
        )

    client = MagicMock()
    client.get_interval_data = AsyncMock(side_effect=fetch_interval)
    client.get_product_agreements = AsyncMock(side_effect=fetch_agreements)
    client.get_hourly_data = AsyncMock(side_effect=fetch_hourly)
    client.get_statements = AsyncMock(side_effect=fetch_statements)
    client.get_account_extras = AsyncMock(side_effect=fetch_extras)
    client.get_billing_overview = AsyncMock(side_effect=fetch_billing)
    client.get_usage_info = AsyncMock(side_effect=fetch_usage)
    client.get_contact_info = AsyncMock(side_effect=fast_contact)
    client.get_vehicle_data = AsyncMock(side_effect=vehicle_probe)

    coordinator = OVOEnergyAUDataUpdateCoordinator(
        MagicMock(), client, "account", PlanConfig(billing_cycle_day=1)
    )
    with patch(
        "custom_components.ovo_energy_au.coordinator.process_interval_data",
        wraps=coordinator_module.process_interval_data,
    ) as spy_process:
        result = await coordinator._async_update_data()

    assert started == 7
    assert vehicle_ran_during_graphql is True
    assert coordinator.plan_config.billing_cycle_day == 17
    assert spy_process.call_count == 1
    assert result["failed_sources"] == []
    assert result["vehicle_status"] == "none_found"


@pytest.mark.asyncio
async def test_primary_failure_does_not_commit_concurrent_snapshots(advance_time):
    yesterday = (dt_util.now(AU_TIMEZONE) - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    reading = {
        "periodFrom": yesterday.isoformat(),
        "consumption": 2,
        "charge": {"type": "DEBIT", "value": 0.5},
    }
    client = MagicMock()
    client.get_interval_data = AsyncMock(
        side_effect=[{"daily": {"export": [reading]}}, TimeoutError("transient")]
    )
    client.get_product_agreements = AsyncMock(
        return_value={
            "productAgreements": [
                {
                    "product": {
                        "displayName": "The Free 3 Plan",
                        "standingChargeCentsPerDay": 100,
                        "unitRatesCentsPerKWH": {"peak": 36, "offPeak": 20},
                    }
                }
            ]
        }
    )
    client.get_hourly_data = AsyncMock(
        return_value={"export": [{**reading, "charge": None}]}
    )
    client.get_statements = AsyncMock(return_value={"statements": []})
    client.get_account_extras = AsyncMock(
        return_value={
            "payments": [],
            "raf": {"referralCode": "example", "totalEarned": 0, "referrals": []},
        }
    )
    client.get_contact_info = AsyncMock(
        return_value={
            "accounts": [
                {
                    "id": "account",
                    "customerId": "customer-1",
                    "customerOrientatedBalance": 0,
                    "hasSolar": False,
                }
            ]
        }
    )
    client.get_billing_overview = AsyncMock(
        return_value={
            "billingInformation": {"minimumDirectDebitAmount": 25},
            "unbilledCharges": {"billProgress": 0},
        }
    )
    client.get_usage_info = AsyncMock(
        return_value={"usageV2": {"meterType": "smart", "timezone": "Australia/Sydney"}}
    )
    client.get_vehicle_data = AsyncMock(return_value=[])

    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    await coordinator._async_update_data()
    first_hourly_stamp = coordinator._sources["hourly"].fetched_at
    first_no_vehicle = coordinator._no_vehicle

    advance_time(hours=1)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    # The concurrently fetched hourly snapshot must not replace the expired
    # entry when the primary interval fetch fails.
    assert coordinator._sources["hourly"].fetched_at == first_hourly_stamp
    assert coordinator._no_vehicle == first_no_vehicle
    assert "interval" not in coordinator._sources


@pytest.mark.asyncio
async def test_fully_cached_tick_skips_task_scheduling(advance_time):
    """A cached 5-minute tick must not schedule asyncio.gather tasks."""
    yesterday = (dt_util.now(AU_TIMEZONE) - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    reading = {
        "periodFrom": yesterday.isoformat(),
        "consumption": 2,
        "charge": {"type": "DEBIT", "value": 0.5},
    }
    client = MagicMock()
    client.get_interval_data = AsyncMock(return_value={"daily": {"export": [reading]}})
    client.get_product_agreements = AsyncMock(
        return_value={
            "productAgreements": [
                {
                    "product": {
                        "displayName": "The Free 3 Plan",
                        "standingChargeCentsPerDay": 100,
                        "unitRatesCentsPerKWH": {"peak": 36, "offPeak": 20},
                    }
                }
            ]
        }
    )
    client.get_hourly_data = AsyncMock(
        return_value={"export": [{**reading, "charge": None}]}
    )
    client.get_statements = AsyncMock(return_value={"statements": []})
    client.get_account_extras = AsyncMock(
        return_value={
            "payments": [],
            "raf": {"referralCode": "example", "totalEarned": 0, "referrals": []},
        }
    )
    client.get_contact_info = AsyncMock(
        return_value={
            "accounts": [
                {
                    "id": "account",
                    "customerId": "customer-1",
                    "customerOrientatedBalance": 0,
                    "hasSolar": False,
                }
            ]
        }
    )
    client.get_billing_overview = AsyncMock(
        return_value={
            "billingInformation": {"minimumDirectDebitAmount": 25},
            "unbilledCharges": {"billProgress": 0},
        }
    )
    client.get_usage_info = AsyncMock(
        return_value={"usageV2": {"meterType": "smart", "timezone": "Australia/Sydney"}}
    )
    client.get_vehicle_data = AsyncMock(return_value=[])

    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    await coordinator._async_update_data()

    advance_time(minutes=5)
    with patch(
        "custom_components.ovo_energy_au.coordinator.asyncio.gather",
        side_effect=AssertionError("Cached tick should not call asyncio.gather"),
    ):
        result = await coordinator._async_update_data()

    assert result["failed_sources"] == []
    assert result["vehicle_status"] == "none_found"

