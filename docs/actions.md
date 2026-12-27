# Actions

## `ovo_energy_au.refresh_data`

Fetches all sources immediately for every loaded OVO Energy Australia config
entry, including entries with polling disabled. The action has no fields.

Use this after linking a vehicle or when you need a new bill, balance or reading
as soon as OVO publishes it. The action bypasses all polling intervals. Each
successful fetch starts its normal interval again. With polling enabled, failed
reads are retried on the next five minute cycle.

```yaml
action: ovo_energy_au.refresh_data
```
