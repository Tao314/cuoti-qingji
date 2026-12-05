"""选择题选项 ABCD 编号丢失修复验收（2026-12-04 Tristan 截图报）：
生物选择题选项显示成裸文本，A/B/C/D 编号没了。
- llm._normalize_options：裸选项按顺序补 A. B. C. …；已有 "A、"/"B) " 等
  写法归一化成 "A. "；已有 "A. " 不动；空仍 []；去空去重、最多 8 个。
- 三路解析（vision / recognize / paper 共用 recognize 规范化）都用它；
  三个 FORMAT_PROMPT 都要求选项带编号。
- app.py 入库前复用同一函数：_save_draft_rows、_apply_recognize_result、
  重识、确认、PUT 编辑、Muse 审核；旧裸数据确认/编辑保存时自动补编号。
- 前端：选项编辑框标签带编号提示；确认时缺编号的行列出来拦住，不静默猜。
_llm 层全部 mock，不联网、不用真 Key。
"""
import asyncio
import io
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

BARE = ["吸气1次", "呼气1次", "吸气和呼气各1次"]
LETTERED = ["A. 吸气1次", "B. 呼气1次", "C. 吸气和呼气各1次"]


def _clean(profile):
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


def _img_bytes():
    b = io.BytesIO()
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


# ---------- llm._normalize_options ----------
def test_normalize_options_bare_gets_letters():
    assert llm_mod._normalize_options(BARE) == LETTERED


def test_normalize_options_variants_unified():
    assert llm_mod._normalize_options(["A、吸气1次", "B) 呼气1次", "C．吸气和呼气各1次"]) == LETTERED
    assert llm_mod._normalize_options(["a 吸气1次", "b: 呼气1次"]) == \
        ["A. 吸气1次", "B. 呼气1次"]
    assert llm_mod._normalize_options(LETTERED) == LETTERED  # 已有 "A. " 不动


def test_normalize_options_empty_dedup_cap():
    assert llm_mod._normalize_options([]) == []
    assert llm_mod._normalize_options(None) == []
    assert llm_mod._normalize_options(["", "  ", "A. x", "A. x", "B. y"]) == ["A. x", "B. y"]
    assert llm_mod._normalize_options([f"选项{i}" for i in range(10)]) == \
        [f"{chr(ord('A') + i)}. 选项{i}" for i in range(8)]  # 最多 8 个 A-H
    # 混合：已有编号的保留字母，裸的按顺序接在后面
    assert llm_mod._normalize_options(["B. 乙", "丙"]) == ["B. 乙", "C. 丙"]


def test_vision_and_recognize_normalize_bare_options():
    item = llm_mod._normalize_vision_item(
        {"question_text": "呼吸一次指？", "student_answer": "A",
         "correct_answer": "C", "options": BARE})
    assert item["options"] == LETTERED
    rec = llm_mod._normalize_recognize_item(
        {"question_text": "呼吸一次指？", "student_answer": "A",
         "correct_answer": "C", "options": BARE})
    assert rec["options"] == LETTERED  # paper 整页解析复用同一函数


def test_prompts_require_option_letters():
    # PAPER_FORMAT_PROMPT 已删（2026-12-05：整页识别不发格式约束，只发原文）
    for name in ("VISION_FORMAT_PROMPT", "RECOGNIZE_FORMAT_PROMPT"):
        p = getattr(llm_mod, name)
        assert 'options' in p and '"A. xxx"' in p, name


def test_vision_extract_bare_options_end_to_end(monkeypatch, tmp_path):
    """视觉整轮：模型回裸选项 → vision_extract 出来的就是带编号的。"""
    async def fake_fallback(messages, config, total_timeout, **kw):
        return json.dumps({"questions": [
            {"question_text": "呼吸一次指？", "student_answer": "A",
             "correct_answer": "C", "is_wrong": True, "options": BARE,
             "bbox": [0, 0, 500, 500], "bbox_status": "ok",
             "answer_status": "confident"}]}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_img_bytes())
    out = asyncio.run(llm_mod.vision_extract(
        str(img), subject_hint="生物", config={"provider": "deepseek", "base_url": "x",
                                               "api_key": "k", "vision_model": "m"}))
    assert out["questions"][0]["options"] == LETTERED


# ---------- app.py 入库：直接录入 / 确认 / 编辑 ----------
def _bare_item(**over):
    item = {"question_text": "呼吸一次指什么？", "student_answer": "A",
            "correct_answer": "C", "is_wrong": True, "options": list(BARE),
            "error_type": "概念不清", "error_type_secondary": "",
            "error_reason": "", "knowledge_points": [],
            "solution_steps": [], "answer_status": "confident",
            "ai_raw_json": "{}", "vision_model_used": "x"}
    item.update(over)
    return item


def test_direct_entry_bare_options_stored_lettered(monkeypatch):
    """模型返回裸选项 → 直接录入入库即带编号，不再是裸文本。"""
    _clean(1)

    async def _ok(*a, **k):
        return _bare_item()
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _ok)
    r = client.post("/api/questions/direct-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["questions"][0]["options"] == LETTERED


def _set_bare_options(qid):
    with appmod.conn() as c:  # 模拟旧数据：库里已丢编号的题
        c.execute("UPDATE questions SET options=? WHERE id=?",
                  (json.dumps(BARE, ensure_ascii=False), qid))


def test_confirm_old_bare_options_get_letters(monkeypatch):
    """已有丢编号的题：确认保存时自动按顺序补编号，不写迁移脚本改生产库。"""
    _clean(1)

    async def _ok(*a, **k):
        return _bare_item()
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _ok)
    q = client.post("/api/questions/direct-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")}).json()["questions"][0]
    _set_bare_options(q["id"])
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "呼吸一次指什么？", "student_answer": "A",
        "correct_answer": "C", "options": list(BARE)})
    assert r.status_code == 200, r.text
    assert r.json()["options"] == LETTERED


def test_put_edit_bare_options_get_letters(monkeypatch):
    """编辑保存裸选项同样归一化；空选项仍 []。"""
    _clean(1)

    async def _ok(*a, **k):
        return _bare_item()
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _ok)
    q = client.post("/api/questions/direct-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")}).json()["questions"][0]
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"options": ["A、吸气1次", "B) 呼气1次", "吸气和呼气各1次"]})
    assert r.status_code == 200, r.text
    assert r.json()["options"] == LETTERED
    r = client.put(f"/api/questions/{q['id']}?profile=1", json={"options": []})
    assert r.status_code == 200, r.text
    assert r.json()["options"] == []


def test_options_missing_letters_allows_space_after_letter():
    """回归（2026-12-04 Tristan 实报第 464 题）：选项明明带编号却报缺编号。

    根因是前端 optionsMissingLetters 正则要求标点后紧跟非空格字符，
    而正常选项 “A. 尽情” 点后有个空格，每行都被误判。
    带空格的四行能确认，裸的四行仍被拦（跑 frontend_smoke.js 的第 10 步）。
    """
    root = os.path.dirname(os.path.dirname(__file__))
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=root, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FRONTEND_SMOKE_PASS" in r.stdout


# ---------- 前端：标签 + 确认拦缺编号 + 重练/显示走 cleanHtml ----------
def test_frontend_option_letter_hint_and_confirm_guard():
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    # 两个选项编辑框标签都带编号提示
    assert html.count("选项（印刷选项，每行一个，带 A. B. C. D. 编号）") == 2
    # 2026-12-05 17:37 Tristan 定：确认入库关口已去掉，选项缺编号
    # 不再拦录入；编号提示仍在编辑框标签上，缺编号的行照常进库。
    assert "function optionsMissingMsg" in html
    assert "选项缺编号，请先补上 A. B. C. D. 再确认" in html
    assert "optionsMissingMsg(_opts)" not in html
    assert "optionsMissingMsg(q.options||[])" not in html
    # 重练/显示用 cleanHtml 原样渲染选项：带编号的选项照常显示；
    # 选项先经 splitStemOptions 拆分（数组优先、没有就拆题干里嵌着的选项）
    # 再 .map，每项一个 div、一行一个（2026-12-05 23:18/23:19 Tristan 定）。
    assert "function cleanHtml(q,delFig)" in html  # 配图可逐张删，delFig 控制删除按钮
    assert "normStrList(q.options)" in html
    assert "_sp.opts.map(o=>`<div>${mathHtml(o)}</div>`)" in html
