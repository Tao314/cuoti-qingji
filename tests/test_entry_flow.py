"""错题录入页最终定案（2026-12-05 17:26 Tristan 定）+ 回收站取消（17:30）。

1. 主菜单只留四项：错题录入、错题重做、错题管理、设置中心。
2. 登录后首页就是错题录入：选孩子、选科目，两个按钮——选择图片录入
   错题、拍照录入错题。
3. 选图后预览：预览图上方显示孩子名字和科目，下方确认、取消；取消回
   首页，确认上传发给 AI 整页识别。
4. AI 反馈后展示全部题卡：孩子名字和科目下方是识别概况（总计识别多少题、
   多少错题、多少正确、多少没做、多少题在题库内有相同题目），然后全选框+
   录入按钮，下面是错题卡，默认错题打钩。
5. 点录入后反馈：多少题入库、入哪个科目、哪个孩子。
6. 回收站取消：删除直接删，不进回收站、不留恢复入口；删除不分权限
   （2026-12-05 18:19 Tristan 定：任何账号都能删）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()

client = TestClient(appmod.app)
ensure_login(client)


def _clean(profile=1):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "review_hints", "reviews",
                        "ai_qa", "admin_reviews", "attachments", "question_edits"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _mk(text, confirm=False):
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "数学", "question_text": text,
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    if confirm:
        r = client.post(f"/api/questions/{q['id']}/confirm?profile=1",
                        json={"question_text": text, "student_answer": "x=5",
                              "correct_answer": "x=4", "subject": "数学",
                              "is_wrong": True})
        assert r.status_code == 200, r.text
        q = client.get(f"/api/questions/{q['id']}?profile=1").json()
    return q


def _nav():
    return HTML.split("<nav>")[1].split("</nav>")[0]


def test_menu_only_four_items():
    """主菜单只留四项：错题录入、错题重做、错题管理、设置中心。"""
    nav = _nav()
    for item in ("错题录入", "错题重做", "错题管理", "设置中心"):
        assert item in nav, item
    assert 'data-page="home"' in nav and 'data-page="review"' in nav
    assert nav.index("错题录入") < nav.index("错题重做") < nav.index("错题管理") < nav.index("设置中心")
    assert "孩子 ▾" not in nav and "错题重练" not in nav
    assert "回收站" not in nav and "学习总览" not in nav


def test_home_is_entry_page():
    """首页就是错题录入：选孩子、选科目，两个按钮，预览区+结果区。"""
    home = HTML.split('id="sec-home"')[1].split('id="sec-subject"')[0]
    assert 'id="entry-profile"' in home
    assert 'id="entry-subject"' in home
    assert "选择图片录入错题" in home
    assert "拍照录入错题" in home
    assert 'id="entry-preview"' in home
    assert 'id="entry-results"' in home
    assert 'id="entry-batch-head"' in home


def test_preview_shows_child_and_subject_with_confirm_cancel():
    """预览：确认、取消；孩子+科目只在上方选择框里，不在预览卡里重复出现（2026-12-05 23:21 Tristan 定）。"""
    for frag in ("function showEntryPreview", "function confirmEntryPreview",
                 "function cancelEntryPreview", "function entryChildName",
                 "paperEntryUploadAsync(inputId,btnId,'正在识别整页试卷"):
        assert frag in HTML, frag
    # 预览卡里不再有“孩子 · 科目”标题行；孩子+科目只在识别结果区的 batch-head 出现一次
    seg = HTML.split("function showEntryPreview")[1].split("function cancelEntryPreview")[0]
    assert "${esc(entryChildName())} · ${esc(curSubject)}" not in seg
    assert "function updateEntryBatchHead" in HTML
    # 预览里不再有单题/整页二选一，也没有“开始识别”
    assert "startDirectEntry" not in HTML and "startPaperEntry" not in HTML
    assert "cameraPaperEntry" not in HTML and "cameraUpload" not in HTML


def test_batch_summary_has_duplicate_count():
    """识别概况含重复数：总计识别/做错了/正确/没做/题库内有相同题目。"""
    assert "function batchSummaryHtml(qs)" in HTML
    assert "本次识别概况" in HTML
    assert "总计识别" in HTML and "做错了" in HTML and "正确" in HTML and "没做" in HTML
    assert "题库内有相同题目" in HTML
    assert "batch-dup-count" in HTML
    assert "function refreshBatchDupCount" in HTML
    assert "duplicate-check?profile=${pid}&only_collected=1" in HTML


def test_batch_select_all_and_entry_button():
    """全选框 + 录入按钮；录入反馈写清多少题、哪个科目、哪个孩子。"""
    assert 'id="batch-select-all"' in HTML
    assert "function toggleBatchAll" in HTML
    assert "录入勾选的题" in HTML
    assert "已入库 ${ok} 道，科目：${esc(curSubject)}，孩子：${esc(entryChildName())}" in HTML


def test_duplicate_check_only_collected():
    """判重 only_collected=1 只比对已入库题：草稿之间互相重复不算。"""
    _clean()
    formal = _mk("重复题干 2(x+3)=14", confirm=True)
    draft_same = _mk("重复题干 2(x+3)=14")
    draft_other = _mk("另一道题 3(x+1)=9")
    # 已入库题 vs 草稿：只算已入库口径能找到
    r = client.get(f"/api/questions/{draft_same['id']}/duplicate-check?profile=1&only_collected=1")
    assert r.status_code == 200, r.text
    assert r.json()["duplicate_of"] == formal["id"]
    # 草稿之间互相重复：only_collected=1 不算
    r = client.get(f"/api/questions/{draft_other['id']}/duplicate-check?profile=1&only_collected=1")
    assert r.json()["duplicate_of"] is None
    # 默认口径仍能找到草稿重复
    r = client.get(f"/api/questions/{draft_other['id']}/duplicate-check?profile=1")
    assert r.status_code == 200


def _viewer_client():
    v = TestClient(appmod.app)
    client.post("/api/admin/users",
                json={"username": "entryviewer", "password": "viewer12345", "role": "user"})
    r = v.post("/api/auth/login", json={"username": "entryviewer", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


def test_delete_hard_deletes_and_trash_gone():
    """删除直接删：普通用户也能删（2026-12-05 18:19 不分权限），200、库里没了、回收站接口 404。"""
    _clean()
    q = _mk("直接删的题 2(x+3)=14")
    viewer = _viewer_client()
    r = viewer.delete(f"/api/questions/{q['id']}?profile=1")
    assert r.status_code == 200, r.text
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE id=?", (q["id"],)).fetchone()[0] == 0
    assert client.get("/api/admin/trash").status_code == 404
    assert client.post(f"/api/admin/trash/{q['id']}/restore").status_code == 404
