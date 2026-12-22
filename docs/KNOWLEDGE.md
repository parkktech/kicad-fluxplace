# Design knowledge

Lessons from finished boards, each turned into a check. One section per lesson: the rule, why, the code that enforces it, the source.
Project decision ids (D-rows) are examples of where the lesson came from; the rule and the check are general. A new lesson gets a
section here and a check (or a row in docs/TODO.md saying which check is missing).

## 1. A port pin stands the DC the other equipment puts on it
**Rule.** Every pin of a connector that foreign equipment plugs into (`[ports] connectors`) tolerates `[ports] dc_min_v` DC without any
part on it conducting: TVS / ESD arrays by working voltage (VRWM) and minimum breakdown, zeners and clamps by Vz, IC inputs by absolute
maximum (at the divider voltage when a divider feeds them), capacitors by rating. Size the clamp to the port, not to the logic behind it.
**Why.** A 5.5 V VRWM array is right for a 5 V logic line and wrong on a radio port: one radio idles its PTT line at 6.38 V, the array
sat in breakdown continuously and overheated. Protection that conducts in normal operation is a load, then a failure.
**Check.** `PORT_DC_TOLERANCE` (`fluxplace/elec.py: check_port_dc`, in `review` and the parts stage). FAIL on a cited fact, WARN names the
missing fact, INFO lists every margin. Keys and facts: [commands/elec.md](commands/elec.md).
**Source.** Bench failure of a Littelfuse SP0504BAHTG on a 5-pin intercom radio port (project rows D71gw, D71an); fixed with 24 V arrays.

## 2. AC and audio lines take a bidirectional clamp
**Rule.** A net that swings below ground (audio pairs, transformer secondaries, AC-coupled lines, any port whose `low_v` is negative) is
clamped only by a bidirectional part. **Why.** A unidirectional TVS is a forward diode below ground: it clips every negative half-cycle
at about -0.6 V, distorts the signal and heats. **Check.** `PORT_DC_TOLERANCE` with the `bidirectional` fact: FAIL on an AC net (audio
by name, `[ports] ac_nets`, or `low_v < 0`), WARN while nobody has stated `low_v`. **Source.** Same failure as lesson 1.

## 3. Isolate a bus when the grounds can differ by more than the receiver's common-mode range, not by habit
**Rule.** Compare the worst ground offset to the far nodes (`[env] ground_offset_v`, steady and transient) with the transceiver's receiver
common-mode range. Over the range: isolate, or pick a wider-range transceiver. Well inside it on a shared supply and ground
(`[env] same_ground = true`): isolation buys nothing and costs an isolated supply, EMI parts and board area.
**Why.** ISO 11898-2 CAN receivers work over about +-12 V common mode (RS-485: -7 to +12 V). Isolation is for separate supplies, long
runs, motor drives, HV / 48 V systems and loss-of-ground faults (TI SLLA486A). A box on the same battery and chassis as its bus nodes sees
a few hundred mV steady and a few volts in transients (starter, winch).
**Check.** `ISOLATION_FIT` (`fluxplace/elec.py: check_isolation`): facts `cm_range_v`, `isolated`. FAIL not isolated and offset over the
range; INFO "isolation may be unnecessary" for an isolated part on a shared ground with the offset x `[elec] iso_margin` inside the range.
**Source.** TI SLLA486A; ISO 11898-2; project rows D71hh, D71hi (two isolated transceivers replaced by one dual transceiver on board
ground, with the install rule: same battery, same chassis ground point, twisted pair).

## 4. Duplicate copper is not parallel copper
**Rule.** Two tracks on the same layer over the same path are one conductor of the wider width, never two in parallel. **Why.** A stacked
duplicate adds no cross-section; counting it hid a rail run that was too narrow. **Check.** `POWER_WIDTH` grader and the flow solve merge
coincident duplicates (`fluxplace/power.py`, commit 3a880ca); trace-finish never widens by stacking a twin. **Source.** ledger 2026-11-29 (imp-pwrdup).

## 5. A datasheet internal pull settles a floating input
**Rule.** Before adding a pull resistor or warning about a floating / undriven pin, read the pin's internal pull and output stage from
the datasheet and record it (`pin_io` fact). **Why.** The review warned on nets the parts already define; the alternative is parts nobody
needs. **Check.** `lint.control_pins` reads `pin_io` (commit c4afa77). **Source.** ledger 2026-11-29 (imp-dsfacts).

## 6. A vision read of a text-less datasheet page is evidence
**Rule.** A drawing page with no text layer is read by vision; the read is stored as a record (page, values, reader) and cited like text.
**Why.** Land patterns and pin drawings are often images; "unreadable" is not "unverified" once somebody read it. **Check.** vision records
in `<datasheets>/vision/` (`fluxplace/partdocs.py`, commit c4afa77). **Source.** ledger 2026-11-29 (imp-dsfacts).

## 7. "OCR did not find it" is WARN, not FAIL
**Rule.** A number missing from an OCR read of an image page proves nothing; FAIL needs a page with a text layer that contradicts the value.
**Why.** OCR misses dimension text routinely; a FAIL on missing evidence sends people to waive real gates. **Check.**
`LANDPATTERN_PAGE_UNREADABLE` (WARN) vs `LANDPATTERN_NOT_ON_PAGE` (FAIL, text pages only), `fluxplace/review.py` (commit 6825c99).
**Source.** ledger 2026-11-28 (imp-ocrfail).

## 8. Plan blocks first, with overlaps allowed, then make it legal
**Rule.** On a dense board decide where each circuit block goes while parts may still overlap at a rising price; seat the parts
afterwards, large ones first. **Why.** With legal moves only, blocks cannot pass each other and the first order stays; crossings
on a 300-part board fell from 1179 to 576 and the step took 9 s instead of 28 s. **Check.** `[placement] use_blocks = true` with a
`[blocks]` table; `blocks --check` counts scattered blocks. **Source.** ledger 2026-12-20 (blockplan.py).
