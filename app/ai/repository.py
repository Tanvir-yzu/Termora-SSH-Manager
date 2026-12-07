"""SQLite persistence for AI provider configurations, model cache and request statistics.

No secrets are stored here: only credential *references*. The request log keeps metadata only
(provider, model, tokens, latency, status) — never prompts or responses.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.ai.errors import AIError, AIErrorKind
from app.ai.models import ModelInfo, ProviderConfig
from app.database.db import Database, now_iso

_COLUMNS = ("uid", "name", "provider_type", "model_id", "base_url", "credential_ref", "headers_ref",
            "has_custom_headers", "timeout", "is_enabled", "is_default", "is_fallback", "allow_private_network",
            "max_output_tokens", "temperature", "input_price_per_mtok", "output_price_per_mtok")
_BOOL = {"has_custom_headers", "is_enabled", "is_default", "is_fallback", "allow_private_network"}


def _row_to_config(row: Any) -> ProviderConfig:
    data = {k: row[k] for k in row.keys() if k not in ("credential_ref", "headers_ref")}
    for k in _BOOL:
        data[k] = bool(data[k])
    return ProviderConfig(**data)


class AIProviderRepository:
    def __init__(self, db: Database):
        self.db = db

    # -- configurations ----------------------------------------------------------------------------------
    def _values(self, c: ProviderConfig) -> list[Any]:
        return [c.uid, c.name.strip(), c.provider_type, c.model_id.strip(), c.base_url.strip(), c.credential_ref,
                c.headers_ref, int(c.has_custom_headers), int(c.timeout), int(c.is_enabled), 0, 0,
                int(c.allow_private_network), int(c.max_output_tokens), c.temperature, c.input_price_per_mtok,
                c.output_price_per_mtok]

    def create(self, c: ProviderConfig) -> ProviderConfig:
        if self.get_by_name(c.name.strip()):
            raise AIError(f"A configuration named “{c.name.strip()}” already exists.", AIErrorKind.INVALID_CONFIG)
        ts = now_iso()
        with self.db.transaction():
            cur = self.db.execute(
                f"INSERT INTO ai_provider_configs ({', '.join(_COLUMNS)}, created_at, updated_at) "
                f"VALUES ({', '.join('?' for _ in _COLUMNS)}, ?, ?)", [*self._values(c), ts, ts])
            new_id = int(cur.lastrowid)
            if c.is_default or self.count() == 1:
                self._set_flag(new_id, "is_default")
            if c.is_fallback:
                self._set_flag(new_id, "is_fallback")
        return self.get(new_id)  # type: ignore[return-value]

    def update(self, c: ProviderConfig) -> ProviderConfig:
        if c.id is None:
            raise ValueError("config has no id")
        other = self.get_by_name(c.name.strip())
        if other and other.id != c.id:
            raise AIError(f"A configuration named “{c.name.strip()}” already exists.", AIErrorKind.INVALID_CONFIG)
        cols = [x for x in _COLUMNS if x not in ("uid", "is_default", "is_fallback")]
        vals = dict(zip(_COLUMNS, self._values(c)))
        with self.db.transaction():
            self.db.execute(f"UPDATE ai_provider_configs SET {', '.join(f'{x} = ?' for x in cols)}, updated_at = ? "
                            "WHERE id = ?", [*(vals[x] for x in cols), now_iso(), c.id])
            if c.is_default:
                self._set_flag(c.id, "is_default")
            elif self._flag_id("is_default") == c.id:
                self.db.execute("UPDATE ai_provider_configs SET is_default = 0 WHERE id = ?", (c.id,))
            if c.is_fallback:
                self._set_flag(c.id, "is_fallback")
            elif self._flag_id("is_fallback") == c.id:
                self.db.execute("UPDATE ai_provider_configs SET is_fallback = 0 WHERE id = ?", (c.id,))
        return self.get(c.id)  # type: ignore[return-value]

    def delete(self, config_id: int) -> None:
        with self.db.transaction():
            was_default = self._flag_id("is_default") == config_id
            self.db.execute("DELETE FROM ai_provider_configs WHERE id = ?", (config_id,))
            if was_default:   # promote the first enabled configuration, if any
                row = self.db.query_one("SELECT id FROM ai_provider_configs WHERE is_enabled = 1 ORDER BY name LIMIT 1")
                if row:
                    self._set_flag(int(row[0]), "is_default")

    def get(self, config_id: int) -> ProviderConfig | None:
        row = self.db.query_one("SELECT * FROM ai_provider_configs WHERE id = ?", (config_id,))
        return _row_to_config(row) if row else None

    def get_by_name(self, name: str) -> ProviderConfig | None:
        row = self.db.query_one("SELECT * FROM ai_provider_configs WHERE name = ?", (name,))
        return _row_to_config(row) if row else None

    def list(self, enabled_only: bool = False) -> list[ProviderConfig]:
        sql = "SELECT * FROM ai_provider_configs" + (" WHERE is_enabled = 1" if enabled_only else "")
        return [_row_to_config(r) for r in self.db.query(sql + " ORDER BY is_default DESC, name COLLATE NOCASE")]

    def count(self) -> int:
        return int(self.db.query_one("SELECT COUNT(*) FROM ai_provider_configs")[0])

    def _flag_id(self, flag: str) -> int | None:
        row = self.db.query_one(f"SELECT id FROM ai_provider_configs WHERE {flag} = 1")
        return int(row[0]) if row else None

    def _set_flag(self, config_id: int, flag: str) -> None:
        assert flag in ("is_default", "is_fallback")
        self.db.execute(f"UPDATE ai_provider_configs SET {flag} = 0 WHERE {flag} = 1 AND id != ?", (config_id,))
        self.db.execute(f"UPDATE ai_provider_configs SET {flag} = 1 WHERE id = ?", (config_id,))

    def set_default(self, config_id: int) -> None:
        with self.db.transaction():
            if self.get(config_id) is None:
                raise AIError("That configuration no longer exists.", AIErrorKind.INVALID_CONFIG)
            self._set_flag(config_id, "is_default")
            self.db.execute("UPDATE ai_provider_configs SET is_fallback = 0 WHERE id = ?", (config_id,))

    def set_fallback(self, config_id: int | None) -> None:
        with self.db.transaction():
            if config_id is None:
                self.db.execute("UPDATE ai_provider_configs SET is_fallback = 0 WHERE is_fallback = 1")
                return
            if self._flag_id("is_default") == config_id:
                raise AIError("The default provider cannot also be its own fallback.", AIErrorKind.INVALID_CONFIG)
            self._set_flag(config_id, "is_fallback")

    def set_enabled(self, config_id: int, enabled: bool) -> None:
        self.db.execute("UPDATE ai_provider_configs SET is_enabled = ?, updated_at = ? WHERE id = ?",
                        (int(enabled), now_iso(), config_id))

    def default(self) -> ProviderConfig | None:
        row = self.db.query_one("SELECT * FROM ai_provider_configs WHERE is_default = 1")
        return _row_to_config(row) if row else None

    def fallback(self) -> ProviderConfig | None:
        row = self.db.query_one("SELECT * FROM ai_provider_configs WHERE is_fallback = 1")
        return _row_to_config(row) if row else None

    def record_test(self, config_id: int, status: str, message: str, latency_ms: float | None, ok: bool) -> None:
        ts = now_iso()
        self.db.execute(
            "UPDATE ai_provider_configs SET last_connection_status = ?, last_connection_message = ?, "
            "last_latency_ms = ?, last_tested_at = ?, last_connected_at = CASE WHEN ? THEN ? ELSE last_connected_at END "
            "WHERE id = ?", (status, message[:500], latency_ms, ts, int(ok), ts, config_id))

    def set_model(self, config_id: int, model_id: str) -> None:
        self.db.execute("UPDATE ai_provider_configs SET model_id = ?, updated_at = ? WHERE id = ?",
                        (model_id.strip(), now_iso(), config_id))

    # -- model cache ---------------------------------------------------------------------------------------
    def save_models(self, config_id: int, models: list[ModelInfo]) -> None:
        ts = now_iso()
        with self.db.transaction():
            self.db.execute("DELETE FROM ai_model_cache WHERE config_id = ?", (config_id,))
            for m in models:
                self.db.execute(
                    "INSERT OR REPLACE INTO ai_model_cache (config_id, model_id, display_name, context_length, "
                    "input_price_per_mtok, output_price_per_mtok, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (config_id, m.id, m.display_name, m.context_length, m.input_price_per_mtok,
                     m.output_price_per_mtok, ts))

    def cached_models(self, config_id: int) -> list[ModelInfo]:
        rows = self.db.query("SELECT * FROM ai_model_cache WHERE config_id = ? ORDER BY model_id", (config_id,))
        return [ModelInfo(r["model_id"], r["display_name"], r["context_length"], r["input_price_per_mtok"],
                          r["output_price_per_mtok"]) for r in rows]

    def cached_model(self, config_id: int, model_id: str) -> ModelInfo | None:
        r = self.db.query_one("SELECT * FROM ai_model_cache WHERE config_id = ? AND model_id = ?", (config_id, model_id))
        return ModelInfo(r["model_id"], r["display_name"], r["context_length"], r["input_price_per_mtok"],
                         r["output_price_per_mtok"]) if r else None

    def models_fetched_at(self, config_id: int) -> str | None:
        r = self.db.query_one("SELECT MAX(fetched_at) FROM ai_model_cache WHERE config_id = ?", (config_id,))
        return r[0] if r else None

    # -- request log / usage -------------------------------------------------------------------------------
    def log_request(self, **fields: Any) -> None:
        cols = ("request_id", "config_id", "config_name", "provider_type", "model_id", "task", "status",
                "error_kind", "input_tokens", "output_tokens", "total_tokens", "reported_cost", "estimated_cost",
                "latency_ms", "fallback_from", "attempts")
        vals = [fields.get(c) for c in cols]
        for i, c in enumerate(cols):
            if vals[i] is None and c in ("model_id", "task", "error_kind", "fallback_from"):
                vals[i] = ""
            if vals[i] is None and c == "attempts":
                vals[i] = 1
        self.db.execute(f"INSERT INTO ai_request_log ({', '.join(cols)}, created_at) "
                        f"VALUES ({', '.join('?' for _ in cols)}, ?)", [*vals, now_iso()])

    def usage_summary(self, days: int | None = 30) -> list[dict[str, Any]]:
        where, params = "", []
        if days:
            where = "WHERE created_at >= ?"
            params.append((datetime.now() - timedelta(days=days)).isoformat(timespec="seconds"))
        rows = self.db.query(
            "SELECT config_name, provider_type, model_id, COUNT(*) AS requests, "
            "SUM(CASE WHEN status = 'ok' THEN 0 ELSE 1 END) AS errors, "
            "SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, SUM(total_tokens) AS total_tokens, "
            "COUNT(input_tokens) AS with_usage, SUM(reported_cost) AS reported_cost, "
            "SUM(estimated_cost) AS estimated_cost, AVG(latency_ms) AS avg_latency_ms, "
            "SUM(CASE WHEN fallback_from != '' THEN 1 ELSE 0 END) AS fallbacks "
            f"FROM ai_request_log {where} GROUP BY config_name, provider_type, model_id "
            "ORDER BY requests DESC", params)
        return [dict(r) for r in rows]

    def recent_requests(self, limit: int = 200) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query("SELECT * FROM ai_request_log ORDER BY id DESC LIMIT ?", (limit,))]

    def clear_usage(self) -> None:
        self.db.execute("DELETE FROM ai_request_log")

    def prune(self, days: int) -> None:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        self.db.execute("DELETE FROM ai_request_log WHERE created_at < ?", (cutoff,))
