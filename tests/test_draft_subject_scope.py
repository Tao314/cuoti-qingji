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
- 确认入库、删除/回收站、权限（删只认管理员）一律不动。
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
    assert HTML.index('id="sec-subject"') < HTML.index('id="subject-feedback"') < HTML.index('id="subject-list"')


def test_frontend_subject_list_merges_drafts():
    """loadSubject 一次拉本科的题：未确认渲染草稿卡、已确认渲染题库卡，
    同一道题只出现一次；有未确认题时才在列表末尾挂确认勾选按钮。"""
    body = _fn("loadSubject")
    assert "/api/questions?profile=${pid}&subject=${encodeURIComponent(sub)}" in body
    assert "renderSubjectList()" in body
    # 渲染抽到 renderSubjectList（只渲染可见列表，跟筛选走），loadSubject 只拉数
    lst = _fn("renderSubjectList")
    assert "isUnconfirmed(q)?draftCard(q,i):qCard(q,false,true)" in lst
    assert "if(un.length)" in lst and "btn-confirm-selected" in lst
    # 上传反馈不再渲染草稿卡：认出的草稿只由 loadSubject 渲染
    fb = _fn("renderUploadFeedback")
    assert "draftCard" not in fb
    assert "retryFailedUpload" in fb and "manualCropCard" in fb


def test_frontend_batch_controls_share_subject_scope():
    """全选/一键全部录入/清空未确认口径统一：都以可见列表 visibleQs()
    （当前档案+当前学科，再按“仅显示 AI 预判的错题”筛选）为准；列表为空时
    全选灰掉并说明原因。"""
    bar = _fn("updateBatchBar")
    assert "a.disabled=vis.length===0" in bar
    assert "该科暂无错题，全选不可用" in bar
    # 一键全部录入、清空未确认的可用状态都按可见列表里的未确认题算
    assert "const un=vis.filter(isUnconfirmed);" in bar
    assert "ca.disabled=!un.length" in bar and "cl.disabled=!un.length" in bar
    assert "if(!subjectQs.length) return;" in _fn("toggleBatchAll")
    assert "visibleQs().forEach" in _fn("toggleBatchAll")
    # 草稿卡也有批量勾选框，全选覆盖全列表（不只覆盖已确认的题库卡）
    card = _fn("draftCard")
    assert "batch-cb" in card and "toggleBatch(${id},this.checked)" in card
    # 空列表行为（灰掉+说明）由 tests/frontend_smoke.js 第 6 步跑真 DOM 验证
