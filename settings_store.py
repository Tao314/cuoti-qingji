"""系统设置存储：LLM Key 由 Tristan 在设置页自己填。

- Key 不进代码、不进聊天、不放环境变量文件里让用户改。
- 服务端存 settings 表，Key 值用 Fernet 加密；加密密钥存本地文件
  settings_secret.key（600 权限，首次启动自动生成，不进 Git）。
- 前端/接口只返回掩码（****后4位），永不返回完整 Key；日志不打 Key。
- 优先级：设置页存的值 > 环境变量 > 默认值。没填 Key 时系统仍可用，
  只是 AI 识别/问答提示去设置里填 Key。
"""
import os
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("WQ_DB", BASE / "wrong_questions.db"))
SECRET_FILE = Path(os.environ.get("WQ_SECRET_FILE", BASE / "settings_secret.key"))

DEFAULTS = {
    "llm_provider": "glm",
    "glm_base_url": "https://open.bigmodel.cn/api/paas/v4",
    "glm_vision_model": "glm-5.3-flash",
    "glm_vision_fallback_model": "",
    "glm_text_model": "glm-4.7-flash",
    "deepseek_base_url": "https://api.deepseek.com/v1",
    "deepseek_vision_model": "deepseek-v4-flash-vision-exp",
    "deepseek_vision_fallback_model": "",
    "deepseek_text_model": "deepseek-chat",
    # 识别时思考（2026-12-05 20:05 Tristan 定）：on=带思考，off=不带思考（默认）。
    "vision_thinking": "off",
}
SECRET_KEYS = ("glm_api_key", "deepseek_api_key")
# 环境变量名（仅作后备，生产用设置页）
ENV_FALLBACK = {
    "llm_provider": "LLM_PROVIDER",
    "glm_api_key": "GLM_API_KEY",
    "glm_base_url": "GLM_BASE_URL",
    "glm_vision_model": "GLM_VISION_MODEL",
    "glm_vision_fallback_model": "GLM_VISION_FALLBACK_MODEL",
    "glm_text_model": "GLM_TEXT_MODEL",
    "deepseek_api_key": "DEEPSEEK_API_KEY",
    "deepseek_base_url": "DEEPSEEK_BASE_URL",
    "deepseek_vision_model": "DEEPSEEK_VISION_MODEL",
    "deepseek_vision_fallback_model": "DEEPSEEK_VISION_FALLBACK_MODEL",
    "deepseek_text_model": "DEEPSEEK_TEXT_MODEL",
    "vision_thinking": "VISION_THINKING",
}


def _fernet():
    if not SECRET_FILE.exists():
        SECRET_FILE.write_bytes(Fernet.generate_key())
        os.chmod(SECRET_FILE, 0o600)
    return Fernet(SECRET_FILE.read_bytes().strip())


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


def mask(value: str) -> str:
    """****后4位；未填返回空串。"""
    if not value:
        return ""
    return "****" + value[-4:] if len(value) > 4 else "****"


def _conn():
    c = sqlite3.connect(DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return c


def get_setting(name: str, default: str = "") -> str:
    with _conn() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (name,)).fetchone()
    if row is not None:
        raw = row[0]
        if name in SECRET_KEYS and raw:
            try:
                return decrypt(raw)
            except Exception:
                return ""
        return raw
    env_name = ENV_FALLBACK.get(name)
    if env_name and os.environ.get(env_name):
        return os.environ[env_name]
    return DEFAULTS.get(name, default)


def set_setting(name: str, value: str):
    stored = encrypt(value) if name in SECRET_KEYS else value
    with _conn() as c:
        c.execute("INSERT INTO settings (key, value) VALUES (?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (name, stored))


def get_masked_settings() -> dict:
    """返回给前端的设置：Key 只给掩码，永不给完整值。"""
    out = {}
    for name in list(DEFAULTS) + list(SECRET_KEYS):
        v = get_setting(name)
        out[name] = mask(v) if name in SECRET_KEYS else v
        out[name + "_set"] = bool(v) if name in SECRET_KEYS else None
    return out


def get_llm_config(provider: str | None = None) -> dict:
    """当前生效的 LLM 配置（仅内存中使用，不记录、不返回）。"""
    p = (provider or get_setting("llm_provider", "glm")).strip().lower() or "glm"
    if p not in ("glm", "deepseek"):
        p = "glm"
    return {
        "provider": p,
        "base_url": get_setting(f"{p}_base_url"),
        "api_key": get_setting(f"{p}_api_key"),
        "vision_model": get_setting(f"{p}_vision_model"),
        "vision_fallback_model": get_setting(f"{p}_vision_fallback_model"),
        "text_model": get_setting(f"{p}_text_model"),
        "vision_thinking": get_setting("vision_thinking", "off"),
    }


