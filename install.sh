#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

echo "[1/4] Vérification de Python 3.10+..."
if command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
else
    echo "Erreur : python3 introuvable. Installe Python 3.10+ depuis https://python.org (ou 'brew install python')."
    exit 1
fi

echo "[2/4] Création de l'environnement virtuel Python..."
"$PYTHON_BIN" -m venv .venv

echo "[3/4] Installation des dépendances..."
".venv/bin/python" -m pip install --upgrade pip -q
".venv/bin/pip" install -r requirements.txt

chmod +x "$ROOT_DIR/scripts/start.sh" "$ROOT_DIR/scripts/stop.sh"

echo "[4/4] Création de l'application 'GarminYTM Sync.app' sur le Bureau..."
APP_DIR="$HOME/Desktop/GarminYTM Sync.app"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

cat > "$APP_DIR/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>GarminYTM Sync</string>
  <key>CFBundleDisplayName</key>
  <string>GarminYTM Sync</string>
  <key>CFBundleIdentifier</key>
  <string>com.garminytm.sync</string>
  <key>CFBundleVersion</key>
  <string>1.0.0</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleExecutable</key>
  <string>launch</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
EOF

cat > "$APP_DIR/Contents/MacOS/launch" <<EOF
#!/usr/bin/env bash
cd "$ROOT_DIR"
exec "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/desktop_app.py"
EOF

chmod +x "$APP_DIR/Contents/MacOS/launch"

echo ""
echo "Installation terminée !"
echo "Double-clique sur 'GarminYTM Sync.app' sur ton Bureau pour lancer l'application."
