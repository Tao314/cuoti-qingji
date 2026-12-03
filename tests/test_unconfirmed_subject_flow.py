"""待审校页删除后的未确认题处理（2026-12-03 Tristan 定）：

- 待审校页/入口/加载函数全删，后端 /api/admin/review-queue 接口留着兼容，
  前端不再走它；确认入库逻辑不动，不删数据库字段。
- 未确认题只在学科页处理：题库卡有“确认录入”，草稿卡/题库卡有删除，
  表头有一键全部录入、清空未确认、批量删除。
- 删不掉的根因（复现见 /tmp/repro_delete.py）：待审校卡片只有“编辑”按钮，
  根本没有删除按钮；草稿卡也没有删除按钮；后端对未确认题无状态拦截，
  管理员单删/批量删草稿+失败题都是 200、进回收站、可恢复；单删/批量删/
  回收站仍是 require_admin，普通用户 403（test_auth 写死的口径，不擅自改）。
- 未确认草稿只在学科页错题列表里显示（2026-12-03 修草稿跨学科泄露）：
  全局 #draft 已删，loadSubject 一次按当前学科拉题，未确认的渲染草稿卡、
  已确认的渲染题库卡，同一道题只出现一次；#subject-feedback 只放上传反馈等
  非持久内容。首页/重练/回收站/设置都不出现草稿；上传完回学科页，不回首页。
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

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _clean(profile=1):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "review_hints", "reviews",
                        "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _mk(text, profile=1, failed=False):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学",
                          "question_text": text, "student_answer": "2x+3=14",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    if failed:
        with appmod.conn() as c:
            c.execute("UPDATE questions SET recognition_status='failed' WHERE id=?", (q["id"],))
        q["recognition_status"] = "failed"
    return q


def _confirm(q, profile=1):
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": q["question_text"], "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["去括号"],
        "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    return r.json()


def _viewer():
    v = TestClient(appmod.app)
    r = client.post("/api/admin/users",
                    json={"username": "flowviewer", "password": "viewer12345", "role": "user"})
    if r.status_code == 200:
        r = v.post("/api/auth/login",
                   json={"username": "flowviewer", "password": "viewer12345"})
        assert r.status_code == 200, r.text
        return v
    r = v.post("/api/auth/login",
               json={"username": "flowviewer", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


def _listed(profile=1):
    return {q["id"] for q in client.get(f"/api/questions?profile={profile}&subject=数学").json()}


def _trashed(profile=1):
    return {q["id"] for q in client.get(f"/api/admin/trash?profile={profile}").json()}


def test_subject_list_shows_unconfirmed_but_today_only_confirmed():
    """学科页能看到未确认题（存量处理口）；首页今日待复习只认已确认的题。"""
    _clean()
    draft = _mk("未确认草稿题 2(x+3)=14")
    failed = _mk("识别失败题 3(x+1)=9", failed=True)
    formal = _confirm(_mk("已确认题 4(x+2)=12"))
    listed = _listed()
    assert draft["id"] in listed and failed["id"] in listed and formal["id"] in listed
    today = {q["id"] for q in client.get("/api/today?profile=1").json()["questions"]}
    assert formal["id"] in today
    assert draft["id"] not in today and failed["id"] not in today
    # 后端待审校接口留着兼容，还能查到这批存量（前端不再走它）
    r = client.get("/api/admin/review-queue?profile=1")
    assert r.status_code == 200 and isinstance(r.json(), list)
    assert draft["id"] in {q["id"] for q in r.json()}


def test_single_delete_unconfirmed_goes_to_trash_and_restores():
    """单删未确认题：进回收站、可恢复（修的就是待审校里删不掉）。"""
    _clean()
    draft = _mk("待删草稿题 2(x+3)=14")
    failed = _mk("待删失败题 3(x+1)=9", failed=True)
    r = client.delete(f"/api/questions/{draft['id']}?profile=1")
    assert r.status_code == 200, r.text
    assert draft["id"] not in _listed() and draft["id"] in _trashed()
    r = client.post(f"/api/admin/trash/{draft['id']}/restore")
    assert r.status_code == 200, r.text
    assert draft["id"] in _listed() and draft["id"] not in _trashed()
    # 识别失败的题同样能单删进回收站
    assert client.delete(f"/api/questions/{failed['id']}?profile=1").status_code == 200
    assert failed["id"] in _trashed()


def test_batch_delete_unconfirmed_goes_to_trash():
    """批量删未确认题：草稿+失败混着删，都进回收站（清空未确认走同一接口）。"""
    _clean()
    draft = _mk("批量草稿题 2(x+3)=14")
    failed = _mk("批量失败题 3(x+1)=9", failed=True)
    formal = _confirm(_mk("批量正式题 4(x+2)=12"))
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [draft["id"], failed["id"], formal["id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 3
    assert not ({draft["id"], failed["id"], formal["id"]} & _listed())
    assert {draft["id"], failed["id"], formal["id"]} <= _trashed()


def test_viewer_cannot_delete():
    """删/批量删仍只认管理员（test_auth 写死的口径）：普通用户 403，题还在。"""
    _clean()
    draft = _mk("普通用户删不了的题 2(x+3)=14")
    viewer = _viewer()
    assert viewer.delete(f"/api/questions/{draft['id']}?profile=1").status_code == 403
    assert viewer.post("/api/questions/batch-delete",
                       json={"profile": 1, "ids": [draft["id"]]}).status_code == 403
    assert draft["id"] in _listed()


def test_confirm_from_subject_card_flow():
    """卡片上确认录入：走原 /confirm 接口，确认即正式收录、进今日复习。"""
    _clean()
    draft = _mk("卡上确认题 2(x+3)=14")
    q = _confirm(draft)
    assert q["recognition_status"] == "confirmed" and q["collection_status"] == "collected"
    today = {x["id"] for x in client.get("/api/today?profile=1").json()["questions"]}
    assert draft["id"] in today


def test_frontend_no_reviewq_and_subject_handles_unconfirmed():
    """前端：待审校页彻底没了；学科页卡片/表头接手确认+删除+批量操作。"""
    assert 'data-page="reviewq"' not in HTML and 'id="sec-reviewq"' not in HTML
    assert "loadReviewQueue" not in HTML and "reviewq-count" not in HTML
    assert "/api/admin/review-queue" not in HTML
    assert "isUnconfirmed" in HTML
    # 题库卡“确认录入”走原 /confirm 接口；草稿卡/题库卡删除走原单删接口
    assert "confirmFromCard" in HTML and "确认录入" in HTML
    assert "/api/questions/${id}/confirm" in HTML
    assert "delDraft" in HTML and "delQ" in HTML
    # 表头：一键全部录入、清空未确认、批量删除
    assert 'id="btn-confirm-all-unconfirmed"' in HTML and "confirmAllUnconfirmed" in HTML
    assert 'id="btn-clear-unconfirmed"' in HTML and "clearUnconfirmed" in HTML
    assert 'id="batch-del-btn"' in HTML and "batchDelete" in HTML
    # 一键全部录入的跳过规则：识别失败、没题干、没正确答案、待人工切题
    assert "recognition_status==='failed'" in HTML
    assert "没题干" in HTML and "没正确答案" in HTML and "待人工切题" in HTML
    assert "已录入 ${ok} 道，跳过 ${skipped.length} 道" in HTML
    # 清空未确认：确认框说清数量、进回收站可恢复，走批量删除接口
    assert "删后进回收站、可恢复" in HTML
    assert "'/api/questions/batch-delete'" in HTML


def test_frontend_drafts_only_on_subject_page():
    """未确认草稿只在学科页错题列表里显示：全局 #draft 已删，草稿由 loadSubject
    按当前学科拉了渲染进错题列表；上传反馈只进学科页内的 subject-feedback。"""
    assert 'id="draft"' not in HTML and "loadDrafts" not in HTML
    assert "renderDrafts" not in HTML and "ensureConfirmBtn" not in HTML
    # 反馈区在学科页 section 内、错题列表上方；草稿卡只由 loadSubject 渲染
    assert HTML.index('id="sec-subject"') < HTML.index('id="subject-feedback"') < HTML.index('id="subject-list"')
    assert "isUnconfirmed(q)?draftCard(q,i):qCard(q,false,true)" in HTML
    assert "/api/questions?profile=${pid}&subject=${encodeURIComponent(sub)}" in HTML
    # 上传/直接录入完先写上传反馈、再回学科页由 loadSubject 渲染新草稿，不回首页
    assert "renderUploadFeedback(failures,sources,notices);" in HTML
    assert "renderUploadFeedback([],[],notices); showSubject(curSubject);" in HTML
    assert "show('home'); }" not in HTML
