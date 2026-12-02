#!/bin/sh
# Runs in the disposable Trixie build stage. Export only runtime packages
# already installed in the common base, all built from the same Debian source.
set -eu
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
mkdir /out /work
cd /work
version=$(dpkg-query -W -f='${source:Version}' libssl3t64)
case "$version" in
    3.5.*) ;;
    *) echo "Review OpenSSL backports for the new Debian source version $version" >&2; exit 1 ;;
esac
if dpkg --compare-versions "$version" ge '3.5.10'; then
    echo "OpenSSL $version includes both upstream QUIC fixes."
    exit 0
fi
dpkg-query -W -f='${Package} ${source:Package} ${db:Status-Status}\n' |
    awk '$2 == "openssl" && $3 == "installed" {print $1}' > /work/runtime-packages
grep -qx libssl3t64 /work/runtime-packages

# Enable the matching source indices with the base image's existing Signed-By.
sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources
apt-get update
apt-get install -y --no-install-recommends build-essential dpkg-dev git
apt-get build-dep -y --no-install-recommends "openssl=$version"
apt-get source "openssl=$version"
cd /work/openssl-*/
test "$(dpkg-parsechangelog -S Version)" = "$version"
patched=0
for fix in /patches/*.diff; do
    if git apply --reverse --check "$fix" 2>/dev/null; then
        echo "Debian source already contains $fix"
    else
        git apply --check "$fix"
        git apply "$fix"
        patched=1
    fi
done
if [ "$patched" = 0 ]; then exit 0; fi

# Keep local rebuilds identifiable to dpkg and scanners. Preserve Debian's
# build configuration, ABI checks, provider layout and package test suite.
local_version="$version+verifier1"
{
    printf 'openssl (%s) trixie; urgency=medium\n\n' "$local_version"
    printf '  * Apply upstream fixes for CVE-2026-107494 and CVE-2026-124709.\n\n'
    printf ' -- Verifier image build <build@localhost.invalid>  %s\n\n' "$(date -R)"
    cat debian/changelog
} > /work/changelog
mv /work/changelog debian/changelog
jobs=$(nproc)
if [ "$jobs" -gt 4 ]; then jobs=4; fi
DEB_BUILD_OPTIONS="parallel=$jobs terse" dpkg-buildpackage -B -us -uc
arch=$(dpkg --print-architecture)
while read -r package; do
    cp "/work/${package}_${local_version}_${arch}.deb" /out/
done < /work/runtime-packages
