"""文本录入验收（2026-12-04 Tristan 定）：
- 入口：学科页“文本录入”按钮，粘贴 DeepSeek 答复全文，点“拆卡”。
- 后端 POST /api/questions/text-entry（profile、subject、text），按
  “题号：”切分，每段解析 7 个字段（题目内容/配图/孩子答案/正确答案/
  教学反馈/错因/知识点）；解析不到的留空、不猜；题号/题目内容/孩子答案/
  正确答案/知识点缺失的标待补充（missing_fields），不直接入库。
- 做错的（AI 判错/错因非空/教学反馈含×）默认勾选，全对的默认不勾选；
  AI 没判、无错因、无× 的是待判断（is_wrong=None），默认不勾选；
  程序不按孩子答案≠正确答案勾选；拆完进待确认草稿，复用学科页原有
  确认流程（逐张核对/确认勾选/一键全部录入/清空未确认）。
- 第四组系统字段（孩子/学科/来源日期/题目类型/确认状态/掌握状态/
  复习记录）系统自动填，不从文本里取；无图，不切图。
- 入库关口在前端（confirmOne 按表单现值拦、confirmAll 跳过待补充卡）：
  后端 /confirm 仍允许正确答案为空（Word 文本卡兼容，见 confirm docstring），
  这里只验 missing_fields 标出、卡在待确认里。
不调 LLM、不联网。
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


def _clean(profile):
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


def _post_text(text, profile=1, subject="数学"):
    return client.post("/api/questions/text-entry",
                       json={"profile": profile, "subject": subject, "text": text})


# ---------- 第 1 版：中文冒号 + --- 分隔 + 字段跨行 ----------
TEXT_V1 = """以下是本次的建卡结果：
题号：19
题目内容：小明有 5 个苹果，吃了 2 个，
还剩几个？
配图：一个果盘里有 5 个苹果
孩子答案：2 个
正确答案：3 个
教学反馈：这道题做错了 ×，孩子把“吃了”理解成“还剩”。
错因：审题理解错误
知识点：一百以内减法
---
题号：20
题目内容：3+4=？
孩子答案：7
正确答案：7
教学反馈：做对了，继续保持。
错因：
知识点：加法口算
"""


def test_text_entry_v1_chinese_colons_and_separators():
    """第 1 版：中文冒号、每段 --- 分隔、引导语忽略、题目内容跨行续接；
    做错的默认勾选、全对的默认不勾选；错因对上固定 7 类就归类。"""
    _clean(1)
    r = _post_text(TEXT_V1)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognized_count"] == 2 and body["incomplete_count"] == 0
    assert body["recognition_status"] == "draft"
    qs = body["questions"]
    assert len(qs) == 2
    q19, q20 = qs
    assert q19["entry_source"] == "text-entry" and q19["text_entry_no"] == "19"
    assert "还剩几个？" in q19["question_text"]
    assert q19["student_answer"] == "2 个" and q19["correct_answer"] == "3 个"
    assert q19["figure_text"] == "一个果盘里有 5 个苹果"
    assert q19["teaching_feedback"].startswith("这道题做错了 ×")
    assert q19["error_type"] == "审题理解错误" and q19["error_reason"] == ""
    assert q19["knowledge_points"] == ["一百以内减法"]
    assert q19["missing_fields"] == []
    assert q19["is_wrong"] is True and body["questions"][0]["correctness"] == "wrong"
    assert q20["text_entry_no"] == "20"
    assert q20["student_answer"] == "7" and q20["correct_answer"] == "7"
    assert q20["is_wrong"] is None and q20["correctness"] == "unknown"  # AI 没判、无错因、无× → 待判断
    assert q20["error_type"] == "" and q20["error_reason"] == ""
    assert q20["missing_fields"] == []
    for q in qs:
        assert q["recognition_status"] == "draft"
        assert q["collection_status"] == "pending_collected"
        assert q["needs_review"] == 0
        assert q["original_image"] == "" and q["needs_manual_crop"] == 0
        assert q["original_sliced"] == 0
        assert q["question_type"] == ""  # 题目类型系统填，不从文本里取
    today = client.get("/api/today?profile=1").json()
    assert all(t["id"] not in (q19["id"], q20["id"]) for t in today["questions"])


# ---------- 第 2 版：英文冒号 + 无 --- 分隔 + 复合题号 ----------
TEXT_V2 = """题号:连线题
题目内容:把下列分数和小数连起来：0.5——1/2
（请把对应的连起来）
孩子答案:0.5——1/3
正确答案:0.5——1/2
教学反馈:连线题做错了 ×
错因:概念不清
知识点:分数与小数互化
题号:1-(1)
题目内容:2x+3=11，x=?
孩子答案:x=4
正确答案:x=4
教学反馈:全对 ✓
知识点:一元一次方程
"""


def test_text_entry_v2_english_colons_and_compound_numbers():
    """第 2 版：英文冒号、无 --- 分隔也拆得开；题号可以是“连线题”/
    “1-(1)”这种复合编号；有错因/× 的默认勾选，无判题信号的默认不勾选、
    标待判断；字段缺了整行（无错因行）也不影响其他字段。"""
    _clean(1)
    r = _post_text(TEXT_V2)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognized_count"] == 2 and body["incomplete_count"] == 0
    qs = body["questions"]
    q1, q2 = qs
    assert q1["text_entry_no"] == "连线题"
    assert "（请把对应的连起来）" in q1["question_text"]
    assert q1["student_answer"] == "0.5——1/3" and q1["correct_answer"] == "0.5——1/2"
    assert q1["is_wrong"] is True  # 教学反馈含×、错因非空
    assert q1["error_type"] == "概念不清"
    assert q1["knowledge_points"] == ["分数与小数互化"]
    assert q2["text_entry_no"] == "1-(1)"
    assert q2["is_wrong"] is None and q2["correctness"] == "unknown"  # AI 没判、无错因、无× → 待判断
    assert q2["error_type"] == "" and q2["error_reason"] == ""
    assert q2["missing_fields"] == []
    # 拆出的草稿在学科页列表里找得到（loadSubject 按档案+学科拉）
    listed = client.get("/api/questions?profile=1&subject=数学").json()
    assert {q1["id"], q2["id"]} <= {q["id"] for q in listed}
    assert all(q["entry_source"] == "text-entry" for q in listed
               if q["id"] in (q1["id"], q2["id"]))


# ---------- 第 3 版：缺失字段 + 反馈含× + 自由文本错因 ----------
TEXT_V3 = """题号：3-(1)
题目内容：一个长方形的长是 8 厘米，宽是 5 厘米，面积是多少？
配图：长方形示意图，长边标 8 厘米，宽边标 5 厘米
孩子答案：40 平方厘米
正确答案：40 平方厘米
教学反馈：单位写错了 ×，面积单位应该是平方厘米，孩子写成了厘米。
- 错因：单位没写对
知识点：长方形面积
---
题号：21
题目内容：9÷3=？
孩子答案：3
"""


def test_text_entry_v3_missing_fields_marked():
    """第 3 版：答案一致但教学反馈含“×”也算做错、默认勾选；自由文本错因
    对不上固定 7 类归“待判断”并留原文；缺正确答案/知识点的卡标待补充、
    needs_review=1；“- 错因：”这种列表符前缀也认。"""
    _clean(1)
    r = _post_text(TEXT_V3)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognized_count"] == 2 and body["incomplete_count"] == 1
    qs = body["questions"]
    q1, q2 = qs
    assert q1["text_entry_no"] == "3-(1)"
    assert q1["is_wrong"] is True  # 答案一致，但反馈含 ×
    assert q1["correctness"] == "wrong"  # correctness 跟判题走，不按字符串算
    assert q1["error_type"] == "书写表达错误" and q1["error_reason"] == "单位没写对"  # 描述文字按关键词映射最接近的分类，原文保留
    assert q1["figure_text"] == "长方形示意图，长边标 8 厘米，宽边标 5 厘米"
    assert q1["missing_fields"] == [] and q1["needs_review"] == 0
    assert q2["text_entry_no"] == "21"
    assert q2["question_text"] == "9÷3=？" and q2["student_answer"] == "3"
    assert q2["correct_answer"] == ""
    assert q2["missing_fields"] == ["correct_answer", "knowledge_points"]
    assert q2["needs_review"] == 1
    assert q2["is_wrong"] is None  # 没正确答案、AI 没判 → 待判断，不猜对错
    # 待补充的卡仍在待确认里，学科页拉得到
    got = client.get(f"/api/questions/{q2['id']}?profile=1").json()
    assert got["missing_fields"] == ["correct_answer", "knowledge_points"]
    assert got["collection_status"] == "pending_collected"


def test_text_entry_parser_unit():
    """解析器单测：题号空着不猜、段前引导语忽略、全空的段丢掉、
    知识点按顿号/逗号切、最多 3 个。"""
    entries = appmod.parse_text_entry(
        "先说两句引导语\n题号：\n题目内容：1+1=?\n孩子答案：2\n"
        "正确答案：2\n知识点：加法口算，十以内加法、进位加法；凑十法\n"
        "---\n题号：22\n---\n")
    assert len(entries) == 2  # 只有题号的 22 号段也留卡（全字段待补充），不丢
    e = entries[0]
    assert e["question_no"] == "" and e["question_text"] == "1+1=?"
    assert e["knowledge_points"] == ["加法口算", "十以内加法", "进位加法"]
    assert appmod._text_entry_missing(e) == []
    assert appmod._text_entry_is_wrong(e) is None
    e22 = entries[1]
    assert e22["question_no"] == "22"
    assert appmod._text_entry_missing(e22) == [
        "question_text", "student_answer", "correct_answer", "knowledge_points"]
    assert appmod.parse_text_entry("") == []
    assert appmod.parse_text_entry("没有题号的文本\n题目内容：1+1=?\n") == []


# ---------- 报错 ----------
def test_text_entry_rejects():
    """空文本 400；没“题号：”400；错科目 400；都不建卡。"""
    _clean(1)
    assert _post_text("").status_code == 400
    assert _post_text("   \n  ").status_code == 400
    r = _post_text("题目内容：1+1=?\n孩子答案：2\n正确答案：2\n")
    assert r.status_code == 400 and "题号" in r.text
    r = _post_text(TEXT_V1, subject="不存在的科目")
    assert r.status_code == 400
    assert client.get("/api/questions?profile=1").json() == []


# ---------- 确认流程复用 ----------
def test_text_entry_confirm_reuses_flow():
    """拆出的完整卡走原 /confirm 确认入库（可改错因/知识点/步骤）；
    待补充的卡在确认前仍是 pending_collected；分析任务已建（Worker 只补空字段）。"""
    _clean(1)
    qs = _post_text(TEXT_V1).json()["questions"]
    q19 = qs[0]
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM ai_tasks WHERE question_id=? AND task_type='analysis'",
                         (q19["id"],)).fetchone()[0] == 1
    r = client.post(f"/api/questions/{q19['id']}/confirm?profile=1", json={
        "question_text": q19["question_text"], "student_answer": "2 个",
        "correct_answer": "3 个", "error_type": "审题理解错误",
        "knowledge_points": ["一百以内减法"],
        "solution_steps": ["5-2=3"], "teaching_feedback": q19["teaching_feedback"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["collection_status"] == "collected"
    assert out["teaching_feedback"] == q19["teaching_feedback"]
    assert out["solution_steps"] == ["5-2=3"]
    # 第 20 道（全对）仍待确认，逐道确认互不影响
    got20 = client.get(f"/api/questions/{qs[1]['id']}?profile=1").json()
    assert got20["collection_status"] == "pending_collected"
    # 待补充的卡：确认前仍是草稿（入库关口在前端 confirmOne/confirmAll，
    # 这里只验卡的状态与 missing_fields 还在）
    q2 = _post_text(TEXT_V3).json()["questions"][1]
    assert q2["collection_status"] == "pending_collected"
    assert q2["missing_fields"] == ["correct_answer", "knowledge_points"]


# ---------- 前端：入口 + 拆卡 + 待补充显示/拦截 ----------
def test_frontend_text_entry():
    """文本录入按钮已撤（2026-12-05 只留上传图片、拍照两个入口）；后端
    /api/questions/text-entry 接口和旧行展示（textEntryExtraHtml、待补充）
    保留不动，老数据还能看、还能确认。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    # 入口已撤：按钮、弹窗函数都不在了
    for frag in ("btn-text-entry", "function showTextEntry",
                 "function submitTextEntry", "function cancelTextEntry",
                 "function refreshTextEntrySubjects"):
        assert frag not in html, f"removed text-entry fragment still present: {frag}"
    # 旧行展示保留：字段、待补充拦确认都还在（前端不再调 text-entry 接口，
    # 只有后端接口保留，老数据展示与确认走通用接口）
    for frag in ("function textEntryExtraHtml",
                 "function missingFieldNames", "d-fb-", "待补充",
                 "entry_source", "missing_fields", "text_entry_no",
                 "figure_text", "teaching_feedback"):
        assert frag in html, f"missing frontend fragment: {frag}"
    # setAddBtn 只管两个入口
    assert "const t=$('btn-text-entry')" not in html
    # 2026-12-05 17:37 Tristan 定：确认入库关口已去掉，待补充字段
    # 不再拦录入（进库后在错题管理里编辑补）；“待补充”标记仍在卡上提示。
    assert "还有待补充的字段" not in html
    assert "待补充：" in html


def test_text_entry_with_answer_not_uncertain():
    """文本路（2026-12-06 修误报）：贴的文本给了正确答案 → confident；
    没给正确答案 → uncertain（卡上提示填答案）。后端接口保留，前端入口已撤。"""
    _clean(1)
    text = """题号：1
题目内容：3+4=？
孩子答案：7
正确答案：7
知识点：加法口算
---
题号：2
题目内容：5+5=？
孩子答案：9
正确答案：
知识点：加法口算
"""
    r = _post_text(text)
    assert r.status_code == 200, r.text
    qs = r.json()["questions"]
    assert len(qs) == 2
    assert qs[0]["answer_status"] == "confident"
    assert qs[1]["answer_status"] == "uncertain"
