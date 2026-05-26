from __future__ import annotations
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._init()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self):
        with self._conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS readings (
                    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts                   TEXT NOT NULL,
                    puffer_percent       REAL,
                    kessel_status        TEXT,
                    kessel_leistung_kw   REAL,
                    holz_aktiv           INTEGER,
                    gas_status           TEXT,
                    gas_running          INTEGER,
                    outdoor_temp         REAL,
                    bosch_brenner_temp   REAL,
                    bosch_speicher_temp  REAL,
                    warmwasser_temp      REAL,
                    automation_enabled   INTEGER,
                    test_mode            INTEGER,
                    active_rule          TEXT,
                    decision_reason      TEXT
                );

                CREATE TABLE IF NOT EXISTS events (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts          TEXT NOT NULL,
                    event_type  TEXT NOT NULL,
                    description TEXT,
                    rule        TEXT,
                    success     INTEGER DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS eta_errors (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts          TEXT NOT NULL,
                    fub_uri     TEXT,
                    fub_name    TEXT,
                    msg         TEXT,
                    priority    TEXT,
                    error_time  TEXT,
                    description TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_readings_ts ON readings(ts);
                CREATE INDEX IF NOT EXISTS idx_events_ts   ON events(ts);
            """)

    def _ts(self) -> str:
        return datetime.now().isoformat(timespec="seconds")

    def insert_reading(self, state) -> None:
        d = state.last_decision or {}
        try:
            with self._conn() as c:
                c.execute("""
                    INSERT INTO readings (ts, puffer_percent, kessel_status,
                        kessel_leistung_kw, holz_aktiv, gas_status, gas_running,
                        outdoor_temp, bosch_brenner_temp, bosch_speicher_temp,
                        warmwasser_temp, automation_enabled, test_mode,
                        active_rule, decision_reason)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    self._ts(),
                    state.puffer_percent,
                    state.kessel_status,
                    state.kessel_leistung_kw,
                    int(state.holz_aktiv),
                    state.gas_status,
                    int(state.gas_is_running),
                    state.outdoor_temp,
                    state.bosch_brenner_temp,
                    state.bosch_speicher_temp,
                    state.warmwasser_temp,
                    int(state.automation_enabled),
                    int(state.test_mode),
                    d.get("active_rule"),
                    d.get("reason"),
                ))
        except Exception as e:
            logger.error("insert_reading: %s", e)

    def insert_event(self, event_type: str, description: str = "",
                     rule: str = "", success: bool = True) -> None:
        try:
            with self._conn() as c:
                c.execute("""
                    INSERT INTO events (ts, event_type, description, rule, success)
                    VALUES (?,?,?,?,?)
                """, (self._ts(), event_type, description, rule, int(success)))
        except Exception as e:
            logger.error("insert_event: %s", e)

    def insert_eta_errors(self, errors: list[dict]) -> None:
        ts = self._ts()
        try:
            with self._conn() as c:
                for err in errors:
                    c.execute("""
                        INSERT INTO eta_errors
                            (ts, fub_uri, fub_name, msg, priority, error_time, description)
                        VALUES (?,?,?,?,?,?,?)
                    """, (ts, err.get("fub_uri"), err.get("fub_name"),
                          err.get("msg"), err.get("priority"),
                          err.get("time"), err.get("description")))
        except Exception as e:
            logger.error("insert_eta_errors: %s", e)

    def get_readings(self, hours: int = 24) -> list[dict]:
        try:
            with self._conn() as c:
                rows = c.execute("""
                    SELECT * FROM readings
                    WHERE ts >= datetime('now', ?)
                    ORDER BY ts ASC
                """, (f"-{hours} hours",)).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error("get_readings: %s", e)
            return []

    def get_events(self, limit: int = 200) -> list[dict]:
        try:
            with self._conn() as c:
                rows = c.execute("""
                    SELECT * FROM events ORDER BY ts DESC LIMIT ?
                """, (limit,)).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error("get_events: %s", e)
            return []

    def get_eta_errors(self, limit: int = 50) -> list[dict]:
        try:
            with self._conn() as c:
                rows = c.execute("""
                    SELECT * FROM eta_errors ORDER BY ts DESC LIMIT ?
                """, (limit,)).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error("get_eta_errors: %s", e)
            return []
