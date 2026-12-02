"""LLM 适配层：GLM / DeepSeek 可切换，OpenAI 兼容格式。
Key、模型名、base_url 全放环境变量，代码里不写死、不留真 Key。
GLM 默认；DeepSeek 备用。视觉：GLM 用 glm-5.3-flash（Tristan 有 1500 万
赠送资源包，付费档，不像免费 glm-4.6v-flash 高峰 429）；
DeepSeek 视觉只有实验版 deepseek-v4-flash-vision-exp（deepseek-chat 不认图）。
"""
import asyncio
import base64
import json
import logging
import os
import re
import time

import httpx

logger = logging.getLogger(__name__)

PROVIDER = os.environ.get("LLM_PROVIDER", "glm").strip().lower() or "glm"

# GLM
GLM_BASE = os.environ.get("GLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
GLM_KEY = os.environ.get("GLM_API_KEY", "")
GLM_VISION_MODEL = os.environ.get("GLM_VISION_MODEL", "glm-5.3-flash")
GLM_TEXT_MODEL = os.environ.get("GLM_TEXT_MODEL", "glm-4.7-flash")
# DeepSeek
DS_BASE = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
DS_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DS_VISION_MODEL = os.environ.get("DEEPSEEK_VISION_MODEL", "deepseek-v4-flash-vision-exp")
DS_TEXT_MODEL = os.environ.get("DEEPSEEK_TEXT_MODEL", "deepseek-chat")

TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "40"))
VISION_TIMEOUT = float(os.environ.get("LLM_VISION_TIMEOUT", "60"))  # 视觉看图更慢，单独放宽
# 上传/重识视觉总预算（秒）：视觉调用整轮（所有模型+重试）加起来不超过 45 秒，
# 留给 nginx 反代 60 秒超时 15 秒余量，免得前端等不到响应就报 HTTP 504。
# 上传时兜底只试主模型 + 第一个备用（2 个），429 同一模型只重试 1 次、只等 5 秒
# （retry-after 再大也只等 5 秒），不要 5/10/20 秒三连、不要四个模型全试一遍。
UPLOAD_VISION_TIMEOUT = 45.0
UPLOAD_VISION_MAX_MODELS = 2
UPLOAD_RATE_LIMIT_MAX_RETRIES = 1
UPLOAD_RATE_LIMIT_BACKOFF = [5.0]
UPLOAD_RATE_LIMIT_MAX_DELAY = 5.0
# 测试连接整轮封顶（秒）：文本 + 视觉兜底加起来不超过这个数，免得用户
# 点了按钮干等一分钟还以为没反应。文本占一半预算，视觉拿剩下的。
TEST_PING_TOTAL_TIMEOUT = 30.0
# 一张图最多认出多少道错题：试卷一页常有 10-20 道题，超过只取前 10 道，
# 并在 recognition_warnings 里说明，避免一次返回几十道把页面和复习计划撑爆。
MAX_QUESTIONS_PER_IMAGE = 10
MAX_RETRIES = 1  # 超时/网络/服务端 5xx 只重试 1 次
RATE_LIMIT_MAX_RETRIES = 3  # 429 单独多给机会：最多重试 3 次（共 4 发）
# 429 无 retry-after 时的退避（秒）：5 -> 10 -> 20；有 retry-after 就按它等（上限 120 秒）。
RATE_LIMIT_BACKOFF = [5.0, 10.0, 20.0]

# 视觉兜底链：主模型 glm-5.3-flash（Tristan 有 1500 万赠送资源包，
# 付费档，不走免费共享配额）；它 429 时再换免费系 glm-4.6v-flash →
# glm-4v-flash → glm-4.1v-thinking-flash。免费 glm-4.6v-flash 高峰时段
# 共享配额饱和会 429，连 1x1 探针都 429 说明不是图片/并发问题，
# 是该模型本身没配额了；换同一 Key、同一 base_url 的其他视觉模型再试。
GLM_VISION_FALLBACK_MODELS = ["glm-5.3-flash", "glm-4.6v-flash", "glm-4v-flash", "glm-4.1v-thinking-flash"]

# 测试连接用的探针图：64x64 纯色 PNG（base64 内嵌）。不要用 1x1：
# GLM 视觉模型不认 1x1 的图，会报 400（code 1210 图片输入格式/解析错误）。
PROBE_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAYElEQVR4nO3PQQ0AIBDAMMC/50MEj4ZkVbDtmVk/OzrgVQNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgPaBXKqA31N0fbGAAAAAElFTkSuQmCC"

VISION_FIELDS = [
    "subject", "question_text", "question_type", "student_answer",
    "correct_answer", "observed_error", "error_reason",
    "knowledge_points", "solution_steps", "recognition_warnings",
    "confidence", "needs_review",
]

VISION_SYSTEM_PROMPT = """你是一名严谨的中小学作业识别与错题整理助手。任务：从作业照片中识别图上所有已经做错的题目，逐道整理成结构化数据。
基本原则：只识别照片中真实存在的内容，不得自行补充题目条件；保留学生的原始题目、手写答案和解题步骤，不得把学生的错误答案改写成正确答案；无法辨认的内容标记为不确定，不得猜测；区分照片中明确可见的错误和你推测的错误原因；正确解答必须经过独立推理，不得直接沿用学生的错误步骤；不得为填满字段而编造内容。
识别要求：每道题的题目都要完整识别题干，保留数字、单位、符号、括号和选项，不要只写题号；数学公式用 LaTeX 表示（如 x^2+3x+2、\\frac{1}{2}、\\sqrt{5}、\\geq）；几何题识别已知条件、图形标注和问题；不确定的字符用 [?] 占位。学生答案保留原始手写，尽量按原解题顺序，不得擅自修正，看不清的步骤明确标记。错因先指出具体错在哪一步，再判断可能涉及的知识点；无法判断学生真实思维过程时 error_reason 为空字符串；不要把计算错误直接归类为知识点不会。正确解答用该年级常规课堂方法，按步骤拆分，每步逻辑正确。
只收做错的题：全对的题、没做的题不要进结果；图上没有做错的题时 questions 为空数组。
识别质量：图片模糊、倾斜、遮挡、反光、缺少题目条件时在 recognition_warnings 中说明；关键数字或运算符无法辨认、题目条件不完整、手写步骤无法可靠识别、正确答案无法确定、题目与答案可能对应不上时，该题的 needs_review 为 true。
照片可能横拍、旋转、文字方向不正：先按文字实际方向辨认，不要因为方向就报失败；一页多道题时逐道识别，不要只认最明显的一道、不要合并多题。
输出格式：只输出合法 JSON，不输出 Markdown 代码块和额外解释。格式：{"questions": [...], "recognition_warnings": [...]}。questions 里的每道题字段：subject（科目）、question_text（完整题目文本，不要只写题号）、question_type（题型）、student_answer（学生原始答案）、correct_answer（正确答案）、observed_error（可观察到的具体错误）、error_reason（推测的错误原因，不能确定时为空字符串）、knowledge_points（知识点数组）、solution_steps（正确解题步骤数组）、confidence（high/medium/low）、needs_review（布尔值）。认不准的字段写空字符串或标 [?]，不要猜。"""

QA_SYSTEM_PROMPT = """你是中小学作业辅导助手，只回答当前这道错题的问题。必须以本题的正确步骤为依据，不得擅自更换题目、条件或答案；用该年级能听懂的语言，分步骤讲，每步只讲一件事；不确定的地方明说，不要编造。回答简短，控制在 200 字以内。"""

VARIANT_SYSTEM_PROMPT = """你是一名严谨的中小学变式题出题助手。任务：把一道已经做错的题改编成一道新的变式题。
要求：只改数字或条件，题型和知识点不变，难度与原题相当，适合该年级常规课堂方法；
变式题必须有唯一确定的正确答案，解题步骤每步逻辑正确，步骤最后一步要能推出正确答案；
不得照抄原题（题目文本必须与原题不同），不得编造超纲方法，不得留 [?] 占位。
输出格式：只输出合法 JSON，不输出 Markdown 代码块和额外解释。字段：question_text（变式题目文本，数学公式用 LaTeX）、correct_answer（正确答案）、solution_steps（正确解题步骤数组）、difficulty（simple/normal/hard 三档之一）。"""

VARIANT_VERIFY_PROMPT = """你是一名严谨的中小学阅卷助手。任务：检查一道变式题的答案与步骤是否自洽。
只输出合法 JSON：{"consistent": true/false, "reason": "一句话原因"}。
consistent 为 true 当且仅当：按给出的解题步骤能推导出正确答案，且步骤本身每步都正确；
题目有歧义、答案不唯一、步骤推不出答案、步骤有错时 consistent 为 false。"""

# 科目专属识别要求：JSON 字段不变，只按科目调提示词细节和知识点归属
SUBJECT_VISION_NOTES = {
    "数学": "数学专属：公式用 LaTeX 表示（如 x^2+3x+2、\\frac{1}{2}、\\sqrt{5}、\\geq）；几何题识别已知条件、图形标注和问题；知识点归到代数/几何/函数等具体点，不要只写“数学”。",
    "语文": "语文专属：注意古诗文默写、阅读理解、作文中的错别字、标点和病句；字形相近的字不要猜，认不准就标 [?]；知识点归到字词/古诗文/阅读/写作等具体点。",
    "英语": "英语专属：注意单词拼写、语法、时态、介词搭配；大小写和标点按原文保留；知识点归到词汇/语法/时态/阅读等具体点。",
    "科学": "科学专属：注意实验步骤、实验现象、概念定义和单位（米/秒、克、摄氏度等），单位错了要单独指出；知识点归到实验/概念/单位换算等具体点。",
    "物理": "物理专属：公式用 LaTeX 表示，注意受力分析、电路图、单位换算（米/秒、牛、焦耳等），单位错了要单独指出；知识点归到力学/电学/光学等具体点。",
    "化学": "化学专属：注意化学方程式、元素符号、化合价、实验现象，方程式配平要核对；知识点归到方程式/元素/实验等具体点。",
    "生物": "生物专属：注意概念定义、结构图、实验对照，术语不要猜，认不准就标 [?]；知识点归到细胞/遗传/生态等具体点。",
    "历史": "历史专属：注意年代、人物、事件、因果，年代数字不要猜；知识点归到朝代/事件/人物等具体点。",
    "地理": "地理专属：注意地名、经纬度、地图、气候类型，地名不要猜；知识点归到地形/气候/区域等具体点。",
}

# 学科池已含全部 9 科，上面就是完整清单；以后加新科只往这里加一条
FUTURE_SUBJECT_NOTES = {}


def subject_vision_note(subject):
    return SUBJECT_VISION_NOTES.get(subject or "", "")


def variant_system_prompt(subject=""):
    base = VARIANT_SYSTEM_PROMPT
    notes = {"数学": "数学变式：公式用 LaTeX，改数字或条件，题型和知识点不变。",
             "语文": "语文变式：改写句子、词语或情境，考查的知识点（字词/古诗文/阅读/写作）不变，不出超纲的生僻字词。",
             "英语": "英语变式：换单词、时态或句式，考查的知识点（词汇/语法/时态）不变，句子必须语法正确。",
             "科学": "科学变式：换实验数据或条件，考查的概念和单位不变，实验结论必须唯一确定。",
             "物理": "物理变式：换数值或条件，考查的公式和概念不变，单位换算要正确。",
             "化学": "化学变式：换反应物或数值，考查的方程式和概念不变，方程式配平要正确。",
             "生物": "生物变式：换情境或数据，考查的概念不变，结论必须唯一确定。",
             "历史": "历史变式：换设问角度，考查的史实和因果不变，年代人物不能编造。",
             "地理": "地理变式：换地区或数据，考查的地理概念不变，地名不能编造。"}
    return base + ("\n" + notes[subject] if subject in notes else "")


class LLMUnavailable(Exception):
    pass


class LLMError(Exception):
    pass


def _provider_cfg(provider):
    if provider == "deepseek":
        return DS_BASE, DS_KEY, DS_VISION_MODEL, DS_TEXT_MODEL
    return GLM_BASE, GLM_KEY, GLM_VISION_MODEL, GLM_TEXT_MODEL


def active_provider():
    return PROVIDER


def _parse_json(text):
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise LLMError(f"LLM 返回不是 JSON（前 100 字：{text[:100]!r}）")
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise LLMError(f"LLM 返回 JSON 解析失败：{e}（前 100 字：{text[:100]!r}）") from e


def _error_detail(r):
    """把服务端返回的错误抠出来：优先 error.code + error.message（GLM 常见：
    1302 限流、1305 服务过载、1113 余额不足），其次顶层 code/msg/message，
    再退回原始文本；截 200 字，不要只报状态码。"""
    try:
        d = r.json()
    except Exception:
        return (r.text or "")[:200]
    if isinstance(d, dict):
        err = d.get("error")
        if isinstance(err, dict):
            code = err.get("code")
            msg = err.get("message") or err.get("msg") or ""
            code_s = "" if code is None else str(code)
            detail = f"{code_s}: {msg}".strip(": ") if (code_s or msg) else ""
            return detail[:200] or str(d)[:200]
        if isinstance(err, str) and err:
            return err[:200]
        code = d.get("code")
        msg = d.get("message") or d.get("msg") or ""
        if code is not None or msg:
            return f"{code}: {msg}".strip(": ")[:200]
        return str(d)[:200]
    return str(d)[:200]


def vision_fallback_chain(config):
    """视觉兜底链：主模型在前，后面跟备用。
    - GLM 且未填“视觉备用模型”：主模型 + 默认链其余模型（去重），如
      glm-5.3-flash → glm-4.6v-flash → glm-4v-flash → glm-4.1v-thinking-flash。
    - GLM 且填了备用模型：只用 [主模型, 填的那个]（去重）。
    - DeepSeek：没有同系备用视觉模型，只用主模型。"""
    primary = (config or {}).get("vision_model") or GLM_VISION_MODEL
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if provider != "glm":
        return [primary]
    backup = ((config or {}).get("vision_fallback_model") or "").strip()
    if backup:
        chain = [primary, backup]
    else:
        chain = [primary] + [m for m in GLM_VISION_FALLBACK_MODELS if m != primary]
    out = []
    for m in chain:
        if m and m not in out:
            out.append(m)
    return out


def _image_mime(data: bytes) -> str:
    """按文件头识别真实格式，不写死 jpeg（压缩后 PIL 存的是 JPEG，但 PIL 缺失时
    原样复制的可能是 PNG/WebP）。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _retry_after_seconds(headers) -> float | None:
    """读 429 的 retry-after（秒）；没有或不是数字时返回 None，走指数退避。
    超过 120 秒的按 120 秒封顶，避免一次重试等太久。"""
    raw = None
    try:
        raw = (headers or {}).get("retry-after")
    except Exception:
        raw = None
    if raw is None:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if v < 0:
        return None
    return min(v, 120.0)


async def _call(model, messages, base_url, api_key, timeout=TIMEOUT, json_mode=True,
              rate_limit_max_retries=None, other_max_retries=None,
              rate_limit_backoff=None, rate_limit_max_delay=None):
    """OpenAI 兼容 chat/completions。
    重试规则：400/401/403 不重试；超时/网络/服务端 5xx 重试 other_max_retries 次
    （默认 MAX_RETRIES=1）；限流 429 单独重试 rate_limit_max_retries 次
    （默认 RATE_LIMIT_MAX_RETRIES=3）——有 retry-after 就按它等，没有就按
    rate_limit_backoff 退避（默认 5/10/20 秒）；rate_limit_max_delay 给了就把
    单次等待封顶（上传模式传 5 秒：retry-after 再大也只等 5 秒）。
    兜底链调用时传 rate_limit_max_retries=0、other_max_retries=0：同一模型
    429 不睡、不重试，立刻换下一个模型，避免同一模型刷 4 次拖满 60 秒预算。
    例外：400 且报错提到 response_format，说明该模型不支持 json_object，
    自动去掉 response_format 再试一次（视觉模型常见，如 gpt-4-vision）。"""
    if rate_limit_max_retries is None:
        rate_limit_max_retries = RATE_LIMIT_MAX_RETRIES
    if other_max_retries is None:
        other_max_retries = MAX_RETRIES
    if rate_limit_backoff is None:
        rate_limit_backoff = RATE_LIMIT_BACKOFF
    if not api_key:
        raise LLMUnavailable("未配置 API Key（请在系统设置里填 Key）")
    url = base_url.rstrip("/") + "/chat/completions"
    use_json = json_mode
    json_fallback_used = False
    rate_retries = 0
    other_retries = 0
    while True:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={"model": model, "messages": messages,
                          "temperature": 0.2,
                          **({"response_format": {"type": "json_object"}} if use_json else {})},
                )
        except (httpx.TimeoutException, httpx.TransportError) as e:
            if other_retries >= other_max_retries:
                raise LLMError(f"LLM 调用失败：超时/网络错误：{e}") from e
            other_retries += 1
            continue
        if r.status_code == 400 and use_json and not json_fallback_used:
            detail = _error_detail(r)
            if "response_format" in detail.lower():
                json_fallback_used = True
                use_json = False
                continue  # 去掉 response_format 再试一次，不算重试次数外的额外调用
            raise LLMError(f"请求失败 400：{detail}，不重试")
        if r.status_code == 400:
            raise LLMError(f"请求失败 400：{_error_detail(r)}，不重试")
        if r.status_code == 429:
            detail = _error_detail(r)
            if rate_retries >= rate_limit_max_retries:
                retried = (f"，已重试 {rate_retries} 次" if rate_retries else "")
                raise LLMError(f"限流 429{retried}：{detail}。"
                               f"GLM 限流了，等一两分钟再点重试，不要连点")
            delay = _retry_after_seconds(r.headers)
            if delay is None:
                delay = rate_limit_backoff[min(rate_retries, len(rate_limit_backoff) - 1)]
            if rate_limit_max_delay is not None:
                delay = min(delay, rate_limit_max_delay)
            rate_retries += 1
            await asyncio.sleep(delay)
            continue
        if r.status_code in (401, 403):
            raise LLMError(f"认证失败 {r.status_code}：{_error_detail(r)}，不重试")
        if r.status_code >= 500:
            if other_retries >= other_max_retries:
                raise LLMError(f"LLM 调用失败：服务端错误 {r.status_code}：{_error_detail(r)}")
            other_retries += 1
            continue
        if r.status_code != 200:
            raise LLMError(f"请求失败 {r.status_code}：{_error_detail(r)}，不重试")
        try:
            data = r.json()
            content = data["choices"][0]["message"]["content"]
        except Exception as e:
            raise LLMError(f"LLM 返回解析失败：{e}") from e
        if content is None:
            raise LLMError("LLM 返回内容为空")
        return content


async def _vision_with_fallback(messages, config, total_timeout, max_models=None,
                              rate_limit_max_retries=0, rate_limit_backoff=None,
                              rate_limit_max_delay=None):
    """视觉调用走兜底链：按 vision_fallback_chain 顺序试模型。
    只有 429 才换下一个模型（同一 Key、同一 base_url）；401/400/超时等
    不是模型配额问题，直接抛，不换模型白烧调用。
    max_models 给了只试前 N 个模型（上传模式传 2：主模型 + 第一个备用）；
    不给则整条链都试（测试连接、默认视觉路径）。
    每个模型最多 rate_limit_max_retries 次 429 重试（默认 0：429 不睡、不重试，
    立刻换模型；上传模式传 1：同一模型只重试 1 次、只等 5 秒）。
    总耗时不超过 total_timeout：每发都用 asyncio.wait_for 按剩余预算卡死，
    超时即停、直接报超时，不让请求一直挂着等 nginx 先 504。返回
    (content, 用到的模型名)。全部 429 时抛最后一次的错（已带 GLM 的
    code/message，如 1302）。"""
    base_url, api_key = config["base_url"], config["api_key"]
    chain = vision_fallback_chain(config)
    if max_models is not None:
        chain = chain[:max_models]
    deadline = time.monotonic() + total_timeout
    last_err = None
    for model in chain:
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            break
        try:
            content = await asyncio.wait_for(
                _call(model, messages, base_url, api_key,
                      timeout=remaining, json_mode=False,
                      rate_limit_max_retries=rate_limit_max_retries,
                      other_max_retries=0,
                      rate_limit_backoff=rate_limit_backoff,
                      rate_limit_max_delay=rate_limit_max_delay),
                timeout=remaining)
        except (asyncio.TimeoutError, TimeoutError):
            raise LLMError(f"视觉调用超时（{total_timeout:g} 秒内未完成），请点重试识别，不要重新拍")
        except LLMError as e:
            if "429" not in str(e):
                raise
            last_err = e
            logger.warning("视觉模型 %s 限流 429，换下一个模型再试：%s", model, e)
            continue
        if model != chain[0]:
            logger.info("视觉兜底成功，用到的模型：%s（主模型 %s 限流）", model, chain[0])
        return content, model
    if last_err is not None:
        raise LLMError(f"视觉模型全部限流（{len(chain)} 个都 429：{'、'.join(chain)}）：{last_err}")
    raise LLMError(f"视觉调用超时（{total_timeout:g} 秒内未完成），请点重试识别，不要重新拍")


def _normalize_vision_item(item):
    """把视觉返回的一道题规范化：空题干的丢掉（调用方过滤），字段缺失给
    默认值，列表字段只接受数组。返回 None 表示这条不是一道有效的题。"""
    if not isinstance(item, dict):
        return None
    qtext = str(item.get("question_text") or "").strip()
    if not qtext:
        return None

    def _s(k):
        v = item.get(k)
        return str(v).strip() if v is not None else ""

    def _lst(k):
        v = item.get(k)
        if isinstance(v, list):
            return [str(x) for x in v]
        return [str(v)] if v else []

    conf = item.get("confidence")
    return {
        "subject": _s("subject"), "question_text": qtext,
        "question_type": _s("question_type"), "student_answer": _s("student_answer"),
        "correct_answer": _s("correct_answer"), "observed_error": _s("observed_error"),
        "error_reason": _s("error_reason"),
        "knowledge_points": _lst("knowledge_points"),
        "solution_steps": _lst("solution_steps"),
        "confidence": conf if conf in ("high", "medium", "low") else "low",
        "needs_review": bool(item.get("needs_review")),
    }


async def vision_extract(image_path, grade="", subject_hint="", provider=None, config=None,
                       upload_mode=False):
    """拍照 -> 结构化 JSON。返回 dict（字段见 VISION_FIELDS）。
    config：settings_store.get_llm_config() 的结果（仅内存），优先于环境变量。
    视觉走兜底链（见 _vision_with_fallback），成功时 out 带 vision_model_used。
    upload_mode=True（上传/重识走 nginx 反代）：总预算 45 秒、最多试 2 个模型、
    429 同一模型只重试 1 次等 5 秒，免得整轮拖到两三分钟、前端先等到 HTTP 504；
    默认 False（测试连接等其他路径）：总预算 60 秒、整条兜底链、429 不重试同一模型。"""
    provider = (provider or (config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, vision_model = config["base_url"], config["api_key"], config["vision_model"]
    else:
        base_url, api_key, vision_model, _ = _provider_cfg(provider)
    with open(image_path, "rb") as f:
        data = f.read()
    b64 = base64.b64encode(data).decode()
    mime = _image_mime(data)  # 压缩后一般是 JPEG；按文件头核对，不写死
    user_text = "请识别这张错题照片，按系统提示输出 JSON。"
    if grade:
        user_text += f"孩子年级：{grade}。"
    if subject_hint:
        user_text += f"科目提示：{subject_hint}，subject 字段就填这个科目。"
    system_prompt = VISION_SYSTEM_PROMPT
    note = subject_vision_note(subject_hint)
    if note:
        system_prompt += "\n" + note
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]},
    ]
    # 视觉不发 response_format：很多视觉模型不支持 json_object（会 400），
    # 靠提示词 + _parse_json 从返回文本里抠 JSON。
    # upload_mode（上传/重识）：总预算 45 秒、最多 2 个模型、429 只重试 1 次等 5 秒；
    # 默认：总预算 60 秒、整条兜底链、429 不重试同一模型。
    cfg = config or {"provider": provider, "base_url": base_url, "api_key": api_key,
                     "vision_model": vision_model}
    if upload_mode:
        raw, model_used = await _vision_with_fallback(
            messages, cfg, UPLOAD_VISION_TIMEOUT, max_models=UPLOAD_VISION_MAX_MODELS,
            rate_limit_max_retries=UPLOAD_RATE_LIMIT_MAX_RETRIES,
            rate_limit_backoff=UPLOAD_RATE_LIMIT_BACKOFF,
            rate_limit_max_delay=UPLOAD_RATE_LIMIT_MAX_DELAY)
    else:
        raw, model_used = await _vision_with_fallback(messages, cfg, VISION_TIMEOUT)
    data = _parse_json(raw)
    # 新格式：{"questions": [...], "recognition_warnings": [...]}；
    # 旧格式兼容：直接就是一道题的字段（没有 questions 数组时按一道处理）。
    top_warnings = data.get("recognition_warnings")
    top_warnings = [str(w) for w in top_warnings] if isinstance(top_warnings, list) else []
    raw_items = data.get("questions")
    if isinstance(raw_items, list):
        total = len(raw_items)
    elif data.get("question_text"):
        raw_items, total = [data], 1
    else:
        raw_items, total = [], 0
    items = [it for it in (_normalize_vision_item(x) for x in raw_items) if it]
    if total > MAX_QUESTIONS_PER_IMAGE:
        top_warnings = top_warnings + [
            f"图上共认出 {total} 道错题，只取前 {MAX_QUESTIONS_PER_IMAGE} 道"]
    items = items[:MAX_QUESTIONS_PER_IMAGE]
    # 顶层字段保留第一道题的内容，供旧调用方（重识、旧测试）直接读；
    # 新调用方读 out["questions"] 拿全部。
    first = items[0] if items else {}
    out = {k: first.get(k, "" if k in ("subject", "question_text", "question_type",
                                       "student_answer", "correct_answer",
                                       "observed_error", "error_reason") else
           [] if k in ("knowledge_points", "solution_steps") else
           "low" if k == "confidence" else True)
           for k in VISION_FIELDS if k != "recognition_warnings"}
    out["questions"] = items
    out["recognition_warnings"] = top_warnings
    out["ai_raw_json"] = raw
    out["vision_model_used"] = model_used
    return out


async def question_answer(question_text, correct_steps, student_question,
                          qa_history=None, provider=None, config=None, subject=""):
    """问这道题：只传当前题 + 正确步骤 + 该题最近问答。返回回答文本。"""
    provider = (provider or (config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, text_model = config["base_url"], config["api_key"], config["text_model"]
    else:
        base_url, api_key, _, text_model = _provider_cfg(provider)
    ctx = (f"科目：{subject}\n" if subject else "") + f"题目：{question_text}\n正确步骤：\n" + "\n".join(
        f"{i+1}. {s}" for i, s in enumerate(correct_steps or []))
    if qa_history:
        ctx += "\n本题之前问答：\n" + "\n".join(
            f"问：{q}\n答：{a}" for q, a in qa_history[-3:])
    messages = [
        {"role": "system", "content": QA_SYSTEM_PROMPT},
        {"role": "user", "content": ctx + f"\n孩子现在问：{student_question}"},
    ]
    # 问答不强制 JSON
    if not api_key:
        raise LLMUnavailable("未配置 API Key（请在系统设置里填 Key）")
    url = base_url.rstrip("/") + "/chat/completions"
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        r = await client.post(url, headers={"Authorization": f"Bearer {api_key}"},
                              json={"model": text_model, "messages": messages,
                                    "temperature": 0.3})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()


async def generate_variant(orig, grade="", config=None):
    """变式题生成：改数/改条件，题型+知识点不变。返回 dict
    {question_text, correct_answer, solution_steps, difficulty}。
    config：settings_store.get_llm_config() 的结果（仅内存），优先于环境变量。"""
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, text_model = config["base_url"], config["api_key"], config["text_model"]
    else:
        base_url, api_key, _, text_model = _provider_cfg(provider)
    if not api_key:
        raise LLMUnavailable("未配置 API Key（请在系统设置里填 Key）")
    kps = orig.get("knowledge_points") or []
    ctx = (f"原题：{orig.get('question_text')}\n题型：{orig.get('question_type')}\n"
           f"知识点：{', '.join(kps) if kps else '（无）'}\n"
           f"原题正确答案：{orig.get('correct_answer')}\n"
           f"原题正确步骤：\n" + "\n".join(
               f"{i+1}. {s}" for i, s in enumerate(orig.get("solution_steps") or [])))
    if grade:
        ctx += f"\n孩子年级：{grade}。"
    messages = [{"role": "system", "content": variant_system_prompt(orig.get("subject") or "")},
                {"role": "user", "content": ctx + "\n请出一道变式题，只输出 JSON。"}]
    raw = await _call(text_model, messages, base_url, api_key)
    data = _parse_json(raw)
    return {
        "question_text": (data.get("question_text") or "").strip(),
        "correct_answer": (data.get("correct_answer") or "").strip(),
        "solution_steps": [str(s) for s in (data.get("solution_steps") or [])],
        "difficulty": data.get("difficulty") if data.get("difficulty") in ("simple", "normal", "hard") else "normal",
        "ai_raw_json": raw,
    }


def variant_self_check(orig, variant):
    """纯规则自检（不调 LLM）：返回问题清单，空清单=通过。
    变式题必须与原题不同、有答案、有步骤、步骤能提到答案、无占位。"""
    issues = []
    q = (variant.get("question_text") or "").strip()
    a = (variant.get("correct_answer") or "").strip()
    steps = variant.get("solution_steps") or []
    if not q:
        issues.append("变式题题干为空")
    elif q == (orig.get("question_text") or "").strip():
        issues.append("变式题与原题完全相同")
    if not a:
        issues.append("变式题没有正确答案")
    if not steps:
        issues.append("变式题没有解题步骤")
    elif a and not any(a in s for s in steps):
        issues.append("解题步骤最后推不出正确答案")
    if "[?]" in q or "[?]" in a or any("[?]" in s for s in steps):
        issues.append("变式题含未识别占位 [?]")
    return issues


async def verify_variant(orig, variant, config=None):
    """LLM 二次核验：答案+步骤是否自洽。返回 (consistent, reason)。
    调用失败时返回 (False, 原因)，由调用方标 needs_review 而不是直接放行。"""
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, text_model = config["base_url"], config["api_key"], config["text_model"]
    else:
        base_url, api_key, _, text_model = _provider_cfg(provider)
    ctx = (f"变式题：{variant.get('question_text')}\n"
           f"给出的正确答案：{variant.get('correct_answer')}\n"
           f"给出的解题步骤：\n" + "\n".join(
               f"{i+1}. {s}" for i, s in enumerate(variant.get("solution_steps") or [])))
    try:
        raw = await _call(text_model,
                          [{"role": "system", "content": VARIANT_VERIFY_PROMPT},
                           {"role": "user", "content": ctx}],
                          base_url, api_key)
        data = _parse_json(raw)
        return bool(data.get("consistent")), str(data.get("reason") or "")
    except Exception as e:
        return False, f"自检调用失败：{e}"


async def test_ping(config):
    """设置页“测试连接”：文本 + 视觉都测，各报各的结果。
    视觉探针只发一张 64x64 纯色小图（约 200 字节 base64），只测模型接不接受图片，
    不发大图、不花多少 token。返回 (ok, message, vision_ok, vision_message)；
    ok 为两者都通。无 Key 时直接报未填，不发起网络调用。
    整轮封顶 TEST_PING_TOTAL_TIMEOUT 秒：文本占一半预算（429 只重试 1 次，
    超时不重试），视觉拿剩下的预算走兜底链；超预算直接报超时，不让用户干等。
    文本 429 1305（GLM 高峰过载）不用改代码，等一等再试，报错文案已经对了。
    """
    if not config.get("api_key"):
        return False, "未填 Key，请先在系统设置里填 Key 再测试", False, "未填 Key"
    started = time.monotonic()
    total = TEST_PING_TOTAL_TIMEOUT
    text_budget = total / 2
    try:
        out = await asyncio.wait_for(
            _call(config["text_model"],
                  [{"role": "user", "content": "ping，只回 ok"}],
                  config["base_url"], config["api_key"], json_mode=False,
                  timeout=min(TIMEOUT, text_budget),
                  rate_limit_max_retries=1, other_max_retries=0),
            timeout=text_budget)
        text_ok, text_msg = True, f"连接正常（{config['provider']} / {config['text_model']}，返回：{out.strip()[:20]}）"
    except (asyncio.TimeoutError, TimeoutError):
        text_ok, text_msg = False, f"连接超时（{text_budget:g} 秒未返回），请稍后再试"
    except Exception as e:
        text_ok, text_msg = False, f"连接失败：{e}"
    vision_budget = max(5.0, total - (time.monotonic() - started))
    try:
        out, model_used = await _vision_with_fallback(
            [{"role": "user", "content": [
                {"type": "text", "text": "这是一张测试图片，只回 ok"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PROBE_PNG_B64}"}},
            ]}], config, vision_budget)
        used_note = f"（用到的模型：{model_used}）" if model_used != config["vision_model"] else ""
        vision_ok, vision_msg = True, f"连接正常（{config['provider']} / {model_used}{used_note}，返回：{out.strip()[:20]}）"
    except Exception as e:
        vision_ok, vision_msg = False, f"连接失败：{e}"
    ok = text_ok and vision_ok
    msg = f"文本：{text_msg}；视觉：{vision_msg}"
    return ok, msg, vision_ok, vision_msg
