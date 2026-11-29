# Sourcing knowledge (board-agnostic; constraints-key driven)

- **Readily available** (`[sourcing] require_stock = true`): every turnkey line, and every hand-fitted line (the owner buys it), needs DigiKey or
  Mouser stock >= refs x `[bom] quantity_target`. A shortfall (LOW / LEAD / NONE) is FAIL `SOURCING_NOT_AVAILABLE`; deliver fails on any review FAIL.
  Fix it (drop-in swap, footprint change through the board flow); do not waive. A `[parts] waive = ["PART_NO_STOCK:REGEX -- reason"]` entry still
  applies but the line stays visible as WARN `SOURCING_WAIVED` "waived unavailable part: <reason>".
- **NRND** ("Not Recommended for New Designs") means still produced and sold; the maker steers new designs to a successor. It is WARN `PART_NRND`
  (grade by stock as normal). Check for EOL / last-time-buy / PCN: a PCN qualifying a new assembly site means continued production (Microchip MCP2517FD,
  D71hg). EOL / obsolete / last-time-buy stays RISK = FAIL.
- **Alternates**: `[parts.alternates] "MPN" = ["ALT1", ...]`. NRND becomes INFO when one alternate is in stock at the build quantity or listed in
  `[parts] pin_compatible = ["ALT1"]` (cite the datasheet / app note in a comment). The message names the alternate.
- **One part number per line**: deliver rule P4 fails when a footprint Value that reads like an MPN differs from the BOM MPN for that ref
  (centroid and JLCPCB Comment print the Value). Set the Value on the board; the mpn map wins in the BOM.
- **Cost visibility**: the quantity sourcing table prints BOM cost per board at the build quantity (cheapest quoted price per line), the 10 dearest
  lines and the lines with no quote (never guessed). `[bom] cost_target_usd` -> WARN `BOM_COST_OVER_TARGET` in review (INFO `BOM_COST` when within).
  DNP and hand-fitted lines are in no total. A stale cache without price breaks leaves a source unquoted: refresh before trusting the total.
- **DNP / hand-fitted** (af7db74): DNP is not bought (INFO, no lookup); hand-fitted is looked up (INFO with stock, WARN when short) and graded by review as
  an owner-supplied line.
- **CN_LOW by channel** (ce30f07): `[sourcing] buy = "mpn"|"lcsc"` (default from the first `[fab] profile`); a turnkey-by-MPN fab grades CN_LOW on
  DigiKey/Mouser at refs x quantity_target and an LCSC-low line is INFO.
