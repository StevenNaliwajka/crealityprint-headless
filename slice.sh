#!/usr/bin/env bash
# slice.sh MODEL NOZZLE TEMP OUTDIR [OVERRIDES_JSON]
#
# Slice MODEL into a .gcode in OUTDIR with CrealityPrint (headless, via xvfb), using
# the bundled K1 SE machine/process/filament profiles for the given nozzle, with the
# extrusion temp overridden from the caller's printer group. OVERRIDES_JSON (optional) is a JSON
# object of CrealityPrint process-profile keys to override for this job — support
# generation (enable_support, support_type, …) and infill (sparse_infill_density, …) —
# which are patched into a per-job copy of the process profile.
#
# CrealityPrint CLI (OrcaSlicer/BambuStudio lineage):
#   crealityprint-cli --load-settings "machine.json;process.json" \
#       --load-filaments "filament.json" --slice 0 --outputdir DIR model.stl
# (--slice 0 = all plates; gcode is written into --outputdir.)
set -uo pipefail
MODEL="$1"; NOZZLE="${2:-0.4}"; TEMP="${3:-210}"; OUT="${4:-/tmp}"; OVERRIDES="${5:-{\}}"
BIN="${SLICER_BIN:-/usr/local/bin/crealityprint-cli}"
RES="${CP_PROFILES:-/opt/slicer/CrealityPrint/resources/profiles/Creality}"
mkdir -p "$OUT"
[ -x "$BIN" ] || { echo "slicer binary missing: $BIN (build incomplete)" >&2; exit 1; }

# bundled K1 SE profiles for this nozzle
M=$(ls "$RES/machine/Creality K1 SE ${NOZZLE} nozzle.json" 2>/dev/null | head -1)
P=$(ls "$RES/process/"*"Standard @Creality K1 SE ${NOZZLE} nozzle.json" 2>/dev/null | head -1)
F=$(ls "$RES/filament/CR-PLA @Creality K1 SE ${NOZZLE} nozzle.json" 2>/dev/null | head -1)
[ -n "$M" ] && [ -n "$P" ] && [ -n "$F" ] || { echo "no K1 SE profiles for nozzle ${NOZZLE} in $RES" >&2; exit 1; }

# per-job filament copy with the extrusion temp overridden
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
python3 - "$F" "$work/filament.json" "$TEMP" <<'PY' || cp "$F" "$work/filament.json"
import json, sys
d = json.load(open(sys.argv[1])); t = sys.argv[3]
for k in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
    if k in d:
        d[k] = [t] if isinstance(d[k], list) else t
json.dump(d, open(sys.argv[2], "w"))
PY

# per-job process copy with the group's slicer overrides (supports, infill, …) applied.
# Existing list-valued keys keep list shape; missing keys are added so a profile that
# doesn't ship enable_support still turns supports on when the job asks for it.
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
  --slice 0 \
  --outputdir "$OUT" \
  "$MODEL"
