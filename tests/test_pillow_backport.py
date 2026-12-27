"""The CI wheel must contain the upstream fix and survive an independent rebuild."""

import base64
import csv
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import pillow_backport as backport

ORIGINAL = b"\x7fELF-original"
REBUILT = b"\x7fELF-rebuilt"
DIST = f"pillow-{backport.VERSION}.dist-info"
BASE_DIST = f"pillow-{backport.BASE}.dist-info"


def _example_wheel():
    wheel = io.BytesIO()
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr(backport.NATIVE, ORIGINAL)
        z.writestr("PIL/_version.py", b'__version__ = "13.0.0"\n')
        z.writestr("pillow.libs/libexample.so", b"unchanged")
        z.writestr(f"{BASE_DIST}/METADATA", f"Name: pillow\nVersion: {backport.BASE}\nRequires-Python: >=3.11\n")
        z.writestr(f"{BASE_DIST}/WHEEL", b"upstream")
        z.writestr(f"{BASE_DIST}/sboms/auditwheel.cdx.json", b"original inventory")
        z.writestr(f"{BASE_DIST}/licenses/LICENSE", b"licence")
        z.writestr(f"{BASE_DIST}/RECORD", b"old record")
    return wheel.getvalue()


def test_reviewed_patch_and_pinned_sources():
    patch = backport.PATCH.read_bytes()
    assert hashlib.sha256(patch).hexdigest() == backport.PATCH_SHA
    assert patch.startswith(b"diff --git a/src/_imagingmath.c b/src/_imagingmath.c\n")
    assert patch.count(b"diff --git ") == 1
    assert backport.INPUTS[backport.REGRESSION][0].endswith(f"/{backport.COMMIT}/Tests/{backport.REGRESSION}")
    with pytest.raises(ValueError, match="redirect"):
        backport._NoRedirect().redirect_request()


@pytest.mark.parametrize("name", list(backport.INPUTS))
def test_input_checks_reject_changed_content_before_use(name, monkeypatch):
    monkeypatch.setitem(backport.INPUTS, name, ("unused", hashlib.sha256(b"expected").hexdigest(), 8))
    with pytest.raises(ValueError, match="Unexpected Pillow input"):
        backport._checked(b"modified", name)


def test_rebuild_preserves_every_unmodified_file_and_generates_valid_record():
    files = backport._payload(_example_wheel(), REBUILT)
    assert files[backport.NATIVE] == REBUILT
    assert files["pillow.libs/libexample.so"] == b"unchanged"
    assert files["PIL/_version.py"] == b'__version__ = "13.0.0"\n'
    assert files[f"{DIST}/licenses/LICENSE"] == b"licence"
    assert files[f"{DIST}/upstream-sboms/auditwheel.cdx.json"] == b"original inventory"
    assert not any(name.startswith(f"{DIST}/sboms/") for name in files)
    assert files[f"{DIST}/METADATA"] == f"Name: pillow\nVersion: {backport.VERSION}\nRequires-Python: >=3.11\n".encode()
    assert backport.TAG.encode() in files[f"{DIST}/WHEEL"]
    assert not any(name.startswith(BASE_DIST + "/") for name in files)
    wheel = backport._pack(files)
    assert backport._pack(dict(reversed(files.items()))) == wheel
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        record = f"{DIST}/RECORD"
        rows = list(csv.reader(archive.read(record).decode().splitlines()))
        assert rows[-1] == [record, "", ""]
        assert {row[0] for row in rows} == set(archive.namelist()) == {*files, record}
        for name, digest, length in rows[:-1]:
            data = archive.read(name)
            assert data == files[name]
            assert int(length) == len(data)
            assert digest == "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")


@pytest.mark.parametrize("binary", [ORIGINAL, b"wrong format"])
def test_never_relabels_an_unchanged_or_missing_extension(binary):
    with pytest.raises(ValueError, match="not rebuilt"):
        backport._payload(_example_wheel(), binary)


def test_extracts_only_named_translation_unit_and_headers(tmp_path):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name in [backport.C_FILE, *(f"src/libImaging/{h}.h" for h in backport.HEADERS), "../unrelated", "setup.py"]:
            info = tarfile.TarInfo(f"pillow-{backport.BASE}/{name}")
            info.size = 3
            tar.addfile(info, io.BytesIO(b"abc"))
    backport._sources(raw.getvalue(), tmp_path)
    assert (tmp_path / backport.C_FILE).read_bytes() == b"abc"
    assert len(list(tmp_path.rglob("*.h"))) == len(backport.HEADERS)
    assert not (tmp_path / "unrelated").exists() and not (tmp_path / "setup.py").exists()


@pytest.fixture
def local_build(tmp_path, monkeypatch):
    cache = tmp_path / "inputs"
    cache.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    for name in backport.INPUTS:
        raw = _example_wheel() if name == backport.UPSTREAM else b"trusted"
        (cache / name).write_bytes(raw)
        monkeypatch.setitem(backport.INPUTS, name, ("unused", hashlib.sha256(raw).hexdigest(), len(raw)))
    monkeypatch.setattr(backport, "_compile", lambda raw: (REBUILT, "example"))
    backport.build(out, cache)
    return out


@pytest.mark.parametrize("tamper", ["source", "fixture", "metadata", "wheel_and_receipt", "compiler_output"])
def test_verification_rebuilds_from_reviewed_inputs(local_build, monkeypatch, tamper):
    output = local_build
    wheel = output / backport.WHEEL
    receipt = output / "pillow-provenance.json"
    data = json.loads(receipt.read_text())
    assert backport.verified_payload(output)[backport.NATIVE] == hashlib.sha256(REBUILT).hexdigest()
    if tamper in {"source", "fixture"}:
        name = backport.SOURCE if tamper == "source" else backport.REGRESSION
        (output / "pillow-inputs" / name).write_bytes(b"changed")
    elif tamper == "metadata":
        data["upstream_fix"] = "unreviewed"
    elif tamper == "wheel_and_receipt":
        wheel.write_bytes(_example_wheel())
        data["extension_sha256"] = hashlib.sha256(ORIGINAL).hexdigest()
        data["wheel_sha256"] = hashlib.sha256(wheel.read_bytes()).hexdigest()
    else:
        monkeypatch.setattr(backport, "_compile", lambda raw: (b"\x7fELF-different", "example"))
    receipt.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        backport.verified_payload(output)


def test_installed_payload_checked_before_import(local_build, tmp_path, monkeypatch):
    site = tmp_path / "site"
    with zipfile.ZipFile(local_build / backport.WHEEL) as z:
        for name in z.namelist():
            target = site / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(name))
    (site / backport.NATIVE).write_bytes(ORIGINAL)
    dist = SimpleNamespace(version=backport.VERSION, locate_file=site.joinpath)
    monkeypatch.setattr(backport.metadata, "distribution", lambda name: dist)
    monkeypatch.setitem(sys.modules, "PIL", None)
    with pytest.raises(ValueError, match="Installed Pillow file mismatch"):
        backport.verify_installed(local_build)


@pytest.mark.parametrize("change", ["none", "wrong_module", "test_error", "missing_case", "stale"])
def test_evidence_requires_verified_loaded_extension_and_fresh_tests(local_build, tmp_path, monkeypatch, change):
    site = tmp_path / "site"
    with zipfile.ZipFile(local_build / backport.WHEEL) as archive:
        archive.extractall(site)
    extension = site / backport.NATIVE
    if change == "wrong_module":
        extension = tmp_path / "shadow.so"
        extension.write_bytes(REBUILT)
    dist = SimpleNamespace(version=backport.VERSION, locate_file=site.joinpath)
    monkeypatch.setattr(backport.metadata, "distribution", lambda name: dist)
    pil = SimpleNamespace(Image=SimpleNamespace(__version__=backport.BASE),
                          _imagingmath=SimpleNamespace(__file__=str(extension)))
    monkeypatch.setitem(sys.modules, "PIL", pil)
    output = tmp_path / "proof.json"
    monkeypatch.setattr(sys, "argv", ["pillow_backport.py", "--verify-installed", "--output-dir", str(local_build),
                                      "--audit-evidence", str(output)])
    calls = []

    def run(command, **kwargs):
        assert command[:4] == [sys.executable, "-I", "-m", "pytest"]
        assert "--noconftest" in command and kwargs["check"] and command[-1] == backport.REGRESSION
        assert kwargs["env"]["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
        calls.append("pytest")
        if change == "test_error":
            raise subprocess.CalledProcessError(1, command)
        cases = sorted(backport.REGRESSION_CASES)
        if change == "missing_case":
            cases.pop()
        xml = '<testsuites><testsuite tests="26" skipped="0" errors="0" failures="0">'
        xml += "".join(f'<testcase name="{name}"/>' for name in cases)
        (Path(kwargs["cwd"]) / "results.xml").write_text(xml + "</testsuite></testsuites>")

    monkeypatch.setattr(backport.subprocess, "run", run)
    if change == "none":
        backport.main()
        proof = json.loads(output.read_text())
        assert proof["build"] == json.loads((local_build / "pillow-provenance.json").read_text())
        backport._check_regressions(proof["junit"].encode())
    elif change == "stale":
        output.write_text("stale")
        with pytest.raises(FileExistsError):
            backport.main()
        assert output.read_text() == "stale"
    else:
        with pytest.raises(subprocess.CalledProcessError if change == "test_error" else ValueError):
            backport.main()
        assert not output.exists()
    assert calls == ([] if change == "wrong_module" else ["pytest"])


def test_existing_artifact_is_never_overwritten(tmp_path):
    wheel = tmp_path / backport.WHEEL
    wheel.write_bytes(b"old")
    with pytest.raises(ValueError, match="without Pillow"):
        backport.build(tmp_path)
    assert Path(wheel).read_bytes() == b"old"


@pytest.mark.parametrize("change", [
    "none", "missing", "renamed", "skipped", "duplicate", "failed", "replaced", "failures", "errors", "bad_xml",
])
def test_upstream_suite_requires_every_case_including_the_fix(change):
    cases = ["test_binary_int32_min", *sorted(backport.REGRESSION_CASES - {"test_binary_int32_min"})]
    if change == "missing":
        cases.pop()
    elif change == "renamed":
        cases[0] = "test_something_else"
    elif change == "duplicate":
        cases[-1] = cases[1]
    elif change == "replaced":
        cases[-1] = "test_something_else"
    result = "".join(f'<testcase name="{name}"/>' for name in cases)
    if change in {"skipped", "failed"}:
        marker = "skipped" if change == "skipped" else "failure"
        result = result.replace("/>", f"><{marker}/></testcase>", 1)
    xml = (f'<testsuites><testsuite tests="26" skipped="0" errors="0" failures="0">'
           f'{result}</testsuite></testsuites>').encode()
    if change in {"failures", "errors"}:
        xml = xml.replace(f'{change}="0"'.encode(), f'{change}="1"'.encode())
    elif change == "bad_xml":
        xml = xml[:-2]
    if change == "none":
        backport._check_regressions(xml)
    else:
        with pytest.raises(ValueError, match="regression"):
            backport._check_regressions(xml)
