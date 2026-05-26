from __future__ import annotations
import asyncio
import json
import logging
import logging.handlers
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import load_config, set_value as cfg_set, raw as cfg_raw
from .database import Database
from .decision_engine import DecisionEngine
from .eta_client import ETAClient
from .mqtt_client import MQTTClient
from .models import ControlRequest, ThresholdUpdate
from .scheduler import HeatingScheduler

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent.parent / "static"

_scheduler: Optional[HeatingScheduler] = None
_ws_connections: set[WebSocket] = set()
_event_loop: Optional[asyncio.AbstractEventLoop] = None


def _setup_logging(cfg: dict):
    log_cfg = cfg.get("logging", {})
    level   = getattr(logging, log_cfg.get("level", "INFO"), logging.INFO)
    log_file = log_cfg.get("file", "/var/log/eta-heating/eta-heating.log")
    Path(log_file).parent.mkdir(parents=True, exist_ok=True)

    fmt = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        fh = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=log_cfg.get("max_bytes", 10 * 1024 * 1024),
            backupCount=log_cfg.get("backup_count", 5),
            encoding="utf-8",
        )
        handlers.append(fh)
    except Exception as e:
        print(f"Logdatei nicht schreibbar ({log_file}): {e}")

    logging.basicConfig(level=level, format=fmt, handlers=handlers, force=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _scheduler, _event_loop
    _event_loop = asyncio.get_running_loop()

    config = load_config()
    _setup_logging(config)
    logger.info("eta-heating startet")

    eta    = ETAClient(host=config["eta"]["host"],
                       port=config["eta"].get("port", 8080),
                       timeout=config["eta"].get("timeout", 10))
    db     = Database(config["database"]["path"])
    mqtt   = MQTTClient(host=config["mqtt"]["host"],
                      port=config["mqtt"].get("port", 1883),
                      username=config["mqtt"].get("username", ""),
                      password=config["mqtt"].get("password", ""),
                      client_id=config["mqtt"].get("client_id", "eta-heating"),
                      discovery_prefix=config["mqtt"].get("discovery_prefix", "homeassistant"))
    engine = DecisionEngine(config)

    _scheduler = HeatingScheduler(eta, db, mqtt, engine, config)

    mqtt.connect()

    async def _broadcast(state_dict: dict):
        if not _ws_connections:
            return
        msg  = json.dumps({"type": "state", "data": state_dict})
        dead = set()
        for ws in list(_ws_connections):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.add(ws)
        _ws_connections.difference_update(dead)

    def _on_state(d: dict):
        if _event_loop and not _event_loop.is_closed():
            asyncio.run_coroutine_threadsafe(_broadcast(d), _event_loop)

    _scheduler.add_ws_callback(_on_state)
    _scheduler.start()

    logger.info("eta-heating bereit – Dashboard: http://0.0.0.0:%d",
                config.get("server", {}).get("port", 8000))
    yield

    logger.info("eta-heating fährt herunter")
    _scheduler.stop()
    mqtt.disconnect()


app = FastAPI(title="ETA Heizungssteuerung", version="1.0.0", lifespan=lifespan)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ── Seiten ────────────────────────────────────────────────────────────────────

@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


# ── API ───────────────────────────────────────────────────────────────────────

@app.get("/api/state")
async def get_state():
    return _scheduler.state.to_dict()


@app.get("/api/history")
async def get_history(hours: int = 24):
    return _scheduler.db.get_readings(hours)


@app.get("/api/events")
async def get_events(limit: int = 200):
    return _scheduler.db.get_events(limit)


@app.get("/api/errors")
async def get_errors():
    return _scheduler.db.get_eta_errors()


@app.get("/api/config")
async def get_config():
    cfg = cfg_raw()
    return {
        "thresholds": cfg.get("thresholds", {}),
        "schedules":  cfg.get("schedules", {}),
        "automation": cfg.get("automation", {}),
    }


@app.post("/api/control")
async def control(req: ControlRequest):
    s = _scheduler
    a = req.action

    if a == "automation_on":
        s.state.automation_enabled = True
        s.db.insert_event("automation_changed", "ein via API")
        s._broadcast()
    elif a == "automation_off":
        s.state.automation_enabled = False
        s.db.insert_event("automation_changed", "aus via API")
        s._broadcast()
    elif a == "gas_on":
        ok = s.set_gas(True, reason="API gas_on")
        return {"success": ok, "action": a}
    elif a == "gas_off":
        ok = s.set_gas(False, reason="API gas_off")
        return {"success": ok, "action": a}
    elif a == "test_mode_on":
        s.state.test_mode = True
        s.db.insert_event("test_mode", "ein")
        s._broadcast()
    elif a == "test_mode_off":
        s.state.test_mode = False
        s.db.insert_event("test_mode", "aus")
        s._broadcast()
    elif a == "refresh":
        s.force_poll()
        return {"success": True, "action": a}
    elif a == "override_gas_on":
        dur = req.duration_minutes or 60
        s._cmd_override({"mode": "gas_on", "duration_minutes": dur})
    elif a == "override_gas_off":
        dur = req.duration_minutes or 60
        s._cmd_override({"mode": "gas_off", "duration_minutes": dur})
    elif a == "clear_override":
        s.state.manual_override       = None
        s.state.manual_override_until = None
        s.db.insert_event("manual_override", "gelöscht via API")
        s._broadcast()
    elif a == "ha_discovery":
        s.mqtt.publish_ha_discovery()
    else:
        raise HTTPException(status_code=400, detail=f"Unbekannte Aktion: {a!r}")

    return {"success": True, "action": a}


@app.post("/api/thresholds")
async def set_thresholds(req: ThresholdUpdate):
    on_v  = req.gas_on_below_percent
    off_v = req.gas_off_above_percent
    if on_v >= off_v:
        raise HTTPException(400, "gas_on_below muss kleiner als gas_off_above sein")
    cfg_set("thresholds.gas_on_below_percent",  on_v)
    cfg_set("thresholds.gas_off_above_percent", off_v)
    _scheduler.engine.cfg = cfg_raw()
    _scheduler.db.insert_event("thresholds_changed", f"on={on_v}% off={off_v}%")
    _scheduler.mqtt.publish_thresholds(on_v, off_v)
    return {"success": True, "gas_on_below_percent": on_v, "gas_off_above_percent": off_v}


# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    _ws_connections.add(ws)
    try:
        # Initialer State
        await ws.send_text(json.dumps({
            "type": "state",
            "data": _scheduler.state.to_dict(),
        }))
        while True:
            # Ping-Pong um Verbindung offen zu halten
            data = await ws.receive_text()
            if data == "ping":
                await ws.send_text("pong")
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        _ws_connections.discard(ws)
