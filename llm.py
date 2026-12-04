"""LLM 适配层：GLM / DeepSeek 可切换，OpenAI 兼容格式。
Key、模型名、base_url 全放环境变量，代码里不写死、不留真 Key。
GLM 默认；DeepSeek 备用。视觉：GLM 用 glm-5.3-flash（Tristan 有 1500 万
赠送资源包，付费档，不像免费 glm-4.6v-flash 高峰 429）；
DeepSeek 视觉用 deepseek-flash（2026-09 后 V4.1 Flash 原生支持看图；
旧名 deepseek-v4-flash-vision-exp 已退役、官方文档说仍接受、会路由到最新
Flash，新集成不要用它；deepseek-chat 不认图）。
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
DS_VISION_MODEL = os.environ.get("DEEPSEEK_VISION_MODEL", "deepseek-flash")
DS_TEXT_MODEL = os.environ.get("DEEPSEEK_TEXT_MODEL", "deepseek-chat")

TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "40"))
VISION_TIMEOUT = float(os.environ.get("LLM_VISION_TIMEOUT", "60"))  # 视觉看图更慢，单独放宽
# 上传/重识视觉总预算（秒）：视觉调用整轮（所有模型+重试）加起来不超过 55 秒。
# nginx 反代 proxy_read_timeout 建议 90 秒（见 docs/release.md）；60 秒默认值
# 只剩 5 秒余量，部署时务必按文档改成 90 秒，否则上传先报 HTTP 504。
# 上传时兜底只试主模型 + 第一个备用（2 个），429 同一模型只重试 1 次、只等 5 秒
# （retry-after 再大也只等 5 秒），不要 5/10/20 秒三连、不要四个模型全试一遍。
UPLOAD_VISION_TIMEOUT = 55.0
# 视觉输出上限（token）：第一阶段只提 5 个字段、不生成步骤，输出量已大幅
# 缩水；先测 3000（ChatGPT 建议值），够 10 道题用，再低会截断 JSON。
# 识别耗时的大头是模型逐 token 生成长 JSON，不是图片上传（Tristan 实测一张
# 图只有 302K，压缩尺寸 1600px 不再往下压，detail 不切 low，免得糊手写小字）。
VISION_MAX_TOKENS = 3000
UPLOAD_VISION_MAX_MODELS = 2
UPLOAD_RATE_LIMIT_MAX_RETRIES = 1
UPLOAD_RATE_LIMIT_BACKOFF = [5.0]
UPLOAD_RATE_LIMIT_MAX_DELAY = 5.0
# 测试连接整轮封顶（秒）：文本 + 视觉兜底加起来不超过这个数，免得用户
# 点了按钮干等一分钟还以为没反应。文本占一半预算，视觉拿剩下的。
TEST_PING_TOTAL_TIMEOUT = 30.0
# 一张图最多认出多少道题：试卷一页常有 10-20 道题，超过只取前 10 道，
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
    "confidence", "needs_review", "is_wrong",
    "options", "bbox", "figure_bbox", "answer_status", "bbox_status",
]
# 删掉的 6 个字段（subject / question_type / observed_error / error_reason /
# confidence / needs_review）模型不再返回，后端在 _normalize_vision_item 里
# 用默认值补：题型空、科目用上传时选的科目、置信度 medium、needs_review true，
# 错因类字段空——提示词不为这些字段啰嗦。

# 视觉提示词（2026-12-02，Tristan 定；2026-12-03 ChatGPT 方案：第一阶段一次调用
# 做完识别题目 + 孩子答案 + 简洁正确答案 + 定位区域，第二阶段只做错因 +
# 知识点 + 步骤）：
# 只录三样：题目（印刷题干，含印的拼音，手写不进题干）+ 孩子答案
# （手写答案原样录，含手写拼音）+ 简洁正确答案（不写步骤，不确定留空、
# 不编造）。错因、知识点、步骤由第二阶段 analyze_question 用文本模型
# 异步分析补（见 app.py 后台任务），失败字段空、不丢题。
# 两轨：每道题都要给出它在图里的区域（bbox），原始图按题切分、一题一张保留；
# 干净文本只认印的字——题干和选项只录印刷内容，孩子的手写答案、批注、涂改
# 一律不进题干和选项；题目本身有配图（图、表、公式图）时给出配图区域
# （figure_bbox），配图和手写痕迹分开；判断孩子答案对错只是初判
# （is_wrong：做错 true，全对 false；没给判题结果就写 null，程序不猜），
# 家长审核才是最终确认。
VISION_TASK_PROMPT = """把图片里的每一道题识别出来，只录题目、孩子答案和简洁正确答案。
题干只认印的字（含印的拼音），手写不进题干；孩子答案原样录（含手写拼音），认不准写空。
每道题给 bbox（原图按题切分、一题一张）：区域 [x1,y1,x2,y2]，0-1000 左上原点，必须完整覆盖题干、选项、图表、孩子手写答案和演算，不得含其他题；框不准标 uncertain，框不出来标 failed。
正确答案只给简洁答案、不写步骤；不确定就留空、不编造，用 answer_status 标 confident / uncertain / not_applicable。
干净文本只认印的字：手写答案、批注、涂改不进题干和选项；有配图（图/表/公式图）时给 figure_bbox，和手写分开。
判对错只是初判，请判断孩子答案是否正确；没判断出来就写 null，家长审核才是最终确认。"""

VISION_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明。
只输出合法 JSON，不输出其他内容：{"questions": [...]}。
每道题字段：question_text、student_answer、correct_answer、is_wrong、answer_status、bbox、bbox_status。
answer_status：confident / uncertain / not_applicable；bbox：[x1,y1,x2,y2]，0-1000 整数，failed 时 null；bbox_status：ok / uncertain / failed。
可选（原有干净文本字段，保留）：options（印刷选项，每个元素必须带编号，如 "A. xxx"，无就 []，手写不进）、figure_bbox（配图区域 [x,y,w,h]，无 null）。"""

# 组合常量保留：task 在前、format 拼在后面，与拆分前同一组句子（只换了顺序）。
VISION_SYSTEM_PROMPT = VISION_TASK_PROMPT + "\n" + VISION_FORMAT_PROMPT

# 切题提示词（2026-12-03 Tristan 定，两步录入第一步：上传只切题、不识别文字）：
# 第一段任务说明家长可在设置页改；第二段输出格式固定只读，仅含切题字段。
# 要求：按题切、bbox 0～1000 [x1,y1,x2,y2]、失败不兜底整张图、识别几道切几张、
# 同一道题不重复框、没切出来的题不出空卡（bbox 写 null）。
SLICE_TASK_PROMPT = """把图片里的每一道题框出来，只定位区域、不识别文字、不给答案、不判对错。
每道题一个区域：[x1,y1,x2,y2]，0-1000 左上原点，必须完整覆盖题干、选项、图表、手写答案和演算，不得含其他题；同一道题只框一次，不要重复框。
框不准的标 uncertain，框不出来的题也要列出来、bbox 写 null、标 failed；图上没有题目就返回空数组。"""

SLICE_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明。
只输出合法 JSON，不输出其他内容：{"questions": [...]}。
每道题只有 2 个字段：bbox、bbox_status。
bbox：[x1,y1,x2,y2]，0-1000 整数，框不出来时 null；bbox_status：ok / uncertain / failed。"""

SLICE_SYSTEM_PROMPT = SLICE_TASK_PROMPT + "\n" + SLICE_FORMAT_PROMPT

# 单题识别提示词（2026-12-03 Tristan 定，两步录入第二步：卡片上“识别错题”，
# 拿单题切片图再识别一次）：只认这一道题——题干/选项只认印的字、孩子答案
# 原样录、给简洁正确答案、判对错、错因从当前可配分类清单里选一个预填（不猜）、
# 知识点只从候选里选（1 主最多 2 辅）。第一段任务说明家长可在设置页改；第二段
# 输出格式固定只读。错因清单属于任务说明段：build_system_prompt 在拼接时
# 把当前清单（含每类解释）动态缀在任务说明后面、格式段前面，不写死进格式段、
# 不存进提示词配置表；清单改了提示词跟着变。prompt_key="recognize"，
# 和切题（slice）/整图识别（vision）/文本分析（analyze）各用各的 key，不混用。
RECOGNIZE_TASK_PROMPT = """识别这张单题切片图里的这一道题，只认这一道题。
题干和选项只认印的字（含印的拼音），手写不进题干和选项；孩子答案原样录（含手写拼音），认不准写空。
给出简洁正确答案（不写步骤），不确定留空、不编造；请判断孩子答案是否正确，没判断出来就写 null。
错因只从错因分类清单里选一个最贴合的预填，选不出来写待判断，不猜；知识点只从给出的候选里选，1 个主知识点、最多 2 个辅助，选不到留空，不要编新词。
还要给出这道题的错因分析：主错因就是上面的错因；次错因是清单里和主错因不同的另一类，推不出来留空、不猜；正确解题步骤最多 3 步，每步一句话，只按题目和正确答案推导，推不出来留空、不编造。"""

# 错因清单默认 10 类 + 待判断（ChatGPT 推荐清单，2026-12-04 Tristan 定，取代旧 7 类；
# 不要用“粗心/不认真”这类贴标签的词）。清单真正来源是数据库 error_types 表，
# 这里只是没传清单时的默认；recognize_format_prompt / analyze_format_prompt
# 按调用方传的清单现拼格式段。
DEFAULT_ERROR_TYPES = ("概念不清", "公式规则不熟", "知识点遗漏", "方法不会", "知识迁移困难",
                       "审题理解错误", "思路判断错误", "计算操作错误", "书写表达错误", "注意检查不足",
                       "待判断")
DEFAULT_ERROR_TYPES_REAL = DEFAULT_ERROR_TYPES[:-1]  # 去掉待判断：次错因只能是真错因


def _error_type_entries(error_types=None):
    """错因清单归一成 [(name, description, example)]：调用方传数据库
    error_types 表的行（dict，带解释/案例）或名字串；没传用默认名（无解释）。
    待判断保证在最后、只出现一次。"""
    entries = []
    src = error_types if error_types is not None else DEFAULT_ERROR_TYPES
    for e in src:
        if isinstance(e, dict):
            name = str(e.get("name") or "").strip()
            desc = str(e.get("description") or "").strip()
            ex = str(e.get("example") or "").strip()
        else:
            name, desc, ex = str(e or "").strip(), "", ""
        if name and name not in [n for n, _, _ in entries]:
            entries.append((name, desc, ex))
    if "待判断" not in [n for n, _, _ in entries]:
        entries.append(("待判断", "", ""))
    return entries


def _error_type_list(error_types=None):
    """错因清单归一：调用方传的清单（数据库 error_types 表读出来的行/名字）优先；
    没传用默认；保证待判断在最后、只出现一次。返回 (真错因列表, 全部列表)。"""
    names = [n for n, _, _ in _error_type_entries(error_types)]
    real = [n for n in names if n != "待判断"]
    return real, names


def error_types_task_line(error_types=None):
    """错因清单任务说明行：属于任务说明段（第一段），build_system_prompt 在
    拼接时把它缀在任务说明后面、格式段前面；清单从数据库读、调用时现拼，
    不写死进格式段、不存进提示词配置表，分类改了下次调用就跟着变。
    每类带解释（有案例也带），供 AI 预选时区分；选不出来写待判断，不猜。"""
    entries = _error_type_entries(error_types)
    lines = ["错因分类清单（每道题从下面选一个最贴合的预填 error_type，选不出来写“待判断”，不猜；不要用“粗心/不认真”这类贴标签的词）："]
    for name, desc, ex in entries:
        if name == "待判断":
            lines.append("- 待判断：还没看出来错在哪时写这个。")
            continue
        s = f"- {name}：{desc}" if desc else f"- {name}"
        if ex:
            s += f"（如：{ex}）"
        lines.append(s)
    return "\n".join(lines)


# 输出格式段固定只读：只约束 error_type 从“错因分类清单”里选，不枚举清单
# （清单属于任务说明段，由 build_system_prompt 动态拼在任务说明后面；
# 清单改了提示词跟着变，不用改格式段、不用改提示词配置表）。
RECOGNIZE_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明。
只输出合法 JSON，不输出其他内容：{"question_text": "...", "student_answer": "...", "correct_answer": "...", "is_wrong": true/false/null, "options": [...], "error_type": "...", "error_type_secondary": "...", "error_reason": "...", "knowledge_points": [...], "solution_steps": [...], "answer_status": "confident / uncertain / not_applicable"}。
error_type 只能从错因分类清单里选一个最贴合的，选不出来写“待判断”；error_type_secondary 只能是清单里除“待判断”外的另一类、且不能和主错因相同，推不出来写空字符串；solution_steps 最多 3 步，每步一句话，推不出来写空数组；knowledge_points 最多 3 个（第 1 个是主知识点）；options 是印刷选项，每个元素必须带编号，如 "A. xxx"，无就 []。"""

RECOGNIZE_SYSTEM_PROMPT = RECOGNIZE_TASK_PROMPT + "\n" + RECOGNIZE_FORMAT_PROMPT

# 整页识别提示词（2026-12-03 Tristan 定，第二个录入接口：上传整张试卷图，
# AI 直接读整页、一次认出里面所有题目，不切图）：这一步只做轻识别——题干/
# 选项只认印的字、孩子答案原样录、简洁正确答案、判对错，再加题目自己的
# 配图区域（figure_bbox）；错因分析/知识点/步骤不由视觉给，由后台 Worker
# 用文本模型逐题另补（见 app.py paper-entry 建分析任务），和上传第一阶段
# 同一套两段式分工。一页最多 50 道题（2026-12-03 Tristan 定，10 道→50 道）。
# 第一段任务说明家长可在设置页改；第二段输出格式固定只读。prompt_key="paper"，
# 和单题识别（recognize）/切题（slice）/整图识别（vision）各用各的 key，不混用。
PAPER_TASK_PROMPT = """识别这张整页试卷图里的所有题目，一道都不要漏，也不要把一道题拆成两道、不要把两道题并成一道；一页最多 50 道题。
每道题：题干和选项只认印的字（含印的拼音），手写不进题干和选项；孩子答案原样录（含手写拼音），认不准写空。
给出简洁正确答案（不写步骤），不确定留空、不编造；请判断孩子答案是否正确，没判断出来就写 null。
题目本身有配图（几何图、实验图、统计图等）时，给出配图区域 figure_bbox；没有配图的题不给配图区域。
每道题再从错因分类清单里选一个最贴合的错因预填 error_type，选不出来写待判断，不猜；次错因是清单里和主错因不同的另一类，推不出来留空。
这一步只认题目、答案和对错、错因预选，不关联知识点、不给解题步骤（后台另补）。"""

PAPER_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明。
只输出合法 JSON，不输出其他内容：{"questions": [...]}。
每道题字段：question_text、student_answer、correct_answer、is_wrong、options、answer_status、figure_bbox、error_type、error_type_secondary。
options 是印刷选项，每个元素必须带编号，如 "A. xxx"，无就 []；answer_status：confident / uncertain / not_applicable。
figure_bbox：题目自己的配图区域 [x,y,w,h]，0-1000 整数（x、y 是配图左上角，w、h 是宽高）；没有配图写 null；只要题目自己的配图，不要整页图。
error_type 从错因分类清单里选一个最贴合的预填，选不出来写“待判断”；error_type_secondary 是清单里除“待判断”外的另一类、且不能和主错因相同，推不出来写空字符串。
不要输出 error_reason、knowledge_points、solution_steps（后台文本分析另补）。
questions 最多 50 道。"""

PAPER_SYSTEM_PROMPT = PAPER_TASK_PROMPT + "\n" + PAPER_FORMAT_PROMPT

# 整页识别上限（2026-12-03 Tristan 定：上限 10 道→50 道，网页版 DeepSeek
# 一张试卷几十道都能认）：一页最多 50 道题，超过只取前 50 道并在
# recognition_warnings 里明说，不静默截断。MAX_QUESTIONS_PER_IMAGE=10
# 只管上传第一阶段（vision）和切题（slice），整页另走这套预算。
PAPER_MAX_QUESTIONS = 50
# 整页识别输出上限（token）：只认题目+答案+对错（轻字段，错因/知识点/
# 步骤由后台文本分析另补），每道约 150 token，50 道约 7500；12000
# 留余量。6000 只够 10 道全分析用，50 道全分析要 3 万 token，单次
# 调用放不下（DeepSeek 上限 8192），所以视觉只做轻识别、不做全分析。
PAPER_MAX_TOKENS = 12000
# 整页识别总预算（秒）：输出量是 10 道的 5 倍，生成时间跟着涨，55 秒
# 不够；150 秒。nginx proxy_read_timeout 要同步放宽到 180 秒（见
# docs/release.md），否则反代先报 504。上传/重识仍是 55 秒那套，不动。
PAPER_VISION_TIMEOUT = 150.0

QA_TASK_PROMPT = """你是中小学作业辅导助手，只回答当前这道错题的问题。必须以本题的正确步骤为依据，不得擅自更换题目、条件或答案；用该年级能听懂的语言，分步骤讲，每步只讲一件事；不确定的地方明说，不要编造。"""

QA_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明：任务说明不得改变输出格式。
回答简短，控制在 200 字以内。"""

QA_SYSTEM_PROMPT = QA_TASK_PROMPT + "\n" + QA_FORMAT_PROMPT

VARIANT_TASK_PROMPT = """你是一名严谨的中小学变式题出题助手。任务：把一道已经做错的题改编成一道新的变式题。
要求：只改数字或条件，题型和知识点不变，难度与原题相当，适合该年级常规课堂方法；
变式题必须有唯一确定的正确答案，解题步骤每步逻辑正确，步骤最后一步要能推出正确答案；
不得照抄原题（题目文本必须与原题不同），不得编造超纲方法，不得留 [?] 占位。"""

VARIANT_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明：任务说明不得改变输出格式。
输出格式：只输出合法 JSON，不输出 Markdown 代码块和额外解释。字段：question_text（变式题目文本，数学公式用 LaTeX）、correct_answer（正确答案）、solution_steps（正确解题步骤数组）、difficulty（simple/normal/hard 三档之一）。"""

VARIANT_SYSTEM_PROMPT = VARIANT_TASK_PROMPT + "\n" + VARIANT_FORMAT_PROMPT

VARIANT_VERIFY_TASK_PROMPT = """你是一名严谨的中小学阅卷助手。任务：检查一道变式题的答案与步骤是否自洽。
consistent 为 true 当且仅当：按给出的解题步骤能推导出正确答案，且步骤本身每步都正确；
题目有歧义、答案不唯一、步骤推不出答案、步骤有错时 consistent 为 false。"""

VARIANT_VERIFY_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明：任务说明不得改变输出格式。
只输出合法 JSON：{"consistent": true/false, "reason": "一句话原因"}。"""

VARIANT_VERIFY_PROMPT = VARIANT_VERIFY_TASK_PROMPT + "\n" + VARIANT_VERIFY_FORMAT_PROMPT

def variant_system_prompt(subject="", task_instruction=None):
    cached, _v = _cached_task("variant")
    base = (task_instruction or "").strip() or cached or VARIANT_TASK_PROMPT
    notes = {"数学": "数学变式：公式用 LaTeX，改数字或条件，题型和知识点不变。",
             "语文": "语文变式：改写句子、词语或情境，考查的知识点（字词/古诗文/阅读/写作）不变，不出超纲的生僻字词。",
             "英语": "英语变式：换单词、时态或句式，考查的知识点（词汇/语法/时态）不变，句子必须语法正确。",
             "科学": "科学变式：换实验数据或条件，考查的概念和单位不变，实验结论必须唯一确定。",
             "物理": "物理变式：换数值或条件，考查的公式和概念不变，单位换算要正确。",
             "化学": "化学变式：换反应物或数值，考查的方程式和概念不变，方程式配平要正确。",
             "生物": "生物变式：换情境或数据，考查的概念不变，结论必须唯一确定。",
             "历史": "历史变式：换设问角度，考查的史实和因果不变，年代人物不能编造。",
             "地理": "地理变式：换地区或数据，考查的地理概念不变，地名不能编造。"}
    task = base + ("\n" + notes[subject] if subject in notes else "")
    return task + "\n" + OUTPUT_FORMATS["variant"]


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
              rate_limit_backoff=None, rate_limit_max_delay=None, max_tokens=None,
              extra_body=None):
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
        # extra_body：透传给模型的顶层参数，如 DeepSeek 的 thinking 开关。
        payload = {"model": model, "messages": messages, "temperature": 0.2,
                   **({"max_tokens": max_tokens} if max_tokens else {}),
                   **({"response_format": {"type": "json_object"}} if use_json else {})}
        if extra_body:
            payload.update(extra_body)
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(url, headers={"Authorization": f"Bearer {api_key}"},
                                      json=payload)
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
        # 耗时分段 + token 数记日志（慢的时候看是生成慢还是解析慢、烧了多少 token）：
        # 首 token 要流式才能量，非流式这里只记整轮耗时；usage 是服务端回的用量。
        usage = data.get("usage") or {}
        logger.info("LLM %s 耗时 %.1fs prompt=%s completion=%s",
                    model, time.monotonic() - started,
                    usage.get("prompt_tokens"), usage.get("completion_tokens"))
        return content


async def _vision_with_fallback(messages, config, total_timeout, max_models=None,
                              rate_limit_max_retries=0, rate_limit_backoff=None,
                              rate_limit_max_delay=None, max_tokens=None, thinking=None):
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
    # P0（ChatGPT 评审发现）：DeepSeek deepseek-flash 默认开思考模式（强度 high），
    # 可能是识别慢的主因；只对 DeepSeek 关思考（extra_body thinking disabled），
    # GLM 不受影响。思考关了要先对比准确率再决定是否长期上线（见 README）。
    # thinking 参数：None=沿用上面这条老规则（单题识别等求快的环节）；
    # "default"=不传 thinking 参数、走模型默认（整页识别用这个；2026-12-04
    # 20:22 Tristan 纠正：他直接用 DeepSeek 时也是不开深度思考的，思考开关
    # 和系统一样、不是差异，别再把思考当原因——差异只剩整页一次看 vs 切条、
    # 提示词对齐程度、模型版本/参数）。
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if thinking == "default":
        extra_body = None
    else:
        extra_body = ({"thinking": {"type": "disabled"}} if provider == "deepseek" else None)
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
                      rate_limit_max_delay=rate_limit_max_delay,
                      max_tokens=max_tokens,
                      extra_body=extra_body),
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


def _parse_bbox(v):
    """内部区域坐标 [x, y, w, h]（0-1000 相对坐标）：四项都是数、
    在图内、宽高至少 20（千分之二十，太小裁出来没法看）才认，否则 None
    （调用方按待人工切题处理，不拿坏坐标裁图）。人工框选、重识别都走
    这个内部格式；模型对外回的是 [x1,y1,x2,y2]，见 _parse_bbox_xyxy。"""
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        return None
    try:
        x, y, w, h = (float(t) for t in v)
    except (TypeError, ValueError):
        return None
    if not (0 <= x < 1000 and 0 <= y < 1000 and w >= 20 and h >= 20
            and x + w <= 1000 and y + h <= 1000):
        return None
    return [x, y, w, h]


def _parse_bbox_xyxy(v):
    """模型回的区域坐标 [x1, y1, x2, y2]（0-1000 整数，左上原点）：
    x1<x2、y1<y2、坐标在 0～1000、宽高至少 20 才认，认了就转成内部
    [x, y, w, h]；不合法返回 None（调用方按 bbox_status failed 处理，
    不生成单题图片、不拿整张图兜底）。"""
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(t) for t in v)
    except (TypeError, ValueError):
        return None
    if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000
            and x2 - x1 >= 20 and y2 - y1 >= 20):
        return None
    return [x1, y1, x2 - x1, y2 - y1]


def _parse_answer_status(v, correct_answer):
    """答案状态：confident / uncertain / not_applicable。
    模型没给默认 uncertain；confident 却没给答案的降成 uncertain
    （不确定的答案不标 confident）。"""
    if v in ("confident", "uncertain", "not_applicable"):
        if v == "confident" and not (correct_answer or "").strip():
            return "uncertain"
        return v
    return "uncertain"


def _parse_bbox_status(v, bbox):
    """区域状态：ok / uncertain / failed。模型没给时按 bbox 推导：
    有合法 bbox 就是 ok，没有就是 failed；模型说 uncertain 就保持
    uncertain（裁剪照做，提示家长检查）。"""
    if v in ("ok", "uncertain", "failed"):
        if v == "ok" and bbox is None:
            return "failed"
        return v
    return "ok" if bbox is not None else "failed"


def _normalize_options(opts):
    """选项编号归一化（2026-12-04 修选择题 ABCD 编号丢失）：
    已有编号的统一成 "A. xxx"（认 A. / A、 / A) / A． / A 空格 / A: 等写法，
    大小写不敏感）；没编号的按顺序补 A. B. C. …；去空、去重、去首尾空格；
    最多 8 个（A-H）。非列表/空返回 []。app.py 入库前复用本函数，
    不要在两处各写一份会漂移的逻辑。"""
    if not isinstance(opts, (list, tuple)):
        return []
    out, seen_text, next_idx = [], set(), 0
    for raw in opts:
        text = str(raw).strip() if raw is not None else ""
        if not text:
            continue
        m = re.match(r"^([A-Ha-h])\s*[\.、\)）．。:：]\s*(.+)$", text) \
            or re.match(r"^([A-Ha-h])\s+(.+)$", text)
        if m:
            letter, text = m.group(1).upper(), m.group(2).strip()
            if not text or text in seen_text:
                continue
            next_idx = max(next_idx, ord(letter) - ord("A") + 1)
        else:
            if next_idx >= 8 or text in seen_text:
                continue
            letter = chr(ord("A") + next_idx)
            next_idx += 1
        seen_text.add(text)
        out.append(f"{letter}. {text}")
        if len(out) >= 8:
            break
    return out


def _normalize_vision_item(item, subject_fallback=""):
    """把视觉返回的一道题规范化：题干和孩子答案都空的丢掉（调用方过滤），
    字段缺失给默认值。第一阶段一次调用做完识别题目 + 孩子答案 + 简洁
    正确答案 + 定位区域（2026-12-03 ChatGPT 方案）：正确答案只给简洁答案、
    不写步骤，不确定留空、不编造；错因、知识点、解题步骤第一阶段不输出——
    模型就算回了也丢掉，第二阶段再补。
    题干允许为空：印的题干认不准时模型只写空，不拿手写字凑；只要孩子答案
    还在，这道题就保留成草稿、等人工补题干。题干和答案双空的才是真空题，
    丢掉。删掉的字段由后端补默认值：题型空、科目用上传时选的科目、
    置信度 medium、needs_review true。
    is_wrong：模型显式回了就用它的；没回就是 None（待判断），程序不猜、
    不默认判错判对——只是初判，家长审核才是最终确认。
    bbox：模型对外回 [x1,y1,x2,y2]，这里校验后转内部 [x, y, w, h]；
    不合法/模型标 failed 时 bbox=None、bbox_status='failed'，不生成
    单题图片、不拿整张图兜底；uncertain 时照常裁剪、提示家长检查。"""
    if not isinstance(item, dict):
        return None
    qtext = str(item.get("question_text") or "").strip()
    # 题干空了也保留，只要孩子答案还在（印的题干认不准、只留手写答案的草稿，
    # 等人工补题干）；题干和答案双空才是真空题，丢掉。
    if not qtext and not str(item.get("student_answer") or "").strip():
        return None

    def _s(k):
        v = item.get(k)
        return str(v).strip() if v is not None else ""

    conf = item.get("confidence")
    needs_review = item.get("needs_review")
    raw_wrong = item.get("is_wrong")
    if isinstance(raw_wrong, bool):
        is_wrong = raw_wrong
    elif isinstance(raw_wrong, (int, float)):
        is_wrong = bool(raw_wrong)
    elif isinstance(raw_wrong, str):
        is_wrong = raw_wrong.strip().lower() in ("true", "1", "yes", "是", "对")
    else:
        is_wrong = None  # 没回就是待判断，程序不猜
    # 可选字段：印刷选项（只认印的，手写不进选项）、本题区域、配图区域。
    # 选项最多 8 个（A-H 足够）；坐标不合法直接丢掉，不拿坏坐标裁图。
    # 正确答案第一阶段就给（简洁答案，不写步骤）；答案/区域状态一并规范化。
    options = _normalize_options(item.get("options"))
    bbox = _parse_bbox_xyxy(item.get("bbox"))
    if item.get("bbox_status") == "failed":
        bbox = None
    return {
        "subject": _s("subject") or subject_fallback, "question_text": qtext,
        "question_type": "", "student_answer": _s("student_answer"),
        "correct_answer": _s("correct_answer"), "observed_error": "", "error_reason": "",
        "knowledge_points": [], "solution_steps": [],
        "confidence": conf if conf in ("high", "medium", "low") else "medium",
        "needs_review": bool(needs_review) if needs_review is not None else True,
        "is_wrong": is_wrong,
        "options": options,
        "bbox": bbox,
        "figure_bbox": _parse_bbox(item.get("figure_bbox")),
        "answer_status": _parse_answer_status(item.get("answer_status"), _s("correct_answer")),
        "bbox_status": _parse_bbox_status(item.get("bbox_status"), bbox),
    }


async def vision_extract(image_path, grade="", subject_hint="", provider=None, config=None,
                       upload_mode=False, task_instruction=None):
    """拍照 -> 结构化 JSON（第一阶段：一次调用做完识别题目 + 孩子答案 +
    简洁正确答案 + 定位区域，2026-12-03 ChatGPT 方案）。
    认图上所有题目（全对/做错/没做都认，每道带 is_wrong，用户自己勾选哪些
    进题库），每道给 question_text、student_answer、correct_answer（简洁
    答案，不写步骤，不确定留空）、is_wrong（初判）、answer_status、
    bbox（[x1,y1,x2,y2]，框不出来标 failed）、bbox_status；错因、知识点、
    解题步骤第一阶段不输出，由第二阶段 analyze_question 用文本模型异步
    分析补（见 app.py 后台任务 _backfill_analysis），失败字段空、不丢题。
    config：settings_store.get_llm_config() 的结果（仅内存），
    优先于环境变量。视觉走兜底链（见 _vision_with_fallback），成功时 out 带
    vision_model_used。upload_mode=True（上传/重识走 nginx 反代）：总预算 55 秒、
    最多试 2 个模型、429 同一模型只重试 1 次等 5 秒，免得整轮拖到两三分钟、前端
    先等到 HTTP 504；默认 False（测试连接等其他路径）：总预算 60 秒、整条兜底链、
    429 不重试同一模型。输出上限 VISION_MAX_TOKENS=3000（先测 3000）。
    DeepSeek 视觉默认关思考模式（extra_body thinking disabled，见
    _vision_with_fallback），GLM 不受影响。"""
    provider = (provider or (config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, vision_model = config["base_url"], config["api_key"], config["vision_model"]
    else:
        base_url, api_key, vision_model, _ = _provider_cfg(provider)
    with open(image_path, "rb") as f:
        data = f.read()
    b64 = base64.b64encode(data).decode()
    mime = _image_mime(data)  # 压缩后一般是 JPEG；按文件头核对，不写死
    # 不再让模型判断方向（2026-12-03 Tristan 定：不自动摆正、不做方向检测）：
    # 上传前用户自己把图转正（文字朝上）再传，审核页手动旋转兜底。
    # 用户消息只说识别什么，不提方向、不回 image_rotation。
    user_text = "把图片里的每一道题识别出来。"
    system_prompt = build_system_prompt("vision", task_instruction)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]},
    ]
    # 视觉不发 response_format：很多视觉模型不支持 json_object（会 400），
    # 靠提示词 + _parse_json 从返回文本里抠 JSON。
    # upload_mode（上传/重识）：总预算 55 秒、最多 2 个模型、429 只重试 1 次等 5 秒；
    # 默认：总预算 60 秒、整条兜底链、429 不重试同一模型。
    # 两路都传 max_tokens=VISION_MAX_TOKENS：输出 token 量是耗时大头。
    cfg = config or {"provider": provider, "base_url": base_url, "api_key": api_key,
                     "vision_model": vision_model}
    # 耗时分段记日志：视觉整轮耗时 + 下面解析耗时（_call 里另记每次调用耗时和 token 数）
    vision_started = time.monotonic()
    try:
        if upload_mode:
            raw, model_used = await _vision_with_fallback(
                messages, cfg, UPLOAD_VISION_TIMEOUT, max_models=UPLOAD_VISION_MAX_MODELS,
                rate_limit_max_retries=UPLOAD_RATE_LIMIT_MAX_RETRIES,
                rate_limit_backoff=UPLOAD_RATE_LIMIT_BACKOFF,
                rate_limit_max_delay=UPLOAD_RATE_LIMIT_MAX_DELAY,
                max_tokens=VISION_MAX_TOKENS)
        else:
            raw, model_used = await _vision_with_fallback(messages, cfg, VISION_TIMEOUT,
                                                          max_tokens=VISION_MAX_TOKENS)
    except Exception:
        _log_prompt_call("vision", cfg.get("vision_model", ""), False)
        raise
    _log_prompt_call("vision", model_used, True)
    logger.info("视觉第一阶段耗时 %.1fs（模型 %s）", time.monotonic() - vision_started, model_used)
    parse_started = time.monotonic()
    data = _parse_json(raw)
    logger.info("视觉 JSON 解析耗时 %.3fs", time.monotonic() - parse_started)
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
    items = [it for it in (_normalize_vision_item(x, subject_hint) for x in raw_items) if it]
    if total > MAX_QUESTIONS_PER_IMAGE:
        top_warnings = top_warnings + [
            f"图上共认出 {total} 道题，只取前 {MAX_QUESTIONS_PER_IMAGE} 道"]
    items = items[:MAX_QUESTIONS_PER_IMAGE]
    # 顶层字段保留第一道题的内容，供旧调用方（重识、旧测试）直接读；
    # 新调用方读 out["questions"] 拿全部。
    first = items[0] if items else {}
    out = {k: first.get(k, "" if k in ("subject", "question_text", "question_type",
                                       "student_answer", "correct_answer",
                                       "observed_error", "error_reason") else
           [] if k in ("knowledge_points", "solution_steps", "options") else
           None if k in ("bbox", "figure_bbox") else
           "medium" if k == "confidence" else True)
           for k in VISION_FIELDS if k != "recognition_warnings"}
    out["options"] = first.get("options") or []
    out["bbox"] = first.get("bbox")
    out["figure_bbox"] = first.get("figure_bbox")
    out["answer_status"] = first.get("answer_status") or "uncertain"
    out["bbox_status"] = first.get("bbox_status") or (
        "failed" if not first.get("bbox") else "uncertain")
    out["questions"] = items
    out["recognition_warnings"] = top_warnings
    out["ai_raw_json"] = raw
    out["vision_model_used"] = model_used
    return out


async def vision_slice_regions(image_path, provider=None, config=None, task_instruction=None):
    """两步录入第一步：切题。只让视觉模型框出每道题的区域，不识别文字、
    不给答案、不判对错。返回 {"regions": [{"bbox": [x,y,w,h] | None,
    "bbox_status": "ok/uncertain/failed"}], "recognition_warnings": [...],
    "ai_raw_json": raw, "vision_model_used": model}。
    bbox 是模型回的 [x1,y1,x2,y2] 转成的内部 [x,y,w,h]；框不出来的题
    bbox 为 None、bbox_status 为 failed，调用方不建卡、只计数。
    超时/限流/解析失败抛 LLMError，调用方按上传失败处理（不建空题）。
    预算走上传那套：55 秒、最多 2 个模型、429 只重试 1 次等 5 秒。"""
    provider = (provider or (config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, vision_model = config["base_url"], config["api_key"], config["vision_model"]
    else:
        base_url, api_key, vision_model, _ = _provider_cfg(provider)
    with open(image_path, "rb") as f:
        data = f.read()
    b64 = base64.b64encode(data).decode()
    mime = _image_mime(data)
    system_prompt = build_system_prompt("slice", task_instruction)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": [
            {"type": "text", "text": "把图片里的每一道题框出来，只给区域。"},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]},
    ]
    cfg = config or {"provider": provider, "base_url": base_url, "api_key": api_key,
                     "vision_model": vision_model}
    started = time.monotonic()
    try:
        raw, model_used = await _vision_with_fallback(
            messages, cfg, UPLOAD_VISION_TIMEOUT, max_models=UPLOAD_VISION_MAX_MODELS,
            rate_limit_max_retries=UPLOAD_RATE_LIMIT_MAX_RETRIES,
            rate_limit_backoff=UPLOAD_RATE_LIMIT_BACKOFF,
            rate_limit_max_delay=UPLOAD_RATE_LIMIT_MAX_DELAY,
            max_tokens=VISION_MAX_TOKENS)
    except Exception:
        _log_prompt_call("slice", cfg.get("vision_model", ""), False)
        raise
    _log_prompt_call("slice", model_used, True)
    logger.info("视觉切题耗时 %.1fs（模型 %s）", time.monotonic() - started, model_used)
    data = _parse_json(raw)
    top_warnings = data.get("recognition_warnings")
    top_warnings = [str(w) for w in top_warnings] if isinstance(top_warnings, list) else []
    raw_items = data.get("questions")
    if not isinstance(raw_items, list):
        raw_items = []
    total = len(raw_items)
    regions = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        bbox = _parse_bbox_xyxy(it.get("bbox"))
        status = it.get("bbox_status")
        if status not in ("ok", "uncertain", "failed"):
            status = "ok" if bbox else "failed"
        elif bbox is None:
            status = "failed"
        regions.append({"bbox": bbox, "bbox_status": status})
    if total > MAX_QUESTIONS_PER_IMAGE:
        top_warnings = top_warnings + [
            f"图上共认出 {total} 道题，只取前 {MAX_QUESTIONS_PER_IMAGE} 道"]
    regions = regions[:MAX_QUESTIONS_PER_IMAGE]
    return {"regions": regions, "recognition_warnings": top_warnings,
            "ai_raw_json": raw, "vision_model_used": model_used}


# 错因清单（单题识别只许回这些，别的都归待判断；清单真正来源是数据库
# error_types 表，vision_recognize_card 调 _normalize_recognize_item 时传
# 当前清单；这里只是没传清单时的默认，和 DEFAULT_ERROR_TYPES 同一份）。
RECOGNIZE_ERROR_TYPES = DEFAULT_ERROR_TYPES
# 次错因只许是真错因（不含待判断），且不能和主错因相同。
RECOGNIZE_ERROR_TYPES_SECONDARY = RECOGNIZE_ERROR_TYPES[:-1]


def _normalize_recognize_item(data, error_types=None):
    """单题识别返回规范化：接受裸对象或 {"questions": [一道]}；
    题干和孩子答案双空返回 None（调用方按识别失败处理，不拿空字段覆盖原题）。
    错因不在当前清单里一律归待判断（不猜）；次错因不在真错因清单里、
    或和主错因相同的一律留空；解题步骤最多 3 步；知识点最多 3 个（1 主最多 2 辅）；
    is_wrong 没给就是 None（待判断），程序不猜；只认模型给的判。
    figure_bbox：题目自己的配图区域 [x,y,w,h]，不合法/没有就是 None
    （调用方按无配图处理，不拿整页图冒充）。
    没写答案（student_answer 为空）时 answer_status 一律记 not_applicable。"""
    if isinstance(data, dict) and isinstance(data.get("questions"), list):
        items = [x for x in data["questions"] if isinstance(x, dict)]
        data = items[0] if items else {}
    if not isinstance(data, dict):
        return None
    qtext = str(data.get("question_text") or "").strip()
    sa = str(data.get("student_answer") or "").strip()
    if not qtext and not sa:
        return None

    def _s(k):
        v = data.get(k)
        return str(v).strip() if v is not None else ""

    raw_wrong = data.get("is_wrong")
    if isinstance(raw_wrong, bool):
        is_wrong = raw_wrong
    elif isinstance(raw_wrong, (int, float)):
        is_wrong = bool(raw_wrong)
    elif isinstance(raw_wrong, str):
        is_wrong = raw_wrong.strip().lower() in ("true", "1", "yes", "是", "对")
    else:
        is_wrong = None  # 没回就是待判断，程序不猜
    options = _normalize_options(data.get("options"))
    kps = data.get("knowledge_points")
    kps = [str(x).strip() for x in kps if str(x).strip()][:3] \
        if isinstance(kps, list) else []
    _real, allowed = _error_type_list(error_types)
    _allowed_secondary = [n for n in allowed if n != "待判断"]
    et = _s("error_type")
    if et not in allowed:
        et = "待判断"
    et2 = _s("error_type_secondary")
    if et2 not in _allowed_secondary or et2 == et:
        et2 = ""
    steps = data.get("solution_steps")
    steps = [str(s).strip() for s in steps if str(s).strip()][:3] \
        if isinstance(steps, list) else []
    ca = _s("correct_answer")
    ans_status = "not_applicable" if not sa else _parse_answer_status(data.get("answer_status"), ca)
    return {
        "question_text": qtext, "student_answer": sa, "correct_answer": ca,
        "is_wrong": is_wrong, "options": options, "error_type": et,
        "error_type_secondary": et2,
        "error_reason": _s("error_reason"), "knowledge_points": kps,
        "solution_steps": steps,
        "answer_status": ans_status,
        "figure_bbox": _parse_bbox(data.get("figure_bbox")),
    }


async def vision_recognize_card(image_path, subject="", grade="", config=None,
                                task_instruction=None, candidate_kps=None, error_types=None):
    """两步录入第二步：单题识别。拿一张单题切片图再让视觉模型处理一次，
    只认这一道题：题干/选项只认印的字、孩子答案原样录、简洁正确答案、
    判对错、错因从当前可配分类清单里选一个预填（不猜）、知识点只从候选里选（1 主最多 2 辅）。
    走 prompt_key="recognize"（build_system_prompt("recognize")），不走
    切题（slice）/整图识别（vision）的 key；候选知识点名只进 user 消息，
    不动 system 提示词；error_types 是当前错因清单（数据库 error_types 表读出，
    不传用默认），同时进 system 提示词的格式段和返回规范化。返回规范化后的一道题 + ai_raw_json +
    vision_model_used。题干答案双空、JSON 解析失败、超时/限流都抛
    LLMError，调用方按识别失败处理（不建空题、不覆盖原题）。
    预算走上传那套：55 秒、最多 2 个模型、429 只重试 1 次等 5 秒。"""
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, vision_model = config["base_url"], config["api_key"], config["vision_model"]
    else:
        base_url, api_key, vision_model, _ = _provider_cfg(provider)
    with open(image_path, "rb") as f:
        data = f.read()
    b64 = base64.b64encode(data).decode()
    mime = _image_mime(data)
    user_text = "识别这张单题切片图里的这一道题。"
    if subject:
        user_text += f"科目：{subject}。"
    if grade:
        user_text += f"年级：{grade}。"
    if candidate_kps:
        names = [str(x).strip() for x in candidate_kps if str(x).strip()]
        if names:
            user_text += ("\n候选知识点（只从下面选 1 个主知识点、最多 2 个辅助；"
                          "选不到就留空，不要编新词）：" + "、".join(names))
    system_prompt = build_system_prompt("recognize", task_instruction, error_types)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]},
    ]
    cfg = config or {"provider": provider, "base_url": base_url, "api_key": api_key,
                     "vision_model": vision_model}
    started = time.monotonic()
    try:
        raw, model_used = await _vision_with_fallback(
            messages, cfg, UPLOAD_VISION_TIMEOUT, max_models=UPLOAD_VISION_MAX_MODELS,
            rate_limit_max_retries=UPLOAD_RATE_LIMIT_MAX_RETRIES,
            rate_limit_backoff=UPLOAD_RATE_LIMIT_BACKOFF,
            rate_limit_max_delay=UPLOAD_RATE_LIMIT_MAX_DELAY,
            max_tokens=VISION_MAX_TOKENS)
    except Exception:
        _log_prompt_call("recognize", cfg.get("vision_model", ""), False)
        raise
    _log_prompt_call("recognize", model_used, True)
    logger.info("单题识别耗时 %.1fs（模型 %s）", time.monotonic() - started, model_used)
    data = _parse_json(raw)
    item = _normalize_recognize_item(data, error_types)
    if item is None:
        raise LLMError("单题识别没有返回可用内容（题干和孩子答案都空）")
    item["ai_raw_json"] = raw
    item["vision_model_used"] = model_used
    return item


def _salvage_questions_array(raw):
    """从被截断的整页识别输出里抢救已完整的题目对象：输出写到一半被
    max_tokens 截断时，整段 JSON 解析失败；但数组里已经写完的 {...}
    对象还是好的，一个个抠出来、能救几道回几道，不整页报废。
    扫描 "questions" 数组，按花括号配对切对象（字符串/转义内的大括号
    不计数）；最后一个没写完的对象丢掉，解析失败的对象也丢掉。
    返回 [dict, ...]，一个都救不出来返回 []。"""
    start = raw.find('"questions"')
    if start < 0:
        return []
    arr = raw.find("[", start)
    if arr < 0:
        return []
    items, i, n = [], arr + 1, len(raw)
    while i < n:
        while i < n and raw[i] in " \t\r\n,":
            i += 1
        if i >= n or raw[i] != "{":
            break
        depth, in_str, esc, j = 0, False, False, i
        while j < n:
            ch = raw[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        j += 1
                        break
            j += 1
        if depth != 0:
            break  # 最后一个对象没写完，丢掉
        try:
            obj = json.loads(raw[i:j])
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict):
            items.append(obj)
        i = j
    return items


# 整页切条（2026-12-04：整页录入一塌糊涂的根因修法）：
# DeepSeek 官方文档：每张图推理前自动缩放到总像素约 1300x1300；1170x2080 的
# 整页密题缩完小字只剩约 25px 高，模型根本看不清；再加一次输出 20 多道题的
# 严格 JSON，错漏、截断、判错一起上。Tristan 直接问 DeepSeek App 能认出来，
# 因为 App 里一次只看一屏、提示词就是他那段原文；思考开关两边一样，不是差异
# （2026-12-04 20:22 纠正，别再把思考当原因）。修法：竖长页横切成重叠条
# （条高约 1150px、重叠 150px），每条单独调一次视觉，再按顺序合并、去重、
# 把 figure_bbox 的 y 换算回整页坐标；用户无感，不改流程、不改提示词文本。
# 短页（高 <= 1400px）仍一次调完。
PAPER_STRIP_HEIGHT = 1150
PAPER_STRIP_OVERLAP = 150
PAPER_STRIP_MIN_HEIGHT = 1400


def _paper_strip_tops(height):
    """竖长页切条：返回每条的 (top, strip_h)，覆盖整页、相邻条重叠。
    高 <= PAPER_STRIP_MIN_HEIGHT 的短页只返回一条（一次调完）。"""
    if height <= PAPER_STRIP_MIN_HEIGHT:
        return [(0, height)]
    step = PAPER_STRIP_HEIGHT - PAPER_STRIP_OVERLAP
    tops = []
    top = 0
    while top + PAPER_STRIP_HEIGHT < height:
        tops.append((top, PAPER_STRIP_HEIGHT))
        top += step
    tops.append((height - PAPER_STRIP_HEIGHT, PAPER_STRIP_HEIGHT))
    out = []
    for t in tops:
        if not out or t[0] != out[-1][0]:
            out.append(t)
    return out


def _paper_strip_bytes(data, top, strip_h):
    """从整页图字节里横切一条（JPEG quality=95，只裁不压尺寸）；失败返回 None
    （调用方退回整页一次调，不丢题）。"""
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(data))
        if im.mode in ("RGBA", "P"):
            im = im.convert("RGB")
        crop = im.crop((0, top, im.size[0], min(im.size[1], top + strip_h)))
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=95)
        return buf.getvalue()
    except Exception:
        return None


def _remap_bbox_to_page(bbox, top, strip_h, page_h):
    """条内 figure_bbox（0-1000 相对条）换算回整页坐标；越界夹到页内。"""
    if not bbox:
        return None
    try:
        x, y, w, h = (float(t) for t in bbox)
    except (TypeError, ValueError):
        return None
    y2 = (top + y / 1000 * strip_h) / page_h * 1000
    h2 = h / 1000 * strip_h / page_h * 1000
    return [max(0, min(1000, round(x))), max(0, min(1000, round(y2))),
            max(0, min(1000, round(w))), max(0, min(1000, round(h2)))]


def _paper_norm_text(t):
    return re.sub(r"\s+", "", str(t or ""))


def _merge_paper_items(items):
    """按顺序合并多条结果：同一道题被切条边界劈开时，两条可能各回一道
    （一条只有题干上半截、一条是完整的），只留题干更长的那道；重叠区同一道
    题回两次的去重。只按“一个是另一个的前缀”认重复——同题干下的 (1)(2) 小问
    题干分叉处不同，不会被误并。"""
    out = []
    for it in items:
        key = _paper_norm_text(it.get("question_text"))
        if not key:
            out.append(it)
            continue
        dup = None
        for j, old in enumerate(out):
            okey = _paper_norm_text(old.get("question_text"))
            if not okey:
                continue
            if key == okey or key.startswith(okey) or okey.startswith(key):
                dup = j
                break
        if dup is None:
            out.append(it)
        elif len(key) > len(_paper_norm_text(out[dup].get("question_text"))):
            out[dup] = it
    return out


# 整页识别发给模型的 user 消息（2026-12-04 Tristan 定，对齐他直接用
# DeepSeek 时的提示词原文）：他那段话在 DeepSeek App 里就是 user 消息，
# 系统里不能只把它放 system 角色、user 只留一句缩写——user 消息也要用
# 他的原文，一字不改；切条时只把开头一句的作用域缩到这一段（“第 X/Y 段”，
# “这一段最多 50 道题”），其余五句原文不动，并先说明这张图是整页的第几段，
# 不让 system 的“整页所有题一道别漏”和 user 的“只认这一段”互相打架。
# 错因清单不写进 user 消息：清单在 system 里由 build_system_prompt 动态
# 拼（error_types_task_line），user 消息里“错因分类清单”指的就是那份清单。
def _paper_user_text(strip_no=0, strip_total=1, subject="", grade=""):
    if strip_total > 1:
        head = (f"下面这张图是整页试卷图的第 {strip_no + 1}/{strip_total} 段，"
                "只认这一段里出现的题目，不要把其他段的题也算进来。\n")
        lines = PAPER_TASK_PROMPT.split("\n")
        lines[0] = (f"识别这张整页试卷图的第 {strip_no + 1}/{strip_total} 段里的所有题目，"
                    "一道都不要漏，也不要把一道题拆成两道、不要把两道题并成一道；"
                    "这一段最多 50 道题。")
        text = head + "\n".join(lines)
    else:
        text = PAPER_TASK_PROMPT
    if subject:
        text += f"\n科目：{subject}。"
    if grade:
        text += f"年级：{grade}。"
    return text


async def _paper_recognize_once(data, mime, subject, grade, system_prompt, cfg,
                               timeout, error_types=None, strip_no=0, strip_total=1):
    """整页识别的一次视觉调用（一段条，或整页）：只认这一段里的题。
    候选知识点不进 user 消息：paper 任务说明写的是“不关联知识点”，之前却把
    全科候选表（语文 146 个名）塞进 user 消息、还让模型“只从下面选”，和任务
    说明自相矛盾、白白占提示词、还引模型分心；知识点由后台分析任务另补。
    user 消息用 Tristan 的提示词原文（见 _paper_user_text），不另写缩写版。
    thinking 走模型默认（不传 thinking 参数；和 Tristan 直接用的开关一致，
    不是差异，2026-12-04 20:22 纠正）；detail
    写死 original（DeepSeek：auto 目前等于 original，写死防以后默认变 low
    糊了手写小字；只给 DeepSeek 加，GLM 不加免得不认这个字段）。
    返回 (items, warnings, raw, model_used)。"""
    b64 = base64.b64encode(data).decode()
    user_text = _paper_user_text(strip_no, strip_total, subject, grade)
    provider = ((cfg or {}).get("provider") or PROVIDER).lower()
    img_ref = {"url": f"data:{mime};base64,{b64}"}
    if provider == "deepseek":
        img_ref["detail"] = "original"
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": img_ref},
        ]},
    ]
    raw, model_used = await _vision_with_fallback(
        messages, cfg, timeout, max_models=UPLOAD_VISION_MAX_MODELS,
        rate_limit_max_retries=UPLOAD_RATE_LIMIT_MAX_RETRIES,
        rate_limit_backoff=UPLOAD_RATE_LIMIT_BACKOFF,
        rate_limit_max_delay=UPLOAD_RATE_LIMIT_MAX_DELAY,
        max_tokens=PAPER_MAX_TOKENS, thinking="default")
    # 输出被截断（JSON 写一半）时抢救已完整的题目对象，能救几道回几道；
    # 一个都救不出来才按解析失败抛。
    truncated = False
    try:
        data_json = _parse_json(raw)
    except LLMError:
        salvaged = _salvage_questions_array(raw)
        if not salvaged:
            raise
        data_json = {"questions": salvaged}
        truncated = True
    top_warnings = data_json.get("recognition_warnings")
    top_warnings = [str(w) for w in top_warnings] if isinstance(top_warnings, list) else []
    raw_items = data_json.get("questions")
    if isinstance(raw_items, list):
        total = len(raw_items)
    elif data_json.get("question_text"):
        raw_items, total = [data_json], 1
    else:
        raw_items, total = [], 0
    items = [it for it in (_normalize_recognize_item(x, error_types) for x in raw_items) if it]
    if truncated:
        top_warnings = top_warnings + [
            f"这段输出被截断，只认出前 {len(items)} 道，剩下的请分批传或手动补"]
    if total > PAPER_MAX_QUESTIONS:
        top_warnings = top_warnings + [
            f"这段共认出 {total} 道题，只取前 {PAPER_MAX_QUESTIONS} 道"]
    return items[:PAPER_MAX_QUESTIONS], top_warnings, raw, model_used


async def vision_recognize_paper(image_path, subject="", grade="", config=None,
                                 task_instruction=None, candidate_kps=None, error_types=None):
    """第二个录入接口：整页识别。拿一张整页试卷图再让视觉模型处理一次，
    一次认出里面所有题目，不切图、不框题目区域：这一步只做轻识别——题干/
    选项只认印的字、孩子答案原样录、简洁正确答案、判对错，再加题目自己的
    配图区域（figure_bbox，[x,y,w,h]），再按错因分类清单给每道题预选一个
    错因（error_type，选不出来写待判断）；错因文字、知识点、正确步骤
    不由视觉给，由调用方（app.py paper-entry）给每道建分析任务、Worker 用
    文本模型逐题另补。
    走 prompt_key="paper"（build_system_prompt("paper")），不走单题识别
    （recognize）/切题（slice）/整图识别（vision）的 key；候选知识点名
    只进 user 消息，不动 system 提示词；error_types 是当前错因清单
    （数据库 error_types 表读出，带解释/案例），进 system 提示词的任务说明段。
    逐题规范化复用
    _normalize_recognize_item（和单题同一套校验）；题干答案双空的题丢掉，
    识别出几道就返回几道，最多 PAPER_MAX_QUESTIONS=50 道，超过在
    recognition_warnings 里明说，不静默截断。
    返回 {"questions": [...], "recognition_warnings": [...], "ai_raw_json": raw,
    "vision_model_used": model}。一道可用题都没有、JSON 解析失败、超时/
    限流都抛 LLMError，调用方按识别失败处理（只留一张失败卡，不建空题）。
    输出被截断（JSON 写一半）时抢救已完整的题目对象（见 _salvage_questions_array），
    能救几道回几道 + 警告，不整页报废。
    预算走整页那套：PAPER_VISION_TIMEOUT=150 秒、最多 2 个模型、429 只重试
    1 次等 5 秒；输出上限 PAPER_MAX_TOKENS=12000（每条一次）。
    竖长页先横切成重叠条再调（见 _paper_strip_tops）：DeepSeek 会把图缩到约
    1300x1300 等效像素，整页密题一次看不清；每条单独调、思考走模型默认
    （不动，和 Tristan 直接用的开关一致，不是差异），detail=original，认完合并去重、figure_bbox 换算回整页坐标。
    candidate_kps 参数保留兼容调用方，但不再进提示词（paper 任务说明写的是
    “不关联知识点”，之前把全科候选表塞进来是自相矛盾的噪音；知识点由后台
    分析任务另补）。某一条失败只记警告、其他条照常保留；整页一条都没认出来
    才抛 LLMError。"""
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, vision_model = config["base_url"], config["api_key"], config["vision_model"]
    else:
        base_url, api_key, vision_model, _ = _provider_cfg(provider)
    with open(image_path, "rb") as f:
        data = f.read()
    mime = _image_mime(data)
    system_prompt = build_system_prompt("paper", task_instruction, error_types)
    cfg = config or {"provider": provider, "base_url": base_url, "api_key": api_key,
                     "vision_model": vision_model}
    # 切条：读出页高，竖长页切成重叠条；PIL 不可用或切条失败退回整页一次调。
    page_h = None
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(data)) as im:
            page_h = im.size[1]
    except Exception:
        page_h = None
    strips = [(0, page_h, data)]  # (top, strip_h, bytes)；strip_h=None=整页
    if page_h:
        tops = _paper_strip_tops(page_h)
        if len(tops) > 1:
            built = []
            for top, sh in tops:
                b = _paper_strip_bytes(data, top, sh)
                if b is None:
                    built = None
                    break
                built.append((top, sh, b))
            if built:
                strips = built
    started = time.monotonic()
    deadline = started + PAPER_VISION_TIMEOUT
    all_items, all_warnings, raws, model_used = [], [], [], None
    try:
        for i, (top, sh, bdata) in enumerate(strips):
            left = len(strips) - i
            remaining = deadline - time.monotonic()
            if remaining <= 5:
                all_warnings.append("整页识别超时，只认出前面几段，剩下的请分批传或手动补")
                break
            # 单条=整页一次调：超时就是整页预算 150 秒整；多条时平分剩余预算。
            strip_timeout = PAPER_VISION_TIMEOUT if len(strips) == 1 \
                else remaining / left
            try:
                items, warns, raw, model = await _paper_recognize_once(
                    bdata, mime, subject, grade, system_prompt, cfg,
                    timeout=strip_timeout, error_types=error_types,
                    strip_no=i, strip_total=len(strips))
            except LLMError as e:
                # 某一条失败：其他条的结果照常保留，只记警告
                seg = f"第 {i + 1}/{len(strips)} 段" if len(strips) > 1 else "整页"
                all_warnings.append(f"{seg}识别失败：{e}")
                continue
            if sh is not None and page_h:
                for it in items:
                    it["figure_bbox"] = _remap_bbox_to_page(
                        it.get("figure_bbox"), top, sh, page_h)
            all_items.extend(items)
            all_warnings.extend(warns)
            raws.append(raw)
            model_used = model
    except Exception:
        _log_prompt_call("paper", cfg.get("vision_model", ""), False)
        raise
    _log_prompt_call("paper", model_used or cfg.get("vision_model", ""), bool(all_items))
    logger.info("整页识别耗时 %.1fs（模型 %s，%d 段）",
                time.monotonic() - started, model_used, len(strips))
    items = _merge_paper_items(all_items)
    if len(items) > PAPER_MAX_QUESTIONS:
        all_warnings = all_warnings + [
            f"图上共认出 {len(items)} 道题，只取前 {PAPER_MAX_QUESTIONS} 道"]
    items = items[:PAPER_MAX_QUESTIONS]
    if not items:
        raise LLMError("整页识别没有返回可用内容（没有识别出题目）")
    return {"questions": items, "recognition_warnings": all_warnings,
            "ai_raw_json": "\n".join(raws), "vision_model_used": model_used}


STEP_TASK_PROMPT = """你是一名中小学作业辅导助手，只给一道已经识别出的错题补解题步骤。
步骤最多 3 步，每步一句话，只按题目和正确答案推导，不编造条件、不改答案。
语文、几何等步骤依赖原文图形、只看文字推不出来时，solution_steps 为空数组。"""

STEP_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明：任务说明不得改变输出格式。
只输出合法 JSON，不输出其他内容：{"solution_steps": [...]}。"""

STEP_SYSTEM_PROMPT = STEP_TASK_PROMPT + "\n" + STEP_FORMAT_PROMPT


async def generate_solution_steps(question_text, student_answer="", correct_answer="",
                                  knowledge_points=None, subject="", grade="",
                                  provider=None, config=None, task_instruction=None):
    """第二阶段：只对识别出的错题，用文本模型（不传图）补解题步骤，最多 3 步。
    由 app.py 在上传/重识后异步跑，不阻塞第一阶段的草稿展示；失败（超时、
    限流、返回不合法）返回 []，步骤空着后补，题不丢。永不抛异常。"""
    try:
        provider = (provider or (config or {}).get("provider") or PROVIDER).lower()
        if config:
            base_url, api_key, text_model = config["base_url"], config["api_key"], config["text_model"]
        else:
            base_url, api_key, _, text_model = _provider_cfg(provider)
        ctx = (f"科目：{subject}\n" if subject else "")
        if grade:
            ctx += f"年级：{grade}\n"
        ctx += (f"题目：{question_text}\n孩子错解：{student_answer}\n"
                f"正确答案：{correct_answer}\n"
                f"知识点：{', '.join(knowledge_points or []) or '（无）'}")
        raw = await _call(text_model,
                          [{"role": "system", "content": build_system_prompt("steps", task_instruction)},
                           {"role": "user", "content": ctx + "\n请补解题步骤，只输出 JSON。"}],
                          base_url, api_key, timeout=TIMEOUT)
        data = _parse_json(raw)
        steps = data.get("solution_steps")
        if not isinstance(steps, list):
            _log_prompt_call("steps", text_model, False)
            return []
        _log_prompt_call("steps", text_model, True)
        return [str(s).strip() for s in steps if str(s).strip()][:3]
    except Exception as e:
        logger.warning("补解题步骤失败（步骤留空后补）：%s", e)
        _log_prompt_call("steps", "", False)
        return []


async def analyze_question(question_text, student_answer="", subject="",
                           grade="", provider=None, config=None, task_instruction=None,
                           candidate_kps=None, correct_answer="", error_types=None):
    """第二阶段：每道题单独做 AI 分析（文本模型，不传图），用另一套提示词
    ANALYZE_SYSTEM_PROMPT。只补错因、知识点、正确步骤（最多 3 步）——
    正确答案第一阶段已给（家长确认的优先，没有就用第一阶段的初判），
    这里不再算答案，只拿它当判题/分析的依据；错因分类从当前可配清单里
    选一个最贴合的预填 error_type（选不出来写待判断，不猜），次错因同理
    （清单里和主错因不同的另一类，推不出来留空）。
    返回 dict；分析失败（超时、限流、返回不合法）返回全空字段，不丢题、
    字段留空可后补。永不抛异常。只传已识别的文本（题目、孩子答案、正确
    答案），不发图。
    candidate_kps：后端按年级+学科筛出的标准知识点候选名（只从中选，AI 不能
    编新词；选不到就留空）。只进 user 消息，不动 system 提示词。
    error_types：当前错因清单（数据库 error_types 表读出，不传用默认），
    进 system 提示词的格式段。"""
    empty = {"error_reason": "", "error_type": "", "error_type_secondary": "",
             "knowledge_points": [], "solution_steps": []}
    try:
        provider = (provider or (config or {}).get("provider") or PROVIDER).lower()
        if config:
            base_url, api_key, text_model = config["base_url"], config["api_key"], config["text_model"]
        else:
            base_url, api_key, _, text_model = _provider_cfg(provider)
        ctx = (f"科目：{subject}\n" if subject else "")
        if grade:
            ctx += f"年级：{grade}\n"
        ctx += f"题目：{question_text}\n孩子答案：{student_answer or '（没写）'}"
        if (correct_answer or "").strip():
            ctx += f"\n正确答案（已确认或第一阶段初判，你不用再算）：{correct_answer.strip()}"
        if candidate_kps:
            names = [str(x).strip() for x in candidate_kps if str(x).strip()]
            if names:
                ctx += ("\n候选知识点（只从下面选 1 个主知识点、最多 2 个辅助；"
                        "选不到就留空，不要编新词）：" + "、".join(names))
        raw = await _call(text_model,
                          [{"role": "system", "content": build_system_prompt("analyze", task_instruction, error_types)},
                           {"role": "user", "content": ctx + "\n请分析这道题，只输出 JSON。"}],
                          base_url, api_key, timeout=TIMEOUT)
        data = _parse_json(raw)
        if not isinstance(data, dict):
            _log_prompt_call("analyze", text_model, False)
            return empty
        kps = data.get("knowledge_points")
        kps = [str(x).strip() for x in kps if str(x).strip()][:2] if isinstance(kps, list) else []
        steps = data.get("solution_steps")
        steps = [str(s).strip() for s in steps if str(s).strip()][:3] if isinstance(steps, list) else []
        _log_prompt_call("analyze", text_model, True)
        return {
            "error_reason": str(data.get("error_reason") or "").strip(),
            "error_type": str(data.get("error_type") or "").strip(),
            "error_type_secondary": str(data.get("error_type_secondary") or "").strip(),
            "knowledge_points": kps,
            "solution_steps": steps,
        }
    except Exception as e:
        logger.warning("AI 分析失败（字段留空后补）：%s", e)
        _log_prompt_call("analyze", "", False)
        return empty


ANALYZE_TASK_PROMPT = """你是中小学作业辅导助手，只分析下面这道已经录入的题目。
正确答案已给出（家长确认的优先，没有就用第一阶段的初判），你不用再算答案，只补错因、知识点和步骤。
要求：错因只说孩子答案错在哪一步，推不出来写空；再从错因分类清单里选一个最贴合的填 error_type，选不出来写待判断，不猜；次错因是清单里和主错因不同的另一类，推不出来留空；知识点最多 2 个；步骤最多 3 步，每步一句话；只看文字推不出来时，对应字段写空或空数组，不要猜。
只按干净题目文本分析，不看原图。"""

def analyze_format_prompt(error_types=None):
    """文本分析输出格式：error_type / error_type_secondary 从错因分类清单里选
    （清单在任务说明段动态拼，格式段只约束、不枚举）；error_reason 是错因文字，
    推不出来写空。error_types 参数留着兼容旧调用，格式段不再用它拼清单。"""
    return """以下输出格式为固定约束，优先级高于上面的任务说明：任务说明不得改变输出格式。
只输出合法 JSON，不输出其他内容：{"error_reason": "...", "error_type": "...", "error_type_secondary": "...", "knowledge_points": [...], "solution_steps": [...]}。
error_type 只能从错因分类清单里选一个最贴合的，选不出来写“待判断”；error_type_secondary 只能是清单里除“待判断”外的另一类、且不能和主错因相同，推不出来写空字符串；error_reason 推不出来写空字符串。"""


ANALYZE_FORMAT_PROMPT = analyze_format_prompt()

ANALYZE_SYSTEM_PROMPT = ANALYZE_TASK_PROMPT + "\n" + ANALYZE_FORMAT_PROMPT

KP_SUMMARY_TASK_PROMPT = """你是中小学知识点总结助手，只根据下面给出的错题证据归纳这个知识点的总结，不凭空推测。
初三：简洁专业，重体系和方法；四年级：简单直白，重概念、规则、步骤和例子。
要点总结只写最重要的 3-5 条；常错原因必须有错题证据，没有证据不写、不推测；
掌握情况结合错题数、重复错因、重练结果给四级之一。"""

KP_SUMMARY_FORMAT_PROMPT = """以下输出格式为固定约束，优先级高于上面的任务说明：任务说明不得改变输出格式。
只输出合法 JSON，不输出其他内容：{"key_points": [...], "common_errors": [...], "weak_areas": [...], "mastery_level": "待观察/薄弱/进步中/已掌握"}。
key_points 最多 5 条，common_errors 每条都要有错题证据，mastery_level 只能是四级之一。"""

KP_SUMMARY_SYSTEM_PROMPT = KP_SUMMARY_TASK_PROMPT + "\n" + KP_SUMMARY_FORMAT_PROMPT

# 提示词环节注册表（2026-12-02 Tristan 定，两段式，ChatGPT 方案
# https://chatgpt.com/c/6b103d92-70d4-83ea-9945-663c75022cb9）：
# 第一段 task_instruction：任务说明，存独立表 ai_prompt_configs（不塞 settings），
#   家长在设置页改，改完写历史表 ai_prompt_history、版本号+1、更新内存缓存；
# 第二段 OUTPUT_FORMATS：输出格式，只放代码常量字典，带 OUTPUT_FORMAT_VERSION，
#   前端只读展示、后端不接受任何覆盖；第二段开头写明固定约束优先级高于第一段。
# 全系统只留一个 build_system_prompt(prompt_key) 统一拼接：第一段+第二段，
# 缺任一段就报错，不拼半截提示词。组合常量（如 VISION_SYSTEM_PROMPT）是
# 默认任务+默认格式的拼合，供旧测试直接用；运行时以 build_system_prompt 为准。
PROMPT_STAGES = {
    "vision": "识别",
    "slice": "切题",
    "recognize": "单题识别",
    "paper": "整页识别",
    "analyze": "分析",
    "variant": "变式（出题）",
    "variant_verify": "变式核验",
    "steps": "解题步骤",
    "qa": "问答",
    "kp_summary": "知识点总结",
}
TASK_PROMPTS = {
    "vision": VISION_TASK_PROMPT,
    "slice": SLICE_TASK_PROMPT,
    "recognize": RECOGNIZE_TASK_PROMPT,
    "paper": PAPER_TASK_PROMPT,
    "analyze": ANALYZE_TASK_PROMPT,
    "variant": VARIANT_TASK_PROMPT,
    "variant_verify": VARIANT_VERIFY_TASK_PROMPT,
    "steps": STEP_TASK_PROMPT,
    "qa": QA_TASK_PROMPT,
    "kp_summary": KP_SUMMARY_TASK_PROMPT,
}
OUTPUT_FORMAT_VERSION = 1
OUTPUT_FORMATS = {
    "vision": VISION_FORMAT_PROMPT,
    "slice": SLICE_FORMAT_PROMPT,
    "recognize": RECOGNIZE_FORMAT_PROMPT,
    "paper": PAPER_FORMAT_PROMPT,
    "analyze": ANALYZE_FORMAT_PROMPT,
    "variant": VARIANT_FORMAT_PROMPT,
    "variant_verify": VARIANT_VERIFY_FORMAT_PROMPT,
    "steps": STEP_FORMAT_PROMPT,
    "qa": QA_FORMAT_PROMPT,
    "kp_summary": KP_SUMMARY_FORMAT_PROMPT,
}
# 内存缓存：{prompt_key: {"task_instruction": str, "version": int}}。
# 启动时由 app.py 从 ai_prompt_configs 表加载（init_db 里做），家长保存后
# 同步更新；没加载时 build_system_prompt 用代码默认任务说明。
_PROMPT_CACHE = {}


def load_prompt_cache(entries):
    """加载整份缓存：entries 为 {key: task_instruction str | {"task_instruction", "version"}}。"""
    _PROMPT_CACHE.clear()
    for k, v in (entries or {}).items():
        if isinstance(v, dict):
            _PROMPT_CACHE[k] = {"task_instruction": v.get("task_instruction") or "",
                                "version": v.get("version") or 1}
        else:
            _PROMPT_CACHE[k] = {"task_instruction": v or "", "version": 1}


def set_cached_task_instruction(prompt_key, task_instruction, version=1):
    _PROMPT_CACHE[prompt_key] = {"task_instruction": task_instruction or "",
                                 "version": version or 1}


def _cached_task(prompt_key):
    """返回 (task_instruction, version)；缓存里没有返回 (None, None)。"""
    ent = _PROMPT_CACHE.get(prompt_key)
    if not ent:
        return None, None
    return ent.get("task_instruction") or None, ent.get("version") or 1


def build_system_prompt(prompt_key, task_instruction=None, error_types=None):
    """全系统唯一的拼接入口：第一段（任务说明）+ 第二段（固定输出格式）。
    任务说明优先用显式传入的（仅提示词试运行用），其次用内存缓存
    （家长保存的），最后用代码默认；输出格式永远是 OUTPUT_FORMATS 里的
    这一份，前端传来的格式覆盖一律不认。任一段缺失就报错。
    error_types：当前错因清单（数据库 error_types 表读出的行，带解释/案例）；
    recognize / analyze / paper 三个环节的清单属于任务说明段，拼在任务说明
    后面、格式段前面，不写死进格式段；不传用默认清单（只有名字）。
    其他环节忽略。"""
    if task_instruction is not None and task_instruction.strip():
        task = task_instruction.strip()
    else:
        cached, _v = _cached_task(prompt_key)
        task = cached or TASK_PROMPTS.get(prompt_key)
    if prompt_key in ("recognize", "analyze", "paper"):
        # 清单属于任务说明段：动态拼在任务说明后面、格式段前面，不写死进
        # 格式段、不存进提示词配置表；分类改了下次调用就跟着变。
        task = task + "\n" + error_types_task_line(error_types)
    fmt = OUTPUT_FORMATS.get(prompt_key)
    if not task or not fmt:
        raise ValueError(f"提示词不完整（环节 {prompt_key} 缺任务说明或输出格式）")
    return task + "\n" + fmt


def _prompt_version(prompt_key):
    _t, v = _cached_task(prompt_key)
    return v or 1


def _log_prompt_call(prompt_key, model, ok):
    """AI 调用日志：只记环节、任务版本、格式版本、模型、结果（成功/失败），
    不存完整 System Prompt、不记 Key、不记调用内容。"""
    logger.info("AI prompt=%s task_version=%s format_version=%s model=%s result=%s",
                prompt_key, _prompt_version(prompt_key), OUTPUT_FORMAT_VERSION,
                model, "success" if ok else "failed")


async def question_answer(question_text, correct_steps, student_question,
                          qa_history=None, provider=None, config=None, subject="", task_instruction=None):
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
        {"role": "system", "content": build_system_prompt("qa", task_instruction)},
        {"role": "user", "content": ctx + f"\n孩子现在问：{student_question}"},
    ]
    # 问答不强制 JSON
    if not api_key:
        _log_prompt_call("qa", text_model, False)
        raise LLMUnavailable("未配置 API Key（请在系统设置里填 Key）")
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.post(url, headers={"Authorization": f"Bearer {api_key}"},
                                  json={"model": text_model, "messages": messages,
                                        "temperature": 0.3})
            r.raise_for_status()
            out = r.json()["choices"][0]["message"]["content"].strip()
    except Exception:
        _log_prompt_call("qa", text_model, False)
        raise
    _log_prompt_call("qa", text_model, True)
    return out


async def generate_variant(orig, grade="", config=None, task_instruction=None):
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
    messages = [{"role": "system", "content": variant_system_prompt(orig.get("subject") or "", task_instruction)},
                {"role": "user", "content": ctx + "\n请出一道变式题，只输出 JSON。"}]
    try:
        raw = await _call(text_model, messages, base_url, api_key)
    except Exception:
        _log_prompt_call("variant", text_model, False)
        raise
    _log_prompt_call("variant", text_model, True)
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


async def verify_variant(orig, variant, config=None, task_instruction=None):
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
                          [{"role": "system", "content": build_system_prompt("variant_verify", task_instruction)},
                           {"role": "user", "content": ctx}],
                          base_url, api_key)
        data = _parse_json(raw)
        _log_prompt_call("variant_verify", text_model, True)
        return bool(data.get("consistent")), str(data.get("reason") or "")
    except Exception as e:
        _log_prompt_call("variant_verify", text_model, False)
        return False, f"自检调用失败：{e}"


async def summarize_knowledge_point(kp_name, subject="", grade="", evidence=None,
                                  config=None, task_instruction=None):
    """知识点总结（聚合时按需调一次，不逐题调）：根据该知识点的错题证据
    （题目、错因、复习结果）生成四项总结：要点、常错原因、薄弱环节、掌握四级。
    年级和学科都进提示词（初三简洁专业、四年级简单直白）。失败返回 {}，
    不存假总结。只传文本证据，不传图。"""
    empty = {}
    try:
        provider = ((config or {}).get("provider") or PROVIDER).lower()
        if config:
            base_url, api_key, text_model = config["base_url"], config["api_key"], config["text_model"]
        else:
            base_url, api_key, _, text_model = _provider_cfg(provider)
        ev = evidence or {}
        lines = [f"知识点：{kp_name}"]
        if subject:
            lines.append(f"科目：{subject}")
        if grade:
            lines.append(f"年级：{grade}")
        lines.append(f"错题数：{ev.get('question_count', 0)}，反复错的题：{ev.get('repeat_count', 0)}，"
                     f"复习次数：{ev.get('review_count', 0)}，做对率：{ev.get('correct_rate', 0)}")
        for q in (ev.get("questions") or [])[:5]:
            lines.append(f"- 错题：{q.get('question_text', '')}｜错因：{q.get('error_reason') or '（未填）'}"
                         f"｜错 {q.get('wrong_count', 0)} 次")
        raw = await _call(text_model,
                          [{"role": "system", "content": build_system_prompt("kp_summary", task_instruction)},
                           {"role": "user", "content": "\n".join(lines) + "\n请按要求总结，只输出 JSON。"}],
                          base_url, api_key, timeout=TIMEOUT)
        data = _parse_json(raw)
        if not isinstance(data, dict):
            _log_prompt_call("kp_summary", text_model, False)
            return empty
        level = str(data.get("mastery_level") or "").strip()
        if level not in ("待观察", "薄弱", "进步中", "已掌握"):
            level = "待观察"
        _log_prompt_call("kp_summary", text_model, True)
        return {
            "key_points": [str(x).strip() for x in (data.get("key_points") or []) if str(x).strip()][:5],
            "common_errors": [str(x).strip() for x in (data.get("common_errors") or []) if str(x).strip()],
            "weak_areas": [str(x).strip() for x in (data.get("weak_areas") or []) if str(x).strip()],
            "mastery_level": level,
        }
    except Exception as e:
        logger.warning("知识点总结失败（不存假总结）：%s", e)
        return empty


async def test_ping_detailed(config):
    """设置页“测试连接”/测试端口 LLM 连通测试：文本 + 视觉都测，各报各的结果，
    另带每段耗时（毫秒）和返回摘要。视觉探针只发一张 64x64 纯色小图
    （约 200 字节 base64），只测模型接不接受图片，不发大图、不花多少 token。
    无 Key 时直接报未填，不发起网络调用。整轮封顶 TEST_PING_TOTAL_TIMEOUT 秒：
    文本占一半预算（429 只重试 1 次，超时不重试），视觉拿剩下的预算走兜底链；
    超预算直接报超时，不让用户干等。文本 429 1305（GLM 高峰过载）不用改代码，
    等一等再试，报错文案已经对了。
    返回 {"ok", "provider", "text_model", "vision_model", "elapsed_ms",
    "text": {"ok","elapsed_ms","reply","message"},
    "vision": {"ok","elapsed_ms","reply","message","model_used"}}；
    ok 为两者都通。"""
    if not config.get("api_key"):
        return {"ok": False, "provider": config.get("provider", ""), "text_model": config.get("text_model", ""),
                "vision_model": config.get("vision_model", ""), "elapsed_ms": 0,
                "text": {"ok": False, "elapsed_ms": 0, "reply": "", "message": "未填 Key，请先在系统设置里填 Key 再测试"},
                "vision": {"ok": False, "elapsed_ms": 0, "reply": "", "message": "未填 Key", "model_used": config.get("vision_model", "")}}
    started = time.monotonic()
    total = TEST_PING_TOTAL_TIMEOUT
    text_budget = total / 2
    t0 = time.monotonic()
    try:
        out = await asyncio.wait_for(
            _call(config["text_model"],
                  [{"role": "user", "content": "ping，只回 ok"}],
                  config["base_url"], config["api_key"], json_mode=False,
                  timeout=min(TIMEOUT, text_budget),
                  rate_limit_max_retries=1, other_max_retries=0),
            timeout=text_budget)
        text_ok, text_msg = True, f"连接正常（{config['provider']} / {config['text_model']}，返回：{out.strip()[:20]}）"
        text_reply = out.strip()[:20]
    except (asyncio.TimeoutError, TimeoutError):
        text_ok, text_msg, text_reply = False, f"连接超时（{text_budget:g} 秒未返回），请稍后再试", ""
    except Exception as e:
        text_ok, text_msg, text_reply = False, f"连接失败：{e}", ""
    text_ms = int((time.monotonic() - t0) * 1000)
    vision_budget = max(5.0, total - (time.monotonic() - started))
    t0 = time.monotonic()
    try:
        out, model_used = await _vision_with_fallback(
            [{"role": "user", "content": [
                {"type": "text", "text": "这是一张测试图片，只回 ok"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PROBE_PNG_B64}"}},
            ]}], config, vision_budget)
        used_note = f"（用到的模型：{model_used}）" if model_used != config["vision_model"] else ""
        vision_ok, vision_msg = True, f"连接正常（{config['provider']} / {model_used}{used_note}，返回：{out.strip()[:20]}）"
        vision_reply = out.strip()[:20]
    except Exception as e:
        vision_ok, vision_msg, vision_reply = False, f"连接失败：{e}", ""
        model_used = config["vision_model"]
    vision_ms = int((time.monotonic() - t0) * 1000)
    ok = text_ok and vision_ok
    return {"ok": ok, "provider": config["provider"], "text_model": config["text_model"],
            "vision_model": config["vision_model"], "elapsed_ms": int((time.monotonic() - started) * 1000),
            "text": {"ok": text_ok, "elapsed_ms": text_ms, "reply": text_reply, "message": text_msg},
            "vision": {"ok": vision_ok, "elapsed_ms": vision_ms, "reply": vision_reply,
                       "message": vision_msg, "model_used": model_used}}


async def test_ping(config):
    """设置页“测试连接”：文本 + 视觉都测，各报各的结果。
    返回 (ok, message, vision_ok, vision_message)；ok 为两者都通。
    细项（耗时/返回摘要）走 test_ping_detailed。"""
    d = await test_ping_detailed(config)
    msg = f"文本：{d['text']['message']}；视觉：{d['vision']['message']}"
    return d["ok"], msg, d["vision"]["ok"], d["vision"]["message"]
