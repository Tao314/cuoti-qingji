"""上传失败卡上的“重试识别”按钮。

Tristan（2026-12-02 22:46）真机报：微信图上传失败“识别超时，请点重试
识别，不要重拍（45 秒内没认完）”，但页面上找不到重试识别在哪。

根因：新版多题识别里一道都没认出来时后端不建空题，只回 questions=[]
+ 失败原因；前端 renderUploadFeedback 的失败卡只有手动录入，没有重试按钮——
重试按钮只在 draftCard（有 id 的草稿）上才有，没草稿就没按钮。用户只能
重新拍再传，文案却说“不要重拍”，自相矛盾。

修法（选前端暂存 File，不走后端 failed 草稿）：upload() 里失败一张就把
File 对象暂存在 failedUploads 里，失败卡上直接有“重试识别”按钮，点它拿
同一张图再调一次 /api/questions/upload，不用重新拍；成功则失败卡换成草
稿卡，仍失败则只改卡上的原因、按钮还在。2026-12-03 去切题后：上传识别
失败也留 1 张 failed 草稿卡（有 id，可重试识别），前端暂存 File 的重试
仍保留（上传本身没回卡、或 504 没拿到响应时用）。
"""
import io
import os
import re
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


def _img():
    b = io.BytesIO()
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _count(profile=2):
    with appmod.conn() as c:
        return c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (profile,)).fetchone()[0]


def test_failure_card_has_retry_button():
    body = _fn("renderUploadFeedback")
    assert "retryFailedUpload" in body, "失败卡上必须有重试识别按钮"
    assert "重试识别" in body, "失败卡按钮文案必须是重试识别"
    assert "用同一张图再认一次，不用重新拍" in body, "失败卡要写清不用重新拍"
    assert "可重新拍这张再传" not in body, "文案不能再说重新拍，和不要重拍自相矛盾"


def test_upload_stashes_failed_file():
    body = _fn("upload")
    assert "failedUploads.push" in body, "上传失败时要暂存原图 File"
    assert "retryIdx" in body, "失败卡要带上暂存下标，才能找到那张图"
    # 两条失败分支（没认出题、请求抛错）都要暂存
    assert body.count("failedUploads.push") >= 2, "没认出题和请求抛错都要暂存原图"


def test_retry_failed_upload_reuploads_same_file():
    body = _fn("retryFailedUpload")
    assert "failedUploads[idx]" in body or "failedUploads[" in body
    assert "FormData" in body and "/api/questions/upload" in body, \
        "重试要拿暂存的图再调一次上传接口"
    # 2026-12-03 草稿并进错题列表：重试成功撤掉失败卡、由 loadSubject 重拉渲染，
    # 新草稿在错题列表里只出现一次，不再就地拼草稿卡
    assert "loadSubject(curSubject)" in body, "重试成功要重拉学科页，草稿进错题列表"
    assert "card.remove()" in body, "重试成功要撤掉失败卡"
    assert "draftCard(d,i)" not in body, "重试成功不再就地拼草稿卡"


def test_retry_same_file_after_timeout(monkeypatch):
    """后端口径：超时第一次上传留 1 张 failed 卡（可重试识别或手动填）；
    同一张图第二次上传（识别成功）再认一次建新卡——失败卡不挡重传，
    旧的失败卡还在，可一键清理。前端重试拿同一张 File 再传一次就是走这条路。"""
    before = _count()

    async def fake_timeout(*a, **k):
        raise Exception("单题识别超时：视觉 55 秒没返回")

    data = _img()
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_timeout)
    r1 = client.post("/api/questions/upload", data={"profile": 2, "subject": "语文"},
                     files={"file": ("wechat.jpg", data, "image/jpeg")})
    assert r1.status_code == 200, r1.text
    assert len(r1.json()["questions"]) == 1, "超时留 1 张 failed 卡"
    assert r1.json()["questions"][0]["recognition_status"] == "failed"
    assert _count() == before + 1, "失败上传只留失败卡，不建空题行之外的东西"

    async def fake_ok(*a, **k):
        return {"question_text": "选出读音正确的一项", "student_answer": "D",
                "correct_answer": "B", "is_wrong": True, "options": [],
                "error_type": "待判断", "error_reason": "",
                "knowledge_points": [], "answer_status": "confident",
                "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_ok)
    r2 = client.post("/api/questions/upload", data={"profile": 2, "subject": "语文"},
                     files={"file": ("wechat.jpg", data, "image/jpeg")})
    assert r2.status_code == 200, r2.text
    assert len(r2.json()["questions"]) == 1, "同一张图重试成功应建一道草稿"
    assert r2.json()["questions"][0]["recognition_status"] == "draft"
    assert r2.json()["questions"][0]["id"] != r1.json()["questions"][0]["id"]
    assert _count() == before + 2  # 失败卡 + 新认出的卡
