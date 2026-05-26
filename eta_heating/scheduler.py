from __future__ import annotations
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Callable

from .eta_client import ETAClient, EP
from .decision_engine import DecisionEngine
from .database import Database
from .mqtt_client import MQTTClient
from .models import SystemState

logger = logging.getLogger(__name__)

# Kessel-Status-Werte die auf aktiven Holzbetrieb hindeuten
WOOD_ACTIVE_STATUSES = {"Heizt", "Glutabbrand", "Anheizen", "Ausbrennen", "Aufheizen"}
GAS_RUNNING_STATUSES = {"Ein", "Heizt", "Messung", "Warmhalten"}


class HeatingScheduler:
    def __init__(self, eta: ETAClient, db: Database, mqtt: MQTTClient,
                 engine: DecisionEngine, config: dict):
        self.eta    = eta
        self.db     = db
        self.mqtt   = mqtt
        self.engine = engine
        self.cfg    = config

        self.state = SystemState()
        self.state.automation_enabled = config.get("automation", {}).get("enabled_default", False)
        self.state.test_mode          = config.get("automation", {}).get("test_mode_default", True)

        self._running = False
        self._thread: threading.Thread | None = None
        self._ws_callbacks: list[Callable] = []
        self._lock = threading.Lock()

        # MQTT-Kommandos registrieren
        self.mqtt.on_command("automation",      self._cmd_automation)
        self.mqtt.on_command("gas",             self._cmd_gas)
        self.mqtt.on_command("gas_force_on",    lambda _: self.set_gas(True, reason="MQTT gas_force_on"))
        self.mqtt.on_command("gas_force_off",   lambda _: self.set_gas(False, reason="MQTT gas_force_off"))
        self.mqtt.on_command("refresh",         lambda _: self.force_poll())
        self.mqtt.on_command("manual_override", self._cmd_override)
        self.mqtt.on_command("test_mode",       self._cmd_testmode)
        self.mqtt.on_command("set_thresholds",  self._cmd_thresholds)

    # ── MQTT-Kommando-Handler ─────────────────────────────────────────────────

    def _cmd_automation(self, payload):
        enabled = str(payload).lower() in ("true", "1", "on", "ein", "enable")
        self.state.automation_enabled = enabled
        self.db.insert_event("automation_changed", f"{'ein' if enabled else 'aus'} via MQTT")
        logger.info("Automatik %s (MQTT)", "EIN" if enabled else "AUS")
        self._broadcast()

    def _cmd_gas(self, payload):
        enable = str(payload).lower() in ("on", "ein", "true", "1")
        self.set_gas(enable, reason="MQTT cmd/gas")

    def _cmd_override(self, payload):
        if isinstance(payload, dict):
            mode     = payload.get("mode")
            duration = int(payload.get("duration_minutes", 60))
        else:
            mode, duration = str(payload), 60

        max_dur = self.cfg.get("manual_override", {}).get("max_duration_minutes", 180)
        duration = min(duration, max_dur)

        if mode in ("gas_on", "gas_off"):
            self.state.manual_override       = mode
            self.state.manual_override_until = datetime.now() + timedelta(minutes=duration)
            self.db.insert_event("manual_override", f"{mode} für {duration} min")
        else:
            self.state.manual_override       = None
            self.state.manual_override_until = None
            self.db.insert_event("manual_override", "gelöscht")
        self._broadcast()

    def _cmd_testmode(self, payload):
        enabled = str(payload).lower() in ("true", "1", "on")
        self.state.test_mode = enabled
        self.db.insert_event("test_mode", f"{'ein' if enabled else 'aus'}")
        self._broadcast()

    def _cmd_thresholds(self, payload):
        if isinstance(payload, dict):
            on_v  = float(payload.get("gas_on_below_percent",  40))
            off_v = float(payload.get("gas_off_above_percent", 45))
            self.cfg.setdefault("thresholds", {})
            self.cfg["thresholds"]["gas_on_below_percent"]  = on_v
            self.cfg["thresholds"]["gas_off_above_percent"] = off_v
            self.engine.cfg = self.cfg
            self.db.insert_event("thresholds_changed", f"on={on_v}% off={off_v}%")
            self._broadcast()

    # ── Gassteuerung ──────────────────────────────────────────────────────────

    def set_gas(self, enable: bool, reason: str = "") -> bool:
        success, response = self.eta.set_gas(enable, test_mode=self.state.test_mode)
        state_str = "Ein" if enable else "Aus"
        self.state.last_command      = f"Gas {state_str}"
        self.state.last_command_time  = datetime.now()
        self.state.last_eta_response  = response
        self.db.insert_event("gas_command",
                             f"Gas={state_str} reason={reason} test={self.state.test_mode}",
                             success=success)
        logger.info("set_gas %s success=%s reason=%s", state_str, success, reason)
        return success

    # ── Polling ───────────────────────────────────────────────────────────────

    def _poll(self):
        try:
            self._read_state()
        except Exception as e:
            logger.exception("Fehler beim Lesen: %s", e)
            self.state.eta_online = False
            self.state.error = str(e)

        try:
            decision = self.engine.decide(self.state)
            self.state.last_decision = decision.to_dict()

            if decision.should_send_command and decision.desired_gas_state is not None:
                enable = decision.desired_gas_state == "Ein"
                self.set_gas(enable, reason=decision.active_rule)

            self.db.insert_reading(self.state)

            thr = self.cfg.get("thresholds", {})
            self.mqtt.publish_thresholds(
                thr.get("gas_on_below_percent", 40),
                thr.get("gas_off_above_percent", 45),
            )
            self.mqtt.publish_state(self.state)
            self._broadcast()

        except Exception as e:
            logger.exception("Fehler in decision/publish: %s", e)

    def _read_state(self):
        self.state.timestamp = datetime.now()

        version = self.eta.get_api_version()
        if version is None:
            self.state.eta_online = False
            self.state.error = "ETA nicht erreichbar"
            return

        self.state.eta_online = True
        self.state.error      = None

        def fval(uri: str):
            v = self.eta.get_var(uri)
            return v.float_value if v else None

        def sval(uri: str):
            v = self.eta.get_var(uri)
            return v.str_value if v else None

        # Puffer
        self.state.puffer_percent = fval(EP.PUFFER_LADEZUSTAND)
        self.state.puffer_status  = sval(EP.PUFFER_STATUS)

        # Kessel / Holzvergaser
        self.state.kessel_status         = sval(EP.KESSEL_STATUS)
        self.state.kessel_leistung_kw    = fval(EP.KESSEL_LEISTUNG)
        self.state.kessel_angeforderte_temp = fval(EP.KESSEL_ANGEFORDERTE_TEMP)
        rpm = fval(EP.ABGASGEBLAESE_RPM)
        self.state.abgasgeblaese_rpm = int(rpm) if rpm is not None else None

        # Holz aktiv: Kessel-Status ODER Gebläse läuft ODER Leistung > 0
        self.state.holz_aktiv = (
            (self.state.kessel_status in WOOD_ACTIVE_STATUSES)
            or ((self.state.abgasgeblaese_rpm or 0) > 0)
            or ((self.state.kessel_leistung_kw or 0.0) > 0.0)
        )

        # Bosch Gasbrenner
        self.state.gas_status        = sval(EP.BOSCH_BRENNER_STATUS)
        self.state.gas_is_running    = self.state.gas_status in GAS_RUNNING_STATUSES
        self.state.bosch_brenner_temp = fval(EP.BOSCH_BRENNER_TEMP)
        self.state.bosch_speicher_temp = fval(EP.BOSCH_SPEICHER_TEMP)
        bvlh = fval(EP.BOSCH_VOLLLASTSTUNDEN)
        self.state.bosch_volllaststunden_h = bvlh / 3600 if bvlh else None

        # Außentemperatur
        self.state.outdoor_temp = fval(EP.AUSSENTEMPERATUR)

        # Warmwasser
        self.state.warmwasser_temp = fval(EP.WW_IST)

        # MQTT-Status
        self.state.mqtt_online = self.mqtt.is_connected

        # ETA-Fehler
        errors = self.eta.get_errors()
        self.state.active_errors = errors
        if errors:
            self.db.insert_eta_errors(errors)

    # ── WebSocket-Broadcast ───────────────────────────────────────────────────

    def add_ws_callback(self, cb: Callable):
        with self._lock:
            self._ws_callbacks.append(cb)

    def remove_ws_callback(self, cb: Callable):
        with self._lock:
            try:
                self._ws_callbacks.remove(cb)
            except ValueError:
                pass

    def _broadcast(self):
        d = self.state.to_dict()
        with self._lock:
            cbs = list(self._ws_callbacks)
        for cb in cbs:
            try:
                cb(d)
            except Exception as e:
                logger.debug("WS broadcast error: %s", e)

    # ── Hintergrund-Loop ──────────────────────────────────────────────────────

    def start(self):
        self._running = True
        self._thread  = threading.Thread(target=self._loop, name="eta-poll", daemon=True)
        self._thread.start()
        logger.info("Scheduler gestartet (Intervall: %ds)",
                    self.cfg.get("eta", {}).get("poll_interval_seconds", 30))

    def stop(self):
        self._running = False

    def _loop(self):
        interval = self.cfg.get("eta", {}).get("poll_interval_seconds", 30)
        self._poll()
        while self._running:
            time.sleep(interval)
            if self._running:
                self._poll()

    def force_poll(self):
        threading.Thread(target=self._poll, name="eta-poll-manual", daemon=True).start()
