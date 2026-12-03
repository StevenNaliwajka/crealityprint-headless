#!/usr/bin/env bash
# Build CrealityPrint headless + install the slice API, INSIDE the slicer container/VM.
# Run as root from /opt/slicer. The CrealityPrint build is LONG (bundled deps + app),
# so run it detached and watch the log:  bash install.sh 2>&1 | tee /var/log/slicer-build.log
#
# Stages: apt deps -> clone CrealityPrint -> BuildLinux.sh (-u deps-apt, -d deps-build,
# -s slicer) -> install the Python slice API (slice-api.py) behind systemd. The slice
# API runs the built binary headless via xvfb-run (see slice.sh).
set -uo pipefail

APP=/opt/slicer                                              # build + runtime home
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"         # the recipe checkout (source files)
SRC=$APP/CrealityPrint
REPO=https://github.com/CrealityOfficial/CrealityPrint.git
SVC_USER=slicer
# NOTE: APP (build/runtime) and HERE (the repo checkout) differ when deployed via the
# a deploy pipeline (e.g. checkout = /opt/<pipeline>/slicer, not /opt/slicer). Source files
# shipped in the repo -- patches/, slice.sh, slicer.service -- must be read from $HERE.

echo "== [1/5] base + CrealityPrint build deps =="
# IMPORTANT: install CrealityPrint's full dep set UP FRONT. Its linux.d/debian does
# `FOUND_GTK3=$(dpkg -l libgtk* | grep gtk-3)` with `set -e` on, so if GTK3 (and the
# rest) aren't already present the build script aborts before it can install them.
# (List mirrors linux.d/debian's REQUIRED_DEV_PACKAGES + a few runtime/headless libs.)
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# Dep set. This recipe was first written for Ubuntu 22.04, but the prod twins (and any
# from-scratch rebuild) run Debian 12 (bookworm), where a few packages were renamed or
# removed. A single unknown name makes `apt-get install` abort BEFORE installing any
# package -- which silently strips build-essential/cmake/ninja and the build then fails
# with "cc: command not found". So we (a) list per-distro variants for the renamed ones
# and (b) filter to the names apt actually has before installing.
#   libjpeg dev : Ubuntu libjpeg-turbo8-dev  -> Debian libjpeg62-turbo-dev (libjpeg-dev virtual)
#   webkit2gtk  : Ubuntu 4.0                 -> Debian 12 4.1
#   GL runtime  : Ubuntu libgl1-mesa-glx     -> removed in bookworm (libglx-mesa0 + libgl1)
PKGS="autoconf build-essential cmake eglexternalplatform-dev extra-cmake-modules file \
  gettext git libcurl4-openssl-dev libdbus-1-dev libglew-dev libgstreamerd-3-dev \
  libgtk-3-dev libmspack-dev libosmesa6-dev libsecret-1-dev libssl-dev libtool \
  libudev-dev ninja-build texinfo wget libx264-dev libusrsctp-dev \
  libsrtp2-dev libasound2-dev libopus-dev libspeexdsp-dev libdeflate-dev liblzma-dev \
  bc sudo pkg-config xvfb python3 python3-numpy ca-certificates curl \
  liblerc-dev libwebp-dev libzstd-dev libjbig-dev fonts-dejavu-core \
  libegl1 libglu1-mesa libgl1-mesa-dri \
  libjpeg-dev libjpeg62-turbo-dev libjpeg-turbo8-dev \
  libwebkit2gtk-4.1-dev libwebkit2gtk-4.0-dev \
  libgl1 libglx-mesa0 libgl1-mesa-glx"
# Install ONE package at a time: an unavailable name (an Ubuntu-vs-Debian rename) then
# fails only itself instead of aborting the whole transaction and silently stripping
# build-essential/cmake/ninja. (apt-cache show is not enough -- it succeeds for cached
# names that still have "no installation candidate", e.g. libjpeg-turbo8-dev on bookworm.)
for p in $PKGS; do apt-get install -y -qq "$p" >/dev/null 2>&1 || true; done
# Hard-require the toolchain: if these didn't land the build can't proceed, so make the
# failure loud instead of compiling nothing and "succeeding".
command -v cc >/dev/null && command -v ninja >/dev/null && command -v cmake >/dev/null \
  || { echo "FATAL: build toolchain missing after apt (cc/ninja/cmake) -- check the dep names for this distro"; exit 1; }

id -u "$SVC_USER" >/dev/null 2>&1 || useradd --system --create-home --home-dir "$APP" --shell /usr/sbin/nologin "$SVC_USER"
mkdir -p "$APP" /var/lib/slicer/in /var/lib/slicer/out

# Two RUNTIME prerequisites that a from-scratch Debian 12 LXC does not satisfy. Neither
# affects the build, so both stay invisible until the first slice, and both fail in ways
# that look like something else entirely.
#
# 1) The image sets LANG=en_US.UTF-8 but never GENERATES it. CrealityPrint then dies at
#    startup with "locale::facet::_S_create_c_locale name not valid" before it reads a
#    single argument.
# 2) google_breakpad moves its minidump to an absolute /log/ on crash. If /log is missing
#    or not writable by the service user, the crash HANDLER throws
#    boost::filesystem::rename Permission denied -- and the CLI hangs instead of dying, so
#    the slice API just times out at 1200s with nothing to show for it. Making /log
#    writable turns a silent 20-minute hang into a prompt, legible crash.
if ! locale -a 2>/dev/null | grep -qiE '^en_US\.utf-?8$'; then
  echo "  generating en_US.UTF-8 (image ships LANG set but the locale ungenerated)"
  sed -i 's/^# *en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/' /etc/locale.gen
  locale-gen >/dev/null 2>&1 || echo "  !! locale-gen failed -- the slicer will abort at startup"
fi
mkdir -p /log
chown "$SVC_USER:$SVC_USER" /log

# Hard-require the container's SIZE before the long build. CrealityPrint's own
# BuildLinux.sh calls check_available_memory_and_disk() and `exit 2`s when `free -g`
# reports under 10G available or under 10G free disk. The build stages below are
# wrapped in `|| true` (the executable link legitimately fails and is repaired in
# [3b]), so that early exit used to be swallowed whole: the recipe printed its stages,
# found no binary, and still finished "DONE" while /health reported slicer:false
# forever. That is what a 4G/20G slicer CT does. Fail HERE, loudly, with the fix.
MIN_MEM_GB=10
MIN_DISK_GB=25
HAVE_MEM_GB=$(free -g | awk '/^Mem:/ {print $7}')
HAVE_DISK_GB=$(df -BG --output=avail "$APP" | tail -1 | tr -dc '0-9')
if [ "${HAVE_MEM_GB:-0}" -lt "$MIN_MEM_GB" ] || [ "${HAVE_DISK_GB:-0}" -lt "$MIN_DISK_GB" ]; then
  echo "FATAL: this container is too small to build CrealityPrint."
  echo "  available memory: ${HAVE_MEM_GB:-?}G (need >= ${MIN_MEM_GB}G)"
  echo "  free disk on $APP: ${HAVE_DISK_GB:-?}G (need >= ${MIN_DISK_GB}G)"
  echo "  Give the machine >= 16G RAM and >= 44G more disk, then re-run."
  exit 1
fi

echo "== [2/5] clone CrealityPrint at the pinned ref + apply headless-slicing patches =="
# PIN THE UPSTREAM TREE. This used to `git clone --depth 1` whatever upstream's default
# branch happened to be that day, then `git pull --ff-only` it on every later run -- so
# the source UNDER a set of patches changed without the recipe changing, and a build
# that worked in June silently stopped matching in August. That is exactly how three of
# the five patches came to miss: by v7.2.1 upstream had re-indented 01's block (it wrapped
# the statements in an `if`) and had fixed 03 and 04 itself. Pin it; moving is a commit.
CP_REF="${CP_REF:-v7.2.1}"
git config --global --add safe.directory "$SRC" 2>/dev/null || true
if [ ! -d "$SRC/.git" ]; then
  git clone --depth 1 --branch "$CP_REF" "$REPO" "$SRC"
else
  git -C "$SRC" checkout -- . 2>/dev/null || true   # drop prior patches so they re-apply cleanly
  git -C "$SRC" fetch --depth 1 origin "refs/tags/$CP_REF:refs/tags/$CP_REF" 2>/dev/null \
    || git -C "$SRC" fetch --depth 1 origin "$CP_REF" || true
  git -C "$SRC" checkout --detach "$CP_REF" 2>/dev/null \
    || git -C "$SRC" checkout --detach FETCH_HEAD 2>/dev/null || true
fi
CP_AT=$(git -C "$SRC" rev-parse HEAD 2>/dev/null || echo unknown)
echo "  CrealityPrint at $CP_REF ($CP_AT)"

# A deps tree built against a DIFFERENT upstream tree cannot be half-reused: the dep set
# and its configure flags belong to upstream, so objects compiled under the old config
# stay on disk looking up to date while the new config expects different ones. Start
# clean whenever the pin moves -- expensive once, rather than wrong indefinitely.
if [ "${CP_FORCE_CLEAN:-0}" = "1" ]; then
  echo "  CP_FORCE_CLEAN=1 -- discarding the deps build tree on request"
  rm -rf "$SRC/deps/build" "$SRC/build"
elif [ -f "$SRC/.pq-built-ref" ] && [ "$(cat "$SRC/.pq-built-ref" 2>/dev/null)" != "$CP_AT" ]; then
  echo "  pinned ref moved since the last successful build -- discarding the deps build tree"
  rm -rf "$SRC/deps/build" "$SRC/build"
elif [ ! -f "$SRC/.pq-built-ref" ] && [ -d "$SRC/deps/build" ]; then
  # A build tree with NO provenance stamp: objects exist, and there is no way after the
  # fact to learn which upstream tree produced them. That is not the same as knowing they
  # are wrong, and discarding costs hours, so this REPORTS rather than deletes -- the
  # main build tree is CMake/ninja, which does track its own sources and will rebuild
  # what changed. The genuinely unguarded case is the deps tree, whose ExternalProject
  # `-build` stamps skip a dependency whose upstream recipe moved. If a build misbehaves
  # in a way that smells like stale objects, re-run with CP_FORCE_CLEAN=1.
  echo "  NOTE: build tree present but no provenance stamp -- it predates this recipe,"
  echo "        so which upstream tree produced its objects is unknown. Reusing it."
  echo "        Re-run with CP_FORCE_CLEAN=1 to discard it and build from scratch."
fi
# Patches that make CrealityPrint's GUI-first CLI actually slice headless (see patches/).
for p in "$HERE"/patches/[0-9]*.py; do
  [ -f "$p" ] || continue
  echo "  applying $(basename "$p")"
  # A FAILED PATCH IS FATAL. It used to print `!!` and carry on, so a build could spend
  # an hour compiling a tree that was missing the very changes that make it slice
  # headless -- and the result does not fail at build time, it SIGSEGVs on the first
  # slice (or hangs behind google_breakpad, surfacing as a 1200s slice-API timeout with
  # no diagnostic). A patch exits 0 when it applied, when it was already applied, AND
  # when upstream has since made the same fix itself; a non-zero exit means this is not
  # the tree these patches describe, and compiling it is worse than not compiling it.
  CP_SRC="$SRC" python3 "$p" || {
    echo "  !! PATCH FAILED: $(basename "$p")"
    echo "     CrealityPrint $CP_REF is not the tree this patch expects."
    echo "     Find the moved anchor without a build:  python3 -m unittest patches_test"
    exit 1
  }
done

echo "== [3/5] build deps + compile slicer (LONG -- 30-90 min) =="
cd "$SRC"
chmod +x BuildLinux.sh 2>/dev/null || true

# SWEEP THE WRECKAGE OF ANY INTERRUPTED BUILD BEFORE STARTING. When a compiler is killed
# mid-write it leaves ZERO-BYTE object files, and nothing in the toolchain treats an empty
# .o as damage: make and ninja both decide by timestamp, and an empty hevc_refs.o is newer
# than hevc_refs.c, so it is "up to date" and never recompiled. FFmpeg then archives it
# with `ar rc` -- which replaces members by name but never removes them -- and the link
# fails on every symbol that object should have defined.
#
# Nine such objects in FFmpeg and two in OCCT, all written 2026-08-24 03:58-03:59 when an
# install run was interrupted, wedged BOTH slicer guests until 2026-09-06: every rebuild
# failed identically at `undefined reference to ff_hevc_unref_frame`, which reads like a
# source or toolchain problem and is neither, and re-running never helped. The recipe
# already knew the shape of this bug one layer up (the zero-byte DL_CACHE stub below);
# this is the same failure in the object tree.
python3 "$HERE/prune_partial_build.py" "$SRC/deps" || true
# Per BuildLinux.sh's own usage: `-u` (system/apt deps) then `-ds` (deps + slicer).
# The final EXECUTABLE LINK fails out-of-the-box on Ubuntu 22.04 (see the relink step
# below); BuildLinux compiles all 649 objects fine, so we let -ds run then fix the link.
./BuildLinux.sh -u || true
./BuildLinux.sh -ds || true        # objects compile; link fails -> fixed next

# Retry once on a transient dependency DOWNLOAD failure. The deps tree pulls ~30 tarballs
# straight from GitHub, and CMake's ExternalProject has no retry of its own: one TLS
# handshake timeout (seen on CGAL v5.4, a 137M zip) aborts the whole deps ninja, so the
# slicer stage never runs and $SRC/build is never created. CMake leaves a ZERO-BYTE file
# in DL_CACHE when that happens, which is both the fingerprint and the thing that must be
# cleared before the retry. Only a missing $SRC/build is worth this: a build that got far
# enough to exist failed at the LINK, which [3b] repairs.
if [ ! -d "$SRC/build" ]; then
  echo "  deps did not produce $SRC/build -- one recovery pass"
  STUBS=$(find "$SRC/deps/DL_CACHE" -type f -size 0 2>/dev/null)
  if [ -n "$STUBS" ]; then
    echo "  truncated dependency download(s); clearing:"
    echo "$STUBS" | sed 's/^/    /'
    echo "$STUBS" | xargs -r rm -f
  fi
  # ...and whatever THIS run left half-written, on the same reasoning as above. A deps
  # build that dies partway poisons its own retry unless the empty objects go first.
  python3 "$HERE/prune_partial_build.py" "$SRC/deps" || true
  ./BuildLinux.sh -ds || true
fi

echo "== [3b/5] fix the executable link + re-link =="
# Three link issues on Ubuntu 22.04, all fixed here so the build is reproducible:
#  1) bundled static libtiff.a needs codec libs (deflate/Lerc/webp/zstd/jbig/jpeg/lzma)
#     -- they were dropped by --as-needed because they sat before libtiff.a, so wrap
#     them in --no-as-needed.
#  2) paho-mqtt.a (built vs system OpenSSL 3.0) references SSL_get1_peer_certificate but
#     links the bundled OpenSSL 1.1.1 -- a tiny shim aliases it to 1.1.1's equivalent.
cat > /opt/slicer/ssl_shim.c <<'EOF'
typedef struct ssl_st SSL;
typedef struct x509_st X509;
extern X509 *SSL_get_peer_certificate(const SSL *s);
X509 *SSL_get1_peer_certificate(const SSL *s) { return SSL_get_peer_certificate(s); }
EOF
cc -c -fPIC /opt/slicer/ssl_shim.c -o /opt/slicer/ssl_shim.o
LINKFLAGS="/opt/slicer/ssl_shim.o -Wl,--no-as-needed -ldeflate -lLerc -lwebp -lzstd -ljbig -ljpeg -llzma -lz -Wl,--as-needed"
cmake "$SRC/build" -DCMAKE_EXE_LINKER_FLAGS="$LINKFLAGS" >/dev/null 2>&1 || true
ninja -C "$SRC/build" src/CrealityPrint || true

echo "== [4/5] locate slicer binary =="

# Locate the built CLI binary (name varies: crealityprint / CrealityPrint / bambu-studio)
BIN=$(find "$SRC/build" -maxdepth 5 -type f -executable \( -iname 'creality*' -o -iname 'bambu*studio' \) 2>/dev/null | grep -viE '\.so|test' | head -1 || true)
echo "slicer binary: ${BIN:-NOT FOUND -- check the build log}"
[ -n "$BIN" ] && ln -sf "$BIN" /usr/local/bin/crealityprint-cli

echo "== [5/5] install slice API service =="
install -m 755 "$HERE/slice.sh" /usr/local/bin/slice.sh
install -m 755 "$HERE/pack.sh" /usr/local/bin/pack.sh
install -m 644 "$HERE/slicer.service" /etc/systemd/system/slicer.service
# The unit runs /opt/slicer/slice-api.py (HOME/runtime dir), so place the server there.
# (It works off env vars + the wrapper; the K1 SE profiles come from CrealityPrint's
# built resources, not the repo, so only this one file needs syncing into $APP.)
# When the checkout IS $APP (the recipe was cloned straight to /opt/slicer) src and
# dest are the same file and `install` errors out -- harmless, but it reads like a
# failure in the build log, so skip the copy instead.
[ "$HERE/slice-api.py" -ef "$APP/slice-api.py" ] || install -m 644 "$HERE/slice-api.py" "$APP/slice-api.py"
chown -R "$SVC_USER:$SVC_USER" "$APP" /var/lib/slicer
systemctl daemon-reload
systemctl enable slicer >/dev/null 2>&1 || true
systemctl restart slicer
sleep 1
systemctl is-active --quiet slicer && echo "slice API up on :8090" || echo "slice API failed -- journalctl -u slicer"
# A running slice API with no binary is the WORST outcome: /health answers 200, the caller
# reads slicer:false, and every slice request comes back "slicer is still building
# CrealityPrint; try again". So make a missing binary a non-zero exit, not a footnote.
if [ -z "$BIN" ]; then
  echo "FAILED: the slice API is installed but CrealityPrint did not build -- no binary under $SRC/build."
  echo "  /health will report slicer:false and every slice request will be refused."
  echo "  Re-run with a log and read stage [3/5]:  bash install.sh 2>&1 | tee /var/log/slicer-build.log"
  exit 1
fi
# Record WHICH upstream tree produced this binary. The next run compares it to the pin
# and discards the deps tree if they differ -- the only cheap way to tell "reuse this
# build" from "this build was made from different source".
echo "$CP_AT" > "$SRC/.pq-built-ref"
echo "DONE (binary: $BIN, CrealityPrint $CP_REF @ $CP_AT)"
