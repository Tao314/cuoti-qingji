"""没有草稿概念（2026-12-06 Tristan 定）：用户可见文案不说“草稿”。

内部 recognition_status='draft' 字段名、draftCard 函数名、注释里的“草稿”
都不动，只锁用户看得见的文案：卡片状态字、卡片标题、设置页测试区、
手动录入提示、查重提示、批量删除状态、测试确认入库提示。
统一说法：识别结果区 / 未入库的卡。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

HTML = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                        "static", "index.html"), encoding="utf-8").read()


def test_frontend_no_draft_wording():
    """前端用户可见文案：旧“草稿”说法全 gone，新说法在位。
    断言都带足上下文：注释里还留着“草稿”内部用语，不能误撞。"""
    for old in ("点“确认入库”才建成草稿", "草稿，录入直接入库",
                "单题草稿（只有图", "只建一条有题干的草稿",
                "题目为空的草稿", "return '草稿'"):
        assert old not in HTML, old
    assert "点“确认入库”才进入识别结果区" in HTML  # 设置页测试区
    assert "未入库的卡，录入直接入库" in HTML  # draftCard 标题
    assert "单题未入库卡" in HTML
    assert "return '未入库'" in HTML  # qStatusLabel 状态字


def _clean(profile=1):
    with appmod.conn() as c:
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))


def _mk(text, profile=1):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学",
                          "question_text": text, "student_answer": "x=5",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    return r.json()


def test_duplicate_warning_says_unentered_not_draft():
    """查重提示：命中未入库的题说“未入库”，不说“草稿”。"""
    _clean()
    text = "小明买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价？"
    d1 = _mk(text)
    d2 = _mk(text)
    r = client.get(f"/api/questions/{d2['id']}/duplicate-check?profile=1")
    assert r.status_code == 200, r.text
    w = r.json()["duplicate_warning"]
    assert d1["id"] and "未入库" in w
    assert "草稿" not in w


def test_batch_delete_by_status_says_unentered():
    """批量删除确认框：未入库的题按“未入库”计数，不说“草稿”。
    新建的未确认卡都是 pending_collected（走“待审核”分支），这里直接把
    collection_status 置为 not_collected，覆盖兜底分支的标签。"""
    _clean()
    d = _mk("未入库题 3(x+1)=9")
    with appmod.conn() as c:
        c.execute("UPDATE questions SET collection_status='not_collected' WHERE id=?", (d["id"],))
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [d["id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["by_status"] == {"未入库": 1}
