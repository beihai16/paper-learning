"""本地配置：LLM 接口参数与数据目录。

配置优先级：data/config.json（网页设置页写入） > 环境变量 > 默认值。
API Key 只保存在本机 data/config.json，不会被接口完整返回。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PAPER_COACH_DATA", ROOT_DIR / "data"))
PAPER_DIR = DATA_DIR / "papers"
DB_PATH = DATA_DIR / "app.db"
CONFIG_PATH = DATA_DIR / "config.json"

DEFAULTS = {
    "base_url": os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1"),
    "api_key": os.environ.get("LLM_API_KEY", ""),
    "model": os.environ.get("LLM_MODEL", "deepseek-chat"),
    "temperature": float(os.environ.get("LLM_TEMPERATURE", "0.3")),
    # 部分兼容接口不支持 response_format=json_object，可在设置页关闭
    "json_mode": os.environ.get("LLM_JSON_MODE", "1") == "1",
    "timeout": int(os.environ.get("LLM_TIMEOUT", "300")),
    "max_tokens": int(os.environ.get("LLM_MAX_TOKENS", "8000")),
    # 发送给模型的论文正文最大字符数（超出时先去掉参考文献，再截断）
    "max_paper_chars": int(os.environ.get("MAX_PAPER_CHARS", "120000")),
}

_lock = threading.Lock()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PAPER_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
    return cfg


def save_config(updates: dict) -> dict:
    with _lock:
        ensure_dirs()
        current = {}
        if CONFIG_PATH.exists():
            try:
                current = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                current = {}
        for k, v in updates.items():
            if k not in DEFAULTS:
                continue
            if k == "api_key" and (v is None or v == "" or "****" in str(v)):
                continue  # 空值或掩码值表示“不修改”
            current[k] = v
        CONFIG_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return load_config()


def public_config() -> dict:
    cfg = load_config()
    key = cfg.get("api_key") or ""
    cfg["api_key"] = (key[:3] + "****" + key[-4:]) if len(key) > 8 else ("****" if key else "")
    cfg["api_key_set"] = bool(key)
    return cfg


def model_signature(cfg: dict | None = None) -> dict:
    """记录到评分/检查点上的模型配置（不含密钥），用于追溯与比较。"""
    cfg = cfg or load_config()
    return {k: cfg.get(k) for k in ("base_url", "model", "temperature")}
