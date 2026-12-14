# Compare your electricity plan with OVO

Use the [browser calculator](https://ovoreferralcode.com/electricity-calculator) with a bill or add this separate local card in Home Assistant. Neither requires an OVO account. This card only reads sensors you select and uses local files. It cannot change a charging schedule.

1. Copy the three JS, MJS and CSS assets here to an existing `/config/www/ovo-compare/` directory, creating the subdirectory as needed. Never put personal readings, credentials or a custom config file in www.
2. Add `/local/ovo-compare/ovo-comparison.js` as a JavaScript module under Dashboard resources. If your server cannot serve MJS as JavaScript, rename that file to .js and adjust the import at the top of ovo-comparison.js.
3. On a separate dashboard, add a manual card. Start with just `type: custom:ovo-comparison`. Use the selectors for energy sensors measured in Wh or kWh. Select totals for **one common period**, never lifetime totals or instantaneous power.
4. Edit rates, days and optional load shifts. Replace every fictional example before comparing. Use the full width of a panel view if available. Changes made on screen last until the page reloads. To keep selections, set defaults in your private card configuration.

```yaml
type: custom:ovo-comparison
sensors:
  imports: sensor.example_monthly_import
  exports: sensor.example_monthly_export
  free: sensor.example_monthly_free_import
  ev: sensor.example_monthly_overnight_ev_import
inputs:
  days: 30
  currentSupply: 110
  currentRate: 30
  currentFit: 5
  supply: 125
  rate: 36
  evRate: 8
  fit: 3
  move: 0
  battery: 0
  efficiency: 90
  credit: 0
```

All tariffs use cents per kWh except daily supply in cents per day. Use the current effective average import rate across all imports. For OVO, use the weighted average on paid imports outside overnight EV usage. Each kWh can appear in only one tariff window. Set free, move and battery to zero if the quote has no free window. When there is no EV window set ev to zero and include EV use in ordinary usage.

The model charges extra battery input during free hours and offsets only the delivered energy against remaining paid imports. It holds exports constant and excludes wear, seasonal changes, demand charges, controlled loads and tiered billing. The first year estimate assumes continuing eligibility and caps bill credit at annual charges. Monthly caps can reduce it further. This is an estimate, not a quote.

If a selected sensor becomes unavailable, the estimate clears until it returns. Use the local controls to select a replacement. To remove the card, remove its dashboard entry and resource before removing these three files.
