# jam: the last conflicts of a route, by judgement

A `route` that ends unclean leaves `OUT.best.sol` and `OUT.best.txt`. Hundreds of nets are laid; a few spots need somebody to
decide who goes round whom.

1. `fluxplace jam show OUT.best.sol` lists the conflicts: nets, layer, place, gap, needed gap; and nets still in pieces.
2. `fluxplace jam show OUT.best.sol --at X,Y --reach 3 --png spot.png` shows one spot: a panel per layer, and every net there with
   its width, pads and way. Look at the picture: who only passes through, who could go round, which layer is empty.
3. `fluxplace jam try OUT.best.sol --at X,Y --reach 3 --way "NET=F.Cu: 1,2 3,4; via 3,4; B.Cu: 3,4 5,6" --out next.sol`
   exchanges the pieces `show` listed for NET for the drawn ones (several `--way` at once: move the neighbour too). The engine
   lays all of it on its grid, checks width and clearance, and works on for `--seconds`. `next.sol` is written only when fewer
   things are wrong than before (exit 0); otherwise the answer says what is left (exit 1).
4. Repeat on `next.sol`, then `[flow.autoroute] resume = "next.sol"` and `route`: the board is written and checked there only.

A drawn way starts or ends where the pieces left outside the square end, or on a pad. Fixed copper (`@lock`) does not move.
