"""错题轻记（cuoti-qingji）v0.1.0：FastAPI + SQLite，单 app.py。
前台 static/index.html，后端服务 systemd/wrong-question.service，部署见 docs/release.md。
Key 由家长在系统设置页自己填，代码里无真 Key。
"""
APP_VERSION = "0.1.0"
# 升版本时只改上面两行：APP_VERSION + RELEASE_DATE（YYYY-MM-DD），
# 前端页脚/设置页从 /api/health 读，不写死；README 版本条目同步改。
RELEASE_DATE = "2026-12-02"
import asyncio
import base64
import binascii
import hashlib
import io
import hmac
import json
import logging
import os
import random
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.middleware.base import BaseHTTPMiddleware

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

import llm as llm_mod
import settings_store as settings

try:
    import pymupdf  # PDF 按页转图走视觉识别
except ImportError:
    pymupdf = None
try:
    from docx import Document as _DocxDocument  # Word 按题号切题
except ImportError:
    _DocxDocument = None

logger = logging.getLogger(__name__)


# ---------- v1.0 架构分区（单 app.py、单进程；不引 Redis/Celery、不拆微服务） ----------
# 分区：配置 / 数据库 / 认证 / 数据访问 / 生命周期服务 / AI 任务 / 复习调度 / API 路由 / 后台 Worker。


def _now_iso():
    return datetime.now().isoformat(timespec="seconds")


def _today_s():
    return date.today().isoformat()


# ---------- 生命周期服务：复习结果唯一入口 ----------
def apply_review_result(c, q, result, session_id=None,
                        duration_seconds=0, idempotency_key=None, answer_text="",
                        strict=False, practice=False):
    """复习结果唯一入口：复习结果+阶段+下次时间+连续答错+掌握/归档同一事务提交，
    各接口不许各自直接改 stage/review_status。
    practice=True 是“再练一轮”：只记一条复习记录，不推进阶段、不改下次复习
    时间、不清/不加连续答错（2026-12-04 Tristan 定：做完到期题不锁死）。
    返回 (is_duplicate, review_dict, question_dict)。"""
    if idempotency_key:
        dup = c.execute("SELECT * FROM reviews WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if dup:
            return True, dict(dup), dict(q)
    # 已确认概念已去掉（2026-12-05 Tristan 定）：入库即进复习，不再按
    # recognition_status / collection_status 拦。
    if (q["review_status"] or "pending") != "pending":
        raise HTTPException(400, "这道题已归档，不能再复习")
    if practice:
        # 再练一轮：只记记录，不动阶段/下次时间/连续答错
        today_s = _today_s()
        cur = c.execute("""INSERT INTO reviews (question_id, profile_id, review_date, result,
                         duration_seconds, idempotency_key, session_id, stage_before, stage_after,
                         hint_used, independent_correct, answer_text, reviewed_at)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (q["id"], q["profile_id"], today_s, result, max(0, duration_seconds),
                       idempotency_key, session_id, q["interval_stage"], q["interval_stage"],
                       0, 0, answer_text or "", _now_iso()))
        review = dict(c.execute("SELECT * FROM reviews WHERE id=?", (cur.lastrowid,)).fetchone())
        return False, review, dict(q)
    if strict:
        # 分析不卡复习（2026-12-03 Tristan 定）：确认收录即能练，分析中/失败
        # 也放行，步骤补上后自动显示；strict 只留“持续困难暂停机械重复”这一道。
        if q["difficult"]:
            raise HTTPException(400, "这道题已标记持续困难，先暂停机械重复")
    today_d = date.today()
    today_s = today_d.isoformat()
    stage_before = q["interval_stage"]
    if result == "correct":
        # 独立答对：进一档；走完 6 档归档，mastery_status 仍 learning
        # （六阶段完成≠掌握，掌握留给第二步变式验证，不要混）。
        # 2026-12-06 Tristan 定：重做页“提示”按钮去掉，“提示后答对不进档”
        # 的逻辑随之不用——做对就进档。
        stage_after = min(stage_before + 1, len(INTERVALS))
        nxt = next_review_from(today_d, stage_after)
        mastered = stage_after >= len(INTERVALS)
        c.execute("""UPDATE questions SET interval_stage=?, correct_count=correct_count+1,
                     consecutive_wrong=0, difficult=0, total_review_count=total_review_count+1,
                     last_review_at=?, next_review_date=?,
                     review_status=?, archived_at=?, updated_at=datetime('now','localtime')
                     WHERE id=?""",
                  (stage_after, _now_iso(), nxt,
                   "archived" if mastered else "pending",
                   _now_iso() if mastered else (q["archived_at"] or ""), q["id"]))
        independent = 1
    else:
        # 答错：回 0 阶段，次日再来；连续答错 3 次标记持续困难
        stage_after = 0
        cw = (q["consecutive_wrong"] or 0) + 1
        c.execute("""UPDATE questions SET interval_stage=0, wrong_count=wrong_count+1,
                     consecutive_wrong=?, difficult=?, total_review_count=total_review_count+1,
                     last_review_at=?, next_review_date=?, updated_at=datetime('now','localtime')
                     WHERE id=?""",
                  (cw, 1 if cw >= 3 else 0, _now_iso(),
                   (today_d + timedelta(days=1)).isoformat(), q["id"]))
        independent = 0
    cur = c.execute("""INSERT INTO reviews (question_id, profile_id, review_date, result,
                     duration_seconds, idempotency_key, session_id, stage_before, stage_after,
                     hint_used, independent_correct, answer_text, reviewed_at)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (q["id"], q["profile_id"], today_s, result, max(0, duration_seconds),
                   idempotency_key, session_id, stage_before, stage_after, 0,
                   independent, answer_text or "", _now_iso()))
    review = dict(c.execute("SELECT * FROM reviews WHERE id=?", (cur.lastrowid,)).fetchone())
    if session_id:
        n = c.execute("SELECT COUNT(*) FROM reviews WHERE session_id=?", (session_id,)).fetchone()[0]
        c.execute("UPDATE review_sessions SET question_count=? WHERE id=?", (n, session_id))
    for r in c.execute("SELECT knowledge_point_id FROM question_knowledge_points WHERE question_id=?", (q["id"],)):
        _refresh_kp_stats(c, q["profile_id"], r["knowledge_point_id"])
    return False, review, dict(c.execute("SELECT * FROM questions WHERE id=?", (q["id"],)).fetchone())


# ---------- AI 任务：分析结果回填 + Worker ----------
def _apply_analysis_result(c, qid, res):
    """把一次 AI 分析结果写回题目：只补空字段，人工已填不覆盖；
    第二阶段只补错因、知识点、步骤，正确答案不动；判题 is_wrong 不动——
    以第一阶段 AI 的判 / 家长确认的判为准，程序不按孩子答案和正确答案的
    字符串比对重算。
    调用方负责事务。"""
    row = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if not row:
        return False
    cur = dict(row)
    updates, params = [], []
    if res.get("error_reason") and not (cur["error_reason"] or "").strip():
        updates.append("error_reason=?")
        params.append(res["error_reason"])
    if res.get("knowledge_points") and not json.loads(cur["knowledge_points"] or "[]"):
        updates.append("knowledge_points=?")
        params.append(json.dumps(res["knowledge_points"], ensure_ascii=False))
    if res.get("solution_steps") and not json.loads(cur["solution_steps"] or "[]"):
        updates.append("solution_steps=?")
        params.append(json.dumps(res["solution_steps"], ensure_ascii=False))
    # AI 原始判断快照（家长改了也不丢，确认页可对照看）：
    # 知识点只记 AI 给的标准名以内的部分——AI 编的新词进不了快照；
    # 错因分类优先用 AI 从清单里选的 error_type（分析提示词里带当前清单），
    # 没给/不在清单里再按错因文字关键词映射最接近的，映射不了归待判断。
    if res.get("knowledge_points"):
        ai_kps = [str(x).strip() for x in res["knowledge_points"] if str(x).strip()][:2]
        if ai_kps:
            updates.append("ai_knowledge_points=?")
            params.append(json.dumps(ai_kps, ensure_ascii=False))
    et = None
    if res.get("error_reason") or res.get("error_type"):
        et = _resolve_ai_error_type(c, res.get("error_type"), res.get("error_reason"))
        updates.append("ai_error_type=?")
        params.append(et)
    # 错因字段：人工改过的不覆盖；没填的按 AI 派生填，派生不出就归待判断。
    if not (cur["error_type"] or "").strip() and not (cur["error_type_manual"] or 0):
        updates.append("error_type=?")
        params.append(et or "待判断")
    if updates:
        c.execute(f"UPDATE questions SET {', '.join(updates)} WHERE id=?", (*params, qid))
    return bool(updates)


def _create_analysis_task(c, qid):
    """建分析任务（2026-12-03 改：上传/手动录入建草稿时就建，不等收录确认；
    确认/审核时若还没有再建）：已有待处理/处理中任务不重复建；已有成功任务不再建。"""
    row = c.execute("""SELECT * FROM ai_tasks WHERE question_id=? AND task_type='analysis'
                       AND status IN ('pending','processing')""", (qid,)).fetchone()
    if row:
        return dict(row)
    done = c.execute("""SELECT * FROM ai_tasks WHERE question_id=? AND task_type='analysis'
                        AND status='success'""", (qid,)).fetchone()
    if done:
        return dict(done)  # 已有成功任务不再建，但把这条返回给调用方（确认时要带上）
    cur = c.execute("INSERT INTO ai_tasks (question_id, task_type, status) VALUES (?, 'analysis', 'pending')",
                    (qid,))
    return dict(c.execute("SELECT * FROM ai_tasks WHERE id=?", (cur.lastrowid,)).fetchone())


def _claim_ai_task():
    """短事务领一个 pending 任务（改 processing）；没活返回 None。"""
    with conn() as c:
        row = c.execute("SELECT * FROM ai_tasks WHERE status='pending' ORDER BY created_at LIMIT 1").fetchone()
        if not row:
            return None
        cur = c.execute("UPDATE ai_tasks SET status='processing', started_at=? WHERE id=? AND status='pending'",
                        (_now_iso(), row["id"]))
        if cur.rowcount == 0:
            return None
        return dict(row)


def _fail_ai_task(task, msg):
    """任务失败：retry_count+1；到 max_retries 标 failed，题目 analysis_status='failed'；
    没到则放回 pending 等下一轮重试。"""
    retry = (task["retry_count"] or 0) + 1
    failed = retry >= (task["max_retries"] or 3)
    with conn() as c:
        if failed:
            c.execute("""UPDATE ai_tasks SET status='failed', retry_count=?, error_message=?, finished_at=?
                         WHERE id=?""", (retry, msg[:500], _now_iso(), task["id"]))
            c.execute("UPDATE questions SET analysis_status='failed' WHERE id=?", (task["question_id"],))
        else:
            c.execute("""UPDATE ai_tasks SET status='pending', retry_count=?, error_message=?, started_at=''
                         WHERE id=?""", (retry, msg[:500], task["id"]))
    return True


async def _process_ai_tasks_once():
    """Worker 处理一个待处理任务：只传题目+孩子答案文本，不传图。
    AI 请求期间不持有 SQLite 写事务（领任务、保存结果各是短事务）。
    返回 True=处理了一个（成功或失败），False=无待处理。"""
    task = _claim_ai_task()
    if not task:
        return False
    qid = task["question_id"]
    with conn() as c:
        q = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        prof = None
        if q:
            prof = c.execute("SELECT * FROM profiles WHERE id=?", (q["profile_id"],)).fetchone()
    if not q:
        with conn() as c:
            c.execute("UPDATE ai_tasks SET status='failed', error_message='题目不存在', finished_at=? WHERE id=?",
                      (_now_iso(), task["id"]))
        return True
    cfg = settings.get_llm_config()
    with conn() as c:
        cands = [name for _, name in _kp_candidates(c, q["subject"] or "", prof["grade"] if prof else "")]
        err_types = _error_types(c)
    try:
        res = await llm_mod.analyze_question(
            q["question_text"] or "", q["student_answer"] or "",
            subject=q["subject"] or "", grade=prof["grade"] if prof else "", config=cfg,
            candidate_kps=cands, error_types=err_types,
            correct_answer=(q["confirmed_answer"] or q["correct_answer"] or ""))
    except Exception as e:
        return _fail_ai_task(task, str(e))
    # analyze_question 失败时回全空字段、不抛异常：全空等于没分析出来，
    # 不能标 success（否则错因/步骤空着还没重试入口）；按失败走重试，
    # 3 次后标 failed、审核卡上可见、可重试。
    if not (res.get("error_reason")
            or res.get("knowledge_points") or res.get("solution_steps")):
        return _fail_ai_task(task, "分析未返回可用结果（错因/知识点/步骤全空）")
    with conn() as c:
        # 先把分析状态翻成 success，再同步知识点匹配状态（_sync 按它定 matched/unmatched）
        c.execute("UPDATE questions SET analysis_status='success' WHERE id=?", (qid,))
        _apply_analysis_result(c, qid, res)
        _sync_question_kps(c, qid)
        c.execute("UPDATE ai_tasks SET status='success', finished_at=? WHERE id=?", (_now_iso(), task["id"]))
    return True


def _job_progress_cb(job_id):
    """流式整页识别的进度回调：每出一张卡就回写 paper_jobs.question_ids，
    前端轮询 /api/questions/paper-entry-status 时能看到已出的卡。"""
    async def _cb(qids):
        with conn() as c:
            c.execute("UPDATE paper_jobs SET question_ids=? WHERE id=?",
                      (json.dumps(list(qids), ensure_ascii=False), job_id))
    return _cb


async def _process_paper_jobs_once():
    """Worker 处理一个待处理的整页识别任务：流式认（vision_recognize_paper_stream，
    整页预算 150 秒，请求里等不起、放后台跑），卡一张一张插草稿、每出一张
    就回写 paper_jobs.question_ids，前端轮询能看到已出的卡；失败只留一张
    failed 卡（卡上可重试识别）。
    返回 True=处理了一个，False=无待处理。"""
    with conn() as c:
        row = c.execute("SELECT * FROM paper_jobs WHERE status='pending' ORDER BY created_at LIMIT 1").fetchone()
        if not row:
            return False
        c.execute("UPDATE paper_jobs SET status='processing', started_at=? WHERE id=? AND status='pending'",
                  (_now_iso(), row["id"]))
    job = dict(row)
    with conn() as c:
        prof = c.execute("SELECT * FROM profiles WHERE id=?", (job["profile_id"],)).fetchone()
    if not prof:
        with conn() as c:
            c.execute("UPDATE paper_jobs SET status='failed', error_message='孩子档案不存在', finished_at=? WHERE id=?",
                      (_now_iso(), job["id"]))
        return True
    prof = dict(prof)
    sub = UPLOAD_DIR / str(job["profile_id"])
    name = os.path.basename(job["image_rel"] or "")
    try:
        size = (sub / name).stat().st_size
    except OSError:
        size = 0
    rows, warnings, status = await _paper_recognize_and_insert_stream(
        prof, job["profile_id"], job["subject"], sub, name, job["image_rel"],
        job["orientation_status"] or "ok", _large_image_warning(size),
        on_progress=_job_progress_cb(job["id"]))
    qids = [r["id"] for r in rows if r.get("id")]
    with conn() as c:
        if status == "failed":
            c.execute("UPDATE paper_jobs SET status='failed', question_ids=?, warnings=?, error_message=?, finished_at=? WHERE id=?",
                      (json.dumps(qids, ensure_ascii=False), json.dumps(warnings, ensure_ascii=False),
                       warnings[0] if warnings else "整页识别失败", _now_iso(), job["id"]))
        else:
            c.execute("UPDATE paper_jobs SET status='success', question_ids=?, warnings=?, finished_at=? WHERE id=?",
                      (json.dumps(qids, ensure_ascii=False), json.dumps(warnings, ensure_ascii=False),
                       _now_iso(), job["id"]))
    return True


def recover_stale_ai_tasks():
    """服务启动时把超时的 processing 任务（started_at 超过 10 分钟未完成）放回 pending。"""
    cutoff = (datetime.now() - timedelta(minutes=10)).isoformat(timespec="seconds")
    with conn() as c:
        c.execute("""UPDATE ai_tasks SET status='pending', started_at=''
                     WHERE status='processing' AND started_at<>'' AND started_at<?""", (cutoff,))


def recover_stale_paper_jobs():
    """服务启动/轮询时把超时的 processing 整页任务（started_at 超过 10 分钟未完成）放回 pending。"""
    cutoff = (datetime.now() - timedelta(minutes=10)).isoformat(timespec="seconds")
    with conn() as c:
        c.execute("""UPDATE paper_jobs SET status='pending', started_at=''
                     WHERE status='processing' AND started_at<>'' AND started_at<?""", (cutoff,))


_AI_WORKER_BUSY = False


async def _ai_worker_kick():
    """确认后立刻触发一次处理（不干等轮询）；同一时间只跑一个处理循环。
    整页识别任务和分析任务同一循环里处理：先认整页，再补分析；都没有才停。"""
    global _AI_WORKER_BUSY
    if _AI_WORKER_BUSY:
        return
    _AI_WORKER_BUSY = True
    try:
        while True:
            did = await _process_paper_jobs_once()
            did = await _process_ai_tasks_once() or did
            if not did:
                break
    except Exception as e:
        logger.warning("AI 任务处理异常：%s", e)
    finally:
        _AI_WORKER_BUSY = False


async def _ai_worker_loop():
    while True:
        try:
            recover_stale_ai_tasks()
            recover_stale_paper_jobs()
            await _ai_worker_kick()
        except Exception as e:
            logger.warning("AI Worker 循环异常：%s", e)
        await asyncio.sleep(5)


# ---------- 判重 ----------
_PUNCT = " \t\n\r，。、；：？！·…—-_.,;:?!()（）【】《》\"'“”‘’"


def _norm_dup_text(text):
    """查重归一化：全角符号先折成半角，再去掉空白/标点。"""
    t = str(text or "")
    t = "".join(chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch for ch in t)
    t = t.replace("　", " ")
    return re.sub(r"[\s" + re.escape(_PUNCT) + r"]+", "", t)


def _find_duplicate(c, profile_id, question_text, exclude_id=None, only_collected=False):
    """按题干查重：去掉空白/标点后完全相同，或前 30 字符相同算重复。
    比对范围是同一孩子的全部未删题：已确认/已掌握 + 草稿（draft，含识别
    失败但有题干的 failed）；空题干的题不参与。已确认的优先命中，其次草稿。
    only_collected=1 时只比对已入库的确认/已掌握题（录入概况里的“题库内有
    相同题目”只算这个口径，同批新卡之间互相重复不算）。"""
    norm = _norm_dup_text(question_text)
    if not norm:
        return None
    _st = ('confirmed', 'mastered') if only_collected else ('confirmed', 'mastered', 'draft', 'failed')
    rows = c.execute(f"""SELECT * FROM questions WHERE profile_id=?
                        AND recognition_status IN ({','.join('?' * len(_st))})
                        AND deleted_at IS NULL AND id<>?
                        ORDER BY CASE recognition_status
                            WHEN 'confirmed' THEN 0 WHEN 'mastered' THEN 1
                            WHEN 'draft' THEN 2 ELSE 3 END, id""",
                     (profile_id, *_st, exclude_id or -1)).fetchall()
    for r in rows:
        other = _norm_dup_text(r["question_text"])
        if not other:
            continue
        if other == norm or (len(norm) >= 30 and len(other) >= 30 and other[:30] == norm[:30]):
            return r
    return None


def _link_duplicate(c, qid, other_id):
    """判重关联：存规范顺序（小 id 在前），防 A-B/B-A 重复。"""
    a, b = (qid, other_id) if qid < other_id else (other_id, qid)
    c.execute("""INSERT OR IGNORE INTO question_relations
                 (question_id, related_question_id, relation_type) VALUES (?,?, 'duplicate')""", (a, b))


# ---------- 知识点标准库：匹配 + 统计 ----------
def _norm_kp_name(name):
    return re.sub(r"\s+", "", str(name or "")).strip().lower()


def _extract_external_id(s):
    """从 AI 回的知识点里抠 external_id：候选列表给的是“配方法（cnm_221）”
    这种带编号的形式，也可能只回编号本身；都没有返回 None。"""
    s = str(s or "")
    m = re.search(r"（(cn[a-z]_[a-z0-9]+)）", s)
    if m:
        return m.group(1)
    m = re.fullmatch(r"\s*(cn[a-z]_[a-z0-9]+)\s*", s)
    return m.group(1) if m else None


def _match_kp_id(c, subject, kp_name, grade=None):
    """在标准库里按内部 id / external_id / 名字 / 别名匹配（同科目内）；
    找不到返回 None（待归类，不新建）。ID 优先：Kristen 批卷入口可直接带
    context 给的 id，AI 回“配方法（cnm_221）”或只回“cnm_221”也能链上；
    名字匹配不上也不猜、不编 ID。
    grade 给了还要校验适用年级：AI 不能把四年级的点安到初三题上，也不能编 ID
    ——编的名字匹配不上就不建关联。"""
    norm = _norm_kp_name(kp_name)
    if not norm and not _extract_external_id(kp_name):
        return None
    rows = c.execute("SELECT id, external_id, name, aliases, grades FROM knowledge_points"
                     " WHERE subject=? AND is_active=1", (subject,)).fetchall()
    raw = str(kp_name or "").strip()
    for r in rows:
        if raw == r["id"]:
            if grade:
                try:
                    grades = json.loads(r["grades"] or "[]")
                except (json.JSONDecodeError, TypeError):
                    grades = []
                if grades and grade not in grades:
                    return None
            return r["id"]
    ext = _extract_external_id(kp_name)
    if ext:
        for r in rows:
            if (r["external_id"] or "") == ext:
                if grade:
                    try:
                        grades = json.loads(r["grades"] or "[]")
                    except (json.JSONDecodeError, TypeError):
                        grades = []
                    if grades and grade not in grades:
                        return None
                return r["id"]
    for r in rows:
        if grade:
            try:
                grades = json.loads(r["grades"] or "[]")
            except (json.JSONDecodeError, TypeError):
                grades = []
            if grades and grade not in grades:
                continue
        if _norm_kp_name(r["name"]) == norm:
            return r["id"]
        try:
            aliases = json.loads(r["aliases"] or "[]")
        except (json.JSONDecodeError, TypeError):
            aliases = []
        if any(_norm_kp_name(a) == norm for a in aliases):
            return r["id"]
    return None


def _refresh_kp_stats(c, profile_id, kp_id):
    """从题目+关联+复习记录重算该孩子该知识点的统计（单一事实来源）。"""
    row = c.execute("""SELECT COUNT(*) n, COALESCE(SUM(wrong_count),0) w
                       FROM questions q JOIN question_knowledge_points l ON l.question_id=q.id
                       WHERE q.profile_id=? AND l.knowledge_point_id=? AND q.deleted_at IS NULL""",
                    (profile_id, kp_id)).fetchone()
    rev = c.execute("""SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN r.result='correct' THEN 1 ELSE 0 END),0) ok
                       FROM reviews r JOIN question_knowledge_points l ON l.question_id=r.question_id
                       WHERE r.profile_id=? AND l.knowledge_point_id=?""",
                    (profile_id, kp_id)).fetchone()
    wrow = c.execute("""SELECT COALESCE(SUM(CASE WHEN l.is_primary=1 THEN 1.0 ELSE 0.5 END),0) w
                        FROM questions q JOIN question_knowledge_points l ON l.question_id=q.id
                        WHERE q.profile_id=? AND l.knowledge_point_id=? AND q.deleted_at IS NULL""",
                     (profile_id, kp_id)).fetchone()
    c.execute("""INSERT INTO student_knowledge_stats
                 (profile_id, knowledge_point_id, question_count, wrong_count, review_count, correct_count,
                  weighted_question_count, last_updated)
                 VALUES (?,?,?,?,?,?,?,?)
                 ON CONFLICT(profile_id, knowledge_point_id) DO UPDATE SET
                   question_count=excluded.question_count, wrong_count=excluded.wrong_count,
                   review_count=excluded.review_count, correct_count=excluded.correct_count,
                   weighted_question_count=excluded.weighted_question_count,
                   last_updated=excluded.last_updated""",
              (profile_id, kp_id, row["n"], row["w"], rev["n"], rev["ok"], wrow["w"], _now_iso()))


def _kp_links_for(c, qids):
    """一批量出题目的标准库关联：{qid: [{id, name, is_primary}]}，主在前。"""
    if not qids:
        return {}
    rows = c.execute(
        f"""SELECT l.question_id, k.id, k.name, l.is_primary
            FROM question_knowledge_points l
            JOIN knowledge_points k ON k.id=l.knowledge_point_id
            WHERE l.question_id IN ({','.join('?' * len(qids))})
            ORDER BY l.question_id, l.is_primary DESC, l.id""",
        tuple(qids)).fetchall()
    out = {qid: [] for qid in qids}
    for r in rows:
        out[r["question_id"]].append(
            {"id": r["id"], "name": r["name"], "is_primary": bool(r["is_primary"])})
    return out


def _attach_kp_links(c, d):
    """给一道题的对外形态补上标准库关联：knowledge_point_links（带名字）、
    knowledge_point_ids、knowledge_points_unlinked（自由文本里没链上库的名字）。"""
    links = _kp_links_for(c, [d["id"]]).get(d["id"], [])
    d["knowledge_point_links"] = links
    d["knowledge_point_ids"] = [l["id"] for l in links]
    linked_names = {l["name"] for l in links}
    d["knowledge_points_unlinked"] = [
        n for n in (d.get("knowledge_points") or []) if n not in linked_names]
    return d


def _attach_kp_links_batch(c, ds):
    """批量版 _attach_kp_links：列表接口一次查询，不逐题查库。"""
    m = _kp_links_for(c, [d["id"] for d in ds])
    for d in ds:
        links = m.get(d["id"], [])
        d["knowledge_point_links"] = links
        d["knowledge_point_ids"] = [l["id"] for l in links]
        linked_names = {l["name"] for l in links}
        d["knowledge_points_unlinked"] = [
            n for n in (d.get("knowledge_points") or []) if n not in linked_names]
    return ds


def _sync_question_kps(c, qid, names=None):
    """按题目当前的 knowledge_points（自由文本）匹配标准库，重建关联；
    names 显式传入时按传入清单匹配（Kristen 批卷入口把 knowledge_points
    与 topic_knowledge_points 合并对接知识库时用，现有识别流程不传、不变）：
    第一个匹配到的是主知识点，最多再带 4 个辅助（共 5 个）；一个都匹配不到
    就不建关联（待归类，自由文字保留，允许自定义知识点；匹配失败不算分析失败）。
    同时写匹配状态：matched=已链上标准库，pending=还没分析完，
    unmatched=分析完了但没匹配上。"""
    q = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        return
    prof = c.execute("SELECT * FROM profiles WHERE id=?", (q["profile_id"],)).fetchone()
    grade = prof["grade"] if prof else ""
    if names is None:
        try:
            names = json.loads(q["knowledge_points"] or "[]")
        except (json.JSONDecodeError, TypeError):
            names = []
    matched = []
    for n in names:
        kid = _match_kp_id(c, q["subject"], n, grade=grade)
        if kid and kid not in matched:
            matched.append(kid)
    old = [r[0] for r in c.execute(
        "SELECT knowledge_point_id FROM question_knowledge_points WHERE question_id=?", (qid,))]
    c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
    for i, kid in enumerate(matched[:5]):
        c.execute("""INSERT INTO question_knowledge_points
                     (question_id, knowledge_point_id, is_primary) VALUES (?,?,?)""",
                  (qid, kid, 1 if i == 0 else 0))
    if matched:
        status = "matched"
    elif (q["analysis_status"] or "pending") == "success":
        status = "unmatched"
    else:
        status = "pending"
    c.execute("UPDATE questions SET kp_match_status=? WHERE id=?", (status, qid))
    for kid in set(old) | set(matched[:5]):
        _refresh_kp_stats(c, q["profile_id"], kid)


def _kp_weak_score(question_count, repeat_count, review_count, correct_count, last_days):
    """综合薄弱度：错题频率 30% + 重复错误 30% + 重练表现 25% + 时间衰减 15%。
    freq：题数/5 封顶；repeat：反复错（错≥2 次）的题占比；
    review：1-做对率（无复习记录取 0.5）；decay：最近 7 天内有活动为 1，
    30 天后为 0，线性衰减。"""
    n = question_count or 0
    if n == 0:
        return 0.0
    freq = min(1.0, n / 5.0)
    repeat = min(1.0, (repeat_count or 0) / n)
    review_perf = (1.0 - (correct_count or 0) / review_count) if review_count else 0.5
    decay = max(0.0, 1.0 - max(0, last_days or 0) / 30.0)
    return round(0.30 * freq + 0.30 * repeat + 0.25 * review_perf + 0.15 * decay, 4)


# ---------- 复习调度：候选池 + 场次 ----------
# ---------- 错题分类（第一期）：学科必选、标准知识点核心、主错因必选 ----------
# ---------- 错因分类（可配，存在 error_types 表里） ----------
# 默认 10 类 + 待判断（ChatGPT 推荐清单，2026-12-04 Tristan 定，取代旧 7 类）：
# 知识性 5 类 + 非知识性 5 类；每题只选一个主因，AI 预选、家长确认；
# 不用“粗心/不认真”这类贴标签的词。已有题存的旧错因值不动、不强制迁移。
# ERROR_TYPES 只是没建表/表空时的兜底默认，真正来源是 error_types 表。
ERROR_TYPES = ("概念不清", "公式规则不熟", "知识点遗漏", "方法不会", "知识迁移困难",
               "审题理解错误", "思路判断错误", "计算操作错误", "书写表达错误", "注意检查不足",
               "待判断")
ERROR_TYPES_REAL = ERROR_TYPES[:-1]  # 去掉待判断：次错因只能是真错因

# 默认分类的解释 + 典型案例（贴近孩子作业场景；种子数据，存库后随分类可改）。
# 案例按学科各一个（数学 / 语文 / 英语 / 科学），存在 example 一个字段里，
# 格式“数学：…；语文：…；英语：…；科学：…”；分类本身全科通用，案例只为
# 家长选的时候好对号、AI 预选时好区分；设置页和提示词清单都直接显示这一串。
DEFAULT_ERROR_TYPES = (
    ("概念不清", "概念、定义、性质没弄懂，不知道题目说的是什么。",
     "数学：把“质数”当成“奇数”，认为 9 是质数；语文：把“比喻”和“拟人”分不清，把“小鸟在唱歌”当成比喻句；英语：不知道 he 后面动词要加 s，写成 \"He go to school.\"；科学：把“质量”和“重量”当成一回事，认为到了月球质量会变小。"),
    ("公式规则不熟", "公式、定理、运算规则没记住或记混了，到用的时候想不起来。",
     "数学：长方形面积公式记混，算成了（长+宽）×2；语文：“的/地/得”用法记混，“跑得很快”写成“跑的很快”；英语：study 的过去式记混，写成 \"studyed\" 而不是 \"studied\"；科学：化学方程式配平规则不熟，H₂+O₂→H₂O 没配平就交了。"),
    ("知识点遗漏", "解题漏掉了一个条件、一种情况或一个知识点，没考虑全。",
     "数学：解方程漏了“x≠0”这个条件，只写了一个答案；语文：阅读题漏了“从文中找出”这个要求，自己编了一个答案；英语：填空漏了冠词，写成 \"I have apple.\" 而不是 \"an apple\"；科学：做浮力题漏了“漂浮时浮力等于重力”这个条件。"),
    ("方法不会", "不知道这道题该用什么方法、从哪一步下手。",
     "数学：应用题不知道先设未知数，只会干瞪着题目；语文：写作文不知道先列提纲，下笔就跑题；英语：阅读理解不知道先看问题再读文章，读完全文也找不到答案；科学：实验题不知道先写实验步骤，只写了结论。"),
    ("知识迁移困难", "课堂例题会做，换个问法、换个数、换个情境就不会了。",
     "数学：例题是买 3 支笔，这道题是买 5 本本子，思路就断了；语文：课内学过的“举例子”说明方法，换到课外阅读题就认不出来；英语：课上学了 \"I like apples.\"，换成 \"She likes apples.\" 就不会加 s；科学：课堂上会算滑轮省力，换到生活中吊东西的题就不会用了。"),
    ("审题理解错误", "题目要求没看对、没理解对，按理解偏了的意思去做了。",
     "数学：题目问“最少要几辆车”，他按“最多”去算了；语文：题目问“加点字的意思”，他答成了“整句话的意思”；英语：题目要求选“不正确的一项”，他按“正确的一项”选了；科学：题目问“下列说法错误的是”，他按“正确的是”选了。"),
    ("思路判断错误", "解题方向想偏了，选错了方法或策略，越做越不对。",
     "数学：该用除法比较大小，他用了减法；语文：阅读题该从“原因”角度答，他答成了“结果”；英语：该用 \"because\" 回答原因，他用了 \"so\"；科学：该先判断电路是串联还是并联，他直接算了电流。"),
    ("计算操作错误", "思路是对的，计算、口算、进退位、符号这一步算错了。",
     "数学：12×8 算成 86；语文：数笔画数错了，“鼎”字少算了一画；英语：听力题把 \"fifteen\" 听成 \"fifty\"，数字听错了；科学：单位换算错了，1.5 米写成 15 厘米。"),
    ("书写表达错误", "意思对，但写出来不对：答案写错、格式不对、单位漏了、符号写错。",
     "数学：面积算出 24，忘了写单位“平方厘米”；语文：作文里把“已经”写成“以经”，同音字写错了；英语：句子开头字母没大写，写成 \"she is my friend.\"；科学：化学符号大小写错了，把 CO（一氧化碳）写成 Co（钴）。"),
    ("注意检查不足", "做的时候不留心、做完没检查，小疏忽没发现就交上去了。",
     "数学：把题目里的 12 抄成 21；算完没验算，错了也没发现；语文：抄写课文时漏抄了一行，交前没对着原文检查；英语：抄单词漏了一个字母，写完没对照单词表检查；科学：实验数据抄错了一位小数，交前没核对原始记录。"),
    ("待判断", "还没看出来错在哪，先放着，等家长核对时再定。",
     ""),
)

# 上一版种子（2026-12-04 14:16 前已推 main head aca2f238）：案例只有数学一个。
# 老库升级时只把“还等于旧数学案例”的行换成四科案例，家长改过的案例不动。
OLD_ERROR_TYPE_EXAMPLES = {
    "概念不清": "把“质数”当成“奇数”，认为 9 是质数。",
    "公式规则不熟": "长方形面积公式记混，算成了（长+宽）×2。",
    "知识点遗漏": "解方程漏了“x≠0”这个条件，只写了一个答案。",
    "方法不会": "应用题不知道先设未知数，只会干瞪着题目。",
    "知识迁移困难": "例题是买 3 支笔，这道题是买 5 本本子，思路就断了。",
    "审题理解错误": "题目问“最少要几辆车”，他按“最多”去算了。",
    "思路判断错误": "该用除法比较大小，他用了减法。",
    "计算操作错误": "12×8 算成 86。",
    "书写表达错误": "面积算出 24，忘了写单位“平方厘米”。",
    "注意检查不足": "把题目里的 12 抄成 21；算完没验算，错了也没发现。",
}


def _error_types(c):
    """当前错因分类列表（按 sort_order）：[{id, name, is_pending, sort_order,
    description, example}]；表空时回默认（老库迁移中途也能用）。"""
    try:
        rows = c.execute("SELECT * FROM error_types ORDER BY sort_order, id").fetchall()
    except Exception:
        rows = []
    if not rows:
        return [{"id": None, "name": n, "is_pending": 1 if n == "待判断" else 0,
                 "sort_order": i + 1, "description": d, "example": e}
                for i, (n, d, e) in enumerate(DEFAULT_ERROR_TYPES)]
    return [dict(r) for r in rows]


def _error_type_names(c, include_pending=True):
    """当前错因分类名（按 sort_order，待判断在最后）。"""
    names = [t["name"] for t in _error_types(c)]
    return names if include_pending else [n for n in names if n != "待判断"]


def _error_type_real_names(c):
    return _error_type_names(c, include_pending=False)


def _seed_error_types(c):
    """默认分类只在表空时播种一次（新库 / 老库升级）；家长改过名、删过、
    加过的分类不再重播，不覆盖、不复活。已播种的老库：案例还等于上一版
    数学单案例的行，升级成四科案例；家长改过的案例不动。"""
    try:
        n = c.execute("SELECT COUNT(*) FROM error_types").fetchone()[0]
    except Exception:
        return
    if n:
        for name, _desc, new_ex in DEFAULT_ERROR_TYPES:
            old_ex = OLD_ERROR_TYPE_EXAMPLES.get(name)
            if old_ex:
                c.execute("UPDATE error_types SET example=? WHERE name=? AND example=?",
                          (new_ex, name, old_ex))
        return
    for i, (name, desc, ex) in enumerate(DEFAULT_ERROR_TYPES):
        c.execute("INSERT OR IGNORE INTO error_types "
                  "(name, is_pending, sort_order, description, example) VALUES (?,?,?,?,?)",
                  (name, 1 if name == "待判断" else 0, i + 1, desc, ex))


# 旧 7 类 → 新 10 类（2026-12-06 迁移；映射就是 _classify_error_type(旧名)
# 按默认 10 类算出的结果，与上面注释一致；概念不清本身就是新类，不在表里）：
# 知识遗忘→公式规则不熟（命中“遗忘”）、方法错误→方法不会（命中“方法”）、
# 审题错误→审题理解错误（命中“审题”）、计算错误→计算操作错误（命中“计算”）、
# 表达错误→书写表达错误（命中“表达”）、粗心失误→注意检查不足（命中“粗心”）。
_LEGACY_ERROR_TYPE_MAP = {
    "知识遗忘": "公式规则不熟",
    "方法错误": "方法不会",
    "审题错误": "审题理解错误",
    "计算错误": "计算操作错误",
    "表达错误": "书写表达错误",
    "粗心失误": "注意检查不足",
}


def _migrate_error_types_legacy(c):
    """旧 7 类 → 新 10 类，一次性幂等迁移（2026-12-06 Tristan 定）：
    根因——12-04 之前旧 7 类名若还留在 error_types 表里，_seed_error_types
    只在表空时播种、从不改名，_classify_error_type 里 `if name not in
    allowed: continue` 会把新 10 类全跳过，AI 只给了错因文字的卡全落到
    待判断。启动时做三件事：① error_types 表里的旧名重命名到新名（新名
    已在表里时先把题迁过去再删旧行，保留新行的解释/案例）；② 已入库题的
    error_type / error_type_secondary / ai_error_type 里的旧名同步改名，
    次错因撞上主错因的清掉；③ 补齐新 10 类 + 待判断里缺的行（旧 7 类只
    覆盖新 10 类中的 7 类，知识点遗漏/知识迁移困难/思路判断错误没有旧名
    可改），并把默认行的顺序归位（旧表“待判断”是第 8 位，新表是第 11 位）。
    ③ 只在表里真有旧名时做，新表里家长删过的分类不复活。已是新表的库：
    无旧名、无缺行，全程 no-op，可重复跑；只改名，不重算任何一题的分类
    （待判断的行不动，等家长核对）。"""
    try:
        rows = c.execute("SELECT * FROM error_types").fetchall()
    except Exception:
        return
    names = {r["name"] for r in rows}
    found_legacy = any(old in names for old in _LEGACY_ERROR_TYPE_MAP)
    new_order = {n: i + 1 for i, (n, _d, _e) in enumerate(DEFAULT_ERROR_TYPES)}
    new_desc = {n: d for n, d, _e in DEFAULT_ERROR_TYPES}
    new_ex = {n: e for n, _d, e in DEFAULT_ERROR_TYPES}
    for old, new in _LEGACY_ERROR_TYPE_MAP.items():
        if old not in names:
            continue
        if new in names:
            # 新行已在：题先迁过去，旧行再删，新行的解释/案例不动。
            for col in ("error_type", "error_type_secondary", "ai_error_type"):
                c.execute(f"UPDATE questions SET {col}=? WHERE {col}=?", (new, old))
            c.execute("DELETE FROM error_types WHERE name=?", (old,))
        else:
            # 旧行原地改名：新名的位置/解释/案例以新清单为准（旧行早于
            # 分类编辑功能，其文字描述的是旧类，留着会误导）。
            c.execute("UPDATE error_types SET name=?, sort_order=?, is_pending=0,"
                      " description=?, example=? WHERE name=?",
                      (new, new_order[new], new_desc[new], new_ex[new], old))
        names.discard(old)
        names.add(new)
    if found_legacy:
        # 只在真有旧名时补齐 + 归一顺序：旧 7 类只覆盖新 10 类中的 7 类，
        # 知识点遗漏/知识迁移困难/思路判断错误没有旧名可改；旧表里“待判断”
        # 的 sort_order 是 8，新表里是 11，也一并归位。只在真有旧名时做——
        # 新表里家长删过的分类不复活，也不改写现有顺序。
        for i, (name, desc, ex) in enumerate(DEFAULT_ERROR_TYPES):
            c.execute("INSERT OR IGNORE INTO error_types "
                      "(name, is_pending, sort_order, description, example) VALUES (?,?,?,?,?)",
                      (name, 1 if name == "待判断" else 0, i + 1, desc, ex))
        for i, (name, _d, _e) in enumerate(DEFAULT_ERROR_TYPES):
            c.execute("UPDATE error_types SET sort_order=?, is_pending=? WHERE name=?",
                      (i + 1, 1 if name == "待判断" else 0, name))
        # 默认行里解释/案例空的填默认值（概念不清不在改名表里，旧行空着就
        # 留空了；有文字的不动，家长改过的不覆盖）。
        for name, desc, ex in DEFAULT_ERROR_TYPES:
            c.execute("UPDATE error_types SET description=? WHERE name=? AND TRIM(COALESCE(description,''))=''",
                      (desc, name))
            c.execute("UPDATE error_types SET example=? WHERE name=? AND TRIM(COALESCE(example,''))=''",
                      (ex, name))
    # 已入库题里的旧名同步改名（表里已无旧名时也跑：题里可能残留旧名）。
    for old, new in _LEGACY_ERROR_TYPE_MAP.items():
        for col in ("error_type", "error_type_secondary", "ai_error_type"):
            c.execute(f"UPDATE questions SET {col}=? WHERE {col}=?", (new, old))
    # 次错因改名后撞上主错因的清掉（与删分类时的规则一致）。
    c.execute("UPDATE questions SET error_type_secondary=''"
              " WHERE error_type_secondary<>'' AND error_type_secondary=error_type")


def _check_error_type(v, c=None, *, allow_pending=True):
    """错因校验（以库里分类为准）：空=未填；清单里的值原样；不在清单里的
    （AI/旧值/手填错别字）归待判断，不 400 拦住入库，原文另存 error_reason。"""
    if v is None or v == "":
        return ""
    v = str(v).strip()
    if not v:
        return ""
    names = _error_type_names(c) if c is not None else list(ERROR_TYPES)
    if not allow_pending:
        names = [n for n in names if n != "待判断"]
    return v if v in names else "待判断"


def _check_error_type_secondary(v, primary, c=None):
    """次错因：可选；填了必须是真错因之一，且不能和主错因相同；
    填了次错因要先填主错因；不在清单里的留空，不硬塞。"""
    if v is None or v == "":
        return ""
    if not (primary or ""):
        raise HTTPException(400, "填了次错因要先填主错因")
    v = str(v).strip()
    real = _error_type_real_names(c) if c is not None else list(ERROR_TYPES_REAL)
    if v not in real:
        return ""
    if v == primary:
        return ""
    return v


# 旧 7 类名（2026-12-04 之前）：新清单取代了它们，但已有题、旧文本里还
# 可能出现；归一时尽量映射到最接近的新类，不丢。
_LEGACY_ERROR_TYPES = ("概念不清", "知识遗忘", "方法错误", "审题错误",
                       "计算错误", "表达错误", "粗心失误")


def _text_entry_error_type(c, et_raw):
    """文本录入的错因归一：错因栏填的是分类名（新/旧）就归到当前分类；
    填的是描述文字就按关键词映射最接近的分类，映射不了归待判断，
    原文保留在 error_reason 里。返回 (error_type, error_reason)。"""
    et_raw = (et_raw or "").strip()
    if not et_raw:
        return "", ""
    if et_raw in _error_type_real_names(c):
        return et_raw, ""
    if et_raw in _LEGACY_ERROR_TYPES:
        return _resolve_ai_error_type(c, et_raw, ""), ""
    return _classify_error_type(et_raw, c), et_raw
# 旧类尽量映射到最接近的新类：知识遗忘→公式规则不熟、方法错误→方法不会、
# 计算错误→计算操作错误、表达错误→书写表达错误、粗心失误→注意检查不足。
_ERROR_TYPE_KEYWORDS = (
    ("概念不清", ("概念", "定义", "不懂", "不知道是什么", "没弄懂", "不理解")),
    ("公式规则不熟", ("公式", "定理", "法则", "规则", "口诀", "记错", "记不清",
                     "忘记", "忘了", "想不起来", "遗忘")),
    ("知识点遗漏", ("遗漏", "漏掉", "少了", "没考虑到", "没考虑", "少考虑", "漏了个",
                     "漏了一个", "没想到", "忽略")),
    ("知识迁移困难", ("迁移", "套用", "变式", "换个题就不会", "举一反三", "换个数就不会",
                     "换个问法就不会")),
    ("方法不会", ("方法", "不会做", "不知道怎么做", "没思路", "无从下手", "没办法")),
    ("审题理解错误", ("审题", "看错", "漏看", "题意", "读错", "看漏", "理解错", "误解")),
    ("思路判断错误", ("选错", "判断", "想错", "方向错", "用错方法", "策略")),
    ("计算操作错误", ("计算", "算错", "口算", "进位", "退位", "小数点", "加减")),
    ("书写表达错误", ("书写", "表达", "格式", "单位", "写错", "符号", "抄错")),
    ("注意检查不足", ("粗心", "马虎", "不小心", "大意", "没检查", "忘检查", "漏检查")),
)


def _classify_error_type(error_reason, c=None):
    """从错因文字派生错因分类；对不上关键词就归待判断（不猜）。
    传 c 时只返回库里还在的分类（被删/改名的默认类不再派生）；不传 c 用默认 10 类。"""
    text = (error_reason or "").strip()
    if not text:
        return "待判断"
    allowed = None
    if c is not None:
        try:
            allowed = set(_error_type_names(c))
        except Exception:
            allowed = None
    for name, kws in _ERROR_TYPE_KEYWORDS:
        if allowed is not None and name not in allowed:
            continue
        if any(kw in text for kw in kws):
            return name
    return "待判断"


def _resolve_ai_error_type(c, et_raw, err_reason):
    """AI 给的错因归一：清单里的直接用；不在清单里的尽量映射最接近的
    （先按 AI 给的错因名本身关键词映射，再按错因文字映射），映射不了归
    待判断；error_reason 原文另存，不丢。"""
    et = (et_raw or "").strip()
    names = _error_type_names(c)
    if et and et in names:
        return et
    for text in (et, err_reason):
        mapped = _classify_error_type(text, c)
        if mapped != "待判断":
            return mapped
    return "待判断"


def _resolve_ai_error_type_secondary(c, et2_raw, primary):
    """AI 给的次错因归一：真错因清单里、且和主错因不同的保留；否则按错因名
    关键词映射一次，映射不了留空。"""
    et2 = (et2_raw or "").strip()
    real = _error_type_real_names(c)
    if et2 and et2 in real and et2 != primary:
        return et2
    if et2:
        mapped = _classify_error_type(et2, c)
        if mapped in real and mapped != primary:
            return mapped
    return ""


def _kp_row_out(row):
    """知识点库行出参：aliases/grades 从 JSON 文本还原；parent_id/is_active
    原样带出（is_active 0=停用，默认 1）。"""
    d = dict(row)
    for k in ("aliases", "grades"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except json.JSONDecodeError:
            d[k] = []
    d["parent_id"] = row["parent_id"] if "parent_id" in row.keys() else None
    d["is_active"] = int(row["is_active"]) if "is_active" in row.keys() else 1
    return d


def _validate_kp_parent(c, kp_id, parent_id, subject):
    """父子层级校验：上级必须存在、同学科、启用中；不能是自己、不能成环
    （沿上级链往上走，走到自己就说明成环）。返回归一后的 parent_id。"""
    if not parent_id:
        return None
    parent_id = parent_id.strip()
    if not parent_id:
        return None
    if kp_id and parent_id == kp_id:
        raise HTTPException(400, "上级知识点不能是自己")
    prow = c.execute("SELECT * FROM knowledge_points WHERE id=?", (parent_id,)).fetchone()
    if not prow:
        raise HTTPException(400, f"上级知识点不存在：{parent_id}")
    if prow["subject"] != subject:
        raise HTTPException(400, "上级知识点必须与本知识点同学科")
    if int(prow["is_active"] or 0) == 0:
        raise HTTPException(400, "上级知识点已停用，不能挂在它下面")
    seen = {parent_id}
    cur = prow["parent_id"]
    while cur:
        if kp_id and cur == kp_id:
            raise HTTPException(400, "上级知识点成环：不能把祖先设成自己的上级")
        if cur in seen:
            raise HTTPException(400, "上级知识点链本身已成环")
        seen.add(cur)
        nxt = c.execute("SELECT parent_id FROM knowledge_points WHERE id=?", (cur,)).fetchone()
        cur = nxt["parent_id"] if nxt else None
    return parent_id


def _kp_active_children(c, kp_id):
    return c.execute("SELECT id FROM knowledge_points WHERE parent_id=? AND is_active=1",
                     (kp_id,)).fetchall()


def _kp_candidates(c, subject, grade):
    """后端先按年级+学科筛候选：只给种子库里该科该年级的点（第一期 35 点种子，
    453 点全量导入是第二期）。返回 [(id, name)]，供 AI 从中选。
    停用的点不进候选（is_active=0 的不返回）。
    导入点带 external_id：候选名写成“配方法（cnm_221）”，AI 照抄编号回来，
    后端按 external_id 直链，名字对不上也不丢（_match_kp_id 先认编号）。"""
    rows = c.execute("SELECT * FROM knowledge_points WHERE subject=? AND is_active=1 ORDER BY domain, name",
                     (subject,)).fetchall()
    out = []
    for r in rows:
        try:
            grades = json.loads(r["grades"] or "[]")
        except json.JSONDecodeError:
            grades = []
        if grade and grades and grade not in grades:
            continue
        name = r["name"]
        ext = r["external_id"] if "external_id" in r.keys() else None
        if ext:
            name = f"{name}（{ext}）"
        out.append((r["id"], name))
    return out


def _maybe_admit(c, qid):
    """家长确认即正式收录：collection_status 置 collected，之后才能进复习。
    （2026-12-03 Tristan 定：Muse 审核不再是关卡，只认家长这一道确认；
    muse_reviewed 列还留着兼容老接口，但不再参与收录判断。）
    没切题（needs_manual_crop）的不论如何都不收。调用方负责事务。"""
    q = c.execute("SELECT parent_reviewed, needs_manual_crop, collection_status"
                  " FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        return False
    if q["parent_reviewed"] and not q["needs_manual_crop"] \
            and q["collection_status"] != "collected":
        c.execute("UPDATE questions SET collection_status='collected',"
                  " collected_at=datetime('now','localtime'),"
                  " updated_at=datetime('now','localtime') WHERE id=?", (qid,))
        return True
    return False


def _review_candidates(c, profile_id, today_s):
    """每日复习候选池：学习中、待复习、未标记困难、未删除、已纳入巩固；
    按 P0/P1/P2/P3 动态优先级排（跨学科混排，默认不按学科分组）。
    已确认概念已去掉（2026-12-05 Tristan 定）：入库即进候选，不再按确认/
    收录状态过滤。分析不卡复习（2026-12-03 Tristan 定）：分析中/失败也照常
    练，步骤补上后自动显示；分析失败卡上有重试入口，不用等成功才开练。"""
    rows = c.execute("""SELECT * FROM questions WHERE profile_id=?
                        AND mastery_status='learning'
                        AND review_status='pending'
                        AND difficult=0 AND deleted_at IS NULL AND screen_status='include'""",
                     (profile_id,)).fetchall()
    tomorrow_s = (date.today() + timedelta(days=1)).isoformat()
    out = []
    for r in rows:
        q = dict(r)
        if q["interval_stage"] == 0 and (q["consecutive_wrong"] or 0) > 0:
            prio, key2 = 0, f"{1000 - (q['consecutive_wrong'] or 0):04d}"
        elif q["next_review_date"] and q["next_review_date"] < today_s:
            prio, key2 = 1, q["next_review_date"]
        elif (q["interval_stage"] == 0 and (q["consecutive_wrong"] or 0) == 0
              and q["next_review_date"] and q["next_review_date"] >= today_s):
            # 新入库：刚入库的题当天就能练（2026-12-04 修：以前按 created_at
            # 算两天内，草稿放久了才入库的题当天进不了复习；现在按入库后定的
            # next_review_date（入库当天+1 天）认，刚入库的 stage 0 题都算新收录）
            prio, key2 = 2, q["next_review_date"]
        elif q["next_review_date"] and q["next_review_date"] <= tomorrow_s:
            prio, key2 = 3, q["next_review_date"]
        else:
            continue
        q["_prio"] = prio
        q["_key2"] = key2
        out.append(q)
    out.sort(key=lambda q: (q["_prio"], q["_key2"]))
    return out


def _session_public(row):
    """场次对外形态：不限时——不算剩余时间、不因超时变 expired。
    老库里已存的 expired 场次当 active 用（升级后当天可继续练）；
    deadline_at 列保留兼容，不再读写它做任何判断。"""
    d = dict(row)
    if d.get("status") == "expired":
        d["status"] = "active"
    return d


_UNSET = object()  # 哨兵：区分“没传这个参数”和“传了 None”


def _reopen_session(c, sess_id, target_count=_UNSET):
    """重开已结束的场次：2026-12-04 Tristan 定——重练不要有“今日已结束就锁死”
    的限制；点过“结束”之后再点开始，同一场次直接重开，不锁死、不另开新场次。
    target_count 传了就顺带换成本次的题数（开始时选的数量），没传不动。"""
    if target_count is _UNSET:
        c.execute("UPDATE review_sessions SET status='active', ended_at='' WHERE id=?", (sess_id,))
    else:
        c.execute("UPDATE review_sessions SET status='active', ended_at='', target_count=? WHERE id=?",
                  (target_count, sess_id))


def _get_today_session(c, profile_id):
    row = c.execute("SELECT * FROM review_sessions WHERE profile_id=? AND review_date=?",
                    (profile_id, _today_s())).fetchone()
    if not row:
        return None
    return _session_public(row)


def _start_session(profile_id, target_count=None):
    now = datetime.now()
    started = now.isoformat(timespec="seconds")
    deadline = ""  # 不限时：不设 deadline
    try:
        with conn() as c:
            cur = c.execute("""INSERT INTO review_sessions
                               (profile_id, review_date, started_at, deadline_at, status, question_count, target_count)
                               VALUES (?,?,?,?,'active',0,?)""",
                            (profile_id, _today_s(), started, deadline, target_count))
            sid = cur.lastrowid
    except sqlite3.IntegrityError:
        # 并发：两个标签页同时开始只产生一个场次（UNIQUE 约束兜底）
        with conn() as c:
            row = c.execute("SELECT * FROM review_sessions WHERE profile_id=? AND review_date=?",
                            (profile_id, _today_s())).fetchone()
        return _session_public(row)
    with conn() as c:
        return _session_public(c.execute("SELECT * FROM review_sessions WHERE id=?", (sid,)).fetchone())


def _json_str_list(v):
    """库里 JSON 文本字段归一化成字符串数组：JSON 数组原样取；纯文本按行拆；
    其它/空一律 []。重练接口曾直接把 JSON 字符串原样返回，前端 .map 就崩
    （2026-12-04 Tristan 报 q.options.map is not a function）。"""
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    if isinstance(v, str) and v.strip():
        try:
            parsed = json.loads(v)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if str(x).strip()]
        except (json.JSONDecodeError, TypeError):
            pass
        return [ln.strip() for ln in v.splitlines() if ln.strip()]
    return []


def _public_review_question(q):
    """复习时只给干净题目：题干 + 印刷选项 + 题目配图（重做就看这些），
    不给孩子错解、正确答案、错因、步骤（复习时默认隐藏）。"""
    return {"id": q["id"], "profile_id": q["profile_id"], "subject": q["subject"],
            "question_type": q.get("question_type") or "", "question_text": q["question_text"] or "",
            "options": _json_str_list(q.get("options")),
            "figure_images": _json_str_list(q.get("figure_images")),
            "priority": q.get("_prio"), "interval_stage": q["interval_stage"],
            "consecutive_wrong": q.get("consecutive_wrong") or 0,
            "next_review_date": q.get("next_review_date")}


BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("WQ_DB", BASE / "wrong_questions.db"))
UPLOAD_DIR = BASE / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

INTERVALS = [1, 2, 4, 7, 15, 30]  # 天
# 重练不限量不限时：没有每日题量/分钟上限，DAILY_MINUTES 与 TIME_WEIGHT 已删。
# 学科池（2026-12-02 Tristan 定：每个孩子从池子里勾选，至少 1 科；
# 以后加新科只往 SUBJECT_POOL 里加，不改表、不改接口）。
SUBJECT_POOL = ["数学", "语文", "英语", "科学", "物理", "化学", "生物", "历史", "地理"]
# 年级白名单（2026-12-04 Tristan 定：按学段分 12 个值；初中仍用“初一/初二/初三”
# 写法，与现有数据兼容；现有两个孩子「小学四年级」「初三」不动、不用迁移）。
GRADE_GROUPS = {"小学": ["小学一年级", "小学二年级", "小学三年级", "小学四年级", "小学五年级", "小学六年级"],
                "初中": ["初一", "初二", "初三"],
                "高中": ["高一", "高二", "高三"]}
GRADES = [g for _grp in GRADE_GROUPS.values() for g in _grp]
# 年级优先顺序（2026-12-04 Tristan 定：目前只用得到小学四年级和初三，
# 年级下拉/筛选里这两个排前面，其他年级收在后面；架子 12 个年级都在）。
PRIORITY_GRADES = ["小学四年级", "初三"]
GRADE_ORDER = PRIORITY_GRADES + [g for g in GRADES if g not in PRIORITY_GRADES]
# 年级 -> 新建孩子时的默认推荐科目（不再是硬性映射，各孩子可自选）。
GRADE_SUBJECTS = {"初三": ["数学", "语文", "英语", "科学"],
                  "小学四年级": ["数学", "语文", "英语", "科学"]}
ACTIVE_SUBJECTS = ["数学", "语文", "英语", "科学"]
FUTURE_SUBJECTS = ["物理", "化学", "生物", "历史", "地理"]


def default_subjects_for_grade(grade):
    return list(GRADE_SUBJECTS.get(grade, ACTIVE_SUBJECTS))


def subjects_for_grade(grade):
    return default_subjects_for_grade(grade)


def normalize_subjects(subjects):
    """校验孩子自选学科：必须在池子里、至少 1 科、去重保序。"""
    if not isinstance(subjects, list) or not subjects:
        raise HTTPException(400, "每个孩子至少选 1 门学科")
    out = []
    for s in subjects:
        if s not in SUBJECT_POOL:
            raise HTTPException(400, f"不在学科池里：{s}")
        if s not in out:
            out.append(s)
    return out


def profile_subjects(prof):
    """该孩子自己的学科列表；老库/空值时按年级默认推荐回落。"""
    try:
        subs = json.loads(prof["subjects"] or "[]")
    except (json.JSONDecodeError, TypeError, KeyError):
        subs = []
    if not subs:
        return default_subjects_for_grade(prof["grade"])
    return [s for s in subs if s in SUBJECT_POOL] or default_subjects_for_grade(prof["grade"])


def profile_out(row):
    d = dict(row)
    d["subjects"] = profile_subjects(row)
    d["active"] = bool(row["active"])
    return d

app = FastAPI(title="错题整理系统")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")
# 前台静态文件（含本地化的 KaTeX：static/katex/，见 static/index.html 头部注释）
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, grade TEXT NOT NULL,
  daily_limit INTEGER NOT NULL DEFAULT 5, daily_minutes INTEGER NOT NULL DEFAULT 15,
  subjects TEXT NOT NULL DEFAULT '[]',
  active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id INTEGER NOT NULL REFERENCES profiles(id),
  subject TEXT NOT NULL DEFAULT '数学', question_type TEXT DEFAULT '',
  question_text TEXT NOT NULL DEFAULT '', student_answer TEXT DEFAULT '',
  correct_answer TEXT DEFAULT '', observed_error TEXT DEFAULT '',
  error_reason TEXT DEFAULT '', teaching_feedback TEXT DEFAULT '',
  knowledge_points TEXT DEFAULT '[]',
  explanation TEXT DEFAULT '', topic_knowledge_points TEXT DEFAULT '[]',
  figure_text TEXT DEFAULT '',
  user_note TEXT DEFAULT '',  /* 家长自己填的备注（2026-12-06），重做页不显示 */
  card_no TEXT DEFAULT '',
  solution_steps TEXT DEFAULT '[]', original_image TEXT DEFAULT '',
  options TEXT DEFAULT '[]', figure_images TEXT DEFAULT '[]',
  muse_reviewed INTEGER NOT NULL DEFAULT 0, parent_reviewed INTEGER NOT NULL DEFAULT 0,
  original_sliced INTEGER NOT NULL DEFAULT 0, needs_manual_crop INTEGER NOT NULL DEFAULT 0,
  source_image TEXT DEFAULT '',
  orientation_status TEXT NOT NULL DEFAULT 'ok'
    CHECK (orientation_status IN ('ok','unknown','confirmed')),
  recognition_status TEXT NOT NULL DEFAULT 'draft'
    CHECK (recognition_status IN ('draft','confirmed','mastered','failed')),
  confidence TEXT DEFAULT 'low' CHECK (confidence IN ('high','medium','low')),
  difficulty TEXT NOT NULL DEFAULT 'normal' CHECK (difficulty IN ('simple','normal','hard')),
  interval_stage INTEGER NOT NULL DEFAULT 0 CHECK (interval_stage BETWEEN 0 AND 6),
  next_review_date TEXT, mastery_status TEXT NOT NULL DEFAULT 'learning'
    CHECK (mastery_status IN ('learning','mastered')),
  wrong_count INTEGER NOT NULL DEFAULT 0, correct_count INTEGER NOT NULL DEFAULT 0,
  is_wrong INTEGER,
  variant_generated INTEGER NOT NULL DEFAULT 0,
  variant_of INTEGER REFERENCES questions(id),
  is_variant INTEGER NOT NULL DEFAULT 0,
  needs_review INTEGER NOT NULL DEFAULT 0,
  reviewed_at TEXT DEFAULT '',
  collection_status TEXT NOT NULL DEFAULT 'collected'
    CHECK (collection_status IN ('pending_collected','collected','not_collected')),
  collected_at TEXT DEFAULT '',  /* 录入时间：collection_status 翻成 collected 的那一刻（2026-12-06 Tristan 定）；created_at 是识别/建卡时间，两码事 */
  analysis_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (analysis_status IN ('pending','processing','success','failed')),
  answer_status TEXT NOT NULL DEFAULT 'uncertain'
    CHECK (answer_status IN ('confident','uncertain','not_applicable')),
  bbox_status TEXT NOT NULL DEFAULT 'uncertain'
    CHECK (bbox_status IN ('ok','uncertain','failed')),
  confirmed_answer TEXT DEFAULT '',
  review_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (review_status IN ('pending','reviewing','archived','trash')),
  consecutive_wrong INTEGER NOT NULL DEFAULT 0,
  total_review_count INTEGER NOT NULL DEFAULT 0,
  last_review_at TEXT DEFAULT '',
  mastered_at TEXT DEFAULT '',
  archived_at TEXT DEFAULT '',
  deleted_at TEXT,
  difficult INTEGER NOT NULL DEFAULT 0,
  prev_review_status TEXT DEFAULT '',
  screen_status TEXT NOT NULL DEFAULT 'include'
    CHECK (screen_status IN ('include','defer','exclude')),
  screen_reason TEXT DEFAULT '',
  error_type TEXT DEFAULT '',
  error_type_secondary TEXT DEFAULT '',
  kp_match_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (kp_match_status IN ('matched','pending','unmatched')),
  kp_manual INTEGER NOT NULL DEFAULT 0,
  error_type_manual INTEGER NOT NULL DEFAULT 0,
  ai_knowledge_points TEXT DEFAULT '[]',
  ai_error_type TEXT DEFAULT '',
  ai_raw_json TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS admin_reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  reviewer TEXT NOT NULL DEFAULT 'muse', action TEXT NOT NULL DEFAULT 'approve',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  review_date TEXT NOT NULL, result TEXT NOT NULL CHECK (result IN ('correct','wrong')),
  duration_seconds INTEGER NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
  answer_note TEXT DEFAULT '', idempotency_key TEXT UNIQUE,
  session_id INTEGER REFERENCES review_sessions(id),
  stage_before INTEGER, stage_after INTEGER,
  hint_used INTEGER NOT NULL DEFAULT 0, independent_correct INTEGER NOT NULL DEFAULT 0,
  answer_text TEXT DEFAULT '', reviewed_at TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ai_qa (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  question_text TEXT NOT NULL, answer_text TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'success' CHECK (status IN ('success','failed')),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS attachments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  file_path TEXT NOT NULL, file_type TEXT NOT NULL DEFAULT 'image',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);
-- 错因分类（2026-12-04 Tristan 定：可配，不写死在代码里）：每类一行，
-- name 唯一；is_pending=1 只有“待判断”这一行，不可改名、不可删；
-- sort_order 定下拉和提示词清单里的顺序；description 是含义解释、
-- example 是典型案例，家长在设置页看得懂、选的时候好区分，随改名一起可改。
CREATE TABLE IF NOT EXISTS error_types (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
  is_pending INTEGER NOT NULL DEFAULT 0,
  sort_order INTEGER NOT NULL DEFAULT 0,
  description TEXT NOT NULL DEFAULT '',
  example TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
-- 登录（2026-12-02 Tristan 定：第一个注册的是管理员）。
-- 密码只存 PBKDF2 哈希（标准库，不引新依赖），不存明文；
-- 登录态用服务端 sessions 表 + HttpOnly Cookie（可吊销），不用 JWT。
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user'
    CHECK (role IN ('admin','user')),
  active INTEGER NOT NULL DEFAULT 1,
  profile_id INTEGER REFERENCES profiles(id),  -- 绑定的孩子档案；NULL=家长/管理员，看全部
  must_change_password INTEGER NOT NULL DEFAULT 0,  -- 1=首次登录必须先改密码
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE,
  user_id INTEGER NOT NULL REFERENCES users(id),
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token);
CREATE INDEX IF NOT EXISTS idx_q_profile ON questions(profile_id, subject, next_review_date);
CREATE INDEX IF NOT EXISTS idx_r_profile ON reviews(profile_id, review_date);
CREATE INDEX IF NOT EXISTS idx_qa_q ON ai_qa(question_id, created_at);
-- v1.0：每日复习场次（每孩子每天一个场次，不限时不限量；deadline_at 列保留兼容，不再使用）
CREATE TABLE IF NOT EXISTS review_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id INTEGER NOT NULL REFERENCES profiles(id),
  review_date TEXT NOT NULL, started_at TEXT NOT NULL, deadline_at TEXT NOT NULL,
  ended_at TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'active'
    CHECK (status IN ('active','completed','expired')),
  question_count INTEGER NOT NULL DEFAULT 0,
  target_count INTEGER,  -- 本次重做题数（2026-12-05 Tristan 定：开始前可选 5/10/20/全部；NULL=全部到期题，只限本次、不作每日上限）
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE(profile_id, review_date)
);
-- v1.0：AI 后台任务队列（建草稿时就建 analysis 任务，确认时只补、不重建）
CREATE TABLE IF NOT EXISTS ai_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  task_type TEXT NOT NULL DEFAULT 'analysis' CHECK (task_type IN ('recognition','analysis')),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','success','failed')),
  retry_count INTEGER NOT NULL DEFAULT 0, max_retries INTEGER NOT NULL DEFAULT 3,
  error_message TEXT DEFAULT '', started_at TEXT DEFAULT '', finished_at TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
-- paper_jobs：整页录入异步任务（2026-12-04：修 iPhone 上传 Load failed）。
-- 整页识别要 150 秒，手机浏览器 60 秒没数据就断连、反代默认 60 秒也断，
-- 同步接口在手机上根本走不完；改成先上传落盘、后台 Worker 认、前端轮询。
-- 不复用 ai_tasks：它绑 question_id（识别前还没有题），且认整页是一题多行。
CREATE TABLE IF NOT EXISTS paper_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL,
  subject TEXT NOT NULL DEFAULT '数学',
  image_rel TEXT NOT NULL,
  orientation_status TEXT NOT NULL DEFAULT 'ok',
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','success','failed')),
  question_ids TEXT NOT NULL DEFAULT '[]',
  warnings TEXT NOT NULL DEFAULT '[]',
  error_message TEXT DEFAULT '', started_at TEXT DEFAULT '', finished_at TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
-- v1.0：题目关联（判重；question_id 存小 id，防 A-B/B-A 重复）
CREATE TABLE IF NOT EXISTS question_relations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  related_question_id INTEGER NOT NULL REFERENCES questions(id),
  relation_type TEXT NOT NULL DEFAULT 'duplicate' CHECK (relation_type IN ('duplicate','similar')),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE(question_id, related_question_id, relation_type)
);
-- 两段式提示词：第一段存独立表（不塞 settings），改一次写历史、版本号+1
CREATE TABLE IF NOT EXISTS kp_library_meta (
  key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ai_prompt_configs (
  prompt_key TEXT PRIMARY KEY, prompt_name TEXT NOT NULL,
  task_instruction TEXT NOT NULL, default_instruction TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_by TEXT NOT NULL DEFAULT '', is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS ai_prompt_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, prompt_key TEXT NOT NULL,
  version INTEGER NOT NULL, task_instruction TEXT NOT NULL,
  changed_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  changed_by TEXT NOT NULL DEFAULT '', change_note TEXT DEFAULT ''
);
-- 知识点标准库（三级：学科→领域→具体知识点；唯一 ID + 别名 + 适用年级）
-- 阶段一（2026-12-04）：parent_id 父子层级（NULL=顶级点）、is_active 停用
-- （停用只退候选/匹配，不删关联；删除仍走删接口、有关联题须先归类）。
CREATE TABLE IF NOT EXISTS knowledge_points (
  id TEXT PRIMARY KEY, subject TEXT NOT NULL, domain TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
  grades TEXT NOT NULL DEFAULT '[]',
  parent_id TEXT REFERENCES knowledge_points(id),
  is_active INTEGER NOT NULL DEFAULT 1,
  external_id TEXT UNIQUE,
  description TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
-- 先修边（阶段三导入）：学 topic_id 要先会 prerequisite_id；strength
-- hard=必须先会（回溯诊断用），soft=相关提示；reason 是原库给的中文理由。
CREATE TABLE IF NOT EXISTS knowledge_prerequisites (
  topic_id TEXT NOT NULL REFERENCES knowledge_points(id),
  prerequisite_id TEXT NOT NULL REFERENCES knowledge_points(id),
  strength TEXT NOT NULL CHECK (strength IN ('hard','soft')),
  reason TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(topic_id, prerequisite_id)
);
CREATE TABLE IF NOT EXISTS question_knowledge_points (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  knowledge_point_id TEXT NOT NULL REFERENCES knowledge_points(id),
  is_primary INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE(question_id, knowledge_point_id)
);
CREATE TABLE IF NOT EXISTS student_knowledge_stats (
  id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id INTEGER NOT NULL REFERENCES profiles(id),
  knowledge_point_id TEXT NOT NULL REFERENCES knowledge_points(id),
  question_count INTEGER NOT NULL DEFAULT 0, wrong_count INTEGER NOT NULL DEFAULT 0,
  review_count INTEGER NOT NULL DEFAULT 0, correct_count INTEGER NOT NULL DEFAULT 0,
  weighted_question_count REAL NOT NULL DEFAULT 0,
  last_updated TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE(profile_id, knowledge_point_id)
);
CREATE TABLE IF NOT EXISTS student_knowledge_summaries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id INTEGER NOT NULL REFERENCES profiles(id),
  knowledge_point_id TEXT NOT NULL REFERENCES knowledge_points(id),
  summary_json TEXT NOT NULL DEFAULT '{}',
  mastery_level TEXT NOT NULL DEFAULT '待观察'
    CHECK (mastery_level IN ('待观察','薄弱','进步中','已掌握')),
  evidence_question_ids TEXT NOT NULL DEFAULT '[]',
  generated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  generated_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ai_tasks_status ON ai_tasks(status, created_at);
CREATE INDEX IF NOT EXISTS idx_qkp_question ON question_knowledge_points(question_id);
CREATE INDEX IF NOT EXISTS idx_qkp_kp ON question_knowledge_points(knowledge_point_id);
CREATE INDEX IF NOT EXISTS idx_kps_profile_kp ON student_knowledge_stats(profile_id, knowledge_point_id);
CREATE INDEX IF NOT EXISTS idx_sessions_profile_date ON review_sessions(profile_id, review_date);
-- P0 错题库管理：编辑留痕（原始识别数据 / 家长确认后的正式数据 / 孩子复习记录
-- 三者分开：复习记录只走 reviews 表、系统自动记、不允许直接改；这里只记家长
-- 手动编辑的字段级旧值→新值，孩子答案原始记录从最早一条留痕可追溯）。
CREATE TABLE IF NOT EXISTS question_edits (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL
    REFERENCES questions(id) ON DELETE CASCADE,
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  field TEXT NOT NULL, old_value TEXT DEFAULT '', new_value TEXT DEFAULT '',
  edited_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_qedits_question ON question_edits(question_id, created_at);
-- Kristen 批卷错题输入口（2026-12-13 Tristan 定）：request_id 幂等记录。
-- 同一 request_id 重复提交只回第一次建的卡，不重复建；整批题目与本行
-- 在同一事务里落库，任一题校验失败整批回滚。老库靠本段 IF NOT EXISTS
-- 在 init_db 的 executescript(SCHEMA) 里自动补表。
CREATE TABLE IF NOT EXISTS assistant_wrong_question_requests (
  request_id TEXT PRIMARY KEY,
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  subject TEXT NOT NULL DEFAULT '',
  source_title TEXT NOT NULL DEFAULT '',
  source_date TEXT NOT NULL DEFAULT '',
  confirm INTEGER NOT NULL DEFAULT 0,
  question_ids TEXT NOT NULL DEFAULT '[]',
  response_json TEXT NOT NULL DEFAULT '{}',
  created_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
-- 孩子端空间同款界面（2026-12-13 Tristan 定：孩子用的界面和 Muse 错题空间
-- 一模一样）：知识库/题库内容从两个空间迁移进来，按 profile 区分；
-- seed_key 幂等导入（INSERT OR IGNORE），不覆盖已有内容与练习记录。
CREATE TABLE IF NOT EXISTS child_knowledge_library (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  subject TEXT NOT NULL, section TEXT NOT NULL,
  section_label TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '', payload TEXT NOT NULL DEFAULT '{}',
  sort_order INTEGER NOT NULL DEFAULT 0,
  seed_key TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE(profile_id, seed_key)
);
CREATE TABLE IF NOT EXISTS child_quiz_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  subject TEXT NOT NULL, knowledge_point TEXT NOT NULL DEFAULT '',
  question TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]',
  answer_index INTEGER NOT NULL DEFAULT 0,
  explanation TEXT NOT NULL DEFAULT '', error_analysis TEXT NOT NULL DEFAULT '',
  source_question_id TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0,
  seed_key TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE(profile_id, seed_key)
);
CREATE TABLE IF NOT EXISTS child_quiz_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  user_id INTEGER, mode TEXT NOT NULL DEFAULT '',
  total INTEGER NOT NULL DEFAULT 0, correct INTEGER NOT NULL DEFAULT 0,
  wrong_item_ids TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS child_quiz_history (
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  item_id INTEGER NOT NULL REFERENCES child_quiz_items(id),
  last_correct INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
  correct_count INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  PRIMARY KEY(profile_id, item_id)
);
-- 英语单词库（2026-12-13 Tristan 定）：2024 人教新版七/八/九年级全册词表，
-- 按年级→册→单元组织；词表本身全员共享，错过标记按孩子错题卡算。
CREATE TABLE IF NOT EXISTS english_words (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  grade TEXT NOT NULL, book TEXT NOT NULL,
  unit TEXT NOT NULL, unit_title TEXT NOT NULL DEFAULT '',
  word TEXT NOT NULL, phonetic TEXT NOT NULL DEFAULT '',
  pos TEXT NOT NULL DEFAULT '', meaning TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0,
  seed_key TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=5000")
    return c


def _tri_bool(v):
    """is_wrong 三态归一：True/False 原样；None/缺失 → None（待判断）；
    数字按真值；字符串只认明确的真/假词，其他 → None（程序不猜）。"""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
        return None
    return None


def _is_wrong_db(v):
    """三态 is_wrong 转入库值：True→1、False→0、None→NULL（待判断）。"""
    w = _tri_bool(v)
    return None if w is None else (1 if w else 0)


def _migrate_is_wrong_nullable(c):
    """旧库 is_wrong 列是 NOT NULL DEFAULT 1：2026-12-04 起 is_wrong 三态
    （True/False/None=待判断），AI 没给判题结果时存 NULL。SQLite 改不了
    列定义，只能重建表：关外键→按现 SCHEMA 建新表→拷数据→换名→
    开外键→校验。新库建表时已是可空，直接跳过。"""
    info = c.execute("PRAGMA table_info(questions)").fetchall()
    col = next((r for r in info if r[1] == "is_wrong"), None)
    if col is None or not col[3]:  # 没这列（加列循环会补可空列）或已可空
        return
    m = re.search(r"CREATE TABLE IF NOT EXISTS questions \((.*?)\n\);", SCHEMA, re.S)
    if not m:
        raise RuntimeError("is_wrong 列迁移失败：SCHEMA 里找不到 questions 建表语句")
    body = m.group(1).replace("is_wrong INTEGER NOT NULL DEFAULT 1,",
                               "is_wrong INTEGER,")
    cols = [r[1] for r in info]
    collist = ", ".join(f'"{x}"' for x in cols)
    before = c.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("CREATE TABLE questions__new (\n" + body + "\n)")
    c.execute(f"INSERT INTO questions__new ({collist}) SELECT {collist} FROM questions")
    c.execute("DROP TABLE questions")
    c.execute("ALTER TABLE questions__new RENAME TO questions")
    c.commit()
    c.execute("PRAGMA foreign_keys=ON")
    after = c.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
    if after != before:
        raise RuntimeError(f"is_wrong 列迁移丢数据：迁移前 {before} 行，迁移后 {after} 行")
    # 新 schema 的 profile_id 有 REFERENCES profiles(id)，旧库里悬空的
    # profile_id（旧 schema 没这个外键）会在这里报出来——那是旧数据本身
    # 的问题，不是迁移丢数据，只记警告，不阻断启动。
    bad = c.execute("PRAGMA foreign_key_check").fetchall()
    if bad:
        logger.warning("is_wrong 列迁移后外键校验有 %d 条旧数据悬空引用：%s",
                       len(bad), [tuple(r) for r in bad])
    # 重建表会丢掉 questions 上的索引（SCHEMA 里那一个）；init_db 末尾另两
    # 个索引会重建，这里补建这一个。
    c.execute("CREATE INDEX IF NOT EXISTS idx_q_profile "
              "ON questions(profile_id, subject, next_review_date)")


def init_db():
    with conn() as c:
        c.executescript(SCHEMA)
        # 老库迁移：CREATE TABLE IF NOT EXISTS 不会给旧表加列
        cols = {r[1] for r in c.execute("PRAGMA table_info(questions)")}
        for col, ddl in (
                ("variant_of", "ALTER TABLE questions ADD COLUMN variant_of INTEGER REFERENCES questions(id)"),
                ("is_variant", "ALTER TABLE questions ADD COLUMN is_variant INTEGER NOT NULL DEFAULT 0"),
                ("is_wrong", "ALTER TABLE questions ADD COLUMN is_wrong INTEGER"),
                ("needs_review", "ALTER TABLE questions ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0"),
                ("reviewed_at", "ALTER TABLE questions ADD COLUMN reviewed_at TEXT DEFAULT ''"),
                ("collection_status", "ALTER TABLE questions ADD COLUMN collection_status TEXT NOT NULL DEFAULT 'collected' CHECK (collection_status IN ('pending_collected','collected','not_collected'))"),
                ("collected_at", "ALTER TABLE questions ADD COLUMN collected_at TEXT DEFAULT ''"),
                ("analysis_status", "ALTER TABLE questions ADD COLUMN analysis_status TEXT NOT NULL DEFAULT 'pending' CHECK (analysis_status IN ('pending','processing','success','failed'))"),
                ("answer_status", "ALTER TABLE questions ADD COLUMN answer_status TEXT NOT NULL DEFAULT 'uncertain' CHECK (answer_status IN ('confident','uncertain','not_applicable'))"),
                ("bbox_status", "ALTER TABLE questions ADD COLUMN bbox_status TEXT NOT NULL DEFAULT 'uncertain' CHECK (bbox_status IN ('ok','uncertain','failed'))"),
                ("confirmed_answer", "ALTER TABLE questions ADD COLUMN confirmed_answer TEXT DEFAULT ''"),
                ("review_status", "ALTER TABLE questions ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending','reviewing','archived','trash'))"),
                ("consecutive_wrong", "ALTER TABLE questions ADD COLUMN consecutive_wrong INTEGER NOT NULL DEFAULT 0"),
                ("total_review_count", "ALTER TABLE questions ADD COLUMN total_review_count INTEGER NOT NULL DEFAULT 0"),
                ("last_review_at", "ALTER TABLE questions ADD COLUMN last_review_at TEXT DEFAULT ''"),
                ("mastered_at", "ALTER TABLE questions ADD COLUMN mastered_at TEXT DEFAULT ''"),
                ("archived_at", "ALTER TABLE questions ADD COLUMN archived_at TEXT DEFAULT ''"),
                ("deleted_at", "ALTER TABLE questions ADD COLUMN deleted_at TEXT"),
                ("difficult", "ALTER TABLE questions ADD COLUMN difficult INTEGER NOT NULL DEFAULT 0"),
                ("prev_review_status", "ALTER TABLE questions ADD COLUMN prev_review_status TEXT DEFAULT ''"),
                ("screen_status", "ALTER TABLE questions ADD COLUMN screen_status TEXT NOT NULL DEFAULT 'include' CHECK (screen_status IN ('include','defer','exclude'))"),
                ("screen_reason", "ALTER TABLE questions ADD COLUMN screen_reason TEXT DEFAULT ''"),
                ("error_type", "ALTER TABLE questions ADD COLUMN error_type TEXT DEFAULT ''"),
                ("teaching_feedback", "ALTER TABLE questions ADD COLUMN teaching_feedback TEXT DEFAULT ''"),
                ("error_type_secondary", "ALTER TABLE questions ADD COLUMN error_type_secondary TEXT DEFAULT ''"),
                ("kp_match_status", "ALTER TABLE questions ADD COLUMN kp_match_status TEXT NOT NULL DEFAULT 'pending' CHECK (kp_match_status IN ('matched','pending','unmatched'))"),
                ("kp_manual", "ALTER TABLE questions ADD COLUMN kp_manual INTEGER NOT NULL DEFAULT 0"),
                ("error_type_manual", "ALTER TABLE questions ADD COLUMN error_type_manual INTEGER NOT NULL DEFAULT 0"),
                ("ai_knowledge_points", "ALTER TABLE questions ADD COLUMN ai_knowledge_points TEXT DEFAULT '[]'"),
                ("ai_error_type", "ALTER TABLE questions ADD COLUMN ai_error_type TEXT DEFAULT ''"),
                ("explanation", "ALTER TABLE questions ADD COLUMN explanation TEXT DEFAULT ''"),
                ("topic_knowledge_points", "ALTER TABLE questions ADD COLUMN topic_knowledge_points TEXT DEFAULT '[]'"),
                ("figure_text", "ALTER TABLE questions ADD COLUMN figure_text TEXT DEFAULT ''"),
                ("card_no", "ALTER TABLE questions ADD COLUMN card_no TEXT DEFAULT ''"),
                ("options", "ALTER TABLE questions ADD COLUMN options TEXT DEFAULT '[]'"),
                ("figure_images", "ALTER TABLE questions ADD COLUMN figure_images TEXT DEFAULT '[]'"),
                ("muse_reviewed", "ALTER TABLE questions ADD COLUMN muse_reviewed INTEGER NOT NULL DEFAULT 0"),
                ("parent_reviewed", "ALTER TABLE questions ADD COLUMN parent_reviewed INTEGER NOT NULL DEFAULT 0"),
                ("original_sliced", "ALTER TABLE questions ADD COLUMN original_sliced INTEGER NOT NULL DEFAULT 0"),
                ("needs_manual_crop", "ALTER TABLE questions ADD COLUMN needs_manual_crop INTEGER NOT NULL DEFAULT 0"),
                ("source_image", "ALTER TABLE questions ADD COLUMN source_image TEXT DEFAULT ''"),
                ("orientation_status", "ALTER TABLE questions ADD COLUMN orientation_status TEXT NOT NULL DEFAULT 'ok' CHECK (orientation_status IN ('ok','unknown','confirmed'))"),
                ("user_note", "ALTER TABLE questions ADD COLUMN user_note TEXT DEFAULT ''")):
            if col not in cols:
                c.execute(ddl)
        # 旧库 is_wrong 列 NOT NULL 改可空（AI 没判时存 NULL=待判断），见
        # _migrate_is_wrong_nullable；新库已是可空，直接跳过。
        _migrate_is_wrong_nullable(c)
        # 知识点库阶段一：父子层级 parent_id + 停用 is_active（2026-12-04）
        # 阶段三：external_id（外部库稳定 ID，如 cnm_221，不当主键）+
        # description（原库一句话说明 + 掌握标准）。
        kpcols = {r[1] for r in c.execute("PRAGMA table_info(knowledge_points)")}
        for col, ddl in (
                ("parent_id", "ALTER TABLE knowledge_points ADD COLUMN parent_id TEXT REFERENCES knowledge_points(id)"),
                ("is_active", "ALTER TABLE knowledge_points ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"),
                ("external_id", "ALTER TABLE knowledge_points ADD COLUMN external_id TEXT"),
                ("description", "ALTER TABLE knowledge_points ADD COLUMN description TEXT NOT NULL DEFAULT ''")):
            if col not in kpcols:
                c.execute(ddl)
        # UNIQUE 不能写在 ALTER ADD COLUMN 里（SQLite 拒绝），另建唯一索引。
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_kp_external_id "
                  "ON knowledge_points(external_id)")
        # 老行切图回填（2026-12-03 真机 bug：切图功能上线前上传的题，
        # original_image 里是整张试卷，不是切片；original_sliced /
        # needs_manual_crop 列默认值 0，老行没被回填，前端就把它当单题图
        # 展示）。整张图挪到 source_image 当切题源、original_image 置空、
        # 标待人工切题；文件已丢的行也置空、不显示假图。真正已切的行
        # （original_sliced=1 或文件名为 *-crop.jpg）一律不动。
        for r in c.execute(
                "SELECT id, original_image, source_image FROM questions"
                " WHERE original_image<>'' AND original_sliced=0").fetchall():
            rel = r["original_image"] or ""
            if rel.endswith("-crop.jpg"):
                continue
            if (UPLOAD_DIR / rel).exists():
                src = r["source_image"] or rel
                c.execute("UPDATE questions SET source_image=?, original_image='',"
                          " needs_manual_crop=1, original_sliced=0, bbox_status='failed'"
                          " WHERE id=?", (src, r["id"]))
            else:
                c.execute("UPDATE questions SET original_image='', needs_manual_crop=1,"
                          " original_sliced=0, bbox_status='failed' WHERE id=?", (r["id"],))
        # 已切好的老行：区域状态补 'ok'（切图时 bbox 是 ok 的）。
        c.execute("UPDATE questions SET bbox_status='ok'"
                  " WHERE original_sliced=1 AND bbox_status='uncertain'")
        # 老行分析状态回填（2026-12-03 真机 bug：analysis_status 默认值
        # 是 'success'，没分析过的老行也谎称成功，复习候选的 success 关口
        # 等于没设）。没有成功分析任务且正确答案为空的行置 'pending'；
        # 不在这里补建任务——分析任务只在收录确认时建（第一步不提前建）。
        c.execute(
            "UPDATE questions SET analysis_status='pending'"
            " WHERE deleted_at IS NULL AND ("
            " (analysis_status='success' AND TRIM(correct_answer)=''"
            "  AND NOT EXISTS (SELECT 1 FROM ai_tasks WHERE question_id=questions.id"
            "   AND task_type='analysis' AND status='success'))"
            " OR (analysis_status IN ('pending','processing')"
            "  AND NOT EXISTS (SELECT 1 FROM ai_tasks WHERE question_id=questions.id"
            "   AND task_type='analysis' AND status IN ('pending','processing','success'))"
            "))")
        # 家长确认即收录（2026-12-03 Tristan 定，Muse 审核不再是关卡）：
        # 已收录的老题两道都算通过，不卡住
        c.execute("UPDATE questions SET muse_reviewed=1, parent_reviewed=1 WHERE collection_status='collected'")
        # 已收录的老题：正确答案是家长确认过的，记 confirmed_answer、答案状态 confident。
        c.execute("UPDATE questions SET confirmed_answer=correct_answer, answer_status='confident'"
                  " WHERE collection_status='collected' AND TRIM(correct_answer)<>''"
                  " AND TRIM(confirmed_answer)=''")
        # 旧版待确认残留改已入库（2026-12-05 21:36/21:38 Tristan 定：已确认概念
        # 彻底去掉）：有题干但 recognition_status 还是 draft/failed、或
        # collection_status 还不是 collected 的老行，一次性置为已入库、可复习——
        # recognition_status='confirmed'、collection_status='collected'、
        # interval_stage=0、下次复习日默认明天（已有值不动）、parent_reviewed=1。
        # 不删题。空题干的行不动（仍是草稿，走一键清理空题删）；已掌握的行不动。
        # 启动时幂等：已入库的行条件不命中。
        # 2026-12-05 22:53 Tristan 定（识别后点确认才入库）：只转 22:53 之前建
        # 的旧残留，此后新建的识别卡是等用户点“录入勾选的题”才入库的新流程，
        # 启动迁移不再替它们入库；题干是总结/统计段的坏卡不转（走清理入口删）。
        _legacy_cutoff = "2026-12-05 22:53:00"
        for _r in c.execute(
                "SELECT id, question_text FROM questions"
                " WHERE deleted_at IS NULL AND TRIM(COALESCE(question_text,''))<>''"
                " AND mastery_status<>'mastered' AND created_at<?"
                " AND (recognition_status IN ('draft','failed') OR collection_status<>'collected')",
                (_legacy_cutoff,)).fetchall():
            if llm_mod.is_summary_text(_r["question_text"] or ""):
                continue
            c.execute(
                "UPDATE questions SET recognition_status='confirmed',"
                " collection_status='collected', parent_reviewed=1, interval_stage=0,"
                " next_review_date=CASE WHEN NULLIF(TRIM(COALESCE(next_review_date,'')), '') IS NULL"
                " THEN date('now','localtime','+1 day') ELSE next_review_date END,"
                " needs_review=0,"
                " confirmed_answer=CASE WHEN TRIM(COALESCE(confirmed_answer,''))='' THEN correct_answer"
                " ELSE confirmed_answer END,"
                " answer_status=CASE WHEN TRIM(COALESCE(correct_answer,''))<>'' THEN 'confident'"
                " ELSE answer_status END,"
                " updated_at=datetime('now','localtime') WHERE id=?", (_r["id"],))
        # 之前版本里 deleted_at 默认值是 ''，统一改回 NULL（NULL=未删，幂等）
        c.execute("UPDATE questions SET deleted_at=NULL WHERE deleted_at=''")
        # reviews 表加列（场次/阶段/提示/独立答对/答案文本/复习时间）
        rcols = {r[1] for r in c.execute("PRAGMA table_info(reviews)")}
        for col, ddl in (
                ("session_id", "ALTER TABLE reviews ADD COLUMN session_id INTEGER REFERENCES review_sessions(id)"),
                ("stage_before", "ALTER TABLE reviews ADD COLUMN stage_before INTEGER"),
                ("stage_after", "ALTER TABLE reviews ADD COLUMN stage_after INTEGER"),
                ("hint_used", "ALTER TABLE reviews ADD COLUMN hint_used INTEGER NOT NULL DEFAULT 0"),
                ("independent_correct", "ALTER TABLE reviews ADD COLUMN independent_correct INTEGER NOT NULL DEFAULT 0"),
                ("answer_text", "ALTER TABLE reviews ADD COLUMN answer_text TEXT DEFAULT ''"),
                ("reviewed_at", "ALTER TABLE reviews ADD COLUMN reviewed_at TEXT DEFAULT ''")):
            if col not in rcols:
                c.execute(ddl)
        # 2026-12-06 Tristan 定：重做页“提示”按钮去掉，review_hints 表一并清理
        # （老库里已有的表在这里删掉；reviews.hint_used 列留着，老复习记录的
        # “用过提示”还在管理详情里可见）。
        c.execute("DROP TABLE IF EXISTS review_hints")
        # review_sessions 加本次题数列（2026-12-05：重做开始前可选本次做几道；NULL=全部）
        secols = {r[1] for r in c.execute("PRAGMA table_info(review_sessions)")}
        if "target_count" not in secols:
            c.execute("ALTER TABLE review_sessions ADD COLUMN target_count INTEGER")
        # student_knowledge_stats 加权题数列（主知识点权重 1、次按 0.5）
        scols = {r[1] for r in c.execute("PRAGMA table_info(student_knowledge_stats)")}
        if "weighted_question_count" not in scols:
            c.execute("ALTER TABLE student_knowledge_stats ADD COLUMN weighted_question_count REAL NOT NULL DEFAULT 0")
        # profiles 加 subjects 列：老库现有两娃迁移成按年级默认的四科
        pcols = {r[1] for r in c.execute("PRAGMA table_info(profiles)")}
        if "subjects" not in pcols:
            c.execute("ALTER TABLE profiles ADD COLUMN subjects TEXT NOT NULL DEFAULT '[]'")
        for r in c.execute("SELECT id, grade, subjects FROM profiles"):
            try:
                subs = json.loads(r["subjects"] or "[]")
            except json.JSONDecodeError:
                subs = []
            if not subs:
                c.execute("UPDATE profiles SET subjects=? WHERE id=?",
                          (json.dumps(default_subjects_for_grade(r["grade"]), ensure_ascii=False), r["id"]))
        n = c.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
        if n == 0:
            c.execute("INSERT INTO profiles (name, grade, subjects) VALUES ('初三孩子','初三',?)",
                      (json.dumps(default_subjects_for_grade("初三"), ensure_ascii=False),))
            c.execute("INSERT INTO profiles (name, grade, subjects) VALUES ('四年级孩子','小学四年级',?)",
                      (json.dumps(default_subjects_for_grade("小学四年级"), ensure_ascii=False),))
        # 孩子账号（2026-12-13 Tristan 定）：users 加 profile_id（绑定孩子，
        # NULL=家长看全部）+ must_change_password（首次登录强制改密），幂等加列。
        ucols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
        for col, ddl in (
                ("profile_id", "ALTER TABLE users ADD COLUMN profile_id INTEGER REFERENCES profiles(id)"),
                ("must_change_password", "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")):
            if col not in ucols:
                c.execute(ddl)
        # 预置两个孩子账号（不存在才建、不覆盖已改密码）；hash_password 在
        # init_db 首次执行时还没定义，模块加载后另行补跑一次（见登录鉴权段）。
        if "hash_password" in globals():
            _seed_child_accounts(c)
        _seed_prompt_configs(c)
        _seed_kp_library(c)
        _migrate_error_types_legacy(c)
        _seed_error_types(c)
        # 知识点库元信息：INSERT OR IGNORE 只在新库生效，老库用 upsert 跟进
        # 版本（阶段三 seed-3：手工种子 + cn-math-taxonomy 导入 634 点、906 条先修边）。
        for _k, _v in (
                ("source", "内置种子：手工整理，35 点基础 + 阶段二四年级/初三核心点；"
                           "导入：cn-math-taxonomy 子集 634 点（含先修闭包向上 2 层）、906 条先修边"),
                ("license", "内置种子为手工整理，无第三方许可；导入点来自 cn-math-taxonomy"
                            "（CC BY-NC 4.0），署名见 README 与设置页版本卡"),
                ("version", "seed-3"),
                ("target_points", "634"),
                ("phase", "3"),
                ("priority_grades", json.dumps(PRIORITY_GRADES, ensure_ascii=False)),
                ("phase3", "阶段三：已导 cn-math-taxonomy 子集（数学 124 + 语文 146 + 英语语法/词汇 66 + "
                           "科学 48，含先修闭包向上 2 层，共 634 点、906 条先修边；语文课文式点按 domain "
                           "聚合为 4 组；CC BY-NC 4.0，署名见 README 与设置页）"),
                ("phase4", "阶段四：知识图谱能力（前置查询已接真数据；薄弱分析/回溯诊断待做）")):
            c.execute("INSERT INTO kp_library_meta (key, value) VALUES (?, ?)"
                      " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (_k, _v))
        # 新列上的索引：必须在 ALTER 加列之后建；放 SCHEMA 里会在旧库升级时先跑、
        # 列还没加上就报 no such column，服务起不来。
        c.executescript("""
CREATE INDEX IF NOT EXISTS idx_questions_profile_status ON questions(profile_id, review_status);
CREATE INDEX IF NOT EXISTS idx_questions_review_due ON questions(profile_id, review_status, next_review_date);
CREATE INDEX IF NOT EXISTS idx_reviews_question_time ON reviews(question_id, reviewed_at);
""")


@app.on_event("startup")
async def _startup_ai_worker():
    recover_stale_ai_tasks()
    recover_stale_paper_jobs()
    asyncio.create_task(_ai_worker_loop())


# ---------- 两段式提示词：种子配置（没有记录就从代码默认建） ----------
def _seed_prompt_configs(c):
    # 2026-12-05 Tristan 定：提示词设置区只留建卡一套（paper）。
    # 旧库里已有的其他环节行在这里清掉（只清配置表，历史表 ai_prompt_history
    # 是审计记录，留着）；以后再加环节要先在 llm.PROMPT_STAGES 里注册。
    c.execute("DELETE FROM ai_prompt_configs WHERE prompt_key<>'paper'")
    for key, name in llm_mod.PROMPT_STAGES.items():
        task = llm_mod.TASK_PROMPTS[key]
        c.execute("INSERT OR IGNORE INTO ai_prompt_configs "
                  "(prompt_key, prompt_name, task_instruction, default_instruction, version) "
                  "VALUES (?,?,?,?,1)", (key, name, task, task))
    # 代码默认变了（比如识别提示词加了两轨要求）：没被家长改过的行跟进新默认
    # （task_instruction 同步改、版本+1、记一条历史）；家长改过的行只更新
    # default_instruction，task_instruction 不动，恢复默认时才回到新文本。
    for key, name in llm_mod.PROMPT_STAGES.items():
        task = llm_mod.TASK_PROMPTS[key]
        row = c.execute("SELECT task_instruction, default_instruction, version"
                        " FROM ai_prompt_configs WHERE prompt_key=?", (key,)).fetchone()
        if not row or (row["default_instruction"] or "") == task:
            continue
        edited = (row["task_instruction"] or "") != (row["default_instruction"] or "")
        new_version = (row["version"] or 1) + 1
        if edited:
            c.execute("UPDATE ai_prompt_configs SET default_instruction=? WHERE prompt_key=?",
                      (task, key))
        else:
            c.execute("UPDATE ai_prompt_configs SET task_instruction=?, default_instruction=?,"
                      " version=? WHERE prompt_key=?", (task, task, new_version, key))
            c.execute("""INSERT INTO ai_prompt_history
                         (prompt_key, version, task_instruction, changed_by, change_note)
                         VALUES (?,?,?,?,?)""",
                      (key, new_version, task, "system", "代码默认更新"))
    rows = c.execute("SELECT prompt_key, task_instruction, version FROM ai_prompt_configs").fetchall()
    llm_mod.load_prompt_cache({r["prompt_key"]: {"task_instruction": r["task_instruction"],
                                                 "version": r["version"]} for r in rows})


# ---------- 知识点标准库种子（九个学科常用知识点；够用就行，不求全） ----------
# 三级：学科→领域→具体知识点；唯一 ID + 别名 + 适用年级。
# 匹配不到的题标待归类，不自动新建；新增由维护者处理。
KP_SEED = [
    ("math-alg-distributive", "数学", "代数", "去括号与分配律", ["去括号", "分配律", "乘法分配律"], ["初三", "小学四年级"]),
    ("math-alg-equation", "数学", "代数", "解一元一次方程", ["解方程", "一元一次方程", "移项"], ["初三", "小学四年级"]),
    ("math-alg-quadratic", "数学", "代数", "一元二次方程", ["求根公式", "配方法", "因式分解解方程"], ["初三"]),
    ("math-geo-pythagoras", "数学", "几何", "勾股定理", ["勾股定理", "直角三角形边长"], ["初三"]),
    ("math-geo-triangle", "数学", "几何", "三角形性质", ["三角形内角和", "全等三角形", "相似三角形"], ["初三"]),
    ("math-num-fraction", "数学", "数与运算", "分数运算", ["分数加减", "通分", "约分"], ["初三", "小学四年级"]),
    ("math-num-decimal", "数学", "数与运算", "小数运算", ["小数乘除", "小数点"], ["小学四年级"]),
    ("math-num-ratio", "数学", "数与运算", "比与比例", ["比例", "比值", "正比例"], ["初三", "小学四年级"]),
    ("math-func-linear", "数学", "函数", "一次函数", ["一次函数图像", "斜率", "截距"], ["初三"]),
    ("chi-char-wrong", "语文", "字词", "易错字辨析", ["易错字", "形近字", "同音字"], ["初三", "小学四年级"]),
    ("chi-pinyin", "语文", "字词", "拼音与声调", ["拼音", "声调", "读音"], ["小学四年级"]),
    ("chi-poem", "语文", "古诗文", "古诗默写", ["古诗默写", "通假字", "诗句填空"], ["初三", "小学四年级"]),
    ("chi-grammar", "语文", "语言运用", "病句修改", ["病句", "成分残缺", "搭配不当", "语序"], ["初三"]),
    ("chi-reading", "语文", "阅读", "阅读理解", ["阅读理解", "归纳主旨", "找依据"], ["初三", "小学四年级"]),
    ("chi-writing", "语文", "写作", "作文审题立意", ["作文", "审题", "立意"], ["初三", "小学四年级"]),
    ("eng-grammar-present", "英语", "语法", "一般现在时", ["一般现在时", "三单", "动词加s"], ["初三", "小学四年级"]),
    ("eng-grammar-past", "英语", "语法", "一般过去时", ["一般过去时", "过去式", "不规则动词"], ["初三", "小学四年级"]),
    ("eng-grammar-progressive", "英语", "语法", "现在进行时", ["现在进行时", "be+doing"], ["初三", "小学四年级"]),
    ("eng-vocab-confusable", "英语", "词汇", "易混词", ["易混词", "there/their", "its/it's"], ["初三", "小学四年级"]),
    ("eng-comparative", "英语", "语法", "比较级", ["比较级", "最高级", "more/-er"], ["初三", "小学四年级"]),
    ("sci-speed", "科学", "运动", "速度计算", ["速度", "路程时间", "v=s/t"], ["初三", "小学四年级"]),
    ("sci-density", "科学", "物质", "密度计算", ["密度", "质量体积"], ["初三", "小学四年级"]),
    ("sci-unit", "科学", "测量", "单位换算", ["单位换算", "千米米", "千克克"], ["初三", "小学四年级"]),
    ("sci-experiment", "科学", "实验", "实验设计", ["对照实验", "假设", "实验结论"], ["初三", "小学四年级"]),
    ("phy-speed", "物理", "运动", "速度与路程", ["速度", "匀速直线运动"], ["初三"]),
    ("phy-pressure", "物理", "力学", "压强", ["压强", "压力受力面积", "p=F/S"], ["初三"]),
    ("phy-ohm", "物理", "电学", "欧姆定律", ["欧姆定律", "电流电压电阻", "I=U/R"], ["初三"]),
    ("che-equation", "化学", "化学方程式", "方程式配平", ["配平", "质量守恒", "原子守恒"], ["初三"]),
    ("che-valence", "化学", "化学用语", "化合价与化学式", ["化合价", "化学式", "交叉写式"], ["初三"]),
    ("bio-cell", "生物", "生命结构", "细胞", ["细胞", "细胞结构", "生命活动基本单位"], ["初三"]),
    ("bio-gene", "生物", "遗传", "基因与性状", ["基因", "显性隐性", "遗传"], ["初三"]),
    ("his-timeline", "历史", "史实", "朝代顺序与年代", ["朝代", "年代", "历史顺序"], ["初三"]),
    ("his-cause", "历史", "史实", "历史事件因果", ["原因", "影响", "直接原因根本原因"], ["初三"]),
    ("geo-location", "地理", "区域定位", "经纬度定位", ["经纬度", "东西经", "南北纬"], ["初三"]),
    ("geo-climate", "地理", "气候", "气候成因", ["气候", "纬度海陆地形", "气温降水"], ["初三"]),
]


# ---------- 知识点库阶段二种子（2026-12-04 Tristan 定：只建四年级和初三
# 实际用的点；其他年级架子留着、不填数据。每科先放少量核心知识点做示例，
# 量不够以后再补，不编造大批量凑数。7 元组比基础多种一个 parent_id（可空）。
# 计数：数学 7+7、语文 6+6、英语 6+6、科学 6、物理 7、化学 8，共 59 点；
# 加基础 35 点，库共 94 点。来源：人教版四年级上下册 / 九年级上下册目录核心点。
KP_SEED_PHASE2 = [
    # 四年级数学（现有 5 → 12）
    ("math-num-mult2", "数学", "数与运算", "三位数乘两位数", ["三位数乘两位数", "两位数乘法"], ["小学四年级"]),
    ("math-num-div2", "数学", "数与运算", "除数是两位数的除法", ["试商", "调商", "除数是两位数"], ["小学四年级"]),
    ("math-geo-angle", "数学", "几何", "角的度量", ["量角器", "角的分类", "平角周角"], ["小学四年级"]),
    ("math-geo-parallel", "数学", "几何", "平行四边形和梯形", ["平行", "垂直", "梯形", "平行四边形"], ["小学四年级"]),
    ("math-num-decimal-mul", "数学", "数与运算", "小数乘法", ["小数乘整数", "小数乘小数"], ["小学四年级"], "math-num-decimal"),
    ("math-num-decimal-div", "数学", "数与运算", "小数除法", ["除数是整数的小数除法", "除数是小数"], ["小学四年级"], "math-num-decimal"),
    ("math-num-op-law", "数学", "数与运算", "运算律与简便计算", ["加法交换律", "乘法分配律简算", "简便运算"], ["小学四年级"]),
    # 初三数学（现有 8 → 15）
    ("math-func-quadratic", "数学", "函数", "二次函数", ["抛物线", "二次函数图像", "顶点式"], ["初三"]),
    ("math-func-inverse", "数学", "函数", "反比例函数", ["反比例图像", "k的几何意义"], ["初三"]),
    ("math-geo-circle", "数学", "几何", "圆", ["圆周角", "切线", "垂径定理"], ["初三"]),
    ("math-geo-rotation", "数学", "几何", "旋转", ["中心对称", "旋转作图"], ["初三"]),
    ("math-num-discriminant", "数学", "代数", "一元二次方程根的判别式", ["判别式", "根的情况"], ["初三"], "math-alg-quadratic"),
    ("math-trig", "数学", "几何", "锐角三角函数", ["正弦", "余弦", "正切", "解直角三角形"], ["初三"]),
    ("math-stat-prob", "数学", "统计与概率", "概率初步", ["树状图", "列表法", "频率估计概率"], ["初三"]),
    # 四年级语文（现有 5 → 11）
    ("chi-word-syn", "语文", "字词", "近义词与反义词", ["近义词", "反义词", "词语辨析"], ["小学四年级"]),
    ("chi-rhetoric", "语文", "语言运用", "修辞手法", ["比喻", "拟人", "排比", "夸张"], ["小学四年级"]),
    ("chi-punct", "语文", "语言运用", "标点符号", ["逗号句号", "引号", "冒号"], ["小学四年级"]),
    ("chi-sentence", "语文", "语言运用", "仿写句子与扩句", ["仿写句子", "扩句", "缩句"], ["小学四年级"]),
    ("chi-write-scene", "语文", "写作", "写景作文", ["写景", "观察顺序", "游记"], ["小学四年级"], "chi-writing"),
    ("chi-read-summary", "语文", "阅读", "概括段意与主要内容", ["段意", "主要内容", "归纳"], ["小学四年级"]),
    # 初三语文（现有 5 → 11）
    ("chi-classical-wenyan", "语文", "古诗文", "文言实词与虚词", ["实词", "虚词", "文言翻译"], ["初三"]),
    ("chi-read-argument", "语文", "阅读", "议论文阅读", ["论点论据", "论证方法", "议论文结构"], ["初三"]),
    ("chi-read-expository", "语文", "阅读", "说明文阅读", ["说明方法", "说明顺序", "说明文语言"], ["初三"]),
    ("chi-read-narrative", "语文", "阅读", "记叙文阅读", ["记叙线索", "人物描写", "环境描写"], ["初三"]),
    ("chi-write-narrative", "语文", "写作", "记叙文写作", ["记叙文", "选材", "细节描写"], ["初三"], "chi-writing"),
    ("chi-classics", "语文", "阅读", "名著阅读", ["名著", "水浒传", "西游记", "人物情节"], ["初三"]),
    # 四年级英语（现有 5 → 11）
    ("eng-be", "英语", "语法", "be动词用法", ["am is are", "be动词"], ["小学四年级"]),
    ("eng-question", "英语", "句型", "一般疑问句与特殊疑问句", ["一般疑问句", "特殊疑问句", "Yes/No问句"], ["小学四年级"]),
    ("eng-prep", "英语", "语法", "介词 in/on/at", ["介词", "时间介词", "地点介词"], ["小学四年级"]),
    ("eng-ordinal", "英语", "词汇", "序数词与日期", ["序数词", "first second", "日期表达"], ["小学四年级"]),
    ("eng-plural", "英语", "词汇", "名词复数", ["名词复数", "复数规则", "不规则复数"], ["小学四年级"]),
    ("eng-possessive", "英语", "语法", "物主代词", ["my your his her", "物主代词"], ["小学四年级"]),
    # 初三英语（现有 5 → 11）
    ("eng-perfect", "英语", "语法", "现在完成时", ["现在完成时", "have done", "since for"], ["初三"]),
    ("eng-passive", "英语", "语法", "被动语态", ["被动语态", "be done"], ["初三"]),
    ("eng-attributive", "英语", "语法", "定语从句", ["定语从句", "who which that"], ["初三"]),
    ("eng-object-clause", "英语", "语法", "宾语从句", ["宾语从句", "宾语从句语序"], ["初三"]),
    ("eng-modal", "英语", "语法", "情态动词", ["情态动词", "can may must", "have to"], ["初三"]),
    ("eng-nonfinite", "英语", "语法", "非谓语动词", ["不定式", "动名词", "现在分词"], ["初三"]),
    # 四年级科学（现有 4 → 10）
    ("sci-sound", "科学", "声音", "声音的产生与传播", ["声音", "振动", "声速"], ["小学四年级"]),
    ("sci-circuit", "科学", "电", "简单电路", ["电路", "电池灯泡", "开关"], ["小学四年级"]),
    ("sci-force", "科学", "运动", "运动和力", ["力", "摩擦力", "运动快慢"], ["小学四年级"]),
    ("sci-plant", "科学", "生命", "植物的生长", ["植物生长", "种子发芽", "光合作用"], ["小学四年级"]),
    ("sci-weather", "科学", "地球与天气", "天气与观测", ["天气", "气温", "天气预报"], ["小学四年级"]),
    ("sci-rock", "科学", "地球与天气", "岩石与矿物", ["岩石", "矿物", "风化"], ["小学四年级"]),
    # 初三物理（现有 3 → 10）
    ("phy-force", "物理", "力学", "力与牛顿第一定律", ["惯性", "二力平衡", "牛顿第一定律"], ["初三"]),
    ("phy-buoyancy", "物理", "力学", "浮力", ["浮力", "阿基米德原理", "物体浮沉"], ["初三"]),
    ("phy-work", "物理", "力学", "功和功率", ["功", "功率", "机械效率"], ["初三"]),
    ("phy-energy", "物理", "能量", "机械能与内能", ["动能势能", "内能", "比热容"], ["初三"]),
    ("phy-power", "物理", "电学", "电功率", ["电功率", "电能", "焦耳定律"], ["初三"]),
    ("phy-magnet", "物理", "电学", "电与磁", ["磁场", "电磁铁", "电动机"], ["初三"]),
    ("phy-optics", "物理", "光学", "光现象", ["光的反射", "折射", "凸透镜成像"], ["初三"]),
    # 初三化学（现有 2 → 10）
    ("che-air", "化学", "物质构成", "空气与氧气", ["空气成分", "氧气性质", "氧气制取"], ["初三"]),
    ("che-water", "化学", "物质构成", "水的组成与净化", ["水的组成", "电解水", "水的净化"], ["初三"]),
    ("che-atom", "化学", "物质构成", "分子与原子", ["分子", "原子"], ["初三"]),
    ("che-element", "化学", "化学用语", "元素与元素周期表", ["元素", "元素符号", "元素周期表"], ["初三"]),
    ("che-reaction-type", "化学", "化学变化", "化学反应的类型", ["化合反应", "分解反应", "置换反应", "复分解反应"], ["初三"]),
    ("che-acid-base", "化学", "化学变化", "酸和碱", ["酸", "碱", "指示剂", "中和反应"], ["初三"]),
    ("che-metal", "化学", "物质构成", "金属与金属材料", ["金属活动性", "金属锈蚀", "合金"], ["初三"]),
    ("che-formula-write", "化学", "化学用语", "化学式书写", ["化学式", "书写化学式"], ["初三"], "che-valence"),
]


def _seed_kp_library(c):
    for entry in list(KP_SEED) + list(KP_SEED_PHASE2):
        kid, subj, dom, name, aliases, grades = entry[:6]
        parent = entry[6] if len(entry) > 6 else None
        c.execute("INSERT OR IGNORE INTO knowledge_points "
                  "(id, subject, domain, name, aliases, grades, parent_id) VALUES (?,?,?,?,?,?,?)",
                  (kid, subj, dom, name, json.dumps(aliases, ensure_ascii=False),
                   json.dumps(grades, ensure_ascii=False), parent))


init_db()


# ---------- 登录鉴权 ----------
# 密码：PBKDF2-HMAC-SHA256，20 万次迭代，每人独立盐；只存哈希。
# 会话：服务端 sessions 表 + HttpOnly Cookie（wq_session，7 天），登出即删行；
# 用服务端会话而不用签名 Cookie，理由：可随时吊销（停用账号、登出立即失效），
# 不用另管签名密钥轮换；已有 settings 密钥只管 LLM Key，不混用。
SESSION_COOKIE = "wq_session"
SESSION_DAYS = 7


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return f"pbkdf2_sha256$200000${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, h = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), h)
    except Exception:
        return False


# 预置孩子账号（2026-12-13 Tristan 定）：彤彤/tong 绑档案 1、灿灿/can 绑档案 2，
# 首次登录强制改密。幂等：用户名已存在就跳过，绝不覆盖孩子已改的密码；
# 只在已有家长账号时预置（全新库先让家长注册管理员，免得注册入口被孩子账号占掉，
# 家长注册后下次启动/部署重启即自动补建）；档案不存在的那一个跳过。
CHILD_ACCOUNT_SEED = (("彤彤", "tong", 1), ("灿灿", "can", 2))


def _seed_child_accounts(c):
    if not c.execute("SELECT 1 FROM users WHERE profile_id IS NULL").fetchone():
        return
    for username, password, pid in CHILD_ACCOUNT_SEED:
        if not c.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
            continue
        c.execute(
            "INSERT OR IGNORE INTO users (username, password_hash, role, profile_id,"
            " must_change_password) VALUES (?,?, 'user', ?, 1)",
            (username, hash_password(password), pid))


with conn() as _c:  # 部署重启即生效：老库已有家长账号时补建孩子账号（幂等）
    _seed_child_accounts(_c)


# 孩子端知识库/题库种子（2026-12-13 从彤彤/灿灿 Muse 空间迁移，内容一致）：
# seed_child_space.json 按 profile 分，INSERT OR IGNORE 幂等导入，
# 已有内容与练习记录（attempts/history 独立表）绝不覆盖。
def _seed_child_space(c):
    path = BASE / "seed_child_space.json"
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return
    for pid_s, pack in (data.get("profiles") or {}).items():
        try:
            pid = int(pid_s)
        except (TypeError, ValueError):
            continue
        if not c.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
            continue
        for i, e in enumerate(pack.get("library") or []):
            c.execute(
                "INSERT OR IGNORE INTO child_knowledge_library"
                " (profile_id, subject, section, section_label, title, payload,"
                "  sort_order, seed_key) VALUES (?,?,?,?,?,?,?,?)",
                (pid, e.get("subject", ""), e.get("section", ""),
                 e.get("section_label", ""), e.get("title", ""),
                 json.dumps(e.get("payload") or {}, ensure_ascii=False),
                 i, e.get("seed_key") or f"lib-{i}"))
        for i, q in enumerate(pack.get("quiz") or []):
            c.execute(
                "INSERT OR IGNORE INTO child_quiz_items"
                " (profile_id, subject, knowledge_point, question, options,"
                "  answer_index, explanation, error_analysis,"
                "  source_question_id, sort_order, seed_key)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (pid, q.get("subject", ""), q.get("knowledge_point", ""),
                 q.get("question", ""),
                 json.dumps(q.get("options") or [], ensure_ascii=False),
                 int(q.get("answer_index") or 0), q.get("explanation", ""),
                 q.get("error_analysis", ""),
                 str(q.get("source_question_id") or ""), i,
                 q.get("seed_key") or f"quiz-{i}"))


with conn() as _c:
    _seed_child_space(_c)


# 英语单词库种子：seed_english_words_g7/g8/g9.json（2024 人教新版，
# 公开词表核对整理，只含单词/短语、音标、词性、释义、单元），
# INSERT OR IGNORE 幂等导入，不覆盖已有行。
def _seed_english_words(c):
    order = 0
    for fname in ("seed_english_words_g7.json", "seed_english_words_g8.json",
                  "seed_english_words_g9.json"):
        path = BASE / fname
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for book in data.get("books") or []:
            grade, book_name = book.get("grade", ""), book.get("book", "")
            for unit in book.get("units") or []:
                for w in unit.get("words") or []:
                    word = (w.get("word") or "").strip()
                    if not word:
                        continue
                    order += 1
                    c.execute(
                        "INSERT OR IGNORE INTO english_words"
                        " (grade, book, unit, unit_title, word, phonetic, pos,"
                        "  meaning, sort_order, seed_key)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (grade, book_name, unit.get("unit", ""),
                         unit.get("title", ""), word,
                         w.get("phonetic", ""), w.get("pos", ""),
                         w.get("meaning", ""), order,
                         f"{grade}|{book_name}|{unit.get('unit','')}|"
                         f"{word.lower()}"))


with conn() as _c:
    _seed_english_words(_c)


def _utcnow():
    return datetime.now(timezone.utc)


def create_session(c, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    exp = (_utcnow() + timedelta(days=SESSION_DAYS)).isoformat()
    c.execute("INSERT INTO sessions (token, user_id, expires_at) VALUES (?,?,?)",
              (token, user_id, exp))
    return token


def _session_user(token: str | None):
    """校验 Cookie 会话：过期或账号停用即无效。返回用户 dict 或 None。"""
    if not token:
        return None
    with conn() as c:
        row = c.execute(
            """SELECT u.id, u.username, u.role, u.active, u.created_at,
                      u.profile_id, u.must_change_password FROM sessions s
               JOIN users u ON u.id=s.user_id
               WHERE s.token=? AND s.expires_at>? AND u.active=1""",
            (token, _utcnow().isoformat())).fetchone()
        return dict(row) if row else None


def user_public(u) -> dict:
    pid = u.get("profile_id")
    return {"id": u["id"], "username": u["username"], "role": u["role"],
            "active": bool(u["active"]), "created_at": u.get("created_at", ""),
            "profile_id": pid, "is_child": pid is not None,
            "must_change_password": bool(u.get("must_change_password"))}


def current_user(request: Request):
    u = getattr(request.state, "user", None)
    if not u:
        raise HTTPException(401, "请先登录")
    return u


# 不用登录就能走的路径：健康检查、登录/注册、登录页、注册状态查询。
PUBLIC_PATHS = {"/api/health", "/api/auth/login", "/api/auth/register",
                "/api/auth/status", "/login"}

# 孩子账号（profile_id 非空）只能走的白名单：看自己的错题/重做/统计 +
# 错因分类、知识点只读。录入识别、编辑、删除、设置、用户管理、批卷入口
# 一律不在名单里（默认拒绝，新接口不会漏给孩子）。家长账号不受此限。
_CHILD_GET_EXACT = {
    "/", "/change-password", "/api/auth/me", "/api/profiles", "/api/subjects", "/api/stats",
    "/api/today", "/api/weekly", "/api/weak-points", "/api/questions",
    "/api/review/session", "/api/review/next", "/api/review/overview",
    "/api/review/history", "/api/error-types", "/api/knowledge-points",
    "/api/knowledge-points/trends", "/api/knowledge-points/unclassified",
    "/api/knowledge-points/library", "/api/knowledge-points/library/meta",
    "/api/admin/manage/overview", "/api/admin/manage/questions",
    "/api/admin/manage/stats", "/api/admin/manage/knowledge-points",
    "/api/child/home", "/api/child/english-words",
    "/api/child/english-words/lookup",
}
_CHILD_GET_PATTERNS = (
    re.compile(r"^/static/.+"),
    re.compile(r"^/api/questions/\d+$"),
    re.compile(r"^/api/questions/\d+/(qa|knowledge-points|duplicate-check)$"),
    re.compile(r"^/api/knowledge-points/[^/]+(/prerequisites)?$"),
    re.compile(r"^/api/admin/manage/questions/\d+$"),
)
_CHILD_POST_EXACT = {
    "/api/auth/logout", "/api/auth/change-password", "/api/reviews",
    "/api/review/start", "/api/review/finish", "/api/review/answer",
    "/api/child/quiz/answer", "/api/child/quiz/attempt",
}
_CHILD_POST_PATTERNS = (re.compile(r"^/api/questions/\d+/ask$"),)
# 首次登录未改密时只能走的路径
_MUST_CHANGE_ALLOWED = {"/change-password", "/api/auth/change-password",
                        "/api/auth/me", "/api/auth/logout"}


def _child_path_allowed(method: str, path: str, pid: int) -> bool:
    if method == "GET":
        if path in _CHILD_GET_EXACT:
            return True
        if path.startswith("/uploads/"):  # 图片按档案目录存，只放自己的
            return path.startswith(f"/uploads/{pid}/")
        return any(p.match(path) for p in _CHILD_GET_PATTERNS)
    if method == "POST":
        return path in _CHILD_POST_EXACT or any(
            p.match(path) for p in _CHILD_POST_PATTERNS)
    return False


async def _child_scope_ok(request: Request, pid: int) -> bool:
    """孩子账号的档案范围校验：查询串/JSON 体里的 profile/profile_id 必须
    是自己（profile=all 也不行）；路径里的题号必须属于自己；体里的
    question_id 同理。没带档案参数的接口由处理器按自己过滤/注入。"""
    for key in ("profile", "profile_id"):
        v = request.query_params.get(key)
        if v is not None and v != str(pid):
            return False
    m = re.search(r"/questions/(\d+)", request.url.path)
    qids = [int(m.group(1))] if m else []
    if request.method == "POST" and "application/json" in (
            request.headers.get("content-type") or ""):
        try:
            body = json.loads(await request.body() or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = {}
        if isinstance(body, dict):
            for key in ("profile", "profile_id"):
                if body.get(key) is not None and body[key] != pid:
                    return False
            if isinstance(body.get("question_id"), int):
                qids.append(body["question_id"])
            if isinstance(body.get("session_id"), int):
                with conn() as c:
                    row = c.execute(
                        "SELECT profile_id FROM review_sessions WHERE id=?",
                        (body["session_id"],)).fetchone()
                if row and row[0] != pid:
                    return False
    if qids:
        with conn() as c:
            for qid in qids:
                row = c.execute("SELECT profile_id FROM questions WHERE id=?",
                                (qid,)).fetchone()
                if row and row[0] != pid:
                    return False
    return True


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS:
        return await call_next(request)
    user = _session_user(request.cookies.get(SESSION_COOKIE))
    if user is None:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "请先登录"}, status_code=401)
        return RedirectResponse("/login", status_code=302)
    request.state.user = user
    # 首次登录强制改密：改完之前只能进改密页/改密接口（家长孩子都一样）
    if user.get("must_change_password") and path not in _MUST_CHANGE_ALLOWED:
        if path.startswith("/api/"):
            return JSONResponse(
                {"detail": "首次登录请先修改密码", "must_change_password": True},
                status_code=403)
        return RedirectResponse("/change-password", status_code=302)
    # 孩子账号：白名单 + 只能碰自己档案的数据
    pid = user.get("profile_id")
    if pid is not None:
        if not _child_path_allowed(request.method, path, pid) or \
                not await _child_scope_ok(request, pid):
            return JSONResponse({"detail": "只能查看自己的内容"}, status_code=403)
        # 没带 profile 的聚合接口注入自己，免得汇总到全部孩子
        if path in ("/api/subjects", "/api/admin/manage/knowledge-points") \
                and "profile" not in request.query_params:
            qs = request.scope.get("query_string", b"").decode()
            request.scope["query_string"] = (
                (qs + "&" if qs else "") + f"profile={pid}").encode()
    return await call_next(request)


def row2dict(r):
    d = dict(r)
    for k in ("knowledge_points", "solution_steps", "options", "figure_images",
              "topic_knowledge_points"):
        d[k] = _json_str_list(d.get(k))
    # is_wrong：库里存 1/0/NULL，接口回 True/False/None（None=待判断），
    # 前端按三态显示/决定默认勾选
    if "is_wrong" in d:
        d["is_wrong"] = None if d["is_wrong"] is None else bool(d["is_wrong"])
    # 文本录入卡：ai_raw_json 里 source='text-entry' 的解析结果随行带回，
    # 前端据此显示题号/配图说明/待补充标记；其他行的 ai_raw_json 不解析。
    try:
        _raw = json.loads(d.get("ai_raw_json") or "")
    except (json.JSONDecodeError, TypeError):
        _raw = None
    if isinstance(_raw, dict) and _raw.get("source") == "text-entry":
        d["entry_source"] = "text-entry"
        d["text_entry_no"] = _raw.get("question_no") or ""
        d["figure_text"] = (d.get("figure_text") or "") or _raw.get("figure_text") or ""
        _miss = []
        if not (d.get("question_text") or "").strip():
            _miss.append("question_text")
        if not (d.get("student_answer") or "").strip():
            _miss.append("student_answer")
        if not (d.get("correct_answer") or "").strip():
            _miss.append("correct_answer")
        if not (d.get("knowledge_points") or []):
            _miss.append("knowledge_points")
        d["missing_fields"] = _miss
    return d


def get_profile(c, pid):
    p = c.execute("SELECT * FROM profiles WHERE id=? AND active=1", (pid,)).fetchone()
    if not p:
        raise HTTPException(404, "档案不存在")
    return p


def get_profile_any(c, pid):
    """管理员管孩子用：停用的档案也能取到（改/启用/删除），孩子端仍只认启用的。"""
    p = c.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
    if not p:
        raise HTTPException(404, "档案不存在")
    return p


def get_question(c, qid, pid=None):
    q = c.execute("SELECT * FROM questions WHERE id=? AND deleted_at IS NULL", (qid,)).fetchone()
    if not q:
        raise HTTPException(404, "错题不存在")
    if pid is not None and q["profile_id"] != pid:
        raise HTTPException(403, "不属于该档案")
    return q


def get_question_any(c, qid, pid=None):
    """管理用：按 id 取一道题（含已删的也取得到），孩子端仍只认未删的。"""
    q = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        raise HTTPException(404, "错题不存在")
    if pid is not None and q["profile_id"] != pid:
        raise HTTPException(403, "不属于该档案")
    return q


def next_review_from(review_day, stage):
    """从上次实际复习日算，不从理论计划日累加。stage 为做对后新阶段。"""
    if stage >= len(INTERVALS):
        return None  # 已掌握
    return (review_day + timedelta(days=INTERVALS[stage])).isoformat()


@app.get("/", response_class=HTMLResponse)
def index():
    return (BASE / "static" / "index.html").read_text(encoding="utf-8")


# ---------- 登录页（绿风格，与前台一致；未登录打开直接跳这里） ----------
LOGIN_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>错题轻记 · 登录</title>
<style>
*{box-sizing:border-box}
body{margin:0;font:14px/1.6 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#344054;background:#F7F5EE;display:flex;min-height:100vh;align-items:center;justify-content:center}
.card{background:#fff;border:1px solid #E7E5D9;border-radius:12px;padding:28px 24px;width:340px;box-shadow:0 1px 2px rgba(20,83,45,.06)}
h1{margin:0 0 4px;font-size:20px;color:#14532d}
p{color:#667085;font-size:13px;margin:0 0 16px}
label{font-size:12px;color:#667085}
input{width:100%;padding:9px 10px;border:1px solid #D0D5DD;border-radius:8px;margin:4px 0 10px;font:inherit}
button{width:100%;background:#15803d;color:#fff;border:0;border-radius:8px;padding:10px;cursor:pointer;font-size:15px;min-height:44px}
button:hover{background:#166534}
button.ghost{background:#F3F4F6;color:#344054;margin-top:8px}
button:disabled{opacity:.45;cursor:default}
.err{color:#B42318;min-height:20px;font-size:13px}
.note{color:#98A2B3;font-size:12px;margin-top:12px}
</style></head><body>
<div class="card">
  <h1>📗 错题轻记</h1>
  <p>家长登录后才能用：孩子前台、错题库、系统设置都在登录后打开。</p>
  <div class="err" id="err"></div>
  <label>用户名</label><input id="u" autocomplete="username">
  <label>密码</label><input id="p" type="password" autocomplete="current-password" onkeydown="if(event.key==='Enter')login()">
  <button id="btn-login" onclick="login()">登录</button>
  <div id="reg" style="display:none">
    <p class="note">还没有账号？第一个注册的用户自动成为管理员。</p>
    <button class="ghost" id="btn-reg" onclick="register()">注册管理员账号</button>
  </div>
  <p class="note">第一个管理员注册后，注册入口关闭；新账号由管理员在系统设置 → 用户管理里创建。</p>
</div>
<script>
const $=id=>document.getElementById(id);
async function status(){ const r=await fetch('/api/auth/status'); const s=await r.json();
  $('reg').style.display=s.registered?'none':'block'; }
async function login(){ const b=$('btn-login'); b.disabled=true; $('err').textContent='';
  try{ const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({username:$('u').value.trim(),password:$('p').value})});
    const t=await r.json(); if(!r.ok) throw new Error(t.detail||'登录失败');
    location.href=t.must_change_password?'/change-password':'/'; }catch(e){ $('err').textContent=e.message; }finally{ b.disabled=false; } }
async function register(){ const b=$('btn-reg'); b.disabled=true; $('err').textContent='';
  try{ const r=await fetch('/api/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({username:$('u').value.trim(),password:$('p').value})});
    const t=await r.json(); if(!r.ok) throw new Error(t.detail||'注册失败');
    location.href='/'; }catch(e){ $('err').textContent=e.message; }finally{ b.disabled=false; } }
status();
</script></body></html>"""


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return LOGIN_HTML


# ---------- 认证接口 ----------
class AuthBody(BaseModel):
    username: str
    password: str


def _check_credential(username: str, password: str):
    username = (username or "").strip()
    if not (2 <= len(username) <= 20) or any(ch.isspace() for ch in username):
        raise HTTPException(400, "用户名 2-20 个字符，不能含空格")
    if len(password or "") < 6:
        raise HTTPException(400, "密码至少 6 位")
    return username


@app.get("/api/auth/status")
def auth_status():
    with conn() as c:
        n = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return {"registered": n > 0}


@app.post("/api/auth/register")
def register(body: AuthBody):
    username = _check_credential(body.username, body.password)
    with conn() as c:
        n = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if n > 0:
            raise HTTPException(403, "注册已关闭，请找管理员在系统设置里创建账号")
        cur = c.execute("INSERT INTO users (username, password_hash, role) VALUES (?,?,?)",
                        (username, hash_password(body.password), "admin"))
        uid = cur.lastrowid
        token = create_session(c, uid)
        user = dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    resp = JSONResponse(user_public(user))
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax",
                    max_age=SESSION_DAYS * 86400, path="/")
    return resp


@app.post("/api/auth/login")
def login(body: AuthBody):
    username = (body.username or "").strip()
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row or not verify_password(body.password, row["password_hash"]):
            raise HTTPException(401, "用户名或密码不对")
        if not row["active"]:
            raise HTTPException(403, "账号已停用，请找管理员")
        token = create_session(c, row["id"])
        user = dict(row)
    resp = JSONResponse(user_public(user))
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax",
                    max_age=SESSION_DAYS * 86400, path="/")
    return resp


@app.post("/api/auth/logout")
def logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with conn() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (token,))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def me(request: Request):
    return user_public(current_user(request))

CHANGE_PASSWORD_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>错题轻记 · 修改密码</title>
<style>
*{box-sizing:border-box}
body{margin:0;font:14px/1.6 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#344054;background:#F7F5EE;display:flex;min-height:100vh;align-items:center;justify-content:center}
.card{background:#fff;border:1px solid #E7E5D9;border-radius:12px;padding:28px 24px;width:340px;box-shadow:0 1px 2px rgba(20,83,45,.06)}
h1{margin:0 0 4px;font-size:20px;color:#14532d}
p{color:#667085;font-size:13px;margin:0 0 16px}
label{font-size:12px;color:#667085}
input{width:100%;padding:9px 10px;border:1px solid #D0D5DD;border-radius:8px;margin:4px 0 10px;font:inherit}
button{width:100%;background:#15803d;color:#fff;border:0;border-radius:8px;padding:10px;cursor:pointer;font-size:15px;min-height:44px}
button:hover{background:#166534}
button:disabled{opacity:.45;cursor:default}
.err{color:#B42318;min-height:20px;font-size:13px}
</style></head><body>
<div class="card">
  <h1>📗 错题轻记</h1>
  <p>首次登录，请先把初始密码改成你自己的密码。</p>
  <div class="err" id="err"></div>
  <label>旧密码（初始密码）</label><input id="old" type="password" autocomplete="current-password">
  <label>新密码（至少 6 位）</label><input id="new" type="password" autocomplete="new-password">
  <label>再输一次新密码</label><input id="new2" type="password" autocomplete="new-password" onkeydown="if(event.key==='Enter')change()">
  <button id="btn-change" onclick="change()">改密码并进入</button>
</div>
<script>
const $=id=>document.getElementById(id);
async function change(){ const b=$('btn-change'); b.disabled=true; $('err').textContent='';
  if($('new').value!==$('new2').value){ $('err').textContent='两次新密码不一致'; b.disabled=false; return; }
  try{ const r=await fetch('/api/auth/change-password',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({old_password:$('old').value,new_password:$('new').value})});
    const t=await r.json(); if(!r.ok) throw new Error(t.detail||'改密码失败');
    location.href='/'; }catch(e){ $('err').textContent=e.message; }finally{ b.disabled=false; } }
</script></body></html>"""


@app.get("/change-password", response_class=HTMLResponse)
def change_password_page():
    return CHANGE_PASSWORD_HTML


class ChangePasswordBody(BaseModel):
    old_password: str
    new_password: str


@app.post("/api/auth/change-password")
def change_password(body: ChangePasswordBody, request: Request):
    """改自己的密码：校验旧密码、新密码至少 6 位；改完清首次改密标志。"""
    user = current_user(request)
    if len(body.new_password or "") < 6:
        raise HTTPException(400, "新密码至少 6 位")
    with conn() as c:
        row = c.execute("SELECT password_hash FROM users WHERE id=?",
                        (user["id"],)).fetchone()
        if not row or not verify_password(body.old_password, row["password_hash"]):
            raise HTTPException(400, "旧密码不对")
        c.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                  (hash_password(body.new_password), user["id"]))
        fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                               (user["id"],)).fetchone())
    return user_public(fresh)



# ---------- 管用户（家长账号都能管；孩子账号被中间件挡在白名单外） ----------
# profile_id 绑定孩子档案=孩子账号（只看自己）；不绑=家长账号（看全部）。
# 建孩子账号默认 must_change_password=1（首次登录强制改密），可显式关。
class AdminUserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"
    profile_id: int | None = None
    must_change_password: bool | None = None


@app.get("/api/admin/users")
def list_users(_user=Depends(current_user)):
    with conn() as c:
        return [user_public(dict(r)) for r in
                c.execute("SELECT * FROM users ORDER BY id")]


@app.post("/api/admin/users")
def create_user(body: AdminUserCreate, _user=Depends(current_user)):
    username = _check_credential(body.username, body.password)
    if body.role not in ("admin", "user"):
        raise HTTPException(400, "role 只能是 admin/user")
    with conn() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise HTTPException(400, "用户名已存在")
        if body.profile_id is not None:
            get_profile_any(c, body.profile_id)  # 绑的孩子档案必须存在
        must_change = body.must_change_password
        if must_change is None:
            must_change = body.profile_id is not None
        cur = c.execute(
            "INSERT INTO users (username, password_hash, role, profile_id,"
            " must_change_password) VALUES (?,?,?,?,?)",
            (username, hash_password(body.password), body.role, body.profile_id,
             1 if must_change else 0))
        user = dict(c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone())
    return user_public(user)


class AdminUserUpdate(BaseModel):
    password: str | None = None
    role: str | None = None
    active: bool | None = None
    profile_id: int | None = None  # 给了才改绑定；显式 null=解绑成家长账号
    must_change_password: bool | None = None


@app.put("/api/admin/users/{uid}")
def update_user(uid: int, body: AdminUserUpdate, _user=Depends(current_user)):
    if body.role is not None and body.role not in ("admin", "user"):
        raise HTTPException(400, "role 只能是 admin/user")
    if body.password is not None and len(body.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            raise HTTPException(404, "用户不存在")
        sets, args = [], []
        if body.password is not None:
            sets.append("password_hash=?"); args.append(hash_password(body.password))
        if body.role is not None:
            sets.append("role=?"); args.append(body.role)
        if "profile_id" in body.model_fields_set:
            if body.profile_id is not None:
                get_profile_any(c, body.profile_id)
            sets.append("profile_id=?"); args.append(body.profile_id)
        if body.must_change_password is not None:
            sets.append("must_change_password=?")
            args.append(1 if body.must_change_password else 0)
        if body.active is not None:
            sets.append("active=?"); args.append(1 if body.active else 0)
            if not body.active:
                c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        if sets:
            c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*args, uid))
        return user_public(dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()))


@app.get("/api/subjects")
def list_subjects(profile: int | None = None):
    """按该孩子自己的学科列表返回；不传 profile 返回学科池（供设置页勾选）。
    以后加新科只往 SUBJECT_POOL 里加。"""
    if profile is None:
        return {"subjects": list(SUBJECT_POOL)}
    with conn() as c:
        prof = get_profile(c, profile)
        return {"profile": profile, "grade": prof["grade"],
                "subjects": profile_subjects(prof)}


# ---------- 孩子端空间同款界面（2026-12-13 Tristan 定） ----------
# 六菜单：总览、已录入错题、复习、错因与知识点、题库、知识库，与 Muse
# 错题空间一模一样。错题/统计/复习用库里孩子自己的数据；知识库/题库从
# 空间迁移存 child_knowledge_library / child_quiz_items。孩子账号只能看
# 自己（中间件白名单 + 这里再按绑定 profile 强制），家长可带 profile 查看。
def _child_pid(request: Request, profile: int | None) -> int:
    user = current_user(request)
    pid = user.get("profile_id")
    if pid is not None:
        if profile is not None and profile != pid:
            raise HTTPException(403, "只能查看自己的内容")
        return pid
    if profile is None:
        raise HTTPException(400, "缺少 profile")
    return profile


@app.get("/api/child/home")
def child_home(request: Request, profile: int | None = None):
    pid = _child_pid(request, profile)
    today = date.today().isoformat()
    with conn() as c:
        prof = get_profile(c, pid)
        rows = [row2dict(r) for r in c.execute(
            "SELECT * FROM questions WHERE profile_id=? AND deleted_at IS NULL"
            " ORDER BY created_at DESC, id DESC", (pid,))]
        stored = [q for q in rows if q.get("collection_status") == "collected"]
        wrong = [q for q in stored if q.get("is_wrong") is True]
        # 知识点：卡上 knowledge_points + topic_knowledge_points 合并去重
        def _kps(q):
            out = []
            for k in (q.get("knowledge_points") or []) + \
                    (q.get("topic_knowledge_points") or []):
                if k and k not in out:
                    out.append(k)
            return out

        def _img(q):
            figs = q.get("figure_images") or []
            rel = (figs[0] if figs else "") or q.get("source_image") or \
                q.get("original_image") or ""
            return f"/uploads/{rel}" if rel else ""

        wrong_cards = [{
            "question_id": q["id"], "subject": q.get("subject", ""),
            "question_text": q.get("question_text", ""),
            "options": q.get("options") or [],
            "student_answer": q.get("student_answer", ""),
            "correct_answer": q.get("correct_answer", ""),
            "error_reason": q.get("error_reason", ""),
            "error_type": q.get("error_type", ""),
            "explanation": q.get("explanation", ""),
            "knowledge_points": _kps(q),
            "collected_at": q.get("collected_at") or q.get("created_at", ""),
            "stage": q.get("interval_stage") or 0,
            "next_review_date": q.get("next_review_date") or "",
            "image_url": _img(q),
        } for q in wrong]
        subjects = []
        for s in profile_subjects(prof):
            srows = [q for q in rows if q.get("subject") == s]
            swrong = [q for q in wrong if q.get("subject") == s]
            if not srows and not swrong:
                continue
            et, kp = {}, {}
            for q in swrong:
                if q.get("error_type"):
                    et[q["error_type"]] = et.get(q["error_type"], 0) + 1
                for k in _kps(q):
                    kp[k] = kp.get(k, 0) + 1
            subjects.append({
                "subject": s, "total": len(srows), "wrong": len(swrong),
                "stored": len([q for q in stored if q.get("subject") == s]),
                "error_types": [{"type": k, "count": v} for k, v in
                                sorted(et.items(), key=lambda x: -x[1])],
                "knowledge_points": [{"name": k, "count": v} for k, v in
                                     sorted(kp.items(), key=lambda x: -x[1])],
            })
        due = [q for q in wrong
               if q.get("mastery_status") == "learning"
               and (q.get("next_review_date") or "9999") <= today]
        stages = [{"stage": i, "count": len(
            [q for q in wrong if (q.get("interval_stage") or 0) == i])}
            for i in range(7)]
        library = []
        for r in c.execute(
                "SELECT * FROM child_knowledge_library WHERE profile_id=?"
                " ORDER BY sort_order, id", (pid,)):
            d = dict(r)
            try:
                d["payload"] = json.loads(d["payload"] or "{}")
            except json.JSONDecodeError:
                d["payload"] = {}
            library.append(d)
        hist = {r["item_id"]: dict(r) for r in c.execute(
            "SELECT * FROM child_quiz_history WHERE profile_id=?", (pid,))}
        quiz = []
        for r in c.execute(
                "SELECT * FROM child_quiz_items WHERE profile_id=?"
                " ORDER BY sort_order, id", (pid,)):
            d = dict(r)
            d["options"] = _json_str_list(d.get("options"))
            d.pop("answer_index", None)  # 答案不下发，判分走服务端
            h = hist.get(d["id"]) or {}
            d["last_correct"] = (None if h.get("last_correct") is None
                                 else bool(h["last_correct"]))
            d["attempts"] = h.get("attempts") or 0
            d["correct_count"] = h.get("correct_count") or 0
            quiz.append(d)
        attempts = [dict(r) for r in c.execute(
            "SELECT * FROM child_quiz_attempts WHERE profile_id=?"
            " ORDER BY id DESC LIMIT 20", (pid,))]
        return {
            "profile": profile_out(prof),
            "overview": {
                "total_cards": len(rows), "stored_cards": len(stored),
                "wrong": len(wrong),
                "correct": len([q for q in stored if q.get("is_wrong") is False]),
                "undecided": len([q for q in stored if q.get("is_wrong") is None]),
                "mastered": len([q for q in stored
                                 if q.get("mastery_status") == "mastered"]),
                "due_count": len(due),
            },
            "subjects": subjects,
            "wrong_cards": wrong_cards,
            "review": {
                "due_count": len(due),
                "mastered": len([q for q in stored
                                 if q.get("mastery_status") == "mastered"]),
                "stages": stages,
                "due_items": [wc for wc in wrong_cards
                              if wc["question_id"] in {q["id"] for q in due}],
            },
            "knowledge_library": library,
            "quiz": quiz,
            "quiz_attempts": attempts,
        }


# 英语单词库：2024 人教新版七/八/九年级全册，按年级→册→单元；
# 初中孩子（彤彤）看全表，小学孩子（灿灿）暂空待积累，不塞九年级词。
# 错过标记：与该孩子英语错题卡的答案词匹配（原形/变形都算）。
_WORD_IRREGULAR = {
    "seen": "see", "saw": "see", "grown": "grow", "grew": "grow",
    "was": "be", "were": "be", "been": "be", "went": "go", "gone": "go",
    "took": "take", "taken": "take", "made": "make", "did": "do",
    "done": "do", "had": "have", "children": "child", "men": "man",
    "women": "woman", "better": "good", "best": "good",
}


def _word_variants(token: str) -> set:
    t = token.lower().strip(" .,;:!?()[]'\"")
    out = {t}
    if t in _WORD_IRREGULAR:
        out.add(_WORD_IRREGULAR[t])
    for suf in ("ies", "es", "s", "ed", "d", "ing"):
        if t.endswith(suf) and len(t) - len(suf) >= 2:
            base = t[:-len(suf)]
            out.add(base)
            if suf == "ies":
                out.add(base + "y")
            if suf in ("ed", "ing"):
                out.add(base + "e")
    if t.endswith("lled"):
        out.add(t[:-3])  # cancelled -> cancel
    return {x for x in out if x}


def _wrong_word_set(c, pid: int) -> set:
    """该孩子英语错题卡里出现过的答案词（含短语整串与单词变形）。"""
    out = set()
    for r in c.execute(
            "SELECT student_answer, correct_answer FROM questions"
            " WHERE profile_id=? AND subject='英语' AND is_wrong=1"
            " AND deleted_at IS NULL", (pid,)):
        for field in (r["student_answer"], r["correct_answer"]):
            text = (field or "").strip().lower()
            if not text or not re.search(r"[a-z]", text):
                continue
            out.add(re.sub(r"\s+", " ", text))
            for tok in re.findall(r"[a-z][a-z'-]*", text):
                out |= _word_variants(tok)
    return out


@app.get("/api/child/english-words")
def child_english_words(request: Request, profile: int | None = None,
                        grade: str = "", book: str = "", unit: str = "",
                        q: str = ""):
    pid = _child_pid(request, profile)
    with conn() as c:
        prof = get_profile(c, pid)
        is_junior = any(k in (prof["grade"] or "")
                        for k in ("初", "七年级", "八年级", "九年级"))
        if not is_junior:
            return {"profile": pid, "books": [], "words": [], "total": 0,
                    "wrong_count": 0,
                    "note": "暂无英语单词积累，批到英语错题后自动补充"}
        books = []
        for r in c.execute(
                "SELECT grade, book, unit, unit_title, COUNT(*) n"
                " FROM english_words GROUP BY grade, book, unit, unit_title"
                " ORDER BY MIN(sort_order)"):
            books.append(dict(r))
        where, args = [], []
        if grade:
            where.append("grade=?"); args.append(grade)
        if book:
            where.append("book=?"); args.append(book)
        if unit:
            where.append("unit=?"); args.append(unit)
        if q.strip():
            where.append("(word LIKE ? OR meaning LIKE ?)")
            args += [f"%{q.strip()}%", f"%{q.strip()}%"]
        sql = "SELECT * FROM english_words"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY sort_order LIMIT 3000"
        wrong = _wrong_word_set(c, pid)
        words = []
        for r in c.execute(sql, args):
            d = dict(r)
            d.pop("seed_key", None)
            wl = d["word"].lower()
            d["wrong_before"] = bool(
                wl in wrong or _word_variants(wl) & wrong
                or any(tok in wrong for tok in wl.split()))
            words.append(d)
        return {"profile": pid, "books": books, "words": words,
                "total": len(words),
                "wrong_count": sum(1 for w in words if w["wrong_before"])}


# 点词查义兜底常用词表（单词库查不到时用；只放高频功能词/常用词）
_WORD_FALLBACK = {
    "the": "这；那", "a": "一个", "an": "一个", "is": "是", "are": "是",
    "was": "是（过去）", "were": "是（过去）", "be": "是", "been": "是（过去分词）",
    "have": "有", "has": "有", "had": "有（过去）", "do": "做；助动词",
    "does": "做；助动词", "did": "做（过去）", "can": "能；可以",
    "could": "能（过去）；可以", "will": "将要", "would": "将会；愿意",
    "should": "应该", "must": "必须", "may": "可以；可能", "might": "可能",
    "i": "我", "you": "你；你们", "he": "他", "she": "她", "it": "它",
    "we": "我们", "they": "他们", "my": "我的", "your": "你的", "his": "他的",
    "her": "她的", "its": "它的", "our": "我们的", "their": "他们的",
    "me": "我（宾格）", "him": "他（宾格）", "them": "他们（宾格）",
    "this": "这个", "that": "那个；那", "these": "这些", "those": "那些",
    "what": "什么", "when": "什么时候；当…时", "where": "哪里",
    "which": "哪一个", "who": "谁", "why": "为什么", "how": "怎样；多么",
    "and": "和；而且", "or": "或者", "but": "但是", "if": "如果",
    "because": "因为", "so": "所以；如此", "than": "比", "then": "然后",
    "in": "在…里", "on": "在…上", "at": "在", "to": "到；向", "of": "…的",
    "for": "为了；给", "with": "和…一起；用", "from": "从", "by": "通过；在…旁",
    "about": "关于；大约", "into": "进入", "over": "在…上方；超过",
    "after": "在…之后", "before": "在…之前", "between": "在…之间",
    "not": "不", "no": "不；没有", "yes": "是的", "very": "非常",
    "more": "更多", "most": "最；大多数", "much": "许多；非常",
    "many": "许多", "some": "一些", "any": "任何；一些", "all": "全部",
    "every": "每一个", "each": "每个", "other": "其他的", "another": "另一个",
    "same": "相同的", "different": "不同的", "good": "好的", "bad": "坏的",
    "big": "大的", "small": "小的", "new": "新的", "old": "旧的；老的",
    "first": "第一", "last": "最后的；上一个", "next": "下一个",
    "now": "现在", "today": "今天", "yesterday": "昨天", "tomorrow": "明天",
    "always": "总是", "often": "经常", "usually": "通常", "sometimes": "有时",
    "never": "从不", "already": "已经", "still": "仍然", "just": "刚刚；只是",
    "also": "也", "too": "也；太", "only": "只", "really": "真的；非常",
    "see": "看见", "look": "看", "watch": "观看", "listen": "听",
    "speak": "说", "say": "说", "tell": "告诉", "talk": "交谈",
    "go": "去", "come": "来", "get": "得到；变得", "take": "拿；带",
    "make": "做；使", "know": "知道", "think": "想；认为", "want": "想要",
    "like": "喜欢", "love": "爱", "need": "需要", "help": "帮助",
    "use": "使用", "work": "工作", "play": "玩；播放", "read": "读",
    "write": "写", "learn": "学习", "study": "学习", "teach": "教",
    "people": "人们", "man": "男人；人", "woman": "女人", "child": "孩子",
    "children": "孩子们", "friend": "朋友", "family": "家庭",
    "school": "学校", "home": "家", "day": "天；日子", "time": "时间",
    "year": "年", "way": "方法；路", "thing": "东西；事情", "life": "生活；生命",
    "world": "世界", "country": "国家；乡村", "city": "城市",
    "hundred": "百", "thousand": "千", "million": "百万",
    "used to": "过去常常", "be used to": "被用来；习惯于",
    "deal with": "处理；应付", "fall asleep": "入睡",
    "human being": "人；人类", "human beings": "人；人类",
    "hundreds of": "成百上千的", "work with": "与…一起工作",
    "work in": "在…工作", "look up": "查阅", "take place": "发生",
}


@app.get("/api/child/english-words/lookup")
def child_english_word_lookup(request: Request, word: str = "",
                              profile: int | None = None):
    """点词查义：优先单词库（整短语→单词→变形原形），查不到用常用词兜底。"""
    pid = _child_pid(request, profile)
    w = re.sub(r"\s+", " ", (word or "").strip().lower()).strip(" .,;:!?()[]")
    if not w:
        raise HTTPException(400, "缺少 word")
    cands = [w] + sorted(_word_variants(w.split()[-1])) if " " in w else \
        [w] + sorted(_word_variants(w))
    with conn() as c:
        for cand in dict.fromkeys(cands):
            row = c.execute(
                "SELECT * FROM english_words WHERE lower(word)=?"
                " ORDER BY sort_order LIMIT 1", (cand,)).fetchone()
            if row:
                d = dict(row)
                d.pop("seed_key", None)
                d["source"] = "wordbook"
                d["wrong_before"] = bool(
                    w in _wrong_word_set(c, pid)
                    or _word_variants(w.split()[-1]) & _wrong_word_set(c, pid))
                return d
    for cand in dict.fromkeys(cands):
        if cand in _WORD_FALLBACK:
            return {"word": cand, "phonetic": "", "pos": "",
                    "meaning": _WORD_FALLBACK[cand], "source": "common",
                    "grade": "", "book": "", "unit": "", "wrong_before": False}
    return {"word": w, "phonetic": "", "pos": "", "meaning": "",
            "source": "none", "grade": "", "book": "", "unit": "",
            "wrong_before": False}


class ChildQuizAnswerBody(BaseModel):
    item_id: int
    selected_index: int  # 原始选项下标（前端打乱后映射回原始下标）
    profile: int | None = None


@app.post("/api/child/quiz/answer")
def child_quiz_answer(request: Request, body: ChildQuizAnswerBody):
    pid = _child_pid(request, body.profile)
    with conn() as c:
        item = c.execute(
            "SELECT * FROM child_quiz_items WHERE id=? AND profile_id=?",
            (body.item_id, pid)).fetchone()
        if not item:
            raise HTTPException(404, "题目不存在")
        options = _json_str_list(item["options"])
        correct = body.selected_index == item["answer_index"]
        c.execute(
            "INSERT INTO child_quiz_history"
            " (profile_id, item_id, last_correct, attempts, correct_count,"
            "  updated_at) VALUES (?,?,?,1,?,datetime('now','localtime'))"
            " ON CONFLICT(profile_id, item_id) DO UPDATE SET"
            " last_correct=excluded.last_correct,"
            " attempts=child_quiz_history.attempts+1,"
            " correct_count=child_quiz_history.correct_count+excluded.correct_count,"
            " updated_at=excluded.updated_at",
            (pid, body.item_id, 1 if correct else 0, 1 if correct else 0))
        return {"correct": correct,
                "answer_index": item["answer_index"],
                "correct_answer": (options[item["answer_index"]]
                                   if 0 <= item["answer_index"] < len(options)
                                   else ""),
                "explanation": item["explanation"],
                "error_analysis": item["error_analysis"]}


class ChildQuizAttemptBody(BaseModel):
    mode: str = ""
    total: int = 0
    correct: int = 0
    wrong_item_ids: list[int] = []
    profile: int | None = None


@app.post("/api/child/quiz/attempt")
def child_quiz_attempt(request: Request, body: ChildQuizAttemptBody):
    pid = _child_pid(request, body.profile)
    user = current_user(request)
    with conn() as c:
        cur = c.execute(
            "INSERT INTO child_quiz_attempts"
            " (profile_id, user_id, mode, total, correct, wrong_item_ids)"
            " VALUES (?,?,?,?,?,?)",
            (pid, user["id"], body.mode[:100], max(0, body.total),
             max(0, min(body.correct, body.total)),
             json.dumps(body.wrong_item_ids)))
        return {"id": cur.lastrowid, "profile_id": pid,
                "total": body.total, "correct": body.correct}


@app.get("/api/stats")
def stats(profile: int = Query(...)):
    """首页/重练/学科页共用的统计：总数/已掌握/掌握率/连续天数/本周复习。"""
    with conn() as c:
        prof = get_profile(c, profile)
        total = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND deleted_at IS NULL",
                          (profile,)).fetchone()[0]
        mastered = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND deleted_at IS NULL AND mastery_status='mastered'",
                             (profile,)).fetchone()[0]
        due = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND deleted_at IS NULL AND mastery_status='learning' AND next_review_date<=?",
                        (profile, date.today().isoformat())).fetchone()[0]
        # 本周复习：最近 7 天按天计数
        week = {}
        for i in range(6, -1, -1):
            d = (date.today() - timedelta(days=i)).isoformat()
            week[d] = 0
        for r in c.execute("SELECT review_date, COUNT(*) n FROM reviews WHERE profile_id=? AND review_date>=? GROUP BY review_date",
                           (profile, (date.today() - timedelta(days=6)).isoformat())):
            week[r["review_date"]] = r["n"]
        # 连续学习天数：从今天（或昨天）往回数有复习记录的天数
        streak = 0
        d = date.today()
        days = {r[0] for r in c.execute("SELECT DISTINCT review_date FROM reviews WHERE profile_id=?", (profile,))}
        if d.isoformat() not in days:
            d -= timedelta(days=1)
        while d.isoformat() in days:
            streak += 1
            d -= timedelta(days=1)
        return {"profile": profile_out(prof), "total": total, "mastered": mastered,
                "mastery_rate": round(mastered / total, 2) if total else 0,
                "due": due, "streak": streak,
                "by_subject": [{"subject": s,
                                "total": c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND deleted_at IS NULL AND subject=?", (profile, s)).fetchone()[0],
                                "mastered": c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND deleted_at IS NULL AND subject=? AND mastery_status='mastered'", (profile, s)).fetchone()[0],
                                "due": c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND deleted_at IS NULL AND subject=? AND mastery_status='learning' AND next_review_date<=?", (profile, s, date.today().isoformat())).fetchone()[0]}
                               for s in profile_subjects(prof)],
                "subjects": profile_subjects(prof),
                "week": [{"date": k, "count": v} for k, v in week.items()],
                "week_total": sum(week.values())}
# ---------- settings（系统设置：Key 由家长在设置页自己填） ----------
# Key 存 settings 表（Fernet 加密），接口只返回掩码，永不返回完整 Key。
class SettingsBody(BaseModel):
    llm_provider: str | None = None
    glm_api_key: str | None = None
    deepseek_api_key: str | None = None
    glm_base_url: str | None = None
    glm_vision_model: str | None = None
    glm_vision_fallback_model: str | None = None
    glm_text_model: str | None = None
    deepseek_base_url: str | None = None
    deepseek_vision_model: str | None = None
    deepseek_vision_fallback_model: str | None = None
    deepseek_text_model: str | None = None
    # 识别时思考（2026-12-05 20:05 Tristan 定）：on=带思考，off=不带思考（默认）
    vision_thinking: str | None = None


@app.get("/api/settings")
def get_settings(_user=Depends(current_user)):
    return settings.get_masked_settings()


@app.put("/api/settings")
def update_settings(body: SettingsBody, _user=Depends(current_user)):
    data = body.model_dump(exclude_none=True)
    if data.get("llm_provider") not in (None, "glm", "deepseek"):
        raise HTTPException(400, "llm_provider 只能是 glm/deepseek")
    if data.get("vision_thinking") not in (None, "on", "off"):
        raise HTTPException(400, "vision_thinking 只能是 on/off")
    for k, v in data.items():
        # Key 为空串表示“不改”（前端留空=保留已存 Key）；模型名等空串也视为不改，
        # 只有视觉备用模型例外：空串=清掉，恢复默认兜底链（前端清掉字段时要能存住）。
        if v == "" and not k.endswith("_vision_fallback_model"):
            continue
        settings.set_setting(k, str(v))
    return settings.get_masked_settings()


class SettingsTestBody(BaseModel):
    # 仅测试本次输入、不保存时可传；不传则测已保存的配置
    llm_provider: str | None = None
    glm_api_key: str | None = None
    deepseek_api_key: str | None = None


@app.post("/api/settings/test")
async def test_settings(body: SettingsTestBody | None = None, _user=Depends(current_user)):
    cfg = settings.get_llm_config()
    if body and body.llm_provider in ("glm", "deepseek"):
        cfg = settings.get_llm_config(body.llm_provider)
        override = body.glm_api_key if cfg["provider"] == "glm" else body.deepseek_api_key
        if override:
            cfg = dict(cfg, api_key=override)  # 只测本次输入，不保存、不回显
    d = await llm_mod.test_ping_detailed(cfg)
    msg = f"文本：{d['text']['message']}；视觉：{d['vision']['message']}"
    return {"ok": d["ok"], "provider": cfg["provider"], "model": cfg["text_model"],
            "message": msg, "vision_ok": d["vision"]["ok"], "vision_model": cfg["vision_model"],
            "vision_message": d["vision"]["message"],
            "text_ok": d["text"]["ok"], "text_elapsed_ms": d["text"]["elapsed_ms"],
            "text_reply": d["text"]["reply"],
            "vision_elapsed_ms": d["vision"]["elapsed_ms"], "vision_reply": d["vision"]["reply"],
            "vision_model_used": d["vision"]["model_used"], "elapsed_ms": d["elapsed_ms"]}


# ---------- 测试端口（系统设置页；只测不入库） ----------
# 2026-12-04 Tristan 定：自测不用再拿真题找他试。识别/拆卡测试只返回预览，
# 不写 questions 表、不落 uploads；点“确认入库”才走下面的 confirm 建草稿
# （再到学科页逐张核对、确认后才进题库/复习，和正常录入同一关口）。
def _test_recog_is_wrong(item):
    """测试预览的判对：只认模型给的 is_wrong；模型没给就是 None（待判断），
    程序不按答案字符串比对、不默认判错判对。"""
    return _tri_bool(item.get("is_wrong"))


def _test_recog_preview(item, model_used=""):
    return {"question_text": (item.get("question_text") or "").strip(),
            "student_answer": (item.get("student_answer") or "").strip(),
            "correct_answer": (item.get("correct_answer") or "").strip(),
            "is_wrong": _test_recog_is_wrong(item),
            "error_type": item.get("error_type") or "待判断",
            "error_reason": (item.get("error_reason") or "").strip(),
            "knowledge_points": list(item.get("knowledge_points") or [])[:3],
            "solution_steps": list(item.get("solution_steps") or [])[:3],
            "explanation": (item.get("explanation") or "").strip(),
            "topic_knowledge_points": list(item.get("topic_knowledge_points") or [])[:3],
            "figure_text": (item.get("figure_text") or "").strip(),
            "answer_status": item.get("answer_status") or "",
            "vision_model_used": model_used or item.get("vision_model_used") or ""}


@app.post("/api/settings/test/recognize")
async def test_recognize(profile: int = Form(...), subject: str = Form("数学"),
                         file: UploadFile = File(...), _user=Depends(current_user)):
    """识别测试：上传一张图，走当前识别流程——先 AI 切题（slice），有框就按框
    裁出切片逐道单题识别（recognize）；切题失败/一道没切出来时整张图当一道题
    直接识别（和 /api/questions/upload 同一兜底）。只返回预览，不入库、不落
    uploads：原图只放临时目录，返回即删。失败也返回 200 + ok=False（和上传
    同一口径），前端直接显示原因。题多时逐道识别，可能要等 1–2 分钟。"""
    started = time.monotonic()
    with conn() as c:
        prof = get_profile(c, profile)
    allowed = profile_subjects(prof)
    if subject not in allowed:
        raise HTTPException(400, f"科目不在该孩子学科范围：{subject}，可选 {','.join(allowed)}")
    filename = (file.filename or "").lower()
    if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        raise HTTPException(400, "只支持 JPG/PNG/WebP/HEIC 图片")
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "文件超过 5MB")
    if not raw:
        raise HTTPException(400, "文件是空的")
    raw, _ext = _decode_upload_image(raw, filename)
    cfg = settings.get_llm_config()
    with conn() as c:
        cands = [name for _, name in _kp_candidates(c, subject, prof["grade"])]
        err_types = _error_types(c)
    questions, warnings = [], []
    slice_ms, vision_model_used = 0, cfg["vision_model"]
    with tempfile.TemporaryDirectory(prefix="wq-test-recog-") as tmpd:
        tmp = Path(tmpd) / ("test" + (".png" if _ext == ".png"
                                     else ".webp" if _ext == ".webp" else ".jpg"))
        tmp.write_bytes(raw)
        t0 = time.monotonic()
        try:
            slice_res = await llm_mod.vision_slice_regions(str(tmp), config=cfg)
        except Exception as e:
            slice_res, warnings = None, [f"切题失败（{e}），改走整张图直接识别"]
        slice_ms = int((time.monotonic() - t0) * 1000)
        if slice_res:
            vision_model_used = slice_res.get("vision_model_used") or vision_model_used
            warnings.extend(slice_res.get("recognition_warnings") or [])
        regions = [r for r in (slice_res.get("regions") or []) if (r or {}).get("bbox")] \
            if slice_res else []
        if regions:
            for i, r in enumerate(regions):
                crop = _crop_region(tmp, r["bbox"], Path(tmpd) / f"crop-{i}.jpg")
                if crop is None:
                    warnings.append(f"第 {i + 1} 道题切图失败，已跳过")
                    continue
                try:
                    res = await llm_mod.vision_recognize_card(
                        str(crop), subject=subject, grade=prof["grade"],
                        config=cfg, candidate_kps=cands, error_types=err_types)
                    vision_model_used = res.get("vision_model_used") or vision_model_used
                    questions.append(_test_recog_preview(res, vision_model_used))
                except Exception as e:
                    warnings.append(f"第 {i + 1} 道题识别失败：{e}")
        if not questions:
            # 兜底：切题调不通、或切出 0 道、或切片全认失败——整张图当一道题直接识别
            try:
                res = await llm_mod.vision_recognize_card(
                    str(tmp), subject=subject, grade=prof["grade"],
                    config=cfg, candidate_kps=cands, error_types=err_types)
                vision_model_used = res.get("vision_model_used") or vision_model_used
                questions.append(_test_recog_preview(res, vision_model_used))
                if regions:
                    warnings.append("切片识别都没成功，已改走整张图直接识别")
            except Exception as e:
                warnings.append(f"直接识别也失败：{e}")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if not questions:
        return {"ok": False, "stored": False, "count": 0, "questions": [],
                "sliced_count": len(regions), "slice_elapsed_ms": slice_ms,
                "elapsed_ms": elapsed_ms, "vision_model_used": vision_model_used,
                "warnings": warnings, "message": "没有识别出题目：" + ("；".join(warnings) or "模型没返回可用内容")}
    return {"ok": True, "stored": False, "count": len(questions), "questions": questions,
            "sliced_count": len(regions), "slice_elapsed_ms": slice_ms,
            "elapsed_ms": elapsed_ms, "vision_model_used": vision_model_used,
            "warnings": warnings, "message": f"已识别出 {len(questions)} 道题（测试结果未入库）"}


class TestTextSplitBody(BaseModel):
    text: str


@app.post("/api/settings/test/text-split")
def test_text_split(body: TestTextSplitBody, _user=Depends(current_user)):
    """文本拆卡测试：贴 DeepSeek 答复全文，复用文本录入的 parse_text_entry 拆卡
    预览（题号/字段/缺失清单/默认判对），不入库。"""
    if not (body.text or "").strip():
        raise HTTPException(400, "文本不能为空：请把 DeepSeek 返回的全文粘贴进来")
    entries = parse_text_entry(body.text)
    if not entries:
        raise HTTPException(400, "没找到“题号：”：请按 DeepSeek 返回的格式粘贴，每道题以“题号：”开头")
    out = []
    for e in entries:
        out.append({**e, "missing_fields": _text_entry_missing(e),
                    "is_wrong": _text_entry_is_wrong(e)})
    incomplete = sum(1 for e in out if e["missing_fields"])
    return {"ok": True, "stored": False, "count": len(out), "entries": out,
            "incomplete_count": incomplete,
            "message": f"已拆出 {len(out)} 道题" + (f"，其中 {incomplete} 道有字段待补充" if incomplete else "") + "（测试结果未入库）"}


class TestConfirmBody(BaseModel):
    profile: int
    subject: str = "数学"
    questions: list[dict] = []


@app.post("/api/settings/test/confirm")
async def test_confirm(body: TestConfirmBody, _user=Depends(current_user)):
    """测试结果确认入库：把识别/拆卡测试预览里的题建成草稿（draft /
    pending_collected，和文本录入同一建法：分析任务照常建、缺失字段标
    needs_review），再到学科页逐张核对、确认后才进题库/复习。题干空的跳过，
    不建空题。"""
    if not body.questions:
        raise HTTPException(400, "没有可入库的题")
    with conn() as c:
        prof = get_profile(c, body.profile)
        if body.subject not in profile_subjects(prof):
            raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
    ids, skipped = [], 0
    with conn() as c:
        for q in body.questions:
            e = _new_text_entry()
            for k in e:
                if k in q and q[k] is not None:
                    e[k] = q[k]
            e["question_text"] = (e["question_text"] or "").strip()
            if not e["question_text"]:
                skipped += 1
                continue
            miss = _text_entry_missing(e)
            et_raw = (e["error_reason"] or "").strip()
            if et_raw:
                et, err_reason = _text_entry_error_type(c, et_raw)
            else:
                # error_type 不在 _new_text_entry 字段里，直接从提交的题里取
                et = (q.get("error_type") or "").strip()
                et, err_reason = ((_resolve_ai_error_type(c, et, ""), "")
                                  if et else ("", ""))
            wrong = _test_recog_is_wrong({**e, "is_wrong": q.get("is_wrong")})
            sa = (e["student_answer"] or "").strip()
            ai_raw = json.dumps({"source": "test-panel-confirm",
                                 "question_no": e["question_no"],
                                 "figure_text": e["figure_text"],
                                 "teaching_feedback": e["teaching_feedback"]},
                                ensure_ascii=False)
            cur = c.execute(
                """INSERT INTO questions (profile_id, subject, question_type, question_text,
                     student_answer, correct_answer, error_reason, error_type,
                     knowledge_points, solution_steps, teaching_feedback,
                     original_image, recognition_status, confidence, needs_review,
                     is_wrong, ai_raw_json, collection_status, analysis_status,
                     options, figure_images, muse_reviewed, parent_reviewed,
                     original_sliced, needs_manual_crop, source_image,
                     orientation_status, answer_status, bbox_status, confirmed_answer)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (body.profile, body.subject, "", e["question_text"], sa,
                 (e["correct_answer"] or "").strip(), err_reason, et,
                 json.dumps(e["knowledge_points"] or [], ensure_ascii=False),
                 # solution_steps 不在 _new_text_entry 字段里：识别预览自带，
                 # 拆卡预览没有，没有就空（分析任务会补）
                 json.dumps(list(q.get("solution_steps") or [])[:3], ensure_ascii=False),
                 e["teaching_feedback"], "", "draft", "low", 1 if miss else 0,
                 _is_wrong_db(wrong), ai_raw, "pending_collected", "pending",
                 "[]", "[]", 0, 0, 0, 0, "", "ok",
                 "not_applicable" if not sa else (
                     q.get("answer_status")
                     if q.get("answer_status") in ("confident", "uncertain", "not_applicable")
                     else ("confident" if (e["correct_answer"] or "").strip()
                           else "uncertain")), "ok", ""))
            qid = cur.lastrowid
            _sync_question_kps(c, qid)
            _create_analysis_task(c, qid)
            ids.append(qid)
    asyncio.create_task(_ai_worker_kick())
    return {"ok": True, "inserted": len(ids), "skipped": skipped, "question_ids": ids,
            "message": f"已入库 {len(ids)} 道题" + (f"，{skipped} 道题干为空已跳过" if skipped else "") + "，请到学科页逐张核对确认"}


@app.get("/api/settings/test/self-check")
def test_self_check(profile: int = Query(...), _user=Depends(current_user)):
    """接口自检：一键跑关键接口健康状态（健康检查、题库、复习），
    失败的说清原因（异常原文 / 档案不存在 / 库文件缺失）。"""
    items = []

    def _item(key, name, ok, detail, reason=""):
        items.append({"key": key, "name": name, "ok": bool(ok), "detail": detail, "reason": reason})

    try:
        h = health()
        if not h.get("db_exists"):
            _item("health", "健康检查 /api/health", False, "健康检查已通，但数据库文件不存在",
                  "数据库文件缺失，请检查服务部署")
        else:
            _item("health", "健康检查 /api/health", True,
                  f"版本 {h.get('version')}，数据库 {h.get('db_size', 0)} 字节，"
                  f"LLM（{h.get('llm_provider')}）{'已配 Key' if h.get('llm_configured') else '未填 Key'}",
                  "" if h.get("llm_configured") else "LLM 未填 Key：识别/问答不可用，先在上方设置里填 Key")
    except Exception as e:
        _item("health", "健康检查 /api/health", False, "健康检查调用失败", str(e))
    try:
        with conn() as c:
            prof = get_profile(c, profile)
            n = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND deleted_at IS NULL",
                          (profile,)).fetchone()[0]
        _item("questions", "题库 /api/questions", True,
              f"{prof['name']}（{prof['grade']}）题库共 {n} 道")
    except HTTPException as e:
        _item("questions", "题库 /api/questions", False, "题库查询失败", e.detail)
    except Exception as e:
        _item("questions", "题库 /api/questions", False, "题库查询失败", str(e))
    try:
        ov = review_overview(profile)
        _item("review", "复习 /api/review/overview", True,
              f"今日已完成 {ov.get('completed_count', 0)} 道，待复习 {ov.get('total_due', 0)} 道")
    except HTTPException as e:
        _item("review", "复习 /api/review/overview", False, "复习总览查询失败", e.detail)
    except Exception as e:
        _item("review", "复习 /api/review/overview", False, "复习总览查询失败", str(e))
    return {"ok": all(i["ok"] for i in items), "profile": profile, "items": items}


# ---------- profiles（孩子管理：登录用户都能设孩子） ----------
# 每个孩子独立：名字/年级/每日上限/学科列表都可设，互不影响。
# 删除策略：默认只停用档案，错题保留（可再启用）；彻底删除需显式
# delete_questions=true，那时才连该孩子的错题/复习/问答一起删。
@app.get("/api/profiles")
def list_profiles(request: Request, include_inactive: bool = False):
    user = getattr(request.state, "user", None) or {}
    with conn() as c:
        if user.get("profile_id") is not None:  # 孩子账号只看到自己的档案
            rows = c.execute("SELECT * FROM profiles WHERE id=? AND active=1",
                             (user["profile_id"],))
        elif include_inactive:
            rows = c.execute("SELECT * FROM profiles ORDER BY id")
        else:
            rows = c.execute("SELECT * FROM profiles WHERE active=1 ORDER BY id")
        return [profile_out(r) for r in rows]


def _check_profile_fields(name=None, grade=None):
    """只校验名字/年级。daily_limit/daily_minutes 字段已废弃（2026-12-04 Tristan 定：
    重练不限量不限时），老数据列保留在库里，但任何地方不再读写它做限制。"""
    if name is not None and not (1 <= len(name.strip()) <= 20):
        raise HTTPException(400, "孩子名字 1-20 个字符")
    if grade is not None and grade.strip() not in GRADES:
        raise HTTPException(400, "年级不在可选范围（小学一年级～六年级、初一～初三、高一～高三）")


class ProfileCreate(BaseModel):
    name: str
    grade: str
    subjects: list[str] | None = None


@app.post("/api/profiles")
def create_profile(body: ProfileCreate, _user=Depends(current_user)):
    _check_profile_fields(body.name, body.grade)
    subs = (normalize_subjects(body.subjects) if body.subjects is not None
            else default_subjects_for_grade(body.grade.strip()))
    with conn() as c:
        cur = c.execute(
            "INSERT INTO profiles (name, grade, subjects) VALUES (?,?,?)",
            (body.name.strip(), body.grade.strip(),
             json.dumps(subs, ensure_ascii=False)))
        return profile_out(c.execute("SELECT * FROM profiles WHERE id=?", (cur.lastrowid,)).fetchone())


class ProfileUpdate(BaseModel):
    name: str | None = None
    grade: str | None = None
    subjects: list[str] | None = None
    active: bool | None = None


@app.put("/api/profiles/{pid}")
def update_profile(pid: int, body: ProfileUpdate, _user=Depends(current_user)):
    _check_profile_fields(body.name, body.grade)
    subs = normalize_subjects(body.subjects) if body.subjects is not None else None
    with conn() as c:
        get_profile_any(c, pid)
        if body.name is not None:
            c.execute("UPDATE profiles SET name=? WHERE id=?", (body.name.strip(), pid))
        if body.grade is not None:
            c.execute("UPDATE profiles SET grade=? WHERE id=?", (body.grade.strip(), pid))
        if subs is not None:
            c.execute("UPDATE profiles SET subjects=? WHERE id=?",
                      (json.dumps(subs, ensure_ascii=False), pid))
        if body.active is not None:
            if body.active is False:
                n_active = c.execute("SELECT COUNT(*) FROM profiles WHERE active=1").fetchone()[0]
                row = c.execute("SELECT active FROM profiles WHERE id=?", (pid,)).fetchone()
                if row["active"] and n_active <= 1:
                    raise HTTPException(400, "至少保留一个启用的孩子档案")
            c.execute("UPDATE profiles SET active=? WHERE id=?", (1 if body.active else 0, pid))
        return profile_out(c.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone())


@app.delete("/api/profiles/{pid}")
def delete_profile(pid: int, delete_questions: bool = False, _user=Depends(current_user)):
    with conn() as c:
        row = get_profile_any(c, pid)
        if delete_questions:
            # 彻底删除：先删该孩子的题（外键无级联，顺序：问答/复习/审校/附件/题）
            c.execute("DELETE FROM ai_qa WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM reviews WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM review_sessions WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM ai_tasks WHERE question_id IN (SELECT id FROM questions WHERE profile_id=?)", (pid,))
            c.execute("DELETE FROM question_relations WHERE question_id IN (SELECT id FROM questions WHERE profile_id=?) OR related_question_id IN (SELECT id FROM questions WHERE profile_id=?)", (pid, pid))
            c.execute("DELETE FROM question_knowledge_points WHERE question_id IN (SELECT id FROM questions WHERE profile_id=?)", (pid,))
            c.execute("DELETE FROM student_knowledge_stats WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM student_knowledge_summaries WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM admin_reviews WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM attachments WHERE question_id IN (SELECT id FROM questions WHERE profile_id=?)", (pid,))
            # 变式题自引用原题：先删变式题，再删原题，否则外键报错
            c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (pid,))
            c.execute("DELETE FROM questions WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM profiles WHERE id=?", (pid,))
            return {"profile_id": pid, "deactivated": False, "questions_deleted": True}
        if row["active"]:
            n_active = c.execute("SELECT COUNT(*) FROM profiles WHERE active=1").fetchone()[0]
            if n_active <= 1:
                raise HTTPException(400, "至少保留一个启用的孩子档案")
        c.execute("UPDATE profiles SET active=0 WHERE id=?", (pid,))
        return {"profile_id": pid, "deactivated": True, "questions_deleted": False}


# ---------- upload / confirm ----------
def _exif_orientation(src: Path):
    """读照片 EXIF 方向 tag（274）：有就返回 1-8 的值，没有/读不到返回 None。
    微信等渠道常把 EXIF 抹掉——这时返回 None，方向只能靠视觉模型或人工确认。"""
    if Image is None or not src.exists():
        return None
    try:
        exif = Image.open(src).getexif()
        v = exif.get(274) if exif else None
        return int(v) if v else None
    except Exception:
        return None


def _apply_rotation_to_file(path: Path, degrees: int):
    """按顺时针角度（0/90/180/270）把图片文件原地转正：只动图片文件，
    不动任何文本字段。0 度不动文件。返回是否真的转了。"""
    if Image is None or degrees not in (90, 180, 270) or not path.exists():
        return False
    try:
        im = Image.open(path)
        # PIL 的 transpose 是逆时针：顺时针 90 = ROTATE_270，顺时针 270 = ROTATE_90。
        method = {90: Image.ROTATE_270, 180: Image.ROTATE_180, 270: Image.ROTATE_90}[degrees]
        im = im.transpose(method)
        suffix = path.suffix.lower()
        if suffix == ".png":
            im.save(path, "PNG")
        elif suffix == ".webp":
            im.save(path, "WEBP", lossless=True)
        else:
            # JPEG 旋转重存：quality=100 + 不二次采样，尽量不损画质
            # （2026-12-04 去压缩；transpose 本身只是旋转，不改尺寸）。
            if im.mode in ("RGBA", "P"):
                im = im.convert("RGB")
            im.save(path, "JPEG", quality=100, subsampling=0)
        return True
    except Exception:
        return False


def _rotate_image_file(path: Path, direction: str):
    """审核页手动旋转：direction='left' 逆时针 90°，'right' 顺时针 90°。
    只动图片文件，不动文本、不动审核状态。方向非法返回 False。"""
    if direction == "left":
        return _apply_rotation_to_file(path, 270)  # 逆时针 90 = 顺时针 270
    if direction == "right":
        return _apply_rotation_to_file(path, 90)
    return False


def _crop_region(src: Path, bbox, dst: Path):
    """按视觉回的区域坐标（0-1000 相对坐标）从原图裁一块：每道题的原始图、
    题目配图都走这里。校验：坐标先夹到图内再验（x1<x2、y1<y2、在 0～1000
    内、区域不能过小 w/h≥20、图不能为空）；裁剪加 3% 留白（每边扩区域
    宽/高的 3%，夹到图边为止）。不合法、图打不开、裁出来太小都返回 None，
    调用方按待人工切题处理（original_image 留空、整张图暂存 source_image），
    不拿整张图冒充切片、不拿坏坐标裁图。原图原格式保存（2026-12-04 去压缩）：
    PNG/WebP 无损存，JPEG 不改尺寸、quality=100 + 不二次采样（裁剪重编码
     unavoidable，但不做有损压缩）；落盘路径按源格式改后缀，返回实际存下的
    路径（可能和传入的 dst 后缀不同），调用方用返回值拼相对路径。"""
    if Image is None or not bbox or not src.exists():
        return None
    try:
        x, y, w, h = (float(t) for t in bbox)
    except (TypeError, ValueError):
        return None
    # 坐标夹到图内再校验：越界的收进来，不合法的才拒掉
    x1, y1 = max(0.0, x), max(0.0, y)
    x2, y2 = min(1000.0, x + w), min(1000.0, y + h)
    if not (x1 < x2 and y1 < y2 and x2 - x1 >= 20 and y2 - y1 >= 20):
        return None
    try:
        from PIL import ImageOps
        src_im = Image.open(src)
        fmt = (src_im.format or "JPEG").upper()
        # bbox 是相对展示方向（转正后）的坐标，先按 EXIF 转正再裁，
        # 否则横拍图的框会对不上（转正只是摆方向，不压尺寸画质）。
        im = ImageOps.exif_transpose(src_im)
        W, H = im.size
        if W <= 0 or H <= 0:
            return None
        # 3% 留白：每边扩区域宽/高的 3%，夹到图边为止
        mx, my = (x2 - x1) * 0.03, (y2 - y1) * 0.03
        x1, y1 = max(0.0, x1 - mx), max(0.0, y1 - my)
        x2, y2 = min(1000.0, x2 + mx), min(1000.0, y2 + my)
        box = (int(x1 / 1000 * W), int(y1 / 1000 * H),
               int(x2 / 1000 * W), int(y2 / 1000 * H))
        if box[2] - box[0] < 10 or box[3] - box[1] < 10:
            return None
        crop = im.crop(box)
        if fmt == "PNG":
            actual_dst = dst.with_suffix(".png")
            crop.save(actual_dst, "PNG")
        elif fmt == "WEBP":
            actual_dst = dst.with_suffix(".webp")
            crop.save(actual_dst, "WEBP", lossless=True)
        else:
            actual_dst = dst.with_suffix(".jpg")
            if crop.mode in ("RGBA", "P"):
                crop = crop.convert("RGB")
            crop.save(actual_dst, "JPEG", quality=100, subsampling=0)
        return actual_dst
    except Exception:
        return None


def _scrub_handwriting_leak(text, answer):
    """干净文本防手写字漏网：孩子手写答案被模型塞进题干时，常见形态是
    填进括号里（真 bug：题干“（兑换）”里的兑换就是孩子手写的答案）。
    只去掉括号里和答案一字不差的那段，还原成空括号；题干整体就等于答案
    的退化情况也清掉。除此之外不动文本——答案是短数字/短词时，题干里
    本来就可能有相同字符（题号“3.”），不能按子串乱删。"""
    if not text or not (answer or "").strip():
        return text
    ans = answer.strip()
    if text.strip() == ans:
        return ""
    for open_b, close_b in (("（", "）"), ("(", ")")):
        text = text.replace(f"{open_b}{ans}{close_b}", f"{open_b}{close_b}")
    return text


def _store_original_image(src: Path, dst: Path):
    """原样存上传图（2026-12-04 Tristan 定：去掉图片压缩，怀疑压缩出问题）：
    字节原样复制到 dst，不改尺寸、不转格式、不重编码；返回原图有没有
    EXIF 方向信息（True=有，False=没有）——调用方照旧记
    orientation_status（有='ok'，没有='unknown'）。注意：EXIF 方向不再代为
    转正，带 orientation=6 的横拍图按原始方向发给视觉模型，歪了等审核页
    人工旋转（上传前用户自己转正，2026-12-03 定）。"""
    try:
        shutil.copyfile(src, dst)
    except Exception:
        return False
    return _exif_orientation(src) is not None


def _large_image_warning(nbytes):
    """原图过大提示（2026-12-04 去压缩后新增）：图片不再压缩、原样发给 AI，
    超过 3MB 的大图识别更慢、更容易超时；只提示，不拦截（5MB 上限另在
    各入口校验，AI 超时/失败提示保留）。返回提示文本或空串。"""
    if nbytes > 3 * 1024 * 1024:
        return (f"原图较大（{nbytes / 1024 / 1024:.1f}MB），已原样上传不再压缩，"
                "识别可能较慢，超时请点“重试识别”，不要重新拍")
    return ""


def _has_content(it):
    """一道识别结果算有内容：题干或孩子答案至少一个非空（双空的是真空题，滤掉）。"""
    return (isinstance(it, dict)
            and (str(it.get("question_text") or "").strip()
                 or str(it.get("student_answer") or "").strip()))


def _bbox_iou(a, b):
    """两个 [x,y,w,h] 0-1000 区域的交并比（0～1），去重用。"""
    try:
        ax, ay, aw, ah = (float(t) for t in a)
        bx, by, bw, bh = (float(t) for t in b)
    except (TypeError, ValueError):
        return 0.0
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _dedup_regions(regions):
    """切题去重：同一道题不要重复出卡。IoU > 0.5 或中心点几乎相同
    （中心距 < 20）算同一道题，只留第一次出现的。返回去重后的列表。"""
    kept = []
    for r in regions:
        b = (r or {}).get("bbox")
        if not b:
            kept.append(r)
            continue
        cx, cy = b[0] + b[2] / 2, b[1] + b[3] / 2
        dup = False
        for k in kept:
            kb = (k or {}).get("bbox")
            if not kb:
                continue
            kcx, kcy = kb[0] + kb[2] / 2, kb[1] + kb[3] / 2
            if _bbox_iou(b, kb) > 0.5 or (abs(cx - kcx) < 20 and abs(cy - kcy) < 20):
                dup = True
                break
        if not dup:
            kept.append(r)
    return kept


def _save_draft_rows(c, profile, subject, allowed, entries, status, top_warnings,
                    orientation_status="ok", keep_sources=()):
    """草稿建库（拍照/PDF/Word 三路共用）：每道一行，共用识别状态；
    识别警告只挂第一道卡上，避免每道卡都重复同一句话。
    两步录入第一步（2026-12-03 Tristan 定）：上传只切题、不识别文字——
    切题卡片的题目文本/孩子答案/正确答案都留空，第二步单题识别再填。
    方向不自动摆正：只保留调用方传进来的 orientation_status
    （有 EXIF='ok'，没 EXIF='unknown'），歪了等审核页人工旋转。
    两轨（2026-12-03 Tristan 定）：
    - 原始图只存切片：一题一张，只含这一道题（含孩子解答）。整张上传图只是
      临时输入：模型给了合法 bbox 就按题裁出切片存为 original_image，整张图
      随后删掉；裁不出来的不建卡片、不建空题行（调用方在 entries 里就不传
      没 bbox 的区域，统计进 failed），只留整张图给人工框选（keep_sources），
      框选切好后走 crop-new 出卡片。attachments 里只有切出来的切片
      （file_type='original'）。
    - 干净文本：question_text/options 只认印的字；手写答案漏进括号里的
      （填空括号被填上手写答案）用 _scrub_handwriting_leak 还原成空括号；
      题目配图按 figure_bbox 裁出来存 figure_images，attachments 里记
      file_type='figure'，和原图分开。
    去重已取消（2026-12-05 Tristan 定）：同一张图重复上传也照常建卡，
    只提醒、不拦截、不合并；重复数在总览里由 duplicate-check 另算。
    返回 (rows, stats)：stats={sliced: 切出的卡片数, failed: 裁失败数,
    duplicates: 0（保留字段，兼容旧调用方）}。"""
    ds = []
    whole_rels = []
    sliced_count = 0
    failed_count = 0
    dup_count = 0
    failed_sources = []  # 裁剪失败的源图（留给人工框选，不删）
    for i, (fields_i, rel, ai_raw, src_abs) in enumerate(entries):
        llm_subject = fields_i.get("subject") or subject
        if llm_subject not in allowed:
            llm_subject = subject
        needs_review = 1 if (status == "failed" or fields_i.get("needs_review", True)
                             or fields_i.get("confidence", "medium") == "low") else 0
        is_wrong = _is_wrong_db(fields_i.get("is_wrong"))
        sa = str(fields_i.get("student_answer") or "")
        qtext = _scrub_handwriting_leak(str(fields_i.get("question_text") or ""), sa)
        options = [_scrub_handwriting_leak(str(o), sa)
                   for o in (fields_i.get("options") or []) if str(o).strip()]
        options = llm_mod._normalize_options(options)
        # 原始图：一题一张切片（有 bbox 就裁，裁不出来不建卡、不建空题行，
        # 只计数，调用方留整张图给人工框选）；题目配图另裁一张。
        # docx 没有图：原图留空、不用人工切。
        orig_rel = ""
        sliced = 0
        needs_crop = 0
        source_rel = ""
        figure_rels = list(fields_i.get("figure_images") or [])
        sub = UPLOAD_DIR / str(profile)
        # 方向不自动摆正：只保留调用方传进来的 orientation_status
        # （有 EXIF='ok'，没 EXIF='unknown'），歪了等审核页人工旋转。
        orient = orientation_status
        skip_row = False
        if src_abs is not None and Path(src_abs).exists():
            crop_dst = sub / f"{uuid.uuid4().hex}-crop.jpg"
            crop_path = _crop_region(Path(src_abs), fields_i.get("bbox"), crop_dst)
            if crop_path is not None and crop_path.stat().st_size > 0:
                # 重复上传允许（2026-12-05 Tristan 定）：不比对已在库里的切片，照常建卡。
                orig_rel = f"{profile}/{crop_path.name}"
                sliced = 1
            else:
                # 区域无效/裁出来是空图：不建卡片、不建空题行，只计数；
                # 整张图留给人工框选（keep_sources），框选切好后走 crop-new 出卡片。
                failed_count += 1
                if rel and rel not in failed_sources:
                    failed_sources.append(rel)
                skip_row = True
            if not skip_row:
                fig_dst = sub / f"{uuid.uuid4().hex}-fig.jpg"
                fig_path = _crop_region(Path(src_abs), fields_i.get("figure_bbox"), fig_dst)
                if fig_path is not None:
                    figure_rels = [f"{profile}/{fig_path.name}"]
        if rel and rel not in whole_rels:
            whole_rels.append(rel)
        if skip_row:
            continue
        # 答案/区域状态（2026-12-03 ChatGPT 方案）：第一阶段给的答案状态
        # 和区域状态直接落库；模型没给就按答案推导（给了答案就不标 uncertain，
        # 2026-12-06 修误报：没给答案才标 uncertain），切出来 ok、待切
        # failed、没图 uncertain。uncertain 的区域照常裁剪，提示家长检查。
        _ans = fields_i.get("answer_status")
        ans_status = _ans if _ans in ("confident", "uncertain", "not_applicable") \
            else ("confident" if (fields_i.get("correct_answer") or "").strip()
                  else "uncertain")
        _bs = fields_i.get("bbox_status")
        if _bs not in ("ok", "uncertain", "failed"):
            bb_status = "ok" if sliced else ("failed" if needs_crop else "uncertain")
        elif not sliced and _bs == "ok":
            bb_status = "failed" if needs_crop else "uncertain"
        else:
            bb_status = _bs
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_type, question_text,
                 student_answer, correct_answer, observed_error, error_reason,
                 knowledge_points, solution_steps, original_image, recognition_status,
                 confidence, needs_review, is_wrong, ai_raw_json,
                 collection_status, analysis_status, options, figure_images,
                 muse_reviewed, parent_reviewed, original_sliced, needs_manual_crop,
                 source_image, orientation_status, answer_status, bbox_status,
                 confirmed_answer)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (profile, llm_subject, fields_i.get("question_type") or "",
             qtext, sa,
             fields_i.get("correct_answer") or "", fields_i.get("observed_error") or "",
             fields_i.get("error_reason") or "",
             json.dumps(fields_i.get("knowledge_points") or [], ensure_ascii=False),
             json.dumps(fields_i.get("solution_steps") or [], ensure_ascii=False),
             orig_rel, status, fields_i.get("confidence") or "medium", needs_review, is_wrong, ai_raw,
             "pending_collected", "pending",
             json.dumps(options, ensure_ascii=False),
             json.dumps(figure_rels, ensure_ascii=False),
             0, 0, sliced, needs_crop, source_rel, orient,
             ans_status, bb_status, ""))
        qid = cur.lastrowid
        if sliced:
            sliced_count += 1
        if orig_rel:
            c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'original')",
                      (qid, orig_rel))
        for frel in figure_rels:
            c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'figure')",
                      (qid, frel))
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        d["recognition_warnings"] = top_warnings if i == 0 else []
        ds.append(d)
    # 整张临时图收尾：没有题再拿它当切题源的，删掉（临时输入不留存）；
    # keep_sources 里的是留给人工框选的（有题没切出来），不删；
    # 裁剪失败的源图同样留给人工框选。
    keep_whole = set(keep_sources or ()) | set(failed_sources)
    for rel in whole_rels:
        if rel in keep_whole:
            continue
        still = c.execute("SELECT COUNT(*) FROM questions WHERE source_image=?", (rel,)).fetchone()[0]
        if not still:
            (UPLOAD_DIR / rel).unlink(missing_ok=True)
    return ds, {"sliced": sliced_count, "failed": failed_count, "duplicates": dup_count,
                "failed_sources": failed_sources}


_DOCX_Q_RE = re.compile(r"^\s*(\d+)\s*[.．、）)]\s*(.*)$")


def _split_docx_questions(paragraphs):
    """Word 按题号切题：行首 '1.' / '1、' / '1）' 开新题，其余段落并进当前题；
    没题号整篇算一道；超过 30 块只取前 30 块。"""
    chunks, cur = [], []
    for p in paragraphs:
        text = (p or "").strip()
        if not text:
            continue
        m = _DOCX_Q_RE.match(text)
        if m:
            if cur:
                chunks.append("\n".join(cur))
            rest = m.group(2).strip()
            cur = [rest] if rest else []
        else:
            cur.append(text)
    if cur:
        chunks.append("\n".join(cur))
    chunks = [c.strip() for c in chunks if c.strip()]
    return chunks[:30]


def _docx_paragraph_images(paragraph, doc):
    """一段里的内嵌图片（w:drawing/a:blip）：按 r:embed 找图片 part，
    返回 [(后缀, bytes)]；没有图片返回 []。Word 的图是印刷配图，
    直接当题目的 figure_images，不经过视觉识别。"""
    out = []
    try:
        blips = paragraph._p.xpath(".//a:blip")
    except Exception:
        return out
    for blip in blips:
        rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
        if not rid:
            continue
        part = doc.part.related_parts.get(rid)
        if part is None:
            continue
        ext = (part.content_type or "").split("/")[-1].lower()
        if ext == "jpeg":
            ext = "jpg"
        if ext not in ("jpg", "png", "gif", "bmp", "webp"):
            ext = "png"
        try:
            out.append((ext, part.blob))
        except Exception:
            continue
    return out


def _split_docx_questions_with_images(doc):
    """Word 按题号切题 + 每块配图：段落按顺序走，行首题号开新块；
    段落里的内嵌图片归到当前块（题目前面的图归到上一块、第一块之前
    的图归第一块）。返回 [(题干文本, [(后缀, 图片 bytes), ...])]，
    最多 30 块；纯文字的块图片列表为空。"""
    chunks, cur, cur_imgs = [], [], []
    for para in doc.paragraphs:
        text = (para.text or "").strip()
        imgs = _docx_paragraph_images(para, doc)
        m = _DOCX_Q_RE.match(text) if text else None
        if m:
            if cur or cur_imgs:
                chunks.append(("\n".join(cur), cur_imgs))
            rest = m.group(2).strip()
            cur = [rest] if rest else []
            cur_imgs = list(imgs)
        else:
            if text:
                cur.append(text)
            cur_imgs.extend(imgs)
    if cur or cur_imgs:
        chunks.append(("\n".join(cur), cur_imgs))
    chunks = [(t.strip(), im) for t, im in chunks if t.strip() or im]
    return chunks[:30]


def _slice_entry_fields(region):
    """切题区域转草稿字段：两步录入第一步只切题、不识别文字——题目文本/
    孩子答案/正确答案都留空，第二步单题识别再填；is_wrong 留空（待判断，
    还没判对错，等第二步识别再定）。"""
    return {"question_text": "", "student_answer": "", "correct_answer": "",
            "is_wrong": None, "confidence": "medium", "needs_review": False,
            "bbox": (region or {}).get("bbox"),
            "bbox_status": (region or {}).get("bbox_status") or "uncertain",
            "answer_status": "uncertain", "options": [], "figure_images": []}


def _slice_regions_to_entries(regions, rel, ai_raw, src_abs):
    """切题结果转草稿条目：有 bbox 的区域一条 entry；没 bbox 的不建条目、
    只计数（不建空卡片、不建空题行，调用方留整张图给人工框选）。
    返回 (entries, failed_count)。"""
    entries = []
    failed = 0
    for r in _dedup_regions(regions or []):
        if not (r or {}).get("bbox"):
            failed += 1
            continue
        entries.append((_slice_entry_fields(r), rel, ai_raw, src_abs))
    return entries, failed


def _with_analysis_block(d):
    """给返回行补 correctness 四态 + analysis 一块（确认页直接照这个显示/改）；
    识别失败的行没有分析，correctness 记空（未知，不谎称没做）。"""
    if d.get("recognition_status") == "failed":
        d["correctness"] = ""
        d["analysis"] = {"error_type": "", "error_type_secondary": "", "error_reason": "",
                         "knowledge_points": [], "solution_steps": [],
                         "explanation": "", "topic_knowledge_points": [],
                         "figure_text": ""}
    else:
        d["correctness"] = _correctness_of(d.get("student_answer") or "",
                                           d.get("is_wrong"))
        d["analysis"] = {"error_type": d.get("error_type") or "",
                         "error_type_secondary": d.get("error_type_secondary") or "",
                         "error_reason": d.get("error_reason") or "",
                         "knowledge_points": d.get("knowledge_points") or [],
                         "solution_steps": d.get("solution_steps") or [],
                         "explanation": d.get("explanation") or "",
                         "topic_knowledge_points": d.get("topic_knowledge_points") or [],
                         "figure_text": d.get("figure_text") or ""}
    return d


def _direct_entry_save_image(profile, raw, ext=".jpg"):
    """直接录入两条线共用的落盘：只支持图片；原图按上传格式原样保存
    （2026-12-04 去压缩），不切图、不摆正、不做其他预处理。
    ext 按上传文件名取（.jpg/.png/.webp，.jpeg 归一成 .jpg）。
    返回 (sub, name, rel, orient_status)。"""
    sub = UPLOAD_DIR / str(profile)
    sub.mkdir(exist_ok=True)
    ext = (ext or ".jpg").lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext not in (".jpg", ".png", ".webp"):
        ext = ".jpg"
    name = f"{uuid.uuid4().hex}{ext}"
    tmp = sub / f"tmp-{name}"
    tmp.write_bytes(raw)
    orient_status = "ok" if _store_original_image(tmp, sub / name) else "unknown"
    tmp.unlink(missing_ok=True)
    return sub, name, f"{profile}/{name}", orient_status


def _decode_upload_image(raw, filename):
    """上传图片解码（2026-12-05 修确认即回退 bug 的根因之一）：
    iPhone 相册照片默认 HEIC（IMG_xxxx.HEIC），旧校验只认 JPG/PNG/WebP，
    直接 400，前端报错又写进隐藏区，用户只看到“点了确认、立马回原界面”。
    HEIC 在这里转成 JPEG 再走原有流程（只转格式、不压缩裁剪，原图仍直传 AI）；
    转不了（没装 pillow-heif 等）才报 400，并明说去 iPhone 设置里改“最兼容”。
    返回 (bytes, ext)，ext 是转码后的实际后缀。"""
    fn = (filename or "").lower()
    if fn.endswith((".heic", ".heif")):
        try:
            from pillow_heif import register_heif_opener
            register_heif_opener()
            img = Image.open(io.BytesIO(raw)).convert("RGB")
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=92)
            return buf.getvalue(), ".jpg"
        except Exception:
            raise HTTPException(400, "这张是 HEIC 格式照片，转码失败：请在 iPhone 设置 → 相机 → 格式里选“最兼容”，再重拍一张 JPG 传")
    return raw, os.path.splitext(fn)[1]


def _insert_single_draft(c, profile, subject, rel, orientation_status="ok",
                         store_as_source=False):
    """单题直传建卡（直接识别兜底用）：一张图就是一道题，整张图直接当
    单题原图存 original_image（original_sliced=1、不待人工切题），文本留空
    等单题识别立刻填。返回新行 dict。
    store_as_source=True（整页录入用）：整页图只当来源图存 source_image
    （去重锚点），original_image 留空、original_sliced=0，不拿整页图冒充
    单题原图；题目自己的配图另裁、另存 figure_images。
    建卡瞬间答案还是空的，先按“答案为空→uncertain”记（卡上提示填答案）；
    识别写回（_apply_recognize_result）会按 AI 实际给的答案重算——给了
    答案就不标 uncertain（2026-12-06 修误报）。识别失败留卡时答案仍空，
    uncertain 保留，提示家长手填，不要改成 confident。"""
    orig_rel = "" if store_as_source else rel
    sliced = 0 if store_as_source else 1
    source_rel = rel if store_as_source else ""
    cur = c.execute(
        """INSERT INTO questions (profile_id, subject, question_text,
             student_answer, correct_answer, original_image, recognition_status,
             confidence, needs_review, is_wrong, ai_raw_json,
             collection_status, analysis_status, options, figure_images,
             muse_reviewed, parent_reviewed, original_sliced, needs_manual_crop,
             source_image, orientation_status, answer_status, bbox_status,
             confirmed_answer)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (profile, subject, "", "", "", orig_rel, "draft", "medium", 1, None, "",
         "pending_collected", "pending", "[]", "[]", 0, 0, sliced, 0, source_rel,
         orientation_status, "uncertain", "ok", ""))
    qid = cur.lastrowid
    if rel and not store_as_source:
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'original')",
                  (qid, rel))
    return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


def _correctness_of(sa, is_wrong=None):
    """判题四态：没写答案=没做（not_done，不算做错）；有答案时只认 AI 的
    is_wrong（True=wrong，False=correct）；AI 没给 is_wrong 就是
    unknown（待判断），程序不按答案字符串比对、不猜。"""
    if not (sa or "").strip():
        return "not_done"
    if is_wrong is None:
        return "unknown"
    return "wrong" if _tri_bool(is_wrong) else "correct"


def _apply_recognize_result(c, q, res, ai_raw, prof):
    """单题识别结果写回（/recognize、上传直传、直接录入两条线共用）：
    题干（只认印的字）、孩子答案、正确答案、判对错（只认 AI 返回的 is_wrong，
    没给就是待判断；没写答案=没做，不算做错）、错因分析（主错因从当前分类清单里选、次错因清单里和主错因不同的另一类、错因文字）、知识点（只留能匹配
    上标准库的名字，1 主最多 2 辅）、正确解题步骤（最多 3 步）。只改文本，
    不动原图文件。返回更新后的行 dict（含 correctness 四态、analysis
    一块：主/次错因、错因文字、知识点、步骤，确认页直接照这个显示/改）。"""
    sa = str(res.get("student_answer") or "")
    ca = str(res.get("correct_answer") or "")
    qtext = _scrub_handwriting_leak(str(res.get("question_text") or ""), sa)
    opts = [_scrub_handwriting_leak(str(o), sa)
            for o in (res.get("options") or []) if str(o).strip()]
    opts = llm_mod._normalize_options(opts)
    is_wrong = _tri_bool(res.get("is_wrong"))  # 只认 AI 的判；没给就是 None（待判断）
    err_reason = str(res.get("error_reason") or "").strip()
    # 错因以库里分类为准：清单里的直接用，不在清单里的尽量映射最接近的
    # （旧类名按关键词映射到新类），映射不了归待判断，error_reason 原文保留。
    et = _resolve_ai_error_type(c, res.get("error_type"), err_reason)
    et2 = _resolve_ai_error_type_secondary(c, res.get("error_type_secondary"), et)
    steps = [str(s).strip() for s in (res.get("solution_steps") or [])
             if str(s).strip()][:3]
    err_reason = str(res.get("error_reason") or "").strip()
    kp_names = []
    for name in (res.get("knowledge_points") or []):
        kid = _match_kp_id(c, q["subject"] or "", name, grade=prof["grade"])
        if kid:
            kname = c.execute(
                "SELECT name FROM knowledge_points WHERE id=?", (kid,)).fetchone()["name"]
            if kname not in kp_names:
                kp_names.append(kname)
        if len(kp_names) >= 3:
            break
    ans_status = res.get("answer_status") \
        if res.get("answer_status") in ("confident", "uncertain", "not_applicable") \
        else ("confident" if ca.strip() else "uncertain")
    if not sa.strip():
        ans_status = "not_applicable"  # 没写答案=没做，答案状态不谎称确定
    # 新字段（2026-12-05 整页 # 格式）：题目解析、题目知识点、配图文字原样存；
    # topic_knowledge_points 不走知识库匹配（和 knowledge_points 的库匹配不同）。
    # 卡号（2026-12-05 11:43 新提示词：#卡号 是每张卡第一个字段）：AI 给的原样存，
    # 没有就是空；同一卡号的纠正卡去重在 llm 层已做，这里只写最终那张。
    explanation = str(res.get("explanation") or "").strip()
    topic_kps = llm_mod._split_kp_text(res.get("topic_knowledge_points"))
    figure_text = str(res.get("figure_text") or "").strip()
    card_no = str(res.get("card_no") or "").strip()
    needs_review = 0 if (qtext.strip() and ca.strip()) else 1
    qid = q["id"]
    c.execute(
        """UPDATE questions SET question_text=?, student_answer=?, correct_answer=?,
             options=?, error_reason=?, error_type=?, error_type_secondary=?,
             knowledge_points=?, solution_steps=?,
             ai_error_type=?, ai_knowledge_points=?, is_wrong=?,
             explanation=?, topic_knowledge_points=?, figure_text=?,
             card_no=?,
             recognition_status='draft', needs_review=?, ai_raw_json=?,
             answer_status=?, updated_at=datetime('now','localtime') WHERE id=?""",
        (qtext, sa, ca, json.dumps(opts, ensure_ascii=False),
         err_reason, et, et2, json.dumps(kp_names, ensure_ascii=False),
         json.dumps(steps, ensure_ascii=False),
         et, json.dumps(kp_names, ensure_ascii=False), is_wrong,
         explanation, json.dumps(topic_kps, ensure_ascii=False), figure_text,
         card_no or (q["card_no"] if "card_no" in q.keys() else ""),  # 单题重识别没给卡号时不清空已有卡号
         needs_review, ai_raw, ans_status, qid))
    _sync_question_kps(c, qid)
    d = _attach_kp_links(c, row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()))
    d["recognition_warnings"] = []
    d["correctness"] = _correctness_of(sa, res.get("is_wrong"))
    d["analysis"] = {"error_type": et, "error_type_secondary": et2,
                     "error_reason": err_reason, "knowledge_points": kp_names,
                     "solution_steps": steps, "explanation": explanation,
                     "topic_knowledge_points": topic_kps,
                     "figure_text": figure_text}
    return d


def _mark_draft_failed(c, qid, warning):
    """识别失败只标 failed 留卡（不删图、不建空题），卡上可重试识别或手动填。"""
    c.execute(
        """UPDATE questions SET recognition_status='failed', needs_review=1,
             ai_raw_json=?, updated_at=datetime('now','localtime') WHERE id=?""",
        (warning, qid))
    d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    d["recognition_warnings"] = [warning]
    return d


async def _recognize_single_upload(path_str, qid, prof, cfg):
    """上传直传的单题识别：调 recognize key 认这张单题图，成功写回、失败只标
    failed 留卡。返回 (row_dict, warning_or_None)。"""
    with conn() as c:
        q = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        cands = [name for _, name in _kp_candidates(c, q["subject"] or "", prof["grade"])]
        err_types = _error_types(c)
    try:
        res = await llm_mod.vision_recognize_card(
            path_str, subject=q["subject"] or "", grade=prof["grade"],
            config=cfg, candidate_kps=cands, error_types=err_types)
        ai_raw = res.pop("ai_raw_json", "")
    except Exception as e:
        msg = str(e)
        if "超时" in msg:
            warning = "单题识别超时，请点“重试识别”，不要重新拍（55 秒内没认完）"
        elif "限流 429" in msg:
            warning = f"GLM 限流了（429），等一两分钟再点“重试识别”，不要连点（{msg}）"
        else:
            warning = f"单题识别失败：{msg}，请手动填写"
        with conn() as c:
            return _mark_draft_failed(c, qid, warning), warning
    with conn() as c:
        return _apply_recognize_result(c, q, res, ai_raw, prof), None


@app.post("/api/questions/upload")
async def upload_question(profile: int = Form(...), subject: str = Form("数学"),
                          file: UploadFile = File(...)):
    """拍照 / PDF / Word 上传：两步录入（2026-12-03 Tristan 定，恢复切图）。
    图片：落盘压缩后先 AI 切题（slice key，设置页家长改好的任务说明直接
    生效）→一题一卡、卡内直接预览切片→卡上“识别错题”再填文本，家长确认
    后正式录入。切不出来的区域不建空卡，整张图留在 manual_crop_sources
    里给人工框选（框选走 /crop-new 出卡）；切题调用本身失败（超时/限流/
    没 Key）走单题直接识别兜底：整张图当一道题建卡再识别，识别失败也留卡，
    不让用户卡死。
    PDF：每页渲染成一张图，按页直接识别，一页一道题（最多 10 页）。
    Word：按题号切文本直接成草稿（本来就不走切题），卡上走文本识别。
    上传前用户自己把图转正，这里不自动摆正。"""
    with conn() as c:
        prof = get_profile(c, profile)
    allowed = profile_subjects(prof)
    if subject not in allowed:
        raise HTTPException(400, f"科目不在该孩子学科范围：{subject}，可选 {','.join(allowed)}")
    filename = (file.filename or "").lower()
    if filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        kind = "image"
    elif filename.endswith(".pdf"):
        kind = "pdf"
    elif filename.endswith(".docx"):
        kind = "docx"
    elif filename.endswith(".doc"):
        raise HTTPException(400, "只支持 .docx，不支持旧版 .doc，请另存为 .docx 再传")
    else:
        raise HTTPException(400, "只支持 JPG/PNG/WebP/HEIC 图片、PDF、Word（.docx）")
    raw = await file.read()
    limit = 10 * 1024 * 1024 if kind == "pdf" else 5 * 1024 * 1024
    if len(raw) > limit:
        raise HTTPException(400, f"文件超过 {limit // (1024 * 1024)}MB")
    if kind == "image":
        raw, _fext = _decode_upload_image(raw, filename)
    sub = UPLOAD_DIR / str(profile)
    sub.mkdir(exist_ok=True)
    cfg = settings.get_llm_config()
    # 方向初始状态：PDF/Word 默认 ok（渲染页没有相机旋转）；图片看 EXIF，
    # 有 EXIF='ok'，没 EXIF='unknown'（方向待确认），下面图片分支里再定。
    orient_status = "ok"
    if kind == "docx":
        if _DocxDocument is None:
            raise HTTPException(502, "服务器没装 python-docx，Word 上传暂不可用")
        try:
            doc = _DocxDocument(io.BytesIO(raw))
        except Exception as e:
            raise HTTPException(400, f"Word 文件打不开：{e}")
        entries = []
        for ch, imgs in _split_docx_questions_with_images(doc):
            fig_rels = []
            for ext, blob in imgs:
                fname = f"{uuid.uuid4().hex}-fig.{ext}"
                (sub / fname).write_bytes(blob)
                fig_rels.append(f"{profile}/{fname}")
            entries.append(({"question_text": ch, "student_answer": "",
                             "confidence": "medium", "needs_review": True,
                             "is_wrong": None, "figure_images": fig_rels}, "", "", None))
        if not entries:
            return {"questions": [], "recognition_status": "failed",
                    "recognition_warnings": ["Word 里没有识别出题目，请手动填写"],
                    "message": "Word 里没有识别出题目，请手动填写",
                    "original_image": "", "sliced_count": 0, "sliced_failed": 0,
                    "duplicates": 0, "manual_crop_sources": []}
        with conn() as c:
            ds, stats = _save_draft_rows(c, profile, subject, allowed, entries, "draft",
                                         [], orientation_status=orient_status)
        return {"questions": ds, **(ds[0] if ds else {}),
                "sliced_count": stats["sliced"], "sliced_failed": stats["failed"],
                "duplicates": stats["duplicates"], "manual_crop_sources": [],
                "recognition_status": "draft" if ds else "failed",
                "recognition_warnings": [],
                "message": "" if ds else "没有识别出题目，请手动填写"}
    drafts = []
    warnings = []
    failed_count = 0
    manual_crop_sources = []
    dup_total = 0
    if kind == "pdf":
        if pymupdf is None:
            raise HTTPException(502, "服务器没装 PyMuPDF，PDF 上传暂不可用")
        try:
            doc = pymupdf.open(stream=raw, filetype="pdf")
        except Exception as e:
            raise HTTPException(400, f"PDF 文件打不开：{e}")
        total_pages = len(doc)
        if total_pages == 0:
            raise HTTPException(400, "PDF 里没有页面")
        if total_pages > 10:
            warnings.append(f"PDF 共 {total_pages} 页，只识别前 10 页")
        pages = [(i, page) for i, page in enumerate(doc) if i < 10]

        async def _recognize_page(i, page):
            pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
            name = f"{uuid.uuid4().hex}-p{i+1}.png"
            (sub / name).write_bytes(pix.tobytes("png"))
            rel = f"{profile}/{name}"
            with conn() as c:
                q = _insert_single_draft(c, profile, subject, rel, orient_status)
            return await _recognize_single_upload(str(sub / name), q["id"], prof, cfg)

        # 多页 PDF 逐页串行认要等 N 次视觉调用（10 页常超 150 秒预算而 504）：
        # 两路并行认（上限 2，再多撞 GLM 限流 429；服务端有退避重试），
        # gather 保序，drafts 顺序和页码一致。
        sem = asyncio.Semaphore(2)

        async def _guarded(i, page):
            async with sem:
                return await _recognize_page(i, page)

        for i, (d, w) in enumerate(await asyncio.gather(
                *[_guarded(i, page) for i, page in pages])):
            drafts.append(d)
            if w:
                failed_count += 1
                warnings.append(f"第 {i+1} 页：{w}")
    else:
        # 图片：原样落盘（2026-12-04 去压缩）→AI 切题一题一卡；切题调用本身
        # 失败走单题直接识别兜底（整张图当一道题），切出 0 道留整张图人工框选。
        # 方向只看 EXIF 有没有（有='ok'，没有='unknown' 方向待确认），
        # 不按 EXIF 转正、不自动摆正，歪了等审核页人工旋转。
        sub, name, rel, orient_status = _direct_entry_save_image(
            profile, raw, _fext)
        large_warning = _large_image_warning(len(raw))
        if large_warning:
            warnings.append(large_warning)
        # 重复上传允许（2026-12-05 Tristan 定）：不再查重拦截，照常切题建卡。
        try:
            slice_res = await llm_mod.vision_slice_regions(str(sub / name), config=cfg)
        except Exception:
            slice_res = None
        if slice_res is None:
            # 兜底：切题调不通（超时/限流/没 Key），整张图当一道题直接识别。
            with conn() as c:
                q = _insert_single_draft(c, profile, subject, rel, orient_status)
            d, w = await _recognize_single_upload(str(sub / name), q["id"], prof, cfg)
            drafts.append(d)
            if w:
                failed_count += 1
                warnings.append(w)
        else:
            regions = slice_res.get("regions") or []
            entries, no_bbox = _slice_regions_to_entries(
                regions, rel, slice_res.get("ai_raw_json") or "", str(sub / name))
            keep = [rel] if (no_bbox or not entries) else []
            with conn() as c:
                ds, stats = _save_draft_rows(
                    c, profile, subject, allowed, entries, "draft",
                    slice_res.get("recognition_warnings") or [],
                    orientation_status=orient_status, keep_sources=keep)
            drafts.extend(ds)
            dup_total = stats["duplicates"]
            failed_count += no_bbox + stats["failed"]
            warnings.extend(slice_res.get("recognition_warnings") or [])
            manual_crop_sources = list(stats.get("failed_sources") or [])
            if no_bbox and rel not in manual_crop_sources:
                manual_crop_sources.append(rel)
            if not ds and not dup_total and not manual_crop_sources:
                # 一道也没切出来（regions 为空）：留整张图给人工框选。
                manual_crop_sources = [rel]
    # 顶层保留第一道题的字段（旧调用方直接读 id/recognition_status 不变），
    # 再加 questions 数组；sliced_count 是切出的卡片数（兜底直认时是建卡数），
    # manual_crop_sources 是切不出来留给人工框选的整张图（框选走 /crop-new）。
    message = warnings[0] if warnings else ""
    return {"questions": drafts, **(drafts[0] if drafts else {}),
            "sliced_count": len(drafts), "sliced_failed": failed_count,
            "duplicates": dup_total, "manual_crop_sources": manual_crop_sources,
            "recognition_status": drafts[0]["recognition_status"] if drafts else "failed",
            "recognition_warnings": warnings,
            "message": message}



@app.post("/api/questions/direct-entry")
async def direct_entry_question(profile: int = Form(...), subject: str = Form("数学"),
                                file: UploadFile = File(...), _user=Depends(current_user)):
    """直接录入（单题，2026-12-03 Tristan 定）：上传一张单题图片，AI 直接读图
    （recognize key，_recognize_single_upload → vision_recognize_card →
    _apply_recognize_result），一次返回/入库：题目文本（题干+选项）、孩子答案、
    判对错（对/错/没做/待判断）、正确答案、错因分析（主+次错因、错因文字）、知识点
    （1 主最多 2 辅）、正确解题步骤（最多 3 步）。
    不切图、不预处理图片、不人工框选；一张图就是一道题。
    录入后进待确认（recognition_status='draft'、collection_status=
    'pending_collected'），不直接进错题库；家长确认（/confirm，可改错因/
    知识点/步骤）后才正式入库进复习。识别失败也返回 200 +
    recognition_status='failed' 留卡（卡上可点“识别错题”重试或手动填），
    不建空题。不建分析任务：分析已随识别同步入库，确认时才建任务、Worker
    只补空字段。"""
    with conn() as c:
        prof = get_profile(c, profile)
    if subject not in profile_subjects(prof):
        raise HTTPException(400, f"科目不在该孩子学科范围：{subject}，可选 {','.join(profile_subjects(prof))}")
    filename = (file.filename or "").lower()
    if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        raise HTTPException(400, "直接录入只支持 JPG/PNG/WebP/HEIC 图片")
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "文件超过 5MB")
    raw, _ext = _decode_upload_image(raw, filename)
    sub, name, rel, orient_status = _direct_entry_save_image(
        profile, raw, _ext)
    large_warning = _large_image_warning(len(raw))
    # 重复上传允许（2026-12-05 Tristan 定）：不再查重拦截，照常识别建卡。
    cfg = settings.get_llm_config()
    with conn() as c:
        q = _insert_single_draft(c, profile, subject, rel, orient_status)
    d, w = await _recognize_single_upload(str(sub / name), q["id"], prof, cfg)
    d = _with_analysis_block(d)
    rec_warnings = ([w] if w else []) + ([large_warning] if large_warning else [])
    return {"questions": [d], **d, "duplicates": 0,
            "recognition_status": d["recognition_status"],
            "recognition_warnings": rec_warnings,
            "message": w or large_warning}


async def _paper_recognize_and_insert(prof, profile, subject, sub, name, rel,
                                      orient_status="ok", large_warning=None):
    """整页识别 + 插草稿（同步 paper-entry 和后台 paper_jobs 共用）：
    调 vision_recognize_paper 认整页（最多 50 道），认出的题逐道插草稿、
    题目自己的配图按 figure_bbox 另裁另存（只为卡片里显示配图，识别时
    传的是原图、不动图）。分工（2026-12-04 23:53 Tristan 定）：系统只把
    AI 认出来的信息归类进卡，不再每道建分析任务补字段、不补步骤——AI 给
    什么就原样归类，缺的留空。
    成功返回 (rows, warnings, 'draft')；失败只留一张 failed 卡
    （整页图在，卡上可点“识别错题”重试或手动填），返回 ([failed], [warning], 'failed')。
    prof 是档案 dict；sub/name 是落盘后的整页图路径（sub/name），rel 是库内相对路径。"""
    cfg = settings.get_llm_config()
    with conn() as c:
        cands = [n for _, n in _kp_candidates(c, subject, prof["grade"])]
        err_types = _error_types(c)
    try:
        res = await llm_mod.vision_recognize_paper(
            str(sub / name), subject=subject, grade=prof["grade"],
            config=cfg, candidate_kps=cands, error_types=err_types)
        ai_raw = res.pop("ai_raw_json", "")
        warnings = res.get("recognition_warnings") or []
    except Exception as e:
        msg = str(e)
        if "超时" in msg:
            warning = "整页识别超时，请点“重试识别”，不要重新拍（150 秒内没认完）"
        elif "限流 429" in msg:
            warning = f"GLM 限流了（429），等一两分钟再点“重试识别”，不要连点（{msg}）"
        else:
            warning = f"整页识别失败：{msg}，请手动填写"
        with conn() as c:
            q = _insert_single_draft(c, profile, subject, rel, orient_status)
            d = _mark_draft_failed(c, q["id"], warning)
        d = _with_analysis_block(d)
        return [d], [warning] + ([large_warning] if large_warning else []), "failed"
    rows = []
    with conn() as c:
        for item in res["questions"]:
            _d = _insert_paper_card(c, prof, profile, subject, sub, name,
                                    rel, orient_status, item, ai_raw)
            if _d is not None:  # 题干是总结段的坏卡不插
                rows.append(_d)
    asyncio.create_task(_ai_worker_kick())
    if large_warning:
        warnings.append(large_warning)
    return rows, warnings, "draft"


def _insert_paper_card(c, prof, profile, subject, sub, name, rel, orient_status,
                       item, ai_raw):
    """整页识别出一道题就插一道草稿（同步和流式共用）：题目自己的配图按
    figure_bbox 另裁另存（只为卡片里显示配图，识别时传的是原图、不动图）。
    AI 给的题目、答案、批复、错因、知识点原样归类进卡，缺的留空，不建分析
    任务补字段、不补步骤（2026-12-04 23:53 Tristan 定分工）。
    题干是总结/统计段的坏卡不插（返回 None，调用方跳过；解析漏网的最后一道
    防线，见 llm.is_summary_text）。
    返回更新后的行 dict。"""
    # 整页图不存作原图（original_image 留空）；题目自己的配图按 figure_bbox
    # 另裁、存 figure_images，没有配图/截不出来就不建图；
    # AI 给的题目、答案、批复、错因、知识点原样归类进卡，缺的留空，
    # 不建分析任务补字段、不补步骤（2026-12-04 23:53 Tristan 定分工）。
    if llm_mod.is_summary_text((item or {}).get("question_text") or ""):
        return None
    q = _insert_single_draft(c, profile, subject, rel, orient_status,
                             store_as_source=True)
    d = _apply_recognize_result(c, q, item, ai_raw, prof)
    # 整页视觉一次已给齐错因/知识点/解析，不再有后台分析任务要等：
    # analysis_status 直接记 success——否则 _insert_single_draft 留下的
    # 'pending' 会让卡上一直显示“AI 分析中：稍后自动补上”，而整页识别
    # 路径根本不建 analysis 任务，永远等不到（2026-12-05 真机实测）。
    # 只改整页路径：单题上传/重识别路径仍走确认时建任务的老流程不动。
    c.execute("UPDATE questions SET analysis_status='success' WHERE id=?", (q["id"],))
    d["analysis_status"] = "success"
    # 题目自己的配图按 AI 给的区域从整页图截出来存 figure_images
    # （一道题可多张配图：figure_bboxes 有多个框就逐个裁，都存进列表）。
    _fig_boxes = list(item.get("figure_bboxes") or [])
    if not _fig_boxes and item.get("figure_bbox"):
        _fig_boxes = [item["figure_bbox"]]
    _fig_rels = []
    for _fig in _fig_boxes[:5]:
        fig_dst = sub / f"{uuid.uuid4().hex}-fig.jpg"
        fig_path = _crop_region(sub / name, _fig, fig_dst)
        if fig_path is None:
            continue
        frel = f"{profile}/{fig_path.name}"
        _fig_rels.append(frel)
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) "
                  "VALUES (?,?,'figure')", (q["id"], frel))
    if _fig_rels:
        c.execute("UPDATE questions SET figure_images=? WHERE id=?",
                  (json.dumps(_fig_rels, ensure_ascii=False), q["id"]))
        d["figure_images"] = _fig_rels
    return d


async def _paper_recognize_and_insert_stream(prof, profile, subject, sub, name, rel,
                                             orient_status="ok", large_warning=None,
                                             on_progress=None):
    """整页识别流式版（2026-12-05 20:06 Tristan 定：流式回显）：边认边插草稿，
    每出一张卡就调 on_progress([已插的 id 列表])，Worker 据此回写 paper_jobs，
    前端轮询能看到已出的卡、不用等全量。同一卡号的纠正卡更新已插的那行，
    不新建（以后一张为准）。
    失败且一张都没出时走老路（只留一张 failed 卡）；中途失败且已出卡时保留
    已出的卡 + 警告，返回 ('draft')——不丢已出的卡。
    流建不起来（提供商不支持 stream 等）且一张都没出时，退回非流式全量识别。
    成功返回 (rows, warnings, 'draft')；失败返回 ([failed], [warning], 'failed')。"""
    cfg = settings.get_llm_config()
    with conn() as c:
        cands = [n for _, n in _kp_candidates(c, subject, prof["grade"])]
        err_types = _error_types(c)
    rows = []
    seen_no = {}  # card_no -> rows 里的下标（纠正卡更新用）
    ai_raw = ""
    warnings = []
    try:
        async for kind, payload in llm_mod.vision_recognize_paper_stream(
                str(sub / name), subject=subject, grade=prof["grade"],
                config=cfg, candidate_kps=cands, error_types=err_types):
            if kind == "done":
                warnings = payload.get("recognition_warnings") or []
                ai_raw = payload.get("ai_raw_json") or ""
                continue
            item = payload
            no = (item.get("card_no") or "").strip()
            if llm_mod.is_summary_text((item or {}).get("question_text") or ""):
                continue  # 题干是总结/统计段的坏卡不入库（含纠正卡分支）
            with conn() as c:
                if no and no in seen_no:
                    # 纠正卡：更新已插的那行（文字字段重写），不新建、不重裁配图
                    qid = rows[seen_no[no]]["id"]
                    q = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
                    d = _apply_recognize_result(c, q, item, ai_raw, prof)
                    c.execute("UPDATE questions SET analysis_status='success' WHERE id=?", (qid,))
                    d["analysis_status"] = "success"
                    rows[seen_no[no]] = d
                else:
                    d = _insert_paper_card(c, prof, profile, subject, sub, name,
                                           rel, orient_status, item, ai_raw)
                    if no:
                        seen_no[no] = len(rows)
                    rows.append(d)
            if on_progress:
                await on_progress([r["id"] for r in rows])
    except Exception as e:
        if not rows:
            # 一张都没出：流建不起来也可能是提供商不支持 stream，退回非流式
            try:
                return await _paper_recognize_and_insert(
                    prof, profile, subject, sub, name, rel, orient_status, large_warning)
            except Exception:
                pass
            msg = str(e)
            if "超时" in msg:
                warning = "整页识别超时，请点“重试识别”，不要重新拍（150 秒内没认完）"
            elif "限流 429" in msg:
                warning = f"GLM 限流了（429），等一两分钟再点“重试识别”，不要连点（{msg}）"
            else:
                warning = f"整页识别失败：{msg}，请手动填写"
            with conn() as c:
                q = _insert_single_draft(c, profile, subject, rel, orient_status)
                d = _mark_draft_failed(c, q["id"], warning)
            d = _with_analysis_block(d)
            return [d], [warning] + ([large_warning] if large_warning else []), "failed"
        warnings = warnings + [f"识别中途失败（{e}），已出 {len(rows)} 张卡，请核对后手动补剩下的"]
    if ai_raw:
        # 流式插卡时 ai_raw 还没全，收尾统一补成完整原文
        with conn() as c:
            for r in rows:
                c.execute("UPDATE questions SET ai_raw_json=? WHERE id=?", (ai_raw, r["id"]))
    asyncio.create_task(_ai_worker_kick())
    if large_warning:
        warnings.append(large_warning)
    return rows, warnings, "draft"


@app.post("/api/questions/paper-entry")
async def paper_entry_question(profile: int = Form(...), subject: str = Form("数学"),
                               file: UploadFile = File(...), _user=Depends(current_user)):
    """试卷录入（整页，2026-12-03 Tristan 定，第二个接口）：上传一张整页试卷图，
    AI 直接读整页（paper key，vision_recognize_paper），一次认出里面所有题目，
    最多 50 道（超了只取前 50 道并明说，不静默截断），识别出几道就录几道。
    同步接口：前端手机端已改走 /api/questions/paper-entry-async（先传图、
    后台认、轮询拿结果），这个同步口子留给桌面端/测试/兼容——整页识别
    最长 150 秒，手机浏览器 60 秒没数据就断连，不要在手机上直接调它。
    视觉一次给全：题目文本、孩子答案、判对错、正确答案、题目自己的配图区域、
    错因和知识点（只在答错时给）；不补步骤。AI 给什么就原样归类进卡，缺的留空。不切图、不预处理图片、不人工框选；整页图不存作原图
    （original_image 留空、卡片里不显示整页图，核对靠识别出的文本，不靠图），
    只记 source_image 作来源记录；题目自己的配图按 AI 给的 figure_bbox 从整页图
    里截出来存 figure_images，没有配图/截不出来就不建图、不拿整页图冒充。
    每道进待确认（recognition_status='draft'、collection_status=
    'pending_collected'），家长逐道确认后才正式入库。整页识别失败也返回 200：
    只留一张 failed 卡（整页图在，卡上可点“识别错题”重试或手动填——没有识别出
    任何文本，图是唯一参照，这是唯一留整页图的地方），不建空题；
    重传同一张图会再认一次、再建一套卡（2026-12-05 Tristan 定：重复只提醒、不拦截）。"""
    with conn() as c:
        prof = get_profile(c, profile)
    if subject not in profile_subjects(prof):
        raise HTTPException(400, f"科目不在该孩子学科范围：{subject}，可选 {','.join(profile_subjects(prof))}")
    filename = (file.filename or "").lower()
    if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        raise HTTPException(400, "试卷录入只支持 JPG/PNG/WebP/HEIC 图片")
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "文件超过 5MB")
    raw, _ext = _decode_upload_image(raw, filename)
    sub, name, rel, orient_status = _direct_entry_save_image(
        profile, raw, _ext)
    large_warning = _large_image_warning(len(raw))
    # 重复上传允许（2026-12-05 Tristan 定）：不再查重拦截，照常识别建卡。
    rows, warnings, status = await _paper_recognize_and_insert(
        prof, profile, subject, sub, name, rel, orient_status, large_warning)
    if status == "failed":
        return {"questions": rows, **rows[0], "recognized_count": 0, "sliced_count": 0,
                "duplicates": 0, "manual_crop_sources": [],
                "recognition_status": "failed",
                "recognition_warnings": warnings,
                "message": warnings[0] if warnings else ""}
    return {"questions": rows, **rows[0], "recognized_count": len(rows),
            "sliced_count": 0, "duplicates": 0, "manual_crop_sources": [],
            "recognition_status": "draft",
            "recognition_warnings": warnings,
            "message": warnings[0] if warnings else ""}


@app.post("/api/questions/paper-entry-async")
async def paper_entry_async(profile: int = Form(...), subject: str = Form("数学"),
                            file: UploadFile = File(...), _user=Depends(current_user)):
    """整页录入（异步，2026-12-04：修 iPhone 上传 Load failed）：
    整页识别最长 150 秒，同步等结果时手机浏览器 60 秒没收到数据就断连
    （Safari 报 Load failed）、反代默认 60 秒也断——同步接口在手机上
    根本走不完。改成：这一步只收图、落盘、建 paper_jobs 任务，
    秒回 job_id；Worker 在后台认（_process_paper_jobs_once），前端拿
    job_id 轮询 /api/questions/paper-entry-status，认完自动出现。
    重复上传允许（2026-12-05 Tristan 定）：同一张图再传也建新任务、再建一套卡，
    只在总览里提醒重复；失败时 Worker 只留一张 failed 卡，
    状态接口回 failed，前端刷新后卡上可点“重试识别”。"""
    with conn() as c:
        prof = get_profile(c, profile)
    if subject not in profile_subjects(prof):
        raise HTTPException(400, f"科目不在该孩子学科范围：{subject}，可选 {','.join(profile_subjects(prof))}")
    filename = (file.filename or "").lower()
    if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        raise HTTPException(400, "试卷录入只支持 JPG/PNG/WebP/HEIC 图片")
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "文件超过 5MB")
    raw, _ext = _decode_upload_image(raw, filename)
    sub, name, rel, orient_status = _direct_entry_save_image(
        profile, raw, _ext)
    # 重复上传允许（2026-12-05 Tristan 定）：不再查重拦截，照常建任务。
    with conn() as c:
        cur = c.execute("INSERT INTO paper_jobs (profile_id, subject, image_rel, orientation_status) "
                        "VALUES (?,?,?,?)", (profile, subject, rel, orient_status))
        job_id = cur.lastrowid
    asyncio.create_task(_ai_worker_kick())
    return {"job_id": job_id, "status": "pending", "questions": [],
            "recognized_count": 0, "duplicates": 0,
            "recognition_warnings": [], "message": "已上传，后台识别中，识别完自动出现"}


@app.get("/api/questions/paper-entry-status")
async def paper_entry_status(job_id: int = Query(...), _user=Depends(current_user)):
    """整页异步识别的轮询接口：拿 job_id 查 paper_jobs 状态。
    pending/processing=还在认（前端继续轮询），success=认完（questions 里是
    新插的草稿卡），failed=认失败（message 是原因，失败卡已留在题表里，
    刷新后卡上可点“重试识别”）。"""
    with conn() as c:
        row = c.execute("SELECT * FROM paper_jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise HTTPException(404, "识别任务不存在")
    job = dict(row)
    qids = json.loads(job["question_ids"] or "[]")
    questions = []
    if qids:
        with conn() as c:
            for qid in qids:
                r = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
                if r:
                    questions.append(_with_analysis_block(row2dict(r)))
    warnings = json.loads(job["warnings"] or "[]")
    return {"job_id": job["id"], "status": job["status"],
            "recognized_count": len(questions),
            "question_ids": qids, "questions": questions,
            "recognition_warnings": warnings,
            "message": job["error_message"] or (warnings[0] if warnings else "")}


# ---------- 文本录入（2026-12-04 Tristan 定） ----------
# Tristan 的流程：拿试卷图问 DeepSeek（提示词已定），DeepSeek 按固定格式回
# 文本，他把全文贴进系统，系统按“题号：”拆卡。解析只做文本切分，不调 LLM、
# 不猜字段；解析不到的留空，必填缺失的标待补充，卡片进待确认、家长逐张
# 核对后才能入库。
_TEXT_ENTRY_FIELD_LABELS = {
    "题目内容": "question_text", "题目": "question_text",
    "配图": "figure_text", "图片": "figure_text",
    "孩子答案": "student_answer", "学生答案": "student_answer",
    "正确答案": "correct_answer",
    "教学反馈": "teaching_feedback", "反馈": "teaching_feedback",
    "错因": "error_reason", "错误原因": "error_reason",
    "知识点": "knowledge_points",
}
_TEXT_ENTRY_NO_RE = re.compile(r"^题号\s*[：:]\s*(.*)$")
_TEXT_ENTRY_FIELD_RE = re.compile(
    r"^(题目内容|题目|配图|图片|孩子答案|学生答案|正确答案|教学反馈|反馈|错因|错误原因|知识点)\s*[：:]\s*(.*)$")
_TEXT_ENTRY_SEP_RE = re.compile(r"^\s*[-*=]{3,}\s*$")
_TEXT_ENTRY_REQUIRED = ("question_text", "student_answer", "correct_answer",
                        "knowledge_points")


def _split_kp_text(text):
    """知识点行：按 、 ， , ； ; 切分，去重保序，最多 3 个（和单题识别同一口径）。"""
    out = []
    for part in re.split(r"[、，,；;\n]+", text or ""):
        p = part.strip()
        if p and p not in out:
            out.append(p)
    return out[:3]


def _new_text_entry():
    return {"question_no": "", "question_text": "", "figure_text": "",
            "student_answer": "", "correct_answer": "", "teaching_feedback": "",
            "error_reason": "", "knowledge_points": []}


def parse_text_entry(text):
    """按“题号：”切分 DeepSeek 文本，每段解析 7 个字段。
    容忍：中文/英文冒号、每段 --- 分隔、字段跨行（续行拼进当前字段）、
    字段名前有 - / * / • 列表符。题号行之后没标字段的第一行内容当题目内容。
    解析不到的字段留空、不猜；只有题号、一个字段都没有的段也留卡
    （全字段待补充，家长补）；题号和字段全空的段丢掉。"""
    entries = []
    cur = None
    cur_field = None

    def _flush():
        nonlocal cur, cur_field
        if cur is not None:
            # 字段首尾多余的换行去掉（空行分支可能在字段末尾留一个 \n）
            for _k, _v in cur.items():
                if isinstance(_v, str):
                    cur[_k] = _v.strip()
            entries.append(cur)
        cur = None
        cur_field = None

    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            # 空行也是换行（2026-12-06 Tristan 定：AI 原文里的回车要保留）：
            # 当前字段已有内容时留一个空行，下一续行拼进来就是 \n\n；
            # 知识点行按分隔符切，空行对它没意义，不留。
            if cur is not None and cur_field and cur_field != "knowledge_points" and cur.get(cur_field):
                cur[cur_field] += "\n"
            continue
        if _TEXT_ENTRY_SEP_RE.match(line):
            continue
        line = re.sub(r"^[-*•]\s+", "", line)
        if llm_mod.is_summary_line(line):
            break  # 文末总结/统计段出现即停，不进任何卡的字段
        m = _TEXT_ENTRY_NO_RE.match(line)
        if m:
            _flush()
            cur = _new_text_entry()
            cur["question_no"] = m.group(1).strip()
            cur_field = None
            continue
        if cur is None:
            continue  # 第一个“题号：”之前的引导语/标题直接忽略
        fm = _TEXT_ENTRY_FIELD_RE.match(line)
        if fm:
            key = _TEXT_ENTRY_FIELD_LABELS[fm.group(1)]
            cur_field = key
            v = fm.group(2).strip()
            if key == "knowledge_points":
                cur[key] = _split_kp_text(v)
            else:
                cur[key] = v
            continue
        if cur_field is None:
            # 题号后没标字段的第一行内容：最可能就是题干，当题目内容收下
            cur_field = "question_text"
            cur["question_text"] = line
        elif cur_field == "knowledge_points":
            cur["knowledge_points"] = (cur["knowledge_points"] + _split_kp_text(line))[:3]
        else:
            cur[cur_field] = (cur[cur_field] + "\n" + line).strip() \
                if cur[cur_field] else line
    _flush()
    out = []
    for e in entries:
        if e["question_no"] or e["question_text"] or e["student_answer"] \
                or e["correct_answer"] or e["teaching_feedback"] \
                or e["error_reason"] or e["knowledge_points"]:
            out.append(e)
    return out


def _text_entry_missing(entry):
    """必填缺失清单：题目内容/孩子答案/正确答案/知识点（配图/教学反馈/
    错因选填，不进清单）。题号只做展示用，不进清单（题号是贴过来的编号，
    卡上没有可填它的字段；入库关口是下面这四个内容字段）。"""
    miss = []
    for k in _TEXT_ENTRY_REQUIRED:
        v = entry[k]
        if isinstance(v, list):
            if not v:
                miss.append(k)
        elif not (v or "").strip():
            miss.append(k)
    return miss


def _text_entry_is_wrong(entry):
    """文本录入默认勾选：只认三样——AI 判错（is_wrong true）、错因非空、
    教学反馈含“×”（老师红笔判错的记号）。AI 明确判对（is_wrong false）
    且无错因/无× → False；AI 没判、又没错因/× → None（待判断），
    默认不勾选，等家长逐张核对。程序不按孩子答案≠正确答案勾选。"""
    if entry.get("is_wrong") is True:
        return True
    if (entry.get("error_reason") or "").strip():
        return True
    if "×" in (entry.get("teaching_feedback") or ""):
        return True
    if entry.get("is_wrong") is False:
        return False
    return None


class TextEntryBody(BaseModel):
    profile: int
    subject: str = "数学"
    text: str


@app.post("/api/questions/text-entry")
async def text_entry_question(body: TextEntryBody, _user=Depends(current_user)):
    """文本录入：DeepSeek 答复全文 → 按“题号：”拆卡，每道进待确认草稿
    （recognition_status='draft'、collection_status='pending_collected'），
    家长逐张核对、补好待补充字段后走原 /confirm 确认入库，不直接进题库。
    第四组系统字段（孩子/学科/来源日期/题目类型/确认状态/掌握状态/
    复习记录）系统自动填，不从文本里取；无图：original_image 留空、不切图、
    不待人工切题。错因进当前分类清单（对得上就归类、对不上归“待判断”并留
    原文）；知识点留 DeepSeek 给的原文（标准库匹配只建关联，不丢词）。
    分析任务照常建：Worker 只补空字段（步骤/错因/知识点），不覆盖已填的。"""
    if not (body.text or "").strip():
        raise HTTPException(400, "文本不能为空：请把 DeepSeek 返回的全文粘贴进来")
    with conn() as c:
        prof = get_profile(c, body.profile)
        if body.subject not in profile_subjects(prof):
            raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}，可选 {','.join(profile_subjects(prof))}")
    entries = parse_text_entry(body.text)
    if not entries:
        raise HTTPException(400, "没找到“题号：”：请按 DeepSeek 返回的格式粘贴，每道题以“题号：”开头")
    rows = []
    with conn() as c:
        for e in entries:
            miss = _text_entry_missing(e)
            et_raw = (e["error_reason"] or "").strip()
            et, err_reason = _text_entry_error_type(c, et_raw)
            wrong = _text_entry_is_wrong(e)
            sa = (e["student_answer"] or "").strip()
            ai_raw = json.dumps({"source": "text-entry", "question_no": e["question_no"],
                                 "figure_text": e["figure_text"],
                                 "teaching_feedback": e["teaching_feedback"]},
                                ensure_ascii=False)
            cur = c.execute(
                """INSERT INTO questions (profile_id, subject, question_type, question_text,
                     student_answer, correct_answer, error_reason, error_type,
                     knowledge_points, solution_steps, teaching_feedback,
                     original_image, recognition_status, confidence, needs_review,
                     is_wrong, ai_raw_json, collection_status, analysis_status,
                     options, figure_images, muse_reviewed, parent_reviewed,
                     original_sliced, needs_manual_crop, source_image,
                     orientation_status, answer_status, bbox_status, confirmed_answer)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (body.profile, body.subject, "", e["question_text"], sa,
                 (e["correct_answer"] or "").strip(), err_reason, et,
                 json.dumps(e["knowledge_points"], ensure_ascii=False), "[]",
                 e["teaching_feedback"], "", "draft", "low", 1 if miss else 0,
                 _is_wrong_db(wrong), ai_raw, "pending_collected", "pending",
                 "[]", "[]", 0, 0, 0, 0, "", "ok",
                 "not_applicable" if not sa else (
                     "confident" if (e["correct_answer"] or "").strip()
                     else "uncertain"), "ok", ""))
            qid = cur.lastrowid
            _sync_question_kps(c, qid)
            _create_analysis_task(c, qid)
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            rows.append(_with_analysis_block(d))
    asyncio.create_task(_ai_worker_kick())
    incomplete = sum(1 for r in rows if r.get("missing_fields"))
    return {"questions": rows, **rows[0], "recognized_count": len(rows),
            "incomplete_count": incomplete,
            "recognition_status": "draft", "recognition_warnings": [],
            "message": f"已拆出 {len(rows)} 道题" + (
                f"，其中 {incomplete} 道有字段待补充，请逐张核对补好再确认。"
                if incomplete else "，请逐张核对后确认入库。")}


class ManualBody(BaseModel):
    profile: int
    subject: str = "数学"
    question_text: str
    question_type: str = ""
    student_answer: str = ""
    correct_answer: str = ""
    observed_error: str = ""
    error_reason: str = ""
    knowledge_points: list[str] | None = None
    solution_steps: list[str] | None = None


@app.post("/api/questions/manual")
def manual_question(body: ManualBody, _user=Depends(current_user)):
    """手动录入：识别失败/没填 Key 时的兜底入口（不经过 LLM）。
    题目必填、非空——空题不建库的规矩在这里也一样；只建一条有题干的草稿，
    确认后才进复习。无 Key 时上传不再自动留空草稿，手动填走这里。"""
    if not body.question_text.strip():
        raise HTTPException(400, "题目不能为空")
    with conn() as c:
        prof = get_profile(c, body.profile)
        if body.subject not in profile_subjects(prof):
            raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_type, question_text,
                 student_answer, correct_answer, observed_error, error_reason,
                 knowledge_points, solution_steps, original_image, recognition_status,
                 confidence, needs_review, ai_raw_json, collection_status, analysis_status,
                 answer_status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (body.profile, body.subject, body.question_type or "",
             body.question_text.strip(), body.student_answer or "",
             body.correct_answer or "", body.observed_error or "",
             body.error_reason or "",
             json.dumps(body.knowledge_points or [], ensure_ascii=False),
             json.dumps(body.solution_steps or [], ensure_ascii=False),
             "", "draft", "low", 0, "", "pending_collected", "pending",
             # 手填了正确答案就不标 uncertain（2026-12-06 修误报）；
             # 答案空着才 uncertain，卡上提示家长手填。
             "confident" if (body.correct_answer or "").strip() else "uncertain"))
        # 手动录入只建草稿、不建分析任务（分析任务在收录确认时建，
        # 第二步单题识别完再建也不晚；第一步不提前建）。
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (cur.lastrowid,)).fetchone())


# ---------- Kristen 批卷错题输入口（2026-12-13 Tristan 定） ----------
# 以后由 Kristen 批试卷、只录错题：先 GET context 确认孩子/学科/错因清单，
# 再 POST 结构化批量提交。默认建待确认卡，家长在系统里核对后点录入；
# confirm=true 才直接入库。request_id 幂等，重复提交不重复建卡。
_ASSISTANT_DIFFICULTY = {"easy": "simple", "normal": "normal", "hard": "hard"}
_ASSISTANT_IMAGE_MAX_BYTES = 5 * 1024 * 1024
_ASSISTANT_IMAGE_TOTAL_MAX_BYTES = 30 * 1024 * 1024
_ASSISTANT_SOURCE_IMAGE_MAX = 10
_ASSISTANT_FIGURE_IMAGE_MAX = 5
_ASSISTANT_IMAGE_TOTAL_MAX = 60
_ASSISTANT_IMAGE_FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
    "GIF": (".gif", "image/gif"),
}


class AssistantWrongQuestionItem(BaseModel):
    card_no: Any = None
    question_no: Any = None
    question_text: Any = None
    options: Any = None
    figure_text: Any = ""
    student_answer: Any = ""
    correct_answer: Any = None
    error_reason: Any = None
    error_type: Any = ""
    error_type_secondary: Any = ""
    explanation: Any = None
    topic_knowledge_points: Any = None
    knowledge_points: Any = None
    solution_steps: Any = None
    difficulty: Any = "normal"
    user_note: Any = ""
    figure_images: Any = None
    # 兼容现有卡片字段；不传不影响批卷输入口的必填口径。
    question_type: Any = ""
    observed_error: Any = ""
    teaching_feedback: Any = ""


class AssistantWrongQuestionsBody(BaseModel):
    profile_id: Any = None
    subject: Any = None
    source_title: Any = None
    source_date: Any = None
    request_id: Any = None
    confirm: Any = False
    source_images: Any = None
    questions: Any = None


def _assistant_text(value, field, *, required=False, index=None):
    where = f"第 {index} 道题的 " if index is not None else ""
    if value is None:
        text = ""
    elif isinstance(value, bool) or isinstance(value, (dict, list, tuple)):
        raise HTTPException(400, f"{where}{field} 必须是文本")
    else:
        text = str(value).strip()
    if required and not text:
        raise HTTPException(400, f"{where}{field} 必填")
    return text


def _assistant_str_list(value, field, index, *, limit=None, split_text=False):
    if value is None or value == "":
        return []
    if isinstance(value, str):
        parts = (llm_mod._split_kp_text(value, limit=limit or 50) if split_text
                 else [p.strip() for p in re.split(r"[\n；;]+", value)])
    elif isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            if isinstance(item, bool) or isinstance(item, (dict, list, tuple)):
                raise HTTPException(400, f"第 {index} 道题的 {field} 必须是文本数组")
            parts.append(str(item).strip() if item is not None else "")
    else:
        raise HTTPException(400, f"第 {index} 道题的 {field} 必须是数组")
    out = []
    for part in parts:
        if part and part not in out:
            out.append(part)
        if limit and len(out) >= limit:
            break
    return out

def _assistant_safe_filename(filename, fallback="image"):
    """附件原文件名只作追溯记录：去掉目录与控制字符，绝不参与落盘路径。"""
    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[\x00-\x1f\x7f]+", "", name).strip().strip(".")
    return (name or fallback)[:180]


def _assistant_image_where(where):
    return f"{where}：" if where else ""


def _assistant_validate_image(raw, filename, content_type, where):
    """校验真实图片并返回待落盘字节/元数据。

    JPG/PNG/WebP/GIF 原字节保存，不压缩、不裁剪；HEIC/HEIF 沿用现有
    _decode_upload_image 转 JPEG。扩展名和声明的 content_type 只作提示，
    落盘后缀以 PIL 识别出的真实格式为准。
    """
    prefix = _assistant_image_where(where)
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise HTTPException(400, f"{prefix}图片内容不能为空")
    raw = bytes(raw)
    if len(raw) > _ASSISTANT_IMAGE_MAX_BYTES:
        raise HTTPException(400, f"{prefix}单张图片不能超过 5MB")
    filename = _assistant_safe_filename(filename)
    declared_type = str(content_type or "").split(";", 1)[0].strip().lower()
    if declared_type and not declared_type.startswith("image/"):
        raise HTTPException(400, f"{prefix}content_type 必须是图片类型")
    declared_ext = os.path.splitext(filename)[1].lower()
    if Image is None:
        raise HTTPException(500, "服务器缺少 Pillow，无法校验图片附件")

    # HEIC/HEIF：先注册 opener 才能识别真实格式；声明为 HEIC 时也走现有转码。
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except Exception:
        pass
    try:
        with Image.open(io.BytesIO(raw)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
            img.verify()
    except Exception:
        fmt = ""
        width = height = 0

    is_heif = fmt in ("HEIF", "HEIC") or declared_ext in (".heic", ".heif") \
        or declared_type in ("image/heic", "image/heif")
    original_sha256 = hashlib.sha256(raw).hexdigest()
    if is_heif:
        decode_name = filename if declared_ext in (".heic", ".heif") else "image.heic"
        try:
            stored, ext = _decode_upload_image(raw, decode_name)
        except HTTPException as exc:
            raise HTTPException(400, f"{prefix}{exc.detail}") from exc
        try:
            with Image.open(io.BytesIO(stored)) as img:
                if (img.format or "").upper() != "JPEG":
                    raise ValueError("converted image is not JPEG")
                width, height = img.size
                img.verify()
        except Exception as exc:
            raise HTTPException(400, f"{prefix}HEIC/HEIF 图片无法解码") from exc
        return {
            "raw": stored, "ext": ".jpg", "content_type": "image/jpeg",
            "original_filename": filename, "original_content_type": declared_type,
            "original_size": len(raw), "size": len(stored),
            "width": width, "height": height, "sha256": original_sha256,
            "converted_from": "heic/heif",
        }

    if fmt not in _ASSISTANT_IMAGE_FORMATS or width <= 0 or height <= 0:
        raise HTTPException(
            400, f"{prefix}不是可识别的 JPG/PNG/WebP/GIF/HEIC/HEIF 图片")
    if width * height > 40_000_000:
        raise HTTPException(400, f"{prefix}图片像素过大")
    ext, actual_type = _ASSISTANT_IMAGE_FORMATS[fmt]
    return {
        "raw": raw, "ext": ext, "content_type": actual_type,
        "original_filename": filename, "original_content_type": declared_type,
        "original_size": len(raw), "size": len(raw),
        "width": width, "height": height, "sha256": original_sha256,
        "converted_from": "",
    }


def _assistant_decode_base64(value, where):
    prefix = _assistant_image_where(where)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(400, f"{prefix}data_base64 不能为空")
    text = re.sub(r"\s+", "", value.strip())
    # 5MB 原图 base64 约 7MB；先限长，避免把超大字符串整段解码进内存。
    if len(text) > ((_ASSISTANT_IMAGE_MAX_BYTES + 2) // 3) * 4 + 8:
        raise HTTPException(400, f"{prefix}单张图片不能超过 5MB")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, f"{prefix}data_base64 不是合法的 base64") from exc


def _assistant_prepare_image(spec, where, multipart_files, registry, totals):
    """把一个 source/figure 图片引用归一成待落盘图片。

    引用方式：
    - multipart：{"attachment_key": "source-1"}，文件字段名就是 key；
      也可直接写字符串 "source-1"。
    - JSON：{"filename": "...", "content_type": "...", "data_base64": "..."}
      或 {"data_url": "data:image/png;base64,..."}，也可直接写 data URL 字符串。
    同一 attachment_key 多次引用只落盘一份；JSON 同 key 内容冲突则 400。
    """
    prefix = _assistant_image_where(where)
    attachment_key = ""
    filename = ""
    content_type = ""
    raw = None

    if isinstance(spec, str):
        text = spec.strip()
        if text.lower().startswith("data:"):
            spec = {"data_url": text}
        elif text:
            spec = {"attachment_key": text}
        else:
            raise HTTPException(400, f"{prefix}图片附件不能为空")
    if not isinstance(spec, dict):
        raise HTTPException(400, f"{prefix}图片附件必须是对象、attachment_key 或 data URL")

    attachment_key = str(
        spec.get("attachment_key") or spec.get("key") or spec.get("ref") or "").strip()
    filename = spec.get("filename") or spec.get("name") or ""
    content_type = spec.get("content_type") or spec.get("mime_type") or ""
    data_url = spec.get("data_url") or spec.get("dataUrl") or ""
    data_base64 = spec.get("data_base64") or spec.get("base64") or ""
    data_value = spec.get("data") or ""
    if data_value and not data_url and not data_base64:
        if isinstance(data_value, str) and data_value.strip().lower().startswith("data:"):
            data_url = data_value
        else:
            data_base64 = data_value

    embedded_count = sum(bool(x) for x in (data_url, data_base64))
    if embedded_count > 1:
        raise HTTPException(400, f"{prefix}data_url 与 data_base64 只能填一个")
    if attachment_key and embedded_count and attachment_key in (multipart_files or {}):
        raise HTTPException(
            400, f"{prefix}attachment_key 同时指向 multipart 文件和内嵌图片数据")

    if attachment_key:
        if len(attachment_key) > 200 or any(ch.isspace() for ch in attachment_key):
            raise HTTPException(400, f"{prefix}attachment_key 不合法")
        identity = ("attachment_key", attachment_key)
        if identity in registry:
            return registry[identity]
        upload = (multipart_files or {}).get(attachment_key)
        if upload is None:
            raise HTTPException(
                400, f"{prefix}找不到附件 key「{attachment_key}」对应的 multipart 文件")
        raw = upload["raw"]
        filename = filename or upload.get("filename") or attachment_key
        content_type = content_type or upload.get("content_type") or ""
    elif data_url:
        if not isinstance(data_url, str):
            raise HTTPException(400, f"{prefix}data_url 必须是文本")
        m = re.fullmatch(r"data:([^;,]+)?(;base64)?,(.*)", data_url.strip(),
                         flags=re.IGNORECASE | re.DOTALL)
        if not m or not m.group(2):
            raise HTTPException(400, f"{prefix}data_url 必须是 base64 图片 data URL")
        content_type = content_type or (m.group(1) or "")
        raw = _assistant_decode_base64(m.group(3), where)
        filename = filename or "image"
        identity = (("attachment_key", attachment_key) if attachment_key
                    else ("embedded", uuid.uuid4().hex))
    elif data_base64:
        raw = _assistant_decode_base64(data_base64, where)
        filename = filename or "image"
        identity = (("attachment_key", attachment_key) if attachment_key
                    else ("embedded", uuid.uuid4().hex))
    else:
        raise HTTPException(
            400, f"{prefix}图片附件要给 attachment_key、data_base64 或 data_url")

    if identity in registry:
        if registry[identity].get("sha256") != hashlib.sha256(raw).hexdigest():
            raise HTTPException(
                400, f"{prefix}attachment_key「{attachment_key}」对应了不同图片")
        return registry[identity]
    if totals["count"] >= _ASSISTANT_IMAGE_TOTAL_MAX:
        raise HTTPException(
            400, f"整批图片附件最多 {_ASSISTANT_IMAGE_TOTAL_MAX} 张")
    if totals["bytes"] + len(raw) > _ASSISTANT_IMAGE_TOTAL_MAX_BYTES:
        raise HTTPException(400, "整批图片附件总大小不能超过 30MB")
    prepared = _assistant_validate_image(raw, filename, content_type, where)
    prepared["attachment_key"] = attachment_key
    prepared["rel"] = ""
    totals["count"] += 1
    totals["bytes"] += len(raw)
    registry[identity] = prepared
    return prepared


def _assistant_prepare_images(value, where, multipart_files, registry, totals,
                              *, max_count):
    if value is None or value == "":
        return []
    if not isinstance(value, (list, tuple)):
        raise HTTPException(400, f"{where} 必须是图片附件数组")
    if len(value) > max_count:
        raise HTTPException(400, f"{where} 最多 {max_count} 张")
    return [
        _assistant_prepare_image(spec, f"{where}[{i}]", multipart_files,
                                 registry, totals)
        for i, spec in enumerate(value, start=1)
    ]


def _assistant_image_meta(image):
    return {
        "path": image.get("rel") or "",
        "attachment_key": image.get("attachment_key") or "",
        "filename": image.get("original_filename") or "",
        "content_type": image.get("content_type") or "",
        "size": image.get("size") or 0,
        "width": image.get("width") or 0,
        "height": image.get("height") or 0,
        "sha256": image.get("sha256") or "",
        "converted_from": image.get("converted_from") or "",
    }


def _assistant_write_images(profile_id, registry, written_paths):
    """全部校验通过后才落盘；文件名用 uuid，原文件名不参与路径。"""
    if not registry:
        return
    sub = UPLOAD_DIR / str(profile_id)
    sub.mkdir(parents=True, exist_ok=True)
    for image in registry.values():
        name = f"{uuid.uuid4().hex}{image['ext']}"
        dst = sub / name
        tmp = sub / f"tmp-{name}"
        try:
            tmp.write_bytes(image["raw"])
            os.replace(tmp, dst)
        except Exception:
            tmp.unlink(missing_ok=True)
            dst.unlink(missing_ok=True)
            raise
        image["rel"] = f"{profile_id}/{name}"
        written_paths.append(dst)


def _assistant_kp_candidates(c, prof, subject):
    """该孩子年级 + 学科下可对接的标准库知识点候选。

    Kristen 提交时可直接带 id（或 external_id），也可带 name/别名；
    候选只给启用中且适用该年级的点，和 _match_kp_id 的匹配口径一致。
    """
    out = []
    for r in c.execute(
            "SELECT * FROM knowledge_points WHERE subject=? AND is_active=1 "
            "ORDER BY domain, name", (subject,)):
        try:
            grades = json.loads(r["grades"] or "[]")
        except (json.JSONDecodeError, TypeError):
            grades = []
        if grades and prof["grade"] not in grades:
            continue
        try:
            aliases = json.loads(r["aliases"] or "[]")
        except (json.JSONDecodeError, TypeError):
            aliases = []
        out.append({
            "id": r["id"], "name": r["name"],
            "external_id": r["external_id"] if "external_id" in r.keys() else None,
            "domain": r["domain"], "aliases": aliases,
        })
    return out


def _assistant_resolve_kps(c, subject, grade, values):
    """把 Kristen 给的知识点（ID / external_id / 名称 / 别名）对接知识库。

    返回 (stored, links, unlinked)：stored 是写回卡片的文字（匹配上的
    换成标准库正式名，匹配不上的保留原文）；links 是已关联的标准库点；
    unlinked 是匹配不上、保留原文待归类的词。不编造 ID、不丢词。
    """
    stored, links, unlinked = [], [], []
    seen_ids = set()
    for value in values:
        kid = _match_kp_id(c, subject, value, grade=grade)
        if kid:
            row = c.execute(
                "SELECT id, name, external_id FROM knowledge_points WHERE id=?",
                (kid,)).fetchone()
            name = row["name"] if row else value
            if name not in stored:
                stored.append(name)
            if kid not in seen_ids:
                seen_ids.add(kid)
                links.append({
                    "id": kid, "name": name,
                    "external_id": row["external_id"] if row else None,
                })
        else:
            if value not in stored:
                stored.append(value)
            if value not in unlinked:
                unlinked.append(value)
    return stored, links, unlinked


def _assistant_example(profile_id=1, subject="数学"):
    return {
        "profile_id": profile_id,
        "subject": subject,
        "source_title": "四年级数学单元卷",
        "source_date": date.today().isoformat(),
        "request_id": "kristen-2026-12-13-math-001",
        "confirm": False,
        "source_images": [{
            "attachment_key": "source-1",
            "filename": "paper.jpg",
            "content_type": "image/jpeg",
        }],
        "questions": [{
            "card_no": "1",
            "question_no": "5",
            "question_text": "北京到青岛全程 653 千米……第二段路程的速度是多少？",
            "options": ["①②③", "①②③④", "①③⑤", "①②⑤"],
            "figure_text": "",
            "figure_images": [{
                "attachment_key": "figure-1",
                "filename": "figure.png",
                "content_type": "image/png",
            }],
            "student_answer": "D",
            "correct_answer": "C",
            "error_reason": "漏用了第一段已行驶的 188 千米，误选了无关的第一段行驶时间。",
            "error_type": "知识点遗漏",
            "error_type_secondary": "",
            "explanation": "第二段路程为 653-188=465 千米，再除以第二段行驶时间 5 小时。",
            "topic_knowledge_points": ["筛选有用信息", "速度=路程÷时间"],
            "knowledge_points": [],  # 有候选时直接填候选 id，如 ["math-alg-distributive"]
            "solution_steps": ["653-188=465（千米）", "465÷5=93（千米/时）"],
            "difficulty": "normal",
            "user_note": "",
        }],
    }


@app.get("/api/assistant/wrong-question-context")
def assistant_wrong_question_context(profile_id: int | None = None,
                                     subject: str | None = None,
                                     _user=Depends(current_user)):
    """Kristen 批卷前先查：可用孩子、各自学科、当前错因分类、该孩子
    年级+学科下的标准库知识点候选和提交示例。

    不带参数时按第一个孩子及其第一门学科给候选；批卷时应带
    ?profile_id=<孩子>&subject=<学科>，拿到本次真正可用的候选 ID。
    """
    with conn() as c:
        profile_rows = list(c.execute(
            "SELECT * FROM profiles WHERE active=1 ORDER BY id"))
        profiles = [{
            "id": r["id"], "name": r["name"], "grade": r["grade"],
            "subjects": profile_subjects(r),
        } for r in profile_rows]
        error_types = [{
            "name": t["name"], "is_pending": bool(t["is_pending"]),
            "description": t.get("description") or "",
            "example": t.get("example") or "",
        } for t in _error_types(c)]
        if profile_id is not None:
            prof = get_profile(c, profile_id)
        elif subject:
            prof = next((r for r in profile_rows if subject in profile_subjects(r)), None)
            if prof is None:
                raise HTTPException(400, f"没有孩子可选学科：{subject}")
        elif profile_rows:
            prof = profile_rows[0]
        else:
            prof = None
        selected_subject = subject or (
            (profile_subjects(prof) or ["数学"])[0] if prof else "数学")
        if prof is not None and selected_subject not in profile_subjects(prof):
            raise HTTPException(
                400, f"科目不在该孩子学科范围：{selected_subject}，"
                     f"可选 {','.join(profile_subjects(prof))}")
        candidates = (_assistant_kp_candidates(c, prof, selected_subject)
                      if prof is not None else [])
        selected = {
            "profile_id": prof["id"] if prof is not None else None,
            "name": prof["name"] if prof is not None else "",
            "grade": prof["grade"] if prof is not None else "",
            "subject": selected_subject,
        }
    return {
        "profiles": profiles,
        "error_types": error_types,
        "difficulty_values": list(_ASSISTANT_DIFFICULTY),
        "knowledge_point_context": selected,
        "knowledge_point_candidates": candidates,
        "instructions": [
            "先确认 profile_id 和 subject，只提交批改后确认做错或漏做的题。",
            "知识点先从 knowledge_point_candidates 里选：knowledge_points / topic_knowledge_points 可直接带候选 id（或 external_id），也可带名称/别名，系统会建标准库 ID 关联。",
            "候选里没有的知识点可写原文，系统保留原文并在响应里标待归类，不丢词、不编造 ID。",
            "confirm=false（默认）建待确认卡，家长核对后在系统里点录入。",
            "confirm=true 直接入库并记录 collected_at，只在明确要求直接入库时使用。",
            "每批使用唯一 request_id；网络重试时原样重发同一 request_id，不会重复建卡。",
            "每题 question_text、correct_answer、error_reason、explanation 必填；漏做时 student_answer 可留空。",
            "error_type 优先从 error_types 里选；不在清单时系统按现有规则归一，error_reason 原文保留。",
            "有整页/整卷图时放批次 source_images；有题目配图、图表或作答局部图时放每题 figure_images，不要只写 figure_text。",
            "图片优先用 multipart：payload 字段放 JSON，每个图片文件字段名就是 payload 里引用的 attachment_key；也可改用 JSON 内嵌 data_base64/data_url。",
            "source_images 第一张存每道题的 source_image，其余全部路径记入 ai_raw_json 并建 source 附件关联；figure_images 存入卡片现有配图字段并直接展示。",
        ],
        "image_upload": {
            "preferred": "multipart/form-data",
            "endpoint": "POST /api/assistant/wrong-questions",
            "payload_field": "payload",
            "file_field_rule": "每个图片文件字段名就是 attachment_key，例如 source-1=@paper.jpg、figure-1=@figure.png；payload 的 source_images/figure_images 用 {attachment_key: 'source-1'} 引用。",
            "json_alternative": "application/json 时，source_images/figure_images 每项可写 {filename, content_type, data_base64} 或 {data_url: 'data:image/png;base64,...'}，也可直接写 data URL 字符串。",
            "formats": ["jpg", "jpeg", "png", "webp", "gif", "heic", "heif"],
            "limits": {
                "source_images_max": _ASSISTANT_SOURCE_IMAGE_MAX,
                "figure_images_per_question_max": _ASSISTANT_FIGURE_IMAGE_MAX,
                "total_images_max": _ASSISTANT_IMAGE_TOTAL_MAX,
                "single_image_max_bytes": _ASSISTANT_IMAGE_MAX_BYTES,
                "total_images_max_bytes": _ASSISTANT_IMAGE_TOTAL_MAX_BYTES,
            },
            "storage": "原图不压缩、不裁剪（HEIC/HEIF 转 JPEG）；数据库只存 uploads 下相对路径。",
        },
        "example": _assistant_example(selected["profile_id"] or 1, selected_subject),
    }


async def _assistant_parse_submission(request):
    """解析批卷提交：优先 multipart（payload JSON + 图片文件），兼容 JSON。

    multipart 约定：payload 字段是 JSON 字符串（或 JSON 文件）；其余每个
    文件字段名就是 attachment_key，payload 的 source_images/figure_images
    用 {"attachment_key": "..."} 引用。也兼容重复的 attachments 文件字段，
    此时 attachment_key 是上传文件名（净化后的 basename）。
    JSON 约定：图片对象内嵌 data_base64/data_url，不需要文件字段。
    """
    content_type = (request.headers.get("content-type") or "").lower()
    multipart_files = {}
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        payload_values = form.getlist("payload")
        if len(payload_values) != 1:
            raise HTTPException(400, "multipart 必须有且只有一个 payload 字段")
        payload_value = payload_values[0]
        if isinstance(payload_value, (UploadFile, StarletteUploadFile)):
            try:
                payload_text = (await payload_value.read()).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise HTTPException(400, "multipart payload 不是合法 JSON") from exc
        elif isinstance(payload_value, str):
            payload_text = payload_value
        else:
            raise HTTPException(400, "multipart payload 必须是 JSON 文本或 JSON 文件")
        try:
            payload = json.loads(payload_text)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HTTPException(400, "multipart payload 不是合法 JSON") from exc
        for field_name, value in form.multi_items():
            if field_name == "payload":
                continue
            if not isinstance(value, (UploadFile, StarletteUploadFile)):
                raise HTTPException(
                    400, "multipart 除 payload 外只能放图片文件字段，字段名即 attachment_key")
            attachment_key = (
                _assistant_safe_filename(value.filename)
                if field_name == "attachments" else str(field_name).strip())
            if not attachment_key or len(attachment_key) > 200 or \
                    any(ch.isspace() for ch in attachment_key):
                raise HTTPException(400, f"multipart 附件字段名「{field_name}」不合法")
            if attachment_key in multipart_files:
                raise HTTPException(
                    400, f"multipart 附件 key「{attachment_key}」重复")
            multipart_files[attachment_key] = {
                "raw": await value.read(),
                "filename": value.filename or attachment_key,
                "content_type": value.content_type or "",
            }
    else:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(
                400, "请求体必须是 JSON，或 multipart/form-data（payload + 图片文件）") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "批卷 payload 必须是 JSON 对象")
    return AssistantWrongQuestionsBody(**payload), multipart_files


@app.post("/api/assistant/wrong-questions")
async def assistant_create_wrong_questions(request: Request,
                                           _user=Depends(current_user)):
    """Kristen 批量录入批卷错题：整批事务 + request_id 幂等。

    图片优先 multipart：payload JSON + 以 attachment_key 命名的图片文件
    字段；也兼容 JSON 内嵌 data_base64/data_url。默认 draft +
    pending_collected；confirm=true 才 confirmed + collected。Kristen 已给
    正确答案、错因、解析和知识点，因此 analysis_status 直接 success，
    不建 AI 分析任务。题干判重只警告并建关联，不拦截。
    """
    body, multipart_files = await _assistant_parse_submission(request)
    request_id = _assistant_text(body.request_id, "request_id", required=True)
    if len(request_id) > 200:
        raise HTTPException(400, "request_id 最长 200 个字符")
    # 先查幂等再校验/落盘图片：重放不重复写文件。事务内还会再查一次防并发。
    with conn() as c:
        replay = c.execute(
            "SELECT response_json FROM assistant_wrong_question_requests WHERE request_id=?",
            (request_id,)).fetchone()
        if replay:
            out = json.loads(replay["response_json"] or "{}")
            out["idempotent_replay"] = True
            out["message"] = "相同 request_id 已提交过，返回第一次建的错题，未重复建卡或写图片。"
            return out

    with conn() as c:
        # BEGIN IMMEDIATE 先拿写锁：并发重试同一 request_id 时串行处理，
        # 第二个请求等第一个提交后命中幂等记录，不会各建一批。
        c.execute("BEGIN IMMEDIATE")
        replay = c.execute(
            "SELECT response_json FROM assistant_wrong_question_requests WHERE request_id=?",
            (request_id,)).fetchone()
        if replay:
            out = json.loads(replay["response_json"] or "{}")
            out["idempotent_replay"] = True
            out["message"] = "相同 request_id 已提交过，返回第一次建的错题，未重复建卡或写图片。"
            return out

        if isinstance(body.profile_id, bool) or not isinstance(body.profile_id, int):
            raise HTTPException(400, "profile_id 必填且必须是整数")
        prof = get_profile(c, body.profile_id)
        subject = _assistant_text(body.subject, "subject", required=True)
        if subject not in profile_subjects(prof):
            raise HTTPException(
                400, f"科目不在该孩子学科范围：{subject}，可选 {','.join(profile_subjects(prof))}")
        source_title = _assistant_text(body.source_title, "source_title", required=True)
        source_date = _assistant_text(body.source_date, "source_date", required=True)
        try:
            date.fromisoformat(source_date)
        except ValueError:
            raise HTTPException(400, "source_date 必须是 YYYY-MM-DD 日期")
        if not isinstance(body.confirm, bool):
            raise HTTPException(400, "confirm 必须是 true 或 false")
        if not isinstance(body.questions, list) or not (1 <= len(body.questions) <= 50):
            raise HTTPException(400, "questions 必须是 1–50 道题的数组")

        # 图片先全部解码/校验到内存，整批都合法后才落盘；非法图片不建卡、
        # 不留孤儿文件。source_images 是整页/整卷图，figure_images 是每题配图。
        image_registry = {}
        image_totals = {"count": 0, "bytes": 0}
        source_images = _assistant_prepare_images(
            body.source_images, "source_images", multipart_files,
            image_registry, image_totals, max_count=_ASSISTANT_SOURCE_IMAGE_MAX)

        # 先把整批校验/归一完，再开始插卡；任一题失败时事务回滚，不留半批。
        prepared = []
        for i, raw in enumerate(body.questions, start=1):
            if isinstance(raw, AssistantWrongQuestionItem):
                item = raw
            elif isinstance(raw, dict):
                item = AssistantWrongQuestionItem(**raw)
            else:
                raise HTTPException(400, f"第 {i} 道题必须是对象")
            difficulty_raw = _assistant_text(item.difficulty, "difficulty", index=i) or "normal"
            if difficulty_raw not in _ASSISTANT_DIFFICULTY:
                raise HTTPException(
                    400, f"第 {i} 道题的 difficulty 只能是 easy、normal、hard")
            error_reason = _assistant_text(
                item.error_reason, "error_reason", required=True, index=i)
            error_type = _resolve_ai_error_type(
                c, _assistant_text(item.error_type, "error_type", index=i), error_reason)
            error_type_secondary = _resolve_ai_error_type_secondary(
                c, _assistant_text(item.error_type_secondary,
                                   "error_type_secondary", index=i), error_type)
            card_no = _assistant_text(item.card_no, "card_no", index=i)
            question_no = _assistant_text(item.question_no, "question_no", index=i)
            # 知识点对接知识库：knowledge_points 与 topic_knowledge_points
            # 都认标准库 id / external_id / 名称 / 别名；匹配上的卡片文字
            # 换成正式名并建 ID 关联，匹配不上的保留原文待归类。
            kp_stored, kp_links, kp_unlinked = _assistant_resolve_kps(
                c, subject, prof["grade"],
                _assistant_str_list(item.knowledge_points, "knowledge_points", i,
                                    limit=5, split_text=True))
            tkp_stored, tkp_links, tkp_unlinked = _assistant_resolve_kps(
                c, subject, prof["grade"],
                _assistant_str_list(item.topic_knowledge_points,
                                    "topic_knowledge_points", i,
                                    limit=3, split_text=True))
            merged_links, seen_link_ids = [], set()
            for link in kp_links + tkp_links:
                if link["id"] not in seen_link_ids:
                    seen_link_ids.add(link["id"])
                    merged_links.append(link)
            merged_unlinked = []
            for name in kp_unlinked + tkp_unlinked:
                if name not in merged_unlinked:
                    merged_unlinked.append(name)
            prepared.append({
                "card_no": card_no or question_no or str(i),
                "question_no": question_no or card_no or str(i),
                "question_text": _assistant_text(
                    item.question_text, "question_text", required=True, index=i),
                "options": llm_mod._normalize_options(
                    _assistant_str_list(item.options, "options", i, limit=8)),
                "figure_text": _assistant_text(item.figure_text, "figure_text", index=i),
                "figure_images": _assistant_prepare_images(
                    item.figure_images, f"第 {i} 道题的 figure_images",
                    multipart_files, image_registry, image_totals,
                    max_count=_ASSISTANT_FIGURE_IMAGE_MAX),
                "student_answer": _assistant_text(
                    item.student_answer, "student_answer", index=i),
                "correct_answer": _assistant_text(
                    item.correct_answer, "correct_answer", required=True, index=i),
                "error_reason": error_reason,
                "error_type": error_type,
                "error_type_secondary": error_type_secondary,
                "explanation": _assistant_text(
                    item.explanation, "explanation", required=True, index=i),
                "topic_knowledge_points": tkp_stored,
                "knowledge_points": kp_stored,
                "knowledge_point_links": merged_links,
                "knowledge_points_unlinked": merged_unlinked,
                "solution_steps": _assistant_str_list(
                    item.solution_steps, "solution_steps", i),
                "difficulty": _ASSISTANT_DIFFICULTY[difficulty_raw],
                "user_note": _assistant_text(item.user_note, "user_note", index=i),
                "question_type": _assistant_text(item.question_type, "question_type", index=i),
                "observed_error": _assistant_text(
                    item.observed_error, "observed_error", index=i),
                "teaching_feedback": _assistant_text(
                    item.teaching_feedback, "teaching_feedback", index=i),
            })

        used_attachment_keys = {
            image.get("attachment_key") for image in image_registry.values()
            if image.get("attachment_key")}
        unused_attachment_keys = sorted(set(multipart_files) - used_attachment_keys)
        if unused_attachment_keys:
            raise HTTPException(
                400, "multipart 有未被 payload 引用的图片附件："
                     + "、".join(unused_attachment_keys))

        written_paths = []
        try:
            _assistant_write_images(body.profile_id, image_registry, written_paths)
            source_image_rels = list(dict.fromkeys(image["rel"] for image in source_images))
            source_image = source_image_rels[0] if source_image_rels else ""
            recognition_status = "confirmed" if body.confirm else "draft"
            collection_status = "collected" if body.confirm else "pending_collected"
            collected_at = _now_iso() if body.confirm else ""
            next_review_date = (date.today() + timedelta(days=1)).isoformat() if body.confirm else None
            created = []
            for item in prepared:
                dup = _find_duplicate(c, body.profile_id, item["question_text"])
                figure_image_rels = list(dict.fromkeys(
                    image["rel"] for image in item["figure_images"]))
                ai_raw = json.dumps({
                    "source": "kristen-grading",
                    "request_id": request_id,
                    "source_title": source_title,
                    "source_date": source_date,
                    "submitted_by": _user.get("username", ""),
                    "card_no": item["card_no"],
                    "question_no": item["question_no"],
                    # source_image 字段只能存第一张整页图；全部整页图路径和
                    # 元数据都记在这里，并另建 source 附件关联，不能丢图。
                    "source_images": source_image_rels,
                    "source_image_attachments": [
                        _assistant_image_meta(image) for image in source_images],
                    "figure_images": figure_image_rels,
                    "figure_image_attachments": [
                        _assistant_image_meta(image) for image in item["figure_images"]],
                }, ensure_ascii=False)
                cur = c.execute(
                    """INSERT INTO questions (
                         profile_id, subject, question_type, question_text, student_answer,
                         correct_answer, observed_error, error_reason, teaching_feedback,
                         knowledge_points, explanation, topic_knowledge_points, figure_text,
                         user_note, card_no, solution_steps, original_image, options,
                         figure_images, muse_reviewed, parent_reviewed, original_sliced,
                         needs_manual_crop, source_image, orientation_status,
                         recognition_status, confidence, difficulty, interval_stage,
                         next_review_date, needs_review, is_wrong, collection_status,
                         collected_at, analysis_status, answer_status, bbox_status,
                         confirmed_answer, error_type, error_type_secondary,
                         ai_knowledge_points, ai_error_type, ai_raw_json)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (body.profile_id, subject, item["question_type"], item["question_text"],
                     item["student_answer"], item["correct_answer"], item["observed_error"],
                     item["error_reason"], item["teaching_feedback"],
                     json.dumps(item["knowledge_points"], ensure_ascii=False),
                     item["explanation"],
                     json.dumps(item["topic_knowledge_points"], ensure_ascii=False),
                     item["figure_text"], item["user_note"], item["card_no"],
                     json.dumps(item["solution_steps"], ensure_ascii=False), "",
                     json.dumps(item["options"], ensure_ascii=False),
                     json.dumps(figure_image_rels, ensure_ascii=False),
                     1, 1 if body.confirm else 0, 0, 0, source_image, "ok",
                     recognition_status, "high", item["difficulty"], 0,
                     next_review_date, 0, 1, collection_status, collected_at,
                     "success", "confident", "ok",
                     item["correct_answer"] if body.confirm else "",
                     item["error_type"], item["error_type_secondary"],
                     json.dumps(item["knowledge_points"], ensure_ascii=False),
                     item["error_type"], ai_raw))
                qid = cur.lastrowid
                for rel in source_image_rels:
                    c.execute(
                        "INSERT INTO attachments (question_id, file_path, file_type) "
                        "VALUES (?,?,'source')", (qid, rel))
                for rel in figure_image_rels:
                    c.execute(
                        "INSERT INTO attachments (question_id, file_path, file_type) "
                        "VALUES (?,?,'figure')", (qid, rel))
                if dup:
                    _link_duplicate(c, qid, dup["id"])
                # 合并两个知识点字段一起对接知识库（去重保序，最多关联 5 个）；
                # 现有识别流程仍只按 knowledge_points 同步，不受影响。
                sync_names = []
                for name in item["knowledge_points"] + item["topic_knowledge_points"]:
                    if name not in sync_names:
                        sync_names.append(name)
                _sync_question_kps(c, qid, names=sync_names)
                db_links = _kp_links_for(c, [qid]).get(qid, [])
                ext_by_id = {link["id"]: link.get("external_id")
                             for link in item["knowledge_point_links"]}
                kp_status = c.execute(
                    "SELECT kp_match_status FROM questions WHERE id=?", (qid,)).fetchone()[0]
                created.append({
                    "id": qid,
                    "card_no": item["card_no"],
                    "question_no": item["question_no"],
                    "duplicate_of": dup["id"] if dup else None,
                    "collection_status": collection_status,
                    "knowledge_point_links": [{
                        "id": link["id"], "name": link["name"],
                        "external_id": ext_by_id.get(link["id"]),
                        "is_primary": link["is_primary"],
                    } for link in db_links],
                    "knowledge_points_unlinked": item["knowledge_points_unlinked"],
                    "kp_match_status": kp_status,
                    "source_image": source_image,
                    "source_images": source_image_rels,
                    "figure_images": figure_image_rels,
                    "source_image_count": len(source_image_rels),
                    "figure_image_count": len(figure_image_rels),
                    "attachment_count": len(set(source_image_rels + figure_image_rels)),
                })

            out = {
                "created_count": len(created),
                "question_ids": [q["id"] for q in created],
                "questions": created,
                "collection_status": collection_status,
                "source_image": source_image,
                "source_images": source_image_rels,
                "source_image_count": len(source_image_rels),
                "figure_image_count": sum(q["figure_image_count"] for q in created),
                "attachment_count": len(image_registry),
                "idempotent_replay": False,
                "message": (
                    f"已直接入库 {len(created)} 道错题。" if body.confirm else
                    f"已建 {len(created)} 道待确认错题，请家长在系统里核对后点录入。"),
            }
            c.execute(
                """INSERT INTO assistant_wrong_question_requests (
                     request_id, profile_id, subject, source_title, source_date,
                     confirm, question_ids, response_json, created_by)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (request_id, body.profile_id, subject, source_title, source_date,
                 1 if body.confirm else 0,
                 json.dumps(out["question_ids"]), json.dumps(out, ensure_ascii=False),
                 _user.get("username", "")))
            c.commit()
        except Exception:
            for written_path in written_paths:
                written_path.unlink(missing_ok=True)
            raise
        return out


@app.post("/api/questions/{qid}/re-recognize")
async def re_recognize(qid: int, profile: int = Query(...), _user=Depends(current_user)):
    """重试识别：用已存的图再调一次视觉，不用重新上传。
    待切题（没切片）用暂存的整张图重认，模型这次给了坐标就自动切出切片；
    已切过的题用切片重认，只改文本、不动原图。
    失败也返回 200 + status=failed（和上传同一口径），前端直接按核对卡重渲染，
    429 时卡上照样显示“等一两分钟再点重试，不要连点”。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
    # 老行兜底（切图功能上线前上传的）：original_image 里是整张图、不是
    # 切片（original_sliced=0 且不是 *-crop.jpg），按待切题处理——拿它
    # 当切题源重认，不要原样保留当切片。
    if (not q["needs_manual_crop"]) and q["original_image"] \
            and not q["original_sliced"] \
            and not q["original_image"].endswith("-crop.jpg"):
        q = dict(q)
        q["needs_manual_crop"] = 1
        q["source_image"] = q["original_image"]
        q["original_image"] = ""
    src_rel = q["source_image"] or q["original_image"]
    if not src_rel and (q["question_text"] or "").strip() \
            and not (q["correct_answer"] or "").strip():
        # Word 文本卡没图：失败卡上的“重试识别”也走纯文本识别，不 400。
        return await _text_recognize_card(qid, q, prof)
    if not src_rel:
        raise HTTPException(400, "这道题没有原图，请重新上传")
    path = UPLOAD_DIR / src_rel
    if not path.exists():
        raise HTTPException(400, "原图找不到了，请重新上传")
    cfg = settings.get_llm_config()
    try:
        fields = await llm_mod.vision_extract(str(path), grade=prof["grade"],
                                              subject_hint=q["subject"], config=cfg,
                                              upload_mode=True)
        ai_raw = fields.pop("ai_raw_json", "")
        status = "draft"
        warnings = fields.get("recognition_warnings") or []
        # 多题返回只取第一道重识本行；一道有效题都没有时 fields 置 None，
        # 下面只标 failed，不拿空字段覆盖原题（空题就是这么攒出来的）。
        _items = fields.get("questions")
        if isinstance(_items, list):
            _valid = [it for it in _items
                      if isinstance(it, dict)
                      and (str(it.get("question_text") or "").strip()
                           or str(it.get("student_answer") or "").strip())]
            fields = _valid[0] if _valid else None
    except Exception as e:
        msg = str(e)
        if "超时" in msg:
            warnings = ["识别超时，请点“重试识别”，不要重新拍（55 秒内没认完）"]
        elif "限流 429" in msg:
            warnings = [f"GLM 限流了（429），等一两分钟再点“重试识别”，不要连点（{msg}）"]
        else:
            warnings = [f"AI 识别失败：{msg}，请手动填写"]
        fields = {"recognition_warnings": warnings}
        ai_raw = warnings[0]
        status = "failed"
    if fields is None:
        # 重识一道有效题都没认出来：只标失败，不动原题文本。
        with conn() as c:
            c.execute(
                """UPDATE questions SET recognition_status='failed', needs_review=1,
                     ai_raw_json=?, updated_at=datetime('now','localtime') WHERE id=?""",
                (ai_raw, qid))
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            d["recognition_warnings"] = warnings or ["没有识别出题目，请手动填写"]
            return d
    needs_review = 1 if (status == "failed" or fields.get("needs_review", True)
                         or fields.get("confidence", "medium") == "low") else 0
    is_wrong = _is_wrong_db(fields.get("is_wrong"))
    # 重识回来的题干是空的（印的题干认不准、只留手写答案）：不拿空题干覆盖
    # 原来已有的题干，只更新答案等其他字段；原来题干也是空的才保持空。
    # 重识回来的新值是空的不拿空值覆盖原来已填好的（确认时人工补的答案、
    # 第二阶段补的步骤），只在新值非空时才更新；题干空时也不覆盖。
    _stem = (fields.get("question_text") or "").strip() or q["question_text"]
    _ca = (fields.get("correct_answer") or "").strip() or q["correct_answer"]
    _kp = fields.get("knowledge_points") or json.loads(q["knowledge_points"] or "[]")
    _steps = fields.get("solution_steps") or json.loads(q["solution_steps"] or "[]")
    # 干净文本防手写字漏网（填空括号里被填上手写答案的，还原成空括号）；
    # 选项同样只认印的。原图底线：已有的切片一律不动；只有待切题、
    # 且这次重认的输入就是整张暂存图时，才按新 bbox 切一张切片出来
    # （模型重认给坐标的退化方案）；配图是新裁的文件，不动原图。
    _sa = str(fields.get("student_answer") or "")
    _stem = _scrub_handwriting_leak(_stem, _sa)
    _opts = [_scrub_handwriting_leak(str(o), _sa)
             for o in (fields.get("options") or []) if str(o).strip()]
    _opts = llm_mod._normalize_options(_opts)
    _figs = json.loads(q["figure_images"] or "[]")
    _orig, _sliced, _need_crop, _src = (q["original_image"], q["original_sliced"],
                                         q["needs_manual_crop"], q["source_image"])
    _orient = q["orientation_status"] or "ok"
    sub = UPLOAD_DIR / str(q["profile_id"])
    if q["needs_manual_crop"] and src_rel == (q["source_image"] or ""):
        crop_dst = sub / f"{uuid.uuid4().hex}-crop.jpg"
        crop_path = _crop_region(path, fields.get("bbox"), crop_dst)
        if crop_path is not None:
            _orig = f"{q['profile_id']}/{crop_path.name}"
            _sliced, _need_crop, _src = 1, 0, ""
    fig_dst = sub / f"{uuid.uuid4().hex}-fig.jpg"
    fig_path = _crop_region(path, fields.get("figure_bbox"), fig_dst)
    if fig_path is not None:
        _figs = [f"{q['profile_id']}/{fig_path.name}"]
    # 答案/区域状态跟着这次重识走：模型给了有效值就用它的，没给留库里的；
    # 刚切出切片、模型却说 ok 的才算 ok，没切出来的 ok 降级（待切 failed）。
    _ans_status = fields.get("answer_status") \
        if fields.get("answer_status") in ("confident", "uncertain", "not_applicable") \
        else ("confident" if _ca.strip() else (q["answer_status"] or "uncertain"))
    _bb_status = fields.get("bbox_status") \
        if fields.get("bbox_status") in ("ok", "uncertain", "failed") \
        else (q["bbox_status"] or "uncertain")
    if not _sliced and _bb_status == "ok":
        _bb_status = "failed" if _need_crop else (q["bbox_status"] or "uncertain")
    with conn() as c:
        c.execute(
            """UPDATE questions SET question_type=?, question_text=?, student_answer=?,
                 correct_answer=?, observed_error=?, error_reason=?, knowledge_points=?,
                 solution_steps=?, recognition_status=?, confidence=?, needs_review=?,
                 is_wrong=?, ai_raw_json=?, options=?, figure_images=?,
                 original_image=?, original_sliced=?, needs_manual_crop=?, source_image=?,
                 orientation_status=?, answer_status=?, bbox_status=?,
                 updated_at=datetime('now','localtime') WHERE id=?""",
            (fields.get("question_type") or "", _stem,
             _sa, _ca,
             fields.get("observed_error") or "", fields.get("error_reason") or "",
             json.dumps(_kp, ensure_ascii=False),
             json.dumps(_steps, ensure_ascii=False),
             status, fields.get("confidence") or "medium", needs_review, is_wrong, ai_raw,
             json.dumps(_opts, ensure_ascii=False),
             json.dumps(_figs, ensure_ascii=False),
             _orig, _sliced, _need_crop, _src, _orient, _ans_status, _bb_status, qid))
        if _orig and _orig != q["original_image"]:
            c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'original')",
                      (qid, _orig))
        # 切完的暂存整张图没人再用就删掉（临时输入不留存；同一张整图可能
        # 还被别的老行拿 original_image 指着，一起算）
        if _src == "" and q["source_image"]:
            still = c.execute("SELECT COUNT(*) FROM questions WHERE source_image=? OR original_image=?",
                              (q["source_image"], q["source_image"])).fetchone()[0]
            if not still:
                (UPLOAD_DIR / q["source_image"]).unlink(missing_ok=True)
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        d["recognition_warnings"] = warnings
        # 重识不新建分析任务：任务上传时已建（去重），这里只改文本和切图。
        return d


async def _text_recognize_card(qid, q, prof):
    """纯文本草稿的识别（Word 按题号切出的文本卡，没图、original_image=''）：
    不传图，只调文本分析补错因/知识点/步骤（复用 Worker 的 _apply_analysis_result，
    只补空字段）；正确答案文本模型不算，留空等家长手填（卡上有提示）。
    返回 (row_dict, warnings)：失败也返回 200 口径，只标 failed、不覆盖原题，
    卡上可再点一次。"""
    cfg = settings.get_llm_config()
    with conn() as c:
        cands = [name for _, name in _kp_candidates(c, q["subject"] or "", prof["grade"])]
        err_types = _error_types(c)
    try:
        res = await llm_mod.analyze_question(
            q["question_text"] or "", q["student_answer"] or "",
            subject=q["subject"] or "", grade=prof["grade"], config=cfg,
            candidate_kps=cands, error_types=err_types,
            correct_answer=(q["correct_answer"] or ""))
    except Exception as e:
        msg = str(e)
        if "限流 429" in msg:
            warnings = [f"GLM 限流了（429），等一两分钟再点“识别错题”，不要连点（{msg}）"]
        else:
            warnings = [f"文本识别失败：{msg}，请手动填写"]
        with conn() as c:
            c.execute(
                """UPDATE questions SET recognition_status='failed', needs_review=1,
                     ai_raw_json=?, updated_at=datetime('now','localtime') WHERE id=?""",
                (warnings[0], qid))
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        d["recognition_warnings"] = warnings
        return d
    with conn() as c:
        _apply_analysis_result(c, qid, res)
        _sync_question_kps(c, qid)
        # 正确答案空着：needs_review=1，卡上提示家长手填（answerHintHtml）。
        c.execute(
            """UPDATE questions SET recognition_status='draft', needs_review=?,
                 updated_at=datetime('now','localtime') WHERE id=?""",
            (1 if not (q["correct_answer"] or "").strip() else 0, qid))
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    d["recognition_warnings"] = []
    return d


@app.post("/api/questions/{qid}/recognize")
async def recognize_card(qid: int, profile: int = Query(...), _user=Depends(current_user)):
    """第二步单题识别（2026-12-03 Tristan 定）：卡片上“识别错题”，拿这张卡的
    单题原图（original_image，一张图就是一道题）再让视觉模型处理一次，只认这一道题。
    Word 文本卡没图：走纯文本识别（_text_recognize_card），不传图，只补错因/
    知识点/步骤，正确答案留空等家长手填，不再必 400。
    能点：有单题原图的草稿卡（original_sliced=1、没待人工切题，还没确认）；
    已确认/已掌握的题、没原图的题点不了，直接 400。做完写回：题干（只认印的字，
    选项也转文字）、孩子答案、正确答案、判对错、错因（当前分类清单 + 待判断，
    不猜）、知识点（只从标准库候选里选，1 主最多 2 辅，匹配不上标准库的名字
    直接丢掉、不编新词）、单题原图路径不动（原图底线：只改文本，不动原图文件）。
    识别失败（超时/限流/没返回可用内容）也返回 200 + recognition_status=
    'failed' + 原因（和上传/重识同一口径），不拿空字段覆盖原题，卡上可再点
    一次重试。识别本身不建分析任务：确认时才建（补步骤，见 confirm）。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
    if q["recognition_status"] in ("confirmed", "mastered"):
        raise HTTPException(400, "已确认/已掌握的题不用再识别")
    if not q["original_image"] and (q["question_text"] or "").strip() \
            and not (q["correct_answer"] or "").strip():
        return await _text_recognize_card(qid, q, prof)
    if q["needs_manual_crop"] or not q["original_image"] or not q["original_sliced"]:
        raise HTTPException(400, "这张卡片还没有单题原图，先重新上传再识别")
    path = UPLOAD_DIR / q["original_image"]
    if not path.exists():
        raise HTTPException(400, "单题原图找不到了，请重新上传")
    orig_rel = q["original_image"]
    cfg = settings.get_llm_config()
    with conn() as c:
        cands = [name for _, name in _kp_candidates(c, q["subject"] or "", prof["grade"])]
        err_types = _error_types(c)
    try:
        res = await llm_mod.vision_recognize_card(
            str(path), subject=q["subject"] or "", grade=prof["grade"],
            config=cfg, candidate_kps=cands, error_types=err_types)
        ai_raw = res.pop("ai_raw_json", "")
    except Exception as e:
        msg = str(e)
        if "超时" in msg:
            warnings = ["单题识别超时，请再点一次“识别错题”，不要重新拍（55 秒内没认完）"]
        elif "限流 429" in msg:
            warnings = [f"GLM 限流了（429），等一两分钟再点“识别错题”，不要连点（{msg}）"]
        else:
            warnings = [f"单题识别失败：{msg}，请手动填写"]
        with conn() as c:
            c.execute(
                """UPDATE questions SET recognition_status='failed', needs_review=1,
                     ai_raw_json=?, updated_at=datetime('now','localtime') WHERE id=?""",
                (warnings[0], qid))
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        d["recognition_warnings"] = warnings
        return d
    with conn() as c:
        d = _apply_recognize_result(c, q, res, ai_raw, prof)
    assert d["original_image"] == orig_rel  # 原图路径不动
    return d


async def _read_image_upload(file, label="配图"):
    """编辑图片上传的统一校验（新增/替换配图、来源图、单题原图同一口径）：
    只支持 JPG/PNG/WebP/HEIC、≤5MB，HEIC 转 JPEG（_decode_upload_image）。
    返回 (bytes, ext)。"""
    filename = (file.filename or "").lower()
    if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        raise HTTPException(400, f"{label}只支持 JPG/PNG/WebP/HEIC 图片")
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "文件超过 5MB")
    return _decode_upload_image(raw, filename)


def _editor_name(user):
    return (user or {}).get("username", "") if isinstance(user, dict) else ""


def _sync_attachment_path(c, qid, file_type, old, new):
    """attachments 同步：旧路径那一行改成新路径（只改一行，同题同类型还有
    其他图——如整页多张 source——不动）；没有对应行就补插一行。"""
    if old:
        row = c.execute(
            """SELECT id FROM attachments
               WHERE question_id=? AND file_type=? AND file_path=?
               ORDER BY id LIMIT 1""", (qid, file_type, old)).fetchone()
        if row:
            c.execute("UPDATE attachments SET file_path=? WHERE id=?", (new, row["id"]))
            return
    c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,?)",
              (qid, new, file_type))


@app.post("/api/questions/{qid}/figure")
async def upload_figure(qid: int, profile: int = Query(...),
                        file: UploadFile = File(...), _user=Depends(current_user)):
    """补充配图（2026-12-03 Tristan 定，2026-12-05 改追加）：AI 没截出配图、
    或截得不对时，家长自己传一张该题的配图（截图），补到这道题上；一道题可
    配多张，新传的追加到已有配图后面，不覆盖、不删旧图（只留一张是旧口径，
    已改）。不走 AI、不改文本和审核状态。只支持 JPG/PNG/WebP、≤5MB，
    和其他图片入口同一口径。已入库（含已掌握）的题也能改图，记编辑留痕。"""
    with conn() as c:
        get_question(c, qid, profile)
    raw, _ext = await _read_image_upload(file, "配图")
    sub, name, rel, _orient = _direct_entry_save_image(
        profile, raw, _ext)
    with conn() as c:
        q = get_question(c, qid, profile)
        old = _json_str_list(q["figure_images"])
        new = old + [rel] if rel not in old else old
        c.execute("UPDATE questions SET figure_images=?, updated_at=datetime('now','localtime') WHERE id=?",
                  (json.dumps(new, ensure_ascii=False), qid))
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'figure')",
                  (qid, rel))
        _log_edit(c, qid, profile, "figure_images",
                  json.dumps(old, ensure_ascii=False),
                  json.dumps(new, ensure_ascii=False), _editor_name(_user))
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    d["recognition_warnings"] = []
    return _with_analysis_block(d)


@app.post("/api/questions/{qid}/figure/replace")
async def replace_figure(qid: int, profile: int = Query(...),
                         file: str = Query(...),
                         upload: UploadFile = File(..., alias="file"),
                         _user=Depends(current_user)):
    """替换一张已有配图：file 是旧配图相对路径（figure_images 里那一项，
    不在列表里 404），multipart 的 file 是新图；新图占旧图原来的位置，
    attachments 同步、记编辑留痕。旧文件在 DB 提交后走 _unlink_orphan_files
    清理——其他题还在共用同一文件时不删。已掌握的题也能换。"""
    with conn() as c:
        q = get_question(c, qid, profile)
    if file not in _json_str_list(q["figure_images"]):
        raise HTTPException(404, "这张配图不在这道题上")
    raw, _ext = await _read_image_upload(upload, "配图")
    sub, name, rel, _orient = _direct_entry_save_image(profile, raw, _ext)
    try:
        with conn() as c:
            q = get_question(c, qid, profile)
            old = _json_str_list(q["figure_images"])
            if file not in old:
                raise HTTPException(404, "这张配图不在这道题上")
            new = list(old)
            new[new.index(file)] = rel  # 只换这一处，位置不变
            c.execute("UPDATE questions SET figure_images=?, updated_at=datetime('now','localtime') WHERE id=?",
                      (json.dumps(new, ensure_ascii=False), qid))
            _sync_attachment_path(c, qid, "figure", file, rel)
            _log_edit(c, qid, profile, "figure_images",
                      json.dumps(old, ensure_ascii=False),
                      json.dumps(new, ensure_ascii=False), _editor_name(_user))
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    except Exception:
        _unlink_orphan_files([rel])  # 没写进库的新图不留孤儿文件
        raise
    _unlink_orphan_files([file])  # 提交后再清：共用图还有引用时它会保留
    d["recognition_warnings"] = []
    return _with_analysis_block(d)


@app.delete("/api/questions/{qid}/figure")
def delete_figure(qid: int, profile: int = Query(...), file: str = Query(...),
                  _user=Depends(current_user)):
    """逐张删配图（2026-12-05 Tristan 定）：多张配图里删掉不要的那一张，
    只删这一张的记录，不影响其他配图和题目文本。file 是配图相对路径
    （figure_images 里那一项）；不在列表里 404。文件在 DB 提交后走
    _unlink_orphan_files 清理，其他题共用同一文件时不误删。已掌握的题
    也能删，记编辑留痕。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        figs = _json_str_list(q["figure_images"])
        if file not in figs:
            raise HTTPException(404, "这张配图不在这道题上")
        rest = [f for f in figs if f != file]
        c.execute("UPDATE questions SET figure_images=?, updated_at=datetime('now','localtime') WHERE id=?",
                  (json.dumps(rest, ensure_ascii=False), qid))
        c.execute("DELETE FROM attachments WHERE question_id=? AND file_type='figure' AND file_path=?",
                  (qid, file))
        _log_edit(c, qid, profile, "figure_images",
                  json.dumps(figs, ensure_ascii=False),
                  json.dumps(rest, ensure_ascii=False), _editor_name(_user))
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    _unlink_orphan_files([file])
    d["recognition_warnings"] = []
    return _with_analysis_block(d)


# 来源图 / 单题原图编辑：kind=source → source_image，kind=original →
# original_image；attachments 里 file_type 同名。替换/新增走 POST、清空走
# DELETE，旧文件都走 _unlink_orphan_files（共用图不误删），都记编辑留痕。
_IMAGE_KINDS = {"source": ("source_image", "来源图"),
                "original": ("original_image", "单题原图")}


def _image_kind_field(kind):
    if kind not in _IMAGE_KINDS:
        raise HTTPException(400, "kind 只能是 source（来源图）或 original（单题原图）")
    return _IMAGE_KINDS[kind]


@app.post("/api/questions/{qid}/image")
async def replace_question_image(qid: int, profile: int = Query(...),
                                 kind: str = Query(...),
                                 file: UploadFile = File(...),
                                 _user=Depends(current_user)):
    """替换或新增设置来源图/单题原图：原来有图就换掉（旧文件 orphan 清理，
    共用不删），原来没有就直接设置。attachments 对应行更新或插入，记留痕。
    设置单题原图时 original_sliced 置 1（这就是单题图，卡片上能显示）；
    needs_manual_crop 不动。已掌握的题也能改。"""
    field, label = _image_kind_field(kind)
    with conn() as c:
        get_question(c, qid, profile)
    raw, _ext = await _read_image_upload(file, label)
    sub, name, rel, _orient = _direct_entry_save_image(profile, raw, _ext)
    old = ""
    try:
        with conn() as c:
            q = get_question(c, qid, profile)
            old = q[field] or ""
            if kind == "original":
                c.execute("""UPDATE questions SET original_image=?, original_sliced=1,
                             updated_at=datetime('now','localtime') WHERE id=?""",
                          (rel, qid))
            else:
                c.execute(f"""UPDATE questions SET {field}=?,
                              updated_at=datetime('now','localtime') WHERE id=?""",
                          (rel, qid))
            _sync_attachment_path(c, qid, kind, old, rel)
            _log_edit(c, qid, profile, field, old, rel, _editor_name(_user))
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    except Exception:
        _unlink_orphan_files([rel])
        raise
    if old:
        _unlink_orphan_files([old])
    d["recognition_warnings"] = []
    return _with_analysis_block(d)


@app.delete("/api/questions/{qid}/image")
def delete_question_image(qid: int, profile: int = Query(...),
                          kind: str = Query(...),
                          _user=Depends(current_user)):
    """清空来源图/单题原图：字段置空、attachments 对应行删除、文件 orphan
    清理（共用不删）、记编辑留痕。清单题原图时 original_sliced 置 0，
    needs_manual_crop 不动。原来就没有图时直接回当前题（幂等）。"""
    field, _label = _image_kind_field(kind)
    with conn() as c:
        q = get_question(c, qid, profile)
        old = q[field] or ""
        if old:
            if kind == "original":
                c.execute("""UPDATE questions SET original_image='', original_sliced=0,
                             updated_at=datetime('now','localtime') WHERE id=?""", (qid,))
            else:
                c.execute(f"""UPDATE questions SET {field}='',
                              updated_at=datetime('now','localtime') WHERE id=?""", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=? AND file_type=? AND file_path=?",
                      (qid, kind, old))
            _log_edit(c, qid, profile, field, old, "", _editor_name(_user))
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    if old:
        _unlink_orphan_files([old])
    d["recognition_warnings"] = []
    return _with_analysis_block(d)


class CropBody(BaseModel):
    profile: int
    bbox: list[float]  # [x, y, w, h]，0-1000 相对坐标


@app.post("/api/questions/{qid}/crop")
def manual_crop(qid: int, body: CropBody, _user=Depends(current_user)):
    """人工切题（框选裁剪，借鉴 ZhiTi 的框选切题）：模型没给坐标的题，家长
    在审核页框选这道题的区域裁出单题原图；切完才能过审。
    只裁出新切片存为 original_image；整张临时原图（source_image）在没人再用
    时删掉；已有的切片/文本一律不动。"""
    with conn() as c:
        q = get_question(c, qid, body.profile)
        if not q["needs_manual_crop"]:
            raise HTTPException(400, "这道题已经切过，不用再切")
        src = q["source_image"]
        if not src:
            raise HTTPException(400, "这道题没有待切的原图，请重新上传")
        path = UPLOAD_DIR / src
        if not path.exists():
            raise HTTPException(400, "待切原图找不到了，请重新上传")
    bbox = llm_mod._parse_bbox(body.bbox)
    if not bbox:
        raise HTTPException(400, "框选区域不合法")
    dst = UPLOAD_DIR / str(q["profile_id"]) / f"{uuid.uuid4().hex}-crop.jpg"
    crop_path = _crop_region(path, bbox, dst)
    if crop_path is None:
        raise HTTPException(400, "裁剪失败，请重新框选")
    rel = f"{q['profile_id']}/{crop_path.name}"
    with conn() as c:
        c.execute("""UPDATE questions SET original_image=?, original_sliced=1,
                     needs_manual_crop=0, source_image='', bbox_status='ok',
                     updated_at=datetime('now','localtime') WHERE id=?""", (rel, qid))
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'original')",
                  (qid, rel))
        still = c.execute("SELECT COUNT(*) FROM questions WHERE source_image=?", (src,)).fetchone()[0]
    if not still:
        (UPLOAD_DIR / src).unlink(missing_ok=True)
    with conn() as c:
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


@app.post("/api/questions/{qid}/figure-crop")
def figure_crop(qid: int, body: CropBody, _user=Depends(current_user)):
    """人工框选配图（2026-12-03 Tristan 定，2026-12-05 改追加）：前端展示整页图
    （paper 行存在 source_image 里）或原图（其他行是 original_image），用户在
    图上拖出一个框，点保存，后端按框裁剪、保存为该题的配图；一道题可配多张，
    新框出来的追加到已有配图后面，不覆盖、不删旧图。不走 AI、不改文本和审核
    状态。源图只取该题自己存的 source_image/original_image，不接受前端传路径；
    框选不合法/裁剪失败 400。已掌握的题也能改，记编辑留痕。"""
    with conn() as c:
        q = get_question(c, qid, body.profile)
    src = q["source_image"] or q["original_image"]
    if not src:
        raise HTTPException(400, "这道题没有可框选的原图，请先传配图")
    path = UPLOAD_DIR / src
    if not path.exists():
        raise HTTPException(400, "原图找不到了，请重新上传")
    bbox = llm_mod._parse_bbox(body.bbox)
    if not bbox:
        raise HTTPException(400, "框选区域不合法")
    dst = UPLOAD_DIR / str(q["profile_id"]) / f"{uuid.uuid4().hex}-fig.jpg"
    fig_path = _crop_region(path, bbox, dst)
    if fig_path is None:
        raise HTTPException(400, "裁剪失败，请重新框选")
    rel = f"{q['profile_id']}/{fig_path.name}"
    with conn() as c:
        q = get_question(c, qid, body.profile)
        old = _json_str_list(q["figure_images"])
        new = old + [rel] if rel not in old else old
        c.execute("UPDATE questions SET figure_images=?, updated_at=datetime('now','localtime') WHERE id=?",
                  (json.dumps(new, ensure_ascii=False), qid))
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'figure')",
                  (qid, rel))
        _log_edit(c, qid, body.profile, "figure_images",
                  json.dumps(old, ensure_ascii=False),
                  json.dumps(new, ensure_ascii=False), _editor_name(_user))
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    d["recognition_warnings"] = []
    return _with_analysis_block(d)



class CropNewBody(BaseModel):
    profile: int
    subject: str = "数学"
    source_image: str  # 上传时留下的整张图/页图相对路径，如 "1/xxx.jpg"
    bbox: list[float]  # [x, y, w, h]，0-1000 相对坐标


@app.post("/api/questions/crop-new")
def crop_new_card(body: CropNewBody, _user=Depends(current_user)):
    """源图人工切题出卡片（两步录入第一步）：切题没切出来的题不建空卡，
    整张图留在上传结果里给人工框选；框选切好后调这个接口，按框选区域裁出
    切片、新建一张卡片（空文本，第二步单题识别再填）。
    source_image 必须是该档案下的上传文件；框选不合法/裁剪失败 400。"""
    with conn() as c:
        prof = get_profile(c, body.profile)
    if body.subject not in profile_subjects(prof):
        raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
    rel = (body.source_image or "").strip()
    if not rel.startswith(f"{body.profile}/") or ".." in rel:
        raise HTTPException(400, "待切原图路径不合法")
    path = UPLOAD_DIR / rel
    if not path.exists():
        raise HTTPException(400, "待切原图找不到了，请重新上传")
    bbox = llm_mod._parse_bbox(body.bbox)
    if not bbox:
        raise HTTPException(400, "框选区域不合法")
    dst = UPLOAD_DIR / str(body.profile) / f"{uuid.uuid4().hex}-crop.jpg"
    crop_path = _crop_region(path, bbox, dst)
    if crop_path is None or crop_path.stat().st_size == 0:
        raise HTTPException(400, "裁剪失败，请重新框选")
    crop_rel = f"{body.profile}/{crop_path.name}"
    with conn() as c:
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_text,
                 student_answer, correct_answer, original_image, recognition_status,
                 confidence, needs_review, is_wrong, ai_raw_json,
                 collection_status, analysis_status, options, figure_images,
                 muse_reviewed, parent_reviewed, original_sliced, needs_manual_crop,
                 source_image, orientation_status, answer_status, bbox_status,
                 confirmed_answer)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (body.profile, body.subject, "", "", "", crop_rel, "draft", "medium", 0, None, "",
             "pending_collected", "pending", "[]", "[]", 0, 0, 1, 0, "", "ok",
             "uncertain", "ok", ""))
        qid = cur.lastrowid
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'original')",
                  (qid, crop_rel))
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


class DirectFromSourceBody(BaseModel):
    profile: int
    subject: str = "数学"
    source_image: str  # 切不出来留下的整张图相对路径，如 "1/xxx.jpg"


@app.post("/api/questions/direct-from-source")
async def direct_from_source(body: DirectFromSourceBody, _user=Depends(current_user)):
    """直接识别兜底（人工切题卡上）：切不出来时整张图当一道题，直接调单题
    识别建卡；识别失败也留卡（recognition_status='failed'），卡上可重试
    识别或手动填，不让用户卡死。"""
    with conn() as c:
        prof = get_profile(c, body.profile)
    if body.subject not in profile_subjects(prof):
        raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
    rel = (body.source_image or "").strip()
    if not rel.startswith(f"{body.profile}/") or ".." in rel:
        raise HTTPException(400, "待切原图路径不合法")
    path = UPLOAD_DIR / rel
    if not path.exists():
        raise HTTPException(400, "待切原图找不到了，请重新上传")
    cfg = settings.get_llm_config()
    with conn() as c:
        q = _insert_single_draft(c, body.profile, body.subject, rel, "ok")
    d, _w = await _recognize_single_upload(str(path), q["id"], prof, cfg)
    return d


@app.post("/api/questions/{qid}/direct-recognize")
async def direct_recognize_card(qid: int, profile: int = Query(...),
                                _user=Depends(current_user)):
    """直接识别兜底（待人工切题的草稿卡上）：暂存整张图直接当这道题的单题
    原图，再调单题识别填文本；识别失败也留卡，不拿空字段覆盖原题。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
    if not q["needs_manual_crop"] or not q["source_image"]:
        raise HTTPException(400, "这道题已经切过，不用直接识别")
    path = UPLOAD_DIR / q["source_image"]
    if not path.exists():
        raise HTTPException(400, "待切原图找不到了，请重新上传")
    cfg = settings.get_llm_config()
    with conn() as c:
        c.execute("""UPDATE questions SET original_image=?, original_sliced=1,
                     needs_manual_crop=0, source_image='',
                     updated_at=datetime('now','localtime') WHERE id=?""",
                  (q["source_image"], qid))
    d, _w = await _recognize_single_upload(str(path), qid, prof, cfg)
    return d


class RotateBody(BaseModel):
    profile: int
    direction: str  # 'left' 逆时针 90° / 'right' 顺时针 90°


@app.post("/api/questions/{qid}/rotate")
def rotate_question_image(qid: int, body: RotateBody, _user=Depends(current_user)):
    """审核页手动摆正原图：点左转/右转 90°，图片文件原地转、保存后生效。
    只动图片文件：文本、知识点、错因、判题、确认状态一律不动。
    有切片就转切片（original_image），没切片的待切题转暂存整张图
    （source_image），切题框选看到的就是摆正后的图。转完方向状态记
    'confirmed'（人工确认过方向），“方向待确认”标记随之消失。"""
    if body.direction not in ("left", "right"):
        raise HTTPException(400, "方向只能是 left（左转 90°）或 right（右转 90°）")
    with conn() as c:
        q = get_question(c, qid, body.profile)
    rel = q["original_image"] or q["source_image"]
    if not rel:
        raise HTTPException(400, "这道题没有原图可转，请重新上传")
    path = UPLOAD_DIR / rel
    if not path.exists():
        raise HTTPException(400, "原图找不到了，请重新上传")
    if not _rotate_image_file(path, body.direction):
        raise HTTPException(400, "旋转失败，请重试")
    with conn() as c:
        c.execute("""UPDATE questions SET orientation_status='confirmed',
                     updated_at=datetime('now','localtime') WHERE id=?""", (qid,))
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


class ConfirmBody(BaseModel):
    question_text: str
    student_answer: str = ""
    correct_answer: str
    subject: str | None = None
    question_type: str | None = None
    observed_error: str | None = None
    error_reason: str | None = None
    knowledge_points: list[str] | None = None
    # 从知识库挑的关联条目 ID（最多 5 个）：给了就按 ID 建关联（第 1 个为主），
    # 没给（None）就按 knowledge_points 名字走老匹配；空列表=不改关联、走名字匹配。
    knowledge_point_ids: list[str] | None = None
    solution_steps: list[str] | None = None
    difficulty: str | None = None
    error_type: str | None = None
    error_type_secondary: str | None = None
    options: list[str] | None = None
    is_wrong: bool | None = None
    teaching_feedback: str | None = None
    # 2026-12-06：录入卡手填的题目解析/题目知识点/备注，空=留库里的值（不覆盖
    # AI 已给的），和 error_reason/knowledge_points 同一口径。
    explanation: str | None = None
    topic_knowledge_points: list[str] | None = None
    user_note: str | None = None


@app.post("/api/questions/{qid}/confirm")
async def confirm_question(qid: int, body: ConfirmBody, profile: int = Query(...)):
    """收录确认：识别确认（内容改好）+ 收录确认（勾选进题库）两步在前端分开，
    这里是收录确认：题目必填；正确答案空着也能确认进库进复习（Word 文本卡/
    文本识别算不出答案时，家长先确认、之后在错题列表里补，确认响应里带
    confirm_hint 提示手填，不要静默 400）；答案空着时答案状态记 uncertain，
    不谎称 confident，等家长补上答案后再变 confident。
    分析任务上传时已建，这里只补建（去重）。确认时空提交的错因/知识点/
    步骤不覆盖 Worker 已补好的值。
    判重只提示、不自动删、不自动合并；知识点按标准库匹配建关联。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
        # 错因以库里分类为准：清单里的原样，不在清单里的归待判断（不 400 拦入库）；
        # 归一后的值写回 body，后面 UPDATE / 人工标记都用归一后的值。
        if body.error_type is not None:
            body.error_type = _check_error_type(body.error_type, c)
        et = body.error_type or ""
        et2 = (_check_error_type_secondary(body.error_type_secondary, et, c)
               if body.error_type_secondary is not None else "")
        if body.subject is not None and body.subject not in profile_subjects(prof):
            raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
        if q["recognition_status"] == "mastered":
            raise HTTPException(400, "已掌握的题不用再确认")
        had_success = c.execute(
            "SELECT 1 FROM ai_tasks WHERE question_id=? AND task_type='analysis' AND status='success'",
            (qid,)).fetchone() or (q["analysis_status"] == "success")
        # 视觉识别已把分析做完的卡（analysis_status='success'，整页识别路径在
        # 写回时已标 success）：确认时不再新建 analysis 任务跑第二遍——视觉给
        # 的字段就是最终的，后台 analyze_question 只会补空字段，白跑一次还可能
        # 把状态先翻回 pending。文本录入/单题上传等 pending 的卡照旧建任务。
        dup = _find_duplicate(c, profile, body.question_text, exclude_id=qid)
        # 分析补的字段（错因/知识点/步骤）是 Worker 在上传后异步填的：确认表单
        # 可能是 Worker 填完之前渲染的，空值提交不能把刚补好的覆盖掉——空值
        # 一律按“没填”处理，留库里的值；想清掉改完再走编辑接口。
        err_eff = body.error_reason if (body.error_reason or "").strip() else None
        kp_eff = body.knowledge_points if body.knowledge_points else None
        steps_eff = body.solution_steps if body.solution_steps else None
        expl_eff = body.explanation if (body.explanation or "").strip() else None
        tkp_eff = body.topic_knowledge_points if body.topic_knowledge_points else None
        note_eff = body.user_note if (body.user_note or "").strip() else None
        c.execute(
            """UPDATE questions SET question_text=?, student_answer=?, correct_answer=?,
                 subject=COALESCE(?,subject), question_type=COALESCE(?,question_type),
                 observed_error=COALESCE(?,observed_error), error_reason=COALESCE(?,error_reason),
                 teaching_feedback=COALESCE(?,teaching_feedback),
                 explanation=COALESCE(?,explanation),
                 topic_knowledge_points=COALESCE(?,topic_knowledge_points),
                 user_note=COALESCE(?,user_note),
                 knowledge_points=COALESCE(?,knowledge_points),
                 solution_steps=COALESCE(?,solution_steps),
                 difficulty=COALESCE(?,difficulty), error_type=COALESCE(?,error_type),
                 error_type_secondary=COALESCE(?,error_type_secondary),
                 error_type_manual=CASE WHEN ? THEN 1 ELSE error_type_manual END,
                 kp_manual=CASE WHEN ? THEN 1 ELSE kp_manual END,
                 recognition_status='confirmed', interval_stage=0,
                 next_review_date=?, needs_review=0,
                 parent_reviewed=1, confirmed_answer=?, answer_status=?,
                 analysis_status=?,
                 updated_at=datetime('now','localtime') WHERE id=?""",
            (body.question_text, body.student_answer, body.correct_answer,
             body.subject, body.question_type, body.observed_error, err_eff,
             body.teaching_feedback,
             expl_eff,
             json.dumps(tkp_eff, ensure_ascii=False) if tkp_eff is not None else None,
             note_eff,
             json.dumps(kp_eff, ensure_ascii=False) if kp_eff is not None else None,
             json.dumps(steps_eff, ensure_ascii=False) if steps_eff is not None else None,
             body.difficulty, body.error_type,
             et2 if body.error_type_secondary is not None else None,
             1 if (body.error_type or "").strip() else 0,
             1 if (body.knowledge_points or body.knowledge_point_ids) else 0,
             (date.today() + timedelta(days=1)).isoformat(),
             body.correct_answer,
             "confident" if body.correct_answer.strip() else "uncertain",
             "success" if had_success else "pending", qid))
        # 家长确认即正式收录（2026-12-03 Tristan 定：只认家长这一道确认，
        # Muse 审核不再是关卡）：确认时可改选项、判题；_maybe_admit 只看家长确认
        if body.options is not None:
            _opts = [_scrub_handwriting_leak(str(o), body.student_answer or "")
                     for o in body.options if str(o).strip()]
            _opts = llm_mod._normalize_options(_opts)
            c.execute("UPDATE questions SET options=? WHERE id=?",
                      (json.dumps(_opts, ensure_ascii=False), qid))
        if body.is_wrong is not None:
            c.execute("UPDATE questions SET is_wrong=? WHERE id=?",
                      (1 if body.is_wrong else 0, qid))
        else:
            # 家长没显式改判题：保留库里已有的判（AI 的判 / 前次家长判），
            # 程序不按孩子答案和确认答案的字符串比对重算。
            pass
        _maybe_admit(c, qid)
        if dup:
            _link_duplicate(c, qid, dup["id"])
        task = _create_analysis_task(c, qid) if not had_success else None
        if body.knowledge_point_ids:
            # 家长在卡上从知识库挑了条目：按 ID 建关联；名字里没链上库的
            # 自由文本（老数据）当 extra_names 保留，不丢。q 是 UPDATE 前的旧行，
            # 科目可能刚改过，重取再校验。
            q = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            _linked_names = _set_question_kps_validated(
                c, q, prof, body.knowledge_point_ids,
                extra_names=[n for n in (kp_eff or [])])
            c.execute("UPDATE questions SET kp_match_status='matched' WHERE id=?", (qid,))
        else:
            _sync_question_kps(c, qid)
        out = _attach_kp_links(c, row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()))
    out["duplicate_of"] = dup["id"] if dup else None
    _dup_label = {"confirmed": "已确认", "mastered": "已掌握", "draft": "未入库",
                  "failed": "识别失败（未入库）"}.get(dup["recognition_status"], "") if dup else ""
    out["duplicate_warning"] = (f"发现相似错题（第 {dup['id']} 题·{_dup_label}，题干相同或前 30 字相同），"
                                f"已关联到该题；不想收录可以取消。" if dup else "")
    if not (body.correct_answer or "").strip():
        out["confirm_hint"] = "正确答案还没填：已先进复习，记得在错题列表里编辑补上。"
    out["analysis_task"] = task
    if task:
        asyncio.create_task(_ai_worker_kick())
    return out


class BatchConfirmItem(ConfirmBody):
    id: int


class BatchConfirmBody(BaseModel):
    profile: int
    items: list[BatchConfirmItem]


@app.post("/api/questions/batch-confirm")
async def batch_confirm_questions(body: BatchConfirmBody):
    """批量确认：一次请求确认一批未确认题（2026-12-04 串行扫查修卡顿）。

    根因：确认勾选 / 一键全部录入曾逐个串行调单条 /confirm，31 道题 = 31 次
    请求，页面要等很久。现一次请求、后端循环复用单条确认逻辑；失败的一道
    只记进 failed，不影响其他道，worker 在最后踢一次。单条 /confirm 的
    校验（已掌握、科目不在范围、跨档案）逐道照常生效；没题干、待人工切题
    不再拦入库（2026-12-05 17:37 Tristan 定：错题卡不需要待确认）。
    全局登录中间件已拦未登录，和单条接口一致。"""
    if not body.items:
        raise HTTPException(400, "请先勾选要确认的题")
    if len(body.items) > 200:
        raise HTTPException(400, "一次最多批量确认 200 道题")
    confirmed, failed, hints, dup_warnings = [], [], [], []
    need_kick = False
    for it in body.items:
        try:
            out = await confirm_question(it.id, it, profile=body.profile)
        except HTTPException as e:
            failed.append({"id": it.id, "reason": e.detail})
            continue
        confirmed.append(it.id)
        if out.get("analysis_task"):
            need_kick = True
        if out.get("confirm_hint"):
            hints.append(out["confirm_hint"])
        if out.get("duplicate_warning"):
            dup_warnings.append(out["duplicate_warning"])
    if need_kick:
        asyncio.create_task(_ai_worker_kick())
    return {"confirmed": confirmed, "failed": failed,
            "confirm_hints": hints, "duplicate_warnings": dup_warnings}


# ---------- today / reviews ----------
@app.get("/api/today")
def today(profile: int = Query(...)):
    """旧接口保留兼容：不限量——有多少到期题返回多少，不按题量/时间截断。"""
    with conn() as c:
        prof = get_profile(c, profile)
        today_s = date.today().isoformat()
        cands = _review_candidates(c, profile, today_s)
        out = []
        for r in cands:
            d = row2dict(r)
            d.pop("_prio", None)
            d.pop("_key2", None)
            out.append(d)
        return {"profile": profile_out(prof), "date": today_s,
                "total_due": len(cands), "questions": out}


class ReviewBody(BaseModel):
    question_id: int
    profile: int
    result: str  # correct / wrong
    duration_seconds: int = 0
    idempotency_key: str | None = None


@app.post("/api/reviews")
def submit_review(body: ReviewBody):
    """旧复习提交路径保留兼容：内部走统一业务函数 apply_review_result。"""
    if body.result not in ("correct", "wrong"):
        raise HTTPException(400, "result 只能是 correct/wrong")
    with conn() as c:
        q = get_question(c, body.question_id, body.profile)
        dup, review, _q = apply_review_result(
            c, q, body.result, session_id=None,
            duration_seconds=body.duration_seconds,
            idempotency_key=body.idempotency_key)
        return {"duplicate": dup, "review": review}


# ---------- P0 错题库管理：管理状态 / 难度 / 编辑留痕 ----------
# 难度已在 questions.difficulty（simple=简单 / normal=中等 / hard=困难，默认
# normal）：不另加列，AI 初判留空时默认中等，家长可改；难度和复习优先级分开，
# 优先级只用 interval_stage + 复习状态，不另设字段。
DIFFICULTY_LABELS = {"simple": "简单", "normal": "中等", "hard": "困难"}
# 管理复习状态（派生视图，不另设列，单一事实来源仍是 mastery_status /
# review_status / interval_stage，复习引擎只认这三者）：
#   pending 待复习：0 档未开始；reviewing 复习中：1–2 档；
#   consolidating 待巩固：3–5 档；mastered 已掌握：mastery_status=mastered
#   或 review_status=archived（走完 6 档归档）。
MANAGE_STATUSES = ("pending", "reviewing", "consolidating", "mastered")
MANAGE_STATUS_LABELS = {"pending": "待复习", "reviewing": "复习中",
                        "consolidating": "待巩固", "mastered": "已掌握"}


def _manage_status(q):
    if (q["mastery_status"] or "") == "mastered" or (q["review_status"] or "") == "archived":
        return "mastered"
    stage = q["interval_stage"] or 0
    if stage >= 3:
        return "consolidating"
    if stage >= 1:
        return "reviewing"
    return "pending"


def _manage_status_sql(status):
    """管理状态 → questions 表上的 WHERE 片段（与 _manage_status 同口径）。"""
    if status == "mastered":
        return "(mastery_status='mastered' OR review_status='archived')"
    if status == "consolidating":
        return ("mastery_status<>'mastered' AND review_status<>'archived'"
                " AND interval_stage BETWEEN 3 AND 5")
    if status == "reviewing":
        return ("mastery_status<>'mastered' AND review_status<>'archived'"
                " AND interval_stage BETWEEN 1 AND 2")
    return ("mastery_status<>'mastered' AND review_status<>'archived'"
            " AND interval_stage=0")


def _apply_manage_status(c, qid, status):
    """手动调复习状态：只改既有三字段（stage/mastery/review_status），
    下次复习日按新阶段重算；已掌握同步走 PUT 同一套归档字段。"""
    today_d = date.today()
    if status == "mastered":
        c.execute("""UPDATE questions SET interval_stage=6, mastery_status='mastered',
                     recognition_status='mastered', review_status='archived',
                     next_review_date=NULL, mastered_at=datetime('now','localtime'),
                     archived_at=datetime('now','localtime'),
                     updated_at=datetime('now','localtime') WHERE id=?""", (qid,))
    elif status == "consolidating":
        c.execute("""UPDATE questions SET interval_stage=4, mastery_status='learning',
                     review_status='pending', next_review_date=?,
                     mastered_at='', archived_at='',
                     updated_at=datetime('now','localtime') WHERE id=?""",
                  (next_review_from(today_d, 4), qid))
    elif status == "reviewing":
        c.execute("""UPDATE questions SET interval_stage=1, mastery_status='learning',
                     review_status='pending', next_review_date=?,
                     mastered_at='', archived_at='',
                     updated_at=datetime('now','localtime') WHERE id=?""",
                  (next_review_from(today_d, 1), qid))
    else:  # pending 待复习：回 0 档，今天即到期
        c.execute("""UPDATE questions SET interval_stage=0, mastery_status='learning',
                     review_status='pending', next_review_date=?,
                     mastered_at='', archived_at='',
                     updated_at=datetime('now','localtime') WHERE id=?""",
                  (today_d.isoformat(), qid))


def _log_edit(c, qid, profile_id, field, old, new, by=""):
    old_s, new_s = "" if old is None else str(old), "" if new is None else str(new)
    if old_s == new_s:
        return
    c.execute("""INSERT INTO question_edits
                 (question_id, profile_id, field, old_value, new_value, edited_by)
                 VALUES (?,?,?,?,?,?)""", (qid, profile_id, field, old_s, new_s, by or ""))


def _manage_row(q):
    """管理列表/详情行：原行 + 派生管理状态 + 难度中文。"""
    d = row2dict(q)
    st = _manage_status(q)
    d["manage_status"] = st
    d["manage_status_label"] = MANAGE_STATUS_LABELS[st]
    d["difficulty_label"] = DIFFICULTY_LABELS.get(d.get("difficulty") or "normal", "中等")
    return d


def _check_manage_status(v):
    if v not in MANAGE_STATUSES:
        raise HTTPException(400, "复习状态只能是 pending/reviewing/consolidating/mastered（待复习/复习中/待巩固/已掌握）")
    return v


def _set_question_kps_validated(c, q, prof, kp_ids, extra_names=None):
    """手动归类共用校验+写入（单题接口与批量接口同一份逻辑）：
    每题最多 5 个（第 1 个为主，其余为辅），空列表=清掉全部关联；
    ID 须在标准库且科目一致、适用该孩子年级；同时把知识点名写回
    questions.knowledge_points，并刷新各点统计。extra_names 是没链上库的
    自由文本名（老数据），写回时保留在知识点名列表末尾，不丢。"""
    kp_ids = list(dict.fromkeys(kp_ids or []))
    if len(kp_ids) > 5:
        raise HTTPException(400, "每题最多关联 5 个知识点")
    names = []
    for kid in kp_ids:
        row = c.execute("SELECT * FROM knowledge_points WHERE id=? AND subject=?",
                        (kid, q["subject"])).fetchone()
        if not row:
            raise HTTPException(400, f"标准库里没有这个知识点（或科目不符）：{kid}")
        try:
            _grades = json.loads(row["grades"] or "[]")
        except (json.JSONDecodeError, TypeError):
            _grades = []
        if _grades and prof["grade"] not in _grades:
            raise HTTPException(400, f"这个知识点不适用该孩子年级：{kid}")
        names.append(row["name"])
    for n in (extra_names or []):
        n = str(n or "").strip()
        if n and n not in names:
            names.append(n)
    c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (q["id"],))
    for i, kid in enumerate(kp_ids):
        c.execute("""INSERT INTO question_knowledge_points
                     (question_id, knowledge_point_id, is_primary) VALUES (?,?,?)""",
                  (q["id"], kid, 1 if i == 0 else 0))
    c.execute("UPDATE questions SET knowledge_points=?, kp_manual=1 WHERE id=?",
              (json.dumps(names, ensure_ascii=False), q["id"]))
    for kid in kp_ids:
        _refresh_kp_stats(c, q["profile_id"], kid)
    return names


# ---------- questions CRUD ----------
@app.get("/api/questions")
def list_questions(profile: int = Query(...), subject: str | None = None,
                   status: str | None = None, analysis_status: str | None = None,
                   review_status: str | None = None, screen_status: str | None = None,
                   knowledge_point: str | None = None, error_type: str | None = None,
                   kp_match_status: str | None = None,
                   q: str | None = None, difficulty: str | None = None,
                   grade: str | None = None, sort: str | None = None,
                   limit: int | None = None, offset: int = 0):
    """错题库：按学科/阶段/分析状态/筛选状态/知识点/错因类型/匹配状态筛选；已删除的不出现。
    分类是收录/查看时的分类：题一录进来就带学科，知识点等分析补齐后也参与筛选。
    空文本切片卡也返回（切题只切图、还没识别文字的卡，题干答案都空；刷新/切页后
    要找得回来，只在上传响应里渲染不够）；真空题清理走一键清理空题接口。
    P0 管理：q=题干/知识点/错因文字搜；difficulty=simple/normal/hard；
    grade=年级（档案已按孩子隔离，年级与档案不符时返回空，不跨孩子）；
    sort=latest 最新 / earliest 最早 / difficulty 难度（难→易）/
    priority 复习优先级（0 档在前、逾期在前、错得多在前）/
    last_review 最近复习时间 / drafts_asc 草稿段正序（见下）；
    limit/offset 分页（默认全量，兼容老调用）。
    drafts_asc（2026-12-05 Tristan 定：卡片展示按 AI 给的顺序）：草稿与已确认
    在同一列表里无法只用纯正序/倒序区分——草稿（未确认）段在前按 id ASC
    （建卡顺序 = AI 返回顺序），已确认段在后保持默认倒序（created_at DESC,
    id DESC）；分界口径是 recognition_status 不在 ('confirmed','mastered')
    或 collection_status 不是 'collected'（前端 isUnconfirmed 同义）。
    只有学科页 loadSubject 带这个参数，管理页/首页/重练等其他列表默认不动。"""
    with conn() as c:
        prof = get_profile(c, profile)
        if grade is not None and grade != prof["grade"]:
            return []
        if difficulty is not None and difficulty not in DIFFICULTY_LABELS:
            raise HTTPException(400, "difficulty 只能是 simple/normal/hard（简单/中等/困难）")
        if sort is not None and sort not in ("latest", "earliest", "difficulty", "priority", "last_review", "drafts_asc"):
            raise HTTPException(400, "sort 只能是 latest/earliest/difficulty/priority/last_review/drafts_asc")
        if limit is not None and not 1 <= limit <= 200:
            raise HTTPException(400, "limit 只能是 1–200")
        if offset < 0:
            raise HTTPException(400, "offset 不能为负")
        sql = ("SELECT * FROM questions WHERE profile_id=? AND deleted_at IS NULL "); args = [profile]
        if subject:
            sql += " AND subject=?"; args.append(subject)
        if status:
            sql += " AND recognition_status=?"; args.append(status)
        if analysis_status:
            sql += " AND analysis_status=?"; args.append(analysis_status)
        if review_status:
            sql += " AND review_status=?"; args.append(review_status)
        if screen_status:
            sql += " AND screen_status=?"; args.append(screen_status)
        if knowledge_point:
            sql += (" AND EXISTS (SELECT 1 FROM question_knowledge_points l "
                    "WHERE l.question_id=questions.id AND l.knowledge_point_id=?)")
            args.append(knowledge_point)
        if error_type:
            sql += " AND error_type=?"; args.append(error_type)
        if kp_match_status:
            sql += " AND kp_match_status=?"; args.append(kp_match_status)
        if difficulty:
            sql += " AND difficulty=?"; args.append(difficulty)
        if q:
            sql += (" AND (question_text LIKE ? OR knowledge_points LIKE ?"
                    " OR error_type LIKE ? OR error_reason LIKE ?)")
            args += [f"%{q}%"] * 4
        if sort == "earliest":
            sql += " ORDER BY created_at ASC, id ASC"
        elif sort == "drafts_asc":
            # 草稿段在前按 id ASC（建卡顺序），已确认段在后保持默认倒序。
            # 未确认口径（recognition_status 不在 confirmed/mastered，或
            # collection_status 不是 collected）；段内第二/三键只在同段内起作用
            # （草稿 id 唯一、已确认段第二键全 NULL 落到 created_at DESC, id DESC）。
            _pend = ("(recognition_status NOT IN ('confirmed','mastered')"
                     " OR collection_status<>'collected')")
            sql += (" ORDER BY CASE WHEN " + _pend + " THEN 0 ELSE 1 END,"
                    " CASE WHEN " + _pend + " THEN id END ASC,"
                    " created_at DESC, id DESC")
        elif sort == "difficulty":
            sql += (" ORDER BY CASE difficulty WHEN 'hard' THEN 0 WHEN 'normal' THEN 1"
                    " ELSE 2 END, created_at DESC, id DESC")
        elif sort == "priority":
            sql += (" ORDER BY interval_stage ASC, next_review_date ASC,"
                    " wrong_count DESC, created_at DESC")
        elif sort == "last_review":
            sql += " ORDER BY last_review_at IS NULL, last_review_at DESC, id DESC"
        else:
            sql += " ORDER BY created_at DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"; args += [limit, offset]
        return _attach_kp_links_batch(c, [row2dict(r) for r in c.execute(sql, args)])


@app.get("/api/questions/{qid}")
def get_one(qid: int, profile: int = Query(...)):
    with conn() as c:
        return _attach_kp_links(c, row2dict(get_question(c, qid, profile)))


class QuestionUpdate(BaseModel):
    # 孩子归属：给了且与当前不同就把题挪到新孩子名下（学科须在新孩子
    # 学科范围内，图片文件不搬家、相对路径继续有效）。
    profile_id: int | None = None
    subject: str | None = None
    question_text: str | None = None
    student_answer: str | None = None
    correct_answer: str | None = None
    observed_error: str | None = None
    error_reason: str | None = None
    knowledge_points: list[str] | None = None
    # 从知识库挑的关联条目 ID（最多 5 个）：给了就按 ID 建关联，空列表=清掉全部
    # 关联；没给（None）就按 knowledge_points 名字走老匹配。
    knowledge_point_ids: list[str] | None = None
    solution_steps: list[str] | None = None
    difficulty: str | None = None
    next_review_date: str | None = None
    mastery_status: str | None = None
    error_type: str | None = None
    error_type_secondary: str | None = None
    screen_status: str | None = None
    screen_reason: str | None = None
    options: list[str] | None = None
    is_wrong: bool | None = None
    explanation: str | None = None
    topic_knowledge_points: list[str] | None = None
    figure_text: str | None = None
    user_note: str | None = None  # 家长自己填的备注，重做页不显示
    card_no: str | None = None  # 2026-12-05 11:43 新提示词：#卡号，可改


@app.put("/api/questions/{qid}")
def update_question(qid: int, body: QuestionUpdate, profile: int = Query(...), _user=Depends(current_user)):
    with conn() as c:
        q = get_question(c, qid, profile)
        # 改孩子归属：新孩子须存在（get_profile 404），题目学科（本次传的
        # subject，没传就现学科）须在新孩子学科范围内，否则 400 整单不改。
        new_profile = body.profile_id if body.profile_id is not None else profile
        profile_changed = new_profile != profile
        subject_changed = body.subject is not None and body.subject != q["subject"]
        effective_subject = body.subject if body.subject is not None else q["subject"]
        if profile_changed or body.subject is not None:
            prof = get_profile(c, new_profile)
            if effective_subject not in profile_subjects(prof):
                raise HTTPException(400, f"科目不在该孩子学科范围：{effective_subject}")
        old_kp_ids = [r[0] for r in c.execute(
            "SELECT knowledge_point_id FROM question_knowledge_points WHERE question_id=?",
            (qid,))]
        if body.screen_status is not None and body.screen_status not in ("include", "defer", "exclude"):
            raise HTTPException(400, "screen_status 只能是 include/defer/exclude")
        if body.difficulty is not None and body.difficulty not in DIFFICULTY_LABELS:
            raise HTTPException(400, "difficulty 只能是 simple/normal/hard（简单/中等/困难）")
        if body.error_type is not None:
            body.error_type = _check_error_type(body.error_type, c)
        if body.error_type_secondary is not None:
            body.error_type_secondary = _check_error_type_secondary(
                body.error_type_secondary,
                body.error_type if body.error_type is not None else (q["error_type"] or ""), c)
        if body.options is not None:
            body.options = llm_mod._normalize_options(body.options)
        sets, args = [], []
        if profile_changed:
            sets.append("profile_id=?"); args.append(new_profile)
        for f in ("subject", "question_text", "student_answer", "correct_answer",
                  "observed_error", "error_reason", "difficulty", "next_review_date",
                  "mastery_status", "error_type", "error_type_secondary",
                  "screen_status", "screen_reason", "explanation", "figure_text",
                  "user_note", "card_no"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(v)
        for f in ("knowledge_points", "solution_steps", "options",
                  "topic_knowledge_points"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(json.dumps(v, ensure_ascii=False))
        if body.is_wrong is not None:
            sets.append("is_wrong=?"); args.append(1 if body.is_wrong else 0)
        # 家长改分类：人工优先，之后重新分析不覆盖人工改的
        if body.error_type is not None and (body.error_type or "").strip():
            sets.append("error_type_manual=1")
        if body.knowledge_points is not None and body.knowledge_points:
            sets.append("kp_manual=1")
        if body.mastery_status == "mastered":
            # 与 mastery_status 同步：mastered 时 review_status=archived
            sets.append("recognition_status='mastered'")
            sets.append("review_status='archived'")
            sets.append("mastered_at=datetime('now','localtime')")
            sets.append("archived_at=datetime('now','localtime')")
        elif body.mastery_status == "learning":
            sets.append("review_status='pending'")
            sets.append("archived_at=''")
            sets.append("mastered_at=''")
        if not sets and body.knowledge_point_ids is None:
            return _attach_kp_links(c, row2dict(q))
        # P0 编辑留痕：先记旧值→新值（孩子答案原始记录从最早一条留痕可追溯），
        # 再写库；复习记录不走这里（reviews 表系统自动记，不允许直接改）。
        _by = (_user or {}).get("username", "") if isinstance(_user, dict) else ""
        _old = dict(q)
        # 本次留痕记在新孩子名下（没换孩子时就是原孩子）；旧留痕在下面
        # 一并同步到新孩子，编辑历史跟着题走、不留在旧孩子名下。
        if profile_changed:
            _log_edit(c, qid, new_profile, "profile_id", profile, new_profile, _by)
        for f in ("subject", "question_text", "student_answer", "correct_answer",
                  "observed_error", "error_reason", "difficulty", "next_review_date",
                  "mastery_status", "error_type", "error_type_secondary",
                  "screen_status", "screen_reason", "explanation", "figure_text",
                  "user_note", "card_no"):
            v = getattr(body, f)
            if v is not None:
                _log_edit(c, qid, new_profile, f, _old.get(f) or "", v, _by)
        for f in ("knowledge_points", "solution_steps", "options",
                  "topic_knowledge_points"):
            v = getattr(body, f)
            if v is not None:
                _log_edit(c, qid, new_profile, f, _old.get(f) or "[]",
                          json.dumps(v, ensure_ascii=False), _by)
        if body.is_wrong is not None:
            _log_edit(c, qid, new_profile, "is_wrong", bool(_old.get("is_wrong")),
                      bool(body.is_wrong), _by)
        sets.append("updated_at=datetime('now','localtime')")
        c.execute(f"UPDATE questions SET {', '.join(sets)} WHERE id=?", (*args, qid))
        if body.knowledge_point_ids is not None:
            # 编辑抽屉从知识库挑了条目：按 ID 建关联（空列表=清掉全部关联）；
            # 名字里没链上库的自由文本保留；留痕记新名。换了孩子/学科时
            # 先按新孩子年级+新学科校验挑的条目，还适用就按 ID 建；不适用
            # （旧学科/旧年级的点）不整单报错，改按知识点名字在新孩子
            # 年级/学科下重同步（_sync_question_kps），匹配不上的名字保留
            # 为自由文本待归类。
            _q2 = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            _extra = body.knowledge_points if body.knowledge_points is not None else None
            if _extra is None:
                try:
                    _extra = json.loads(_q2["knowledge_points"] or "[]")
                except (json.JSONDecodeError, TypeError):
                    _extra = []
            try:
                _new_names = _set_question_kps_validated(
                    c, _q2, get_profile(c, new_profile), body.knowledge_point_ids,
                    extra_names=_extra)
            except HTTPException:
                if not (profile_changed or subject_changed):
                    raise
                _sync_question_kps(c, qid)
            else:
                if body.knowledge_points is None:
                    # 上面字段留痕循环只在传了 knowledge_points 时记；没传名字时这里补记。
                    _log_edit(c, qid, new_profile, "knowledge_points", _old.get("knowledge_points") or "[]",
                              json.dumps(_new_names, ensure_ascii=False), _by)
                c.execute("UPDATE questions SET kp_match_status=? WHERE id=?",
                          ("matched" if body.knowledge_point_ids else "unmatched", qid))
        else:
            _sync_question_kps(c, qid)
        # 知识点统计刷新：旧关联的点在（新）孩子名下重算；换了孩子时旧
        # 孩子名下也要重算（这道题已经不在他名下了）。
        for kid in set(old_kp_ids):
            _refresh_kp_stats(c, new_profile, kid)
            if profile_changed:
                _refresh_kp_stats(c, profile, kid)
        if profile_changed:
            c.execute("UPDATE question_edits SET profile_id=? WHERE question_id=?",
                      (new_profile, qid))
        return _attach_kp_links(c, row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()))


@app.get("/api/questions/{qid}/edits")
def question_edits(qid: int, profile: int = Query(...), _user=Depends(current_user)):
    """单题编辑历史（只读）：字段级旧值→新值 + 编辑人 + 时间；复习记录不在这里，
    看 /api/review/history 或管理详情里的 reviews。"""
    with conn() as c:
        get_question(c, qid, profile)
        rows = c.execute("""SELECT * FROM question_edits WHERE question_id=?
                            ORDER BY created_at DESC, id DESC LIMIT 50""", (qid,)).fetchall()
        return [dict(r) for r in rows]


@app.delete("/api/questions/{qid}")
def delete_question(qid: int, profile: int = Query(...), _user=Depends(current_user)):
    """直接删（2026-12-05 17:30 Tristan 定：回收站功能取消；2026-12-05 18:19
    Tristan 定：不分权限，任何登录账号都能删）：彻底删除，不进回收站、
    不留恢复入口。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        files = _collect_purge_files(c, [qid])
        _hard_delete_question(c, qid)
    _unlink_orphan_files(files)
    return {"deleted": qid}


class BatchDeleteBody(BaseModel):
    profile: int
    ids: list[int]


@app.post("/api/questions/batch-delete")
def batch_delete_questions(body: BatchDeleteBody, _user=Depends(current_user)):
    """批量直接删（2026-12-05 17:30 Tristan 定：回收站取消）：正式和非正式
    （草稿/待确认/待双审/待切题/识别失败）都能勾选删，全部彻底删除，不进
    回收站、不留恢复入口。先校验全部 id 都属于该档案且未删，任一道对不上
    就整批拒绝、不删半截；校验通过后同一事务里全部硬删。任何登录账号
    都能删（2026-12-05 18:19 Tristan 定：不分权限）。"""
    ids = list(dict.fromkeys(body.ids))
    if not ids:
        raise HTTPException(400, "请先勾选要删除的题")
    if len(ids) > 200:
        raise HTTPException(400, "一次最多批量删除 200 道题")
    with conn() as c:
        get_profile(c, body.profile)
        rows = c.execute(
            f"""SELECT * FROM questions WHERE profile_id=? AND deleted_at IS NULL
                 AND id IN ({','.join('?' * len(ids))})""",
            (body.profile, *ids)).fetchall()
        found = {r["id"] for r in rows}
        missing = [i for i in ids if i not in found]
        if missing:
            raise HTTPException(400, f"以下题不存在或已删除：{missing}，整批未删除")
        by_status = {}
        for r in rows:
            label = ("正式" if r["recognition_status"] in ("confirmed", "mastered")
                     and r["collection_status"] == "collected" else
                     "识别失败" if r["recognition_status"] == "failed" else
                     "待人工切题" if r["needs_manual_crop"] else
                     "待审核" if r["collection_status"] == "pending_collected" else "未入库")
            by_status[label] = by_status.get(label, 0) + 1
        files = _collect_purge_files(c, ids)
        for r in rows:
            _hard_delete_question(c, r["id"])
    _unlink_orphan_files(files)
    return {"deleted": len(ids), "ids": ids, "by_status": by_status}


@app.post("/api/questions/cleanup-empty-drafts")
def cleanup_empty_drafts(profile: int = Query(...), _user=Depends(current_user)):
    """一键清理空题：删掉该档案下题干和答案都空的草稿/失败题（识别失败攒下的
    “(无题干)”真空草稿），已确认/已掌握的题不动；题干空但答案在的草稿是
    等人工补题干的真题，不删。子表（复习/问答/审校/附件）
    跟着清；原图文件只在没有其他题再引用它时才删（多题共用一张图）。"""
    with conn() as c:
        get_profile(c, profile)
        rows = c.execute(
            """SELECT id, original_image FROM questions WHERE profile_id=?
                 AND deleted_at IS NULL
                 AND TRIM(question_text)='' AND TRIM(student_answer)=''
                 AND recognition_status IN ('draft','failed')""",
            (profile,)).fetchall()
        ids = [r["id"] for r in rows]
        images = [r["original_image"] for r in rows if r["original_image"]]
        for qid in ids:
            variants = [r[0] for r in c.execute(
                "SELECT id FROM questions WHERE variant_of=?", (qid,))]
            for vid in variants:
                for tbl in ("ai_qa", "reviews", "admin_reviews", "attachments"):
                    c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (vid,))
                c.execute("DELETE FROM questions WHERE id=?", (vid,))
            for tbl in ("ai_qa", "reviews", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM questions WHERE id=?", (qid,))
        for img in images:
            still = c.execute("SELECT COUNT(*) FROM questions WHERE original_image=?",
                              (img,)).fetchone()[0]
            if not still:
                (UPLOAD_DIR / img).unlink(missing_ok=True)
        return {"deleted": len(ids), "ids": ids}


# ---------- admin review queue（家长待审校） ----------
def _review_reason(q):
    if q["recognition_status"] == "failed":
        return "识别失败"
    if q["needs_manual_crop"]:
        return "待人工切题"
    if q["collection_status"] == "pending_collected":
        # 只有家长这一道确认：没确认就是待家长确认，没有“待 Muse 审核”状态
        # （2026-12-03 Tristan 定：Muse 审核不再卡收录）。
        return "待家长确认"
    if q["needs_review"]:
        return "需人工复核"
    if q["confidence"] == "low":
        return "识别置信度低"
    if q["error_reason"] and q["recognition_status"] == "draft":
        return "AI 推测错因待确认"
    return "待审校"


@app.get("/api/admin/review-queue")
def review_queue(profile: int | None = None, subject: str | None = None,
                 _user=Depends(current_user)):
    """待审校队列：needs_review / 识别失败 / AI 推测错因的草稿题 + 家长还没确认
    的题（collection_status 还是 pending_collected 的都留在这里，
    家长确认收录后才出队列）。
    低置信度在上传时已置 needs_review=1，不再单列 confidence 条件，
    否则家长手动确认过的题永远出不了队列。
    不传 profile 时返回两娃的（家长总览），每条带所属档案。
    subject 传了只返回该科；空文本切片卡也进队列（只切了图、还没识别文字，
    等第二步识别或人工补题干，刷新后找得回来）；真空题清理走一键清理空题。"""
    with conn() as c:
        # OR 组必须加括号，否则 AND profile_id 只绑在最后一项上（两娃隔离失效）
        sql = """SELECT * FROM questions WHERE
                 (needs_review=1 OR recognition_status='failed'
                  OR (error_reason<>'' AND recognition_status='draft')
                  OR collection_status='pending_collected')
                 AND deleted_at IS NULL"""
        args = []
        if profile is not None:
            get_profile(c, profile)
            sql += " AND profile_id=?"
            args.append(profile)
        if subject:
            sql += " AND subject=?"
            args.append(subject)
        sql += " ORDER BY created_at DESC"
        out = []
        for r in c.execute(sql, args):
            d = row2dict(r)
            d["review_reason"] = _review_reason(r)
            out.append(d)
        return out


class AdminReviewBody(BaseModel):
    profile: int | None = None
    action: str = "approve"  # approve / fix
    note: str = ""
    question_text: str | None = None
    student_answer: str | None = None
    correct_answer: str | None = None
    observed_error: str | None = None
    error_reason: str | None = None
    knowledge_points: list[str] | None = None
    solution_steps: list[str] | None = None
    next_review_date: str | None = None


@app.post("/api/admin/review/{qid}")
def admin_review(qid: int, body: AdminReviewBody, _user=Depends(current_user)):
    """后台复核（兼容接口）：改文本、清 needs_review；2026-12-03 起不再是收录
    关卡——收录只看家长确认（_maybe_admit），调不调这里都不卡录入。"""
    if body.action not in ("approve", "fix"):
        raise HTTPException(400, "action 只能是 approve/fix")
    if body.profile is None:
        raise HTTPException(400, "请传 profile")
    with conn() as c:
        q = get_question(c, qid, body.profile)
        if body.action == "approve" and q["needs_manual_crop"]:
            raise HTTPException(400, "这道题还没有单题原图，请重新上传")
        sets, args = [], []
        for f in ("question_text", "student_answer", "correct_answer",
                  "observed_error", "error_reason"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(v)
        for f in ("knowledge_points", "solution_steps"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(json.dumps(v, ensure_ascii=False))
        sets.append("needs_review=0")
        sets.append("reviewed_at=datetime('now','localtime')")
        # 兼容动作：approve/fix 只记 muse_reviewed=1（fix 是改好即解决），
        # 不再是收录关卡，收录只看家长确认
        sets.append("muse_reviewed=1")
        if body.action == "approve":
            # 通过：题目+正确答案齐全才进复习计划，否则仍留草稿
            qtext = body.question_text if body.question_text is not None else q["question_text"]
            cans = body.correct_answer if body.correct_answer is not None else q["correct_answer"]
            if qtext.strip() and cans.strip():
                sets.append("recognition_status='confirmed'")
                sets.append("interval_stage=0")
                nxt = body.next_review_date or (date.today() + timedelta(days=1)).isoformat()
                sets.append("next_review_date=?"); args.append(nxt)
        sets.append("updated_at=datetime('now','localtime')")
        c.execute(f"UPDATE questions SET {', '.join(sets)} WHERE id=?", (*args, qid))
        # 收录只看家长确认（_maybe_admit）；变式题本身是 collected，这里不影响它
        _maybe_admit(c, qid)
        # 通过进复习：分析任务上传时已建，这里只补建（去重）
        _updated = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if _updated["recognition_status"] == "confirmed":
            _create_analysis_task(c, qid)
            _sync_question_kps(c, qid)
        cur = c.execute(
            "INSERT INTO admin_reviews (question_id, profile_id, reviewer, action, note) VALUES (?,?,?,?,?)",
            (qid, q["profile_id"], "muse", body.action, body.note or ""))
        log = dict(c.execute("SELECT * FROM admin_reviews WHERE id=?", (cur.lastrowid,)).fetchone())
        out = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    out["review_log"] = log
    return out


class MuseReviewBody(BaseModel):
    profile: int | None = None
    action: str = "approve"  # approve / fix / reject
    note: str = ""
    question_text: str | None = None
    student_answer: str | None = None
    correct_answer: str | None = None
    observed_error: str | None = None
    error_reason: str | None = None
    knowledge_points: list[str] | None = None
    solution_steps: list[str] | None = None
    options: list[str] | None = None
    error_type: str | None = None
    error_type_secondary: str | None = None
    is_wrong: bool | None = None


@app.post("/api/admin/review/{qid}/muse")
def muse_review(qid: int, body: MuseReviewBody, _user=Depends(current_user)):
    """Muse 审核（兼容接口，2026-12-03 起不再是收录关卡）：核对题干/答案/
    选项/配图/判题对错，发现问题直接改文本；改完以最后一次修改为准，
    重新分析不覆盖人工改过的内容（只补空字段，错因/知识点改过记 manual）。
    原始图只读：这里不改 original_image、不删附件、不覆盖切片。
    approve/fix 只记 muse_reviewed=1，reject 只记日志；调不调都不卡收录，
    收录只看家长确认。"""
    if body.action not in ("approve", "fix", "reject"):
        raise HTTPException(400, "action 只能是 approve/fix/reject")
    if body.profile is None:
        raise HTTPException(400, "请传 profile")
    with conn() as c:
        q = get_question(c, qid, body.profile)
        if body.action in ("approve", "fix") and q["needs_manual_crop"]:
            raise HTTPException(400, "这道题还没有单题原图，请重新上传")
        if body.error_type is not None:
            body.error_type = _check_error_type(body.error_type, c)
        if body.error_type_secondary is not None:
            body.error_type_secondary = _check_error_type_secondary(
                body.error_type_secondary,
                body.error_type if body.error_type is not None else (q["error_type"] or ""), c)
        if body.options is not None:
            body.options = llm_mod._normalize_options(body.options)
        sets, args = [], []
        for f in ("question_text", "student_answer", "correct_answer",
                  "observed_error", "error_reason", "error_type",
                  "error_type_secondary"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(v)
        for f in ("knowledge_points", "solution_steps", "options"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(json.dumps(v, ensure_ascii=False))
        if body.is_wrong is not None:
            sets.append("is_wrong=?"); args.append(1 if body.is_wrong else 0)
        # 人工改过的不覆盖：错因/知识点改了就记 manual，之后重分析不覆盖
        if body.error_type is not None and (body.error_type or "").strip():
            sets.append("error_type_manual=1")
        if body.knowledge_points is not None and body.knowledge_points:
            sets.append("kp_manual=1")
        if body.action in ("approve", "fix"):
            sets.append("muse_reviewed=1")
            sets.append("needs_review=0")
            sets.append("reviewed_at=datetime('now','localtime')")
        sets.append("updated_at=datetime('now','localtime')")
        c.execute(f"UPDATE questions SET {', '.join(sets)} WHERE id=?", (*args, qid))
        _maybe_admit(c, qid)
        cur = c.execute(
            "INSERT INTO admin_reviews (question_id, profile_id, reviewer, action, note) VALUES (?,?,?,?,?)",
            (qid, q["profile_id"], _user["username"], f"muse-{body.action}", body.note or ""))
        log = dict(c.execute("SELECT * FROM admin_reviews WHERE id=?", (cur.lastrowid,)).fetchone())
        out = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    out["review_log"] = log
    return out


# ---------- weekly summary ----------
@app.get("/api/weekly")
def weekly(profile: int = Query(...), week: str | None = None):
    """每周小结：week 传本周一日期（YYYY-MM-DD），默认本周。
    新增题数、本周复习数/做对率、薄弱 Top3、连续天数。只读展示。"""
    with conn() as c:
        prof = get_profile(c, profile)
        today_d = date.today()
        monday = date.fromisoformat(week) if week else today_d - timedelta(days=today_d.weekday())
        sunday = monday + timedelta(days=6)
        ws, we = monday.isoformat(), sunday.isoformat()
        # 本周新增：只算有题干的真题（空题草稿不算，免得“本周新增 6 道”
        # 和实际题数对不上）；草稿/失败/已确认都算，只要题干非空。
        new_count = c.execute(
            """SELECT COUNT(*) FROM questions WHERE profile_id=?
                 AND deleted_at IS NULL
                 AND TRIM(question_text)<>''
                 AND substr(created_at,1,10) BETWEEN ? AND ?""",
            (profile, ws, we)).fetchone()[0]
        revs = c.execute(
            "SELECT result FROM reviews WHERE profile_id=? AND review_date BETWEEN ? AND ?",
            (profile, ws, we)).fetchall()
        review_count = len(revs)
        correct_count = sum(1 for r in revs if r["result"] == "correct")
        # 薄弱 Top3：本周做错的题涉及的知识点加权；本周无做错则退回全量排行
        agg = {}
        for r in c.execute(
                """SELECT q.knowledge_points FROM reviews r JOIN questions q ON q.id=r.question_id
                   WHERE r.profile_id=? AND r.review_date BETWEEN ? AND ? AND r.result='wrong'
                   AND q.deleted_at IS NULL""",
                (profile, ws, we)):
            for kp in json.loads(r["knowledge_points"] or "[]"):
                agg[kp] = agg.get(kp, 0) + 1
        if not agg:
            for r in c.execute(
                    "SELECT knowledge_points, wrong_count FROM questions WHERE profile_id=? AND deleted_at IS NULL",
                    (profile,)):
                for kp in json.loads(r["knowledge_points"] or "[]"):
                    agg[kp] = agg.get(kp, 0) + max(1, r["wrong_count"])
        days = {r[0] for r in c.execute("SELECT DISTINCT review_date FROM reviews WHERE profile_id=?", (profile,))}
        streak, d = 0, today_d
        if d.isoformat() not in days:
            d -= timedelta(days=1)
        while d.isoformat() in days:
            streak += 1
            d -= timedelta(days=1)
        return {"profile": profile_out(prof), "week_start": ws, "week_end": we,
                "new_count": new_count, "review_count": review_count,
                "correct_count": correct_count,
                "correct_rate": round(correct_count / review_count, 2) if review_count else 0,
                "weak_top3": [{"knowledge_point": k, "score": v}
                              for k, v in sorted(agg.items(), key=lambda x: -x[1])[:3]],
                "streak": streak}


# ---------- ask / qa ----------
class AskBody(BaseModel):
    profile: int
    question: str


@app.post("/api/questions/{qid}/ask")
async def ask_question(qid: int, body: AskBody):
    with conn() as c:
        q = get_question(c, qid, body.profile)
        hist = c.execute(
            "SELECT question_text, answer_text FROM ai_qa WHERE question_id=? AND status='success' ORDER BY created_at DESC LIMIT 3",
            (qid,)).fetchall()
    steps = json.loads(q["solution_steps"] or "[]")
    try:
        answer = await llm_mod.question_answer(
            q["question_text"], steps, body.question,
            qa_history=[(r["question_text"], r["answer_text"]) for r in hist],
            config=settings.get_llm_config(), subject=q["subject"])
        status = "success"
    except Exception as e:
        answer = f"AI 暂不可用：{e}，可重试或请家长帮忙"
        status = "failed"
    with conn() as c:
        cur = c.execute(
            "INSERT INTO ai_qa (question_id, profile_id, question_text, answer_text, status) VALUES (?,?,?,?,?)",
            (qid, body.profile, body.question, answer, status))
        rec = dict(c.execute("SELECT * FROM ai_qa WHERE id=?", (cur.lastrowid,)).fetchone())
    if status == "failed":
        raise HTTPException(502, answer)
    return rec


@app.get("/api/questions/{qid}/qa")
def list_qa(qid: int, profile: int = Query(...)):
    with conn() as c:
        get_question(c, qid, profile)
        return [dict(r) for r in c.execute(
            "SELECT * FROM ai_qa WHERE question_id=? ORDER BY created_at", (qid,))]


# ---------- weak points ----------
@app.get("/api/weak-points")
def weak_points(profile: int = Query(...)):
    with conn() as c:
        get_profile(c, profile)
        rows = c.execute(
            "SELECT knowledge_points, wrong_count FROM questions WHERE profile_id=? AND deleted_at IS NULL",
            (profile,)).fetchall()
        agg = {}
        for r in rows:
            for kp in json.loads(r["knowledge_points"] or "[]"):
                agg[kp] = agg.get(kp, 0) + max(1, r["wrong_count"])
        return [{"knowledge_point": k, "score": v}
                for k, v in sorted(agg.items(), key=lambda x: -x[1])]


# ---------- v1.0 每日复习引擎 ----------
class ReviewStartBody(BaseModel):
    profile: int
    target_count: int | None = None  # 本次做几道：5/10/20 或 None=全部到期题（只限本次，不作每日上限）


@app.post("/api/review/start")
def review_start(body: ReviewStartBody):
    """开始当天复习：按 profile_id+当天日期查场次，有则恢复原场次；
    无则新建（started_at=现在，不设 deadline，不限时；status=active）；
    UNIQUE 约束处理并发，两个标签页同时开始只产生一个场次。
    target_count 只定本次的数量：新场次记下来；已有场次（进行中或已结束重开）
    都按这次选的换，不锁死、不限第二天——下次开始重新选。"""
    if body.target_count is not None and body.target_count <= 0:
        raise HTTPException(400, "target_count 必须是正整数，不选就是全部到期题")
    with conn() as c:
        get_profile(c, body.profile)
        existing = _get_today_session(c, body.profile)
        if existing:
            # 已结束的场次点开始就重开，不锁死（2026-12-04 Tristan 定：去掉限制）
            if existing["status"] == "completed":
                _reopen_session(c, existing["id"], target_count=body.target_count)
                return _get_today_session(c, body.profile)
            c.execute("UPDATE review_sessions SET target_count=? WHERE id=?",
                      (body.target_count, existing["id"]))
            return _get_today_session(c, body.profile)
        return _start_session(body.profile, body.target_count)


@app.get("/api/review/session")
def review_session(profile: int = Query(...)):
    """当前场次状态（前端启动时调它恢复场次；不限时，刷新页面不重置场次）。"""
    with conn() as c:
        get_profile(c, profile)
        return {"session": _get_today_session(c, profile)}


class ReviewFinishBody(BaseModel):
    profile: int
    session_id: int | None = None


@app.post("/api/review/finish")
def review_finish(body: ReviewFinishBody):
    """主动结束：status=completed，写 ended_at。"""
    with conn() as c:
        get_profile(c, body.profile)
        sess = _get_today_session(c, body.profile)
        if not sess:
            raise HTTPException(400, "今天还没开始复习")
        if body.session_id is not None and body.session_id != sess["id"]:
            raise HTTPException(400, "不是今天的场次")
        if sess["status"] == "completed":
            return sess
        c.execute("UPDATE review_sessions SET status='completed', ended_at=? WHERE id=?",
                  (_now_iso(), sess["id"]))
        return _session_public(c.execute("SELECT * FROM review_sessions WHERE id=?", (sess["id"],)).fetchone())


@app.get("/api/review/next")
def review_next(profile: int = Query(...), session_id: int | None = None,
                subject: str | None = None, order: str | None = None,
                practice: int = 0, practice_round: int = 1):
    """取下一题：每次调用重新算优先级，不开场固定列表；不限时（没有超时过期）；
    默认跨学科混排（P0＞P1＞P2＞P3），subject 传了只练这一科（可选项）。
    返回题时只给题干，不给答案/错因/步骤。order 只改场次内出题顺序、不改取题池：
    priority=默认优先级序，created=按录入顺序，random=按场次 id 定种子洗牌
    （同一场次刷新不乱序）。
    practice=1 是“再练一轮”：到期题做完后不锁死，拿今天本场次已做过的题
    再练一遍；这一轮的作答只记一条复习记录，不推进阶段、不改下次复习时间。"""
    if order is None:
        order = "priority"
    if order not in ("priority", "created", "random"):
        raise HTTPException(400, "order 只能是 priority/created/random")
    with conn() as c:
        get_profile(c, profile)
        if session_id is not None:
            row = c.execute("SELECT * FROM review_sessions WHERE id=?", (session_id,)).fetchone()
            if not row:
                raise HTTPException(404, "场次不存在")
            if row["profile_id"] != profile or row["review_date"] != _today_s():
                raise HTTPException(400, "不是该孩子今天的场次")
            sess = _session_public(row)
        else:
            sess = _get_today_session(c, profile)
        if not sess:
            raise HTTPException(400, "请先开始今日复习")
        if sess["status"] == "completed":
            # 已结束的场次再要题就重开，不锁死（2026-12-04 Tristan 定：去掉限制）
            _reopen_session(c, row["id"])
            sess = _get_today_session(c, profile)
        if practice:
            # 再练一轮：今天本场次已做过的题（按录入顺序），跳过本轮已练过的
            # （practice 作答的 idempotency_key 以 practice-<轮次>- 开头，可识别；
            # 轮次不同可再开一轮，不锁死）
            done_ids = [r["question_id"] for r in c.execute(
                """SELECT DISTINCT question_id FROM reviews WHERE session_id=?
                   AND idempotency_key LIKE ?""", (sess["id"], f"practice-{practice_round}-%")).fetchall()]
            answered = [r["question_id"] for r in c.execute(
                """SELECT DISTINCT question_id FROM reviews WHERE session_id=?
                   AND (idempotency_key IS NULL OR idempotency_key NOT LIKE 'practice-%')""",
                (sess["id"],)).fetchall()]
            cands = []
            for qid in answered:
                if qid in done_ids:
                    continue
                q = c.execute("SELECT * FROM questions WHERE id=? AND profile_id=? AND deleted_at IS NULL"
                              " AND mastery_status='learning'"
                              " AND review_status='pending'"
                              " AND difficult=0", (qid, profile)).fetchone()
                if q and (not subject or q["subject"] == subject):
                    cands.append(dict(q))
            cands.sort(key=lambda q: (q.get("created_at") or "", q["id"]))
            if not cands:
                return {"status": "done", "question": None, "session": sess, "practice": True}
            q = cands[0]
            return {"status": "active", "question": _public_review_question(q),
                    "session": sess, "practice": True}
        cands = _review_candidates(c, profile, _today_s())
        if subject:
            cands = [q for q in cands if q["subject"] == subject]
        if order == "created":
            cands.sort(key=lambda q: (q.get("created_at") or "", q["id"]))
        elif order == "random":
            random.Random(sess["id"]).shuffle(cands)
        done = c.execute("""SELECT question_id, result, COUNT(*) n FROM reviews
                            WHERE session_id=? AND (idempotency_key IS NULL OR idempotency_key NOT LIKE 'practice-%')
                            GROUP BY question_id, result""", (sess["id"],)).fetchall()
        wrong_n, correct_ids = {}, set()
        for r in done:
            if r["result"] == "correct":
                correct_ids.add(r["question_id"])
            else:
                wrong_n[r["question_id"]] = wrong_n.get(r["question_id"], 0) + r["n"]
        # 已完成 = 本场次已做完的不同题（答对，或答错 2 次不再重出）；答错 1 次
        # 还会重出，不算完成。本次题数只看这个数，不作每日上限。
        finished = correct_ids | {qid for qid, n in wrong_n.items() if n >= 2}
        target = sess.get("target_count")
        remaining = len([q for q in cands if q["id"] not in finished])
        if target is not None and len(finished) >= target:
            return {"status": "done", "question": None, "session": sess,
                    "target_reached": True, "target_count": target,
                    "completed_count": len(finished), "remaining_count": remaining}
        for q in cands:
            if q["id"] in correct_ids:
                continue
            if wrong_n.get(q["id"], 0) >= 2:
                continue
            return {"status": "active", "question": _public_review_question(q),
                    "session": sess}
        return {"status": "done", "question": None, "session": sess,
                "target_reached": False, "target_count": target,
                "completed_count": len(finished), "remaining_count": 0}


class ReviewAnswerBody(BaseModel):
    question_id: int
    profile: int
    session_id: int
    result: str
    duration_seconds: int = 0
    idempotency_key: str | None = None
    answer_text: str = ""
    practice: bool = False


@app.post("/api/review/answer")
def review_answer(body: ReviewAnswerBody):
    """复习提交：校验 session_id 属于该孩子当天场次、幂等（idempotency_key 去重）；
    不限时，不做超时拒绝；内部走统一业务函数。"""
    if body.result not in ("correct", "wrong"):
        raise HTTPException(400, "result 只能是 correct/wrong")
    with conn() as c:
        q = get_question(c, body.question_id, body.profile)
        row = c.execute("SELECT * FROM review_sessions WHERE id=?", (body.session_id,)).fetchone()
        if not row:
            raise HTTPException(404, "场次不存在")
        if row["profile_id"] != body.profile or row["review_date"] != _today_s():
            raise HTTPException(400, "不是该孩子今天的场次")
        sess = _session_public(row)
        if sess["status"] == "completed":
            # 已结束的场次再提交就重开，不锁死（2026-12-04 Tristan 定：去掉限制）
            _reopen_session(c, body.session_id)
            sess = _get_today_session(c, body.profile)
        dup, review, q2 = apply_review_result(
            c, q, body.result, session_id=body.session_id,
            duration_seconds=body.duration_seconds, idempotency_key=body.idempotency_key,
            answer_text=body.answer_text, strict=True, practice=bool(body.practice))
        out = row2dict(q2)
        out["review"] = review
        out["duplicate"] = dup
        return out


@app.get("/api/review/overview")
def review_overview(profile: int = Query(...)):
    """每日复习总览：date/completed_count/total_due/status/session。
    不限时：不返回剩余时间。题数只在本次场次里选（session.target_count，
    NULL=全部到期题），不是每日上限——做完本次随时可以再开一场继续做。"""
    with conn() as c:
        prof = get_profile(c, profile)
        sess = _get_today_session(c, profile)
        if sess:
            completed = c.execute("SELECT COUNT(*) FROM reviews WHERE session_id=?", (sess["id"],)).fetchone()[0]
        else:
            completed = c.execute("SELECT COUNT(*) FROM reviews WHERE profile_id=? AND review_date=?",
                                  (profile, _today_s())).fetchone()[0]
        total_due = len(_review_candidates(c, profile, _today_s()))
        return {"profile": profile, "date": _today_s(), "completed_count": completed,
                "total_due": total_due, "status": sess["status"] if sess else "not_started",
                "session": sess}


@app.get("/api/review/history")
def review_history(profile: int = Query(...), limit: int = 20):
    """复习历史（家长管理页用）：最近的复习记录，带题干和学科。"""
    with conn() as c:
        get_profile(c, profile)
        rows = c.execute("""SELECT r.*, q.question_text, q.subject FROM reviews r
                            JOIN questions q ON q.id=r.question_id
                            WHERE r.profile_id=? ORDER BY r.created_at DESC LIMIT ?""",
                         (profile, max(1, min(limit, 100)))).fetchall()
        return [dict(r) for r in rows]


# ---------- AI 后台任务 ----------
@app.get("/api/analysis/tasks")
def list_analysis_tasks(profile: int | None = None, status: str | None = None,
                        question_id: int | None = None, _user=Depends(current_user)):
    """批量查 AI 任务状态。"""
    with conn() as c:
        sql = """SELECT t.*, q.question_text, q.subject, q.profile_id FROM ai_tasks t
                 JOIN questions q ON q.id=t.question_id WHERE 1=1"""
        args = []
        if profile is not None:
            sql += " AND q.profile_id=?"; args.append(profile)
        if status:
            sql += " AND t.status=?"; args.append(status)
        if question_id is not None:
            sql += " AND t.question_id=?"; args.append(question_id)
        sql += " ORDER BY t.created_at DESC LIMIT 100"
        return [dict(r) for r in c.execute(sql, args)]


@app.post("/api/analysis/{task_id}/retry")
def retry_analysis_task(task_id: int, _user=Depends(current_user)):
    """手动重试：只有失败的任务才能重试（重试次数清零，重新排队）。
    重试后题目状态回 pending，Worker 轮询（5 秒）内接着跑；这里不立刻
    唤醒 Worker——限流还没恢复时立刻重跑只会瞬间又烧掉 3 次重试。"""
    with conn() as c:
        t = c.execute("SELECT * FROM ai_tasks WHERE id=?", (task_id,)).fetchone()
        if not t:
            raise HTTPException(404, "任务不存在")
        if t["status"] != "failed":
            raise HTTPException(400, "只有失败的任务才能手动重试")
        c.execute("""UPDATE ai_tasks SET status='pending', retry_count=0, error_message='',
                     started_at='', finished_at='' WHERE id=?""", (task_id,))
        c.execute("UPDATE questions SET analysis_status='pending' WHERE id=?", (t["question_id"],))
        return dict(c.execute("SELECT * FROM ai_tasks WHERE id=?", (task_id,)).fetchone())


# ---------- 彻底删除 helpers（删除接口用） ----------
def _collect_purge_files(c, qids):
    """收齐一批题（含变式题）引用的附件相对路径：原图/source 图/配图/attachments。"""
    rels = set()
    stack = list(qids)
    seen = set()
    while stack:
        qid = stack.pop()
        if qid in seen:
            continue
        seen.add(qid)
        for (vid,) in c.execute("SELECT id FROM questions WHERE variant_of=?", (qid,)):
            stack.append(vid)
        row = c.execute("SELECT original_image, source_image, figure_images FROM questions WHERE id=?",
                        (qid,)).fetchone()
        if row:
            for rel in (row["original_image"], row["source_image"]):
                if rel:
                    rels.add(rel)
            try:
                for rel in json.loads(row["figure_images"] or "[]"):
                    if rel:
                        rels.add(rel)
            except (ValueError, TypeError):
                pass
        for (rel,) in c.execute("SELECT file_path FROM attachments WHERE question_id=?", (qid,)):
            if rel:
                rels.add(rel)
    return rels


def _unlink_orphan_files(rels):
    """删掉已无任何题再引用的附件文件；只删 uploads/ 下的相对路径，防路径穿越。"""
    if not rels:
        return
    with conn() as c:
        keep = set()
        for r in c.execute("SELECT original_image, source_image, figure_images FROM questions"):
            for rel in (r["original_image"], r["source_image"]):
                if rel:
                    keep.add(rel)
            try:
                keep.update(json.loads(r["figure_images"] or "[]"))
            except (ValueError, TypeError):
                pass
        for (rel,) in c.execute("SELECT file_path FROM attachments"):
            if rel:
                keep.add(rel)
    for rel in rels:
        if rel in keep or not rel or os.path.isabs(rel) or ".." in rel.split("/"):
            continue
        (UPLOAD_DIR / rel).unlink(missing_ok=True)


def _hard_delete_question(c, qid):
    """彻底删一道题（含变式题、子表、任务、关联、知识点关联）。"""
    for vid in [r[0] for r in c.execute("SELECT id FROM questions WHERE variant_of=?", (qid,))]:
        _hard_delete_question(c, vid)
    for tbl in ("ai_qa", "reviews", "admin_reviews", "attachments", "question_edits"):
        c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
    c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
    c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
    c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
    c.execute("DELETE FROM questions WHERE id=?", (qid,))


# ---------- 判重预检 + 筛选 ----------
@app.get("/api/questions/{qid}/duplicate-check")
def duplicate_check(qid: int, profile: int = Query(...), question_text: str | None = None, only_collected: int = 0):
    """确认前预检：发现相似错题就提示，用户可选仍收录或取消。
    only_collected=1 时只比对已入库的确认/已掌握题。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        text = question_text if question_text is not None else q["question_text"]
        dup = _find_duplicate(c, profile, text, exclude_id=qid, only_collected=bool(only_collected))
        _dup_label = {"confirmed": "已确认", "mastered": "已掌握", "draft": "未入库",
                      "failed": "识别失败（未入库）"}.get(dup["recognition_status"], "") if dup else ""
        return {"duplicate_of": dup["id"] if dup else None,
                "duplicate_warning": (f"发现相似错题（第 {dup['id']} 题·{_dup_label}），是否关联到已有错题？" if dup else ""),
                "duplicate_question_text": dup["question_text"] if dup else ""}


class ScreenBody(BaseModel):
    screen_status: str
    screen_reason: str = ""


@app.post("/api/questions/{qid}/screen")
def screen_question(qid: int, body: ScreenBody, profile: int = Query(...), _user=Depends(current_user)):
    """筛选决定：纳入巩固 / 暂缓 / 排除，并写筛选理由；排除的不进复习队列。"""
    if body.screen_status not in ("include", "defer", "exclude"):
        raise HTTPException(400, "screen_status 只能是 include/defer/exclude")
    with conn() as c:
        q = get_question(c, qid, profile)
        c.execute("""UPDATE questions SET screen_status=?, screen_reason=?,
                     updated_at=datetime('now','localtime') WHERE id=?""",
                  (body.screen_status, body.screen_reason or "", qid))
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


# ---------- 两段式提示词 ----------
_PROMPT_KEY_RE = re.compile(r"(?i)api[_-]?key\s*[:=]|sk-[A-Za-z0-9]{8,}")


def _check_task_instruction(text):
    """保存前检查：非空、≤5000 字、拒绝纯空白/超长重复、密钥绝不进提示词。"""
    t = text if isinstance(text, str) else ""
    if not t.strip():
        raise HTTPException(400, "任务说明不能为空")
    if len(t) > 5000:
        raise HTTPException(400, "任务说明太长（最多 5000 字）")
    run, prev = 1, ""
    for ch in t:
        run = run + 1 if ch == prev else 1
        prev = ch
        if run > 200:
            raise HTTPException(400, "任务说明内容重复过多，请重写")
    if len(t) >= 100 and len(set(t)) <= 3:
        raise HTTPException(400, "任务说明内容重复过多，请重写")
    if _PROMPT_KEY_RE.search(t):
        raise HTTPException(400, "任务说明里不能放密钥")
    return t.strip()


def _save_prompt_task(c, key, task, user, note=""):
    """保存任务说明：同一事务里先写历史、再更新当前、版本号+1，并更新内存缓存。"""
    row = c.execute("SELECT * FROM ai_prompt_configs WHERE prompt_key=?", (key,)).fetchone()
    if not row:
        raise HTTPException(404, "未知的提示词环节")
    new_version = (row["version"] or 1) + 1
    c.execute("""INSERT INTO ai_prompt_history
                 (prompt_key, version, task_instruction, changed_by, change_note)
                 VALUES (?,?,?,?,?)""",
              (key, new_version, task, user["username"], note or ""))
    c.execute("""UPDATE ai_prompt_configs SET task_instruction=?, version=?,
                 updated_at=datetime('now','localtime'), updated_by=? WHERE prompt_key=?""",
              (task, new_version, user["username"], key))
    llm_mod.set_cached_task_instruction(key, task, new_version)
    return dict(c.execute("SELECT * FROM ai_prompt_configs WHERE prompt_key=?", (key,)).fetchone())


def _prompt_stage_out(row):
    d = dict(row)
    key = d["prompt_key"]
    d["format_prompt"] = llm_mod.OUTPUT_FORMATS[key]
    d["output_format_version"] = llm_mod.OUTPUT_FORMAT_VERSION
    d["is_custom"] = d["task_instruction"] != d["default_instruction"]
    return d


@app.get("/api/prompts")
def list_prompts(_user=Depends(current_user)):
    """设置页用：每环节两块——上面可编辑的任务说明，下面只读的输出格式。"""
    with conn() as c:
        rows = c.execute("SELECT * FROM ai_prompt_configs ORDER BY rowid").fetchall()
        return {"output_format_version": llm_mod.OUTPUT_FORMAT_VERSION,
                "stages": [_prompt_stage_out(r) for r in rows]}


class PromptTaskBody(BaseModel):
    task_instruction: str
    change_note: str = ""


@app.put("/api/prompts/{key}")
def update_prompt(key: str, body: PromptTaskBody, user=Depends(current_user)):
    """家长保存即生效（更新内存缓存）。body 里如果带了 format_prompt 一律忽略：
    输出格式只读，后端不接受前端传来的格式覆盖。"""
    if key not in llm_mod.PROMPT_STAGES:
        raise HTTPException(404, "未知的提示词环节")
    task = _check_task_instruction(body.task_instruction)
    with conn() as c:
        return _prompt_stage_out(_save_prompt_task(c, key, task, user, body.change_note or ""))


@app.post("/api/prompts/{key}/restore")
def restore_prompt(key: str, user=Depends(current_user)):
    """恢复默认：也是新版本（版本号+1、写历史），不是悄悄改回去。"""
    if key not in llm_mod.PROMPT_STAGES:
        raise HTTPException(404, "未知的提示词环节")
    with conn() as c:
        row = c.execute("SELECT * FROM ai_prompt_configs WHERE prompt_key=?", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "未知的提示词环节")
        return _prompt_stage_out(_save_prompt_task(
            c, key, row["default_instruction"], user, "恢复默认"))


class PromptDryRunBody(BaseModel):
    task_instruction: str | None = None


@app.post("/api/prompts/{key}/dry-run")
async def dry_run_prompt(key: str, body: PromptDryRunBody | None = None, _user=Depends(current_user)):
    """可选试运行：用标准样本验 JSON 和必填字段；不保存、不写历史，
    不要每次保存都调 AI。识别要传图、问答不输出 JSON，不支持试运行。"""
    if key != "analyze":
        raise HTTPException(400, "该环节不支持试运行")
    task = None
    if body and body.task_instruction is not None:
        task = _check_task_instruction(body.task_instruction)
    cfg = settings.get_llm_config()
    if not cfg["api_key"]:
        raise HTTPException(502, "未配置 API Key，请先在系统设置里填 Key 再试运行")
    try:
        if key == "analyze":
            with conn() as c:
                _dry_cands = [name for _, name in _kp_candidates(c, "数学", "初三")]
                _dry_err_types = _error_types(c)
            out = await llm_mod.analyze_question(
                "2(x+3)=14，x=？", "2x+3=14", subject="数学", grade="初三",
                config=cfg, task_instruction=task, candidate_kps=_dry_cands,
                error_types=_dry_err_types, correct_answer="x=4")
            required = ["error_reason", "error_type", "knowledge_points", "solution_steps"]
            usable = bool((out.get("error_reason") or "").strip()
                          or out.get("knowledge_points") or out.get("solution_steps"))
    except llm_mod.LLMUnavailable as e:
        raise HTTPException(502, f"试运行失败：{e}")
    except Exception as e:
        raise HTTPException(502, f"试运行失败：{e}")
    missing = [f for f in required if f not in out]
    ok = not missing and usable and bool(out)
    return {"ok": ok, "parsed": out, "missing_fields": missing,
            "message": "试运行通过：JSON 合法、必填字段齐全" if ok else "试运行没通过：见 missing_fields 或返回为空"}


PROMPT_PAPER_TEST_SAMPLE = Path(__file__).resolve().parent / "tests" / "fixtures" / "yuwen-paper-sample.jpg"


def _paper_test_preview(item, model_used=""):
    """提示词测试预览：一道卡的全部字段原样呈现，不评判缺不缺字段（给家长核对格式用）。"""
    q = _test_recog_preview(item, model_used)
    q["card_no"] = (item.get("card_no") or "").strip()
    return q


@app.post("/api/prompts/paper/test")
async def test_paper_prompt(file: UploadFile | None = File(None),
                            task_instruction: str | None = Form(None),
                            _user=Depends(current_user)):
    """提示词测试（2026-12-06 Tristan 定）：设置页提示词设置里，家长改完
    提示词直接测——选一张图（不选就用语文示例图），按当前提示词（框里正
    在改的那段文本，没改/没传就走默认原文）跑一次整页识别，只显示结果、
    不入库：AI 原文原样返回（ai_raw），解析后的卡片另附、只原样呈现不评判
    缺不缺字段。原图只放临时目录，返回即删；不写 questions 表、不落 uploads。
    失败也返回 200 + ok=False（和测试端口同一口径），前端直接显示原因。"""
    started = time.monotonic()
    task = None
    prompt_source = "default"
    if task_instruction and task_instruction.strip():
        task = _check_task_instruction(task_instruction)
        prompt_source = "edited"
    if file is None:
        if not PROMPT_PAPER_TEST_SAMPLE.exists():
            raise HTTPException(400, "没有示例图：请先选一张图上传再测")
        raw = PROMPT_PAPER_TEST_SAMPLE.read_bytes()
        filename = PROMPT_PAPER_TEST_SAMPLE.name
    else:
        filename = (file.filename or "").lower()
        if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
            raise HTTPException(400, "只支持 JPG/PNG/WebP/HEIC 图片")
        raw = await file.read()
        if len(raw) > 5 * 1024 * 1024:
            raise HTTPException(400, "文件超过 5MB")
        if not raw:
            raise HTTPException(400, "文件是空的")
    raw, _ext = _decode_upload_image(raw, filename)
    cfg = settings.get_llm_config()
    with conn() as c:
        err_types = _error_types(c)
    elapsed_ms = 0
    with tempfile.TemporaryDirectory(prefix="wq-prompt-test-") as tmpd:
        tmp = Path(tmpd) / ("test" + (".png" if _ext == ".png"
                                     else ".webp" if _ext == ".webp" else ".jpg"))
        tmp.write_bytes(raw)
        try:
            res = await llm_mod.vision_recognize_paper(
                str(tmp), config=cfg, task_instruction=task, error_types=err_types)
        except Exception as e:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return {"ok": False, "stored": False, "count": 0, "questions": [],
                    "ai_raw": "", "recognition_warnings": [],
                    "elapsed_ms": elapsed_ms,
                    "vision_model_used": cfg.get("vision_model", ""),
                    "prompt_source": prompt_source,
                    "message": f"识别失败：{e}（测试结果未入库）"}
    elapsed_ms = int((time.monotonic() - started) * 1000)
    questions = [_paper_test_preview(it, res.get("vision_model_used") or "")
                 for it in res["questions"]]
    return {"ok": True, "stored": False, "count": len(questions),
            "questions": questions,
            "ai_raw": res.get("ai_raw_json") or "",
            "recognition_warnings": res.get("recognition_warnings") or [],
            "elapsed_ms": elapsed_ms,
            "vision_model_used": res.get("vision_model_used") or cfg.get("vision_model", ""),
            "prompt_source": prompt_source,
            "message": f"已识别出 {len(questions)} 道题（测试结果未入库，AI 原文见下方）"}


# ---------- 错因分类管理（2026-12-04 Tristan 定：可配，存在 error_types 表） ----------
# 权限（2026-12-05 18:19 Tristan 定：不分权限）：GET/PUT /api/settings 与
# PUT /api/prompts、知识点库管理、错因分类都是 current_user，任何登录用户
# 可看可改，不再按角色区分。
def _error_type_used_count(c, name):
    """在用题数（未删除的题里，主错因或次错因为该分类的去重题数）。"""
    return c.execute(
        "SELECT COUNT(*) FROM questions WHERE deleted_at IS NULL"
        " AND (error_type=? OR error_type_secondary=?)", (name, name)).fetchone()[0]


def _error_type_out(c, row, profile_id=None):
    d = dict(row)
    if profile_id is None:
        d["used_count"] = _error_type_used_count(c, row["name"])
    else:  # 孩子账号只数自己的题，不露别人的题量
        d["used_count"] = c.execute(
            "SELECT COUNT(*) FROM questions WHERE deleted_at IS NULL AND profile_id=?"
            " AND (error_type=? OR error_type_secondary=?)",
            (profile_id, row["name"], row["name"])).fetchone()[0]
    return d


def _fix_secondary_equals_primary(c):
    """改名/迁移后主次错因撞名（次错因必须和主错因不同）时，次错因留空。"""
    c.execute("UPDATE questions SET error_type_secondary=''"
              " WHERE error_type_secondary<>'' AND error_type_secondary=error_type")


@app.get("/api/error-types")
def list_error_types(_user=Depends(current_user)):
    """错因分类列表（下拉、筛选、提示词清单都读这一份）：含解释、案例、在用题数。
    孩子账号在用题数只算自己的。"""
    with conn() as c:
        return [_error_type_out(c, r, _user.get("profile_id")) for r in
                c.execute("SELECT * FROM error_types ORDER BY sort_order, id").fetchall()]


class ErrorTypeBody(BaseModel):
    name: str | None = None
    description: str | None = None
    example: str | None = None


@app.post("/api/error-types")
def create_error_type(body: ErrorTypeBody, _user=Depends(current_user)):
    """新增分类：名必填、1–20 字、不重名；解释/案例可填可空；排在最后。"""
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "分类名必填")
    if len(name) > 20:
        raise HTTPException(400, "分类名最多 20 字")
    with conn() as c:
        if c.execute("SELECT 1 FROM error_types WHERE name=?", (name,)).fetchone():
            raise HTTPException(400, f"已有同名分类：{name}")
        nxt = (c.execute("SELECT COALESCE(MAX(sort_order), 0) FROM error_types")
               .fetchone()[0] or 0) + 1
        cur = c.execute("INSERT INTO error_types (name, is_pending, sort_order, description, example)"
                        " VALUES (?,?,?, ?,?)",
                        (name, 0, nxt, (body.description or "").strip(),
                         (body.example or "").strip()))
        row = c.execute("SELECT * FROM error_types WHERE id=?", (cur.lastrowid,)).fetchone()
        return _error_type_out(c, row)


@app.put("/api/error-types/{tid}")
def update_error_type(tid: int, body: ErrorTypeBody, _user=Depends(current_user)):
    """改分类：改名/改解释/改案例；待判断不可改名（解释/案例可改）。
    改名时已有题的主/次错因、AI 原始判断同步改新名，不断关联。"""
    with conn() as c:
        row = c.execute("SELECT * FROM error_types WHERE id=?", (tid,)).fetchone()
        if not row:
            raise HTTPException(404, "没有这个错因分类")
        old_name = row["name"]
        new_name = (body.name.strip() if body.name is not None else old_name)
        if not new_name:
            raise HTTPException(400, "分类名不能为空")
        if len(new_name) > 20:
            raise HTTPException(400, "分类名最多 20 字")
        if row["is_pending"] and new_name != old_name:
            raise HTTPException(400, "“待判断”是兜底分类，不可改名")
        if new_name != old_name and c.execute(
                "SELECT 1 FROM error_types WHERE name=? AND id<>?", (new_name, tid)).fetchone():
            raise HTTPException(400, f"已有同名分类：{new_name}")
        c.execute("UPDATE error_types SET name=?, description=?, example=? WHERE id=?",
                  (new_name,
                   (body.description.strip() if body.description is not None
                    else row["description"]),
                   (body.example.strip() if body.example is not None else row["example"]),
                   tid))
        if new_name != old_name:
            for col in ("error_type", "error_type_secondary", "ai_error_type"):
                c.execute(f"UPDATE questions SET {col}=? WHERE {col}=?",
                          (new_name, old_name))
            _fix_secondary_equals_primary(c)
        row2 = c.execute("SELECT * FROM error_types WHERE id=?", (tid,)).fetchone()
        return _error_type_out(c, row2)


@app.delete("/api/error-types/{tid}")
def delete_error_type(tid: int, reassign_to: int | None = None,
                      _user=Depends(current_user)):
    """删分类：待判断不可删；有题在用时必须传 reassign_to（接收分类 id），
    同一事务里把在用题的主/次错因批量移过去再删；不传就 400 并报在用题数。
    接收分类可以是待判断：主错因移成待判断，次错因移成空（次错因不能是待判断）。"""
    with conn() as c:
        row = c.execute("SELECT * FROM error_types WHERE id=?", (tid,)).fetchone()
        if not row:
            raise HTTPException(404, "没有这个错因分类")
        if row["is_pending"]:
            raise HTTPException(400, "“待判断”是兜底分类，不可删除")
        used = _error_type_used_count(c, row["name"])
        if used and reassign_to is None:
            raise HTTPException(400, f"这个分类还有 {used} 道题在用，不能直接删："
                                     "先选一个接收分类，把题批量移过去再删")
        moved = 0
        if used and reassign_to is not None:
            if reassign_to == tid:
                raise HTTPException(400, "接收分类不能是自己")
            target = c.execute("SELECT * FROM error_types WHERE id=?", (reassign_to,)).fetchone()
            if not target:
                raise HTTPException(400, "接收的分类不存在")
            tname = target["name"]
            moved = used
            c.execute("UPDATE questions SET error_type=? WHERE error_type=? AND deleted_at IS NULL",
                      (tname, row["name"]))
            if target["is_pending"]:
                c.execute("UPDATE questions SET error_type_secondary='' "
                          "WHERE error_type_secondary=? AND deleted_at IS NULL", (row["name"],))
            else:
                c.execute("UPDATE questions SET error_type_secondary=? "
                          "WHERE error_type_secondary=? AND deleted_at IS NULL",
                          (tname, row["name"]))
            c.execute("UPDATE questions SET ai_error_type=? WHERE ai_error_type=?",
                      (tname, row["name"]))
            _fix_secondary_equals_primary(c)
        c.execute("DELETE FROM error_types WHERE id=?", (tid,))
        return {"deleted": tid, "deleted_name": row["name"], "moved_questions": moved}


@app.get("/api/admin/prompts")
def admin_list_prompts(_user=Depends(current_user)):
    """Muse 收录用：只读接口（任何登录账号可用），只读 ai_prompt_configs 表，不直接拿数据库文件。"""
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM ai_prompt_configs ORDER BY rowid")]


@app.get("/api/admin/prompts/history")
def admin_prompt_history(prompt_key: str | None = None, limit: int = 50,
                         _user=Depends(current_user)):
    """Muse 收录用：只读接口（任何登录账号可用），只读 ai_prompt_history 表。"""
    with conn() as c:
        lim = max(1, min(limit, 200))
        if prompt_key:
            rows = c.execute("SELECT * FROM ai_prompt_history WHERE prompt_key=? ORDER BY id DESC LIMIT ?",
                             (prompt_key, lim))
        else:
            rows = c.execute("SELECT * FROM ai_prompt_history ORDER BY id DESC LIMIT ?", (lim,))
        return [dict(r) for r in rows]


# ---------- 知识点标准库 + 聚合 + 总结 ----------
@app.get("/api/knowledge-points/library")
def kp_library(subject: str | None = None, grade: str | None = None,
               parent_id: str | None = None, include_inactive: bool = False,
               _user=Depends(current_user)):
    """标准知识点库（三级：学科→领域→具体知识点）。
    grade 筛选：某年级 → 该年级适用 + 未分年级（grades 为空，适用全部）；
    grade=未分年级 → 只列未标年级的点。
    默认只列启用中的点（is_active=1）；include_inactive=1 时停用的也列出。
    parent_id 给了只列该上级的子知识点。"""
    if grade is not None and grade != "未分年级" and grade not in GRADES:
        raise HTTPException(400, f"年级不在 12 个年级里：{grade}")
    with conn() as c:
        if subject:
            rows = c.execute("SELECT * FROM knowledge_points WHERE subject=? ORDER BY domain, name", (subject,))
        else:
            rows = c.execute("SELECT * FROM knowledge_points ORDER BY subject, domain, name")
        out = []
        for r in rows:
            d = _kp_row_out(r)
            if not include_inactive and d["is_active"] == 0:
                continue
            if parent_id is not None and d["parent_id"] != parent_id:
                continue
            if grade is not None:
                if grade == "未分年级":
                    if d["grades"]:
                        continue
                elif d["grades"] and grade not in d["grades"]:
                    continue
            out.append(d)
        return out


@app.get("/api/knowledge-points/library/import-sources")
def kp_library_import_sources(_user=Depends(current_user)):
    """阶段三：外部库导入状态（2026-12-04 已导 cn-math-taxonomy 子集）。
    点数/边数从库里实时数，导入脚本 scripts/import_knowledge.py。"""
    with conn() as c:
        n = c.execute("SELECT COUNT(*) FROM knowledge_points"
                      " WHERE external_id IS NOT NULL AND external_id<>''").fetchone()[0]
        e = c.execute("SELECT COUNT(*) FROM knowledge_prerequisites").fetchone()[0]
    return {"status": "imported" if n else "planned",
            "note": "cn-math-taxonomy 子集已导入（含先修闭包向上 2 层）" if n else "阶段三再导",
            "sources": [{"id": "cn-math-taxonomy", "name": "cn-math-taxonomy",
                         "points": n, "edges": e, "license": "CC BY-NC 4.0",
                         "url": "https://github.com/xiaoyang111222/cn-math-taxonomy",
                         "attribution_required": True,
                         "status": "imported" if n else "planned"}]}


@app.get("/api/knowledge-points/{kp_id}/prerequisites")
def kp_prerequisites(kp_id: str, _user=Depends(current_user)):
    """前置知识点查询（阶段三导入的先修边；阶段四的薄弱分析/回溯诊断用它）。
    hard=必须先会，soft=相关提示；先修边的理由是原库给的，未经教师审核，
    只当提示、不当定论。"""
    with conn() as c:
        row = c.execute("SELECT id FROM knowledge_points WHERE id=?", (kp_id,)).fetchone()
        if not row:
            raise HTTPException(404, "标准库里没有这个知识点")
        rows = c.execute(
            """SELECT p.prerequisite_id, p.strength, p.reason, k.name, k.subject
               FROM knowledge_prerequisites p
               JOIN knowledge_points k ON k.id=p.prerequisite_id
               WHERE p.topic_id=? ORDER BY p.strength, k.name""", (kp_id,)).fetchall()
    return {"knowledge_point_id": kp_id,
            "prerequisites": [dict(r) for r in rows], "status": "ready"}


@app.get("/api/knowledge-points/library/meta")
def kp_library_meta(_user=Depends(current_user)):
    """知识点库来源许可和数据版本：阶段二 seed-2（35 点基础 + 四年级/初三
    59 个核心点，共 94 点）；cn-math-taxonomy（CC BY-NC 4.0）453 点全量导入
    是阶段三，导入时再署名；阶段四知识图谱只留接口。"""
    with conn() as c:
        rows = c.execute("SELECT key, value FROM kp_library_meta").fetchall()
        return {r["key"]: r["value"] for r in rows}


# ---------- P0 知识点库管理：新增 / 改名 / 调层级 / 删（有关联先归类） ----------
# 标准库是全局的（不按孩子分），增改删任何登录账号都能做；每点的各孩子题数看
# /api/admin/manage/knowledge-points 树接口。
class KpLibraryCreateBody(BaseModel):
    id: str | None = None
    subject: str
    domain: str = ""
    name: str
    aliases: list[str] = []
    grades: list[str] = []
    parent_id: str | None = None
    is_active: int = 1


class KpLibraryUpdateBody(BaseModel):
    subject: str | None = None
    domain: str | None = None
    name: str | None = None
    aliases: list[str] | None = None
    grades: list[str] | None = None
    # parent_id：None=不动，""=清掉上级，值=改上级；is_active：None=不动，0=停用，1=启用
    parent_id: str | None = None
    is_active: int | None = None


def _kp_linked_count(c, kp_id):
    return c.execute("""SELECT COUNT(*) FROM question_knowledge_points l
                        JOIN questions q ON q.id=l.question_id
                        WHERE l.knowledge_point_id=? AND q.deleted_at IS NULL""",
                     (kp_id,)).fetchone()[0]


def _validate_kp_grades(grades):
    """知识点关联年级校验：只认 12 个年级值（GRADES），去重后按年级优先顺序
    （GRADE_ORDER：小学四年级、初三在前）排；空列表 = 未分年级（适用全部年级，
    不丢数据）。非法值 400。"""
    if grades is None:
        return None
    if not isinstance(grades, list):
        raise HTTPException(400, "grades 必须是年级列表")
    bad = [g for g in grades if g not in GRADES]
    if bad:
        raise HTTPException(400, f"年级不在 12 个年级里：{', '.join(bad)}")
    return [g for g in GRADE_ORDER if g in grades]


@app.post("/api/knowledge-points/library")
def kp_library_create(body: KpLibraryCreateBody, _user=Depends(current_user)):
    """新增知识点：id 不给则自动生成 custom-…；同学科同模块下重名拒绝。
    parent_id 可挂上级（同学科、启用中）；is_active=0 可直接建停用点。"""
    if not (body.subject or "").strip() or not (body.name or "").strip():
        raise HTTPException(400, "学科和知识点名必填")
    if body.subject not in SUBJECT_POOL:
        raise HTTPException(400, f"学科不在学科池：{body.subject}")
    if body.is_active not in (0, 1):
        raise HTTPException(400, "is_active 只能是 0（停用）或 1（启用）")
    grades = _validate_kp_grades(body.grades)
    kid = (body.id or "").strip() or ("custom-" + uuid.uuid4().hex[:12])
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", kid):
        raise HTTPException(400, "知识点 ID 只能是字母/数字/下划线/横线")
    with conn() as c:
        if c.execute("SELECT 1 FROM knowledge_points WHERE id=?", (kid,)).fetchone():
            raise HTTPException(400, f"知识点 ID 已存在：{kid}")
        dup = c.execute("SELECT 1 FROM knowledge_points WHERE subject=? AND domain=? AND name=?",
                        (body.subject, body.domain or "", body.name.strip())).fetchone()
        if dup:
            raise HTTPException(400, "该学科该模块下已有同名知识点")
        parent_id = _validate_kp_parent(c, kid, body.parent_id, body.subject)
        c.execute("""INSERT INTO knowledge_points (id, subject, domain, name, aliases, grades, parent_id, is_active)
                     VALUES (?,?,?,?,?,?,?,?)""",
                  (kid, body.subject, body.domain or "", body.name.strip(),
                   json.dumps(body.aliases or [], ensure_ascii=False),
                   json.dumps(grades or [], ensure_ascii=False), parent_id, body.is_active))
        row = c.execute("SELECT * FROM knowledge_points WHERE id=?", (kid,)).fetchone()
        return _kp_row_out(row)


@app.put("/api/knowledge-points/library/{kp_id}")
def kp_library_update(kp_id: str, body: KpLibraryUpdateBody, _user=Depends(current_user)):
    """改知识点：改名 / 调模块（domain）/ 改别名与适用年级 / 挂上级 / 停用启用；
    改名时旧名自动进别名、已关联题的知识点名同步改新名，不断关联。改学科时
    有关联题拒绝（先把题重新归类到目标学科的点，再改）。停用时有启用中的
    子知识点拒绝（先停用或改走子知识点）；停用不删关联，只退候选/匹配。"""
    with conn() as c:
        row = c.execute("SELECT * FROM knowledge_points WHERE id=?", (kp_id,)).fetchone()
        if not row:
            raise HTTPException(404, "标准库里没有这个知识点")
        old_name = row["name"]
        new_subject = body.subject if body.subject is not None else row["subject"]
        if body.subject is not None and body.subject not in SUBJECT_POOL:
            raise HTTPException(400, f"学科不在学科池：{body.subject}")
        if body.subject is not None and body.subject != row["subject"]:
            if _kp_linked_count(c, kp_id):
                raise HTTPException(400, "这个知识点还有关联的错题，不能直接改学科：先把题重新归类")
        new_name = (body.name.strip() if body.name is not None else row["name"])
        if not new_name:
            raise HTTPException(400, "知识点名不能为空")
        if new_name != old_name:
            dup = c.execute("SELECT 1 FROM knowledge_points WHERE subject=? AND domain=? AND name=? AND id<>?",
                            (new_subject, body.domain if body.domain is not None else row["domain"],
                             new_name, kp_id)).fetchone()
            if dup:
                raise HTTPException(400, "该学科该模块下已有同名知识点")
        aliases = body.aliases if body.aliases is not None else json.loads(row["aliases"] or "[]")
        if new_name != old_name and old_name not in aliases:
            aliases = [*aliases, old_name]
        new_grades = _validate_kp_grades(body.grades) if body.grades is not None \
            else json.loads(row["grades"] or "[]")
        # 上级：None=不动，""=清掉，值=改上级（同学科、启用中、不成环）
        if body.parent_id is None:
            new_parent = row["parent_id"]
        elif body.parent_id == "":
            new_parent = None
        else:
            new_parent = _validate_kp_parent(c, kp_id, body.parent_id, new_subject)
        new_active = int(row["is_active"]) if body.is_active is None else body.is_active
        if body.is_active is not None and body.is_active not in (0, 1):
            raise HTTPException(400, "is_active 只能是 0（停用）或 1（启用）")
        if new_active == 0 and int(row["is_active"]) == 1 and _kp_active_children(c, kp_id):
            raise HTTPException(400, "这个知识点还有启用中的子知识点，不能直接停用：先停用或改走子知识点")
        c.execute("""UPDATE knowledge_points SET subject=?, domain=?, name=?, aliases=?, grades=?,
                     parent_id=?, is_active=? WHERE id=?""",
                  (new_subject,
                   body.domain if body.domain is not None else row["domain"],
                   new_name, json.dumps(aliases, ensure_ascii=False),
                   json.dumps(new_grades, ensure_ascii=False),
                   new_parent, new_active,
                   kp_id))
        if new_name != old_name:
            # 已关联题的自由文本知识点名同步改名，不断关联
            for r in c.execute("""SELECT q.id, q.knowledge_points FROM questions q
                                  JOIN question_knowledge_points l ON l.question_id=q.id
                                  WHERE l.knowledge_point_id=? AND q.deleted_at IS NULL""",
                               (kp_id,)).fetchall():
                try:
                    names = json.loads(r["knowledge_points"] or "[]")
                except (json.JSONDecodeError, TypeError):
                    names = []
                if old_name in names:
                    names = [new_name if n == old_name else n for n in names]
                    c.execute("UPDATE questions SET knowledge_points=? WHERE id=?",
                              (json.dumps(names, ensure_ascii=False), r["id"]))
        row2 = c.execute("SELECT * FROM knowledge_points WHERE id=?", (kp_id,)).fetchone()
        return _kp_row_out(row2)


@app.delete("/api/knowledge-points/library/{kp_id}")
def kp_library_delete(kp_id: str, reassign_to: str | None = None,
                      _user=Depends(current_user)):
    """删知识点：有关联题时必须先重新归类——传 reassign_to（同科目另一点）
    一次把关联全挪过去，不直接丢关联；不传则 400 并报关联题数。
    有子知识点时先改走/删除子知识点再删（不级联删）。
    无关联直接删（连同该点的学生统计/总结一起清）。"""
    with conn() as c:
        row = c.execute("SELECT * FROM knowledge_points WHERE id=?", (kp_id,)).fetchone()
        if not row:
            raise HTTPException(404, "标准库里没有这个知识点")
        kids = c.execute("SELECT id, name FROM knowledge_points WHERE parent_id=?", (kp_id,)).fetchall()
        if kids:
            raise HTTPException(400, "这个知识点还有子知识点（{}），不能直接删：先改走或删除子知识点".format(
                "、".join(k["name"] for k in kids)))
        linked = c.execute("""SELECT q.id, q.profile_id, q.knowledge_points, l.is_primary
                              FROM question_knowledge_points l
                              JOIN questions q ON q.id=l.question_id
                              WHERE l.knowledge_point_id=? AND q.deleted_at IS NULL""",
                           (kp_id,)).fetchall()
        if linked and not reassign_to:
            raise HTTPException(400, f"这个知识点还有 {len(linked)} 道关联错题，不能直接删："
                                     "先把题重新归类，或传 reassign_to 指定接收的知识点")
        moved = 0
        if linked and reassign_to:
            if reassign_to == kp_id:
                raise HTTPException(400, "reassign_to 不能是自己")
            target = c.execute("SELECT * FROM knowledge_points WHERE id=?", (reassign_to,)).fetchone()
            if not target:
                raise HTTPException(400, f"接收的知识点不存在：{reassign_to}")
            if target["subject"] != row["subject"]:
                raise HTTPException(400, "接收的知识点必须与原知识点同学科")
            profiles = set()
            for r in linked:
                profiles.add(r["profile_id"])
                has_target = c.execute("""SELECT is_primary FROM question_knowledge_points
                                          WHERE question_id=? AND knowledge_point_id=?""",
                                       (r["id"], reassign_to)).fetchone()
                if has_target:
                    c.execute("DELETE FROM question_knowledge_points WHERE question_id=? AND knowledge_point_id=?",
                              (r["id"], kp_id))
                else:
                    c.execute("""UPDATE question_knowledge_points SET knowledge_point_id=?
                                 WHERE question_id=? AND knowledge_point_id=?""",
                              (reassign_to, r["id"], kp_id))
                try:
                    names = json.loads(r["knowledge_points"] or "[]")
                except (json.JSONDecodeError, TypeError):
                    names = []
                names = [target["name"] if n == row["name"] else n for n in names]
                names = list(dict.fromkeys(names))
                c.execute("UPDATE questions SET knowledge_points=? WHERE id=?",
                          (json.dumps(names, ensure_ascii=False), r["id"]))
                moved += 1
            for pid in profiles:
                _refresh_kp_stats(c, pid, reassign_to)
        c.execute("DELETE FROM question_knowledge_points WHERE knowledge_point_id=?", (kp_id,))
        c.execute("DELETE FROM student_knowledge_stats WHERE knowledge_point_id=?", (kp_id,))
        c.execute("DELETE FROM student_knowledge_summaries WHERE knowledge_point_id=?", (kp_id,))
        c.execute("DELETE FROM knowledge_points WHERE id=?", (kp_id,))
        return {"deleted": kp_id, "moved_questions": moved}


@app.get("/api/knowledge-points/unclassified")
def kp_unclassified(profile: int = Query(...), _user=Depends(current_user)):
    """待归类：分析完了但一个标准知识点都没匹配上的题（不自动新建，等维护者处理）。"""
    with conn() as c:
        get_profile(c, profile)
        rows = c.execute("""SELECT * FROM questions WHERE profile_id=? AND deleted_at IS NULL
                            AND analysis_status='success'
                            AND NOT EXISTS (SELECT 1 FROM question_knowledge_points l
                                            WHERE l.question_id=questions.id)
                            ORDER BY created_at DESC""", (profile,)).fetchall()
        return [row2dict(r) for r in rows]


def _kp_detail(c, profile_id, kp_id):
    """一个知识点的聚合详情：题数、反复错的题、复习表现、薄弱度评分、最新总结。"""
    kp = c.execute("SELECT * FROM knowledge_points WHERE id=?", (kp_id,)).fetchone()
    if not kp:
        return None
    d = dict(kp)
    for k in ("aliases", "grades"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except json.JSONDecodeError:
            d[k] = []
    stat = c.execute("SELECT * FROM student_knowledge_stats WHERE profile_id=? AND knowledge_point_id=?",
                     (profile_id, kp_id)).fetchone()
    qs = c.execute("""SELECT q.* FROM questions q JOIN question_knowledge_points l ON l.question_id=q.id
                      WHERE q.profile_id=? AND l.knowledge_point_id=? AND q.deleted_at IS NULL
                      ORDER BY q.wrong_count DESC, q.created_at DESC""",
                   (profile_id, kp_id)).fetchall()
    repeat = [q for q in qs if (q["wrong_count"] or 0) >= 2]
    wrong_total = sum(q["wrong_count"] or 0 for q in qs)
    last = c.execute("""SELECT MAX(x) d FROM (
                          SELECT substr(q.created_at,1,10) x FROM questions q
                          JOIN question_knowledge_points l ON l.question_id=q.id
                          WHERE q.profile_id=? AND l.knowledge_point_id=?
                          UNION ALL
                          SELECT review_date x FROM reviews r
                          JOIN question_knowledge_points l ON l.question_id=r.question_id
                          WHERE r.profile_id=? AND l.knowledge_point_id=?)""",
                     (profile_id, kp_id, profile_id, kp_id)).fetchone()
    last_days = 999
    if last and last["d"]:
        try:
            last_days = (date.today() - date.fromisoformat(last["d"])).days
        except ValueError:
            last_days = 999
    summ = c.execute("""SELECT * FROM student_knowledge_summaries
                        WHERE profile_id=? AND knowledge_point_id=?
                        ORDER BY generated_at DESC LIMIT 1""", (profile_id, kp_id)).fetchone()
    mastered_all = bool(qs) and all(q["mastery_status"] == "mastered" for q in qs)
    d["question_count"] = len(qs)
    d["wrong_total"] = wrong_total
    d["repeat_count"] = len(repeat)
    d["repeat_questions"] = [row2dict(q) for q in repeat[:3]]
    d["review_count"] = stat["review_count"] if stat else 0
    d["correct_count"] = stat["correct_count"] if stat else 0
    d["weak_score"] = _kp_weak_score(len(qs), len(repeat), d["review_count"], d["correct_count"], last_days)
    d["last_activity_days"] = last_days
    d["mastered_all"] = mastered_all
    d["summary"] = None
    if summ:
        try:
            d["summary"] = json.loads(summ["summary_json"] or "{}")
        except json.JSONDecodeError:
            d["summary"] = {}
        d["summary"]["mastery_level"] = summ["mastery_level"]
        d["summary"]["generated_at"] = summ["generated_at"]
        try:
            d["summary"]["evidence_question_ids"] = json.loads(summ["evidence_question_ids"] or "[]")
        except json.JSONDecodeError:
            d["summary"]["evidence_question_ids"] = []
    return d


@app.get("/api/knowledge-points/trends")
def kp_trends(profile: int = Query(...), _user=Depends(current_user)):
    """每周趋势（简短）：每个知识点本周 vs 上周的新增错题、复习数、做对率。"""
    with conn() as c:
        get_profile(c, profile)
        today_d = date.today()
        monday = today_d - timedelta(days=today_d.weekday())
        last_monday = monday - timedelta(days=7)
        ids = [r[0] for r in c.execute(
            "SELECT DISTINCT knowledge_point_id FROM question_knowledge_points l "
            "JOIN questions q ON q.id=l.question_id WHERE q.profile_id=? AND q.deleted_at IS NULL",
            (profile,))]
        out = []
        for kid in ids:
            kp = c.execute("SELECT * FROM knowledge_points WHERE id=?", (kid,)).fetchone()

            def _counts(since, until):
                nq = c.execute("""SELECT COUNT(*) FROM questions q JOIN question_knowledge_points l
                                  ON l.question_id=q.id WHERE q.profile_id=? AND l.knowledge_point_id=?
                                  AND substr(q.created_at,1,10)>=? AND substr(q.created_at,1,10)<?""",
                               (profile, kid, since, until)).fetchone()[0]
                rr = c.execute("""SELECT COUNT(*), COALESCE(SUM(CASE WHEN r.result='correct' THEN 1 ELSE 0 END),0)
                                  FROM reviews r JOIN question_knowledge_points l ON l.question_id=r.question_id
                                  WHERE r.profile_id=? AND l.knowledge_point_id=?
                                  AND r.review_date>=? AND r.review_date<?""",
                               (profile, kid, since, until)).fetchone()
                return nq, rr[0], rr[1]
            nq, nr, ok = _counts(monday.isoformat(), (monday + timedelta(days=7)).isoformat())
            pq, pr, pok = _counts(last_monday.isoformat(), monday.isoformat())
            out.append({"knowledge_point_id": kid, "name": kp["name"], "subject": kp["subject"],
                        "week_new": nq, "last_week_new": pq,
                        "week_reviews": nr, "week_correct_rate": round(ok / nr, 2) if nr else 0,
                        "last_week_reviews": pr,
                        "last_week_correct_rate": round(pok / pr, 2) if pr else 0})
        return out


@app.get("/api/knowledge-points")
def kp_top10(profile: int = Query(...), _user=Depends(current_user)):
    """薄弱 Top 10：按综合薄弱度评分排（错题频率 30%+重复错误 30%+重练表现 25%+
    时间衰减 15%），不按错题数排；已掌握的退出榜；数据不足不硬凑 10 个。"""
    with conn() as c:
        get_profile(c, profile)
        ids = [r[0] for r in c.execute(
            "SELECT DISTINCT knowledge_point_id FROM question_knowledge_points l "
            "JOIN questions q ON q.id=l.question_id WHERE q.profile_id=? AND q.deleted_at IS NULL",
            (profile,))]
        out = []
        for kid in ids:
            d = _kp_detail(c, profile, kid)
            if not d or d["mastered_all"]:
                continue
            if not (d["question_count"] >= 2 or (d["question_count"] == 1 and d["wrong_total"] >= 2)):
                continue
            out.append(d)
        out.sort(key=lambda x: -x["weak_score"])
        return out[:10]


@app.get("/api/knowledge-points/{kp_id}")
def kp_detail(kp_id: str, profile: int = Query(...), _user=Depends(current_user)):
    with conn() as c:
        get_profile(c, profile)
        d = _kp_detail(c, profile, kp_id)
        if not d:
            raise HTTPException(404, "标准库里没有这个知识点")
        return d


@app.get("/api/questions/{qid}/knowledge-points")
def question_kps(qid: int, profile: int = Query(...)):
    """一道题匹配到的标准知识点（主/辅），一个都没匹配到就是待归类。"""
    with conn() as c:
        get_question(c, qid, profile)
        rows = c.execute("""SELECT k.*, l.is_primary FROM question_knowledge_points l
                            JOIN knowledge_points k ON k.id=l.knowledge_point_id
                            WHERE l.question_id=? ORDER BY l.is_primary DESC, l.id""", (qid,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("aliases", "grades"):
                try:
                    d[k] = json.loads(d.get(k) or "[]")
                except json.JSONDecodeError:
                    d[k] = []
            out.append(d)
        return {"question_id": qid, "knowledge_points": out,
                "pending_classification": len(out) == 0}


class QuestionKpsBody(BaseModel):
    knowledge_point_ids: list[str]


@app.post("/api/questions/{qid}/knowledge-points")
def set_question_kps(qid: int, body: QuestionKpsBody, profile: int = Query(...), _user=Depends(current_user)):
    """维护者手动归类：按标准库 ID 指定（第 1 个为主知识点，最多 5 个）；
    同时把知识点名写回 questions.knowledge_points，保证之后自动同步不丢。"""
    if not body.knowledge_point_ids:
        raise HTTPException(400, "至少选 1 个知识点")
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
        _set_question_kps_validated(c, q, prof, body.knowledge_point_ids)
        return {"question_id": qid, "knowledge_point_ids": body.knowledge_point_ids}


# ---------- P0 错题库管理：总览 / 管理列表与详情 / 批量改 / 管理统计 ----------
# 管理库只含已入库的题（2026-12-05 22:53 Tristan 定：识别后点确认才入库；
# 未确认的识别卡只在识别结果区/待审校队列，不进管理库。22:53 之前的旧版
# 待确认残留由 init_db 迁移改已入库，见启动迁移）。
_MANAGE_WHERE = "profile_id=? AND deleted_at IS NULL AND collection_status='collected'"
# 全部孩子口径：_MANAGE_WHERE 去掉 profile_id=?，其余口径不变。
_MANAGE_WHERE_ALL = "deleted_at IS NULL AND collection_status='collected'"


def _resolve_manage_profile(c, profile):
    """管理页孩子参数：整数 id=单个孩子（不存在/已停用 → 404）；'all'=全部孩子。
    返回 (profile_id 或 None, [档案行])；None 表示全部孩子、不按档案过滤。"""
    if isinstance(profile, str) and profile.strip().lower() == "all":
        return None, c.execute("SELECT * FROM profiles").fetchall()
    try:
        pid = int(profile)
    except (TypeError, ValueError):
        raise HTTPException(400, "profile 只能是孩子 id 或 all（全部）")
    return pid, [get_profile(c, pid)]


def _mw(profile):
    """管理 WHERE + 参数：单个孩子沿用 _MANAGE_WHERE，全部用 _MANAGE_WHERE_ALL。"""
    return (_MANAGE_WHERE, [profile]) if profile is not None else (_MANAGE_WHERE_ALL, [])


def _manage_filters(c, profile, subject=None, grade=None, knowledge_point=None,
                    error_type=None, difficulty=None, review_status=None, q=None,
                    scope="confirmed", due=False):
    """管理列表共用 WHERE：返回 (where_sql, args)；grade 与档案不符直接返回 None
    表示空集（档案已按孩子隔离，年级是档案的属性，不跨孩子查）。
    profile=None 表示全部孩子：不按档案过滤，grade 改走档案表 EXISTS 校验。
    scope 参数保留兼容（confirmed/pending/all 都一样）；管理库只含已入库的题，
    未确认的识别卡不在这里（2026-12-05 22:53 Tristan 定：识别后点确认才入库）；
    due=只含到期待复习的（在学且下次复习日<=今天）。"""
    prof = get_profile(c, profile) if profile is not None else None
    if grade is not None and profile is not None and grade != prof["grade"]:
        return None, []
    if scope not in ("confirmed", "pending", "all"):
        raise HTTPException(400, "scope 只能是 confirmed/pending/all（已确认/待确认/全部）")
    args = [profile] if profile is not None else []
    _pfx = "profile_id=? AND " if profile is not None else ""
    sql = _pfx + "deleted_at IS NULL AND collection_status='collected'"
    if grade is not None and profile is None:
        sql += " AND EXISTS (SELECT 1 FROM profiles p WHERE p.id=questions.profile_id AND p.grade=?)"
        args.append(grade)
    if due:
        sql += " AND mastery_status='learning' AND next_review_date<=?"
        args.append(date.today().isoformat())
    if subject:
        sql += " AND subject=?"; args.append(subject)
    if knowledge_point:
        sql += (" AND EXISTS (SELECT 1 FROM question_knowledge_points l "
                "WHERE l.question_id=questions.id AND l.knowledge_point_id=?)")
        args.append(knowledge_point)
    if error_type:
        sql += " AND error_type=?"; args.append(error_type)
    if difficulty:
        if difficulty not in DIFFICULTY_LABELS:
            raise HTTPException(400, "difficulty 只能是 simple/normal/hard（简单/中等/困难）")
        sql += " AND difficulty=?"; args.append(difficulty)
    if review_status:
        if review_status == "archived":
            review_status = "mastered"
        _check_manage_status(review_status)
        sql += " AND " + _manage_status_sql(review_status)
    if q:
        sql += (" AND (question_text LIKE ? OR knowledge_points LIKE ?"
                " OR error_type LIKE ? OR error_reason LIKE ?)")
        args += [f"%{q}%"] * 4
    return sql, args


def _manage_sort(sort):
    if sort is None or sort == "latest":
        return " ORDER BY created_at DESC, id DESC"
    if sort == "earliest":
        return " ORDER BY created_at ASC, id ASC"
    if sort == "difficulty":
        return (" ORDER BY CASE difficulty WHEN 'hard' THEN 0 WHEN 'normal' THEN 1"
                " ELSE 2 END, created_at DESC, id DESC")
    if sort == "priority":
        return (" ORDER BY interval_stage ASC, next_review_date ASC,"
                " wrong_count DESC, created_at DESC")
    if sort == "last_review":
        return " ORDER BY last_review_at IS NULL, last_review_at DESC, id DESC"
    raise HTTPException(400, "sort 只能是 latest/earliest/difficulty/priority/last_review")


@app.get("/api/admin/manage/overview")
def manage_overview(profile: str = Query(...), _user=Depends(current_user)):
    """管理总览（按孩子隔离，profile=all 时汇总全部孩子）：总量/各学科数/
    各复习状态数/最近新增/最薄弱知识点。总量=已入库的未删除题（未确认的识别卡
    不计，等用户点录入才进库，2026-12-05 22:53 Tristan 定）；mastered/due/
    各复习状态/最近新增都是已入库口径。orphan_subjects 列出题在、但学科已不在该孩子学科里的学科
    （改学科后留下的孤儿题，学科页导航里没有入口，只能从管理页找）；all 时指
    不在任一孩子学科里的学科。"""
    with conn() as c:
        pid, profs = _resolve_manage_profile(c, profile)
        today_s = date.today().isoformat()
        where, wargs = _mw(pid)
        _pfx = "profile_id=? AND " if pid is not None else ""
        _pargs = [pid] if pid is not None else []
        _subjects = []
        for _pr in profs:
            for _s in profile_subjects(_pr):
                if _s not in _subjects:
                    _subjects.append(_s)
        total = c.execute("SELECT COUNT(*) FROM questions WHERE " + _pfx + "deleted_at IS NULL AND collection_status='collected'",
                          _pargs).fetchone()[0]
        mastered = c.execute(
            f"SELECT COUNT(*) FROM questions WHERE {where} AND "
            "(mastery_status='mastered' OR review_status='archived')", wargs).fetchone()[0]
        due = c.execute(
            f"SELECT COUNT(*) FROM questions WHERE {where} AND "
            "mastery_status='learning' AND next_review_date<=?", (*wargs, today_s)).fetchone()[0]
        by_status = {}
        for st in MANAGE_STATUSES:
            by_status[st] = c.execute(
                f"SELECT COUNT(*) FROM questions WHERE {where} AND "
                + _manage_status_sql(st), wargs).fetchone()[0]
        by_subject = []
        for s in _subjects:
            by_subject.append({
                "subject": s,
                "total": c.execute("SELECT COUNT(*) FROM questions WHERE " + _pfx + "deleted_at IS NULL AND collection_status='collected' AND subject=?",
                                   (*_pargs, s)).fetchone()[0],
                "mastered": c.execute(
                    f"SELECT COUNT(*) FROM questions WHERE {where} AND subject=?"
                    " AND (mastery_status='mastered' OR review_status='archived')",
                    (*wargs, s)).fetchone()[0],
                "due": c.execute(
                    f"SELECT COUNT(*) FROM questions WHERE {where} AND subject=?"
                    " AND mastery_status='learning' AND next_review_date<=?",
                    (*wargs, s, today_s)).fetchone()[0]})
        recent = [_manage_row(r) for r in c.execute(
            f"SELECT * FROM questions WHERE {where} ORDER BY created_at DESC, id DESC LIMIT 5",
            wargs).fetchall()]
        agg = {}
        for r in c.execute(
                f"SELECT knowledge_points, wrong_count FROM questions WHERE {where}",
                wargs).fetchall():
            for kp in json.loads(r["knowledge_points"] or "[]"):
                agg[kp] = agg.get(kp, 0) + max(1, r["wrong_count"])
        weakest = (max(agg.items(), key=lambda x: x[1]) if agg else None)
        orphan_subjects = [
            {"subject": r[0], "total": r[1]}
            for r in c.execute(
                "SELECT subject, COUNT(*) FROM questions WHERE " + _pfx + "deleted_at IS NULL AND collection_status='collected'"
                " GROUP BY subject ORDER BY COUNT(*) DESC", _pargs).fetchall()
            if r[0] not in _subjects]
        return {"profile": profile_out(profs[0]) if pid is not None else None,
                "all": pid is None, "total": total,
                "mastered": mastered,
                "due": due,
                "by_subject": by_subject, "by_review_status": by_status,
                "orphan_subjects": orphan_subjects,
                "recent": recent,
                "weakest_knowledge_point": ({"knowledge_point": weakest[0], "score": weakest[1]}
                                            if weakest else None)}


@app.get("/api/admin/manage/questions")
def manage_list(profile: str = Query(...), q: str | None = None,
                subject: str | None = None, grade: str | None = None,
                knowledge_point: str | None = None, error_type: str | None = None,
                difficulty: str | None = None, review_status: str | None = None,
                sort: str | None = None, limit: int = 50, offset: int = 0,
                scope: str = "all", due: bool = False,
                _user=Depends(current_user)):
    """管理列表：题目文字/知识点/错因搜；孩子（profile 隔离，profile=all 时
    列出全部孩子的题）/学科/年级/知识点/难度/复习状态/错因筛；最新/最早/
    难度/优先级/最近复习排；组合筛选、可清空（前端把参数置空即清空）。
    分页 limit 默认 50、上限 200。scope 参数保留兼容；管理库只含已入库的题，
    未确认的识别卡不在这里（2026-12-05 22:53 Tristan 定：识别后点确认才入库）；
    due=1 只含到期待复习的。"""
    if not 1 <= limit <= 200:
        raise HTTPException(400, "limit 只能是 1–200")
    if offset < 0:
        raise HTTPException(400, "offset 不能为负")
    with conn() as c:
        pid, _ = _resolve_manage_profile(c, profile)
        where, args = _manage_filters(c, pid, subject, grade, knowledge_point,
                                      error_type, difficulty, review_status, q,
                                      scope=scope, due=due)
        if where is None:
            return {"total": 0, "limit": limit, "offset": offset, "questions": []}
        total = c.execute(f"SELECT COUNT(*) FROM questions WHERE {where}", args).fetchone()[0]
        rows = c.execute(f"SELECT * FROM questions WHERE {where}"
                         + _manage_sort(sort) + " LIMIT ? OFFSET ?",
                         (*args, limit, offset)).fetchall()
        return {"total": total, "limit": limit, "offset": offset,
                "questions": _attach_kp_links_batch(c, [_manage_row(r) for r in rows])}


@app.get("/api/admin/manage/questions/{qid}")
def manage_detail(qid: int, profile: int = Query(...), _user=Depends(current_user)):
    """管理详情：完整错题卡 + 知识点（主/辅）+ 最近复习记录（只读，reviews 表）+
    编辑留痕（只读，question_edits 表）。复习记录系统自动记，这里不提供改口。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        out = _manage_row(q)
        _attach_kp_links(c, out)
        kps = c.execute("""SELECT k.*, l.is_primary FROM question_knowledge_points l
                           JOIN knowledge_points k ON k.id=l.knowledge_point_id
                           WHERE l.question_id=? ORDER BY l.is_primary DESC, l.id""", (qid,)).fetchall()
        out["knowledge_point_links"] = []
        for r in kps:
            d = dict(r)
            for k in ("aliases", "grades"):
                try:
                    d[k] = json.loads(d.get(k) or "[]")
                except json.JSONDecodeError:
                    d[k] = []
            out["knowledge_point_links"].append(d)
        out["reviews"] = [dict(r) for r in c.execute(
            """SELECT * FROM reviews WHERE question_id=? ORDER BY created_at DESC LIMIT 10""",
            (qid,)).fetchall()]
        out["edits"] = [dict(r) for r in c.execute(
            """SELECT * FROM question_edits WHERE question_id=?
               ORDER BY created_at DESC, id DESC LIMIT 20""", (qid,)).fetchall()]
        return out


def _summary_cards(c, pid):
    """题干是总结/统计段的坏卡（pid=None 时全部孩子）：只看未删除的行，
    口径与解析/迁移共用 llm.is_summary_text（题干开头第一行）。"""
    rows = c.execute(
        "SELECT id, profile_id, subject, question_text FROM questions"
        " WHERE deleted_at IS NULL" + (" AND profile_id=?" if pid is not None else ""),
        ([pid] if pid is not None else [])).fetchall()
    return [dict(r) for r in rows if llm_mod.is_summary_text(r["question_text"] or "")]


@app.get("/api/admin/manage/summary-cards")
def manage_summary_cards(profile: str = Query(...), _user=Depends(current_user)):
    """已入库的总结段坏卡清单（题干是 AI 末尾总结/统计段的卡）：只列，不删。"""
    with conn() as c:
        pid, _ = _resolve_manage_profile(c, profile)
        cards = _summary_cards(c, pid)
        return {"total": len(cards),
                "cards": [{"id": x["id"], "profile_id": x["profile_id"],
                           "subject": x["subject"],
                           "question_text": (x["question_text"] or "")[:80]}
                          for x in cards]}


class ManageCleanupBody(BaseModel):
    profile: str = "all"


@app.post("/api/admin/manage/cleanup-summary-cards")
def manage_cleanup_summary_cards(body: ManageCleanupBody, _user=Depends(current_user)):
    """清理已入库的总结段坏卡（2026-12-05 Tristan 报：总结段被建成卡进了错题库）：
    按题干口径找，全部彻底删除（和单删同一口径，不进回收站）；只删坏卡，好题不动。"""
    with conn() as c:
        pid, _ = _resolve_manage_profile(c, body.profile)
        cards = _summary_cards(c, pid)
        ids = [x["id"] for x in cards]
        files = _collect_purge_files(c, ids)
        for qid in ids:
            _hard_delete_question(c, qid)
    _unlink_orphan_files(files)
    return {"deleted": len(ids), "ids": ids}


class ManageBatchUpdateBody(BaseModel):
    profile: int
    ids: list[int]
    knowledge_point_ids: list[str] | None = None
    difficulty: str | None = None
    review_status: str | None = None


@app.post("/api/admin/manage/questions/batch-update")
def manage_batch_update(body: ManageBatchUpdateBody, _user=Depends(current_user)):
    """批量改（一次请求改多题，同一事务；不要逐个串行调单题接口）：
    知识点 / 难度 / 复习状态可单改可组合。先全量校验（id 归属、
    知识点科目/年级、难度/状态取值），任一道对不上整批拒绝、不改半截；
    上限 200 道。改动记编辑留痕。"""
    ids = list(dict.fromkeys(body.ids))
    if not ids:
        raise HTTPException(400, "请先勾选要改的题")
    if len(ids) > 200:
        raise HTTPException(400, "一次最多批量改 200 道题")
    if body.knowledge_point_ids is None and body.difficulty is None and body.review_status is None:
        raise HTTPException(400, "请至少改一项：知识点、难度或复习状态")
    if body.difficulty is not None and body.difficulty not in DIFFICULTY_LABELS:
        raise HTTPException(400, "difficulty 只能是 simple/normal/hard（简单/中等/困难）")
    if body.review_status is not None:
        _check_manage_status(body.review_status)
    _by = (_user or {}).get("username", "") if isinstance(_user, dict) else ""
    with conn() as c:
        prof = get_profile(c, body.profile)
        rows = c.execute(
            f"""SELECT * FROM questions WHERE {_MANAGE_WHERE}
                 AND id IN ({','.join('?' * len(ids))})""",
            (body.profile, *ids)).fetchall()
        found = {r["id"] for r in rows}
        missing = [i for i in ids if i not in found]
        if missing:
            raise HTTPException(400, f"以下题不存在或已删除：{missing}，整批未改")
        if body.knowledge_point_ids is not None:
            if not body.knowledge_point_ids or len(body.knowledge_point_ids) > 5:
                raise HTTPException(400, "每题 1 个主知识点、最多 4 个辅助（共 1-5 个）")
            for r in rows:
                for kid in body.knowledge_point_ids:
                    row = c.execute("SELECT * FROM knowledge_points WHERE id=? AND subject=?",
                                    (kid, r["subject"])).fetchone()
                    if not row:
                        raise HTTPException(400, f"标准库里没有这个知识点（或科目不符）：{kid}")
                    try:
                        _grades = json.loads(row["grades"] or "[]")
                    except (json.JSONDecodeError, TypeError):
                        _grades = []
                    if _grades and prof["grade"] not in _grades:
                        raise HTTPException(400, f"这个知识点不适用该孩子年级：{kid}")
        for r in rows:
            qid = r["id"]
            if body.knowledge_point_ids is not None:
                old_kps = r["knowledge_points"] or "[]"
                names = _set_question_kps_validated(c, r, prof, body.knowledge_point_ids)
                _log_edit(c, qid, body.profile, "knowledge_points", old_kps,
                          json.dumps(names, ensure_ascii=False), _by)
            if body.difficulty is not None:
                _log_edit(c, qid, body.profile, "difficulty", r["difficulty"] or "",
                          body.difficulty, _by)
                c.execute("UPDATE questions SET difficulty=?, updated_at=datetime('now','localtime')"
                          " WHERE id=?", (body.difficulty, qid))
            if body.review_status is not None:
                _log_edit(c, qid, body.profile, "review_status", _manage_status(r),
                          body.review_status, _by)
                _apply_manage_status(c, qid, body.review_status)
        return {"updated": len(ids), "ids": ids}


@app.get("/api/admin/manage/stats")
def manage_stats(profile: str = Query(...), _user=Depends(current_user)):
    """管理统计：学科 / 知识点 / 错因 / 复习状态四类。学科与复习状态复用
    /api/stats 的口径；知识点按标准库关联计，错因按主错因分组（空=未填）。
    profile=all 时汇总全部孩子，学科取各孩子学科的并集。"""
    with conn() as c:
        pid, profs = _resolve_manage_profile(c, profile)
        today_s = date.today().isoformat()
        where, wargs = _mw(pid)
        _pfx = "profile_id=? AND " if pid is not None else ""
        _pargs = [pid] if pid is not None else []
        _subjects = []
        for _pr in profs:
            for _s in profile_subjects(_pr):
                if _s not in _subjects:
                    _subjects.append(_s)
        by_subject = []
        for s in _subjects:
            by_subject.append({
                "subject": s,
                "total": c.execute("SELECT COUNT(*) FROM questions WHERE " + _pfx + "deleted_at IS NULL AND collection_status='collected' AND subject=?",
                                   (*_pargs, s)).fetchone()[0],
                "mastered": c.execute(
                    f"SELECT COUNT(*) FROM questions WHERE {where} AND subject=?"
                    " AND (mastery_status='mastered' OR review_status='archived')",
                    (*wargs, s)).fetchone()[0],
                "due": c.execute(
                    f"SELECT COUNT(*) FROM questions WHERE {where} AND subject=?"
                    " AND mastery_status='learning' AND next_review_date<=?",
                    (*wargs, s, today_s)).fetchone()[0]})
        by_review_status = {}
        for st in MANAGE_STATUSES:
            by_review_status[st] = c.execute(
                f"SELECT COUNT(*) FROM questions WHERE {where} AND "
                + _manage_status_sql(st), wargs).fetchone()[0]
        by_error_type = [{"error_type": (r["error_type"] or "未填"),
                          "count": r["n"]}
                         for r in c.execute(
                             f"SELECT error_type, COUNT(*) n FROM questions WHERE {where}"
                             " GROUP BY error_type ORDER BY n DESC", wargs).fetchall()]
        by_kp = []
        _kpfx = "q.profile_id=? AND " if pid is not None else ""
        for r in c.execute(
                """SELECT l.knowledge_point_id kid, k.name name, k.subject subject,
                          COUNT(*) n,
                          COALESCE(SUM(CASE WHEN q.mastery_status='mastered'
                                            OR q.review_status='archived' THEN 1 ELSE 0 END),0) m,
                          COALESCE(SUM(CASE WHEN q.interval_stage=0
                                            AND q.mastery_status<>'mastered' THEN 1 ELSE 0 END),0) p
                   FROM question_knowledge_points l
                   JOIN questions q ON q.id=l.question_id
                   JOIN knowledge_points k ON k.id=l.knowledge_point_id
                   WHERE """ + _kpfx + """q.deleted_at IS NULL
                   GROUP BY l.knowledge_point_id ORDER BY n DESC LIMIT 20""",
                _pargs).fetchall():
            by_kp.append({"knowledge_point_id": r["kid"], "name": r["name"],
                          "subject": r["subject"], "total": r["n"],
                          "mastered": r["m"], "pending_review": r["p"]})
        return {"profile": pid, "all": pid is None, "by_subject": by_subject,
                "by_review_status": by_review_status,
                "by_error_type": by_error_type, "by_knowledge_point": by_kp}


@app.get("/api/admin/manage/knowledge-points")
def manage_kp_tree(profile: int | None = Query(None), _user=Depends(current_user)):
    """知识点管理树（学科→模块 domain→知识点）：知识点库是全局库，不按孩子分
    （2026-12-04 Tristan 定：设置页本身不按孩子切分，库按年级+学科分，
    家长在里面按年级筛选查看）。不传 profile 时每点带全部孩子的错题数/
    已掌握/待复习/最近出错时间，未归类也是全部孩子；传 profile 时只算
    该孩子的（兼容旧调用）。"""
    with conn() as c:
        if profile is not None:
            get_profile(c, profile)
        prof_where = "q.profile_id=? AND " if profile is not None else ""
        prof_args = (profile,) if profile is not None else ()
        agg = {}
        for r in c.execute(
                f"""SELECT l.knowledge_point_id kid, COUNT(*) n,
                          COALESCE(SUM(CASE WHEN q.mastery_status='mastered'
                                            OR q.review_status='archived' THEN 1 ELSE 0 END),0) m,
                          COALESCE(SUM(CASE WHEN q.interval_stage=0
                                            AND q.mastery_status<>'mastered' THEN 1 ELSE 0 END),0) p,
                          MAX(substr(q.created_at,1,10)) last_at
                   FROM question_knowledge_points l
                   JOIN questions q ON q.id=l.question_id
                   WHERE {prof_where}q.deleted_at IS NULL
                   GROUP BY l.knowledge_point_id""", prof_args).fetchall():
            agg[r["kid"]] = {"question_count": r["n"], "mastered": r["m"],
                             "pending_review": r["p"], "last_wrong_at": r["last_at"]}
        tree = {}
        for r in c.execute("SELECT * FROM knowledge_points ORDER BY subject, domain, name").fetchall():
            d = _kp_row_out(r)
            d.update(agg.get(r["id"], {"question_count": 0, "mastered": 0,
                                       "pending_review": 0, "last_wrong_at": None}))
            tree.setdefault(r["subject"], {}).setdefault(r["domain"] or "未分组", []).append(d)
        unclassified_where = _MANAGE_WHERE if profile is not None else _MANAGE_WHERE_ALL
        unclassified = c.execute(
            f"""SELECT COUNT(*) FROM questions WHERE {unclassified_where}
                 AND NOT EXISTS (SELECT 1 FROM question_knowledge_points l
                                 WHERE l.question_id=questions.id)""",
            prof_args).fetchone()[0]
        return {"profile": profile, "tree": tree, "unclassified": unclassified}


@app.get("/api/health")
def health():
    cfg = settings.get_llm_config()
    secret_file = settings.SECRET_FILE
    return {"ok": True, "version": APP_VERSION, "released_at": RELEASE_DATE,
            "llm_provider": cfg["provider"],
            "llm_configured": bool(cfg["api_key"]),
            "db_exists": DB_PATH.exists(),
            "db_size": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
            "uploads_exists": UPLOAD_DIR.exists(),
            "uploads_files": sum(1 for _ in UPLOAD_DIR.rglob("*") if _.is_file()),
            "settings_secret_exists": secret_file.exists()}
