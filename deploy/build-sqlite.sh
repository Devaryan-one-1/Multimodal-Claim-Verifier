#!/bin/sh
# Debian's Trixie package compiles separate objects for FTS5 and the session
# extension. Apply the fixes before packaging, then test the same source tree.
set -eu
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
version=$(dpkg-query -W -f='${source:Version}' libsqlite3-0)
case "$version" in
    3.46.1-*) ;;
    *) echo "Review the SQLite backports for Debian source $version" >&2; exit 1 ;;
esac
mkdir /work /out
cd /work
sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources
apt-get update
apt-get install -y --no-install-recommends build-essential dpkg-dev git
apt-get build-dep -y --no-install-recommends "sqlite3=$version"
apt-get source "sqlite3=$version"
cd /work/sqlite3-*/
test "$(dpkg-parsechangelog -S Version)" = "$version"
for id in 119373 119374 119379; do
    patch="/patches/CVE-2026-$id.patch"
    sha256sum "$patch"
    if git apply --reverse --check "$patch" 2>/dev/null; then
        echo "CVE-2026-$id already present in Debian source"
    else
        git apply --check "$patch"
        git apply "$patch"
    fi
    git apply --reverse --check "$patch"
done

local_version="$version+verifier1"
{
    printf 'sqlite3 (%s) trixie; urgency=medium\n\n' "$local_version"
    printf '  * Backport CVE-2026-119373, CVE-2026-119374 and CVE-2026-119379.\n\n'
    printf ' -- Verifier image build <build@localhost.invalid>  %s\n\n' "$(date -R)"
    cat debian/changelog
} > /work/changelog
mv /work/changelog debian/changelog
# Keep a clean test tree before Debian's in-tree configure and code generation.
mkdir /work/test-source
tar --exclude='./www' --exclude='./debian' --exclude='./.pc' -cf /work/test-source.tar .
tar -xf /work/test-source.tar -C /work/test-source
# Debian links its CLI against a separately configured shared library. The
# upstream recovery tests expect the CLI's own compile options (including
# DBPAGE) to apply to its SQLite core. Restore that one test-tree rule.
(cd /work/test-source && patch --batch --fuzz=0 -R -p1 < "$OLDPWD/debian/patches/32-dynamic_link.patch")
DEB_BUILD_OPTIONS='parallel=2' dpkg-buildpackage -B -us -uc

# Check the generated FTS5 translation unit and the session object used by
# Debian's non-amalgamated library build before exporting the binary package.
grep -Fq 'p1->n + p2->n + 9' fts5.c
grep -Fq 'if( iKeyIn>nPg )' fts5.c
test -s .libs/fts5.o
test -s .libs/sqlite3session.o
pkg="/work/libsqlite3-0_${local_version}_$(dpkg --print-architecture).deb"
test "$(dpkg-deb -f "$pkg" Version)" = "$local_version"
dpkg-deb -x "$pkg" /work/package
library=$(find /work/package -type f -name 'libsqlite3.so.0.*')
test -f "$library"
hash=$(sha256sum "$library" | cut -d ' ' -f 1)
printf '%s  %s\n' "$hash" "${library#/work/package}" > /out/library.sha256
cp "$pkg" /out/

# The upstream Tcl suite tests filesystem permissions and must run non-root.
# Use a clean build directory with the upstream test configuration.
mkdir /work/regression
chown verifier:verifier /work/regression
cd /work/regression
# io-5.5 asserts upstream's 8 KiB default-page ceiling. Debian raises the
# production ceiling to 32 KiB. values-11 uses FTS3 when FTS5 is enabled.
runuser -u verifier -- /work/test-source/configure \
    CFLAGS='-O2 -DSQLITE_MAX_DEFAULT_PAGE_SIZE=8192' \
    --enable-fts4 --enable-fts5 --enable-session
runuser -u verifier -- make -j2 testprogs
if ! runuser -u verifier -- make tcltest fuzztest > /work/regression.log 2>&1; then
    grep -E 'Error:|errors out of|Failures on these tests' /work/regression.log | tail -40
    tail -40 /work/regression.log
    exit 1
fi
grep 'errors out of' /work/regression.log
tail -5 /work/regression.log
