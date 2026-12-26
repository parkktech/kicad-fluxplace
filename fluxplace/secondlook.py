"""What works but is not ideal: graded, said, and never a reason to hold a board back.

A finding of review that is a matter of degree (a pair a little uneven, an impedance off, one layer change too many) gets a grade:
    borderline   past the target, inside what the interface takes
    outside      past what the interface takes: the board may still run, and the person has to know before they order
Both are WARN.  What is no matter of degree stays FAIL and stops the board: opens, shorts, what the fab cannot make, a wrong part,
copper too narrow for its current (it burns), a figure nobody could measure.

The section "Worth a second look" of review and of the delivery says for each group where it is, by how much, what to look for when
the board runs, and what an engineer could try.  `[review] strict_quality = true` keeps the old way: outside = FAIL.
"""
import re

OUTSIDE, BORDERLINE = "outside", "borderline"

# code -> what an engineer could try
TRY = {
    "PAIR_SKEW": "add a small meander to the shorter leg near its uneven end, or take one bend out of the longer one",
    "PAIR_SKEW_REGRADED": "add a small meander to the shorter leg near its uneven end",
    "PAIR_IMPEDANCE_OFF": "set width and gap from the fab's own stackup, or order with controlled impedance",
    "PAIR_STUB": "move the branch part onto the line, or shorten its branch",
    "PAIR_VIA_STUB": "change layers so that the signal runs through the whole via",
    "PAIR_VIA_MISMATCH": "give both legs the same number of vias, side by side",
    "PAIR_LAYER_MISMATCH": "run both legs on the same layers",
    "PAIR_ROUTED_UNCOUPLED": "bring the legs together on the long part of the way",
    "RETURN_VIA_FAR": "put a ground via beside the layer change",
}
# kind of interface (netclass.pair_kind) -> what one sees when it is too much
SEE = {
    "pcie": "the link trains at a lower speed or not at all, or the log fills with corrected errors (Linux: lspci -vv, dmesg AER)",
    "usb3": "the device falls back to USB 2 speed or drops off under load",
    "usb2": "the device is not found or drops off, more so when warm",
    "eth": "the link comes up at 100 Mbit/s in place of 1 Gbit/s, or the counters show CRC errors",
    "sgmii": "the link between the two boards does not come up, or the counters show CRC errors",
    "": "errors or drop-outs on this line, more so when hot or cold",
}
_SKEW = re.compile(r"skew ([\d.]+) ?(\w*) ?> ?([\d.]+)")


def _kind(msg):
    from . import netclass as NC
    net = msg.split("/", 1)[0].split(":", 1)[0].split()[-1:] or [""]
    if "SGMII" in net[0].upper():
        return "sgmii"
    k = str(NC.pair_kind(net[0]) or "")
    return k if k in SEE else ""


def grade(findings, cons=None):
    """The findings with `second` = borderline / outside on every matter of degree; a FAIL among them becomes a WARN."""
    if ((cons or {}).get("review") or {}).get("strict_quality"):
        return findings
    out = []
    for f in findings:
        if f["code"] in TRY and f["level"] in ("FAIL", "WARN"):
            f = dict(f, second=OUTSIDE if f["level"] == "FAIL" else BORDERLINE, level="WARN")
        out.append(f)
    return out


def section(findings, most=6):
    """The lines of "Worth a second look"; [] when nothing is."""
    groups = {}
    for f in findings:
        if f.get("second") and f.get("baseline") != "inherited":
            groups.setdefault((f["second"] != OUTSIDE, f["code"], _kind(f["msg"])), []).append(f)
    if not groups:
        return []
    bad = sum(len(v) for k, v in groups.items() if not k[0])
    out = ["WORTH A SECOND LOOK - the board can be built; these lines are not ideal"]
    if bad:
        out.insert(0, f"NOTICE: {bad} place(s) are outside what their interface is specified for. Read the section below before ordering.")
    for (fine, code, kind), fs in sorted(groups.items()):
        out.append(f"  {'borderline' if fine else 'OUTSIDE   '}  {code} x{len(fs)}")
        for f in fs[:most]:
            m = _SKEW.search(f["msg"])
            much = f"  ({float(m.group(1)) / float(m.group(3)):.1f} times the limit)" if m and float(m.group(3)) > 0 else ""
            out.append(f"      {f['msg'][:220]}{much}")
        if len(fs) > most:
            out.append(f"      and {len(fs) - most} more")
        out.append(f"      if you see: {SEE[kind]}")
        out.append(f"      try:        {TRY[code]}")
    return out
