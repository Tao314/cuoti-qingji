"""去压缩回归（2026-12-04 Tristan 定：上传图片不要压缩，怀疑压缩出问题）：
- 上传/直接录入/试卷录入：原图原格式原样存，字节一致，不压 1600px、不转 JPEG；
- 切图/配图：按源格式存（PNG->PNG、JPEG->JPEG q100），不改尺寸；
- 手动旋转：JPEG q100 + 不二次采样；
- >3MB 大图只提示、不拦截；5MB 上限、AI 超时/失败提示保留。
_llm 层全部 mock，不联网、不用真 Key。
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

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


def _png_bytes(w=800, h=600):
    b = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(b, "PNG")
    return b.getvalue()


def _jpg_bytes(w=1000, h=1000):
    b = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(b, "JPEG", quality=95)
    return b.getvalue()


async def _recognize_fail(*a, **k):
    raise Exception("单题识别失败：模型没返回可用内容")


def test_store_original_png_bytes_identical(tmp_path):
    """PNG 原样存：格式不变、字节一致，不转 JPEG。"""
    src = tmp_path / "src.png"
    dst = tmp_path / "dst.png"
    src.write_bytes(_png_bytes())
    assert appmod._store_original_image(src, dst) is False  # 没 EXIF
    assert dst.read_bytes() == src.read_bytes()
    assert Image.open(dst).format == "PNG"


def test_crop_region_keeps_png_format(tmp_path):
    """切图按源格式存：PNG 源裁出来仍是 PNG（无损），尺寸只按框+留白算。"""
    src = tmp_path / "w.png"
    src.write_bytes(_png_bytes(1000, 1000))
    dst = tmp_path / "c.jpg"  # 调用方仍传 .jpg 占位，返回路径按格式改后缀
    out = appmod._crop_region(src, [100, 100, 200, 200], dst)
    assert out is not None and out.suffix == ".png"
    assert Image.open(out).format == "PNG"
    assert Image.open(out).size == (212, 212)


def test_crop_region_jpeg_stays_jpeg_no_resize(tmp_path):
    """切图按源格式存：JPEG 源全框裁出来仍是 JPEG、尺寸不变（3000x2000）。"""
    src = tmp_path / "w.jpg"
    Image.new("RGB", (3000, 2000), "white").save(src, "JPEG", quality=95)
    dst = tmp_path / "c.jpg"
    out = appmod._crop_region(src, [0, 0, 1000, 1000], dst)
    assert out is not None and out.suffix == ".jpg"
    assert Image.open(out).format == "JPEG"
    assert Image.open(out).size == (3000, 2000)


def test_large_image_warning_threshold():
    """大图提示：≤3MB 不提示，>3MB 提示原图较大（只提示、不拦截）。"""
    assert appmod._large_image_warning(2 * 1024 * 1024) == ""
    assert appmod._large_image_warning(3 * 1024 * 1024) == ""
    w = appmod._large_image_warning(3 * 1024 * 1024 + 1)
    assert "原图较大" in w and "重试识别" in w


def test_direct_entry_png_kept_verbatim(monkeypatch):
    """直接录入 PNG：存盘仍是 PNG、字节与上传一致，不转 JPEG、不压尺寸。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fail)
    data = _png_bytes()
    r = client.post("/api/questions/direct-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.png", data, "image/png")})
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["original_image"].endswith(".png")
    assert (appmod.UPLOAD_DIR / q["original_image"]).read_bytes() == data
    assert Image.open(appmod.UPLOAD_DIR / q["original_image"]).size == (800, 600)


def test_direct_entry_large_image_warns(monkeypatch):
    """直接录入 >3MB 图：照常建卡，只在 recognition_warnings 里提示原图较大。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fail)
    data = _jpg_bytes(500, 500) + b"\0" * (3 * 1024 * 1024)  # 3MB+，仍 <5MB 上限
    assert len(data) > 3 * 1024 * 1024 and len(data) < 5 * 1024 * 1024
    r = client.post("/api/questions/direct-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", data, "image/jpeg")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["questions"]) == 1
    assert any("原图较大" in w for w in body["recognition_warnings"])


def test_upload_5mb_limit_kept():
    """5MB 上限保留：超限直接 400，不静默失败。"""
    _clean(1)
    data = b"x" * (5 * 1024 * 1024 + 1)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", data, "image/jpeg")})
    assert r.status_code == 400
    assert "文件超过 5MB" in r.text


def test_frontend_sends_original_file_untouched():
    """前端原图链路（2026-12-05 审计作证）：上传入口不经过 canvas/toBlob/
    drawImage，没有任何压缩/裁剪代码；File 对象原样进 FormData 发给后端；
    预览只用原文件的 object URL，不生成缩略图。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    for banned in ("canvas", "toBlob", "drawImage", "createImageBitmap",
                   "thumbnail", "thumb"):
        assert banned not in html, f"frontend still touches image: {banned}"
    # 预览与上传都直接用选中的 File 对象
    assert "URL.createObjectURL" in html
    assert ("fd.append('file',files[0])" in html
            or "fd.append('file',f.files[0])" in html
            or "fd.append('file',files[i])" in html)
