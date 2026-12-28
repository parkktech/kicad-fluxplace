"""layerstacks: published layer orders and stack-up rules, with where each comes from.  Data only; layerplan.py uses it.

Every structure and every rule names its sources (key of SOURCES, what the source says), what it costs, and where another good source says
otherwise the opposite statement (`against`) with the condition that chooses (`choose`).  `basis`:
  PUBLISHED  the order stands in the first source cited, or its mirror image does
  VARIANT    the places of the planes are published, which of them carries ground is our own estimate
  OWN        our own estimate, no source found
Statements in quotation marks are the source's words, the others a short account of a table or figure.  Read on 2026-12-25."""

PUBLISHED, VARIANT, OWN = "published", "published places, ground instead of a supply is our own estimate", "our own estimate"

SOURCES = {
    "altium-basics": ("Altium, PCB Stackup Basics", "https://resources.altium.com/p/pcb-stackup-basics"),
    "altium-emc": ("Altium, How to Choose the Stackup for EMC Design (D. Fresu, 2024)", "https://resources.altium.com/p/how-to-choose-stackup-for-emc-design"),
    "altium-power4": ("Altium, The Right Way to Use Power Planes in a 4-Layer PCB Stackup (Z. Peterson, 2024)",
                      "https://resources.altium.com/p/right-way-use-power-planes-4-layer-pcb-stackup"),
    "altium-two": ("Altium, Understanding 2-Layer PCB Ground Planes (Z. Peterson)", "https://resources.altium.com/p/understanding-ground-planes-your-two-layer-pcb"),
    "altium-fast": ("Altium, Board Layer Stackup Considerations for High Speed Board Design (Z. Peterson, 2022)",
                    "https://resources.altium.com/p/board-layer-stackup-considerations-for-high-speed-board-design"),
    "altium-podcast": ("Altium, PCB Stack-up Design Best Practices with Rick Hartley (interview, 2018; read in part)",
                       "https://resources.altium.com/p/pc-board-stack-up-best-practices-with-rick-hartley"),
    "amd": ("AMD UG1099, Layer Count Estimation and Optimization (2025)",
            "https://docs.amd.com/r/en-US/ug1099-bga-device-design-rules/Layer-Count-Estimation-and-Optimization"),
    "icd": ("ICD AN2011_2, Multilayer PCB Stackup Planning (B. Olney)", "https://cdn.hackaday.io/files/251001073878400/Stackup_Planning_AN2011_2.pdf"),
    "icd-4": ("ICD AN2015_9, Stackup Planning Part 4 (B. Olney)", "https://www.icd.com.au/articles/Stackup_Planning_Pt4_PCBD-Oct2015.pdf"),
    "jlc-6": ("JLCPCB, 6-Layer PCB Stackup and Buildup Guidelines", "https://jlcpcb.com/blog/six-layer-pcb-stackup-and-buildup-guidelines"),
    "jlc-count": ("JLCPCB, 4 Layer vs 6 Layer vs 8 Layer PCB", "https://jlcpcb.com/blog/multilayer-pcb-stackup"),
    "jlc-emc": ("JLCPCB, PCB Stackup Design for EMC (2026)", "https://jlcpcb.com/blog/pcb-stackup-design-for-emc"),
    "microchip-emc": ("Microchip AVR040, EMC Design Considerations, 4.7.5",
                      "https://onlinedocs.microchip.com/oxy/GUID-52972CAB-8C1D-44E1-99A1-4899C2769960-en-US-2/GUID-FCA6F4C8-473A-497F-A0AE-42F4DEE9B54F.html"),
    "microchip-fanout": ("Microchip AN5672, FPGA Package Fanout, section 5",
                         "https://onlinedocs.microchip.com/oxy/GUID-7FDF1450-875E-44EE-B2F5-78157F0C7F0D-en-US-1/GUID-E9515BAB-5F5A-42C5-8741-D1045AC6FBD5.html"),
    "nextpcb": ("NextPCB, PCB Layer Stackup", "https://www.nextpcb.com/blog/pcb-stackup"),
    "pcbway": ("PCBWay, PCB stack-up", "https://www.pcbway.com/pcb_prototype/What_is_layer_stack_up.html"),
    "pcbway-emi": ("PCBWay in Elektor, Controlling EMI Radiation with PCB Layered Stack-up (sponsored, 2020; second page read)",
                   "https://www.elektormagazine.com/news/controlling-emi-radiation-with-pcb-layered-stack-up/22887?view=print"),
    "sierra": ("Sierra Circuits, Balanced Copper Distribution (2022), which quotes IPC-6012", "https://www.protoexpress.com/blog/balanced-copper-distribution-and-copper-weight-in-pcbs/"),
    "ti-table": ("Texas Instruments SPRAAR7J, High-Speed Interface Layout Guidelines, 3.12 (2023)",
                 "https://ti.com/document-viewer/lit/html/SPRAAR7J/GUID-2F542943-9F4A-4BB9-B015-CEE6A2B2D111"),
    "ti-fast": ("Texas Instruments SLLA414A, High-Speed Layout Guidelines, 4.12", "https://www.ti.com/lit/an/slla414/slla414.pdf"),
    "ti-pdn": ("Texas Instruments SPRAC76H, Power Distribution Networks, section 2",
               "https://www.ti.com/document-viewer/lit/html/SPRAC76G/GUID-E1E002C7-2C10-4511-AB07-2EC7AB4669DA"),
    "ti-usb": ("Texas Instruments SLLSFC6E, 8.3.1 Layout Guidelines", "https://ti.com/document-viewer/lit/html/SLLSFC6D/GUID-82CC5B90-113A-4146-8E52-3EEE13198E4A"),
    "zuken": ("Zuken, PCB Stack-up Design Rules (A. Bahl)", "https://www.zuken.com/us/blog/pcb-stack-up-design-rules/"),
}


def _row(stack, when, gives_up, cites, costs, basis=PUBLISHED, against=(), choose=""):
    return {"stack": stack, "when": when, "gives_up": list(gives_up), "cites": list(cites), "costs": costs, "basis": basis,
            "against": list(against), "choose": choose}


# one letter per copper layer from the front to the back: S signals, G ground, P supply areas.  Per count: the lightest first, the
# first one with enough P layers is taken.
STRUCTURES = {
    2: [_row("SS", "no controlled pair or RF net; ground is a pour on both sides, supplies are tracks or local pours", ["signal without ground"],
             [("altium-two", '"always have a ground plane or grounded pour"; a pour on both sides, tied by vias, is a compromise')],
             "the pour is cut by every track, so return paths are longer and there is no even impedance",
             against=[("microchip-emc", '"one of the layers should be used as a dedicated ground plane and only that"'),
                      ("ti-usb", '"Two layers are sufficient to accomplish a low EMI PCB design", with solid ground under the fast tracks')],
             choose="a whole ground side when all tracks fit on the other: write `[preroute] plane_layers = [\"B.Cu\"]`")],
    4: [_row("SGGS", "no supply needs an area: supplies are tracks on the signal layers", [],
             [("altium-basics", "Sig/GND/GND/Sig with routed supplies"), ("altium-power4", '"the best stackup from a signal integrity and EMI perspective"'),
              ("altium-emc", "each signal layer has a reference plane; a layer given to supply is left out as not recommended for EMC")],
             "supplies take room on the signal layers"),
        _row("SGPS", "supplies need areas; controlled pairs only on the front, the back refers to the supply layer", ["signal without ground"],
             [("icd", "figure 2, signal layers under 10 mil from their planes, a thick core between ground and supply"), ("jlc-count", "listed as the usual four-layer order")],
             "tracks on the back return through the supply layer and capacitors; the two planes lie too far apart to decouple each other",
             against=[("ti-fast", "table 4-2 rates it: decoupling good, EMC bad, signal integrity bad"),
                      ("altium-podcast", "planes about 1 mm apart give a supply of high inductance")],
             choose="only when a supply needs an area; else ground on both inner layers")],
    6: [_row("SGSSGS", "no supply needs an area; most signal layers", [],
             [("jlc-6", "its standard order, signal layers close to ground"), ("altium-emc", "option 1: signals on 1, 3, 4, 6, references on 2 and 5")],
             "layers 3 and 4 lie side by side: route them at right angles; supplies take room on the signal layers",
             against=[("icd", "figure 3 makes layer 5 a supply plane; so does the first order of JLCPCB's count guide")],
             choose="ground on both planes while no supply needs an area"),
        _row("SGSPGS", "supplies need areas", ["planes not mirrored"],
             [("altium-basics", "Sig/GND/Sig/PWR/GND/Sig"), ("jlc-6", "its optimised order"),
              ("ti-fast", "table 4-1, model 3 (the mirror image): decoupling, EMC and signal integrity good")],
             "one signal layer less; the copper is not mirrored, so fill layer 3 with ground",
             against=[("pcbway-emi", '"imbalanced stacking" that "usually causes trouble for processing"')],
             choose="when supplies need an area and three signal layers are wanted"),
        _row("SGPPGS", "supplies need two layers of areas and the signals fit on the two outer layers", [],
             [("altium-emc", "option 2: signals on 1 and 6, references on 2 and 5, supplies on 3 and 4")], "only two signal layers")],
    8: [_row("SGSGGSGS", "no supply needs an area", [],
             [("icd", "figure 4: planes on 2, 4, 5 and 7, there two of them supplies"), ("icd-4", '"Use multiple ground planes, where possible, rather than power planes"')],
             "four signal layers of eight", basis=VARIANT),
        _row("SGSPGSGS", "supplies need one layer of areas", [],
             [("altium-basics", "Sig/GND/Sig/PWR/GND/Sig/GND/Sig"), ("jlc-emc", "the mirror image, given as an example")], "four signal layers of eight",
             against=[("ti-fast", "table 4-3: Sig/GND/Sig/Sig/plane/Sig/GND/Sig, five signal layers, planes not mirrored")],
             choose="mirrored planes and no two signal layers side by side; the fifth signal layer is worth it only when tracks lack room"),
        _row("SGPSSPGS", "supplies need two layers of areas", ["signal without ground"],
             [("ti-pdn", "figure 2-2: Sig/GND/PWR/Sig/Sig/PWR/GND/Sig, made for the supplies")],
             "the two inner signal layers refer to supply areas: no controlled pair there, no track across a gap between areas",
             against=[("nextpcb", "Sig/PWR/GND/Sig/Sig/GND/PWR/Sig: fast signals inside between ground, slow ones outside; figure 2-3 of the TI note has it too")],
             choose="ground under the parts' own side, where pairs reach their pins without a via; the whole-board engine lays areas on inner planes only")],
    10: [_row("SGSSGGSSGS", "no supply needs an area; six signal layers", [],
              [("icd", '"when six routing layers and four planes are required"; planes on 2, 5, 6 and 9, there some of them supplies'),
               ("icd-4", '"Use multiple ground planes, where possible, rather than power planes"')],
              "two pairs of signal layers side by side: route them at right angles", basis=VARIANT),
         _row("SGSSGPSSGS", "supplies need one layer of areas; six signal layers", ["signal without ground"],
              [("icd-4", "figure 1: layer 5 ground, layer 6 supply, 4.32 mil apart; layer 7 refers to the supply"), ("pcbway-emi", "the mirror image, the order it recommends")],
              "layer 7 refers to the supply layer: no controlled pair there"),
         _row("SGSGPPGSGS", "supplies need two layers of areas", [],
              [("microchip-fanout", "table 5-1: every signal layer beside ground, each supply layer beside ground, two supplies in the centre")], "four signal layers of ten",
              against=[("altium-fast", '"do not stack the power planes on adjacent layers; separate them with a GND plane"')],
              choose="mirrored, and every signal layer keeps its ground; the thick dielectric belongs between the two supply layers")],
}


def _rule(text, cites, costs, against=(), choose="", basis=PUBLISHED):
    return {"text": text, "cites": list(cites), "costs": costs, "against": list(against), "choose": choose, "basis": basis}


# the first four keys are what layerplan.violations() returns
RULES = {
    "signal without ground": _rule(
        "every signal layer lies next to a ground layer",
        [("altium-basics", '"a minimum of one ground reference layer closely adjacent to any signal or power layer"'),
         ("pcbway", '"All signal layers should be adjacent to the ground plane as much as possible"')],
        "planes take layers from the tracks",
        [("icd", '"A power plane (as well as a ground) can be used for the return path"'), ("jlc-emc", '"A signal layer does not always need a dedicated ground plane immediately next to it"')],
        "a supply layer as reference is taken for slow signals only"),
    "supply without ground": _rule(
        "a supply layer lies next to ground",
        [("ti-pdn", "power and ground plane pairs \"should be closely coupled together\""),
         ("microchip-fanout", '"It is good to have power and ground layers side-by-side"')], "a ground layer for each supply layer or pair of them"),
    "planes not mirrored": _rule(
        "planes lie in mirrored places",
        [("jlc-6", '"To avoid warping ... it\'s important to maintain symmetry in the layer stackup"'), ("zuken", '"Build a symmetric stack-up of the top and bottom layers inward"'),
         ("sierra", "bow and twist by IPC-6012 at most 0.75 % with surface-mount parts, 1.5 % without (quoted there, the standard itself not read)")],
        "planes come in pairs",
        [("altium-basics", "its six-layer order is not mirrored and it does not speak of symmetry")], "an order that is not mirrored needs ground copper in the free space of the opposite signal layer"),
    "three signal layers together": _rule(
        "at most two signal layers lie between two planes",
        [("icd", '"not recommended to have more then two adjacent signal layers between the planes"'),
         ("ti-table", 'tables of 6, 8 and 10 layers with two side by side: "Route directly adjacent signal layers at a 90° offset to each other"')],
        "a plane for every two inner signal layers",
        [("zuken", '"Avoid placing two signal layers adjacent to each other"')], "two are allowed when tracks need the room, routed at right angles"),
    "controlled": _rule(
        "controlled pairs and RF nets run beside ground, first on layers that touch no supply layer",
        [("ti-fast", '"routed over a solid GND reference plane and not across a plane split"'), ("microchip-fanout", '"all critical high-speed signals ... have a solid ground reference"')],
        "fewer layers for the pairs",
        [("altium-fast", '"Put fast signals on internal layers between two GND planes"'),
         ("ti-fast", '"on the top or bottom layer of the PCB with an adjacent GND layer. TI does not recommend stripline routing"')],
        "outer or inner is left to `[pairs.X] layers`: outer without a via, inner where radiation counts"),
    "no controlled pair on two layers": _rule(
        "two layers are not proposed for a board with controlled pairs or RF nets", [], "a small board with one short pair gets four layers proposed",
        [("ti-usb", '"Two layers are sufficient", with a solid ground plane just below the fast tracks')], "the two-layer structure here has pours, no solid ground", basis=OWN),
    "fewest layers": _rule(
        "start with the fewest layers that work, look at placement before adding any",
        [("icd-4", '"it is much easier to increase the number of layers than to reduce them - so start with the minimum"'),
         ("icd", '"If it won\'t route - just keep adding layers" is "not good practice"; poor placement is often the cause')],
        "a search may fail before the count is raised",
        [("ti-fast", '"TI recommends a PCB of at least six layers for PCBs with high speed signals"')], "the numbers of the board, then the person"),
}


def cite(item):
    """'title: statement' of one (source, statement)"""
    return f"{SOURCES[item[0]][0]}: {item[1]}"
