#!/usr/bin/env python3
"""Slice API for the CrealityPrint slicer. The calling app (a print-queue service) POSTs a model to
/slice (raw request body) with params in the query string; we run slice.sh
(CrealityPrint headless via xvfb) and return the resulting gcode. Stdlib only.

  GET  /health                                  -> {"ok":true,"slicer":<bool built>}
  POST /slice?name=x.stl&nozzle=0.4&temp=210     body = model bytes -> gcode (text)
  POST /pack   body = JSON {nozzle,temp,overrides,files:[{name,b64,copies}]}
               -> auto-orient + auto-arrange all models onto build plate(s), slice every plate
               -> {"ok":true,"plates":[{"name":"plate_1.gcode","b64":...}],"count":N}

Any query param beyond name/nozzle/temp is treated as a CrealityPrint process-profile
override (enable_support, sparse_infill_density, support_type, layer_height, ...) and
forwarded to slice.sh as a JSON blob, which patches them into a per-job process copy.
"""
import os
import json
import base64
import struct
import shutil
import tempfile
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("SLICER_PORT", "8090"))
# The API has no authentication, so it listens on loopback unless told otherwise:
# SLICER_HOST=0.0.0.0 serves other machines (on a private network only).
HOST = os.environ.get("SLICER_HOST", "127.0.0.1")
INDIR = os.environ.get("SLICER_IN", "/var/lib/slicer/in")
OUTDIR = os.environ.get("SLICER_OUT", "/var/lib/slicer/out")
WRAPPER = os.environ.get("SLICER_WRAPPER", "/usr/local/bin/slice.sh")
PACK_WRAPPER = os.environ.get("SLICER_PACK_WRAPPER", "/usr/local/bin/pack.sh")
BIN = os.environ.get("SLICER_BIN", "/usr/local/bin/crealityprint-cli")
# A model whose largest bounding-box dimension is under this (after any scale) is almost
# certainly a units mistake (exported in inches/cm/meters, not mm): CrealityPrint reads STL
# coords as millimeters, so a sub-few-mm model slices to nothing ("the print is empty"). We
# refuse it with a structured hint instead of a cryptic "no gcode produced" 500.
MIN_MM = float(os.environ.get("SLICER_MIN_MM", "3.0"))
# The other end of the same question. A model LARGER than the build plate is the mirror
# of a units mistake and used to be discovered the expensive way: CrealityPrint would
# grind for minutes and then hand back a clipped print or nothing at all. The plate is
# a Creality K1 SE (220 cubed); the margin keeps parts off the very edge, where the brim
# goes and where the bed-levelling mesh never measured.
PLATE_X = float(os.environ.get("SLICER_PLATE_X", "220"))
PLATE_Y = float(os.environ.get("SLICER_PLATE_Y", "220"))
PLATE_Z = float(os.environ.get("SLICER_PLATE_Z", "220"))
PLATE_MARGIN_MM = float(os.environ.get("SLICER_PLATE_MARGIN_MM", "5"))


def _stl_size(path):
    """Bounding-box size (sx, sy, sz) in the STL's own units, or None if unparseable.
    STL carries no unit, so these numbers ARE the mm the slicer will assume."""
    try:
        with open(path, "rb") as f:
            head = f.read(1024)
        if len(head) < 84:
            return None
        if head[:5] == b"solid" and b"facet" in head:  # ASCII STL
            mn = [float("inf")] * 3
            mx = [float("-inf")] * 3
            got = False
            with open(path, "r", errors="ignore") as t:
                for line in t:
                    s = line.split()
                    if len(s) == 4 and s[0] == "vertex":
                        try:
                            v = (float(s[1]), float(s[2]), float(s[3]))
                        except ValueError:
                            continue
                        got = True
                        for i in range(3):
                            if v[i] < mn[i]:
                                mn[i] = v[i]
                            if v[i] > mx[i]:
                                mx[i] = v[i]
            return tuple(mx[i] - mn[i] for i in range(3)) if got else None
        # binary STL: 80-byte header, uint32 count, then count * 50 bytes
        (ntri,) = struct.unpack("<I", head[80:84])
        if ntri <= 0:
            return None
        mn = [float("inf")] * 3
        mx = [float("-inf")] * 3
        with open(path, "rb") as f:
            f.seek(84)
            for _ in range(ntri):
                d = f.read(50)
                if len(d) < 50:
                    break
                v = struct.unpack("<12f", d[:48])
                for j in range(3):  # 3 verts, floats 3..11 (0..2 are the facet normal)
                    for i in range(3):
                        c = v[3 + j * 3 + i]
                        if c < mn[i]:
                            mn[i] = c
                        if c > mx[i]:
                            mx[i] = c
        return tuple(mx[i] - mn[i] for i in range(3)) if mx[0] >= mn[0] else None
    except Exception:
        return None


def _scale_stl(path, factor):
    """Rewrite STL at path with every vertex multiplied by factor (uniform scale). Facet
    normals are unit vectors under a uniform scale, so they're left untouched."""
    if factor == 1.0:
        return
    with open(path, "rb") as f:
        head = f.read(1024)
    if head[:5] == b"solid" and b"facet" in head:  # ASCII STL
        out = []
        with open(path, "r", errors="ignore") as t:
            for line in t:
                s = line.split()
                if len(s) == 4 and s[0] == "vertex":
                    try:
                        x, y, z = float(s[1]) * factor, float(s[2]) * factor, float(s[3]) * factor
                        indent = line[:len(line) - len(line.lstrip())]
                        out.append("%svertex %.6f %.6f %.6f\n" % (indent, x, y, z))
                        continue
                    except ValueError:
                        pass
                out.append(line if line.endswith("\n") else line + "\n")
        with open(path, "w") as t:
            t.writelines(out)
        return
    with open(path, "rb") as f:  # binary STL
        buf = bytearray(f.read())
    (ntri,) = struct.unpack_from("<I", buf, 80)
    off = 84
    for _ in range(ntri):
        if off + 50 > len(buf):
            break
        v = list(struct.unpack_from("<12f", buf, off))
        for k in range(3, 12):  # scale the 9 vertex coords, keep the 3 normal floats
            v[k] *= factor
        struct.pack_into("<12f", buf, off, *v)
        off += 50
    with open(path, "wb") as f:
        f.write(buf)


def _too_small(size):
    """If `size` is under MIN_MM at its largest, return a structured hint (unit guesses that
    would land it in a printable range); else None."""
    if not size:
        return None
    mx = max(size)
    if mx >= MIN_MM:
        return None
    sugg = []
    for unit, f in (("inch", 25.4), ("cm", 10.0)):  # units that scale a tiny model UP
        rs = [round(s * f, 2) for s in size]
        if 3.0 <= max(rs) <= 300.0:
            sugg.append({"unit": unit, "scale": f, "size_mm": rs})
    return {
        "error": "model_too_small",
        "detail": ("Model is only %.2f mm at its largest — that slices to an empty print. "
                   "It was likely exported in a unit other than millimeters." % mx),
        "size_mm": [round(s, 3) for s in size],
        "max_mm": round(mx, 3),
        "suggestions": sugg,
    }


def _usable_plate():
    """The box a part must actually fit inside, margin already taken off both sides."""
    m = 2 * PLATE_MARGIN_MM
    return (max(1.0, PLATE_X - m), max(1.0, PLATE_Y - m), max(1.0, PLATE_Z - m))


def _too_big(size):
    """If `size` will not fit the plate in ANY orientation, return a structured hint;
    else None. The mirror of _too_small, and it travels the same way: the calling app passes
    the 422 through and the Store turns it into a choice (scale it down, or split it).

    Sorted against sorted is the right comparison because the arranger rotates parts
    freely: a 300 x 50 x 50 part cannot be saved by turning it, but a 50 x 200 x 90 part
    fits fine once laid on its side, and comparing axis-for-axis would refuse it.
    """
    if not size:
        return None
    plate = _usable_plate()
    over = [round(s - p, 3) for s, p in zip(sorted(size), sorted(plate))]
    if all(o <= 1e-6 for o in over):
        return None
    mx = max(size)
    # Rough guide only: how many pieces an even cut would take. The splitter owns the
    # real plan; this is here so the message can say "about 4 pieces" instead of nothing.
    est = 1
    for s, p in zip(sorted(size, reverse=True), sorted(plate, reverse=True)):
        if s > p:
            est *= int(-(-s // p))
    return {
        "error": "model_too_large",
        "detail": ("Model is %.1f x %.1f x %.1f mm and the build plate is %.0f x %.0f x %.0f mm "
                   "(usable). It cannot be printed in one piece."
                   % (size[0], size[1], size[2], plate[0], plate[1], plate[2])),
        "size_mm": [round(s, 3) for s in size],
        "plate_mm": [round(p, 3) for p in plate],
        "max_mm": round(mx, 3),
        "over_mm": [o if o > 0 else 0.0 for o in over],
        # What the customer can do about it, in the order the UI offers them.
        "scale_to_fit": round(min(p / s for s, p in zip(sorted(size), sorted(plate))), 4),
        "split_pieces": est,
    }


def _parse_scale(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 1.0
    return f if f > 0 else 1.0


class H(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self._json(200, {"ok": True, "slicer": os.path.exists(BIN)})
        if path == "/plate":
            # So the Store can warn "this will not fit" from the bounding box it already
            # parsed in the browser, without paying for a slice to find out.
            u = _usable_plate()
            return self._json(200, {"x": PLATE_X, "y": PLATE_Y, "z": PLATE_Z,
                                    "margin": PLATE_MARGIN_MM,
                                    "usable": [round(v, 3) for v in u]})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/pack":
            return self._pack()
        if u.path != "/slice":
            return self._json(404, {"error": "not found"})
        q = parse_qs(u.query)
        name = os.path.basename((q.get("name", ["model.stl"])[0]) or "model.stl").replace(" ", "_")
        nozzle = q.get("nozzle", ["0.4"])[0]
        temp = q.get("temp", ["210"])[0]
        scale = _parse_scale(q.get("scale", ["1"])[0])
        allow_small = q.get("allow_small", ["0"])[0] in ("1", "true", "yes")
        # everything else is a process-profile override (supports, infill, layer height, …).
        # scale/allow_small are ours — they must not leak into the process profile.
        overrides = {k: v[0] for k, v in q.items()
                     if k not in ("name", "nozzle", "temp", "scale", "allow_small")
                     and v and v[0] != ""}
        n = int(self.headers.get("Content-Length", 0))
        if n <= 0:
            return self._json(400, {"error": "empty model upload"})
        os.makedirs(INDIR, exist_ok=True)
        os.makedirs(OUTDIR, exist_ok=True)
        model = os.path.join(INDIR, name)
        with open(model, "wb") as f:
            remaining = n
            while remaining > 0:
                chunk = self.rfile.read(min(1 << 20, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        # apply the caller's unit/scale choice, then guard against a units mistake: a model
        # that is still sub-few-mm slices to an empty print, so refuse it with a hint instead
        # of letting CrealityPrint return a cryptic "no gcode produced".
        if scale != 1.0:
            _scale_stl(model, scale)
        size = _stl_size(model)
        if not allow_small:
            hint = _too_small(size)
            if hint:
                return self._json(422, hint)
        # No allow_big escape hatch, deliberately. A units mistake is a misunderstanding
        # the customer can wave through; a part larger than the machine is a physical
        # fact, and "slice it anyway" would just produce a clipped print. The two real
        # answers -- scale it down, or split it -- are both offered in the Store.
        hint = _too_big(size)
        if hint:
            return self._json(422, hint)
        out = tempfile.mkdtemp(dir=OUTDIR)
        try:
            r = subprocess.run([WRAPPER, model, nozzle, temp, out, json.dumps(overrides)],
                               capture_output=True, text=True, timeout=1200)
        except subprocess.TimeoutExpired:
            shutil.rmtree(out, ignore_errors=True)
            return self._json(504, {"error": "slice timed out"})
        gcode = None
        for root, _, files in os.walk(out):
            for fn in files:
                if fn.lower().endswith((".gcode", ".gco", ".g")):
                    gcode = os.path.join(root, fn)
                    break
        if not gcode:
            shutil.rmtree(out, ignore_errors=True)
            return self._json(500, {"error": "no gcode produced",
                                    "detail": (r.stderr or r.stdout or "")[-600:]})
        data = open(gcode, "rb").read()
        shutil.rmtree(out, ignore_errors=True)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("X-Gcode-Filename", os.path.basename(gcode))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # POST /pack: auto-orient + auto-arrange all supplied models onto plate(s) and slice every
    # plate. Body is JSON so multiple files + copies + overrides fit; response returns each plate
    # gcode base64-encoded (a handful of plates, LAN-only, so inline is fine).
    def _pack(self):
        n = int(self.headers.get("Content-Length", 0))
        if n <= 0 or n > (512 << 20):
            return self._json(400, {"error": "empty or oversized pack request"})
        raw = self.rfile.read(n)
        try:
            req = json.loads(raw)
        except Exception:
            return self._json(400, {"error": "bad JSON body"})
        nozzle = str(req.get("nozzle", "0.4"))
        temp = str(req.get("temp", "210"))
        overrides = req.get("overrides", {}) or {}
        files = req.get("files", []) or []
        allow_small = bool(req.get("allow_small", False))
        if not files:
            return self._json(400, {"error": "no files to pack"})
        os.makedirs(INDIR, exist_ok=True)
        os.makedirs(OUTDIR, exist_ok=True)
        workin = tempfile.mkdtemp(dir=INDIR)
        args = []
        small = []  # per-file units-mistake offenders (see _too_small)
        big = []    # per-file over-the-plate offenders (see _too_big)
        for i, fdesc in enumerate(files):
            nm = os.path.basename(str(fdesc.get("name", "m%d.stl" % i))).replace(" ", "_") or ("m%d.stl" % i)
            try:
                data = base64.b64decode(fdesc.get("b64", ""))
            except Exception:
                data = b""
            if not data:
                continue
            path = os.path.join(workin, "%d_%s" % (i, nm))
            with open(path, "wb") as f:
                f.write(data)
            scale = _parse_scale(fdesc.get("scale", 1))
            if scale != 1.0:
                _scale_stl(path, scale)
            fsize = _stl_size(path)
            if not allow_small:
                hint = _too_small(fsize)
                if hint:
                    small.append(dict(hint, name=nm))
            hint = _too_big(fsize)
            if hint:
                big.append(dict(hint, name=nm))
            copies = max(1, min(50, int(fdesc.get("copies", 1) or 1)))
            args.extend([path] * copies)  # a repeated path = that many object copies on the plate
        if small and not allow_small:
            shutil.rmtree(workin, ignore_errors=True)
            return self._json(422, {"error": "model_too_small",
                                    "detail": "One or more parts are too small to print — likely a units mistake.",
                                    "parts": small})
        # An oversized part cannot be arranged onto a plate at all, so the whole pack
        # fails rather than quietly dropping it and packing the rest: a customer who
        # asked for five parts and paid for four would find out at the doorstep.
        if big:
            shutil.rmtree(workin, ignore_errors=True)
            return self._json(422, {"error": "model_too_large",
                                    "detail": "One or more parts are larger than the build plate.",
                                    "parts": big})
        if not args:
            shutil.rmtree(workin, ignore_errors=True)
            return self._json(400, {"error": "no valid models to pack"})
        out = tempfile.mkdtemp(dir=OUTDIR)
        try:
            r = subprocess.run([PACK_WRAPPER, nozzle, temp, out, json.dumps(overrides)] + args,
                               capture_output=True, text=True, timeout=1800)
        except subprocess.TimeoutExpired:
            shutil.rmtree(out, ignore_errors=True)
            shutil.rmtree(workin, ignore_errors=True)
            return self._json(504, {"error": "pack slice timed out"})
        finally:
            shutil.rmtree(workin, ignore_errors=True)
        gfiles = []
        for root, _, fs in os.walk(out):
            for fn in fs:
                if fn.lower().endswith((".gcode", ".gco", ".g")):
                    gfiles.append(os.path.join(root, fn))
        gfiles.sort()  # plate_1.gcode, plate_2.gcode, …
        plates = []
        for g in gfiles:
            with open(g, "rb") as f:
                plates.append({"name": os.path.basename(g), "b64": base64.b64encode(f.read()).decode()})
        shutil.rmtree(out, ignore_errors=True)
        if not plates:
            return self._json(500, {"error": "no plate gcode produced",
                                    "detail": (r.stderr or r.stdout or "")[-600:]})
        return self._json(200, {"ok": True, "plates": plates, "count": len(plates)})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("slice API on %s:%d (slicer bin: %s, present=%s)" % (HOST, PORT, BIN, os.path.exists(BIN)))
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
