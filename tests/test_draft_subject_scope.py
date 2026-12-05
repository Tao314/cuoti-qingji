"""草稿跨学科泄露 + 全选点不了（2026-12-03 Tristan 实测，sj2 head 8fb5c1ad）：

- 科学页错题 0 道，页面顶部仍出现全局草稿卡“确认勾选的题（31 道）”：
  根因是全局 #draft + loadDrafts() 不按学科过滤，全量拉未确认题。
- 错题列表“全选”点不了（列表是空的），“一键全部录入”灰的：
  全选按错题列表（空）走，一键全部录入按当前学科未确认题（0 道）走，
  草稿数却是全局的，三者口径对不上。

修法（草稿并进学科页错题列表，不再用全局 #draft，只留一套）：
- loadSubject 一次按当前档案+当前学科拉题，未确认的渲染草稿卡、
  已确认的渲染题库卡，同一道题只出现一次；全局 #draft/loadDrafts/
  renderDrafts/ensureConfirmBtn 全删；#subject-feedback 只放上传反馈等
  非持久内容；刷新/切档案后进学科页即重拉。
- 全选/一键全部录入/清空未确认都以可见列表 visibleQs() 为准（当前档案+
  当前学科，再按“仅显示 AI 预判的错题”筛选）；列表为空时全选灰掉并说明原因。
- 确认入库、删除（直接删）一律不动；删除不分权限（2026-12-05 18:19 定）。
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


def _fn(name):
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


def _mk(text, subject, profile=1):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject,
                          "question_text": text, "student_answer": "2x+3=14",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    return r.json()


def _ids(subject, profile=1):
    return {q["id"] for q in client.get(
        f"/api/questions?profile={profile}&subject={subject}").json()}


def _is_unconfirmed(q):
    return q["collection_status"] != "collected" or (
        q["recognition_status"] not in ("confirmed", "mastered"))


def test_subject_lists_do_not_leak_drafts():
    """后端口径：语文 31 道未确认草稿也不会出现在科学列表里（loadSubject
    拉的就是这支按学科过滤的接口）；各科只见本科的题。"""
    _clean()
    math = [_mk(f"数学草稿题 {i} 2(x+3)=14", "数学") for i in range(3)]
    chinese = [_mk(f"语文草稿题 {i} 选出读音正确的一项", "语文") for i in range(2)]
    assert {q["id"] for q in math} <= _ids("数学")
    assert {q["id"] for q in chinese} <= _ids("语文")
    assert not ({q["id"] for q in math} & _ids("语文"))
    assert not ({q["id"] for q in chinese} & _ids("数学"))
    assert _ids("科学") == set()
    # 未确认口径也是按科算：数学 3 道未确认、语文 2 道、科学 0 道
    assert sum(1 for q in client.get("/api/questions?profile=1&subject=数学").json()
               if _is_unconfirmed(q)) == 3
    assert sum(1 for q in client.get("/api/questions?profile=1&subject=语文").json()
               if _is_unconfirmed(q)) == 2
    assert sum(1 for q in client.get("/api/questions?profile=1&subject=科学").json()
               if _is_unconfirmed(q)) == 0


def test_confirm_one_subject_draft_leaves_other_subjects_empty():
    """确认入库逻辑不动：确认一道数学草稿后，数学未确认少 1 道，科学仍是空的。"""
    _clean()
    draft = _mk("待确认数学题 2(x+3)=14", "数学")
    _mk("语文草稿题 选出读音正确的一项", "语文")
    r = client.post(f"/api/questions/{draft['id']}/confirm?profile=1", json={
        "question_text": draft["question_text"], "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["去括号"],
        "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    assert draft["id"] in _ids("数学")  # 确认后仍在本科列表里（变正式卡）
    assert _ids("科学") == set()
    assert sum(1 for q in client.get("/api/questions?profile=1&subject=数学").json()
               if _is_unconfirmed(q)) == 0


def test_frontend_no_global_draft_list():
    """前端只留一套：全局 #draft、loadDrafts、renderDrafts、ensureConfirmBtn 全删；
    反馈区在学科页 section 内、错题列表上方，只放非持久内容。"""
    assert 'id="draft"' not in HTML
    assert "loadDrafts" not in HTML
    assert "renderDrafts" not in HTML
    assert "ensureConfirmBtn" not in HTML
    assert HTML.index('id="sec-home"') < HTML.index('id="subject-feedback"') < HTML.index('id="subject-list"')
    assert HTML.index('id="subject-list"') < HTML.index('id="sec-subject"')


def test_frontend_subject_list_merges_drafts():
    """loadSubject 一次拉本科的题进本批视图：未确认渲染草稿卡、已确认渲染
    题库卡，同一道题只出现一次；有未确认题时才在列表末尾挂确认勾选按钮；
    没有本批视图时不渲染任何已入库卡。"""
    body = _fn("loadSubject")
    assert "/api/questions?profile=${pid}&subject=${encodeURIComponent(sub)}" in body
    assert "renderSubjectList()" in body
    # 渲染抽到 renderSubjectList（只渲染本批，按 lastBatchIds 顺序），loadSubject 只拉数
    lst = _fn("renderSubjectList")
    assert "isUnconfirmed(q)?draftCard(q,i):qCard(q,false,true)" in lst
    assert "un.length" in lst and "btn-confirm-selected" in lst
    assert "lastBatchIds" in lst
    # 上传反馈不再渲染草稿卡：认出的草稿只由本批视图渲染
    fb = _fn("renderUploadFeedback")
    assert "draftCard" not in fb
    assert "retryFailedUpload" in fb and "manualCropCard" in fb


def test_frontend_batch_controls_share_subject_scope():
    """批量操作口径统一在管理页（2026-12-05 Tristan 定：学科页不列已入库卡，
    旧学科页全选/一键全部录入/清空未确认工具栏已撤）：管理页全选按当前
    管理列表走，空列表时全选灰掉；学科页本批视图只留逐张勾选确认。"""
    bar = _fn("mgUpdateBatchBar")
    assert "a.disabled=!mgQs.length" in bar
    assert "mg-batch-count" in bar
    assert "if(cb.checked) mgQs.forEach" in _fn("mgToggleAll")
    assert "mgBatchDelete" in HTML
    # 草稿卡只留一个勾选框（2026-12-05 19:34：上面那个“选这道题”旧框已撤，
    # 它只记一个没人消费的集合；录入只认“录入这道题”）
    card = _fn("draftCard")
    assert "batch-cb" not in card
    assert "draft-check" in card and "录入这道题" in card
    # 学科页旧工具栏不在了
    assert "updateBatchBar" not in HTML
    assert "toggleBatchAll" in HTML  # 录入页全选框（2026-12-05 最终定）：本批卡全选录入
    assert "confirmAllUnconfirmed" not in HTML
