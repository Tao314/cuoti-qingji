"""切档案后学科内容跟着切换。

Tristan 真机报（2026-12-02 22:36）：先选语文，再切换孩子档案，右边语文的
内容还是第一个孩子的，没有随之切换到第二个孩子。
根因：loadAll() 只调 loadHome()（另补了待审校页），停在学科页/重练/分析/
变式/计划页时，那些页的数据还是旧档案的 profile_id；新孩子若没有当前
学科，curSubject 虽已切到该孩子第一科，学科页标题和列表也不刷新。
本文件覆盖：前端静态检查（loadAll 重载当前页 + 学科缺失自动回落）+
后端按档案隔离（列表/统计/学科接口各孩子互不串）。
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _fn(name):
    # 按大括号计数提取函数体：文件里函数结尾的 } 在代码同一行，正则 \n} 匹配不到
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("{", i)
    depth, k = 0, j
    while k < len(HTML):
        if HTML[k] == "{":
            depth += 1
        elif HTML[k] == "}":
            depth -= 1
            if depth == 0:
                return HTML[j + 1:k]
        k += 1
    raise AssertionError(f"函数 {name} 大括号不配对")


def test_loadAll_reloads_current_page_not_only_home():
    body = _fn("loadAll")
    assert "reloadCurrentPage()" in body, "loadAll 必须调 reloadCurrentPage，而不是只调 loadHome"
    assert "loadHome()" not in body, "loadHome 应由 reloadCurrentPage 按当前页分发，loadAll 不再单独只调它"
    reload = _fn("reloadCurrentPage")
    # 学科页：按新档案 + 当前学科重载（标题、统计、列表一起走 showSubject）
    assert "showSubject(curSubject)" in reload
    for loader in ("loadHome()", "loadReview()",
                   "loadSettings()"):
        assert loader in reload, f"reloadCurrentPage 缺少 {loader}：切档案后该页还是旧孩子的数据"


def test_loadAll_clears_stale_state_of_old_profile():
    body = _fn("loadAll")
    assert "resetReviewState()" in body, "切档案要清掉上个孩子的在练场次状态"
    assert "edit-card" in body, "切档案要关掉上个孩子的编辑卡"
    # 2026-12-03 草稿并进错题列表：切档案清掉反馈区的暂存内容，草稿列表由
    # reloadCurrentPage→loadSubject 按新档案+当前学科重拉，不带旧档案的题
    assert "subject-feedback" in body, "切档案要清掉上个孩子的上传反馈/切题源图卡"
    assert "reloadCurrentPage()" in body, "切档案要按新档案重拉学科页草稿列表"


def test_missing_subject_falls_back_before_reload():
    refresh = _fn("refreshSubjects")
    assert "if(!curSubjects.includes(curSubject)) curSubject=curSubjects[0]" in refresh
    body = _fn("loadAll")
    assert body.index("refreshSubjects()") < body.index("reloadCurrentPage()"), \
        "必须先 refreshSubjects（新孩子没有当前学科时回落到该孩子第一科），再重载当前页"


def _mk_child(subjects):
    body = {"name": f"切换测试-{uuid.uuid4().hex[:6]}", "grade": "初三",
            "subjects": subjects}
    r = client.post("/api/profiles", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _mk_question(profile, subject):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject,
                          "question_text": f"{subject}测试题-{uuid.uuid4().hex[:4]}",
                          "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": q["question_text"], "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return q


def test_subject_lists_are_isolated_per_profile():
    a = _mk_child(["语文"])
    b = _mk_child(["数学"])
    _mk_question(a["id"], "语文")
    _mk_question(b["id"], "数学")
    # A 的语文列表只有 A 的题，B 的语文列表是空的，不串
    assert len(client.get(f"/api/questions?profile={a['id']}&subject=语文").json()) >= 1
    assert client.get(f"/api/questions?profile={b['id']}&subject=语文").json() == []
    assert len(client.get(f"/api/questions?profile={b['id']}&subject=数学").json()) >= 1
    assert client.get(f"/api/questions?profile={a['id']}&subject=数学").json() == []
    # 统计也按档案隔离
    sa = client.get(f"/api/stats?profile={a['id']}").json()
    sb = client.get(f"/api/stats?profile={b['id']}").json()
    assert [x["subject"] for x in sa["by_subject"]] == ["语文"]
    assert [x["subject"] for x in sb["by_subject"]] == ["数学"]
    # 学科接口按孩子返回：A 只有语文，B 只有数学
    assert client.get(f"/api/subjects?profile={a['id']}").json()["subjects"] == ["语文"]
    assert client.get(f"/api/subjects?profile={b['id']}").json()["subjects"] == ["数学"]
