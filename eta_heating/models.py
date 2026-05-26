from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from pydantic import BaseModel


@dataclass
class SystemState:
    timestamp: datetime = field(default_factory=datetime.now)
    eta_online: bool = False
    mqtt_online: bool = False

    # Kessel / Holzvergaser
    kessel_status: Optional[str] = None       # "Bereit", "Heizt", "Glutabbrand", ...
    kessel_leistung_kw: Optional[float] = None
    kessel_angeforderte_temp: Optional[float] = None
    abgasgeblaese_rpm: Optional[int] = None
    holz_aktiv: bool = False

    # Puffer
    puffer_percent: Optional[float] = None
    puffer_status: Optional[str] = None       # "Geladen", "Leer", ...

    # Bosch Gasbrenner
    gas_status: Optional[str] = None          # "Aus", "Ein", "Bereit", ...
    gas_is_running: bool = False
    bosch_brenner_temp: Optional[float] = None
    bosch_speicher_temp: Optional[float] = None
    bosch_volllaststunden_h: Optional[float] = None

    # Außentemperatur
    outdoor_temp: Optional[float] = None

    # Warmwasser
    warmwasser_temp: Optional[float] = None

    # Steuerung
    automation_enabled: bool = False
    test_mode: bool = True
    manual_override: Optional[str] = None     # "gas_on" | "gas_off" | None
    manual_override_until: Optional[datetime] = None

    # Letzte Entscheidung / Befehl
    last_decision: Optional[dict] = None
    last_command: Optional[str] = None
    last_command_time: Optional[datetime] = None
    last_eta_response: Optional[str] = None

    # Fehler
    error: Optional[str] = None
    active_errors: list = field(default_factory=list)

    def to_dict(self) -> dict:
        result = {}
        for f in self.__dataclass_fields__:
            v = getattr(self, f)
            if isinstance(v, datetime):
                result[f] = v.isoformat()
            elif f == "active_errors":
                result[f] = v[:10]  # max 10 für WebSocket
            else:
                result[f] = v
        return result


@dataclass
class DecisionResult:
    desired_gas_state: Optional[str]   # "Ein" | "Aus" | None
    should_send_command: bool
    reason: str
    active_rule: str
    safety_blocked: bool

    def to_dict(self) -> dict:
        return {
            "desired_gas_state": self.desired_gas_state,
            "should_send_command": self.should_send_command,
            "reason": self.reason,
            "active_rule": self.active_rule,
            "safety_blocked": self.safety_blocked,
        }


class ControlRequest(BaseModel):
    action: str
    value: Optional[str] = None
    duration_minutes: Optional[int] = None


class ThresholdUpdate(BaseModel):
    gas_on_below_percent: float
    gas_off_above_percent: float
