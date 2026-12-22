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

## Placement objectives (0.15)

Each [[floorplan.objective]] has kind, refs, optional nonnegative weight and
mm. Legal starts with the fewest distant support parts and pair twists compete
on total weighted penalty before the existing route predictor. The selector
logs each term and attaches placement_penalties to each result.

Use loop for a closed path or decoupling for an open path of refs or REF:pad.
Use separation for minimum courtyard spacing, access with at = [x,y] for a
connector target, repeat with a corresponding template list for relative
offsets and bend for clearance from flexboard bend rectangles. A bend overlap
also costs the square root of the overlapping area. These are preferences,
not thermal simulations or mechanical certification.

## Local repair (0.16)

The optional [repair_scope] table sets priority (ordered net names), editable
(net names allowed to change), max_added_vias and max_added_mm per repair.
KRT shortlists order declared priorities first, then nets appearing in more
gaps. Existing lock and pair exclusions still apply. The close loop checks
the scope alongside existing DRC, open, high-speed and power guards, including
after cleanup. The comparison counts native segment, arc, zone and via records,
so even a rewritten protected zone can cause a conservative refusal. This scope
applies to repair candidates, not initial whole-board routing.
