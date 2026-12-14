# OVO dashboards for Home Assistant

Start with **Simple** if you want current prices and a bill forecast. All four dashboards use [built-in sections](https://www.home-assistant.io/dashboards/sections/) that stack on phones. No extra frontend cards, scripts or themes are required.

| Template | What you can check | Before you start |
| --- | --- | --- |
| [Simple](../dashboards/dashboard_simple.yaml) | Next tariff change, free window, bill forecast, monthly totals and weekly changes | Check the latest meter date before comparing days. |
| [Detailed](../dashboards/dashboard_example.yaml) | Four views covering account health, billing cycles, recent energy use, rate breakdowns, solar and hourly coverage | Keep account balances private. Price history uses Recorder. |
| [Hourly](../dashboards/dashboard_hourly.yaml) | Yesterday's imports, solar and exports by interval, with a grid usage chart and seven-day totals | Enable the optional sensors below. |
| [Referrals](../dashboards/referrals.yaml) | Status counts, earnings, data freshness and seven-day trends | See the [referral guide](../dashboards/referrals.md) for monthly helpers and optional local alerts. |

## Install without replacing your dashboard

1. Set up **OVO Energy Australia** in Home Assistant and allow a successful refresh. With version 4.13.1 or later, the examples are included under `custom_components/ovo_energy_au/dashboard_examples/` in your configuration directory. Alternatively, open a template above and copy its raw YAML.
2. Open **Settings > Devices & services > Entities** and filter by OVO Energy Australia. Select the right account. Compare its entity IDs against the sample IDs in the YAML. The examples assume separate category devices and default English names. Older registrations, renamed devices, consolidated devices and multiple accounts can change the IDs.
3. Edit **a copy** of the YAML. Replace every occurrence of each changed ID, including IDs inside quoted [Markdown templates](https://www.home-assistant.io/dashboards/markdown/). For example, find the **Current Tariff Period** entity and replace `sensor.ovo_energy_au_current_tariff_period` everywhere if it differs. Keep the domain, including `binary_sensor.` for the free window.
4. Under **Settings > Dashboards**, add a new empty dashboard. Choose admin-only access if appropriate. Open the new dashboard, choose **Edit dashboard**, then open **Raw configuration editor** from the menu. Replace the empty configuration with one entire file, including `title` and `views`. Save.
5. Check the plan, latest meter day and last bill against MyOVO. Remove rows for data your account does not provide. Keep any customised YAML outside the integration directory, which HACS can replace during updates.

These examples display sensors only. Dashboard visibility does not protect access to the underlying entities. Avoid putting balances, bills or referral earnings on shared screens. Updating the integration does not automatically change dashboards you previously created.

## Enable hourly detail

In **Settings > Devices & services > Entities**, include disabled entities in the filter. Find each sensor below for the same account, open its settings, enable it and save. Allow time for the integration to reload and refresh. The Simple and Detailed dashboards work without these optional entities.

| Device | Sensors to enable |
| --- | --- |
| Hourly Graph Data | Yesterday Grid Hourly, Yesterday Solar Hourly, Yesterday Export Hourly |
| Hourly Data | Hourly Grid Total (Last 7 Days), Hourly Solar Total (Last 7 Days), Hourly Return to Grid Total (Last 7 Days), Hourly Data Entries |
| Usage Patterns | Hourly Usage Heatmap |

The import profile scales each bar to the highest recorded import interval. The adjacent table matches readings by timestamp. Sydney time and the UTC offset identify repeated hours during daylight saving changes. **N/A** means a reading is absent. A row with no readings for any source is omitted. Zero is a reported value. Seven-day totals can cover fewer readings if the provider returns a partial week.

Open the weekdays tile to inspect `heatmap_data` by weekday and hour. Both the four-hour peak and heatmap combine solar and grid readings. Use the import column to answer how much you bought from the grid.

## Read the figures

- **Tariffs** follow the time zone configured in Home Assistant. Current electricity price and feed-in tariff are in AUD/kWh. The free window indicator follows the plan schedule. It cannot turn equipment on or off.
- **Meter totals** normally arrive a day later. Latest daily totals use OVO's most recent daily data. Integration Health shows the last meter day and which sources could not refresh. A successful fetch does not mean today's consumption is available.
- **Billing** uses the configured or detected billing day. OVO monthly totals can cover a different period. The forecast includes supply charges and can be unknown when a charge is missing. Compare the completed bill against the same date range.
- **Week comparisons** require 14 daily readings. Net usage cost is grid charges less export credits, before supply charges. The two credit rows show different OVO fields. Do not add them together to calculate a bill.
- **Rates** include all reported import bands in the total. The EV row shows usage charged at the EV rate, including household loads during those hours. For a separate what-if comparison, see the [optional local calculator card](../dashboards/cost-comparison/README.md).

## If a card looks wrong

- **Entity not found** usually means an ID differs or the entity is disabled. Look up the ID in **Developer tools > States** and check every reference in your copy.
- **Unknown or unavailable** can mean missing data, a partial refresh or an unsupported plan feature. Check Integration Health and MyOVO before treating a value as zero.
- **Empty chart** can mean Recorder has no history for the price sensors. The hourly profile reads the `hourly_values` attributes directly and does not require Recorder. If those attributes are empty, check the hourly refresh status.
- **Old custom card errors** can persist in previously copied YAML. Create a new dashboard from the current template and compare it with your existing one before migrating any custom changes.
