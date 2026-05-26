"""Decision Engine – Steuerlogik nach Prioritäten.

Priorität 1: Sicherheit (ETA offline, ungültige Sensoren)
Priorität 2: Automatik deaktiviert / Manueller Override
Priorität 3: Holz aktiv (ETA sperrt intern)
Priorität 4: Zeitprogramm (Sperrzeiten)
Priorität 5: Puffer-Hysterese
"""
from __future__ import annotations
import logging
from datetime import datetime, time
from typing import Optional

from .models import DecisionResult, SystemState

logger = logging.getLogger(__name__)

# Alle bekannten Brennerstatus-Werte
KNOWN_BURNER_STATES = {
    "Aus", "Ein", "Bereit", "Verriegelt", "Messung",
    "Übertemperatur", "Störung", "Sicherheitsbetrieb",
    "Abkühlen", "Anfordern",
}


def _time_in_window(now_time: time, start: str, end: str) -> bool:
    s = time.fromisoformat(start)
    e = time.fromisoformat(end)
    if s <= e:
        return s <= now_time <= e
    return now_time >= s or now_time <= e  # Mitternachts-Überlauf


def _is_gas_blocked_by_schedule(cfg: dict, now: datetime) -> tuple[bool, str]:
    if not cfg.get("enabled", False):
        return False, "schedules_disabled"
    t = now.time().replace(second=0, microsecond=0)
    for entry in cfg.get("entries", []):
        if not entry.get("enabled", False):
            continue
        if entry.get("name") == "gas_block":
            if _time_in_window(t, entry["start"], entry["end"]):
                return True, f"gas_block {entry['start']}–{entry['end']}"
    return False, "no_block_active"


class DecisionEngine:
    def __init__(self, config: dict):
        self.cfg = config

    def decide(self, state: SystemState) -> DecisionResult:
        now = datetime.now()
        thresholds = self.cfg.get("thresholds", {})
        gas_on_below  = float(thresholds.get("gas_on_below_percent", 40))
        gas_off_above = float(thresholds.get("gas_off_above_percent", 45))
        safety = self.cfg.get("safety", {})

        # ── PRIORITÄT 1: Sicherheit ─────────────────────────────────────────
        if not state.eta_online:
            if safety.get("block_on_eta_error", True):
                return DecisionResult(
                    desired_gas_state=None,
                    should_send_command=False,
                    reason="ETA nicht erreichbar – kein Schaltbefehl",
                    active_rule="safety_eta_offline",
                    safety_blocked=True,
                )

        if state.puffer_percent is None:
            if safety.get("block_on_invalid_sensor", True):
                return DecisionResult(
                    desired_gas_state=None,
                    should_send_command=False,
                    reason="Pufferwert ungültig oder nicht lesbar",
                    active_rule="safety_invalid_puffer",
                    safety_blocked=True,
                )

        if (state.gas_status is not None
                and state.gas_status not in KNOWN_BURNER_STATES
                and safety.get("block_on_unknown_burner_state", False)):
            return DecisionResult(
                desired_gas_state=None,
                should_send_command=False,
                reason=f"Unbekannter Brennerstatus: {state.gas_status!r}",
                active_rule="safety_unknown_burner_state",
                safety_blocked=True,
            )

        # ── PRIORITÄT 2a: Automatik deaktiviert ─────────────────────────────
        if not state.automation_enabled:
            return DecisionResult(
                desired_gas_state=None,
                should_send_command=False,
                reason="Automatik deaktiviert",
                active_rule="automation_disabled",
                safety_blocked=False,
            )

        # ── PRIORITÄT 2b: Manueller Override ────────────────────────────────
        if state.manual_override:
            if state.manual_override_until and now > state.manual_override_until:
                logger.info("Manueller Override abgelaufen")
                state.manual_override = None
                state.manual_override_until = None
            else:
                desired = "Ein" if state.manual_override == "gas_on" else "Aus"
                needs_cmd = (state.gas_status or "Aus") != desired
                until_str = (state.manual_override_until.strftime("%H:%M")
                             if state.manual_override_until else "∞")
                return DecisionResult(
                    desired_gas_state=desired,
                    should_send_command=needs_cmd,
                    reason=f"Manueller Override: Gas {desired} (bis {until_str})",
                    active_rule="manual_override",
                    safety_blocked=False,
                )

        # ── PRIORITÄT 3: Holz aktiv ──────────────────────────────────────────
        if state.holz_aktiv:
            warn = " ⚠ Gas läuft trotzdem!" if state.gas_is_running else ""
            return DecisionResult(
                desired_gas_state=None,
                should_send_command=False,
                reason=f"Holz aktiv – ETA sperrt Gas intern{warn}",
                active_rule="wood_active_eta_internal_lock",
                safety_blocked=False,
            )

        # ── PRIORITÄT 4: Zeitsperre ──────────────────────────────────────────
        blocked, sched_reason = _is_gas_blocked_by_schedule(
            self.cfg.get("schedules", {}), now)
        if blocked:
            return DecisionResult(
                desired_gas_state=None,
                should_send_command=False,
                reason=f"Zeitsperre aktiv: {sched_reason}",
                active_rule="schedule_gas_block",
                safety_blocked=False,
            )

        # ── PRIORITÄT 5: Puffer-Hysterese ────────────────────────────────────
        puffer = state.puffer_percent  # nie None hier (oben geprüft)

        if puffer <= gas_on_below:
            needs_cmd = not state.gas_is_running
            return DecisionResult(
                desired_gas_state="Ein",
                should_send_command=needs_cmd,
                reason=(f"Puffer {puffer:.0f}% ≤ Einschaltschwelle {gas_on_below:.0f}%"
                        + (" – Gas EIN" if needs_cmd else " – Gas läuft bereits")),
                active_rule="buffer_hysteresis_on",
                safety_blocked=False,
            )

        if puffer >= gas_off_above:
            needs_cmd = state.gas_is_running
            return DecisionResult(
                desired_gas_state="Aus",
                should_send_command=needs_cmd,
                reason=(f"Puffer {puffer:.0f}% ≥ Ausschaltschwelle {gas_off_above:.0f}%"
                        + (" – Gas AUS" if needs_cmd else " – Gas steht bereits")),
                active_rule="buffer_hysteresis_off",
                safety_blocked=False,
            )

        # Hysteresebereich → letzten Zustand halten
        return DecisionResult(
            desired_gas_state=None,
            should_send_command=False,
            reason=(f"Puffer {puffer:.0f}% im Hysteresebereich "
                    f"({gas_on_below:.0f}%–{gas_off_above:.0f}%) – kein Schaltbefehl"),
            active_rule="buffer_hysteresis_hold",
            safety_blocked=False,
        )
