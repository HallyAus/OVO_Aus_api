# Track your own OVO referrals

Use [the dashboard](referrals.yaml) to check lifetime earnings, the number of
records and their statuses. It uses built-in Home Assistant cards and requires
a version of OVO Energy Australia with **Referral Records**. All data comes
from the signed-in account. No additional polling or tracking service is needed.

## Set up the dashboard

1. In **Settings > Devices & services > Entities**, find **Referral Earnings**
   and **Referral Records** for the same OVO account. Replace both example
   entity IDs in the files with your actual IDs, especially if you grouped
   devices or renamed entities.
2. To add monthly changes and optional alerts, follow the package steps below.
   Otherwise remove the marked conditional card from [referrals.yaml](referrals.yaml).
3. Create a new empty dashboard in **Settings > Dashboards**. Enable admin-only
   access if you want to limit visibility. In that dashboard, choose **Edit
   dashboard > Raw configuration editor**, paste the dashboard YAML and save.
   Avoid replacing an existing dashboard.
4. Check the totals against MyOVO. The dashboard omits the code, but the
   existing earnings entity still contains the account's referral code in its
   attributes. Restrict access to your instance and its backups. Dashboard
   visibility alone does not secure underlying entities.

## Add monthly changes and opt-in alerts

If your installation loads [Home Assistant packages](https://www.home-assistant.io/docs/configuration/packages/)
with **packages: !include_dir_named packages** under **homeassistant**, save
[referrals_package.yaml](referrals_package.yaml) as **packages/ovo_referrals.yaml**
in the configuration directory. Otherwise follow the package documentation
for your existing configuration. Check the configuration before restarting
Home Assistant at a convenient time. Confirm both new monthly sensors match
the dashboard IDs. For multiple accounts give each package, helper, unique
ID, notification ID and automation a distinct name and update its references.

The two [utility meters](https://www.home-assistant.io/integrations/utility_meter/)
track changes in the cumulative totals. They retain values across restarts and
allow negative adjustments. The first month starts with the first valid
observation. A meter may show unknown until a subsequent update. Changes
during an outage are counted when observed, even across a month boundary.
The figures are net changes. A removal and an addition can cancel each other
out. OVO does not provide individual signup dates in the response used here.

**Local alerts for increases** starts off. Turning it on enables a
[Home Assistant notification](https://www.home-assistant.io/integrations/persistent_notification/)
when a verified record count increases from a known count. The latest
notification replaces the previous one. It can be seen by other Home Assistant
users. No email, mobile push or messaging service is used. First readings,
unknown states, decreases and status-only changes do not trigger it.
An increase may be missed if the previous state was unavailable.

## Read the results

- **Referral Records** counts every returned record. Status labels are
  normalised to uppercase and grouped. Unrecognised labels go into OTHER.
  A record does not establish that someone switched or received a credit.
- **Lifetime earnings** shows OVO's reported total in AUD. Changes reflect
  the provider's reporting schedule. They cannot identify which website,
  link or visit generated a referral.
- **Fresh** means the latest referral fetch was valid. **Stale** preserves
  the last verified response in memory when the referral fetch fails.
  **Unknown** means this integration session has no verified snapshot.
  A full account outage can still make entities unavailable. The timestamp
  shows when Home Assistant obtained the data, not when OVO last credited it.
