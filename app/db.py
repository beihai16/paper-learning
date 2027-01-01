"""SQLite 持久化。

设计原则（对应方案第四节 5、第六节 2）：
- 原始回答、评分记录、长期表现观察分表保存；
- 评分（gradings）只追加不覆盖，每条评分关联评分标准版本、检查点版本、模型配置；
- 检查点集合、评分标准均带版本号。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    num_pages INTEGER NOT NULL,
    sections_json TEXT,
    warnings_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
    paper_id INTEGER NOT NULL,
    page_no INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (paper_id, page_no)
);
CREATE TABLE IF NOT EXISTS checkpoint_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    data_json TEXT NOT NULL,
    model_json TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rubric_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL UNIQUE,
    data_json TEXT NOT NULL,
    change_reason TEXT,
    active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id INTEGER NOT NULL,
    checkpoint_set_id INTEGER NOT NULL,
    stage TEXT NOT NULL,              -- initial | retest | delayed | sample（模拟初测）
    parent_session_id INTEGER,        -- 复测所基于的会话
    status TEXT NOT NULL,             -- retelling | generating | answering | grading | graded
    retelling TEXT,
    retelling_analysis_json TEXT,
    personalization_json TEXT,
    started_at TEXT NOT NULL,
    submitted_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    checkpoint_ids_json TEXT NOT NULL,
    qtype TEXT,
    level TEXT,
    reason TEXT,
    invalid INTEGER NOT NULL DEFAULT 0,
    invalid_reason TEXT
);
CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL,
    kind TEXT NOT NULL,               -- independent | hinted
    text TEXT NOT NULL,
    confidence INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL,
    level INTEGER NOT NULL,           -- 1 方向提示 | 2 具体提示 | 3 完整解释
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gradings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    answer_kind TEXT NOT NULL,        -- independent | hinted
    rubric_version_id INTEGER NOT NULL,
    checkpoint_set_id INTEGER NOT NULL,
    model_json TEXT,
    reason TEXT,                      -- 首次评分 / 标准更新重评 / 异议修订 ...
    result_json TEXT NOT NULL,        -- 模型逐题、逐检查点判级（已校验）
    scores_json TEXT NOT NULL,        -- 程序汇总的分数
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS disputes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL,
    grading_id INTEGER,
    text TEXT NOT NULL,
    decision TEXT,
    explanation TEXT,
    new_grading_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id INTEGER NOT NULL,
    session_id INTEGER NOT NULL,
    grading_id INTEGER NOT NULL,
    tag TEXT NOT NULL,
    polarity TEXT NOT NULL,           -- weak | strong
    description TEXT,
    evidence_json TEXT,               -- 关联的题目 id 与回答摘录
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ref_type TEXT,                    -- paper | session | rubric | question
    ref_id INTEGER,
    status TEXT NOT NULL,             -- pending | running | done | error
    message TEXT,
    result_json TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purpose TEXT NOT NULL,
    model TEXT,
    prompt_chars INTEGER,
    response_text TEXT,
    duration_sec REAL,
    ok INTEGER NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialized = False


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db() -> None:
    global _initialized
    with _init_lock:
        config.ensure_dirs()
        conn = _connect()
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()
        _initialized = True
        # 写入默认评分标准 v1
        from .rubric import ensure_default_rubric
        ensure_default_rubric()


def reset_for_tests() -> None:
    """测试用：切换数据目录后丢弃线程内缓存连接。"""
    global _initialized
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None
    _local.path = None
    _initialized = False


def get_conn() -> sqlite3.Connection:
    if not _initialized:
        init_db()
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "path", None) != str(config.DB_PATH):
        conn = _connect()
        _local.conn = conn
        _local.path = str(config.DB_PATH)
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def q(sql: str, params: tuple | list = ()) -> list[dict]:
    return [dict(r) for r in get_conn().execute(sql, params).fetchall()]


def q1(sql: str, params: tuple | list = ()) -> dict | None:
    row = get_conn().execute(sql, params).fetchone()
    return dict(row) if row else None


def insert(table: str, data: dict[str, Any]) -> int:
    cols = ", ".join(data.keys())
    marks = ", ".join("?" for _ in data)
    with tx() as conn:
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(data.values()))
        return int(cur.lastrowid)


def update(table: str, row_id: int, data: dict[str, Any]) -> None:
    sets = ", ".join(f"{k} = ?" for k in data)
    with tx() as conn:
        conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*data.values(), row_id])


def jdump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def jload(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return default
