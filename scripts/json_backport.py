"""CI-only backport of Home Assistant core PR 197772 to the test harness.

Use HA's meteorjson and import bridge. Omit the vulnerable native extension
entirely by changing only dependency metadata on two pinned pure Python
wheels. Keep their Python sources intact and audit both local and base versions.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import urllib.request
import zipfile
from pathlib import Path

UPSTREAM_COMMIT = "04f425e16b5ec037b905cd9954063bb3b7835d0c"  # pragma: allowlist secret -- public HA commit
PINS = {"meteorjson": "3.13.0", "meteorjson-orjson": "0.1.0"}
BASES = {"aiohasupervisor": "0.6.0", "webrtc-models": "0.3.0"}
VERSIONS = {name: f"{version}+ovo.json1" for name, version in BASES.items()}
# Original PyPI URL path, upstream wheel SHA256, original runtime requirement,
# and digest of all rebuilt paths and contents (independent of zip timestamps).
SOURCES = {
    "aiohasupervisor": (
        "a2/0d/71721a72bf81c00039c147b5f2dba913213de526940f82c697fbeed65ee7",  # pragma: allowlist secret
        "6f78f474160e6f90fda1879f0fe7d341d8cfd5f69eec4cb0cb60483816f73d60",  # pragma: allowlist secret
        "orjson<4.0.0,>=3.6.1",
        "506a1b18d9ab78e13d2572b5c3fd851ec5f03360803e97e508c06433ac011276",  # pragma: allowlist secret
    ),
    "webrtc-models": (
        "f2/e7/62f29980c9e8d75af93b642a0c37aa8e201fd5268ba3a7179c172549bac3",  # pragma: allowlist secret
        "8fddded3ffd7ca837de878033501927580799a2c1b7829f7ae8a0f43b49004ea",  # pragma: allowlist secret
        "orjson>=3.10.7",
        "efaaa6ca3155ee8a69485553a1deb49189cc3b3d7f9823589ccfa4a4a8664de3",  # pragma: allowlist secret
    ),
}


def stem(name: str, version: str) -> str:
    return f"{name.replace('-', '_')}-{version}"


def patched_files(name: str, raw: bytes) -> dict[str, bytes]:
    """Accept only the reviewed wheel and rebuild its metadata and RECORD."""
    _, digest, requirement, _ = SOURCES[name]
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"Unexpected upstream wheel digest for {name}")
    old = stem(name, BASES[name]) + ".dist-info/"
    new = stem(name, VERSIONS[name]) + ".dist-info/"
    with zipfile.ZipFile(io.BytesIO(raw)) as source:
        files = {path.replace(old, new): source.read(path) for path in source.namelist()}
    metadata = files[new + "METADATA"]
    for original, replacement in (
        (f"Version: {BASES[name]}", f"Version: {VERSIONS[name]}"),
        (f"Requires-Dist: {requirement}", f"Requires-Dist: meteorjson-orjson=={PINS['meteorjson-orjson']}"),
    ):
        line = (original + "\n").encode()
        if metadata.count(line) != 1:
            raise ValueError(f"Unexpected dependency metadata for {name}")
        metadata = metadata.replace(line, (replacement + "\n").encode())
    files[new + "METADATA"] = metadata
    del files[new + "RECORD"]
    rows = []
    for path, data in sorted(files.items()):
        checksum = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append(f"{path},sha256={checksum},{len(data)}\n")
    files[new + "RECORD"] = ("".join(rows) + new + "RECORD,,\n").encode()
    return files


def verified_payload(directory: Path) -> dict[str, str]:
    """Verify the entire wheel before trusting any installed path or metadata."""
    payload = {}
    for name, version in VERSIONS.items():
        wheel = directory / (stem(name, version) + "-py3-none-any.whl")
        if wheel.is_symlink() or not wheel.is_file():
            raise ValueError(f"Missing backport wheel for {name}")
        with zipfile.ZipFile(wheel) as archive:
            hashes = {path: hashlib.sha256(archive.read(path)).hexdigest() for path in archive.namelist()}
            digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
            if len(hashes) != len(archive.namelist()) or digest != SOURCES[name][3]:
                raise ValueError(f"Unexpected backport wheel contents for {name}")
        del hashes[stem(name, version) + ".dist-info/RECORD"]
        payload.update(hashes)
    return payload


def build_wheels(directory: Path, opener: urllib.request.OpenerDirector) -> None:
    """Use the same redirect restrictions as the HA source download."""
    for name, version in BASES.items():
        url = f"https://files.pythonhosted.org/packages/{SOURCES[name][0]}/{stem(name, version)}-py3-none-any.whl"
        with opener.open(url, timeout=30) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError("Unexpected dependency download response")
            files = patched_files(name, response.read(1024 * 1024))
        target = directory / (stem(name, VERSIONS[name]) + "-py3-none-any.whl")
        with zipfile.ZipFile(target, "x") as archive:
            for path, data in files.items():
                archive.writestr(zipfile.ZipInfo(path), data)
    verified_payload(directory)
