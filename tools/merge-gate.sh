#!/bin/bash
# Merge gate (owner rule 2026-11-25: no regression with any fix).
# usage: tools/merge-gate.sh WORKTREE [BASELINE]
#   Runs the full suite in WORKTREE with the pcbnew python and compares the failing tests with BASELINE
#   (default docs/TEST-BASELINE.txt: one "path::test" per line, the known failures of mainline).
#   exit 0: no test fails that is not in the baseline (fixed baseline failures are listed: remove them from the file).
#   exit 1: new failures (listed) -> do not merge.  exit 2: the suite did not run.
#   Speed (B9): tests/golden runs first (fail -> abort, exit 1); the rest runs under pytest-xdist
#   (GATE_WORKERS, default 8; --dist loadgroup keeps the xdist_group("serial") tests of tests/conftest.py on one worker).
#   GATE_REPLAY=1: after the suite, also run the slow tier tests/replay (real update-flow replays + W16 pairs canary, ~1 h,
#   serial, docs/REPLAY.md); its failures are judged against the baseline like the suite's. Without it tests/replay is not collected.
#   GATE_WORKERS=0 runs the old single-process suite (same fail set; used to prove equivalence).
#   Queue line: "merge-gate: queue: testing HEAD <sha>"; the gate fails (exit 2) if HEAD moved or tracked files changed
#   during the run, so the sha printed is the sha to merge.
set -u
# Gate queue (2026-11-26): 5-6 concurrent gates on 32 cores gave load 90-170, timeouts (rc 124, 149 failures) and
# timing flakes. At most GATE_SLOTS gates run at once; the rest wait for a slot (the wait is not part of the timeout).
# B9 queue rules: waiters take slots in ARRIVAL order (ticket number); GATE_PRIORITY=1 (mainline gate) goes before every
# non-priority waiter; only the head waiter may take a free slot. State in $LOCKDIR: slotN (flock), slotN.info (holder),
# wait.<ticket>.<pid>[.prio] (waiter). `merge-gate.sh --queue` prints holders and waiters in order.
SLOTS=${GATE_SLOTS:-2}; LOCKDIR=${GATE_LOCKDIR:-/tmp/fluxplace-merge-gate}; POLL=${GATE_POLL:-20}; mkdir -p "$LOCKDIR"
live() { kill -0 "$1" 2>/dev/null; }
waiters() {   # live waiters, head first: priority class, then ticket; stale files (dead pid) are removed
  local f p
  for f in "$LOCKDIR"/wait.*; do [ -e "$f" ] || continue; p=${f#"$LOCKDIR"/wait.}; p=${p#*.}; p=${p%.prio}
    if live "$p"; then case $f in *.prio) echo "0${f##*/}";; *) echo "1${f##*/}";; esac; else rm -f "$f"; fi; done | sort | sed 's/^.//'
}
# Result ledger (owner 2026-11-27: stale gate outputs were reported as current). Every finished gate appends one row
# to $GATE_RESULTS: time, sha, branch, verdict, new-failure count. `merge-gate.sh --status [REF]` prints the newest
# row for REF (default main) and says STALE when that row is not for REF's current sha. Read results this way, never
# from an old output file.
RESULTS=${GATE_RESULTS:-$HOME/.cache/fluxplace/gate-results.tsv}; mkdir -p "$(dirname "$RESULTS")"
if [ "${1:-}" = "--status" ]; then
  ref=${2:-main}; repo=$(cd "$(dirname "$0")/.." && pwd); cur=$(git -C "$repo" rev-parse --short=7 "$ref") || { echo "merge-gate: cannot resolve $ref"; exit 2; }
  row=$(awk -F'\t' -v s="$cur" 'index($2,s)==1' "$RESULTS" 2>/dev/null | tail -1)
  if [ -n "$row" ]; then echo "CURRENT $ref=$cur: $row"; exit 0; fi
  echo "NO GATE RESULT for $ref=$cur (current sha). Newest rows are for other shas (STALE, do not report as current):"
  tail -3 "$RESULTS" 2>/dev/null | sed 's/^/  STALE /'; exit 1
fi
if [ "${1:-}" = "--queue" ]; then
  for i in $(seq 1 "$SLOTS"); do
    exec {qfd}>>"$LOCKDIR/slot$i"
    if flock -n "$qfd"; then echo "slot$i: free"; else echo "slot$i: $(cat "$LOCKDIR/slot$i.info" 2>/dev/null || echo held)"; fi
    exec {qfd}>&-
  done
  n=0; for w in $(waiters); do n=$((n+1)); echo "wait $n: $(cat "$LOCKDIR/$w" 2>/dev/null)"; done; [ $n -eq 0 ] && echo "no waiters"
  exit 0
fi
WT=${1:?worktree}; HERE=$(cd "$(dirname "$0")/.." && pwd); BASE=${2:-$HERE/docs/TEST-BASELINE.txt}
PY=${PY:-/usr/bin/python3}
"$PY" "$HERE/tools/ledger-lint.py" "$WT" || true          # B2: information only, never fails the gate (yet)
out=$(mktemp); child=; wfile=; got=
cleanup() { local rc=$? v; case $rc in 0) v=PASS;; 1) v=FAIL;; 143) v=KILLED;; *) v=NO-RUN;; esac
  printf '%s\t%s\t%s\t%s\t%s\n' "$(date '+%F %T')" "$(echo ${head0:-none} | cut -c1-12)" "${branch:-?}" "$v" "${nnew:-0}" >> "$RESULTS"
  echo "merge-gate: RESULT $v for sha $(echo ${head0:-none} | cut -c1-12) (${branch:-?}) at $(date '+%F %T')"
  [ -n "${GATE_KEEP:-}" ] && cp "$out" "$GATE_KEEP"; rm -f "$out" "$wfile"; [ -n "$got" ] && rm -f "$LOCKDIR/slot$got.info"; }
trap cleanup EXIT
# TERM/INT/HUP: kill the suite's process group (a killed gate used to leave timeout+pytest orphaned under init, still
# holding the slot flock), then exit; the EXIT trap removes the queue files.
trap '[ -n "$child" ] && { kill -TERM -- -"$child" 2>/dev/null; sleep 2; kill -KILL -- -"$child" 2>/dev/null; }; echo "merge-gate: killed" >&2; exit 143' TERM INT HUP
branch=$(git -C "$WT" rev-parse --abbrev-ref HEAD 2>/dev/null); [ "$branch" = HEAD ] && branch=$(basename "$WT")
{ exec 8>>"$LOCKDIR/ticket.lock"; flock 8; t=$(cat "$LOCKDIR/ticket" 2>/dev/null || echo 0); t=$((t+1)); echo $t > "$LOCKDIR/ticket"
  prio=; [ "${GATE_PRIORITY:-0}" = 1 ] && prio=.prio
  wfile="$LOCKDIR/wait.$(printf %08d $t).$$$prio"; echo "$branch $(git -C "$WT" rev-parse --short HEAD) pid $$ queued $(date +%H:%M:%S)${prio:+ PRIORITY}" > "$wfile"; exec 8>&-; }
echo "merge-gate: waiting for a slot ($SLOTS max, ticket $t${prio:+, priority})" >&2
while [ -z "$got" ]; do
  if [ "$(waiters | head -1)" = "${wfile##*/}" ]; then
    for i in $(seq 1 "$SLOTS"); do exec {fd}>>"$LOCKDIR/slot$i"; if flock -n "$fd" && [ "$(waiters | head -1)" = "${wfile##*/}" ]; then got=$i; break; fi; exec {fd}>&-; done
  fi
  [ -z "$got" ] && sleep "$POLL"
done
rm -f "$wfile"; wfile=
echo "$branch $(git -C "$WT" rev-parse --short HEAD) pid $$ started $(date +%H:%M:%S) load $(cut -d' ' -f1 /proc/loadavg)" > "$LOCKDIR/slot$got.info"
echo "merge-gate: slot $got ($(cut -d' ' -f1 /proc/loadavg) load)" >&2
head0=$(git -C "$WT" rev-parse HEAD) || exit 2
git -C "$WT" diff --quiet HEAD -- || { echo "merge-gate: commit tracked changes before testing"; exit 2; }
dirty0=$(git -C "$WT" status --porcelain --untracked-files=no | wc -l)
echo "merge-gate: queue: testing HEAD $head0 ($WT, $dirty0 modified tracked files) - merge exactly this sha" >&2
echo "merge-gate: testing sha ${head0:0:12} branch $branch started $(date '+%F %T')"
W=${GATE_WORKERS:-8}; PT=("$PY" -m pytest -q -p no:cacheprovider -rfE --continue-on-collection-errors)
t0=$(date +%s)
# pytest in its own process group (killable by the trap) with the slot fd closed (an orphan must not hold the flock)
run_group() { local o=$1 to=$2; shift 2
  setsid bash -c 'eval "exec $1>&-"; cd "$2" && shift 2 && exec timeout "$@"' _ "$fd" "$WT" "$to" "${PT[@]}" "$@" > "$o" 2>&1 &
  child=$!; wait "$child"; local r=$?; child=; return $r; }
# golden set first (own process): a failure here is a new failure by definition, abort early
IGN=(--ignore=tests/replay)
if [ -d "$WT/tests/golden" ]; then
  gout=$(mktemp); run_group "$gout" 900 tests/golden; grc=$?
  if [ $grc -ne 0 ]; then echo "merge-gate: GOLDEN SET FAILED (rc=$grc) - aborted before the full suite"; grep -E '^(FAILED|ERROR) ' "$gout" | sed 's/^/  /'; tail -3 "$gout"; rm -f "$gout"; exit 1; fi
  echo "merge-gate: golden set $(tail -1 "$gout")"; rm -f "$gout"; IGN+=(--ignore=tests/golden)
fi
if [ "$W" -gt 0 ]; then X=(-n "$W" --dist loadgroup); else X=(); fi
run_group "$out" 3600 "${X[@]}" "${IGN[@]}" tests/; rc=$?
echo "merge-gate: suite wall $(( $(date +%s)-t0 )) s, workers $W"
# Completion evidence (outside review 2026-11-26): pytest rc 0 = all passed, 1 = tests failed (judged against the
# baseline below); anything else (2 interrupted, 3 internal, 4 usage, 5 none collected, 124 timeout) is a failed gate.
case $rc in 0|1) ;; *) echo "merge-gate: suite did not complete (pytest rc=$rc)"; tail -5 "$out"; exit 2;; esac
grep -qE '^=*.*[0-9]+ (passed|failed).* in [0-9.]+s' "$out" || { echo "merge-gate: no completed summary line"; tail -5 "$out"; exit 2; }
grep -qE '[0-9]+ errors? during collection|Interrupted' "$out" && { echo "merge-gate: collection errors / interrupted"; grep -E 'ERROR collecting|Interrupted' "$out" | head; exit 2; }
[ $rc -eq 1 ] && ! grep -qE '^(FAILED|ERROR) ' "$out" && { echo "merge-gate: rc=1 without failure rows"; exit 2; }
rep=; if [ "${GATE_REPLAY:-0}" = 1 ]; then
  [ -d "$WT/tests/replay" ] || { echo "merge-gate: requested replay suite missing"; exit 2; }   # slow tier: serial, own timeout, same baseline
  rout=$(mktemp); GATE_REPLAY=1 run_group "$rout" 7200 -s tests/replay; rrc=$?
  echo "merge-gate: replay $(grep -E '^(REPLAY|CANARY) ' "$rout" | tr '\n' ';')"; echo "merge-gate: replay $(tail -1 "$rout")"
  case $rrc in 0|1) ;; *) echo "merge-gate: replay did not complete (pytest rc=$rrc)"; tail -5 "$rout"; rm -f "$rout"; exit 2;; esac
  if { [ "$rrc" = 1 ] && ! grep -qE '^(FAILED|ERROR) ' "$rout"; } || tail -1 "$rout" | grep -Eq '[1-9][0-9]* skipped'; then
    echo "merge-gate: incomplete replay or skipped cases"; tail -8 "$rout"; rm -f "$rout"; exit 2
  fi
  rep=$(grep -E '^(FAILED|ERROR) ' "$rout"); rm -f "$rout"
fi
head1=$(git -C "$WT" rev-parse HEAD); dirty1=$(git -C "$WT" status --porcelain --untracked-files=no | wc -l)
if [ "$head1" != "$head0" ] || [ "$dirty1" != "$dirty0" ]; then echo "merge-gate: worktree changed during the run (HEAD $head0 -> $head1, modified $dirty0 -> $dirty1): result is for no single sha"; exit 2; fi
now=$( { grep -E '^(FAILED|ERROR) ' "$out"; echo "$rep"; } | grep . | sed -E 's/^(FAILED|ERROR) //; s/ - .*//' | sort -u)
base=$(grep -vE '^\s*(#|$)' "$BASE" 2>/dev/null | { [ "${GATE_REPLAY:-0}" = 1 ] && [ -d "$WT/tests/replay" ] && cat || grep -v '^tests/replay/'; } | sort -u)
new=$(comm -23 <(echo "$now") <(echo "$base") | grep .)
gone=$(comm -13 <(echo "$now") <(echo "$base") | grep .)
echo "merge-gate: $(tail -1 "$out")"
[ -n "$gone" ] && { echo "fixed since the baseline (remove from $BASE):"; echo "$gone" | sed 's/^/  /'; }
nnew=$(echo "$new" | grep -c .)
if [ -n "$new" ]; then echo "NEW FAILURES - do not merge:"; echo "$new" | sed 's/^/  /'; exit 1; fi
echo "merge-gate: OK (no failure outside the baseline) tested HEAD $head1"; exit 0
