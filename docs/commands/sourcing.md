# sourcing

Run `fluxplace sourcing --mpn-map mpn_map.json --constraints design.toml --qty 10 --china --json supply.json`.
The JSON lines include the JLCPCB checks and quantity pricing. A selected JLCPCB
profile, China sourcing, LCSC buying or explicit picks also enable the check in
[fab](fab.md) and [deliver](deliver.md). No part is substituted automatically.

```toml
[bom]
quantity_target = 10

[sourcing]
china = true
cn_spare_percent = 20
cn_loss = 5
consign = ["^J1$"]

[sourcing.lcsc]
"EXAMPLE-MPN" = "C12345"
```

Replace the examples with approved choices. The default spare percentage is 20
and the default fixed loss is five per line. Round up the percentage-adjusted
placed count times board count, then add fixed loss. Raise to the optional
sourcing.cn_need floor and minimum buy. --qty overrides quantity_target. With
neither specified, the estimate uses one board. DNP and hand-fitted parts are
excluded. Use sourcing.cn_extended_fee for the applicable USD fee per distinct
extended code. An absent fee is explicitly excluded. The estimate covers assembly
parts, excluding board fabrication, hand fitting, freight and taxes.

The code lookup must return exactly the selected code. The listed model must
match the MPN or the explicit alternate spelling in sourcing.cn_alias. A missing
tier, unknown class, wrong model, short stock or failed lookup blocks readiness.
Use the recorded UTC timestamp to assess freshness. The public parts endpoint
is undocumented. The cache lasts 24 hours, and delivery refreshes the checks.
Only part identifiers go to that endpoint. To resolve a shortage, wait, approve
a different component or buy at DigiKey or Mouser and explicitly consign it.
