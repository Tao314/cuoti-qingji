"""切片原图摆正（2026-12-03 Tristan 定：切片存档的题目要“转正”是指图片
方向要摆正，方便后期阅读）：
- 保存时按 EXIF 方向自动摆正；EXIF 没有方向信息时，用视觉模型给的
  image_rotation（顶层字段，顺时针转多少度文字才摆正）摆正；摆不正的
  标 orientation_status='unknown'，审核页显示“方向待确认”。
- 审核页每张原图有左转/右转 90° 按钮（POST /api/questions/{id}/rotate），
  只动图片文件，不动文本、不动审核状态；转完记 'confirmed'。
- 干净文本不受方向影响。
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import asyncio  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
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


def _half_img_bytes(w=200, h=100):
    """左半红、右半蓝的图：转完看哪一半在上面，就知道转的方向对不对。"""
    im = Image.new("RGB", (w, h), "blue")
    red = Image.new("RGB", (w // 2, h), "red")
    im.paste(red, (0, 0))
    b = io.BytesIO()
    im.save(b, "JPEG")
    return b.getvalue()


def _img_exif_bytes(w=100, h=50, orientation=6):
    b = io.BytesIO()
    im = Image.new("RGB", (w, h), "white")
    exif = Image.Exif()
    exif[274] = orientation
    im.save(b, "JPEG", exif=exif)
    return b.getvalue()


def _upload(data, monkeypatch, vision):
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", vision)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", data, "image/jpeg")})
    assert r.status_code == 200, r.text
    qs = r.json()["questions"]
    assert len(qs) == 1
    return qs[0]


def _vision(rotation):
    async def fake(path, *a, **k):
        out = {"questions": [
            {"question_text": "第一题：2+3=?", "student_answer": "6", "is_wrong": True,
             "bbox": [0, 0, 1000, 1000]}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "x"}
        if rotation is not None:
            out["image_rotation"] = rotation
        return out
    return fake


# ---------- 方向解析 ----------
def test_parse_image_rotation():
    assert llm_mod._parse_image_rotation(90) == 90
    assert llm_mod._parse_image_rotation("270") == 270
    assert llm_mod._parse_image_rotation(0) == 0
    assert llm_mod._parse_image_rotation(None) is None
    assert llm_mod._parse_image_rotation("abc") is None
    assert llm_mod._parse_image_rotation(45) is None
    assert llm_mod._parse_image_rotation(360) is None


def test_vision_extract_returns_top_level_image_rotation(monkeypatch, tmp_path):
    async def fake_fallback(messages, config, total_timeout, **kw):
        raw = ('{"image_rotation": 90, "questions": [{"question_text": "2+3=?",'
               ' "student_answer": "6", "is_wrong": true}]}')
        return raw, "deepseek-flash"
    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_half_img_bytes())
    out = asyncio.run(llm_mod.vision_extract(
        str(img), subject_hint="数学",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"}))
    assert out["image_rotation"] == 90
    # 没给方向就是 None，不猜
    async def fake_fallback2(messages, config, total_timeout, **kw):
        return ('{"questions": [{"question_text": "2+3=?", "student_answer": "6",'
                ' "is_wrong": true}]}'), "deepseek-flash"
    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback2)
    out = asyncio.run(llm_mod.vision_extract(
        str(img), subject_hint="数学",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"}))
    assert out["image_rotation"] is None


# ---------- EXIF ----------
def test_exif_orientation_and_compress_return(tmp_path):
    src = tmp_path / "exif.jpg"
    src.write_bytes(_img_exif_bytes(100, 50, 6))
    assert appmod._exif_orientation(src) == 6
    dst = tmp_path / "out.jpg"
    # 有 EXIF：压缩返回 True，100x50 横拍图按 EXIF 转正成 50x100
    assert appmod._compress_image(src, dst) is True
    assert Image.open(dst).size == (50, 100)
    # 没 EXIF：返回 False，方向没法凭空判断
    src2 = tmp_path / "noexif.jpg"
    src2.write_bytes(_half_img_bytes())
    assert appmod._exif_orientation(src2) is None
    dst2 = tmp_path / "out2.jpg"
    assert appmod._compress_image(src2, dst2) is False


# ---------- 手动旋转只动图片 ----------
def test_rotate_image_file_left_right(tmp_path):
    p = tmp_path / "r.jpg"
    p.write_bytes(_half_img_bytes(200, 100))
    # 左转（逆时针 90°）：左半红变成下半红
    assert appmod._rotate_image_file(p, "left") is True
    im = Image.open(p)
    assert im.size == (100, 200)
    assert im.getpixel((50, 150))[0] > 200  # 下面是红
    assert im.getpixel((50, 50))[2] > 200   # 上面是蓝
    # 右转转回去
    assert appmod._rotate_image_file(p, "right") is True
    im = Image.open(p)
    assert im.size == (200, 100)
    assert im.getpixel((10, 50))[0] > 200
    assert appmod._rotate_image_file(p, "up") is False


# ---------- 上传：EXIF / 模型方向 / 待确认 ----------
def test_upload_with_exif_is_ok(monkeypatch):
    q = _upload(_img_exif_bytes(100, 50, 6), monkeypatch, _vision(None))
    assert q["orientation_status"] == "ok"
    assert q["original_image"].endswith("-crop.jpg")
    # EXIF 6：100x50 横拍图转正成 50x100 再裁，切片也是 50x100
    assert Image.open(appmod.UPLOAD_DIR / q["original_image"]).size == (50, 100)


def test_upload_vision_rotation_turns_slice_upright(monkeypatch):
    # 没 EXIF 的 200x100 图，模型说顺时针转 90° 文字才正：
    # 切片先裁 200x100、再顺时针转 90° 成 100x200，左半红变上半红。
    q = _upload(_half_img_bytes(200, 100), monkeypatch, _vision(90))
    assert q["orientation_status"] == "ok"
    im = Image.open(appmod.UPLOAD_DIR / q["original_image"])
    assert im.size == (100, 200)
    assert im.getpixel((50, 10))[0] > 200   # 上面是红
    assert im.getpixel((50, 190))[2] > 200  # 下面是蓝
    # 干净文本不受方向影响
    assert q["question_text"] == "第一题：2+3=?"


def test_upload_no_exif_no_rotation_is_unknown(monkeypatch):
    # 没 EXIF、模型也没给方向：摆不正，标“方向待确认”，不猜。
    q = _upload(_half_img_bytes(200, 100), monkeypatch, _vision(None))
    assert q["orientation_status"] == "unknown"
    assert Image.open(appmod.UPLOAD_DIR / q["original_image"]).size == (200, 100)


# ---------- 审核页手动旋转 ----------
def test_rotate_endpoint_turns_slice_and_keeps_text(monkeypatch):
    q = _upload(_half_img_bytes(200, 100), monkeypatch, _vision(None))
    assert q["orientation_status"] == "unknown"
    path = appmod.UPLOAD_DIR / q["original_image"]
    r = client.post(f"/api/questions/{q['id']}/rotate",
                    json={"profile": 1, "direction": "left"})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["orientation_status"] == "confirmed"
    assert Image.open(path).size == (100, 200)
    # 只动图片：文本、判题、两道审核状态都不动
    assert got["question_text"] == "第一题：2+3=?"
    assert got["is_wrong"] is True
    assert got["muse_reviewed"] == 0 and got["parent_reviewed"] == 0
    # 再右转转回去
    r = client.post(f"/api/questions/{q['id']}/rotate",
                    json={"profile": 1, "direction": "right"})
    assert r.status_code == 200, r.text
    assert Image.open(path).size == (200, 100)
    # 非法方向、没图的题都 400
    r = client.post(f"/api/questions/{q['id']}/rotate",
                    json={"profile": 1, "direction": "up"})
    assert r.status_code == 400
    r = client.post("/api/questions/manual", json={
        "profile": 1, "subject": "数学", "question_text": "手写题"})
    mid = r.json()["id"]
    r = client.post(f"/api/questions/{mid}/rotate",
                    json={"profile": 1, "direction": "left"})
    assert r.status_code == 400


def test_rotate_source_image_when_not_sliced_yet(monkeypatch):
    """没切片的待切题：转暂存整张图，框选看到的就是摆正后的图。"""
    async def no_bbox(path, *a, **k):
        return {"questions": [
            {"question_text": "第一题：2+3=?", "student_answer": "6", "is_wrong": True}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "x"}
    q = _upload(_half_img_bytes(200, 100), monkeypatch, no_bbox)
    assert q["original_image"] == "" and q["needs_manual_crop"] == 1
    assert q["orientation_status"] == "unknown"
    r = client.post(f"/api/questions/{q['id']}/rotate",
                    json={"profile": 1, "direction": "right"})
    assert r.status_code == 200, r.text
    assert r.json()["orientation_status"] == "confirmed"
    assert Image.open(appmod.UPLOAD_DIR / q["source_image"]).size == (100, 200)


# ---------- 前端入口 ----------
def test_frontend_has_rotate_buttons():
    html = (appmod.BASE / "static" / "index.html").read_text(encoding="utf-8")
    assert "左转 90°" in html and "右转 90°" in html
    assert "方向待确认" in html
    assert "rotateOrig" in html
    assert "/api/questions/${id}/rotate" in html
