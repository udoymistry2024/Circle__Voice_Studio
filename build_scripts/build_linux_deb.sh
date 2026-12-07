#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
VERSION="${1:-1.0.0}"
ARCH="amd64"
PKG_NAME="circle-studio"
STAGE_DIR="$(mktemp -d "/tmp/${PKG_NAME}_${VERSION}_${ARCH}.XXXXXX")"
chmod 0755 "${STAGE_DIR}"
trap 'rm -rf "${STAGE_DIR}"' EXIT
DIST_DIR="${REPO_ROOT}/dist"
OUT_DEB="${DIST_DIR}/${PKG_NAME}_${VERSION}_${ARCH}.deb"

mkdir -p \
  "${STAGE_DIR}/DEBIAN" \
  "${STAGE_DIR}/usr/bin" \
  "${STAGE_DIR}/usr/share/${PKG_NAME}" \
  "${STAGE_DIR}/usr/share/applications" \
  "${STAGE_DIR}/usr/share/icons/hicolor/256x256/apps" \
  "${DIST_DIR}"

install -m 0644 "${REPO_ROOT}/web_app.py" "${STAGE_DIR}/usr/share/${PKG_NAME}/web_app.py"
install -m 0644 "${REPO_ROOT}/local_tts_client.py" "${STAGE_DIR}/usr/share/${PKG_NAME}/local_tts_client.py"
install -m 0644 "${REPO_ROOT}/linux_desktop.py" "${STAGE_DIR}/usr/share/${PKG_NAME}/linux_desktop.py"
install -m 0644 "${REPO_ROOT}/web_ui.html" "${STAGE_DIR}/usr/share/${PKG_NAME}/web_ui.html"
install -m 0644 "${REPO_ROOT}/New_Logo.png" "${STAGE_DIR}/usr/share/${PKG_NAME}/New_Logo.png"
install -m 0644 "${REPO_ROOT}/logo.svg" "${STAGE_DIR}/usr/share/${PKG_NAME}/logo.svg"
install -m 0644 "${REPO_ROOT}/New_Logo.png" "${STAGE_DIR}/usr/share/icons/hicolor/256x256/apps/${PKG_NAME}.png"

cat > "${STAGE_DIR}/usr/bin/${PKG_NAME}" <<'EOF'
#!/usr/bin/env bash
exec python3 /usr/share/circle-studio/linux_desktop.py "$@"
EOF
chmod 0755 "${STAGE_DIR}/usr/bin/${PKG_NAME}"

cat > "${STAGE_DIR}/usr/share/applications/${PKG_NAME}.desktop" <<'EOF'
[Desktop Entry]
Name=Circle Studio
Comment=Expressive Multilingual Text-to-Speech & Voice Studio
Exec=/usr/bin/circle-studio
Icon=circle-studio
Terminal=false
Type=Application
Categories=AudioVideo;Audio;Utility;
StartupWMClass=Circle Studio
EOF
chmod 0644 "${STAGE_DIR}/usr/share/applications/${PKG_NAME}.desktop"

INSTALLED_SIZE="$(du -sk "${STAGE_DIR}/usr" | awk '{print $1}')"

cat > "${STAGE_DIR}/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: sound
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_SIZE}
Depends: python3 (>= 3.10), python3-gi, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0
Maintainer: Circle Studio <support@circlestudio.local>
Description: Circle Studio - Expressive Text-to-Speech & Voice Studio
 Native desktop application for Circle Studio featuring live audio
 streaming, voice cloning, rich emotion script editing, and take management.
EOF
chmod 0644 "${STAGE_DIR}/DEBIAN/control"

dpkg-deb --root-owner-group --build "${STAGE_DIR}" "${OUT_DEB}"
echo "Built Linux package: ${OUT_DEB}"
