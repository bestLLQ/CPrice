"""SQLite persistence for CPrice tasks, products, and settings."""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from . import paths

DEFAULT_CUSTOM_KEYWORDS = [
    "定制", "客制", "私人订制", "DIY", "diy", "手绘", "改色", "刻字", "专属定制", "来图定制",
]

DEFAULT_DEEPSEEK = {
    "enabled": False,
    "api_key": "",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-flash",
    "timeout": 20,
}


def _normalize_deepseek(raw: Any) -> dict[str, Any]:
    out = dict(DEFAULT_DEEPSEEK)
    if isinstance(raw, dict):
        out["enabled"] = bool(raw.get("enabled"))
        for key in ("api_key", "base_url", "model"):
            value = str(raw.get(key) or "").strip()
            if value:
                out[key] = value
        try:
            out["timeout"] = max(5.0, min(120.0, float(raw.get("timeout") or 20)))
        except (TypeError, ValueError):
            pass
    return out


DEFAULT_SOURCING_SCORE_WEIGHTS = {
    # 综合评分权重（PRD：价差40 / 销量30 / 库存20 / 安全边际10，可调）
    "spread": 40.0,
    "sales": 30.0,
    "stock": 20.0,
    "safety": 10.0,
}


def _normalize_score_weights(raw: Any) -> dict[str, float]:
    out = dict(DEFAULT_SOURCING_SCORE_WEIGHTS)
    if isinstance(raw, dict):
        for key in out:
            try:
                out[key] = max(0.0, min(100.0, float(raw.get(key, out[key]))))
            except (TypeError, ValueError):
                pass
    total = sum(out.values())
    if total <= 0:
        return dict(DEFAULT_SOURCING_SCORE_WEIGHTS)
    return out


def _normalize_sourcing_rules(raw: Any) -> dict[str, Any]:
    from .sourcing import normalize_sourcing_rules
    return normalize_sourcing_rules(raw)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(paths.db_file()), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                brands_json TEXT NOT NULL,
                categories_json TEXT NOT NULL,
                total_steps INTEGER NOT NULL DEFAULT 0,
                done_steps INTEGER NOT NULL DEFAULT 0,
                fetched_count INTEGER NOT NULL DEFAULT 0,
                filtered_custom_count INTEGER NOT NULL DEFAULT 0,
                current_brand TEXT DEFAULT '',
                current_category TEXT DEFAULT '',
                error_msg TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                spu_id INTEGER NOT NULL,
                brand TEXT NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                article_number TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                is_custom INTEGER NOT NULL DEFAULT 0,
                custom_reason TEXT DEFAULT '',
                product_price REAL,
                sale_price REAL,
                sale_price_max REAL,
                trend_avg REAL,
                trend_min REAL,
                trend_max REAL,
                trend_change_pct REAL,
                trend_direction TEXT DEFAULT 'flat',
                trend_points_json TEXT DEFAULT '[]',
                channels_json TEXT DEFAULT '{}',
                raw_json TEXT DEFAULT '{}',
                created_at INTEGER NOT NULL,
                UNIQUE(task_id, spu_id)
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sourcing_tasks (
                id TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                keyword TEXT NOT NULL,
                status TEXT NOT NULL,
                total_spus INTEGER NOT NULL DEFAULT 0,
                done_spus INTEGER NOT NULL DEFAULT 0,
                found_rows INTEGER NOT NULL DEFAULT 0,
                current_title TEXT DEFAULT '',
                error_msg TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sourcing_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                spu_id INTEGER NOT NULL,
                sku_id INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(task_id, spu_id, sku_id)
            );
            """
        )
        try:
            conn.execute("ALTER TABLE products ADD COLUMN channels_json TEXT DEFAULT '{}'")
        except sqlite3.OperationalError:
            pass
        cur = conn.execute("SELECT value_json FROM settings WHERE key = 'config'")
        if cur.fetchone() is None:
            conn.execute(
                "INSERT INTO settings (key, value_json) VALUES (?, ?)",
                ("config", json.dumps({
                    "custom_keywords": DEFAULT_CUSTOM_KEYWORDS,
                    "request_gap_seconds": 3.0,
                    "max_pages_per_query": 2,
                    "max_products_per_query": 40,
                    "deepseek": dict(DEFAULT_DEEPSEEK),
                }, ensure_ascii=False)),
            )


def get_settings() -> dict[str, Any]:
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT value_json FROM settings WHERE key = 'config'").fetchone()
        if row:
            cfg = json.loads(row["value_json"])
            cfg["deepseek"] = _normalize_deepseek(cfg.get("deepseek"))
            cfg["sourcing_rules"] = _normalize_sourcing_rules(cfg.get("sourcing_rules"))
            cfg["sourcing_score_weights"] = _normalize_score_weights(cfg.get("sourcing_score_weights"))
            return cfg
    return {
        "custom_keywords": list(DEFAULT_CUSTOM_KEYWORDS),
        "request_gap_seconds": 3.0,
        "max_pages_per_query": 2,
        "max_products_per_query": 40,
        "deepseek": dict(DEFAULT_DEEPSEEK),
        "sourcing_rules": _normalize_sourcing_rules(None),
        "sourcing_score_weights": dict(DEFAULT_SOURCING_SCORE_WEIGHTS),
    }


def save_settings(data: dict[str, Any]) -> dict[str, Any]:
    init_db()
    cur = get_settings()
    cur.update({
        "custom_keywords": [str(x).strip() for x in (data.get("custom_keywords") or cur["custom_keywords"]) if str(x).strip()],
        "request_gap_seconds": max(0.5, float(data.get("request_gap_seconds", cur["request_gap_seconds"]))),
        "max_pages_per_query": max(1, min(20, int(data.get("max_pages_per_query", cur["max_pages_per_query"])))),
        "max_products_per_query": max(1, min(500, int(data.get("max_products_per_query", cur["max_products_per_query"])))),
    })
    if "deepseek" in data:
        cur["deepseek"] = _normalize_deepseek(data.get("deepseek"))
    if "sourcing_rules" in data:
        cur["sourcing_rules"] = _normalize_sourcing_rules(data.get("sourcing_rules"))
    if "sourcing_score_weights" in data:
        cur["sourcing_score_weights"] = _normalize_score_weights(data.get("sourcing_score_weights"))
    with _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value_json) VALUES ('config', ?)",
            (json.dumps(cur, ensure_ascii=False),),
        )
    return cur


def create_task(task_id: str, brands: list[str], categories: list[dict[str, Any]]) -> dict[str, Any]:
    init_db()
    now = int(time.time() * 1000)
    total = max(1, len(brands) * max(1, len(categories)))
    with _connect() as conn:
        conn.execute(
            """INSERT INTO tasks (id, status, brands_json, categories_json, total_steps, created_at, updated_at)
               VALUES (?, 'running', ?, ?, ?, ?, ?)""",
            (task_id, json.dumps(brands, ensure_ascii=False), json.dumps(categories, ensure_ascii=False), total, now, now),
        )
    return get_task(task_id)


def update_task(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = int(time.time() * 1000)
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [task_id]
    with _connect() as conn:
        conn.execute(f"UPDATE tasks SET {cols} WHERE id = ?", vals)


def get_task(task_id: str) -> dict[str, Any] | None:
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["brands"] = json.loads(d.pop("brands_json"))
        d["categories"] = json.loads(d.pop("categories_json"))
        return d


def upsert_product(task_id: str, item: dict[str, Any]) -> None:
    now = int(time.time() * 1000)
    with _connect() as conn:
        conn.execute(
            """INSERT INTO products (
                task_id, spu_id, brand, category, title, article_number, image_url,
                is_custom, custom_reason, product_price, sale_price, sale_price_max,
                trend_avg, trend_min, trend_max, trend_change_pct, trend_direction,
                trend_points_json, channels_json, raw_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id, spu_id) DO UPDATE SET
                title=excluded.title,
                article_number=excluded.article_number,
                image_url=excluded.image_url,
                is_custom=excluded.is_custom,
                custom_reason=excluded.custom_reason,
                product_price=excluded.product_price,
                sale_price=excluded.sale_price,
                sale_price_max=excluded.sale_price_max,
                trend_avg=excluded.trend_avg,
                trend_min=excluded.trend_min,
                trend_max=excluded.trend_max,
                trend_change_pct=excluded.trend_change_pct,
                trend_direction=excluded.trend_direction,
                trend_points_json=excluded.trend_points_json,
                channels_json=excluded.channels_json,
                raw_json=excluded.raw_json""",
            (
                task_id,
                int(item["spu_id"]),
                item.get("brand", ""),
                item.get("category", ""),
                item.get("title", ""),
                item.get("article_number", ""),
                item.get("image_url", ""),
                1 if item.get("is_custom") else 0,
                item.get("custom_reason", ""),
                item.get("product_price"),
                item.get("sale_price"),
                item.get("sale_price_max"),
                item.get("trend_avg"),
                item.get("trend_min"),
                item.get("trend_max"),
                item.get("trend_change_pct"),
                item.get("trend_direction", "flat"),
                json.dumps(item.get("trend_points") or [], ensure_ascii=False),
                json.dumps(item.get("channels") or {}, ensure_ascii=False),
                json.dumps(item.get("raw") or {}, ensure_ascii=False),
                now,
            ),
        )


def query_products(
    *,
    task_id: str | None = None,
    brand: str | None = None,
    category: str | None = None,
    include_custom: bool = False,
    search: str | None = None,
) -> list[dict[str, Any]]:
    init_db()
    clauses = []
    params: list[Any] = []
    if task_id:
        clauses.append("task_id = ?")
        params.append(task_id)
    if brand:
        clauses.append("brand = ?")
        params.append(brand)
    if category:
        clauses.append("category = ?")
        params.append(category)
    if not include_custom:
        clauses.append("is_custom = 0")
    if search:
        clauses.append("(title LIKE ? OR article_number LIKE ? OR CAST(spu_id AS TEXT) LIKE ?)")
        like = f"%{search}%"
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"SELECT * FROM products {where} ORDER BY id DESC LIMIT 1000"
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["is_custom"] = bool(d["is_custom"])
        d["trend_points"] = json.loads(d.pop("trend_points_json") or "[]")
        d["channels"] = json.loads(d.pop("channels_json", "{}") or "{}")
        d.pop("raw_json", None)
        out.append(d)
    return out


def create_sourcing_task(task_id: str, mode: str, keyword: str, total_spus: int = 0) -> dict[str, Any]:
    init_db()
    now = int(time.time() * 1000)
    with _connect() as conn:
        conn.execute(
            """INSERT INTO sourcing_tasks (id, mode, keyword, status, total_spus, created_at, updated_at)
               VALUES (?, ?, ?, 'running', ?, ?, ?)""",
            (task_id, mode, keyword, total_spus, now, now),
        )
    return get_sourcing_task(task_id)


def update_sourcing_task(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = int(time.time() * 1000)
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [task_id]
    with _connect() as conn:
        conn.execute(f"UPDATE sourcing_tasks SET {cols} WHERE id = ?", vals)


def get_sourcing_task(task_id: str) -> dict[str, Any] | None:
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM sourcing_tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None


def upsert_sourcing_item(task_id: str, item: dict[str, Any]) -> None:
    now = int(time.time() * 1000)
    with _connect() as conn:
        conn.execute(
            """INSERT INTO sourcing_items (task_id, spu_id, sku_id, payload_json, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(task_id, spu_id, sku_id) DO UPDATE SET
                   payload_json=excluded.payload_json""",
            (task_id, int(item["spu_id"]), int(item["sku_id"]), json.dumps(item, ensure_ascii=False), now),
        )


def clear_pricing_data(keep_task_id: str | None = None) -> dict[str, int]:
    """清空品牌核价历史数据（products + tasks）。

    keep_task_id 不为空时保留该任务及其商品（用于"开始新任务时清掉旧数据"）。
    """
    init_db()
    with _connect() as conn:
        if keep_task_id:
            n_items = conn.execute(
                "DELETE FROM products WHERE task_id != ?", (keep_task_id,)).rowcount
            n_tasks = conn.execute(
                "DELETE FROM tasks WHERE id != ?", (keep_task_id,)).rowcount
        else:
            n_items = conn.execute("DELETE FROM products").rowcount
            n_tasks = conn.execute("DELETE FROM tasks").rowcount
    return {"deleted_products": max(0, n_items), "deleted_tasks": max(0, n_tasks)}


def clear_sourcing_data(keep_task_id: str | None = None) -> dict[str, int]:
    """清空找货历史数据（明细 + 任务记录）。

    keep_task_id 不为空时保留该任务及其明细（用于"开始新扫描时清掉旧数据"）。
    """
    init_db()
    with _connect() as conn:
        if keep_task_id:
            n_items = conn.execute(
                "DELETE FROM sourcing_items WHERE task_id != ?", (keep_task_id,)).rowcount
            n_tasks = conn.execute(
                "DELETE FROM sourcing_tasks WHERE id != ?", (keep_task_id,)).rowcount
        else:
            n_items = conn.execute("DELETE FROM sourcing_items").rowcount
            n_tasks = conn.execute("DELETE FROM sourcing_tasks").rowcount
    return {"deleted_items": max(0, n_items), "deleted_tasks": max(0, n_tasks)}


def query_sourcing_items(task_id: str | None = None, spu_id: int | None = None) -> list[dict[str, Any]]:
    init_db()
    with _connect() as conn:
        sql = "SELECT task_id, payload_json, created_at FROM sourcing_items"
        where, params = [], []
        if task_id:
            where.append("task_id = ?")
            params.append(task_id)
        if spu_id:
            where.append("spu_id = ?")
            params.append(int(spu_id))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT 1000"
        rows = conn.execute(sql, params).fetchall()
    out = []
    for r in rows:
        item = json.loads(r["payload_json"])
        item["task_id"] = r["task_id"]
        item.setdefault("created_at", r["created_at"])
        out.append(item)
    return out
