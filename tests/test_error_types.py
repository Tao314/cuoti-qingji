"""错因分类可配（2026-12-04 Tristan 定）：存在 error_types 表，设置页可改可加可删；
默认 ChatGPT 推荐 10 类 + 待判断（取代旧 7 类）；每类带解释+案例；删在用分类
须选接收分类批量迁移；AI 提示词里的清单从库里动态读（任务说明段，不写死进
格式段）；试卷/拍照录入先预览确认再识别；绿系按钮三档归一、绿大按钮已删。

共享测试库 /tmp/wq_test.db：改分类的测试用 fixture 快照 + 恢复 error_types 表，
并清掉 profile=1 的题，不污染后跑的测试。
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

NEW_10 = ("概念不清", "公式规则不熟", "知识点遗漏", "方法不会", "知识迁移困难",
          "审题理解错误", "思路判断错误", "计算操作错误", "书写表达错误", "注意检查不足")


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "question_relations", "ai_tasks",
                        "reviews", "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


@pytest.fixture(autouse=True)
def _restore_error_types():
    with appmod.conn() as c:
        snap = [dict(r) for r in c.execute("SELECT * FROM error_types ORDER BY id").fetchall()]
    yield
    _clean(1)
    with appmod.conn() as c:
        c.execute("DELETE FROM error_types")
        for r in snap:
            c.execute("INSERT INTO error_types (id, name, is_pending, sort_order, description, example)"
                      " VALUES (?,?,?,?,?,?)",
                      (r["id"], r["name"], r["is_pending"], r["sort_order"],
                       r["description"], r["example"]))


def _mk_q(error_type="计算操作错误", secondary=""):
    r = client.post("/api/questions/manual", json={
        "profile": 1, "subject": "数学", "question_text": "2(x+3)=14，x=?",
        "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    body = {"question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
            "correct_answer": "x=4", "error_type": error_type,
            "error_type_secondary": secondary, "knowledge_points": ["去括号"],
            "solution_steps": ["2x+6=14"]}
    r = client.post(f"/api/questions/{qid}/confirm?profile=1", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _types():
    r = client.get("/api/error-types")
    assert r.status_code == 200, r.text
    return r.json()


def _by_name(name):
    return next(t for t in _types() if t["name"] == name)


# ---------- 默认种子 ----------
def test_defaults_are_chatgpt_10_plus_pending():
    """默认就是 ChatGPT 推荐的 10 类 + 待判断（顺序、解释、案例齐全）。"""
    lst = _types()
    assert [t["name"] for t in lst] == [*NEW_10, "待判断"]
    assert [t["is_pending"] for t in lst] == [0] * 10 + [1]
    for t in lst[:-1]:
        assert (t["description"] or "").strip(), t["name"]
        assert (t["example"] or "").strip(), t["name"]
    assert "used_count" in lst[0]
    # 家长给的两个案例分对了类
    assert "12×8" in _by_name("计算操作错误")["example"]
    assert "12 抄成 21" in _by_name("注意检查不足")["example"]


def test_defaults_examples_cover_four_subjects():
    """每类案例按学科各一个：数学 / 语文 / 英语 / 科学（2026-12-04 Tristan 问
    “你只处理了数学？”后补）；待判断无案例。"""
    for t in _types():
        if t["name"] == "待判断":
            assert not (t["example"] or "").strip()
            continue
        ex = t["example"]
        for subj in ("数学：", "语文：", "英语：", "科学："):
            assert subj in ex, (t["name"], ex)
    # 各科各举一例对上类
    assert "把“比喻”和“拟人”分不清" in _by_name("概念不清")["example"]
    assert "studyed" in _by_name("公式规则不熟")["example"]
    assert "an apple" in _by_name("知识点遗漏")["example"]
    assert "串联还是并联" in _by_name("思路判断错误")["example"]
    assert "Co（钴）" in _by_name("书写表达错误")["example"]


def test_prompt_task_line_shows_four_subject_examples():
    """提示词清单里每类也带四科案例（AI 预选时按学科区分）。"""
    line = llm_mod.error_types_task_line(_types())
    for subj in ("数学：", "语文：", "英语：", "科学："):
        assert subj in line, subj
    assert "把“比喻”和“拟人”分不清" in line
    assert "12 抄成 21" in line


def test_migrate_old_math_only_example():
    """老库升级：案例还等于上一版数学单案例的行换成四科案例；
    家长改过的案例不动；迁移幂等。"""
    old = appmod.OLD_ERROR_TYPE_EXAMPLES["计算操作错误"]
    edited = "家长改过的案例，只改了这一行。"
    with appmod.conn() as c:
        c.execute("UPDATE error_types SET example=? WHERE name=?", (old, "计算操作错误"))
        c.execute("UPDATE error_types SET example=? WHERE name=?", (edited, "注意检查不足"))
        appmod._seed_error_types(c)
        appmod._seed_error_types(c)
    assert "语文：" in _by_name("计算操作错误")["example"]
    assert "科学：" in _by_name("计算操作错误")["example"]
    assert _by_name("注意检查不足")["example"] == edited


# ---------- 增 / 改名 / 删空分类 ----------
def test_create_rename_delete_empty():
    r = client.post("/api/error-types", json={
        "name": "审题不细", "description": "题目没看仔细。", "example": "把“最多”看成“最少”。"})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    assert r.json()["description"] == "题目没看仔细。"
    assert r.json()["example"] == "把“最多”看成“最少”。"
    r = client.put(f"/api/error-types/{tid}", json={
        "name": "审题不仔细", "description": "题目要求没看对。",
        "example": "把“最少”看成“最多”。"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "审题不仔细" and r.json()["description"] == "题目要求没看对。"
    r = client.delete(f"/api/error-types/{tid}")
    assert r.status_code == 200, r.text
    assert r.json()["moved_questions"] == 0
    assert "审题不仔细" not in [t["name"] for t in _types()]
    # 重名拒绝
    assert client.post("/api/error-types", json={"name": "概念不清"}).status_code == 400
    assert client.post("/api/error-types", json={"name": "  "}).status_code == 400


def test_pending_cannot_rename_or_delete():
    pend = next(t for t in _types() if t["is_pending"])
    assert client.put(f"/api/error-types/{pend['id']}",
                      json={"name": "还没定"}).status_code == 400
    assert client.delete(f"/api/error-types/{pend['id']}").status_code == 400
    assert client.delete("/api/error-types/999999").status_code == 404


# ---------- 删在用分类：无接收分类被拒，有接收分类批量迁移 ----------
def test_delete_used_requires_reassign_then_moves():
    _clean(1)
    # 共享测试库里别的档案可能留有同错因的题，先清掉，保证“2 道在用”计数准
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute(
            "SELECT id FROM questions WHERE error_type='计算操作错误'")]
        for qid in qids:
            for tbl in ("question_knowledge_points", "question_relations", "ai_tasks",
                        "reviews", "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE error_type='计算操作错误'")
    q1 = _mk_q("计算操作错误")
    q2 = _mk_q("计算操作错误", secondary="审题理解错误")
    tid = _by_name("计算操作错误")["id"]
    target = _by_name("审题理解错误")["id"]
    r = client.delete(f"/api/error-types/{tid}")
    assert r.status_code == 400, r.text
    assert "2" in r.json()["detail"]  # 2 道题在用
    r = client.delete(f"/api/error-types/{tid}?reassign_to={target}")
    assert r.status_code == 200, r.text
    assert r.json()["moved_questions"] == 2
    for qid in (q1["id"], q2["id"]):
        got = client.get(f"/api/questions/{qid}?profile=1").json()
        assert got["error_type"] == "审题理解错误", got
    # q2 的次错因和新主错因撞名，留空
    assert client.get(f"/api/questions/{q2['id']}?profile=1").json()["error_type_secondary"] == ""
    assert "计算操作错误" not in [t["name"] for t in _types()]


def test_rename_syncs_questions():
    _clean(1)
    q = _mk_q("计算操作错误")
    tid = _by_name("计算操作错误")["id"]
    r = client.put(f"/api/error-types/{tid}", json={"name": "计算不仔细"})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["error_type"] == "计算不仔细"
    assert "计算操作错误" not in [t["name"] for t in _types()]


# ---------- 未知错因不 400，归待判断 ----------
def test_unknown_error_type_maps_to_pending():
    _clean(1)
    r = client.post("/api/questions/manual", json={
        "profile": 1, "subject": "数学", "question_text": "2(x+3)=14，x=?",
        "student_answer": "2x+3=14", "correct_answer": "x=4"})
    qid = r.json()["id"]
    r = client.post(f"/api/questions/{qid}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "error_type": "公式记错了"})
    assert r.status_code == 200, r.text
    assert r.json()["error_type"] == "待判断"


# ---------- 关键词映射按新 10 类重做 ----------
def test_classify_new_mapping():
    assert appmod._classify_error_type("计算时进位算错了") == "计算操作错误"
    assert appmod._classify_error_type("概念没弄懂") == "概念不清"
    assert appmod._classify_error_type("把公式给忘了") == "公式规则不熟"
    assert appmod._classify_error_type("漏了一个条件没考虑") == "知识点遗漏"
    assert appmod._classify_error_type("换个问法就不会做了") == "知识迁移困难"
    assert appmod._classify_error_type("看错题目要求") == "审题理解错误"
    assert appmod._classify_error_type("粗心大意没检查") == "注意检查不足"
    assert appmod._classify_error_type("完全看不出哪里错") == "待判断"
    # 旧类名按关键词映射到最接近的新类
    assert appmod._classify_error_type("知识遗忘") == "公式规则不熟"
    assert appmod._classify_error_type("方法错误") == "方法不会"
    assert appmod._classify_error_type("粗心失误") == "注意检查不足"


def test_apply_analysis_prefers_ai_error_type():
    """分析回填：AI 从清单里选的优先；旧名映射到新类；映射不了归待判断、原文保留。"""
    _clean(1)
    r = client.post("/api/questions/manual", json={
        "profile": 1, "subject": "数学", "question_text": "2(x+3)=14，x=?",
        "student_answer": "2x+3=14", "correct_answer": "x=4"})
    qid = r.json()["id"]
    with appmod.conn() as c:
        assert appmod._apply_analysis_result(
            c, qid, {"error_reason": "看错了题目要求", "error_type": "审题理解错误",
                     "knowledge_points": [], "solution_steps": []})
        got = dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    assert got["error_type"] == "审题理解错误"
    assert got["ai_error_type"] == "审题理解错误"
    with appmod.conn() as c:
        c.execute("UPDATE questions SET error_type='', ai_error_type='', error_reason='' WHERE id=?", (qid,))
        assert appmod._apply_analysis_result(
            c, qid, {"error_reason": "算错了", "error_type": "计算错误",
                     "knowledge_points": [], "solution_steps": []})
        got = dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    assert got["error_type"] == "计算操作错误"  # 旧名映射到新类
    with appmod.conn() as c:
        c.execute("UPDATE questions SET error_type='', ai_error_type='', error_reason='' WHERE id=?", (qid,))
        assert appmod._apply_analysis_result(
            c, qid, {"error_reason": "完全看不出哪里错", "error_type": "瞎编的错因",
                     "knowledge_points": [], "solution_steps": []})
        got = dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    assert got["error_type"] == "待判断"
    assert got["error_reason"] == "完全看不出哪里错"  # 原文保留


# ---------- 提示词：清单在任务说明段动态拼，格式段不写死 ----------
def test_prompt_list_dynamic_in_task_segment():
    rows = [{"name": "自定义A", "description": "自定义含义。", "example": "自定义案例。"},
            {"name": "待判断", "description": "", "example": ""}]
    # paper 不走 build_system_prompt（2026-12-05：整页只发原文）
    for key in ("recognize", "analyze"):
        s = llm_mod.build_system_prompt(key, error_types=rows)
        task, _, fmt = s.partition("以下输出格式")
        assert "错因分类清单" in task, key
        assert "自定义A" in task and "自定义含义" in task and "自定义案例" in task, key
        assert "自定义A" not in fmt, key  # 清单不写死进格式段
        assert "知识遗忘" not in s, key
    # 默认清单是新 10 类
    s = llm_mod.build_system_prompt("recognize")
    assert all(n in s for n in NEW_10)
    assert "知识遗忘" not in s and "粗心失误" not in s
    # paper 不发格式约束：整页只发 Tristan 原文（见回归测试）；
    # 任务说明里“关联小题算一道题”仍在
    assert "如果几道题目有关联性，那么它们算作一道题目" in llm_mod.PAPER_TASK_PROMPT
    # 单题规范化认自定义分类，不在清单里的归待判断
    item = llm_mod._normalize_recognize_item(
        {"question_text": "t", "error_type": "自定义A", "error_type_secondary": "待判断"}, rows)
    assert item["error_type"] == "自定义A" and item["error_type_secondary"] == ""
    item = llm_mod._normalize_recognize_item(
        {"question_text": "t", "error_type": "瞎编", "error_type_secondary": "自定义A"}, rows)
    assert item["error_type"] == "待判断" and item["error_type_secondary"] == "自定义A"


def test_analyze_returns_error_type(monkeypatch):
    async def fake_call(model, messages, base_url, api_key, **kw):
        return json.dumps({"error_reason": "看错了题目要求", "error_type": "审题理解错误",
                           "error_type_secondary": "", "knowledge_points": [],
                           "solution_steps": ["2x+6=14"]})
    monkeypatch.setattr(llm_mod, "_call", fake_call)
    out = asyncio.run(llm_mod.analyze_question("2(x+3)=14，x=?", "2x+3=14"))
    assert out["error_type"] == "审题理解错误"
    assert out["error_reason"] == "看错了题目要求"


# ---------- 前端冒烟 ----------
def test_frontend_error_types_menu_and_preview_and_buttons():
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    # 设置二级菜单新增“错因分类”，卡片默认隐藏
    assert "showSettingsPage('error-types')" in html
    assert "'error-types':'settings-card-errortypes'" in html
    i = html.index('id="settings-card-errortypes"')
    assert 'style="display:none"' in html[i:i + 120]
    for frag in ("loadErrorTypes()", "loadErrorTypesAdmin()", "addErrorType()",
                 "saveErrorType(", "showErrorTypeDel(", "delErrorType(",
                 "et-new-name", "et-new-desc", "et-new-ex", "errortypes-list"):
        assert frag in html, frag
    # 下拉读接口，不再读旧写死列表
    assert "api('/api/error-types')" in html
    assert "知识遗忘" not in html
    assert "计算操作错误" in html and "注意检查不足" in html
    # 上传/拍照录入：先预览确认再识别，共用同一套流程
    for frag in ("function showEntryPreview", "function cancelEntryPreview",
                 "function confirmEntryPreview", "function photoEntry",
                 "function cameraPhoto", "确认", "取消"):
        assert frag in html, frag
    assert "showEntryPreview(files,'upload')" in html
    assert "showEntryPreview(files,'camera')" in html
    # 绿大按钮已删，只留两个入口（2026-12-05：上传图片、拍照）
    assert "＋ 添加错题" not in html
    assert 'id="btn-add"' not in html
    for frag in ("btn-upload", "btn-camera"):
        assert frag in html, frag
    for frag in ("btn-direct-entry", "btn-paper-entry", "btn-text-entry"):
        assert frag not in html, frag
    # 按钮三档归一：CSS 里只有一套主/次/危险 + 小按钮 + 图标按钮，不再有内联尺寸
    assert "button.sm{min-height:32px;padding:4px 10px}" in html
    assert "button.danger{background:#fff;color:#B42318;border:1px solid #FECDC2}" in html
    assert "button.icon{width:40px;height:40px;min-height:40px" in html
    assert 'style="min-height:32px' not in html
    assert 'class="add"' not in html
