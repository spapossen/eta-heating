#!/usr/bin/env bash
# ============================================================
# eta-heating Installationsskript für Ubuntu Linux
# Ausführen als root: sudo bash install.sh
# ============================================================
set -euo pipefail

INSTALL_DIR="/opt/eta-heating"
CONFIG_DIR="/etc/eta-heating"
LOG_DIR="/var/log/eta-heating"
DATA_DIR="/var/lib/eta-heating"
SERVICE_USER="eta-heating"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC}  $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; exit 1; }

[[ $EUID -ne 0 ]] && error "Bitte als root ausführen: sudo bash install.sh"

# ── 1. Systemabhängigkeiten ────────────────────────────────────────────────
info "Installiere Systemabhängigkeiten..."
apt-get update -qq
apt-get install -y -qq \
    python3 python3-pip python3-venv \
    mosquitto mosquitto-clients \
    sqlite3 \
    curl

# ── 2. Benutzer anlegen ────────────────────────────────────────────────────
info "Lege Systembenutzer $SERVICE_USER an..."
if ! id "$SERVICE_USER" &>/dev/null; then
    useradd --system --no-create-home --shell /bin/false "$SERVICE_USER"
fi

# ── 3. Verzeichnisse anlegen ───────────────────────────────────────────────
info "Lege Verzeichnisse an..."
for dir in "$INSTALL_DIR" "$CONFIG_DIR" "$LOG_DIR" "$DATA_DIR"; do
    mkdir -p "$dir"
done

# ── 4. Code installieren ───────────────────────────────────────────────────
if [[ "$(realpath "$SCRIPT_DIR")" != "$(realpath "$INSTALL_DIR")" ]]; then
    info "Kopiere Projektdateien nach $INSTALL_DIR..."
    find "$SCRIPT_DIR" -maxdepth 1 -not -name 'venv' -not -name '.' | tail -n +2 | while read -r item; do
        cp -r "$item" "$INSTALL_DIR/"
    done
else
    info "Script läuft bereits aus $INSTALL_DIR – kein Kopieren nötig"
fi
# __pycache__ entfernen
find "$INSTALL_DIR" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find "$INSTALL_DIR" -name '*.pyc' -delete 2>/dev/null || true

# ── 5. Python venv ─────────────────────────────────────────────────────────
info "Erstelle Python-Virtualenv..."
python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --quiet --upgrade pip
"$INSTALL_DIR/venv/bin/pip" install --quiet -r "$INSTALL_DIR/requirements.txt"

# ── 6. Konfiguration ───────────────────────────────────────────────────────
info "Konfiguration..."
if [[ ! -f "$CONFIG_DIR/config.yaml" ]]; then
    cp "$INSTALL_DIR/config.yaml" "$CONFIG_DIR/config.yaml"
    info "Neue config.yaml angelegt: $CONFIG_DIR/config.yaml"
    info "→ Bitte IP-Adresse der ETA anpassen!"
else
    warn "config.yaml existiert bereits – nicht überschrieben."
fi

# ── 7. Mosquitto konfigurieren ─────────────────────────────────────────────
info "Konfiguriere Mosquitto..."
cp "$INSTALL_DIR/systemd/mosquitto-eta.conf" /etc/mosquitto/conf.d/eta.conf
systemctl enable mosquitto
if ! systemctl restart mosquitto; then
    warn "Mosquitto Neustart fehlgeschlagen – prüfe: journalctl -u mosquitto -n 20"
    warn "Versuche alternative Konfiguration..."
    # Fallback: Hauptkonfiguration direkt schreiben
    cat > /etc/mosquitto/mosquitto.conf << 'EOF'
pid_file /run/mosquitto/mosquitto.pid
persistence true
persistence_location /var/lib/mosquitto/
log_dest file /var/log/mosquitto/mosquitto.log
listener 1883
allow_anonymous true
include_dir /etc/mosquitto/conf.d
EOF
    rm -f /etc/mosquitto/conf.d/eta.conf
    if ! systemctl restart mosquitto; then
        warn "Mosquitto startet nicht. Das System läuft ohne MQTT weiter."
    else
        info "Mosquitto läuft (Fallback-Config)"
    fi
else
    info "Mosquitto läuft auf localhost:1883"
fi

# ── 8. Berechtigungen ──────────────────────────────────────────────────────
info "Setze Berechtigungen..."
chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR" "$LOG_DIR" "$DATA_DIR"
chown -R root:"$SERVICE_USER" "$CONFIG_DIR"
chmod 750 "$CONFIG_DIR"
chmod 640 "$CONFIG_DIR/config.yaml"

# ── 9. systemd Service ────────────────────────────────────────────────────
info "Installiere systemd Service..."
cp "$INSTALL_DIR/systemd/eta-heating.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable eta-heating
systemctl restart eta-heating

# ── 10. Status prüfen ────────────────────────────────────────────────────
sleep 2
if systemctl is-active --quiet eta-heating; then
    info "✅ eta-heating läuft!"
    info "   Dashboard: http://$(hostname -I | awk '{print $1}'):8000"
    info "   Logs: journalctl -u eta-heating -f"
    info "   Config: $CONFIG_DIR/config.yaml"
else
    error "Service startet nicht. Prüfe: journalctl -u eta-heating -n 50"
fi

echo ""
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "Nächste Schritte:"
info "  1. IP der ETA prüfen:  nano $CONFIG_DIR/config.yaml"
info "  2. Endpunkte erzeugen: python3 eta_recorder.py 192.168.178.32 --list > /opt/eta-heating/endpunkte.txt"
info "  3. Service neustarten: systemctl restart eta-heating"
info "  4. Dashboard öffnen:   http://$(hostname -I | awk '{print $1}'):8000"
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
