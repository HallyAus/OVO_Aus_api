"""Rebuild the affected Pillow extension for the isolated Linux HA tests.

Based on Pillow PR 10641. Keep Pillow's own core version and its licence
unchanged. The downstream distribution and its platform tag are distinct.
Rebuilding from pinned inputs, rather than trusting a supplied manifest,
lets the independent scanner verify the exact wheel it is about to audit.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import platform
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from importlib import metadata
from pathlib import Path

BASE = "13.0.0"
VERSION = f"{BASE}+ovo.imagemath1"
COMMIT = "f1d7ae17507a9131ee5f7599dd045a6ef4d40e08"  # pragma: allowlist secret -- Pillow PR 10641
PATCH = Path(__file__).resolve().parent / "patches" / "pillow-13.0.0-imagemath.patch"
PATCH_SHA = "3076e1cf7fc0062d8ab96f027643603efced5e54df3702f786eedfcc2b0bdfa8"  # pragma: allowlist secret
PRISTINE_SHA = "ec159e5f604c49120db05879aecb50bf18e69a9ec71e1d765fb2315cfe5712a9"  # pragma: allowlist secret
PATCHED_SHA = "d697d3af7939a965bd9d1d8778b4e5a65d9393cbaa9b74f8146e1f6a3de7d1dc"  # pragma: allowlist secret
SOURCE = f"pillow-{BASE}.tar.gz"
UPSTREAM = f"pillow-{BASE}-cp314-cp314-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"
REGRESSION = "test_imagemath_lambda_eval.py"
# Exact cases in the pinned upstream fixture. A replacement test cannot
# compensate for a missing one, even if the total is unchanged.
REGRESSION_CASES = frozenset({
    "test_sanity", "test_ops", "test_logical", "test_convert", "test_compare", "test_one_image_larger",
    "test_abs", "test_binary_mod", "test_binary_int32_min", "test_bitwise_invert", "test_bitwise_and",
    "test_bitwise_or", "test_bitwise_xor", "test_bitwise_leftshift", "test_bitwise_rightshift",
    "test_logical_eq", "test_logical_ne", "test_logical_lt", "test_logical_le", "test_logical_gt",
    "test_logical_ge", "test_logical_equal", "test_logical_not_equal", "test_reflected_operands",
    "test_unsupported_mode", "test_bad_operand_type",
})
TAG = "cp314-cp314-linux_x86_64"
WHEEL = f"pillow-{VERSION}-{TAG}.whl"
NATIVE = "PIL/_imagingmath.cpython-314-x86_64-linux-gnu.so"
C_FILE = "src/_imagingmath.c"
HEADERS = ("Imaging", "ImPlatform", "Mode", "Arrow", "ImagingUtils")
INPUTS = {
    SOURCE: (
        f"https://files.pythonhosted.org/packages/ce/a4/9cc30690a394a8305e8be4c9036aa16d0dfddadd09079860b582f562496d/{SOURCE}",
        "cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510",  # pragma: allowlist secret
        47_058_631,
    ),
    UPSTREAM: (
        f"https://files.pythonhosted.org/packages/1d/f2/1371707ce438ba9a43f9d24089828494ec6f9396e28cd7903aa704dd6306/{UPSTREAM}",
        "e91c2b1cbeae768c98752e67e717e283d68dae45717b41f2d91eaee648e37b7d",  # pragma: allowlist secret
        7_142_574,
    ),
    REGRESSION: (
        f"https://raw.githubusercontent.com/python-pillow/Pillow/{COMMIT}/Tests/{REGRESSION}",
        "8290812cf8b36c3bd5dea0fb49f0768d475a9d24627d85e8c9c4dc591ef450d3",  # pragma: allowlist secret
        15_727,
    ),
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected redirect for Pillow inputs")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _checked(data: bytes, name: str) -> bytes:
    _, digest, size = INPUTS[name]
    if len(data) != size or _sha(data) != digest:
        raise ValueError(f"Unexpected Pillow input: {name}")
    return data


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"Missing, oversized or linked file: {path.name}")
    return path.read_bytes()


def _prepare_inputs(directory: Path, cache: Path | None) -> None:
    """Retain original bytes for the separate offline rebuild."""
    directory.mkdir()
    opener = urllib.request.build_opener(_NoRedirect())
    for name, (url, _, size) in INPUTS.items():
        if cache is None:
            with opener.open(url, timeout=90) as response:
                if response.status != 200 or response.geturl() != url:
                    raise ValueError("Unexpected Pillow download response")
                data = response.read(size + 1)
        else:
            data = _read(cache / name, size)
        with (directory / name).open("xb") as f:
            f.write(_checked(data, name))


def _sources(archive: bytes, work: Path) -> None:
    """Copy only the pinned translation unit and its five required headers."""
    wanted = [C_FILE, *(f"src/libImaging/{name}.h" for name in HEADERS)]
    (work / "src/libImaging").mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for relative in wanted:
            member = tar.getmember(f"pillow-{BASE}/{relative}")
            if not member.isfile() or member.size > 128 * 1024:
                raise ValueError("Unexpected Pillow source member")
            source = tar.extractfile(member)
            if source is None:
                raise ValueError("Missing Pillow source member")
            with source:
                (work / relative).write_bytes(source.read())


def _compile(archive: bytes) -> tuple[bytes, str]:
    """Use the same system compiler and interpreter headers for both builds."""
    if (sys.platform != "linux" or sys.implementation.name != "cpython"
            or sys.version_info[:2] != (3, 14) or platform.machine() != "x86_64"
            or sysconfig.get_config_var("EXT_SUFFIX") != NATIVE.removeprefix("PIL/_imagingmath")):
        raise ValueError("The CI backport requires standard CPython 3.14 on x86_64 Linux")
    patch = _read(PATCH, 4096)
    if _sha(patch) != PATCH_SHA:
        raise ValueError("Pillow patch digest mismatch")
    include = Path(sysconfig.get_path("include"))
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    with tempfile.TemporaryDirectory(prefix="ovo-pillow-") as tmp:
        work = Path(tmp)
        _sources(archive, work)
        if _sha((work / C_FILE).read_bytes()) != PRISTINE_SHA:
            raise ValueError("Unexpected original ImageMath source")
        subprocess.run(
            ["/usr/bin/git", "apply", "--whitespace=error-all", "-"],
            input=patch, cwd=work, env=env, check=True, timeout=30,
        )
        if _sha((work / C_FILE).read_bytes()) != PATCHED_SHA:
            raise ValueError("Unexpected patched ImageMath source")
        compiler = "/usr/bin/gcc"
        flags = [
            "-O2", "-fPIC", "-shared", "-fwrapv", "-fno-strict-aliasing", "-fno-ident",
            "-Wl,--build-id=none,-z,relro,-z,now,-z,noexecstack", "-I", str(include),
            C_FILE, "-o", "extension.so", "-lm",
        ]
        subprocess.run([compiler, *flags], cwd=work, env=env, check=True, timeout=120)
        version = subprocess.check_output(
            [compiler, "-dumpfullversion"], cwd=work, env=env, text=True, timeout=10,
        ).strip()
        return _read(work / "extension.so", 1024 * 1024), version


def _payload(original: bytes, extension: bytes) -> dict[str, bytes]:
    """Replace one binary and the distribution metadata, retaining the upstream licence."""
    old, new = f"pillow-{BASE}.dist-info", f"pillow-{VERSION}.dist-info"
    with zipfile.ZipFile(io.BytesIO(original)) as z:
        files = {
            member.filename.replace(old + "/", new + "/", 1): z.read(member)
            for member in z.infolist() if not member.is_dir() and member.filename != old + "/RECORD"
        }
    if extension == files[NATIVE] or not extension.startswith(b"\x7fELF"):
        raise ValueError("ImageMath extension was not rebuilt")
    # Keep upstream inventories as provenance. They describe the original
    # manylinux wheel and must not be advertised as SBOMs of the local build.
    for name in list(files):
        if name.startswith(new + "/sboms/"):
            files[name.replace("/sboms/", "/upstream-sboms/")] = files.pop(name)
    files[NATIVE] = extension
    key = new + "/METADATA"
    field = f"\nVersion: {BASE}\n".encode()
    if files[key].count(field) != 1:
        raise ValueError("Unexpected upstream Pillow metadata")
    files[key] = files[key].replace(field, f"\nVersion: {VERSION}\n".encode())
    # The new binary is built for the CI host, not a new manylinux release.
    files[new + "/WHEEL"] = (
        "Wheel-Version: 1.0\nGenerator: ovo-pillow-backport\nRoot-Is-Purelib: false\n"
        f"Tag: {TAG}\n"
    ).encode()
    return files


def _pack(files: dict[str, bytes]) -> bytes:
    """Use fixed member order, timestamps and modes, and regenerate every RECORD row."""
    output = io.BytesIO()
    record = f"pillow-{VERSION}.dist-info/RECORD"
    rows = []
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in sorted(files.items()):
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rows.append(f"{name},sha256={digest},{len(data)}\n")
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr(zipfile.ZipInfo(record), "".join(rows) + f"{record},,\n")
    return output.getvalue()


def _rebuild(directory: Path) -> tuple[bytes, dict, dict[str, str]]:
    inputs = directory / "pillow-inputs"
    if inputs.is_symlink():
        raise ValueError("Pillow inputs cannot be a link")
    data = {name: _checked(_read(inputs / name, size), name) for name, (_, _, size) in INPUTS.items()}
    extension, gcc = _compile(data[SOURCE])
    files = _payload(data[UPSTREAM], extension)
    wheel = _pack(files)
    provenance = {
        "purpose": "OVO Home Assistant tests only",
        "version": VERSION, "base": BASE, "upstream_fix": COMMIT,
        "inputs": {name: _sha(blob) for name, blob in data.items()},
        "patch_sha256": PATCH_SHA, "source_before": PRISTINE_SHA, "source_after": PATCHED_SHA,
        "python": platform.python_version(), "gcc": gcc, "tag": TAG,
        "extension": NATIVE, "extension_sha256": _sha(extension),
        "upstream_sboms": sorted(name for name in files if "/upstream-sboms/" in name),
        "wheel": WHEEL, "wheel_sha256": _sha(wheel),
    }
    return wheel, provenance, {name: _sha(blob) for name, blob in files.items()}


def build(directory: Path, cache: Path | None = None) -> None:
    """Use a fresh subdirectory alongside the three verified HA wheels."""
    if directory.is_symlink() or not directory.is_dir() or any(directory.glob("pillow-*.whl")):
        raise ValueError("Expected a build directory without Pillow wheels")
    _prepare_inputs(directory / "pillow-inputs", cache)
    wheel, provenance, _ = _rebuild(directory)
    with (directory / WHEEL).open("xb") as output:
        output.write(wheel)
    with (directory / "pillow-provenance.json").open("x") as receipt:
        json.dump(provenance, receipt, indent=2, sort_keys=True)
        receipt.write("\n")
    print(f"Built {WHEEL} with the upstream ImageMath fix")


def _verified_build(directory: Path) -> tuple[dict, dict[str, str]]:
    """Reject a replaced wheel even when its adjacent provenance has also changed."""
    expected, receipt, files = _rebuild(directory)
    if (_read(directory / WHEEL, len(expected)) != expected
            or json.loads(_read(directory / "pillow-provenance.json", 8192)) != receipt):
        raise ValueError("Pillow wheel or provenance failed the independent rebuild")
    return receipt, files


def verified_payload(directory: Path) -> dict[str, str]:
    """Return the file digests for the independent inventory check."""
    _, files = _verified_build(directory)
    return files


def verify_installed(directory: Path) -> dict:
    """Run with the isolated test interpreter before executing upstream tests."""
    receipt, expected = _verified_build(directory)
    dist = metadata.distribution("Pillow")
    if dist.version != VERSION:
        raise ValueError("Unexpected Pillow distribution")
    site = Path(str(dist.locate_file(""))).resolve()
    for name, digest in expected.items():
        path = site / name
        if path.resolve() != path or _sha(_read(path, 32 * 1024 * 1024)) != digest:
            raise ValueError(f"Installed Pillow file mismatch: {name}")
    from PIL import Image, _imagingmath

    if (Image.__version__ != BASE
            or not Path(_imagingmath.__file__).samefile(site / NATIVE)
            or _sha(_read(Path(_imagingmath.__file__), 1024 * 1024)) != receipt["extension_sha256"]):
        raise ValueError("Unexpected Pillow core or loaded ImageMath extension")
    print(f"Verified {len(expected)} installed Pillow files and the loaded extension")
    return receipt


def _check_regressions(report: bytes) -> None:
    """The pinned upstream module has 26 cases and no expected skips."""
    try:
        root = ET.fromstring(report)
    except ET.ParseError as error:
        raise ValueError("Invalid upstream Pillow regression report") from error
    suites = root.findall("testsuite")
    cases = root.findall("testsuite/testcase")
    if (root.tag != "testsuites" or len(suites) != 1 or len(root) != 1
            or len(cases) != 26 or {case.get("name") for case in cases} != REGRESSION_CASES
            or suites[0].get("tests") != "26"
            or any(suites[0].get(key) != "0" for key in ("skipped", "errors", "failures"))
            or any(root.find(f".//{tag}") is not None for tag in ("skipped", "error", "failure"))):
        raise ValueError("Incomplete or unsuccessful upstream Pillow regression suite")


def _run_regressions(directory: Path) -> bytes:
    """Test the verified module without project plugins, filters or cached bytecode."""
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(name, None)
    with tempfile.TemporaryDirectory(prefix="ovo-imagemath-") as tmp:
        fixture = directory / "pillow-inputs" / REGRESSION
        (Path(tmp) / REGRESSION).write_bytes(_checked(_read(fixture, INPUTS[REGRESSION][2]), REGRESSION))
        subprocess.run(
            [sys.executable, "-I", "-m", "pytest", "-q", "-c", os.devnull, "--noconftest",
             "-p", "no:cacheprovider", "--junitxml=results.xml", REGRESSION],
            cwd=tmp, env=env, timeout=120, check=True,
        )
        report = _read(Path(tmp) / "results.xml", 1024 * 1024)
        _check_regressions(report)
    print("All 26 upstream ImageMath tests passed, including test_binary_int32_min")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--audit-evidence", type=Path, help="Write fresh build and test evidence after verification")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--input-dir", type=Path, help="Optional offline copy of the exact pinned inputs")
    mode.add_argument("--verify-installed", action="store_true", help="Verify files and run upstream regressions")
    args = parser.parse_args()
    if args.verify_installed:
        receipt = verify_installed(args.output_dir)
        report = _run_regressions(args.output_dir)
        if args.audit_evidence:
            with args.audit_evidence.open("x", encoding="utf-8") as output:
                json.dump({"build": receipt, "junit": report.decode("utf-8")}, output)
    elif args.audit_evidence:
        parser.error("--audit-evidence requires --verify-installed")
    else:
        build(args.output_dir, args.input_dir)


if __name__ == "__main__":
    main()
