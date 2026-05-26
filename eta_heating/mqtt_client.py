from __future__ import annotations
import json
import logging
import threading
from typing import Callable, Optional

logger = logging.getLogger(__name__)

try:
    import paho.mqtt.client as mqtt
    _MQTT_OK = True
except ImportError:
    _MQTT_OK = False
    logger.warning("paho-mqtt nicht installiert – MQTT deaktiviert")


class MQTTClient:
    BASE = "heating"

    def __init__(self, host: str = "localhost", port: int = 1883,
                 username: str = "", password: str = "",
                 client_id: str = "eta-heating",
                 discovery_prefix: str = "homeassistant"):
        self.host = host
        self.port = port
        self.discovery_prefix = discovery_prefix
        self._connected = False
        self._callbacks: dict[str, Callable] = {}
        self._lock = threading.Lock()
        self._client = None

        if not _MQTT_OK:
            return

        self._client = mqtt.Client(client_id=client_id)
        if username:
            self._client.username_pw_set(username, password)
        self._client.on_connect    = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message    = self._on_message
        self._client.will_set(
            f"{self.BASE}/status",
            json.dumps({"online": False}),
            retain=True,
        )

    # ── Verbindung ────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        if not _MQTT_OK or self._client is None:
            return False
        try:
            self._client.connect(self.host, self.port, keepalive=60)
            self._client.loop_start()
            return True
        except Exception as e:
            logger.error("MQTT Verbindungsfehler: %s", e)
            return False

    def disconnect(self):
        if self._client and self._connected:
            self._client.loop_stop()
            self._client.disconnect()

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ── Callbacks ─────────────────────────────────────────────────────────────

    def _on_connect(self, client, userdata, flags, rc):
        if rc == 0:
            self._connected = True
            logger.info("MQTT verbunden mit %s:%s", self.host, self.port)
            client.subscribe(f"{self.BASE}/cmd/+")
            self.publish("status", {"online": True}, retain=True)
        else:
            logger.error("MQTT Verbindungsfehler rc=%d", rc)

    def _on_disconnect(self, client, userdata, rc):
        self._connected = False
        logger.warning("MQTT getrennt rc=%d", rc)

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        try:
            payload = json.loads(msg.payload.decode())
        except Exception:
            payload = msg.payload.decode()
        logger.info("MQTT ← %s: %s", topic, payload)
        cmd = topic.split("/")[-1]
        cb = self._callbacks.get(cmd)
        if cb:
            try:
                cb(payload)
            except Exception as e:
                logger.error("MQTT command handler %s: %s", cmd, e)

    def on_command(self, cmd: str, callback: Callable):
        self._callbacks[cmd] = callback

    # ── Publish ───────────────────────────────────────────────────────────────

    def publish(self, subtopic: str, payload, retain: bool = False):
        if not _MQTT_OK or not self._connected or self._client is None:
            return
        if not isinstance(payload, str):
            payload = json.dumps(payload)
        self._client.publish(f"{self.BASE}/{subtopic}", payload, retain=retain)

    def publish_state(self, state) -> None:
        d = state.to_dict()
        self.publish("status", d, retain=True)

        # Einzelne Topics für Home Assistant / Alexa
        for key in ("puffer_percent", "outdoor_temp", "warmwasser_temp",
                    "bosch_brenner_temp", "bosch_speicher_temp"):
            v = d.get(key)
            if v is not None:
                self.publish(key, str(v))

        self.publish("holz_aktiv",         str(d.get("holz_aktiv", False)).lower())
        self.publish("gas_status",         d.get("gas_status") or "")
        self.publish("kessel_status",      d.get("kessel_status") or "")
        self.publish("automation_enabled", str(d.get("automation_enabled", False)).lower())
        self.publish("test_mode",          str(d.get("test_mode", True)).lower())
        self.publish("eta_online",         str(d.get("eta_online", False)).lower())

        if d.get("last_command"):
            self.publish("last_command", d["last_command"])
        if d.get("error"):
            self.publish("error", d["error"])

        dec = d.get("last_decision") or {}
        if dec:
            self.publish("decision/reason",      dec.get("reason", ""))
            self.publish("decision/active_rule",  dec.get("active_rule", ""))
            self.publish("decision/safety_blocked",
                         str(dec.get("safety_blocked", False)).lower())

        cfg_thresholds = state.__class__.__dict__.get("_thresholds", {})
        # Schwellwerte kommen vom Aufrufer – wird über publish_thresholds gesetzt

    def publish_thresholds(self, on_below: float, off_above: float):
        self.publish("thresholds/gas_on_below",  str(on_below))
        self.publish("thresholds/gas_off_above", str(off_above))

    def publish_ha_discovery(self):
        """Home Assistant MQTT Discovery Payloads."""
        if not _MQTT_OK or not self._connected:
            return

        device = {
            "identifiers": ["eta_heating"],
            "name": "ETA Heizungsanlage",
            "manufacturer": "ETA",
            "model": "Holzvergaser + Bosch",
        }

        sensors = [
            ("puffer_percent", "Puffer Ladezustand", "%", "battery", None),
            ("outdoor_temp",   "Außentemperatur",    "°C", "temperature", None),
            ("bosch_brenner_temp", "Bosch Brennertemperatur", "°C", "temperature", None),
            ("bosch_speicher_temp", "Speichertemperatur", "°C", "temperature", None),
            ("warmwasser_temp", "Warmwassertemperatur", "°C", "temperature", None),
            ("gas_status",     "Gas Status",         None, None, "mdi:fire"),
            ("kessel_status",  "Kessel Status",      None, None, "mdi:fire-circle"),
            ("holz_aktiv",     "Holz Aktiv",         None, None, "mdi:wood"),
        ]

        for uid, name, unit, dev_class, icon in sensors:
            cfg: dict = {
                "name": name,
                "unique_id": f"eta_{uid}",
                "state_topic": f"{self.BASE}/{uid}",
                "device": device,
            }
            if unit:
                cfg["unit_of_measurement"] = unit
            if dev_class:
                cfg["device_class"] = dev_class
            if icon:
                cfg["icon"] = icon
            topic = f"{self.discovery_prefix}/sensor/eta_heating/{uid}/config"
            self._client.publish(topic, json.dumps(cfg), retain=True)

        # Switch: Automatik
        sw_auto = {
            "name": "Heizungsautomatik",
            "unique_id": "eta_automation",
            "state_topic":   f"{self.BASE}/automation_enabled",
            "command_topic": f"{self.BASE}/cmd/automation",
            "payload_on": "true", "payload_off": "false",
            "device": device,
        }
        self._client.publish(
            f"{self.discovery_prefix}/switch/eta_heating/automation/config",
            json.dumps(sw_auto), retain=True)

        logger.info("Home Assistant MQTT Discovery Payloads veröffentlicht")
