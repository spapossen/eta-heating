"""ETA REST API Client.

Lesen:  GET  http://{host}:{port}/user/var{uri}
Schreiben: POST http://{host}:{port}/user/var{uri}
           Content-Type: application/x-www-form-urlencoded
           Body: value=XXXX
"""
from __future__ import annotations
import logging
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Optional

logger = logging.getLogger(__name__)

NS = "http://www.eta.co.at/rest/v1"


class EP:
    """Bekannte ETA-Endpunkt-URIs aus endpunkte.txt."""

    # Puffer
    PUFFER_LADEZUSTAND  = "/120/10251/0/0/12528"    # % (r)
    PUFFER_STATUS       = "/120/10251/0/0/12207"    # "Geladen"/"Leer" (r)

    # Kessel / Holzvergaser
    KESSEL_STATUS            = "/48/10391/0/0/12000"  # "Bereit"/"Heizt"/... (r)
    KESSEL_LEISTUNG          = "/48/10391/0/0/12077"  # kW (r)
    KESSEL_ANGEFORDERTE_TEMP = "/48/10391/0/0/12006"  # °C (r)
    ABGASGEBLAESE_RPM        = "/48/10391/0/0/12165"  # U/min (r)
    KESSEL_VOLLLASTSTUNDEN   = "/48/10391/0/0/12153"  # s (r)

    # Bosch Gasbrenner
    BOSCH_BRENNER_STATUS  = "/120/10281/0/0/12289"   # "Aus"/"Ein"/... (r)
    BOSCH_EIN_AUS         = "/120/10281/0/0/12080"   # rw: 1802=Aus 1803=Ein
    BOSCH_BRENNER_TEMP    = "/120/10281/0/0/12361"   # °C (r)
    BOSCH_SPEICHER_TEMP   = "/120/10281/0/0/12491"   # °C (r)
    BOSCH_VOLLLASTSTUNDEN = "/120/10281/0/0/12153"   # s (r)
    BOSCH_ANGEFORDERTE_TEMP = "/120/10281/0/0/12006" # °C (r)

    # Außentemperatur
    AUSSENTEMPERATUR = "/120/10101/0/0/12197"   # °C (r)

    # Warmwasser (FWM)
    WW_IST  = "/72/10531/0/0/12291"   # °C (r)
    WW_SOLL = "/72/10531/0/0/12293"   # °C (rw)

    # Steuerwerte für Bosch Ein/Aus Taste
    GAS_AUS_VALUE = 1802
    GAS_EIN_VALUE = 1803


class VarValue:
    def __init__(self, uri: str, str_value: str, raw_value: Optional[str],
                 unit: str, scale_factor: float):
        self.uri = uri
        self.str_value = str_value.strip() if str_value else ""
        self.raw_value = raw_value
        self.unit = unit
        self.scale_factor = scale_factor or 1.0

    @property
    def float_value(self) -> Optional[float]:
        if self.raw_value is None:
            return None
        try:
            return float(self.raw_value) / self.scale_factor
        except (ValueError, ZeroDivisionError):
            return None

    @property
    def int_value(self) -> Optional[int]:
        fv = self.float_value
        return int(fv) if fv is not None else None

    def __repr__(self) -> str:
        return f"VarValue({self.uri!r}, {self.str_value!r}, {self.float_value})"


class ETAClient:
    def __init__(self, host: str, port: int = 8080, timeout: int = 10):
        self.base_url = f"http://{host}:{port}"
        self.timeout = timeout

    def _get_xml(self, path: str) -> Optional[ET.Element]:
        url = f"{self.base_url}{path}"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                return ET.fromstring(resp.read())
        except urllib.error.URLError as e:
            logger.debug("GET %s → %s", url, e)
            return None
        except ET.ParseError as e:
            logger.warning("XML parse error %s: %s", url, e)
            return None
        except OSError as e:
            logger.debug("GET %s → %s", url, e)
            return None

    def get_var(self, uri: str) -> Optional[VarValue]:
        root = self._get_xml(f"/user/var{uri}")
        if root is None:
            return None
        val = root.find(f"{{{NS}}}value")
        if val is None:
            return None
        return VarValue(
            uri=uri,
            str_value=val.get("strValue", "") or val.text or "",
            raw_value=val.text,
            unit=val.get("unit", ""),
            scale_factor=float(val.get("scaleFactor") or 1),
        )

    def get_api_version(self) -> Optional[str]:
        root = self._get_xml("/user/api")
        if root is None:
            return None
        api = root.find(f"{{{NS}}}api")
        return api.get("version") if api is not None else "unknown"

    def set_var(self, uri: str, value: int) -> tuple[bool, str]:
        """Sendet POST-Befehl. Gibt (success, response_text) zurück."""
        url = f"{self.base_url}/user/var{uri}"
        data = urllib.parse.urlencode({"value": value}).encode()
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode(errors="replace")
                logger.info("POST %s value=%s → HTTP %s", uri, value, resp.status)
                return resp.status == 200, body
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            logger.error("POST %s value=%s → HTTP %s: %s", uri, value, e.code, body)
            return False, body
        except (urllib.error.URLError, OSError) as e:
            logger.error("POST %s failed: %s", uri, e)
            return False, str(e)

    def set_gas(self, enable: bool, test_mode: bool = True) -> tuple[bool, str]:
        """Schaltet Bosch Gasbrenner Ein oder Aus.

        Vor dem Schreiben wird der aktuelle Zustand geprüft.
        Im Testmodus wird kein POST gesendet.
        """
        target_str = "Ein" if enable else "Aus"
        target_value = EP.GAS_EIN_VALUE if enable else EP.GAS_AUS_VALUE

        # Aktuellen Zustand lesen
        current = self.get_var(EP.BOSCH_EIN_AUS)
        if current and current.str_value == target_str:
            msg = f"Gas bereits {target_str} – kein Befehl nötig"
            logger.info(msg)
            return True, msg

        if test_mode:
            msg = f"[TESTMODUS] Würde senden: Gas {target_str} (value={target_value})"
            logger.info(msg)
            return True, msg

        logger.info("Sende Gas %s (value=%d) an %s", target_str, target_value, EP.BOSCH_EIN_AUS)
        return self.set_var(EP.BOSCH_EIN_AUS, target_value)

    def get_errors(self) -> list[dict]:
        root = self._get_xml("/user/errors")
        if root is None:
            return []
        errors_el = root.find(f"{{{NS}}}errors")
        if errors_el is None:
            return []
        result = []
        for fub in errors_el.findall(f"{{{NS}}}fub"):
            for err in fub.findall(f"{{{NS}}}error"):
                result.append({
                    "fub_uri": fub.get("uri", ""),
                    "fub_name": fub.get("name", ""),
                    "msg": err.get("msg", ""),
                    "priority": err.get("priority", ""),
                    "time": err.get("time", ""),
                    "description": (err.text or "").strip(),
                })
        return result
