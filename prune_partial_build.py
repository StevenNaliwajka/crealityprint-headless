#!/usr/bin/env python3
"""Clear the wreckage an INTERRUPTED CrealityPrint deps build leaves behind.

The deps tree pulls ~30 upstream projects and builds each one through CMake's
ExternalProject. If that build is killed part-way -- the container is stopped, the
node reboots, an install.sh run is interrupted -- the compiler leaves ZERO-BYTE
object files where it was writing when it died.

Nothing ever repairs those on its own, and that is the whole problem:

  * `make` and `ninja` both decide by TIMESTAMP. A zero-byte hevc_refs.o is newer
    than hevc_refs.c, so it is "up to date" and never recompiled.
  * FFmpeg archives with `ar rc`, which REPLACES members by name and never removes
    them, so the empty object is folded into libavcodec.a.
  * The link then fails on every symbol that object should have defined
    (`undefined reference to ff_hevc_unref_frame`), which reads like a source or
    toolchain problem and is neither.

So every later build fails IDENTICALLY, forever, and no amount of re-running helps.
That is what happened to both slicer guests: nine zero-byte objects in FFmpeg and two
in OCCT, all written 2026-08-24 03:58-03:59, wedged the build from 2026-08-24 until
they were swept.

Clearing the empty object is necessary but not sufficient -- the archive that already
swallowed it, and the ExternalProject stamp that says the dep is built, both have to
go too, or CMake skips the dep and the stale archive links again.

  python3 prune_partial_build.py /opt/slicer/CrealityPrint/deps [--dry-run]
"""
import argparse
import os
import re
import sys

# Suffixes that are COMPILER OUTPUT. Deliberately narrow: a build tree is full of
# legitimately empty files -- ExternalProject stamps, ninja logs, empty generated
# headers -- and deleting those breaks a good build instead of repairing a bad one.
#
# `.obj` is NOT in this list, and that is the point. It is the MSVC object extension,
# which cannot occur in a GCC build on Debian -- but it IS the Wavefront model
# extension, and Assimp ships `test/models/invalid/empty.obj`, an intentionally
# zero-length fixture. The first dry run of this sweep against the live tree proposed
# deleting it. Vendored TEST DATA is exactly the kind of legitimately empty file this
# must not touch.
ARTIFACT_SUFFIXES = (".o", ".lo", ".a", ".la")
_SHARED = re.compile(r"\.so(\.\d+)*$")
_DEP_PREFIX = re.compile(r"^dep_(.+)-prefix$")
# Stamps that assert "this stage already ran". Dropping them re-runs the stage.
STALE_STAMPS = ("-build", "-install", "-done")


def is_artifact(path):
    """Is this filename compiler output, as opposed to a stamp/log/generated file?"""
    name = os.path.basename(path)
    return name.endswith(ARTIFACT_SUFFIXES) or bool(_SHARED.search(name))


def zero_byte_artifacts(root):
    """Every zero-length compiler output under root, sorted."""
    found = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            p = os.path.join(dirpath, name)
            if not is_artifact(p):
                continue
            try:
                if os.path.getsize(p) == 0 and not os.path.islink(p):
                    found.append(p)
            except OSError:
                continue
    return sorted(found)


def dep_prefix_of(path, root):
    """The dep_<Name>-prefix directory a path sits under, or None.

    ExternalProject lays every dependency out as
    <root>/build/dep_<Name>-prefix/src/dep_<Name>{,-build}/..., so this is what
    identifies which dependency a broken object belongs to.
    """
    root = os.path.abspath(root)
    cur = os.path.abspath(path)
    while True:
        cur = os.path.dirname(cur)
        if not cur.startswith(root) or cur == os.path.dirname(cur):
            return None
        m = _DEP_PREFIX.match(os.path.basename(cur))
        if m:
            return cur, m.group(1)


def collateral(bad, root):
    """Archives and stamps that a zero-byte object has already contaminated.

    An empty .o that has been archived is INSIDE the .a; re-compiling it does not
    evict the empty member, because `ar rc` replaces by name and the stale copy of a
    since-renamed object stays forever. And ExternalProject will not re-run a dep
    whose -build stamp exists. Both have to go with it.
    """
    prefixes = {}
    for p in bad:
        hit = dep_prefix_of(p, root)
        if hit:
            prefixes[hit[0]] = hit[1]

    doomed = set()
    for prefix, name in sorted(prefixes.items()):
        for dirpath, _dirnames, filenames in os.walk(prefix):
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                # Archives and shared objects: relinked from the objects, cheap to lose.
                if fn.endswith((".a", ".la")) or _SHARED.search(fn):
                    doomed.add(p)
                # "already built" stamps for this dep.
                elif os.path.basename(dirpath) == "dep_%s-stamp" % name and fn.endswith(STALE_STAMPS):
                    doomed.add(p)
    return sorted(doomed - set(bad))


def prune(root, dry_run=False):
    """Sweep root. Returns (zero_byte_removed, collateral_removed)."""
    bad = zero_byte_artifacts(root)
    extra = collateral(bad, root) if bad else []
    if not dry_run:
        for p in bad + extra:
            try:
                os.remove(p)
            except OSError as e:
                print("  !! could not remove %s: %s" % (p, e), file=sys.stderr)
    return bad, extra


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", help="the deps tree, e.g. /opt/slicer/CrealityPrint/deps")
    ap.add_argument("--dry-run", action="store_true", help="report without deleting")
    args = ap.parse_args(argv)

    if not os.path.isdir(args.root):
        print("  nothing to prune: %s does not exist" % args.root)
        return 0

    bad, extra = prune(args.root, args.dry_run)
    if not bad:
        print("  build tree is clean (no zero-byte objects)")
        return 0

    verb = "would remove" if args.dry_run else "removed"
    print("  INTERRUPTED BUILD DETECTED: %d zero-byte object(s); %s them" % (len(bad), verb))
    for p in bad:
        print("    %s" % os.path.relpath(p, args.root))
    if extra:
        print("  %s %d contaminated archive(s)/stamp(s) so the dep rebuilds" % (verb, len(extra)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
