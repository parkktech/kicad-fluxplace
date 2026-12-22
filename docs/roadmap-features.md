# Project review and manufacturing

## Component qualification (0.14)

Verified projects can add a qualification object to a spec component. Declare exact
pinout, polarity, footprint, package, max_mm by axis and limits by parameter.
For example a voltage limit with min 0, max 9, unit V and factor 0.8 requires
an upper rating of at least 11.25 V. Evidence rows and alternatives carry
manufacturer, source, lifecycle, matching fields, dimensions_mm and ratings with
min, max, unit and datasheet page. These checks use structured records reviewed
against the hashed datasheets. They cannot establish facts absent from the records.

Use component_options(ref) with selection_review to rank up to ten offers across
all populated instances of the MPN. Each offers entry supplies mpn, source, as_of
(ISO date), stock, usd as quantity/price pairs and assembly_usd per line.
The ranking is advisory. Use bom-opt for cross-value consolidation proposals.
