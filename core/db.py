"""MySQL 访问层。

- 每个线程一个连接（pymysql 的连接不能跨线程共用），空闲被服务端断开时自动重连
- 全部使用参数化查询，避免 SQL 注入
- 可选数据库使用根目录 settings.json 的 database 字段。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

try:
    import pymysql
    from pymysql.cursors import DictCursor
except ImportError:  # pragma: no cover - optional legacy MySQL backend
    pymysql = None
    DictCursor = None


def is_available() -> bool:
    """是否已安装可选依赖 PyMySQL。"""
    return pymysql is not None

BASE_DIR = Path(__file__).resolve().parent
SETTINGS = BASE_DIR.parent / "settings.json"

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 3306,
    "user": "myagent",
    "password": "",
    "database": "myagent",
    "charset": "utf8mb4",
}

_local = threading.local()
_cfg_lock = threading.Lock()
_cfg: dict | None = None


class DbError(RuntimeError):
    pass


def config(reload: bool = False) -> dict:
    """可选后端，仅显式配置时读取。"""
    global _cfg
    with _cfg_lock:
        if _cfg is not None and not reload:
            return _cfg
        cfg = dict(DEFAULTS)
        # 配置层负责解析和保护整个设置文件。
        if SETTINGS.exists():
            from butler.preferences import read_settings
            raw = read_settings(SETTINGS).get("database", {})
            if isinstance(raw, dict):
                cfg.update({k: v for k, v in raw.items() if v is not None})
        _cfg = cfg
        return cfg


def save_config(values: dict) -> None:
    global _cfg
    cfg = config()
    cfg.update(values)
    from butler.preferences import update_settings
    update_settings({"database": cfg}, SETTINGS)
    with _cfg_lock:
        _cfg = cfg


def connect():
    """新建一个连接（不缓存）。"""
    if pymysql is None:
        raise DbError("未安装可选依赖 PyMySQL（单机/SQLite 模式无需 MySQL）")
    cfg = config()
    return pymysql.connect(
        host=cfg["host"], port=int(cfg["port"]), user=cfg["user"],
        password=cfg["password"], database=cfg["database"], charset=cfg["charset"],
        cursorclass=DictCursor, autocommit=True, connect_timeout=8,
        read_timeout=30, write_timeout=30,
    )


def _conn():
    """当前线程的连接，失效就重建。"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        _local.conn = connect()
        return _local.conn
    try:
        conn.ping(reconnect=True)
    except Exception:  # noqa: BLE001
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        _local.conn = connect()
    return _local.conn


def query(sql: str, params=None) -> list:
    with _conn().cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def query_one(sql: str, params=None):
    with _conn().cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchone()


def execute(sql: str, params=None) -> int:
    with _conn().cursor() as cur:
        cur.execute(sql, params or ())
        return cur.rowcount


def insert(sql: str, params=None) -> int:
    """插入并返回自增主键。"""
    with _conn().cursor() as cur:
        cur.execute(sql, params or ())
        return cur.lastrowid


def transaction():
    """with db.transaction() as cur: ... —— 出错自动回滚。"""
    return _Transaction()


class _Transaction:
    def __enter__(self):
        self.conn = _conn()
        self.conn.begin()
        self.cur = self.conn.cursor()
        return self.cur

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            try:
                self.cur.close()
            except Exception:  # noqa: BLE001
                pass
        return False


TABLES = [
    """CREATE TABLE IF NOT EXISTS users (
        id            INT UNSIGNED NOT NULL AUTO_INCREMENT,
        account       VARCHAR(64)  NOT NULL,
        password_hash VARCHAR(255) NOT NULL,
        role          ENUM('normal','special','admin') NOT NULL DEFAULT 'normal',
        status        ENUM('pending','active','rejected','disabled') NOT NULL DEFAULT 'active',
        identity_code VARCHAR(64)  NULL,
        nickname      VARCHAR(64)  NULL,
        nickname_set  TINYINT(1)   NOT NULL DEFAULT 0,
        greeted       TINYINT(1)   NOT NULL DEFAULT 0,
        persona_override MEDIUMTEXT NULL,
        persona_label VARCHAR(64)  NULL,
        created_at    DATETIME     NOT NULL,
        updated_at    DATETIME     NOT NULL,
        last_login_at DATETIME     NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_account (account),
        KEY idx_role_status (role, status)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS identities (
        code        VARCHAR(64)  NOT NULL,
        label       VARCHAR(64)  NOT NULL,
        description VARCHAR(255) NULL,
        sort_order  INT          NOT NULL DEFAULT 0,
        enabled     TINYINT(1)   NOT NULL DEFAULT 1,
        PRIMARY KEY (code)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS applications (
        id            INT UNSIGNED NOT NULL AUTO_INCREMENT,
        user_id       INT UNSIGNED NOT NULL,
        kind          ENUM('special') NOT NULL DEFAULT 'special',
        identity_code VARCHAR(64)  NOT NULL,
        status        ENUM('pending','approved','rejected') NOT NULL DEFAULT 'pending',
        note          VARCHAR(255) NULL,
        review_note   VARCHAR(255) NULL,
        reviewed_by   INT UNSIGNED NULL,
        reviewed_at   DATETIME     NULL,
        created_at    DATETIME     NOT NULL,
        PRIMARY KEY (id),
        KEY idx_status (status, created_at),
        KEY idx_user (user_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS auth_sessions (
        token_hash   CHAR(64)     NOT NULL,
        user_id      INT UNSIGNED NOT NULL,
        csrf         VARCHAR(64)  NULL,
        created_at   DATETIME     NOT NULL,
        expires_at   DATETIME     NOT NULL,
        last_seen_at DATETIME     NOT NULL,
        ip           VARCHAR(64)  NULL,
        user_agent   VARCHAR(255) NULL,
        PRIMARY KEY (token_hash),
        KEY idx_user (user_id),
        KEY idx_expires (expires_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS login_attempts (
        id      BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        account VARCHAR(64) NULL,
        ip      VARCHAR(64) NULL,
        success TINYINT(1)  NOT NULL,
        at      DATETIME    NOT NULL,
        PRIMARY KEY (id),
        KEY idx_ip_at (ip, at),
        KEY idx_account_at (account, at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS chat_sessions (
        id            VARCHAR(48)  NOT NULL,
        user_id       INT UNSIGNED NOT NULL,
        title         VARCHAR(120) NOT NULL DEFAULT '',
        message_count INT          NOT NULL DEFAULT 0,
        tokens_in     BIGINT       NOT NULL DEFAULT 0,
        tokens_out    BIGINT       NOT NULL DEFAULT 0,
        created_at    DATETIME     NOT NULL,
        updated_at    DATETIME     NOT NULL,
        archived      TINYINT(1)   NOT NULL DEFAULT 0,
        PRIMARY KEY (id),
        KEY idx_user_updated (user_id, updated_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS usage_log (
        id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        user_id       INT UNSIGNED NOT NULL,
        session_id    VARCHAR(48)  NULL,
        model         VARCHAR(64)  NULL,
        steps         INT          NOT NULL DEFAULT 0,
        input_tokens  INT          NOT NULL DEFAULT 0,
        output_tokens INT          NOT NULL DEFAULT 0,
        at            DATETIME     NOT NULL,
        PRIMARY KEY (id),
        KEY idx_user_at (user_id, at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS audit_log (
        id       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        actor_id INT UNSIGNED NULL,
        action   VARCHAR(64)  NOT NULL,
        target   VARCHAR(64)  NULL,
        detail   VARCHAR(500) NULL,
        at       DATETIME     NOT NULL,
        PRIMARY KEY (id),
        KEY idx_at (at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
]

# 后续版本新增的列：启动时自动补，不用手动改库
COLUMN_PATCHES = [
    ("auth_sessions", "csrf",
     "ALTER TABLE auth_sessions ADD COLUMN csrf VARCHAR(64) NULL"),
    # 每个用户自己的人设覆盖：用户明说要换人设时写这里，只影响他自己
    ("users", "persona_override",
     "ALTER TABLE users ADD COLUMN persona_override MEDIUMTEXT NULL"),
    ("users", "persona_label",
     "ALTER TABLE users ADD COLUMN persona_label VARCHAR(64) NULL"),
]


def ensure_schema() -> list:
    """建表 + 补列，可重复执行。返回本次实际执行的动作说明。"""
    done = []
    conn = connect()
    try:
        with conn.cursor() as cur:
            for statement in TABLES:
                cur.execute(statement)
            done.append("表结构已就绪（%d 张）" % len(TABLES))
            for table, column, ddl in COLUMN_PATCHES:
                cur.execute(
                    "SELECT COUNT(*) AS n FROM information_schema.columns"
                    " WHERE table_schema = %s AND table_name = %s AND column_name = %s",
                    (config()["database"], table, column))
                if not int(cur.fetchone()["n"]):
                    cur.execute(ddl)
                    done.append("已补列 %s.%s" % (table, column))
    finally:
        conn.close()
    return done


def log_audit(actor_id, action: str, target: str = "", detail: str = "") -> None:
    execute(
        "INSERT INTO audit_log (actor_id, action, target, detail, at) VALUES (%s,%s,%s,%s,%s)",
        (actor_id, action[:64], (target or "")[:64], (detail or "")[:500], now()),
    )


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


def ping() -> str:
    """健康检查：返回服务端版本。"""
    row = query_one("SELECT VERSION() AS v")
    return (row or {}).get("v") or "?"
