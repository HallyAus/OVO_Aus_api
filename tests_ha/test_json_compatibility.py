"""Exercise the actual JSON implementation in the audited HA environment."""

from importlib.metadata import PackageNotFoundError, version

import meteorjson
import orjson
import pytest


def test_json_bridge_uses_only_the_patched_extension():
    assert version("meteorjson") == "3.13.0"
    assert version("meteorjson-orjson") == "0.1.0"
    with pytest.raises(PackageNotFoundError):
        version("orjson")
    assert orjson is meteorjson
    data = {"status": ["pending", "active"], "count": 2}
    assert orjson.loads(orjson.dumps(data)) == data
