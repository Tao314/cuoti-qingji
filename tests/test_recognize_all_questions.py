"""识别范围改成所有题目，用户自己选哪些进题库（2026-12-02 Tristan 定）。

以前只认做错的题；现在图上所有题目都认（全对/做错/没做都进结果），每道带
is_wrong（做错了 true，全对/没做 false，没判就是 None=待判断），草稿卡上
做错的默认勾选、全对/没做/待判断的默认不勾选，底部“确认勾选的题”只确认
勾选的，未勾选的留在草稿里。
is_wrong 存 questions.is_wrong 列（可空，NULL=待判断）。
_llm 层全部 mock，不联网、不用真 Key；上传直接识别（vision_recognize_card），
一张图一道题，判对错只认模型给的 is_wrong。
"""
import asyncio
import io
import json
import os
import sys

from PIL import Image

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
ROOT = os.path.dirname(os.path.dirname(__file__))


def _img():
    b = io.BytesIO()
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _upload_one(monkeypatch, item):
    """上传一张单题图：直接识别填文本 + 判对错，返回 1 张卡。"""
    out = dict(item)
    out.setdefault("options", [])
    out.setdefault("error_type", "待判断")
    out.setdefault("error_reason", "")
    out.setdefault("answer_status", "confident")
    out["ai_raw_json"] = "{}"
    out["vision_model_used"] = "deepseek-flash"

    async def fake(*a, **k):
        return dict(out)

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()["questions"][0]


def _recognize(monkeypatch, qid, item):
    """第二步识别：re_recognize 填文本 + is_wrong。"""
    async def fake(*a, **k):
        return {"questions": [item], "recognition_warnings": [],
                "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake)
    r = client.post(f"/api/questions/{qid}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    return r.json()


def _run_extract(monkeypatch, tmp_path, raw, subject_hint="语文"):
    async def fake_fallback(messages, config, total_timeout, **kw):
        return raw, "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_img())
    return asyncio.run(llm_mod.vision_extract(
        str(img), subject_hint=subject_hint,
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"}))


def _item(i, wrong=True, subject="语文"):
    # wrong=True：错解 D ≠ 答案 B；wrong=False：孩子答案就是 B，全对
    return {"subject": subject, "question_text": f"第 {i} 题：选出读音正确的一项",
            "question_type": "选择题", "student_answer": "D" if wrong else "B",
            "correct_answer": "B", "knowledge_points": ["拼音"],
            "solution_steps": ["看拼音"], "confidence": "high",
            "needs_review": False, "is_wrong": wrong,
            "bbox": [0, 0, 1000, 1000]}


def test_vision_extract_keeps_explicit_is_wrong(monkeypatch, tmp_path):
    """模型显式回 is_wrong：做错 true、全对 false、没做（答案空）时模型显式
    回 false，原样保留。"""
    raw = json.dumps({"questions": [
        {"question_text": "第 1 题", "student_answer": "D", "correct_answer": "B",
         "knowledge_points": ["拼音"], "is_wrong": True},
        {"question_text": "第 2 题", "student_answer": "B", "correct_answer": "B",
         "knowledge_points": ["拼音"], "is_wrong": False},
        {"question_text": "第 3 题", "student_answer": "", "correct_answer": "A",
         "knowledge_points": ["字词"], "is_wrong": False}],
        "recognition_warnings": []}, ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw)
    assert [q["is_wrong"] for q in out["questions"]] == [True, False, False]
    assert out["is_wrong"] is True  # 顶层保留第一道题


def test_vision_extract_missing_is_wrong_is_unknown(monkeypatch, tmp_path):
    """没回 is_wrong 就是待判断（None），程序不猜、不默认判错；
    没写答案的题也不由程序判成没做，只标待判断。"""
    raw = json.dumps({"questions": [
        {"question_text": "第 1 题", "student_answer": "D", "correct_answer": "B",
         "knowledge_points": ["拼音"]},
        {"question_text": "第 2 题", "student_answer": "B", "correct_answer": "B",
         "knowledge_points": ["拼音"]},
        {"question_text": "第 3 题", "student_answer": "", "correct_answer": "A",
         "knowledge_points": ["字词"]}]}, ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw)
    assert [q["is_wrong"] for q in out["questions"]] == [None, None, None]


def test_upload_all_questions_created_with_is_wrong(monkeypatch):
    """上传端到端：3 张单题图各认 1 道，2 道做错、1 道全对，
    is_wrong 以模型给的为准存下来带回前端；识别失败的卡 is_wrong 是待判断
    （None，还没判对错）。"""
    got = [_upload_one(monkeypatch, _item(1, True)),
           _upload_one(monkeypatch, _item(2, True)),
           _upload_one(monkeypatch, _item(3, False))]
    assert [q["is_wrong"] for q in got] == [True, True, False]
    # 库里读出来也是布尔值（row2dict 把 0/1 转成 bool）
    for q in got:
        out = client.get(f"/api/questions/{q['id']}?profile=1").json()
        assert out["is_wrong"] is q["is_wrong"]
    # 识别失败的卡：还没判对错，is_wrong 是待判断（None）
    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.json()["questions"][0]["is_wrong"] is None


def test_confirm_only_checked_questions_enter_bank(monkeypatch):
    """只确认勾选的才进题库：前端 confirmSelected 只调勾选的 id；这里直接验接口——
    确认做错的那道后它变 confirmed，全对那道不确认仍是 draft。"""
    wrong_q = _upload_one(monkeypatch, _item(1, True))
    right_q = _upload_one(monkeypatch, _item(2, False))
    r = client.post(f"/api/questions/{wrong_q['id']}/confirm?profile=1",
                    json={"question_text": "第 1 题：选出读音正确的一项",
                          "correct_answer": "B"})
    assert r.status_code == 200, r.text
    assert r.json()["recognition_status"] == "confirmed"
    assert client.get(f"/api/questions/{right_q['id']}?profile=1").json()[
        "recognition_status"] == "draft"


def test_re_recognize_updates_is_wrong(monkeypatch):
    """重识更新 is_wrong：原题是做错的，重识后模型说全对，库里跟着变 false。"""
    q = _upload_one(monkeypatch, _item(1, True))
    qid = q["id"]
    assert q["is_wrong"] is True
    assert _recognize(monkeypatch, qid, _item(1, True))["is_wrong"] is True
    assert _recognize(monkeypatch, qid, _item(1, False))["is_wrong"] is False


def test_rows_without_is_wrong_read_unknown():
    """没写 is_wrong 列就插的行（模拟旧版本数据），读出来是待判断（None），
    不再默认当做错。"""
    with appmod.conn() as c:
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_text, correct_answer,
                 original_image, recognition_status, confidence, needs_review)
               VALUES (?,?,?,?,?,?,?,?)""",
            (1, "语文", "老版本建的题", "B", "1/x.jpg", "draft", "low", 1))
        qid = cur.lastrowid
    got = client.get(f"/api/questions/{qid}?profile=1").json()
    assert got["is_wrong"] is None


def test_frontend_draft_card_default_checked_by_is_wrong():
    """前端静态：草稿卡勾选按 is_wrong——做错默认勾选、全对/没做/待判断默认
    不勾选，卡上标明“做错了”/“全对”/“没做”/“待判断”；确认按钮文案同步改了。"""
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    assert "q.is_wrong" in html
    assert "做错了" in html and "全对/没做" in html and "待判断" in html
    assert "做错的默认勾选，全对/没做/待判断的默认不勾选" in html
    assert "默认全勾" not in html
    # 旧的“只认做错的题”文案不再出现
    assert "没有识别出做错的题" not in html
    assert "只认做错的题" not in html
