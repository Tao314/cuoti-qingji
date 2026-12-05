"""待审校页删除后的未确认题处理（2026-12-03 Tristan 定）：

- 待审校页/入口/加载函数全删，后端 /api/admin/review-queue 接口留着兼容，
  前端不再走它；确认入库逻辑不动，不删数据库字段。
- 未确认题只在学科页处理：题库卡有“确认录入”，草稿卡/题库卡有删除，
  表头有一键全部录入、清空未确认、批量删除。
- 删不掉的根因（复现见 /tmp/repro_delete.py）：待审校卡片只有“编辑”按钮，
  根本没有删除按钮；草稿卡也没有删除按钮；后端对未确认题无状态拦截，
  单删/批量删草稿+失败题都是 200、进回收站、可恢复；单删/批量删/
  回收站不分权限（2026-12-05 18:19 Tristan 定：任何账号都能删）。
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


def _gone(*ids):
    """库里整行没了（直接删，回收站已取消）。"""
    with appmod.conn() as c:
        return all(c.execute("SELECT COUNT(*) FROM questions WHERE id=?", (i,)).fetchone()[0] == 0 for i in ids)


def test_subject_list_shows_unconfirmed_but_today_only_confirmed():
    """学科页能看到未确认题（存量处理口）；首页今日待复习只认排好复习日的题——
    刚建卡还没排复习日（next_review_date 为空）的草稿/失败卡不在今日复习里，
    与确认状态无关（2026-12-05 已确认概念去掉后，排好日的草稿也能进复习）。"""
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


def test_single_delete_unconfirmed_hard_deletes():
    """单删未确认题：直接删、删后无法恢复（回收站已取消）。"""
    _clean()
    draft = _mk("待删草稿题 2(x+3)=14")
    failed = _mk("待删失败题 3(x+1)=9", failed=True)
    r = client.delete(f"/api/questions/{draft['id']}?profile=1")
    assert r.status_code == 200, r.text
    assert draft["id"] not in _listed() and _gone(draft["id"])
    # 识别失败的题同样能单删直接删
    assert client.delete(f"/api/questions/{failed['id']}?profile=1").status_code == 200
    assert _gone(failed["id"])


def test_batch_delete_unconfirmed_hard_deletes():
    """批量删未确认题：草稿+失败混着删，全部直接删（回收站已取消）。"""
    _clean()
    draft = _mk("批量草稿题 2(x+3)=14")
    failed = _mk("批量失败题 3(x+1)=9", failed=True)
    formal = _confirm(_mk("批量正式题 4(x+2)=12"))
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [draft["id"], failed["id"], formal["id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 3
    assert not ({draft["id"], failed["id"], formal["id"]} & _listed())
    assert _gone(draft["id"], failed["id"], formal["id"])


def test_viewer_can_delete():
    """删/批量删不分权限（2026-12-05 18:19 Tristan 定）：普通用户 200，题没了。"""
    _clean()
    draft = _mk("普通用户也能删的题 2(x+3)=14")
    draft2 = _mk("普通用户批量删的题 3(x+1)=9")
    viewer = _viewer()
    assert viewer.delete(f"/api/questions/{draft['id']}?profile=1").status_code == 200
    assert viewer.post("/api/questions/batch-delete",
                       json={"profile": 1, "ids": [draft2["id"]]}).status_code == 200
    assert draft["id"] not in _listed() and draft2["id"] not in _listed()


def test_confirm_from_subject_card_flow():
    """卡片上确认录入：走原 /confirm 接口，确认即正式收录、进今日复习。"""
    _clean()
    draft = _mk("卡上确认题 2(x+3)=14")
    q = _confirm(draft)
    assert q["recognition_status"] == "confirmed" and q["collection_status"] == "collected"
    today = {x["id"] for x in client.get("/api/today?profile=1").json()["questions"]}
    assert draft["id"] in today


def test_frontend_no_reviewq_and_subject_handles_unconfirmed():
    """前端：待审校页彻底没了；未确认题的处理口是首页本次录入的卡
    （本批视图），录入直接入库；旧学科页工具栏（一键全部录入、清空未确认、
    批量删除）已随已入库卡列表一起撤掉；2026-12-05 17:37 Tristan 定：
    错题卡不需要待确认，逐张确认按钮和确认入库关口都已去掉。"""
    assert 'data-page="reviewq"' not in HTML and 'id="sec-reviewq"' not in HTML
    assert "loadReviewQueue" not in HTML and "reviewq-count" not in HTML
    assert "/api/admin/review-queue" not in HTML
    assert "isUnconfirmed" in HTML
    # 录入只走本批视图的 confirmSelected → /batch-confirm，直接入库；
    # 逐张“确认录入”按钮（confirmFromCard）已随待确认视图一起去掉；
    # 草稿卡/题库卡删除走原单删接口
    assert "confirmFromCard" not in HTML and "mgConfirmQ" not in HTML
    assert "confirmSelected" in HTML and "api('/api/questions/batch-confirm'" in HTML
    assert "delDraft" in HTML and "delQ" in HTML
    # 旧工具栏不在了：批量确认只走本批视图的 confirmSelected，批量删除只在管理页
    assert 'id="btn-confirm-all-unconfirmed"' not in HTML and "confirmAllUnconfirmed" not in HTML
    assert 'id="btn-clear-unconfirmed"' not in HTML and "clearUnconfirmed" not in HTML
    assert 'id="batch-del-btn"' not in HTML and "batchDelete" not in HTML
    assert "confirmSelected" in HTML and "mgBatchDelete" in HTML
    # 2026-12-05 17:37 Tristan 定：确认入库关口已去掉，卡上逐张
    # “确认录入”按钮和“没题干/没单题原图”拦提示都没了；识别失败的卡
    # 留着可重试（recognition_status='failed'）
    assert "recognition_status==='failed'" in HTML
    assert "还没题干" not in HTML and "还没有单题原图" not in HTML
    # 删除直接删、删后无法恢复，走批量删除接口（管理页）
    assert "删后无法恢复" in HTML
    assert "'/api/questions/batch-delete'" in HTML


def test_frontend_drafts_only_on_subject_page():
    """未确认草稿只在首页错题录入页的本次录入视图里显示（本批新卡）：全局
    #draft 已删，草稿由录入线记下本批 id、loadSubject 按当前学科拉了只进
    本批视图渲染；上传反馈只进首页内的 subject-feedback；没有本批视图时
    不渲染任何已入库卡，已入库的卡去错题库看。"""
    assert 'id="draft"' not in HTML and "loadDrafts" not in HTML
    assert "renderDrafts" not in HTML and "ensureConfirmBtn" not in HTML
    # 反馈区在首页 section 内、本批呈现区上方；草稿卡只由本批视图渲染
    assert HTML.index('id="sec-home"') < HTML.index('id="subject-feedback"') < HTML.index('id="subject-list"')
    assert HTML.index('id="subject-list"') < HTML.index('id="sec-subject"')
    assert "isUnconfirmed(q)?draftCard(q,i):qCard(q,false,true)" in HTML
    assert "/api/questions?profile=${pid}&subject=${encodeURIComponent(sub)}" in HTML
    # 上传/直接录入完先写上传反馈、再记本批 id 进本批视图，呈现就在首页
    assert "renderUploadFeedback(failures,sources,notices);" in HTML
    assert "renderUploadFeedback([],[],notices); setBatchView(items.map" in HTML
    assert "setBatchView(items.map" in HTML
