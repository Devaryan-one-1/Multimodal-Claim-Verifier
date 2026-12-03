#!/bin/sh
# Rebuild only the installed runtime package set from matching Trixie source.
set -eu
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
version=$(dpkg-query -W -f='${source:Version}' util-linux)
test "$version" = '2.41.5-0+deb13u1' || {
    echo "Review the util-linux backport against Debian source $version" >&2
    exit 1
}
mkdir /work /out
cd /work
dpkg-query -W -f='${Package} ${source:Package} ${db:Status-Status}\n' |
    awk '$2 == "util-linux" && $3 == "installed" {print $1}' > /work/runtime-packages
for package in bsdutils libblkid1 liblastlog2-2 libmount1 libsmartcols1 libuuid1 login util-linux; do
    grep -Fxq "$package" /work/runtime-packages
done
sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources
apt-get update
apt-get install -y --no-install-recommends build-essential dpkg-dev git fakeroot
apt-get build-dep -y --no-install-recommends "util-linux=$version"
apt-get source "util-linux=$version"
cd /work/util-linux-*/
test "$(dpkg-parsechangelog -S Version)" = "$version"
# All patches are unmodified diffs from util-linux/util-linux (stable/v2.41).
# 01–05:
# 43ec8a89f6c9, 4cccf4edc256, 71ff1c94be2f, 9fcb98bf08d9, a15c00a9e545.
# Debian already carries the prerequisite restricted canonicalization change.
# 06–09: 485dbb67f1b6, 79c2881c27a0, 233cf7321e9d, ba905a187495.
for patch in /patches/*.patch; do
    git apply --check "$patch"
    git apply "$patch"
done
# CVE-2026-78409 describes the detached-tree fast path added in 2.42.
# In these reviewed sources hook_mount has no subdir fast path, and
# hook_subdir rejects restricted targets before the temporary mount.
sha256sum -c <<'EOF'
099733e68154f3e0cc2a90be731dc323adad0e393861e55a3f54f1738256cf79  libmount/src/hook_mount.c
5a832d08ed196100f1f53f4badb2b9c09fe79f371c9b1bcf5ee273d852c302bc  libmount/src/hook_subdir.c
EOF
local_version="$version+verifier1"
{
    printf 'util-linux (%s) trixie; urgency=medium\n\n' "$local_version"
    printf '  * Backport upstream mount and namespace descriptor fixes.\n\n'
    printf ' -- Verifier image build <build@localhost.invalid>  %s\n\n' "$(date -R)"
    cat debian/changelog
} > /work/changelog
mv /work/changelog debian/changelog
chown -R verifier:verifier /work
# Debian's Linux rules run the upstream tests and propagate failures.
# BuildKit omits the Docker marker that upstream's ts_skip_docker checks
# before tests that require host-only syscalls, including misc/setarch.
touch /.dockerenv
runuser -u verifier -- env HOME=/home/verifier DEB_BUILD_OPTIONS="parallel=4 terse" dpkg-buildpackage -B -us -uc
while read -r package; do
    set -- /work/"${package}"_*.deb
    test "$#" -eq 1
    test "$(dpkg-deb -f "$1" Package)" = "$package"
    printf '%s %s\n' "$package" "$(dpkg-deb -f "$1" Version)" >> /out/versions
    cp "$1" /out/
done < /work/runtime-packages
dpkg-deb -x /out/libmount1_*.deb /work/payload
cd /work/payload
sha256sum usr/lib/*/libmount.so.1.* > /out/libmount.sha256
