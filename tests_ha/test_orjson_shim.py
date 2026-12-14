"""The security runtime must satisfy orjson requirements with the meteorjson fork."""

import meteorjson
import orjson
from importlib.metadata import version

from scripts.build_ha_security_runtime import METEORJSON_VERSION, ORJSON_SHIM_VERSION


def test_orjson_import_loads_the_reviewed_meteorjson_fork():
    """Home Assistant parses integration responses with orjson.loads."""
    assert orjson is meteorjson
    assert version("orjson") == ORJSON_SHIM_VERSION
    assert version("meteorjson") == METEORJSON_VERSION
    payload = {"direction": "CREDIT", "intervals": [[1, 2], [3]]}
    assert orjson.loads(orjson.dumps(payload)) == payload
