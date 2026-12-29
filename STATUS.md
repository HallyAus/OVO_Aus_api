# Current status — OVO Energy Australia

Volatile project state for coding agents and maintainers. Update this file when release/runtime/CI truth changes. Do not put permanent engineering rules here; those belong in `AGENTS.md`. Historical incidents belong in `LEARNINGS.md`.

## 28 December 2026 Sydney

The dependency audit for [PR #118](https://github.com/HallyAus/OVO_Aus_api/pull/118)
keeps the stock Pillow 13.0.0 finding visible. It can recognise the ImageMath
fix in the isolated test runtime after both complete scans, independent
rebuilds, installed file and loaded extension checks, and a fresh run of all
26 upstream tests. Every other finding blocks release. When PyPI lists a fix
for this advisory, review the official build and retire the temporary backport.
See the [audit instructions](README.md) for the evidence recorded by the gate.

## 26 December 2026 Sydney

Version 4.13.3 is prepared for review. The polling change keeps the five
minute coordinator cycle and schedules each source separately. See the
[release notes](docs/releases/v4.13.3.md) for the intervals and manual action.

The proposed CI runtime adds [Pillow's ImageMath fix](https://github.com/python-pillow/Pillow/pull/10641)
to the test environment for [#117](https://github.com/HallyAus/OVO_Aus_api/issues/117).
Verification rebuilds the wheel and requires the upstream regression to pass.
The public Pillow 13.0.0 base remains subject to [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9).
The gate still requires a clean installed inventory and all four public bases.
Retire this wheel when a compatible official fix passes the same checks.
This change does not update Pillow in household installations.

## 14 December 2026 Sydney

The HACS and hassfest wrappers live in `ci/actions/`. The weekly Docker updater resolved both images but [GitHub rejected PR creation](https://github.com/HallyAus/OVO_Aus_api/actions/runs/49170054472) under `.github/actions/`. The move keeps both pinned digests and the Monday schedule. Verify the next Docker update on the default branch can open a PR for a changed digest.

Version 4.13.2 includes the billing device and EV discovery changes from #102, read-only vehicle metadata fixes, historical time-of-use breakdowns and explicit price overrides. See [release notes](docs/releases/v4.13.2.md). Version 4.13.1 shipped at 1d8debe. Verify the current release, installed package and loaded integration independently.

[4.13.0](https://github.com/HallyAus/OVO_Aus_api/releases/tag/v4.13.0) shipped at c277ebe with a clean dependency audit. Source 4.13.1 packages the optional dashboard examples alongside the integration. These templates do not write to Lovelace or create helpers automatically.

Version 4.13.0 includes [PR #107](https://github.com/HallyAus/OVO_Aus_api/pull/107) and [release notes](docs/releases/v4.13.0.md) covering referral counts, source health, tariff and bill estimate fixes, and optional local dashboards. GitHub and the household installation both reported 4.12.0 before release preparation. Verify publication in GitHub Releases and installation separately in HACS.

The CI runtime backports [Home Assistant's meteorjson bridge](https://github.com/home-assistant/core/pull/197772). It replaces the orjson requirement in HA and two checked pure Python wheels so the vulnerable native package is absent. The audit checks the installed inventory and all three public bases. The bridge and backports are test-only. Review the fork before its announced maintenance end on 31 May 2027 and retire these backports once compatible official dependencies are available.

The following November and October release and runner observations are historical.

## PR #92 review — 2026-11-02 Sydney

- Reviewed the original contribution at `4fe5c65f7bb29d2ded56278943ddc46f239f559b`.
- Real Home Assistant reproductions confirmed sensor-class state handling made
  the new binary entity publish `unknown`, and clock boundaries did not publish
  tariff/price changes without a coordinator refresh. Corrected with a
  platform-neutral tariff base and entity-owned local time listeners.
- Preserved the explicit customer-local timezone fix from issue #86 and commit
  `64c417f2`; forcing Sydney globally would restore the Adelaide regression.
- Added binary-state, Free 3/Free 4 boundary, DST, interstate, timer lifecycle,
  zero-rate, privacy and malformed-rate regressions.
- The requested repository security cleanup also fixes credential forwarding
  through redirects, legacy token disclosure/retention, provider error leakage,
  malformed token cache updates and release-tool integrity failures.
- Security remains a merge gate. The original stable HA 2026.10.4 pins Pillow
  12.3.0. The test runtime now builds a labelled stable security backport,
  `homeassistant==2026.10.4+ovo.pillow13.1`, with the official upstream Pillow 13
  change applied consistently to all 12 affected dependency locations.
  The original official test harness remains at 0.13.375. Normal dependency
  resolution must succeed; no conflicting package is forced into the runtime.
  The isolated backend is explicitly patched to `setuptools==84.1.0` for
  `GHSA-xmj3-9gf7-h52w`; build and scanner dependency graphs are also audited.
- The build verifies immutable source/patch provenance. Full installed-package
  OSV auditing is supplemented with a conservative PyPI audit of the verified
  upstream HA base, so a custom version label cannot hide an upstream advisory.
  Audit coverage must equal the inventory with zero skips or ignored findings.
- New GitHub CI jobs explicitly check secrets, production source security,
  external package dependencies and the actual patched Home Assistant dependency
  set. Existing Ruff, unit, runtime, hassfest and HACS gates remain in place.
- Final local verification: 457 unit/tool tests plus 24 subtests, 40 real-HA
  regressions, production Bandit, Ruff, secret scanning and official hassfest
  pass. The corrected runtime audit covers all 153 installed distributions
  plus the verified upstream base, with zero known vulnerabilities or skips.
- These are review-branch changes, not a release. See
  `docs/reviews/pr92-tariff-security-review.md` for exact validation results.

## Production / release

- Latest stable GitHub/HACS release: **v4.10.2**, published 2026-10-20T07:37:35Z with `ovo_energy_au.zip`.
- Latest stable release target: `eb201cfe3c5063feff56f3b14c4ce2cd9d3f19cb`.
- Current source version: **4.10.2**. The published release removes promotional content
  from Home Assistant and HACS dialogs while keeping support links in README.
- Main rechecked at `d3ebf9de719547e15efeca491d5dad4e2a570430`; review work is on
  `fix/pr92-tariffs-security-review` in corrective PR #93, retaining PR #92's
  contributor commit. No new release or merge has been performed.
- Distribution: HACS resolves from the latest GitHub release; a version present only on `main` has not shipped to users.

## Supported runtime

- Home Assistant minimum advertised/enforced by HACS: **2026.8.3**.
- Python support: 3.11+; CI unit checks currently run on Python 3.12.
- Home Assistant runtime regressions run on Python 3.14 using the explicit
  2026.10.4 security backport and official fixture dependency pinned in
  `requirements-test-ha.txt`. The distribution carries its custom version;
  HA's internal calendar version remains the stable base for version guards.
- Package dependency contract: standalone Python installs require
  `PyJWT>=2.15.1,<3.0.0` and `aiohttp>=3.14.4,<4.0.0`. The integration manifest
  leaves core-owned packages to Home Assistant rather than reinstalling or
  overriding its exact pins. The separate runtime dependency audit checks the
  actual test environment. HACS installation does not update Home Assistant core
  or repair Pillow in an existing installation; this test build is not an
  official HA release or a deployment to users.
- Timezone authority: customer-local HA configuration for live tariff windows;
  `Australia/Sydney` for existing OVO API parsing and historical aggregation.

## CI gates

GitHub is canonical under the 2026-10-22 policy in `AGENTS.md`. The retired
Gitea/recovery scripts are retained for offline verification only; no former
hosting or deployment route was reactivated.

The repository's Actions settings were directly inspected on 2026-11-02 Sydney:
**Disable actions** is selected. Default workflow-token permissions are read-only,
first-time fork contributors need approval, and Actions cannot approve PRs.
The corrective PR has a successful GitGuardian secret check, but GitHub Actions
cannot execute the following required gates while Actions is disabled:

1. Ruff lint.
2. Unit/packaging tests.
3. Official Home Assistant hassfest.
4. Official HACS integration validation.
5. Actual Home Assistant runtime regressions, including tariff and Pillow checks.
6. Secrets, production Python security, offline tools and external dependencies.
7. Exact Home Assistant dependency audit and conservative upstream-base audit.

CI uses hosted runners, read-only tokens, immutable action revisions and
validator images. Release verification refuses publication unless every named
job succeeded in the latest main-push run for the exact source SHA. Local checks
do not substitute for missing hosted CI or HACS results.

Dependabot auto-merge enables a merge commit only for semver-patch updates.
Minor and major updates stay open for review. `dependabot/fetch-metadata` is
pinned to v3.1.0 (`25dd0e34f4fe68f24cc83900b1fe3fe149efef98`). Workflows that
use secrets keep a top-level permissions block, and non-`actions/*` actions in
those workflows stay pinned to a full commit.

Treat exact test counts as volatile; inspect the current run rather than copying old counts from README/docs.

## Current product state

- Cloud-polling Home Assistant integration for OVO Energy Australia.
- Auth: Auth0 OAuth2 + PKCE against the MyOVO web flow; there is no supported public OVO developer API contract for this integration.
- EV data: optional read-only OVO EV Control/Kaluza integration using a separate token chain.
- Energy Dashboard totals use source-period-aware reset dates so delayed OVO data is not re-anchored to the wrong month.
- Missing hourly data is represented as unknown rather than zero.
- Active tariff/product selection excludes future/expired agreements and separates solar export credits from grid-import tariff buckets.
- Vehicle commands/mutations remain deliberately unsupported.

## Current operational constraints

- OVO normally publishes usage about a day late. Do not treat absence of today's readings as an outage by itself.
- Live platform verification requires a real OVO account. Any such probe must be read-only and credentials must not be persisted to source, logs, CI, issues or artifacts.
- Auth and API behaviour can change upstream without notice because the integration follows OVO's web/API behaviour rather than a stable public developer contract.

## Before starting substantial work

1. Confirm remote `main` still points to the expected current commit.
2. Read `AGENTS.md`.
3. Read relevant entries in `LEARNINGS.md` for auth, vehicles, analytics, entity identity or releases.
4. Inspect current open issues and recent CI if the task concerns a reported regression.
5. Update this file if the work changes any volatile truth above.
