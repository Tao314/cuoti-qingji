"""错因“待判断”误标彻底修（2026-12-06 Tristan 定）：
显示层 errLine 待判断不拼括号（前端见 tests/frontend_errline_check.js）；
根因层启动迁移把旧 7 类重命名到新 10 类、补齐缺行、已入库题同步改名。

共享测试库 /tmp/wq_test.db：fixture 快照 + 恢复 error_types 表，并清掉
profile=1 的题，不污染后跑的测试（同 tests/test_error_types.py 的做法）。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

NEW_10 = ("概念不清", "公式规则不熟", "知识点遗漏", "方法不会", "知识迁移困难",
          "审题理解错误", "思路判断错误", "计算操作错误", "书写表达错误", "注意检查不足")
OLD_7 = ("概念不清", "知识遗忘", "方法错误", "审题错误",
         "计算错误", "表达错误", "粗心失误")


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "question_relations", "ai_tasks",
                        "review_hints", "reviews", "ai_qa", "admin_reviews", "attachments"):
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


def _mk_old_table(c, mixed=False):
    """造一座 12-04 之前的旧库：error_types 表里是旧 7 类 + 待判断。mixed=True
    时新名“公式规则不熟”已在表里（带家长改过的解释），走另一条分支。"""
    c.execute("DELETE FROM error_types")
    for i, name in enumerate([*OLD_7, "待判断"]):
        c.execute("INSERT INTO error_types (name, is_pending, sort_order, description, example)"
                  " VALUES (?,?,?,?,?)",
                  (name, 1 if name == "待判断" else 0, i + 1, "", ""))
    if mixed:
        c.execute("INSERT INTO error_types (name, is_pending, sort_order, description, example)"
                  " VALUES (?,?,?,?,?)",
                  ("公式规则不熟", 0, 2, "家长改过的解释", "家长改过的案例"))


def _mk_q(c, error_type, secondary="", ai="", reason=""):
    cur = c.execute(
        "INSERT INTO questions (profile_id, subject, question_text, student_answer,"
        " correct_answer, error_reason, error_type, error_type_secondary, ai_error_type)"
        " VALUES (1, '数学', '2(x+3)=14，x=?', '2x+3=14', 'x=4', ?, ?, ?, ?)",
        (reason, error_type, secondary, ai))
    return cur.lastrowid


def _type_names(c):
    return [r[0] for r in c.execute(
        "SELECT name FROM error_types ORDER BY sort_order, id").fetchall()]


def _q_err(c, qid):
    r = c.execute("SELECT error_type, error_type_secondary, ai_error_type, error_reason"
                  " FROM questions WHERE id=?", (qid,)).fetchone()
    return tuple(r)


# ---------- 映射关系：先查代码再定，不凭空猜 ----------
def test_legacy_map_matches_keyword_classifier():
    """_LEGACY_ERROR_TYPE_MAP 里的每一对，都等于 _classify_error_type(旧名)
    按默认 10 类算出的结果（关键词顺序一变这里就报警，不是静默错映射）。"""
    for old, new in appmod._LEGACY_ERROR_TYPE_MAP.items():
        assert old in appmod._LEGACY_ERROR_TYPES, old
        assert appmod._classify_error_type(old, None) == new, (old, new)
    assert set(appmod._LEGACY_ERROR_TYPE_MAP) == set(appmod._LEGACY_ERROR_TYPES) - {"概念不清"}
    # 概念不清本身就是新类，不用映射
    assert "概念不清" not in appmod._LEGACY_ERROR_TYPE_MAP


# ---------- 根因复现 + 迁移 ----------
def test_migrate_old_table_renames_completes_and_is_idempotent():
    _clean(1)
    with appmod.conn() as c:
        _mk_old_table(c)
        assert _type_names(c) == [*OLD_7, "待判断"]
        # 根因复现：旧表在时，allowed 只有旧 7 名，_classify 把新 10 类全跳过，
        # AI 只给了错因文字的卡全落到待判断。
        assert appmod._classify_error_type("12×8 算错了", c) == "待判断"
        assert appmod._classify_error_type("介词使用错误。此处表达的是……", c) == "待判断"
        assert appmod._resolve_ai_error_type(c, "", "12×8 算错了") == "待判断"
        q1 = _mk_q(c, "知识遗忘", "方法错误", "计算错误", "公式忘了")
        q2 = _mk_q(c, "计算错误", "计算错误", "", "算错了")
        q3 = _mk_q(c, "待判断", "", "", "介词使用错误。此处表达的是……")
        q4 = _mk_q(c, "概念不清", "", "", "概念没弄懂")
        q5 = _mk_q(c, "粗心失误", "", "粗心失误", "抄错了数")
        appmod._migrate_error_types_legacy(c)
        snap_types = [dict(r) for r in c.execute("SELECT * FROM error_types ORDER BY id").fetchall()]
        snap_qs = {qid: _q_err(c, qid) for qid in (q1, q2, q3, q4, q5)}
        # 表：新 10 类 + 待判断，顺序、解释、案例齐全
        assert _type_names(c) == [*NEW_10, "待判断"]
        for r in c.execute("SELECT * FROM error_types").fetchall():
            if r["name"] != "待判断":
                assert (r["description"] or "").strip(), r["name"]
                assert (r["example"] or "").strip(), r["name"]
        assert [r[0] for r in c.execute(
            "SELECT sort_order FROM error_types ORDER BY sort_order").fetchall()] == list(range(1, 12))
        # 题：旧名同步改名；次错因撞上主错因的清掉；待判断的行不动、原文不丢
        assert _q_err(c, q1) == ("公式规则不熟", "方法不会", "计算操作错误", "公式忘了")
        assert _q_err(c, q2) == ("计算操作错误", "", "", "算错了")
        assert _q_err(c, q3) == ("待判断", "", "", "介词使用错误。此处表达的是……")
        assert _q_err(c, q4) == ("概念不清", "", "", "概念没弄懂")
        assert _q_err(c, q5) == ("注意检查不足", "", "注意检查不足", "抄错了数")
        # 关键词映射重新生效：同一句话，迁移前待判断、迁移后分对类
        assert appmod._classify_error_type("12×8 算错了", c) == "计算操作错误"
        assert appmod._resolve_ai_error_type(c, "知识遗忘", "") == "公式规则不熟"
        # 幂等：再跑一次，表和题一个字都不变
        appmod._migrate_error_types_legacy(c)
        assert [dict(r) for r in c.execute("SELECT * FROM error_types ORDER BY id").fetchall()] == snap_types
        assert {qid: _q_err(c, qid) for qid in (q1, q2, q3, q4, q5)} == snap_qs
    # 启动入口也幂等：init_db 再跑一次同样不变（另开连接，避免嵌套写事务）
    appmod.init_db()
    with appmod.conn() as c:
        assert _type_names(c) == [*NEW_10, "待判断"]


def test_migrate_mixed_table_keeps_existing_new_row():
    """新名已在表里：题先迁过去、旧行再删，新行的解释/案例不动（家长改过的）。"""
    _clean(1)
    with appmod.conn() as c:
        _mk_old_table(c, mixed=True)
        q1 = _mk_q(c, "知识遗忘", "", "", "公式忘了")
        appmod._migrate_error_types_legacy(c)
        rows = c.execute("SELECT * FROM error_types WHERE name=?", ("公式规则不熟",)).fetchall()
        assert len(rows) == 1
        assert rows[0]["description"] == "家长改过的解释"
        assert rows[0]["example"] == "家长改过的案例"
        assert c.execute("SELECT COUNT(*) FROM error_types WHERE name=?", ("知识遗忘",)).fetchone()[0] == 0
        assert _q_err(c, q1)[0] == "公式规则不熟"
        assert _type_names(c) == [*NEW_10, "待判断"]


def test_migrate_new_table_is_noop():
    """已是新表的库：迁移全程 no-op（表和题都不动）；家长删过的分类不复活。"""
    _clean(1)
    with appmod.conn() as c:
        before_types = [dict(r) for r in c.execute("SELECT * FROM error_types ORDER BY id").fetchall()]
        q1 = _mk_q(c, "计算操作错误", "", "", "算错了")
        appmod._migrate_error_types_legacy(c)
        assert [dict(r) for r in c.execute("SELECT * FROM error_types ORDER BY id").fetchall()] == before_types
        assert _q_err(c, q1) == ("计算操作错误", "", "", "算错了")
        # 家长在设置页删掉一个分类后重启，迁移不把它复活
        c.execute("DELETE FROM error_types WHERE name=?", ("知识迁移困难",))
        appmod._migrate_error_types_legacy(c)
        assert c.execute("SELECT COUNT(*) FROM error_types WHERE name=?",
                         ("知识迁移困难",)).fetchone()[0] == 0
        assert "知识迁移困难" not in _type_names(c)


# ---------- 前端：errLine 待判断不拼括号 ----------
def test_frontend_errline_pending():
    r = subprocess.run(["node", "tests/frontend_errline_check.js", "static/index.html"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ERRLINE_CHECK_PASS" in r.stdout
