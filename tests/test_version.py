"""版本号 + 发布时间：/api/health 返回 version / released_at，
前端页脚和设置页从 health 读，不写死。"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ["WQ_DB"] = "/tmp/wq_test.db"

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402

client = TestClient(appmod.app)


def test_health_returns_version_and_released_at():
    h = client.get("/api/health").json()
    assert h["ok"] is True
    assert h["version"] == appmod.APP_VERSION == "0.1.0"
    assert h["released_at"] == appmod.RELEASE_DATE == "2026-12-02"


def test_released_at_is_yyyy_mm_dd():
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", appmod.RELEASE_DATE), appmod.RELEASE_DATE
    assert re.fullmatch(r"\d+\.\d+\.\d+", appmod.APP_VERSION), appmod.APP_VERSION


def test_frontend_reads_version_from_health_not_hardcoded():
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static", "index.html"), encoding="utf-8").read()
    # 页脚 + 设置页两处占位都存在，文案由 loadVersion() 从 /api/health 填
    assert 'id="version-line"' in html
    assert 'id="version-line-settings"' in html
    assert "loadVersion" in html and "fetch('/api/health')" in html
    # 版本号/发布日期不写死在页面里（只留加载中占位文案）
    assert "v0.1.0" not in html and "2026-12-02" not in html
