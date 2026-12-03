#!/usr/bin/env bash
# pack.sh NOZZLE TEMP OUTDIR OVERRIDES_JSON MODEL [MODEL ...]
#
# "Smart plate packing": AUTO-ORIENT and AUTO-ARRANGE all the given MODELs onto the K1 SE build
# plate(s) and slice EVERY plate, writing plate_1.gcode, plate_2.gcode, … into OUTDIR. Objects
# that don't fit on one plate spill onto the next automatically (--slice 0 slices all plates).
# Same profiles/overrides as slice.sh; a repeated MODEL path = that many copies of the object.
#
#   crealityprint-cli --load-settings "M;P" --load-filaments F \
#       --orient 1 --arrange 1 --allow-rotations --slice 0 --outputdir DIR a.stl a.stl b.stl
set -uo pipefail
NOZZLE="${1:-0.4}"; TEMP="${2:-210}"; OUT="${3:-/tmp}"; OVERRIDES="${4:-{\}}"; shift 4
[ "$#" -ge 1 ] || { echo "pack.sh: no model files given" >&2; exit 1; }
BIN="${SLICER_BIN:-/usr/local/bin/crealityprint-cli}"
RES="${CP_PROFILES:-/opt/slicer/CrealityPrint/resources/profiles/Creality}"
export LC_ALL=C LANG=C
mkdir -p "$OUT"
[ -x "$BIN" ] || { echo "slicer binary missing: $BIN (build incomplete)" >&2; exit 1; }

M=$(ls "$RES/machine/Creality K1 SE ${NOZZLE} nozzle.json" 2>/dev/null | head -1)
P=$(ls "$RES/process/"*"Standard @Creality K1 SE ${NOZZLE} nozzle.json" 2>/dev/null | head -1)
F=$(ls "$RES/filament/CR-PLA @Creality K1 SE ${NOZZLE} nozzle.json" 2>/dev/null | head -1)
[ -n "$M" ] && [ -n "$P" ] && [ -n "$F" ] || { echo "no K1 SE profiles for nozzle ${NOZZLE} in $RES" >&2; exit 1; }

work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
# per-job filament copy with the extrusion temp overridden (same as slice.sh)
python3 - "$F" "$work/filament.json" "$TEMP" <<'PY' || cp "$F" "$work/filament.json"
import json, sys
d = json.load(open(sys.argv[1])); t = sys.argv[3]
for k in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
    if k in d:
        d[k] = [t] if isinstance(d[k], list) else t
json.dump(d, open(sys.argv[2], "w"))
PY
# per-job process copy with the shared slicer overrides (supports, infill, …) applied
python3 - "$P" "$work/process.json" "$OVERRIDES" <<'PY' || cp "$P" "$work/process.json"
import json, sys
d = json.load(open(sys.argv[1]))
try:
    ov = json.loads(sys.argv[3] or "{}")
except Exception:
    ov = {}
for k, v in ov.items():
    d[k] = [v] if isinstance(d.get(k), list) else v
json.dump(d, open(sys.argv[2], "w"))
PY

exec xvfb-run -a "$BIN" \
  --load-settings "$M;$work/process.json" \
  --load-filaments "$work/filament.json" \
  --orient 1 --arrange 1 --allow-rotations \
  --slice 0 \
  --outputdir "$OUT" \
  "$@"
