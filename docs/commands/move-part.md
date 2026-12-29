# `fluxplace move-part BOARD --part REF=X,Y[,ANGLE[,F|B]] --out OUT`

Moves single parts by hand. The side stays unless `F` or `B` follows the angle; the angle is the one KiCad shows on that side. Repeat `--part` for parts that trade places: they are judged together.

Refused, with nothing written, when something is wrong that was not before: outline, courtyards, holes and keep-outs, a distance rule of the
constraints, or a pad on copper of another net. Locked parts do not move.

Tracks do not follow the part. Take them off first with `unlay`, or lay the ends anew after the move. On a large board work on a piece
([cut-out](cut-out.md)); `put-back` carries the move over.
