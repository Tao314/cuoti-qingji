"""数学特殊符号与分数全链路测试（2026-12-05 20:11/20:12 Tristan 定）：
△ ～ ∠ ° √ π ± × ÷ ² ³、分数 (√5−1)/2、LaTeX $\\frac{\\sqrt{5}-1}{2}$、
上下标 x² x₁、½——解析、建卡、展示、入库、重做对照、编辑都不能丢字、
乱码、截断、解析失败；卡片展示按 AI 原样呈现（KaTeX 认 $...$、\\(...\\)、\\[...\\] 三种定界符）。
_llm 层全部 mock，不联网、不用真 Key。
"""
import io
import json
import os
import sys
import time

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
client.__enter__()
ensure_login(client)

MATH_HASH = """#卡号 1
#题目
11. 已知△ABC～△DEF，∠A=90°，求∠D 的度数
#配图
无
#孩子的手写答案
90°
#这道题的正确答案
90°
#批复
正确
#题目解析
相似三角形对应角相等，∠D=∠A=90°。
#题目知识点
相似三角形、角度
#卡号 2
#题目
12. 黄金分割数是多少？用分数表示
#配图
无
#孩子的手写答案
(√5−1)/2
#这道题的正确答案
$\\frac{\\sqrt{5}-1}{2}$
#批复
正确
#题目解析
黄金数 (√5−1)/2≈0.618，也可写作 $\\frac{\\sqrt{5}-1}{2}$。
#题目知识点
黄金分割、根号
#卡号 3
#题目
13. 计算：√2×√3÷√6+π−3.14±0.01，x²+2x+1=0 的解 x₁，x₂ 是多少？½+¼=？
#配图
无
#孩子的手写答案
1+0+（-1），¾
#这道题的正确答案
1，x₁=x₂=−1，¾
#批复
做错了
#题目解析
√2×√3÷√6=1；x²+2x+1=(x+1)²=0 得 x₁=x₂=−1；½+¼=¾。
#题目知识点
根式运算、一元二次方程、分数加法
"""


def _img_bytes():
    b = io.BytesIO()
    Image.frombytes("RGB", (100, 100), os.urandom(100 * 100 * 3)).save(b, "JPEG")
    return b.getvalue()


def test_hash_parse_keeps_math_symbols_verbatim():
    """# 解析原样保留符号：△ ～ ∠ ° √ π ± × ÷ ² ³、分数、LaTeX 一个不少。"""
    items = llm_mod._parse_hash_paper(MATH_HASH)
    assert len(items) == 3
    q1, q2, q3 = items
    assert q1["question_text"] == "11. 已知△ABC～△DEF，∠A=90°，求∠D 的度数"
    assert q1["explanation"] == "相似三角形对应角相等，∠D=∠A=90°。"
    assert q2["correct_answer"] == "$\\frac{\\sqrt{5}-1}{2}$"
    assert q2["student_answer"] == "(√5−1)/2"
    assert "(√5−1)/2≈0.618" in q2["explanation"]
    assert "√2×√3÷√6+π−3.14±0.01" in q3["question_text"]
    assert "x²+2x+1=0" in q3["question_text"] and "x₁，x₂" in q3["question_text"]
    assert q3["correct_answer"] == "1，x₁=x₂=−1，¾"
    assert q3["topic_knowledge_points"] == ["根式运算", "一元二次方程", "分数加法"]


def test_normalize_keeps_math_symbols_verbatim():
    """规范化不丢符号：题干/答案/正确答案/解析/知识点原样过。"""
    items = [llm_mod._normalize_recognize_item(x)
             for x in llm_mod._parse_hash_paper(MATH_HASH)]
    assert len(items) == 3
    assert items[1]["correct_answer"] == "$\\frac{\\sqrt{5}-1}{2}$"
    assert items[2]["explanation"].startswith("√2×√3÷√6=1")
    assert items[0]["student_answer"] == "90°"


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "reviews",
                        "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM paper_jobs WHERE profile_id=?", (profile,))


def _paper_ok(*a, **k):
    async def _f(*a, **k):
        parsed = llm_mod._parse_hash_paper(MATH_HASH)
        items = [llm_mod._normalize_recognize_item(x) for x in parsed]
        return {"questions": items, "recognition_warnings": [], "ai_raw_json": MATH_HASH,
                "vision_model_used": "x"}
    return _f


def test_symbols_survive_db_round_trip(monkeypatch):
    """入库 + API 展示：符号/分数经整页同步入口进库，DB 和接口返回一字不差。"""
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    _clean(1)
    r = client.post("/api/questions/paper-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognized_count"] == 3, body
    qs = body["questions"]
    assert qs[0]["question_text"] == "11. 已知△ABC～△DEF，∠A=90°，求∠D 的度数"
    assert qs[1]["correct_answer"] == "$\\frac{\\sqrt{5}-1}{2}$"
    assert qs[1]["student_answer"] == "(√5−1)/2"
    assert qs[2]["question_text"].startswith("13. 计算：√2×√3÷√6+π−3.14±0.01")
    assert "x₁=x₂=−1" in qs[2]["correct_answer"]
    with appmod.conn() as c:
        rows = c.execute("SELECT question_text, student_answer, correct_answer, explanation "
                         "FROM questions WHERE profile_id=1 ORDER BY id").fetchall()
    assert len(rows) == 3
    assert rows[1]["correct_answer"] == "$\\frac{\\sqrt{5}-1}{2}$"
    assert rows[2]["question_text"].startswith("13. 计算：√2×√3÷√6+π−3.14±0.01")
    assert "√2×√3÷√6=1" in rows[2]["explanation"]


def test_fraction_answer_survives_review_round_trip(monkeypatch):
    """重做对照：孩子提交的分数答案原样存进 reviews，不丢分子分母。"""
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    _clean(1)
    r = client.post("/api/questions/paper-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    qid = r.json()["questions"][1]["id"]
    with appmod.conn() as c:
        c.execute("UPDATE questions SET recognition_status='confirmed', "
                  "collection_status='collected', review_status='pending' WHERE id=?", (qid,))
    r = client.post("/api/review/start", json={"profile": 1})
    assert r.status_code == 200, r.text
    sess = r.json()
    session_id = sess.get("session_id") or sess.get("id")
    assert session_id, sess
    frac = "$\\frac{\\sqrt{5}-1}{2}$"
    r = client.post("/api/review/answer", json={
        "question_id": qid, "profile": 1, "session_id": session_id,
        "result": "correct", "answer_text": frac,
        "idempotency_key": f"frac-{qid}-{time.time_ns()}"})
    assert r.status_code == 200, r.text
    with appmod.conn() as c:
        row = c.execute("SELECT answer_text FROM reviews WHERE question_id=? "
                        "ORDER BY id DESC LIMIT 1", (qid,)).fetchone()
    assert row and row[0] == frac


def test_frontend_renders_math_without_losing_text():
    """前端展示：KaTeX 认 $...$、\\(...\\)、\\[...\\] 三种定界符、失败留原文；
    esc 转义引号不丢字。（静态检查：tex() 有 try/catch、mathHtml 先 esc 再转
    Markdown 表格、三种分隔符成对出现。）"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert "renderMathInElement(el,{delimiters:" in html
    assert "try{ renderMathInElement" in html
    assert "function mathHtml(t){ return mdTableHtml(esc(t)); }" in html
    # 2026-12-05 21:28 Tristan 报第 14 题：AI 用 \\(...\\) 定界符，KaTeX 只认
    # $...$ 就原样显示；tex() 必须三种定界符都认（行内/块级各两种写法）
    assert r"{left:'$$',right:'$$',display:true}" in html
    assert r"{left:'\\[',right:'\\]',display:true}" in html
    assert r"{left:'$',right:'$',display:false}" in html
    assert r"{left:'\\(',right:'\\)',display:false}" in html


# 2026-12-05 21:28 Tristan 报第 14 题原文（AI 用 \\(...\\) 定界符）：
# 题目“若\\(AB=2\\)，\\(AD=4\\)”、配图“\\(AE\\perp BD\\)”都原样显示了 \\(...\\)。
PAREN_MATH = """#卡号 1
#题目
14. 若\\(AB=2\\)，\\(AD=4\\)，求 BD 的长
#配图
\\(AE\\perp BD\\)
#孩子的手写答案
\\(BD=2\\sqrt{5}\\)
#这道题的正确答案
\\(BD=2\\sqrt{5}\\)
#批复
正确
#题目解析
由勾股定理，\\(BD=\\sqrt{AB^2+AD^2}=2\\sqrt{5}\\)。
#题目知识点
勾股定理
"""


def test_paren_delimiters_survive_parse_verbatim():
    """\\(...\\) 定界符解析原样保留：题干/配图/答案/解析一字不改进库，
    渲染只靠前端 tex() 的定界符认，后端不转、不丢。"""
    items = llm_mod._parse_hash_paper(PAREN_MATH)
    assert len(items) == 1
    q = items[0]
    assert q["question_text"] == "14. 若\\(AB=2\\)，\\(AD=4\\)，求 BD 的长"
    assert q["figure_text"] == "\\(AE\\perp BD\\)"
    assert q["student_answer"] == "\\(BD=2\\sqrt{5}\\)"
    assert q["correct_answer"] == "\\(BD=2\\sqrt{5}\\)"
    assert "\\(BD=\\sqrt{AB^2+AD^2}=2\\sqrt{5}\\)" in q["explanation"]


def test_frontend_latex_preview_in_draft_card():
    """2026-12-05 20:46 Tristan 报：草稿卡题目栏只见原始 $\\triangle...$。
    根因：草稿卡题目/答案是 textarea，KaTeX 进不去；修法是框下加渲染预览
    （显示态渲染、编辑框仍是原始文本），且每次换卡/重渲染后都要调 tex()。
    （静态检查 + tests/frontend_smoke.js 第 11 步跑真 draftCard 字符串。）"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    # tex() 单条坏公式/截断的 $ 不拖垮整块渲染
    assert "throwOnError:false" in html
    # 草稿卡：题目/孩子答案/正确答案/选项/步骤五个 textarea 下都有渲染预览
    for prev in ("mp-q-", "mp-s-", "mp-a-", "mp-opt-", "mp-steps-"):
        assert f"mathPreview('{prev}'+id" in html, prev
        assert f"oninput=\"syncMathPreview(this,'{prev}" in html, prev
    assert "function mathPreview(id,t)" in html
    assert "function syncMathPreview(ta,prevId)" in html
    # 编辑框本身仍是原始文本（textarea 里 esc 原文，不渲染）
    assert "<textarea id=\"d-q-${id}\" rows=\"2\"" in html
    # 每次就地换草稿卡都走 replaceWithDraftCard，且它调 tex()；没有旁路。
    # 注意（2026-12-06 17:10 真根因）：replaceWith 会把节点从 tmp 里移走，
    # 移完 tmp.firstElementChild 就是 null，旧写法 tex(tmp.firstElementChild)
    # 等于 tex(null) 静默跳过——加图/重识别后整卡公式全变原文，加图前好好的
    # （初次渲染走 loadSubject 的 tex(box)）。所以这里断言修好的写法：
    # 先取节点再换、再 tex(节点)，旧写法必须不存在。
    assert html.count("tmp.innerHTML=draftCard(q,0)") == 1
    assert "const el=tmp.firstElementChild; card.replaceWith(el); tex(el);" in html
    assert "tex(tmp.firstElementChild);" not in html  # 旧写法（带分号的语句）必须不存在；注释里提到的不带分号，不算
    # 本批列表渲染后调 tex()（不只靠 loadSubject 兜底）
    assert "tex(box); updateConfirmBtn(); return;" in html
    # 设置页测试卡也走 mathHtml + tex()（之前是纯 esc、无 tex）
    assert "题干：${mathHtml(q.question_text" in html
    assert html.count("tex(box);") >= 3  # 测试识别/拆卡/复习历史等
    # 重做对照/管理页/详情本来就调 tex()，举一反三确认没漏
    assert "tex(r); reviewUpdateNav(); }" in html  # renderReviewQuestion
    assert "tex($('sec-manage'))" in html
    assert "tex(page); window.scrollTo(0,0)" in html  # mgShowDetail 详情单独页


# 2026-12-06 16:28 Tristan 报：Q14 识别结果卡（矩形 ABCD）正确答案框
# \(\frac{1}{5}\)（或 0.2）、题目解析整段 \(\triangle ABD\)、\(\sqrt{2^2+4^2}\)、
# \(\frac{2}{\sqrt{5}}\) 全是 LaTeX 原文没渲染；题目知识点/错因/配图文字正常。
# 2026-12-06 17:10 他补关键线索：乱码是在添加图片以后产生的，添加之前是好的。
# 真根因（jsdom + 真 KaTeX 0.16.11 复现确认）：不是 CDN——初次渲染走
# loadSubject 的 tex(box)，一直是好的；加图后 replaceWithDraftCard 就地换卡，
# 旧写法 card.replaceWith(tmp.firstElementChild) 把节点从 tmp 移走后又调
# tex(tmp.firstElementChild)，此时 tmp 已空、取到 null，tex(null) 静默返回，
# 整卡 7 处公式一个没渲染。修法：先取节点再换、再 tex(节点)
# （tests/replace_with_katex_check.js 真渲染回归：修好 7 个 .katex，旧写法 0 个）。
# KaTeX 本地化仍保留：CDN 一次加载失败就全站遭殃的单点故障是真的，
# 只是它不是这次 Q14 的根因，本地化是纵深防御，不改解析/存储、不改 AI 文本。
def test_replace_with_draft_card_renders_katex_after_figure_add():
    """2026-12-06 17:10 真根因回归：加图后就地换卡，公式必须渲染。
    跑 tests/replace_with_katex_check.js（jsdom + 真 KaTeX 0.16.11）：
    修好的写法加图后 7 个 .katex、0 处原文残留，旧写法 0 个。
    jsdom 没装时跳过（不阻塞全量），静态断言在上面已管住写法。"""
    import shutil
    import subprocess
    if shutil.which("node") is None:
        pytest.skip("node not available")
    base = os.path.dirname(os.path.dirname(__file__))
    node_paths = [p for p in (
        os.environ.get("NODE_PATH", ""),
        "/tmp/katex-repro/node_modules",
    ) if p and os.path.isdir(p)]
    env = dict(os.environ)
    if node_paths:
        env["NODE_PATH"] = os.pathsep.join(node_paths)
    probe = subprocess.run(["node", "-e", "require.resolve('jsdom')"],
                           capture_output=True, text=True, env=env, timeout=30)
    if probe.returncode != 0:
        pytest.skip("jsdom not installed (npm install jsdom to run this check)")
    r = subprocess.run(["node", os.path.join(base, "tests/replace_with_katex_check.js"),
                        os.path.join(base, "static/index.html")],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_katex_is_vendored_locally_not_cdn():
    """KaTeX 不再走 CDN：index.html 只引本地 /static/katex/，jsdelivr 零引用；
     vendored 文件齐全（js/css/字体），css 引的 60 个字体文件一个不少；
    与 CDN 同版本 0.16.11。"""
    base = os.path.dirname(os.path.dirname(__file__))
    html = open(os.path.join(base, "static/index.html"), encoding="utf-8").read()
    assert "cdn.jsdelivr.net" not in html
    assert "jsdelivr" not in html
    assert 'href="/static/katex/katex.min.css"' in html
    assert 'src="/static/katex/katex.min.js"' in html
    assert 'src="/static/katex/contrib/auto-render.min.js"' in html
    for rel in ("static/katex/katex.min.js", "static/katex/katex.min.css",
                "static/katex/contrib/auto-render.min.js"):
        p = os.path.join(base, rel)
        assert os.path.isfile(p) and os.path.getsize(p) > 1000, rel
    css = open(os.path.join(base, "static/katex/katex.min.css"), encoding="utf-8").read()
    import re
    refs = sorted(set(re.findall(r"url\((fonts/[^)]+)\)", css)))
    assert len(refs) == 60, refs
    for r in refs:
        assert os.path.isfile(os.path.join(base, "static/katex", r)), r
    assert "0.16.11" in open(os.path.join(
        base, "static/katex/katex.min.js"), encoding="utf-8").read(), \
        "vendored katex.min.js must be 0.16.11, same as the CDN version it replaces"
    ar = open(os.path.join(base, "static/katex/contrib/auto-render.min.js"),
               encoding="utf-8").read()
    assert "renderMathInElement" in ar


def test_static_mount_serves_vendored_katex():
    """/static 挂载真的把本地 KaTeX 吐出来：js/css/字体都 200，
    auto-render 里有 renderMathInElement，css 里有 .katex。"""
    for url, needle in (
            ("/static/katex/katex.min.js", "katex"),
            ("/static/katex/contrib/auto-render.min.js", "renderMathInElement"),
            ("/static/katex/katex.min.css", ".katex"),
            ("/static/katex/fonts/KaTeX_Main-Regular.woff2", None)):
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code)
        if needle:
            assert needle in r.text, url
    assert client.get("/static/katex/nope.js").status_code == 404


def test_tex_retries_when_katex_not_loaded_yet():
    """tex() 库没进来时不再静默丢弃：晚点补试（最多 2 次），
    仍没进来才留原文；重试有上限，不会无限循环。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert "function tex(el,attempt)" in html
    assert "setTimeout(()=>{ try{ if(el.isConnected!==false) tex(el,(attempt||0)+1); " in html
    assert "if((attempt||0)<2)" in html
