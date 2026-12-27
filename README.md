# OVO Energy Australia for Home Assistant

**Considering OVO?** [Compare your bill using your own rates](https://ovoreferralcode.com/electricity-calculator) or [see how I track free hours, solar and EV charging](https://ovoreferralcode.com/home-assistant). No OVO login needed.

> **[Get an OVO quote with my referral link →](https://www.ovoenergy.com.au/refer/daniel16485)**
> Eligible new customers can get **$120** on the EV Plan or EV Plan +100%, or **$60** on other eligible market plans. Bill credits arrive monthly over 12 months. Start the quote through the link and check for **DANIEL16485** before submitting. I may receive the same credit, which helps me maintain this project. [OVO terms](https://www.ovoenergy.com.au/terms/refer-a-friend) · [Check your referral](https://ovoreferralcode.com/how-to-confirm)

**Already with OVO?** [Install the integration](#-quick-start) · [Share the guide with someone comparing plans](https://ovoreferralcode.com/home-assistant) · [Track your own referrals](docs/dashboards/referrals.md)

<div align="center">

<img src="images/logo.png" alt="OVO Energy Australia" width="280"/>

<br/><br/>

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?logo=homeassistantcommunitystore)](https://my.home-assistant.io/redirect/hacs_repository/?owner=HallyAus&repository=OVO_Aus_api&category=integration)
[![CI](https://github.com/HallyAus/OVO_Aus_api/actions/workflows/ci.yml/badge.svg)](https://github.com/HallyAus/OVO_Aus_api/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/HallyAus/OVO_Aus_api?label=version)](https://github.com/HallyAus/OVO_Aus_api/releases/latest)
[![Release ZIP downloads](https://img.shields.io/github/downloads/HallyAus/OVO_Aus_api/total?label=release%20ZIP%20downloads&logo=github)](https://github.com/HallyAus/OVO_Aus_api/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.8.3+-green.svg?logo=homeassistant)](https://www.home-assistant.io/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)

![GitHub Stars](https://img.shields.io/github/stars/HallyAus/OVO_Aus_api?style=social)
![GitHub Forks](https://img.shields.io/github/forks/HallyAus/OVO_Aus_api?style=social)
![GitHub Issues](https://img.shields.io/github/issues/HallyAus/OVO_Aus_api)

**Comprehensive Home Assistant integration for OVO Energy Australia**

Track delayed meter usage, solar generation, grid imports and exports, bills,
tariffs, plan savings, and connected vehicles from Home Assistant.

**Account, tariff and billing sensors · Optional read-only vehicle data**

[Features](#features) · [Quick Start](#quick-start) · [Sensors](#sensors) · [Dashboards](#dashboard-examples) · [Contributing](#contributing)

</div>

> [!NOTE]
> The download badge counts attached GitHub release ZIPs. GitHub does not count
> HACS installs or source-code archives there, so it is not a total-user count.

---

## Dashboard templates

[Choose a dashboard](docs/guides/DASHBOARD_GUIDE.md) for an energy overview, a detailed breakdown, hourly data or referral activity. All four use built-in cards. The update includes the YAML files and leaves your existing dashboards untouched.

## What’s new in 4.13.0

Check your installed version in HACS. The [4.13.0 release notes](docs/releases/v4.13.0.md) cover the new sensors and fixes. These optional examples are installed separately.

- [Local comparison card](docs/dashboards/cost-comparison/README.md) lets you select energy sensors without OVO credentials. Enter the same period for all meters and replace the illustrative prices.
- [Free window reminder blueprint](blueprints/automation/ovo_free_window_reminder.yaml) shows a local notification only. It never switches a device.
- [Referral dashboard and optional monthly helpers](docs/dashboards/referrals.md) require the **Referral Records** sensor added in 4.13.0. Counts include all reported statuses. Use the status breakdown to distinguish records from completed switches.

### Vehicle updates, billing and data quality

Integration Health now lists affected sources when only part of a refresh fails. Check vehicle status and last success separately if the account works but the vehicle is unavailable. A failed optional schedule request leaves available battery and range data intact. An intentionally removed vehicle may remain flagged as missing until its obsolete registry entry is removed and the integration is reloaded.

A saved manual billing day still takes precedence over statement dates. Rate breakdown totals include all grid import bands. A missing daily supply charge leaves the bill estimate unknown. Genuine zero charges are supported. Last verified referral data stays visible with a stale label during a partial outage until a successful update or reload.

OVO readings are delayed: the Energy Dashboard records changes when this integration receives them. It does not backdate readings to their original consumption hours.

## Time of use and manual prices

Open **Settings → Devices & services → OVO Energy Australia → Configure**. In advanced settings, enter your network's peak start and end hours if OVO does not provide rate labels. The end hour is excluded. Overnight windows work too.

- **Peak Consumption (Last 7 Days)** and **Off-Peak Consumption (Last 7 Days)** show grid imports in kWh. In Developer Tools → States, expand either sensor. Its `daily_breakdown` and `hourly_breakdown` attributes list positive readings for that period, keyed by Sydney date or timestamp with UTC offset. Missing hours are omitted. The two totals exclude other categories such as free usage and unclassified readings.
- **Peak Cost (Last 7 Days)** and **Off-Peak Cost (Last 7 Days)** show AUD for the corresponding readings. Each requires a charge for every contributing reading. A missing charge or empty period gives an unknown value. An explicit zero charge is valid. These sensors do not estimate a bill from current prices.
- **Current Electricity Price** gives the live AUD/kWh price in your Home Assistant time zone. **Cost per kWh** is a seven-day average. Change individual prices in advanced settings to override OVO for the relevant period. The rate source appears in the tariff attributes. The original product agreement remains visible in Plan Information. Free windows stay free.
- For upgrades, previously saved rates remain fallbacks until you explicitly change a price. You can restore automatic prices without changing the billing day or peak window.

OVO labels take priority in historical data. Without a label, Free 3 covers 11:00 to 14:00 and Free 4 covers 11:00 to 15:00. Automatic plan selection uses the agreement covering each reading when available. If the data conflicts, usage can remain unclassified. Historical changes do not rewrite past Home Assistant recorder entries.

## ⚡ Home Assistant Energy Dashboard

The integration ships three sensors purpose-built for HA's built-in **Energy Dashboard** (Settings → Energy). In each picker, choose the matching sensor from the **Energy Dashboard** device:

| Dashboard slot | Pick the sensor named |
|----------------|-----------------------|
| **Grid consumption** | *Grid Import (Energy Dashboard)* |
| **Return to grid** | *Grid Export (Energy Dashboard)* |
| **Solar production** | *Solar Production (Energy Dashboard)* |

These are cumulative month-to-date totals (`state_class: total` with a monthly `last_reset`), which is the form the Energy Dashboard expects — so daily and monthly bars populate correctly. Note OVO publishes usage with about a day's delay, so the dashboard fills in a day behind.

---

## ✨ Features

### 📊 Comprehensive Sensors with Automatic Plan Detection

The integration connects to OVO's GraphQL API and detects recognised plans,
available rates, and account details automatically. Distributor-specific TOU
peak boundaries can be supplied in Configure when OVO does not return them.

| Category | What You Get |
|----------|-------------|
| **Daily / Monthly / Yearly** | Solar generation, grid consumption, export -- both kWh and AUD |
| **Rate Breakdown** | Yesterday, month, year, and all-time tariff detail without rotating Day 1-7 entities |
| **Plan Savings** | One entity with daily, monthly, and yearly OVO-calculated savings attributes |
| **Hourly Data** | 7-day rolling window with per-hour granularity and heatmap sensor |
| **Week-over-Week Comparison** | This week vs last week with net usage cost after export credit |
| **Weekday vs Weekend Analysis** | Household consumption and net usage cost by day type |
| **Solar Self-Sufficiency** | Percentage of energy consumed from your own panels |
| **Bill Estimator** | The single forecast, including standing charges and export credits |
| **Cost per kWh** | Net household usage, grid import, and export-credit rates |
| **High Usage Day Rankings** | Top household-use days: grid import + self-consumed solar |
| **Hourly Heatmap** | Usage patterns by day-of-week and hour |
| **Solar Export Analysis** | Export credit, export rate, opportunity cost vs self-consumption |
| **Account Balance** | Current OVO account balance |
| **Plan Information** | Diagnostic sensor with all plan rates, standing/demand charges and applicable schedule windows |
| **Integration Health** | API health plus newest usage date, expected delay, and stale-data warning |
| **⚡ Tariff Period Indicator** | Shows the scheduled current rate and next change for Free 3, Free 4, EV, flat and configured TOU plans |
| **🔌 EV Charging Tracker** | Monthly and yearly EV charging kWh and cost |
| **🚗 Connected Vehicle** | Live battery/range/cable/mode, charge limit and boost state, readiness/credential health, charging preferences and weekly/tariff schedules, full charge-plan windows, demand-period settings, and monthly vehicle kWh/cost/rate history |

### 🏠 Real-World Results

One user on the **EV Plan** sees:

- **$1,066/year saved** vs the One Plan (OVO-calculated)
- **30--50 kWh/day** solar generation
- **8c/kWh** overnight EV charging (vs 37c standard rate)
- **Free electricity** 11 am -- 2 pm daily
- **2.8c/kWh** feed-in tariff

### ⚡ Technical Highlights

- **OAuth2 PKCE** authentication via Auth0 with automatic token refresh
- **401 retry** with automatic re-authentication
- **DST-aware** timezone handling using `ZoneInfo("Australia/Sydney")`
- **Dynamic hourly sensors** that survive midnight without a restart
- **Data-driven architecture** -- add sensors by editing a list, not writing classes
- **169 automated tests** with CI/CD via GitHub Actions
- **HACS compatible** with one-click install

---

## 🚀 Quick Start

### Install via HACS (Recommended)

Click the button below to add the repository in one step:

[![Open HACS Repository](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=HallyAus&repository=OVO_Aus_api&category=integration)

Or manually:

1. Open **HACS** > **Integrations** > three-dot menu > **Custom repositories**
2. Add `https://github.com/HallyAus/OVO_Aus_api` as an **Integration**
3. Click **Download**
4. Restart Home Assistant

### Manual Install

1. Download the [latest release ZIP](https://github.com/HallyAus/OVO_Aus_api/releases/latest/download/ovo_energy_au.zip)
2. Copy `custom_components/ovo_energy_au` into your `config/custom_components/` directory
3. Restart Home Assistant

### Configure

1. Go to **Settings** > **Devices & Services** > **Add Integration**
2. Search for **OVO Energy Australia**
3. Enter your OVO email and password
4. Done -- your plan, rates, and core sensors are created automatically

> [!IMPORTANT]
> Home Assistant **2026.8.3 or newer** is required. Older Container releases can
> fail to install the integration's PyJWT requirement before setup (#81).

The focused account surface contains 105 entities; an enrolled vehicle adds 19
on its own linked device. Upgrades remove 161 obsolete moving Day 1-7/hourly-day
registry entries plus 15 scalar entities replaced by richer summaries.

If your account is enrolled in OVO EV Control, a separate vehicle device is
created automatically. It uses the same MyOVO login and read-only requests; no
extra token or setup is required. VIN, location/home state, raw platform IDs,
and vendor certificate URLs are discarded before data reaches Home Assistant.
This release does not start charging or change vehicle settings.

> [!WARNING]
> **Don't pick the built-in "OVO Energy" integration.** Home Assistant ships a
> separate OVO UK integration (`ovo_energy`). Select **OVO Energy Australia**
> (`ovo_energy_au`). If a log mentions `homeassistant/components/ovo_energy` or
> `No customer id set`, remove the UK integration and add this one instead.

### Tariff Schedule and Peak/Off-Peak Split (Optional)

Free 3 (11am-2pm), Free 4 (11am-3pm), and EV overnight (midnight-6am) product windows are applied automatically. OVO's API does not provide every distributor-specific peak boundary and can report paid usage as one `OTHER` bucket. Open the integration's **Configure** dialog and set **Peak Window Start/End Hour** (for example, 15 and 21 for 3pm-9pm). Current Tariff Period and the hourly TOU breakdown then report Peak inside that window and Off-Peak outside it. Leave both values equal to disable the manual split.

When an account moves to another recognised OVO plan, the integration detects the new plan on refresh. A plan explicitly saved in **Configure** remains a manual override.

The live tariff period, electricity price and free-window binary sensor follow
Home Assistant's configured timezone. For a Sydney property, select
**Australia/Sydney** in Home Assistant; daylight saving is handled automatically.
Interstate installations use their own local timezone, preserving the correction
for [issue #86](https://github.com/HallyAus/OVO_Aus_api/issues/86).

The free-window binary sensor is on from 11:00 inclusive until 14:00 exclusive
for Free 3, or until 15:00 exclusive for Free 4. These live tariff entities update
at local whole-hour boundaries without waiting for an OVO API refresh. Normal
Home Assistant scheduler latency applies. The `hours_remaining` attribute is a
fractional snapshot refreshed with entity updates, not a continuously ticking
countdown. OVO usage totals still arrive on the provider's normal delayed schedule.

---

## 📡 Sensors

All sensors are grouped into logical device categories in Home Assistant for easy navigation.

### ⚡ Core Energy (Daily / Monthly / Yearly)

| Sensor | Unit | Description |
|--------|------|-------------|
| Solar Consumption | kWh | Energy consumed from solar panels |
| Grid Consumption | kWh | Energy drawn from the grid |
| Return to Grid | kWh | Energy exported to the grid |
| Solar Feed-in Credit | AUD | Credit earned from solar export |
| Grid Charge | AUD | Cost of grid energy |
| Return to Grid Charge | AUD | Value of exported energy |

These six sensors are available for each period: **Yesterday**, **This Month**, **This Year**, **Last Week**, **Last Month**, and **Month to Date**.

### 💰 Rate Breakdown

Stable summaries for Yesterday, This Month, This Year, and All Time show
consumption and cost split by rate type without rotating Day 1–7 entity IDs:

| Rate Type | Example Use |
|-----------|-------------|
| `EV_OFFPEAK` | Overnight EV charging at discounted rate |
| `FREE_3` | Free electricity window (e.g., 11 am -- 2 pm) |
| `PEAK` | Highest-cost period |
| `SHOULDER` | Mid-cost period |
| `OFF_PEAK` | Standard off-peak |
| `OTHER` | Catch-all for remaining intervals |

Each summary also includes counterfactual analysis showing what the same usage
would have cost on another rate structure.

### 🏆 OVO Savings

| Sensor | State and attributes |
|--------|----------------------|
| Plan Savings | Yearly summary state; daily, monthly, yearly, comparison, rating, and recommendation attributes |

These values are calculated by OVO's own comparison engine, not estimated locally.

### 🧠 Analytics & Insights

| Sensor Group | Sensors | Purpose |
|-------------|---------|---------|
| Week Comparison | 6 | This week vs last week (solar, grid, net usage cost + % change) |
| Weekday vs Weekend | 4 | Household consumption and net usage cost by day type |
| Peak Usage | 1 | Highest consumption 4-hour window |
| Self-Sufficiency | 1 | Percentage of energy from solar |
| High Usage Days | 1 | Top 5 consumption days (last 30 days) |
| Hourly Heatmap | 1 | Day-of-week / hour usage grid |
| Cost per kWh | 3 | Net usage, grid-import, and export-credit rates |
| Bill Estimate | 4 | MTD, projected, remaining, and daily average including supply charges |
| Solar Export | 4 | Export credit, rate, potential savings, opportunity cost |

### ⏰ Hourly Data

- **7-day rolling window** with solar, grid, and export totals
- **Yesterday hourly** sensors for quick graph display
- Full hourly entries available in sensor attributes
- OVO meter usage is not real-time; yesterday's complete data normally arrives the following morning

### 🔧 Other

| Sensor | Category |
|--------|----------|
| Account Balance | Account |
| Plan Information | Diagnostic |
| Integration Health | Diagnostic |

---

## 📊 Dashboard Examples

After updating, copy the YAML you want from `config/custom_components/ovo_energy_au/dashboard_examples/` into a **new** dashboard. Keep your edits outside the integration folder so future updates preserve them. [Setup and entity mapping](docs/guides/DASHBOARD_GUIDE.md)

| Template | What it shows |
|------|-------------|
| [Simple](docs/dashboards/dashboard_simple.yaml) | Energy use, rates and charges at a glance |
| [Detailed](docs/dashboards/dashboard_example.yaml) | Usage, bill estimates and tariff breakdowns |
| [Hourly](docs/dashboards/dashboard_hourly.yaml) | Meter intervals and usage patterns |
| [Referrals](docs/dashboards/referrals.md) | Record statuses, credits and seven-day trends, with optional monthly helpers |

### Quick Example

```yaml
type: entities
title: Yesterday's Energy
entities:
  - sensor.ovo_energy_au_yesterday_solar_consumption
  - sensor.ovo_energy_au_yesterday_grid_consumption
  - sensor.ovo_energy_au_yesterday_return_to_grid
  - sensor.ovo_energy_au_yesterday_grid_charge
  - sensor.ovo_energy_au_ovo_savings_plan_savings
```

---

## 🏗️ Technical Details

### Architecture

```
custom_components/ovo_energy_au/
  __init__.py          # Integration setup and lifecycle
  coordinator.py       # DataUpdateCoordinator, 5-min polling
  api.py               # OAuth2 PKCE auth, GraphQL client
  sensor.py            # Sensor platform and rich summary entities
  config_flow.py       # UI config + options flow
  models.py            # TypedDict / dataclass definitions
  const.py             # Constants and plan defaults
  graphql/
    queries.py         # All GraphQL query strings
  sensors/
    definitions.py     # Data-driven sensor definitions
    base.py            # Base sensor classes
  analytics/
    interval.py        # Daily/monthly/yearly aggregation
    hourly.py          # Hourly data processing
    insights.py        # Derived analytics (week comparison, heatmap, etc.)
```

### API

The integration communicates with OVO Energy Australia's GraphQL API:

- **Authentication:** OAuth2 PKCE flow via Auth0 (`auth.ovoenergy.com.au`)
- **Token refresh:** Automatic, with 401 retry and re-authentication fallback
- **Polling** runs every five minutes. Each account reuses successful responses on the schedule below.
- **Data source:** Daily data is available after 6:00 AM for the previous day
- **Timezone:** Live tariff windows use Home Assistant's configured local timezone; existing API period parsing and historical aggregation use `ZoneInfo("Australia/Sydney")`. Both use timezone-aware datetimes.

| Source | When OVO is checked |
| --- | --- |
| Known vehicles, including a temporarily missing vehicle | Every five minutes |
| Vehicle discovery after a confirmed empty result | Every 24 hours |
| Interval and hourly usage | Every hour. Hourly usage is also requested when the Sydney date changes. |
| Plan, statements, payments and referrals, contact and balance, billing overview, meter details | Every six hours. A plan with no remaining active agreement is checked sooner. |

Usage can appear up to about an hour after OVO publishes it. Bills and balances can take about six hours. Home Assistant recalculates date ranges, bill estimates and tariff breakdowns every five minutes. Live tariff windows still follow the Home Assistant local clock.

Failed reads are retried on the next poll. [Refresh energy data](docs/actions.md) checks every source immediately, including newly linked vehicles. Reloading an entry also starts with a fresh set of requests.

Integration Health reports the time of the last successful interval fetch in `last_successful_update`. Hourly usage, referrals and vehicle telemetry keep their own successful fetch times. Recalculating from stored readings leaves those times unchanged.

### Null Safety

OVO's API can return `null` for charge fields when data is not yet available. All sensors handle this gracefully and show "Unknown" rather than crashing.

---

## 🔍 Troubleshooting

| Problem | Solution |
|---------|----------|
| OAuth authentication fails | Verify credentials are for OVO Energy **Australia** (not UK). Check HA logs for details. |
| Sensors show "Unknown" | Wait until after 6:00 AM for yesterday's data. Check the Integration Health diagnostic sensor. |
| Sensors missing after install | Restart Home Assistant. Check Developer Tools > States for `ovo_energy_au` entities. |
| Token expires frequently | The integration handles this automatically. If persistent, remove and re-add the integration. |
| “Entity no longer has a state class” after v4.8.2 | Upgrade and restart. v4.9+ removes the affected rotating Day 1-7 entities. If Home Assistant still offers to delete their orphaned long-term statistics, that history belonged to moving day labels and can be removed from the repair dialog; normal state history and current stable entities are unaffected. |

---

## 🤝 Contributing

Contributions are welcome. Here is how to get started:

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/my-change`)
3. Run tests: `pytest tests/`
4. Run linting: `ruff check .`
5. Submit a pull request

### Home Assistant runtime and security checks

The real Home Assistant tests use HA 2026.10.4 with the Pillow 13 and meteorjson
compatibility changes. A separate test wheel applies [Pillow's ImageMath fix](https://github.com/python-pillow/Pillow/pull/10641)
to Pillow 13.0.0. Only the affected extension is recompiled. The builder checks
the input hashes and retains the original licences and upstream inventories.
Use standard CPython 3.14 on x86_64 Linux with its development headers, GCC and
Git. Start in a fresh virtual environment with unused output directories.

```bash
python -m venv /tmp/ovo-ha-build
/tmp/ovo-ha-build/bin/python -m pip install build==1.6.1
/tmp/ovo-ha-build/bin/python scripts/build_ha_security_runtime.py --output-dir /tmp/ovo-ha-security
/tmp/ovo-ha-build/bin/python -I scripts/pillow_backport.py --output-dir /tmp/ovo-ha-security
python -m pip install --find-links /tmp/ovo-ha-security -r requirements-test-ha.txt
python -m pip check
python -I scripts/pillow_backport.py --output-dir /tmp/ovo-ha-security --verify-installed
python -m pytest tests_ha/ -q --asyncio-mode=auto
```

Verification rebuilds Pillow on the same host, compares every installed payload
file and requires all 26 upstream ImageMath tests to pass. Run the scanner in
a separate environment on that host. It checks every installed distribution
with OSV and all four public base versions with PyPI. Missing packages, skipped
checks, scanner errors and any finding in the installed inventory block a merge.

PyPI flags [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
in stock Pillow 13.0.0. The audit keeps that finding and its exit code in
`upstream_pypi`. It records `fixed_in_runtime` only when this is the sole
finding and the installed `13.0.0+ovo.imagemath1` proves it contains
[the upstream fix](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08).
The scanner and test interpreters independently rebuild the wheel. The audit
compares the pinned inputs, patch, wheel and loaded extension, then requires
a fresh pass of all 26 named upstream cases. Any other public finding, a
published fix listed for this advisory or a mismatch blocks the merge.
The wheel is used only in CI and is absent from the HACS release.

```bash
python -m venv /tmp/ovo-ha-auditor
/tmp/ovo-ha-auditor/bin/python -m pip install pip-audit==2.10.1
/tmp/ovo-ha-auditor/bin/python scripts/audit_ha_security_runtime.py \
  --runtime-python "$(command -v python)" \
  --provenance /tmp/ovo-ha-security/provenance.json \
  --output-dir /tmp/ovo-ha-audit
```

This is the repository's test runtime. Installing the OVO integration through
HACS does not replace Home Assistant core or upgrade an existing installation's
Pillow. See the [PR #92 review](docs/reviews/pr92-tariff-security-review.md) for
the backport provenance, validation results and merge checks.

### Areas Where Help Is Appreciated

- Dashboard templates and card examples
- Testing with different OVO plan types (Basic, One, Free 3, Free 4, EV)
- Documentation and guides
- Support for additional tariff structures

See [`CHANGELOG.md`](CHANGELOG.md) for version history and [`CLAUDE.md`](CLAUDE.md) for the project development guide.

---

## 💬 Support

If you are looking at other services, these optional referral links also help fund the project. I may receive a benefit if you use them.

- [Tesla referral](https://www.tesla.com/referral/daniel25061)
- [Starlink referral](https://starlink.com/?referral=RC-2455784-77014-69&app_source=share)

- **Issues:** [GitHub Issues](https://github.com/HallyAus/OVO_Aus_api/issues)

---

**Disclaimer:** This is an unofficial, community-built integration. It is not affiliated with, endorsed by, or supported by OVO Energy Australia.

---

## A friendly note to OVO Energy Australia

Thank you for helping Australian households understand their energy use and
make the most of renewable energy and time-of-use plans. This independent
project exists because OVO customers want to bring their energy data into the
smart homes they already use.

We would love to work with OVO on a documented, supported customer API or an
official Home Assistant pathway. It would make the experience safer, more
reliable, and easier for everyone. If you are part of the OVO team and would
like to chat, please [get in touch through GitHub](https://github.com/HallyAus/OVO_Aus_api/issues).

---

<div align="center">

Built for the Australian solar and EV community.

</div>
