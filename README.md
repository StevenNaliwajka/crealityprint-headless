# crealityprint-headless

A build recipe and a small set of source patches that make
[CrealityPrint](https://github.com/CrealityOfficial/CrealityPrint) slice **headless**, from
the command line with no display, plus the tiny HTTP service that runs it on a server.

This repository is the **Corresponding Source** for the modified CrealityPrint that powers
online slicing and quoting. CrealityPrint is licensed under the **GNU Affero General Public
License v3.0**. Section 13 of that licence requires that anyone who uses a *modified* version
over a network be able to get its source, and this repository is that source. It is licensed
under the same terms: see [LICENSE](LICENSE).

## What is built

| | |
|---|---|
| Upstream | `https://github.com/CrealityOfficial/CrealityPrint` |
| Version | tag **`v7.2.1`**, commit `24b9395c131a9849724c5bf098cba140a207e877` |
| Modified files | `src/CrealityPrint.cpp`, `src/slic3r/GUI/PartPlate.cpp`, `src/slic3r/GUI/Plater.cpp` |
| Added source | `ssl_shim.c` (written by `install.sh`, linked into the binary) |
| Build | `install.sh` (Debian 12), which runs upstream's `BuildLinux.sh` and then relinks |

[MODIFICATIONS.diff](MODIFICATIONS.diff) is the exact difference between that upstream
commit and the source tree the running binary was compiled from, taken from the live build.
The patches below produce it.

## The modifications

Each patch is a small Python script that edits the upstream tree in place. Each exits 0 when
it applied, when it was already applied, and when upstream has since made the same fix
itself, so re-running the build is safe. A non-zero exit means the tree is not the one the
patch describes, and the build stops.

| Patch | What it does | At v7.2.1 |
|---|---|---|
| `01-partplate-skip-gui-viz.py` | Skip the GUI-only plate visualisation (icons, index numbers, name textures) in `PartPlate::set_shape`, which does GL work that crashes a headless slice. | applied |
| `02-cli-init-gui-app.py` | The CLI drives GUI plate code without ever creating a GUI app, so `wxGetApp()` segfaults. Register a minimal app with a non-null preset bundle. | applied |
| `03-profileloader-tolerant.py` | Skip an unreadable model-profile JSON instead of aborting the whole profile load. | fixed upstream, no-op |
| `04-printsettingspanel-class-scope-specialization.py` | Move an explicit template specialisation out of class scope, which GCC rejects. | fixed upstream, no-op |
| `05-plater-static-linkage-mismatch.py` | Make three helpers' forward declarations and definitions agree on `static` linkage. | applied |

Two build-level changes are made by `install.sh` itself:

- **`ssl_shim.c`**: the bundled paho-mqtt is compiled against the system OpenSSL 3 but linked
  against the bundled OpenSSL 1.1.1, and references `SSL_get1_peer_certificate`. The shim
  aliases it to 1.1.1's `SSL_get_peer_certificate`.
- **Link flags**: the bundled static libtiff needs its codec libraries
  (deflate, Lerc, webp, zstd, jbig, jpeg, lzma), which `--as-needed` dropped. They are wrapped
  in `--no-as-needed` and the executable is relinked.

## Building

On a Debian 12 machine with at least **16 GB RAM** and **70 GB disk** (the build checks and
refuses to start below 10 GB available memory or 25 GB free disk):

```bash
git clone https://github.com/StevenNaliwajka/crealityprint-headless.git /opt/slicer
cd /opt/slicer
sudo bash install.sh 2>&1 | tee /var/log/slicer-build.log
```

The build takes 30 to 90 minutes. Pin a different upstream tag with `CP_REF=<tag>`; start
over from a clean dependency tree with `CP_FORCE_CLEAN=1`. The binary ends up at
`/opt/slicer/CrealityPrint/build/src/CrealityPrint`, linked as `/usr/local/bin/crealityprint-cli`.

The patch tests need no build and catch a patch whose anchor has moved upstream:

```bash
bash ci-test.sh
```

## The slice service

`slice-api.py` (standard-library Python) wraps the binary for a print queue:

```
GET  /health                                     {"ok":true,"slicer":<binary present>}
POST /slice?name=part.stl&nozzle=0.4&temp=210    body = model bytes  ->  gcode
```

`slice.sh` runs one slice and `pack.sh` auto-orients and arranges several models across as
many plates as they need. Both use CrealityPrint's own bundled Creality K1 SE profiles. The
service has **no authentication**: run it only on a private network, behind whatever calls it.
It listens on `127.0.0.1:8090` by default; set `SLICER_HOST=0.0.0.0` (and `SLICER_PORT`) in
`slicer.service` to serve other machines.

## Licence

GNU Affero General Public License v3.0, the same as CrealityPrint. See [LICENSE](LICENSE).
There is no warranty. CrealityPrint is a trademark of its owner; this project is not
affiliated with or endorsed by Creality.
