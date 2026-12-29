"""Regression coverage for OVO GraphQL request cooldowns."""

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.ovo_energy_au import api
from custom_components.ovo_energy_au.coordinator import OVOEnergyAUDataUpdateCoordinator
from custom_components.ovo_energy_au.models import PlanConfig


def _client(header):
    response = MagicMock(status=429, headers={"Retry-After": header})
    response.raise_for_status.side_effect = api.aiohttp.ClientResponseError(
        MagicMock(), (), status=429, headers=response.headers
    )
    session = MagicMock()
    session.post.return_value.__aenter__.return_value = response
    client = api.OVOEnergyAUApiClient(session)
    client._ensure_authenticated = AsyncMock()
    client._graphql_headers = MagicMock(return_value={})
    return client


@pytest.mark.parametrize(
    "header,expected", [("720", 720), ("oops", 300), ("-2", 300), pytest.param("9" * 5000, 300, id="oversized")]
)
async def test_throttle_defers_refresh_and_blocks_early_requests(header, expected):
    client = _client(header)
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "example", PlanConfig())
    for _ in range(2):
        with pytest.raises(UpdateFailed) as failed:
            await coordinator._async_update_data()
        assert failed.value.retry_after == expected
    client._session.post.assert_called_once()


async def test_http_date_retry_and_recovery():
    header = format_datetime(datetime.now(UTC) + timedelta(seconds=600), usegmt=True)
    client = _client(header)
    with pytest.raises(api.OVOEnergyAUApiClientCommunicationError) as failed:
        await client.get_interval_data("example")
    assert 598 <= failed.value.retry_after <= 601

    client._graphql_retry_at = 0
    client._last_request_time = None
    response = MagicMock(status=200, headers={"Content-Type": "application/json"})
    response.json = AsyncMock(return_value={"data": {"Result": {"ok": True}}})
    client._session.post.return_value.__aenter__.return_value = response
    assert await client._graphql_request("test", "query", {}, "Result") == {"ok": True}
