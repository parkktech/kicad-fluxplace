# deliver

Run [fab](fab.md) first. For example, use
`fluxplace deliver --board design.kicad_pcb --constraints design.toml --fab-dir build --out package --name prototype --bom board.csv --sourcing-json supply.json`.
Use the same constraints and quantity as the build. The delivery quantity overrides
the configured board count. Inspect ORDER.txt and the JLCPCB viewer checklist.
The package stays on disk. No upload, account login, cart or purchase is required.

Delivery rechecks the board, manifest, shipped BOM and placement file. Supply a
previous BOM with --prev-bom to carry over part numbers from LCSC notes or
JLCPCB Supplier PN entries. These are verified again along with fixed picks.
A failed lookup leaves the line unresolved. For explicit consignments provide
a current [sourcing report](sourcing.md) with distributor stock and price breaks.
Without a report, a fresh matching distributor cache entry is required.
A refusal is recorded in the fab folder. Never submit an earlier package after a refusal.

Consigned parts require a DigiKey or Mouser record less than 24 hours old with a
matching catalog MPN, usable lifecycle, quantity pricing and enough stock for
the minimum purchase. Old reports without lookup times or exact catalog numbers
cannot establish readiness. Refresh them with the existing sourcing command.
ORDER.txt shows the chosen source and its lookup time.
