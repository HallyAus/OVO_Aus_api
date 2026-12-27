"""Audit the verified HA backport without installing or resolving packages.

The actual installed versions are audited with OSV, including the explicitly
labeled local builds. All four verified upstream bases are also audited with
PyPI: a local suffix can sort beyond an advisory's ``last_affected`` boundary.
Both services must cover their full inventories. Preserve every raw finding.
The ImageMath fix requires independent proof against the installed runtime.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

if TYPE_CHECKING or __package__:
    from . import build_ha_security_runtime as build
    from . import pillow_backport as pillow
else:
    import build_ha_security_runtime as build
    import pillow_backport as pillow


class AuditError(ValueError):
    """The runtime, its provenance, or either security audit failed validation."""


class Findings(AuditError):
    """Keep the raw service result separate from the runtime assessment."""

    def __init__(self, report: dict, issues: list[tuple[str, str, dict]]):
        self.report = report
        self.issues = issues
        super().__init__("Known vulnerabilities were reported: " + ", ".join(report["findings"]))


# -I prevents the checkout/PYTHONPATH from shadowing runtime modules. Verify the
# installed wheel payload before importing HA; installers may omit the archive
# hash from direct_url.json, so that metadata alone is not an integrity check.
RUNTIME_INVENTORY = """
import hashlib
import importlib.metadata as metadata
import json
import sys
from pathlib import Path

expected = json.load(sys.stdin)
distribution = metadata.distribution("homeassistant")
mismatches = []
for relative, digest in expected.items():
    path = Path(distribution.locate_file(relative))
    if path.is_symlink() or not path.is_file():
        mismatches.append(relative)
        continue
    with path.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != digest:
        mismatches.append(relative)
if mismatches:
    print(json.dumps({"wheel_mismatches": mismatches}))
    raise SystemExit(1)

from homeassistant import const

print(json.dumps({
    "distributions": [
        {"name": item.metadata["Name"], "version": item.version}
        for item in metadata.distributions()
    ],
    "runtime_version": const.__version__,
    "security_backport": getattr(const, "SECURITY_BACKPORT", None),
    "verified_wheel_files": len(expected),
}))
"""


def verified_provenance(path: Path) -> tuple[dict, dict[str, str]]:
    """Bind the audit to the reviewed upstream source, patch, and built wheel."""
    provenance = json.loads(path.read_text())
    expected = {
        "json_backport_commit": build.json_backport.UPSTREAM_COMMIT,
        "json_dependency_versions": build.json_backport.VERSIONS,
        "schema_version": 1,
        "purpose": "OVO CI security runtime; not an official Home Assistant release",
        "upstream_repository": "https://github.com/home-assistant/core",
        "base_version": build.BASE_VERSION,
        "base_commit": build.BASE_COMMIT,
        "source_url": build.SOURCE_URL,
        "source_sha256": build.SOURCE_SHA256,
        "source_date_epoch": build.SOURCE_DATE_EPOCH,
        "upstream_pillow13_commit": build.UPSTREAM_PILLOW_COMMIT,
        "upstream_patch_sha256": build.UPSTREAM_PATCH_SHA256,
        "backport_patch_sha256": build.BACKPORT_PATCH_SHA256,
        "local_version": build.LOCAL_VERSION,
        "runtime_version": build.BASE_VERSION,
        "security_backport": build.SECURITY_BACKPORT,
        "pillow_version": build.PILLOW_VERSION,
        "pin_files": list(build.PIN_FILES),
        "identity_files": list(build.IDENTITY_FILES),
        "build_frontend": build.BUILD_FRONTEND,
        "upstream_build_backend": build.UPSTREAM_BUILD_BACKEND,
        "build_backend": build.BUILD_BACKEND,
        "build_backend_advisory": build.BUILD_BACKEND_ADVISORY,
        "build_backend_fix_commit": build.BUILD_BACKEND_FIX_COMMIT,
    }
    if not isinstance(provenance, dict) or any(provenance.get(key) != value for key, value in expected.items()):
        raise AuditError("Runtime provenance does not match the reviewed backport")
    wheel_name = f"homeassistant-{build.LOCAL_VERSION}-py3-none-any.whl"
    if provenance.get("wheel_filename") != wheel_name:
        raise AuditError("Unexpected provenance wheel filename")
    wheel = path.parent / wheel_name
    if wheel.is_symlink() or not wheel.is_file():
        raise AuditError("The verified wheel must accompany its provenance")
    artifact = build.verify_wheel(wheel, {})
    if any(provenance.get(key) != value for key, value in artifact.items()):
        raise AuditError("Provenance wheel hash or size does not match the artifact")

    manifest = {}
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            name = member.filename
            relative = PurePosixPath(name)
            if (relative.is_absolute() or "\\" in name
                    or any(part in {"", ".", ".."} for part in name.split("/"))
                    or relative.parts[0] not in {"homeassistant", f"homeassistant-{build.LOCAL_VERSION}.dist-info"}):
                raise AuditError("Unsafe wheel member path")
            # Installers rewrite RECORD to include generated bytecode and their
            # own metadata. Every original code/data/metadata file is checked.
            if name == f"homeassistant-{build.LOCAL_VERSION}.dist-info/RECORD":
                continue
            manifest[name] = hashlib.sha256(archive.read(member)).hexdigest()
    if not manifest:
        raise AuditError("Empty wheel payload")
    manifest.update(build.json_backport.verified_payload(path.parent))
    manifest.update(pillow.verified_payload(path.parent))
    return provenance, manifest


def dependency_inventory(rows: object) -> dict[str, str]:
    """Reject ambiguous metadata or unexpected downstream package identities."""
    if not isinstance(rows, list) or not rows:
        raise AuditError("Missing installed-distribution inventory")
    local_versions = {"homeassistant": build.LOCAL_VERSION, **build.json_backport.VERSIONS, "pillow": pillow.VERSION}
    result: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise AuditError("Invalid installed distribution metadata")
        name, version = row.get("name"), row.get("version")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", name):
            raise AuditError("Invalid installed distribution name")
        if not isinstance(version, str):
            raise AuditError("Missing installed distribution version")
        try:
            parsed_version = Version(version)
        except InvalidVersion:
            raise AuditError("Invalid installed distribution version") from None
        canonical_name = canonicalize_name(name)
        if canonical_name in result:
            raise AuditError("Duplicate installed distribution name")
        if parsed_version.local and local_versions.get(canonical_name) != version:
            raise AuditError("Unexpected local distribution; no upstream mapping is permitted")
        result[canonical_name] = version
    if result.get("homeassistant") != build.LOCAL_VERSION:
        raise AuditError("Runtime is not the reviewed, explicitly labeled HA backport")
    if result.get("pillow") != pillow.VERSION or pillow.BASE != build.PILLOW_VERSION:
        raise AuditError("Runtime Pillow does not match the patched requirement")
    required = {**build.json_backport.PINS, **build.json_backport.VERSIONS}
    if "orjson" in result or any(result.get(key) != value for key, value in required.items()):
        raise AuditError("Unexpected JSON runtime or dependency backport")
    return dict(sorted(result.items()))


def collect_runtime(runtime_python: str, manifest: dict[str, str]) -> tuple[dict, dict[str, str]]:
    """Read the actual runtime and verify every wheel file without modifying it."""
    completed = subprocess.run(
        [runtime_python, "-I", "-c", RUNTIME_INVENTORY],
        input=json.dumps(manifest), capture_output=True, text=True, check=False, timeout=120,
    )
    if completed.returncode != 0:
        raise AuditError("Runtime inventory or installed-wheel verification failed")
    runtime = json.loads(completed.stdout)
    if (not isinstance(runtime, dict)
            or runtime.get("runtime_version") != build.BASE_VERSION
            or runtime.get("security_backport") != build.SECURITY_BACKPORT
            or runtime.get("verified_wheel_files") != len(manifest)):
        raise AuditError("Installed HA runtime identity or wheel coverage does not match provenance")
    return runtime, dependency_inventory(runtime.get("distributions"))


def verify_audit_report(report: dict, expected: dict[str, str], returncode: int) -> dict:
    """A scanner's success exit alone cannot conceal skips or incomplete output."""
    if not isinstance(report, dict) or set(report) != {"dependencies", "fixes"} or report["fixes"] != []:
        raise AuditError("Invalid audit report")
    rows = report.get("dependencies")
    if not isinstance(rows, list):
        raise AuditError("Audit report has no dependency results")
    found = {}
    issues: list[tuple[str, str, dict]] = []
    for row in rows:
        if not isinstance(row, dict) or "skip_reason" in row:
            raise AuditError("The audit skipped a distribution")
        if (set(row) != {"name", "version", "vulns"}
                or not isinstance(row.get("name"), str) or not isinstance(row.get("version"), str)):
            raise AuditError("Audit report has invalid package identity")
        name = canonicalize_name(row["name"])
        if name in found:
            raise AuditError("Audit report contains duplicate distributions")
        if not isinstance(row.get("vulns"), list):
            raise AuditError("Audit report is missing vulnerability results")
        for vulnerability in row["vulns"]:
            if not isinstance(vulnerability, dict):
                raise AuditError("Malformed vulnerability identifier")
            identifier = vulnerability.get("id")
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", identifier):
                raise AuditError("Malformed vulnerability identifier")
            issues.append((name, row["version"], vulnerability))
        found[name] = row["version"]
    if found != expected:
        raise AuditError("Audit coverage does not exactly match the required inventory")
    if issues:
        findings = [f"{name}=={version} {vuln['id']}" for name, version, vuln in issues]
        raise Findings({"packages": len(found), "vulnerabilities": len(findings), "skipped": 0,
                        "findings": findings, "exit_code": returncode}, issues)
    if returncode != 0:
        raise AuditError("The vulnerability service did not complete successfully")
    return {"packages": len(found), "vulnerabilities": 0, "skipped": 0}


def run_service(auditor_python: str, service: str, inventory: dict[str, str], output_dir: Path, label: str) -> dict:
    """Query a fixed public service for exact versions; never run pip resolution."""
    requirements = output_dir / f"{label}-inventory.txt"
    requirements.write_text("".join(f"{name}=={version}\n" for name, version in inventory.items()))
    report_path = output_dir / f"{label}-audit.json"
    report_path.unlink(missing_ok=True)
    completed = subprocess.run(
        [auditor_python, "-I", "-m", "pip_audit", "--strict", "--no-deps", "--disable-pip",
         "--vulnerability-service", service, "-r", str(requirements),
         "--cache-dir", str(output_dir / "cache"), "-f", "json", "-o", str(report_path)],
        capture_output=True, text=True, check=False, timeout=600,
    )
    (output_dir / f"{label}-scanner.log").write_text(completed.stdout + completed.stderr)
    if not report_path.is_file():
        raise AuditError(f"{service} did not produce an audit report")
    return verify_audit_report(json.loads(report_path.read_text()), inventory, completed.returncode)


def _is_imagemath_finding(result: Findings) -> bool:
    """Only the reviewed public advisory is eligible. Reassess when PyPI lists a fix."""
    if result.report["exit_code"] != 1 or len(result.issues) != 1:
        return False
    name, version, issue = result.issues[0]
    return (
        (name, version) == ("pillow", "13.0.0")
        and set(issue) == {"id", "aliases", "fix_versions", "description"}
        and issue["id"] == "CVE-2026-137940"
        and issue["aliases"] == ["GHSA-rr9w-vmjp-9cg9"]
        and issue["fix_versions"] == []
        and isinstance(issue["description"], str) and bool(issue["description"].strip())
    )


def _verify_imagemath_fix(runtime_python: str, directory: Path, installed: dict[str, str],
                          manifest: dict[str, str]) -> dict:
    """Bind a fresh runtime rebuild and upstream suite to the scanner's own rebuild."""
    with tempfile.TemporaryDirectory(prefix="ovo-pillow-audit-") as tmp:
        evidence = Path(tmp) / "evidence.json"
        subprocess.run(
            [runtime_python, "-I", str(Path(pillow.__file__).resolve()), "--output-dir", str(directory.resolve()),
             "--verify-installed", "--audit-evidence", str(evidence)],
            check=True, timeout=360,
        )
        proof = json.loads(pillow._read(evidence, 2 * 1024 * 1024))
    if not isinstance(proof, dict) or not isinstance(proof.get("junit"), str):
        raise AuditError("Missing Pillow regression evidence")
    receipt = proof.get("build")
    digest = manifest.get(pillow.NATIVE, "")
    # Pin the applicability decision separately from the build recipe. A new
    # patch, fixture or distribution must be reviewed against the advisory.
    expected = {
        "base": "13.0.0", "version": "13.0.0+ovo.imagemath1",
        "upstream_fix": "f1d7ae17507a9131ee5f7599dd045a6ef4d40e08",  # pragma: allowlist secret
        "patch_sha256": "3076e1cf7fc0062d8ab96f027643603efced5e54df3702f786eedfcc2b0bdfa8",  # pragma: allowlist secret
        "source_before": "ec159e5f604c49120db05879aecb50bf18e69a9ec71e1d765fb2315cfe5712a9",  # pragma: allowlist secret
        "source_after": "d697d3af7939a965bd9d1d8778b4e5a65d9393cbaa9b74f8146e1f6a3de7d1dc",  # pragma: allowlist secret
        "extension": pillow.NATIVE, "extension_sha256": digest,
        "wheel": pillow.WHEEL, "wheel_sha256": build.file_sha256(directory / pillow.WHEEL),
    }
    inputs = {
        pillow.SOURCE: "cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510",  # pragma: allowlist secret
        pillow.UPSTREAM: "e91c2b1cbeae768c98752e67e717e283d68dae45717b41f2d91eaee648e37b7d",  # pragma: allowlist secret
        pillow.REGRESSION: "8290812cf8b36c3bd5dea0fb49f0768d475a9d24627d85e8c9c4dc591ef450d3",  # pragma: allowlist secret
    }
    if (not isinstance(receipt, dict) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or installed.get("pillow") != expected["version"]
            or receipt != json.loads(pillow._read(directory / "pillow-provenance.json", 8192))
            or any(receipt.get(key) != value for key, value in expected.items())
            or receipt.get("inputs") != inputs):
        raise AuditError("Pillow build does not match the reviewed ImageMath fix and audited files")
    pillow._check_regressions(proof["junit"].encode("utf-8"))
    return {"id": "CVE-2026-137940", "alias": "GHSA-rr9w-vmjp-9cg9", **expected,
            "inputs": inputs, "regressions": 26, "required_case": "test_binary_int32_min"}


def audit_runtime(runtime_python: str, auditor_python: str, provenance_path: Path, output_dir: Path) -> dict:
    """Require full actual-version coverage and conservative public-base coverage."""
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "summary.json"
    summary: dict = {"schema_version": 1, "status": "failed"}
    summary_path.write_text(json.dumps(summary) + "\n")
    try:
        provenance, manifest = verified_provenance(provenance_path)
        runtime, installed = collect_runtime(runtime_python, manifest)
        (output_dir / "runtime-inventory.json").write_text(json.dumps(runtime, indent=2) + "\n")
        summary["provenance"] = provenance
        summary["verified_wheel_files"] = len(manifest)
        # A local version may sort beyond an advisory's last affected version.
        # Run both checks even if one fails. Never modify the scanner reports.
        upstream = {"homeassistant": build.BASE_VERSION, **build.json_backport.BASES, "pillow": pillow.BASE}
        failures = []
        verify_fix = False
        for label, service, inventory in (("actual-osv", "osv", installed), ("upstream-pypi", "pypi", upstream)):
            key = label.replace("-", "_")
            try:
                summary[key] = run_service(auditor_python, service, inventory, output_dir, label)
            except Findings as error:
                summary[key] = error.report
                if service == "pypi" and _is_imagemath_finding(error):
                    verify_fix = True
                else:
                    failures.append(f"{label}: {error}")
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                summary[key] = {"error": str(error)}
                failures.append(f"{label}: {error}")
        if failures:
            raise AuditError(" | ".join(failures))
        if verify_fix:
            summary["fixed_in_runtime"] = _verify_imagemath_fix(
                runtime_python, provenance_path.parent, installed, manifest,
            )
        summary["status"] = "passed"
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        summary["error"] = str(error)
        raise AuditError(str(error)) from None
    finally:
        summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-python", required=True)
    parser.add_argument("--auditor-python", default=sys.executable)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        result = audit_runtime(
            arguments.runtime_python, arguments.auditor_python,
            arguments.provenance, arguments.output_dir,
        )
    except AuditError as error:
        parser.exit(1, f"Security runtime audit failed: {error}\n")
    public = result["upstream_pypi"]
    print(f"Verified {result['actual_osv']['packages']} actual distributions and "
          f"{public['packages']} public bases without skips")
    if "fixed_in_runtime" in result:
        print(f"PyPI reported {public['findings'][0]} (exit {public['exit_code']}). "
              "Verified fixed in the installed test runtime:")
        print(json.dumps(result["fixed_in_runtime"], sort_keys=True))
    else:
        print("Neither scanner reported findings")


if __name__ == "__main__":
    main()
