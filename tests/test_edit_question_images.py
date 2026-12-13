"""已入库错题重新编辑补全：改孩子归属/学科 + 图片查看/替换/删除/新增。

后端：PUT profile_id（学科不合规 400、留痕同步、知识点重同步）、配图替换
（位置不变、旧文件清理）、共用图保护（删/换一道不误删另一道共用的文件）、
来源图/单题原图替换与删除、已掌握题可改图、图片操作记编辑留痕。
前端静态断言：edit-card 有孩子/学科选择与图片区，管理详情/列表显示图片。
用新建档案隔离，不依赖共享档案里其他测试的题；不联网、不用真 Key。
"""
import io
import json
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

HTML = (Path(__file__).resolve().parent.parent / "static" / "index.html").read_text(encoding="utf-8")


def _profile(subjects, grade="初三"):
    r = client.post("/api/profiles", json={
        "name": "编辑图测试-" + uuid.uuid4().hex[:6], "grade": grade,
        "subjects": subjects})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _mk(profile, subject="数学"):
    """建一道已入库（确认收录）的题。"""
    text = "编辑图片题 " + uuid.uuid4().hex[:8]
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": subject, "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "错解", "correct_answer": "正解",
        "knowledge_points": ["去括号"] if subject == "数学" else [],
        "solution_steps": ["步骤一"], "error_type": "计算操作错误"})
    assert r.status_code == 200, r.text
    return r.json()


def _img_bytes(color=(200, 30, 30)):
    b = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(b, "JPEG")
    return b.getvalue()


def _post_fig(qid, profile, data=None, name="fig.jpg"):
    return client.post(f"/api/questions/{qid}/figure?profile={profile}",
                       files={"file": (name, data or _img_bytes(), "image/jpeg")})


def _replace_fig(qid, profile, old, data=None, name="new.jpg"):
    return client.post(
        f"/api/questions/{qid}/figure/replace?profile={profile}&file={old}",
        files={"file": (name, data or _img_bytes((30, 200, 30)), "image/jpeg")})


def _post_image(qid, profile, kind, data=None, name="img.jpg"):
    return client.post(
        f"/api/questions/{qid}/image?profile={profile}&kind={kind}",
        files={"file": (name, data or _img_bytes((30, 30, 200)), "image/jpeg")})


def _get(qid, profile):
    r = client.get(f"/api/questions/{qid}?profile={profile}")
    assert r.status_code == 200, r.text
    return r.json()


def _edits(qid, profile):
    r = client.get(f"/api/questions/{qid}/edits?profile={profile}")
    assert r.status_code == 200, r.text
    return r.json()


def _exists(rel):
    return bool(rel) and (appmod.UPLOAD_DIR / rel).exists()


def _shared_file(profile):
    """在该孩子上传目录里造一个共用图片文件，返回相对路径。"""
    sub = appmod.UPLOAD_DIR / str(profile)
    sub.mkdir(exist_ok=True)
    rel = f"{profile}/shared-{uuid.uuid4().hex}.jpg"
    (appmod.UPLOAD_DIR / rel).write_bytes(_img_bytes())
    return rel


def _set_figure(qid, rel):
    with appmod.conn() as c:
        c.execute("UPDATE questions SET figure_images=? WHERE id=?",
                  (json.dumps([rel]), qid))
        c.execute("DELETE FROM attachments WHERE question_id=? AND file_type='figure'",
                  (qid,))
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) "
                  "VALUES (?,?,'figure')", (qid, rel))


def _set_source(qid, rel):
    with appmod.conn() as c:
        c.execute("UPDATE questions SET source_image=? WHERE id=?", (rel, qid))
        c.execute("DELETE FROM attachments WHERE question_id=? AND file_type='source'",
                  (qid,))
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) "
                  "VALUES (?,?,'source')", (qid, rel))


def _attachments(qid, file_type):
    with appmod.conn() as c:
        return [r[0] for r in c.execute(
            "SELECT file_path FROM attachments WHERE question_id=? AND file_type=? "
            "ORDER BY id", (qid, file_type))]


# ---------- ① PUT 改孩子归属 ----------
def test_put_change_profile_and_subject_guard():
    p1 = _profile(["数学", "语文"])
    p2 = _profile(["英语", "语文"])  # 没有数学
    q = _mk(p1, "数学")
    qid = q["id"]
    old_kp_ids = q.get("knowledge_point_ids") or []
    # 挪之前先留一条编辑记录，挪完要跟着同步到新孩子
    r = client.put(f"/api/questions/{qid}?profile={p1}", json={"user_note": "挪题前备注"})
    assert r.status_code == 200, r.text

    # 学科（数学）不在新孩子范围内：400，题还在旧孩子名下
    r = client.put(f"/api/questions/{qid}?profile={p1}", json={"profile_id": p2})
    assert r.status_code == 400, r.text
    assert _get(qid, p1)["profile_id"] == p1
    # 新孩子不存在：404
    r = client.put(f"/api/questions/{qid}?profile={p1}", json={"profile_id": 999999})
    assert r.status_code == 404, r.text

    # 带合规学科一起挪：成功，知识点名字保留（旧数学点在语文下重同步，
    # 匹配不上就留自由文本，不整单报错）
    r = client.put(f"/api/questions/{qid}?profile={p1}", json={
        "profile_id": p2, "subject": "语文",
        "knowledge_points": q.get("knowledge_points") or [],
        "knowledge_point_ids": old_kp_ids})
    assert r.status_code == 200, r.text
    moved = r.json()
    assert moved["profile_id"] == p2 and moved["subject"] == "语文"
    assert _get(qid, p2)["profile_id"] == p2
    assert client.get(f"/api/questions/{qid}?profile={p1}").status_code == 403

    # 留痕：有 profile_id 旧→新，且全部留痕（含挪之前的）都同步到新孩子
    edits = _edits(qid, p2)
    assert edits and all(e["profile_id"] == p2 for e in edits), edits
    prof_edits = [e for e in edits if e["field"] == "profile_id"]
    assert prof_edits and prof_edits[0]["old_value"] == str(p1) \
        and prof_edits[0]["new_value"] == str(p2)

    # 旧孩子知识点统计已刷新：这道题不再计入旧孩子名下
    if old_kp_ids:
        with appmod.conn() as c:
            for kid in old_kp_ids:
                row = c.execute(
                    "SELECT question_count FROM student_knowledge_stats "
                    "WHERE profile_id=? AND knowledge_point_id=?",
                    (p1, kid)).fetchone()
                assert row is None or row[0] == 0, (kid, row)

    # 只改学科（不换孩子）也走得通
    q2 = _mk(p1, "数学")
    r = client.put(f"/api/questions/{q2['id']}?profile={p1}", json={
        "subject": "语文",
        "knowledge_points": q2.get("knowledge_points") or [],
        "knowledge_point_ids": q2.get("knowledge_point_ids") or []})
    assert r.status_code == 200, r.text
    assert r.json()["subject"] == "语文" and r.json()["profile_id"] == p1


# ---------- ② 配图替换：位置不变、新文件在、旧文件删 ----------
def test_figure_replace_keeps_position_and_removes_old():
    p = _profile(["数学"])
    q = _mk(p)
    qid = q["id"]
    f1 = _post_fig(qid, p).json()["figure_images"][0]
    f2 = _post_fig(qid, p, _img_bytes((1, 2, 3))).json()["figure_images"][1]
    assert _exists(f1) and _exists(f2)
    # 新增配图记了编辑留痕
    assert any(e["field"] == "figure_images" for e in _edits(qid, p))

    r = _replace_fig(qid, p, f1)
    assert r.status_code == 200, r.text
    figs = r.json()["figure_images"]
    assert len(figs) == 2 and figs[1] == f2 and figs[0] != f1  # 位置不变
    assert _exists(figs[0]) and _exists(f2)
    assert not _exists(f1)  # 旧文件已清理
    assert _attachments(qid, "figure") == figs  # attachments 同步
    assert any(e["field"] == "figure_images" and f1 in (e["old_value"] or "")
               and figs[0] in (e["new_value"] or "") for e in _edits(qid, p))

    # 旧图不在这道题上 404；文件类型不对 400
    assert _replace_fig(qid, p, f1).status_code == 404
    assert _replace_fig(qid, p, figs[0], name="x.txt").status_code == 400
    client.delete(f"/api/questions/{qid}?profile={p}")


# ---------- ③ 共用图保护 ----------
def test_shared_figure_survives_delete_and_replace():
    p = _profile(["数学"])
    q1, q2 = _mk(p), _mk(p)
    rel = _shared_file(p)
    _set_figure(q1["id"], rel)
    _set_figure(q2["id"], rel)

    # 删其中一道的配图：文件还在，另一道图完好
    r = client.delete(f"/api/questions/{q1['id']}/figure?profile={p}&file={rel}")
    assert r.status_code == 200, r.text
    assert r.json()["figure_images"] == []
    assert _exists(rel)
    assert _get(q2["id"], p)["figure_images"] == [rel]

    # 把共用图挂回 q1，再换 q2 的：文件还在，q1 图完好
    _set_figure(q1["id"], rel)
    r = _replace_fig(q2["id"], p, rel)
    assert r.status_code == 200, r.text
    assert r.json()["figure_images"][0] != rel
    assert _exists(rel)
    assert _get(q1["id"], p)["figure_images"] == [rel]

    # 最后一处引用删掉后，文件才清理
    r = client.delete(f"/api/questions/{q1['id']}/figure?profile={p}&file={rel}")
    assert r.status_code == 200, r.text
    assert not _exists(rel)
    client.delete(f"/api/questions/{q2['id']}?profile={p}")


# ---------- ④ 配图删除后文件清理 ----------
def test_figure_delete_removes_file_and_logs():
    p = _profile(["数学"])
    q = _mk(p)
    f1 = _post_fig(q["id"], p).json()["figure_images"][0]
    assert _exists(f1)
    r = client.delete(f"/api/questions/{q['id']}/figure?profile={p}&file={f1}")
    assert r.status_code == 200, r.text
    assert r.json()["figure_images"] == []
    assert not _exists(f1)
    assert _attachments(q["id"], "figure") == []
    assert any(e["field"] == "figure_images" and f1 in (e["old_value"] or "")
               for e in _edits(q["id"], p))
    # 再删一次：不在列表里 404
    assert client.delete(
        f"/api/questions/{q['id']}/figure?profile={p}&file={f1}").status_code == 404


# ---------- ⑤ 来源图 / 单题原图替换与删除（含共用 source） ----------
def test_source_and_original_replace_delete():
    p = _profile(["数学"])
    q1, q2 = _mk(p), _mk(p)

    # 来源图：新增设置 → 替换（旧文件删）→ 删除（字段清空、文件删、留痕）
    r = _post_image(q1["id"], p, "source")
    assert r.status_code == 200, r.text
    s1 = r.json()["source_image"]
    assert _exists(s1) and _attachments(q1["id"], "source") == [s1]
    r = _post_image(q1["id"], p, "source", _img_bytes((9, 9, 9)))
    s2 = r.json()["source_image"]
    assert s2 != s1 and _exists(s2) and not _exists(s1)
    assert _attachments(q1["id"], "source") == [s2]
    r = client.delete(f"/api/questions/{q1['id']}/image?profile={p}&kind=source")
    assert r.status_code == 200, r.text
    assert r.json()["source_image"] == "" and not _exists(s2)
    assert _attachments(q1["id"], "source") == []
    assert any(e["field"] == "source_image" for e in _edits(q1["id"], p))

    # 单题原图：设置后 original_sliced=1；删除后清空且 sliced 置 0
    r = _post_image(q1["id"], p, "original")
    assert r.status_code == 200, r.text
    o1 = r.json()["original_image"]
    assert _exists(o1) and r.json()["original_sliced"] == 1
    assert _attachments(q1["id"], "original") == [o1]
    r = client.delete(f"/api/questions/{q1['id']}/image?profile={p}&kind=original")
    assert r.status_code == 200, r.text
    assert r.json()["original_image"] == "" and r.json()["original_sliced"] == 0
    assert not _exists(o1)
    assert any(e["field"] == "original_image" for e in _edits(q1["id"], p))

    # kind 非法 400（POST / DELETE 都拦）
    assert _post_image(q1["id"], p, "bogus").status_code == 400
    assert client.delete(
        f"/api/questions/{q1['id']}/image?profile={p}&kind=bogus").status_code == 400

    # 共用来源图：删一道的、换另一道的，都不误删共用文件
    rel = _shared_file(p)
    _set_source(q1["id"], rel)
    _set_source(q2["id"], rel)
    r = client.delete(f"/api/questions/{q1['id']}/image?profile={p}&kind=source")
    assert r.status_code == 200, r.text
    assert _exists(rel) and _get(q2["id"], p)["source_image"] == rel
    r = _post_image(q2["id"], p, "source")
    assert r.status_code == 200, r.text
    assert r.json()["source_image"] != rel
    assert not _exists(rel)  # 最后一处引用换掉后才清理
    client.delete(f"/api/questions/{q2['id']}?profile={p}")


# ---------- ⑥ 已掌握题可改图 ----------
def test_mastered_question_images_editable():
    p = _profile(["数学"])
    q = _mk(p)
    qid = q["id"]
    f1 = _post_fig(qid, p).json()["figure_images"][0]
    s1 = _post_image(qid, p, "source").json()["source_image"]
    r = client.put(f"/api/questions/{qid}?profile={p}",
                   json={"mastery_status": "mastered"})
    assert r.status_code == 200, r.text
    assert r.json()["recognition_status"] == "mastered"

    # 换配图 / 新增配图 / 框选配图 / 换来源图 / 删配图：都不再被 400 拦
    r = _replace_fig(qid, p, f1)
    assert r.status_code == 200, r.text
    f2 = r.json()["figure_images"][0]
    r = _post_fig(qid, p)
    assert r.status_code == 200, r.text
    assert len(r.json()["figure_images"]) == 2
    r = client.post(f"/api/questions/{qid}/figure-crop",
                    json={"profile": p, "bbox": [0, 0, 500, 500]})
    assert r.status_code == 200, r.text
    assert len(r.json()["figure_images"]) == 3
    r = _post_image(qid, p, "source")
    assert r.status_code == 200, r.text
    assert r.json()["source_image"] != s1 and not _exists(s1)
    r = client.delete(f"/api/questions/{qid}/figure?profile={p}&file={f2}")
    assert r.status_code == 200, r.text
    assert f2 not in r.json()["figure_images"] and not _exists(f2)
    client.delete(f"/api/questions/{qid}?profile={p}")


# ---------- ⑦ 前端静态断言 ----------
def _fn(name, next_name):
    return HTML[HTML.index(name):HTML.index(next_name)]


def test_frontend_edit_card_child_subject_and_images():
    card = HTML[HTML.index('id="edit-card"'):HTML.index('id="btn-save-edit"')]
    assert 'id="e-profile"' in card and 'id="e-subject"' in card
    assert 'id="e-images"' in card
    assert "editChildChanged()" in card and "editSubjectChanged()" in card

    # 换孩子时学科下拉按新孩子学科刷新
    fn = _fn("function editChildChanged", "function editSubjectChanged")
    assert "editSubjectsFor(prof)" in fn and "fillEditSubjects(prof" in fn

    # 图片区：配图替换/删除/新增 + 来源图/单题原图上传替换删除，文案避开旧词
    fn = _fn("function renderEditImages", "async function editAddFigure")
    for frag in ("新增配图", "来源图", "单题原图", "替换", "删除",
                 "editReplaceFigure", "editDeleteFigure",
                 "editUploadImage", "editDeleteImage"):
        assert frag in fn, frag
    assert "添加配图" not in HTML
    # 图片操作走新接口且只就地刷新图片区
    assert "/figure/replace?profile=" in HTML
    assert "/image?profile=" in HTML
    assert HTML.count("renderEditImages(q)") >= 5

    # openEdit 填孩子/学科与图片；saveEdit 带 profile_id+subject，
    # 保存后刷新到对应孩子/学科页
    fn = _fn("async function openEdit", "async function saveEdit")
    assert "fillEditChildSubject(q)" in fn and "renderEditImages(q)" in fn
    fn = _fn("async function saveEdit", "let editReturn")
    assert "profile_id:" in fn and "subject:" in fn
    assert "showSubject(newSub)" in fn and "refreshSubjects()" in fn


def test_frontend_manage_list_and_detail_show_images():
    fn = _fn("async function loadManageList", "function mgClearFilters")
    assert "figsHtml(q)" in fn  # 管理列表卡配图缩略
    fn = _fn("async function mgShowDetail", "async function mgSaveQuick")
    assert "figsHtml(d)" in fn  # 管理详情配图
    assert "labeledImageHtml('来源图',d.source_image)" in fn
    assert "labeledImageHtml('单题原图'" in fn
    # 详情仍只有一个编辑入口
    assert fn.count("去学科页编辑全文") == 1
