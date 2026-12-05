#!/usr/bin/env bash
set -euo pipefail
version=${1:?Usage: package-desktop.sh VERSION OUTPUT_DIR DATUM_BUILD_DIR}
dpkg --validate-version "$version"
output=$(realpath -m "${2:?Missing output directory}")
datum=$(realpath "${3:?Missing DATUM build directory}")
cd "$(dirname "$0")/.."
arch=$(dpkg --print-architecture)
binaries=${XBTD_DESKTOP_BIN_DIR:-bin}
binary_version=$("$binaries/xbtd" --version)
if [[ ${binary_version##* } != "$version" ]]; then
  echo "Rebuild the xbtd binaries for $version before packaging (found: $binary_version)." >&2
  exit 1
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
pkg="$work/debian/xbtd-desktop"
app="$pkg/usr/lib/xbtd-desktop"
docs="$pkg/usr/share/doc/xbtd-desktop"
mkdir -p "$output" "$app"/{bin,scripts} "$docs" "$pkg"/{DEBIAN,usr/bin,usr/share/applications}

install -m 755 "$binaries"/{xbtd,xbtctl,xbtd-migrate,xbtd-wallet-signer} "$app/bin/"
install -m 755 "$datum/build/datum_gateway" "$app/bin/"
install -m 644 scripts/{launch-mining,migrate-knots,run-archive}.py "$app/scripts/"
cp -R assets "$app/"
mkdir "$app/gui"
for module in gui/*.py; do
  if [[ $(basename "$module") != test_* ]]; then
    install -m 644 "$module" "$app/gui/"
  fi
done
install -d "$app/gui/web"
install -m 644 gui/web/{index.html,dashboard.css,dashboard.js,simulation.js} "$app/gui/web/"
install -m 644 LICENSE "$docs/xbtd-license"
install -m 644 CREDITS.md "$docs/"
install -m 644 "$datum/LICENSE" "$docs/datum-gateway-license"
install -m 644 docs/compatibility/KNOTS-LICENSE "$docs/knots-license"
python3 release/go-notices.py "$docs/go-notices" "$app/bin/"{xbtd,xbtctl,xbtd-migrate,xbtd-wallet-signer}

cat > "$pkg/usr/bin/xbtd-desktop" <<'EOF'
#!/bin/sh
export XBTD_DESKTOP_STATE="${XDG_DATA_HOME:-$HOME/.local/share}/xbtd-desktop"
exec /usr/bin/python3 /usr/lib/xbtd-desktop/gui/app.py "$@"
EOF
chmod 755 "$pkg/usr/bin/xbtd-desktop"

cat > "$pkg/usr/bin/xbtd-web-dashboard" <<'EOF'
#!/bin/sh
export XBTD_DESKTOP_STATE="${XDG_DATA_HOME:-$HOME/.local/share}/xbtd-desktop"
exec /usr/bin/python3 /usr/lib/xbtd-desktop/gui/web_dashboard.py "$@"
EOF
chmod 755 "$pkg/usr/bin/xbtd-web-dashboard"
cat > "$pkg/usr/share/applications/xbtd-desktop.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=xbtd Desktop
Exec=xbtd-desktop
Icon=/usr/lib/xbtd-desktop/assets/xbtd.svg
Categories=Network;
Terminal=false
EOF

cat > "$work/debian/control" <<'EOF'
Source: xbtd-desktop
Section: net
Priority: optional
Maintainer: xbtd contributors

Package: xbtd-desktop
Architecture: any
Description: XBT node desktop with a bundled mining gateway
EOF
deps=$(cd "$work" && dpkg-shlibdeps -O -e debian/xbtd-desktop/usr/lib/xbtd-desktop/bin/datum_gateway)
cat > "$pkg/DEBIAN/control" <<EOF
Package: xbtd-desktop
Version: $version
Architecture: $arch
Maintainer: xbtd contributors
Section: net
Priority: optional
Depends: python3, python3-pyqt5, python3-cryptography, python3-qrcode, ${deps#shlibs:Depends=}
Suggests: ffmpeg, python3-maxminddb, python3-pil
Description: XBT node desktop with a bundled mining gateway
EOF
dpkg-deb --root-owner-group --build "$pkg" "$output/xbtd-desktop_${version}_${arch}.deb"
