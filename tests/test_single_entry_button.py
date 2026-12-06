"""单题“录入”按钮 + 录入时间 collected_at（2026-12-06 Tristan 定）。

- 识别卡右上角是“录入”按钮，点一下只录当前一道：走现有
  /api/questions/batch-confirm（单条 items），不新造接口；成功反馈
  “已入库 1 道”，卡从本批视图消失，其余卡留着；“编辑”以小按钮留
  在“录入”旁边，仍能进编辑态。
- 每道题入库时记录入时间 collected_at（created_at 是识别/建卡时间，
  两码事）：单题录入和批量录入都经 _maybe_admit 翻 collection_status
  时记；管理页列表与详情页经 metaLine 显示“录入 <日期>”，
  2026-12-06 之前已入库的老题没记过，不编造，退回显示“建卡 <日期>”。
"""
import os
import subprocess
import sys
from datetime import date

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
            c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
            c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
            c.execute("DELETE FROM reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM ai_qa WHERE question_id=?", (qid,))
            c.execute("DELETE FROM admin_reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_edits WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _draft(profile=1, text="2(x+3)=14，x=?"):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学", "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    return r.json()


def _item(q, text="2(x+3)=14，x=?"):
    return {"id": q["id"], "question_text": text, "student_answer": "2x+3=14",
            "correct_answer": "x=4", "knowledge_points": ["去括号"],
            "solution_steps": ["2x+6=14", "2x=8", "x=4"]}


def _get(qid, profile=1):
    return client.get(f"/api/questions/{qid}?profile={profile}").json()


# ---------- 录入时间：后端 ----------
def test_single_confirm_records_collected_at():
    """单题 /confirm 入库：collected_at 记当天，created_at 不动（建卡时间）。"""
    _clean(1)
    q = _draft(1)
    assert not _get(q["id"]).get("collected_at")
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1",
                    json={k: v for k, v in _item(q).items() if k != "id"})
    assert r.status_code == 200, r.text
    got = _get(q["id"])
    assert got["recognition_status"] == "confirmed"
    assert (got.get("collected_at") or "").startswith(date.today().isoformat()), got.get("collected_at")
    assert got["created_at"] <= got["collected_at"]


def test_batch_confirm_records_collected_at():
    """批量确认同样记：两道都带当天的 collected_at。"""
    _clean(1)
    qs = [_draft(1, f"题{i}") for i in range(2)]
    r = client.post("/api/questions/batch-confirm",
                    json={"profile": 1, "items": [_item(q, f"题{i}") for i, q in enumerate(qs)]})
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] == [q["id"] for q in qs]
    for q in qs:
        got = _get(q["id"])
        assert (got.get("collected_at") or "").startswith(date.today().isoformat()), got


def test_unconfirmed_draft_has_no_collected_at():
    """还没录入的卡：collected_at 为空，不拿 created_at 冒充录入时间。"""
    _clean(1)
    q = _draft(1)
    assert not _get(q["id"]).get("collected_at")


def test_reconfirm_does_not_overwrite_collected_at():
    """已入库的题再确认一次：第一次的录入时间不被覆盖。"""
    _clean(1)
    q = _draft(1)
    body = {k: v for k, v in _item(q).items() if k != "id"}
    assert client.post(f"/api/questions/{q['id']}/confirm?profile=1", json=body).status_code == 200
    first = _get(q["id"])["collected_at"]
    assert first
    assert client.post(f"/api/questions/{q['id']}/confirm?profile=1", json=body).status_code == 200
    assert _get(q["id"])["collected_at"] == first


def test_collected_at_visible_in_manage_list_and_detail():
    """管理页列表与详情接口都带回 collected_at（前端 metaLine 就读它显示）。"""
    _clean(1)
    q = _draft(1)
    client.post("/api/questions/batch-confirm",
                json={"profile": 1, "items": [_item(q)]})
    lst = client.get("/api/admin/manage/questions?profile=1").json()
    row = [x for x in lst["questions"] if x["id"] == q["id"]]
    assert row and (row[0].get("collected_at") or "").startswith(date.today().isoformat()), row
    det = client.get(f"/api/admin/manage/questions/{q['id']}?profile=1").json()
    assert (det.get("collected_at") or "").startswith(date.today().isoformat()), det


# ---------- 单题“录入”按钮：前端静态 ----------
def test_draft_card_has_single_entry_button_and_edit_stays():
    """卡右上角是“录入”（调 confirmSingle），“编辑”小按钮留在旁边仍可用。"""
    card = HTML[HTML.index("function draftCard"):HTML.index("function renderUploadFeedback")]
    assert 'onclick="confirmSingle(${id},this)">录入</button>' in card
    assert 'id="draft-edit-btn-${id}" onclick="toggleDraftEdit(${id})">编辑</button>' in card
    assert card.index(">录入</button>") < card.index(">编辑</button>")


def test_confirm_single_reuses_batch_confirm_and_removes_card():
    """confirmSingle 不新造接口：单条 items 调 batch-confirm；成功去卡+反馈，
    其余卡留着（lastBatchIds 只去掉这一道）；失败留卡。"""
    fn = HTML[HTML.index("async function confirmSingle"):HTML.index("async function confirmSelected")]
    assert "api('/api/questions/batch-confirm'" in fn
    assert "items:[body]" in fn.replace(" ", "")
    assert "card.remove()" in fn
    assert "已入库 1 道" in fn
    assert "lastBatchIds=lastBatchIds.filter(x=>x!==id)" in fn
    assert "confirmBodyFor(id,fresh)" in fn  # 先拉最新值再组装，和批量同一组装口
    assert "alert('录入失败" in fn


def test_meta_line_shows_collected_at():
    """管理页/详情页的 metaLine：有 collected_at 显示“录入 <日期>”，
    老题没有才退回“建卡 <日期>”；识别卡本身还没入库，显示建卡时间。"""
    fn = HTML[HTML.index("function metaLine"):HTML.index("let subjectQs")]
    assert "q.collected_at" in fn and "录入 ${fmtDate(q.collected_at)}" in fn
    assert "建卡 ${fmtDate(q.created_at)}" in fn
    assert "metaLine(d,{stage:true,created:true" in HTML  # 详情页走同一 metaLine
    assert "metaLine(q,{stage:true,created:true" in HTML  # 管理列表走同一 metaLine
    view = HTML[HTML.index("function draftViewHtml"):HTML.index("function draftFormValues")]
    assert "建卡 ${fmtDate(q.created_at)}" in view
    assert "录入 ${fmtDate(q.created_at)}" not in HTML  # 不再拿建卡时间冒充录入时间


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
