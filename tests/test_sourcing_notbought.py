"""Map-only sourcing must not grade parts nobody buys: a DNP part (spec `dnp` or footprint attr) and a part fitted by hand after
assembly (exclude_from_pos_files / exclude_from_bom) are never LEAD/NONE/RISK lines. DNP: INFO, no lookup. Hand-fitted: the owner buys it, so it is looked up; INFO with the stock, WARN when
short. Synthetic fixtures, cache hits only."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fluxplace import sourcing as S                        # noqa: E402
from tests.test_sourcing_qty import _CacheCase, _dk       # noqa: E402

BOARD = """(kicad_pcb
 (footprint "L:OSC" (attr smd dnp) (property "Reference" "Y9") (property "Value" "osc"))
 (footprint "L:CARD" (attr exclude_from_pos_files) (property "Reference" "MOD9") (property "Value" "card"))
 (footprint "L:R" (attr smd) (property "Reference" "R1") (property "Value" "10k"))
)
"""


class TestNotBought(_CacheCase):
    def setUp(self):
        super().setUp()
        self.board = os.path.join(self.dir, "b.kicad_pcb")
        open(self.board, "w").write(BOARD)
        self.write_cache({"OSC-SYN": (_dk(0), _dk(0)), "CARD-SYN": (_dk(0, status="Obsolete"), None), "R-SYN": (_dk(500), None)})
        self.by = {"OSC-SYN": ["Y9"], "CARD-SYN": ["MOD9"], "R-SYN": ["R1", "R2"]}

    def test_facts_from_board_and_spec(self):
        self.assertEqual(S.not_bought(board=self.board), {"Y9": S.NOT_BOUGHT_DNP, "MOD9": S.NOT_BOUGHT_HAND})
        spec = os.path.join(self.dir, "spec.json")
        json.dump({"components": [{"ref": "R2", "dnp": True}, {"ref": "R1"}]}, open(spec, "w"))
        self.assertEqual(S.not_bought(spec), {"R2": S.NOT_BOUGHT_DNP})

    def test_dnp_and_hand_fitted_lines_are_info_not_blockers(self):
        lines = []
        rep, counts = S.check(self.by, cache_dir=self.dir, log=lines.append,
                              skip=dict(S.not_bought(board=self.board), R2=S.NOT_BOUGHT_DNP))
        self.assertEqual((rep["OSC-SYN"]["verdict"], rep["OSC-SYN"]["why"]), ("INFO", S.NOT_BOUGHT_DNP))
        self.assertEqual((rep["CARD-SYN"]["verdict"], rep["CARD-SYN"]["why"]), ("WARN", S.HAND_AT_RISK))
        self.assertEqual((rep["R-SYN"]["refs"], rep["R-SYN"]["per_board"], rep["R-SYN"]["verdict"]), (["R1"], 1, "OK"))
        self.assertEqual(S.summary(rep, counts, 10, log=lines.append), [])
        self.assertTrue(any("WARN" in ln and "DK 0" in ln and S.HAND_AT_RISK in ln and "MOD9" in ln for ln in lines))

    def test_hand_fitted_in_stock_is_info_with_the_numbers(self):
        self.write_cache({"CARD-SYN": (_dk(300), _dk(40))})
        lines = []
        rep, counts = S.check({"CARD-SYN": ["MOD9"]}, cache_dir=self.dir, both=True, log=lines.append,
                              skip=S.not_bought(board=self.board))
        self.assertEqual((rep["CARD-SYN"]["verdict"], rep["CARD-SYN"]["why"], rep["CARD-SYN"]["stock"]),
                         ("INFO", S.NOT_BOUGHT_HAND, 340))
        self.assertEqual(S.summary(rep, counts, 10, log=lines.append, show_ok=True), [])
        self.assertTrue(any("INFO" in ln and "DK 300" in ln and "MO 40" in ln and S.NOT_BOUGHT_HAND in ln for ln in lines))

    def test_without_the_facts_the_same_lines_are_graded(self):
        rep, _ = S.check(self.by, cache_dir=self.dir, log=lambda *_: None)
        self.assertEqual((rep["OSC-SYN"]["verdict"], rep["CARD-SYN"]["verdict"]), ("LEAD", "RISK"))

    def test_quantity_mode_leaves_them_out_of_the_totals(self):
        rep, _ = S.check(self.by, cache_dir=self.dir, qty=10, log=lambda *_: None, skip=S.not_bought(board=self.board))
        tot = S.quantity_table(rep, 10, log=lambda *_: None)
        self.assertEqual(tot["best"]["lines"] + tot["best"]["unpriced"], 1)

    def test_preflight_reads_the_board(self):
        mp = os.path.join(self.dir, "mpn_map.json")
        json.dump({"Y9": "OSC-SYN", "MOD9": "CARD-SYN", "R1": "R-SYN"}, open(mp, "w"))
        self.assertEqual(S.preflight(self.board, mpn_map=mp, log=lambda *_: None), [])
