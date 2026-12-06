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
# 知识点只从候选里选（1 主最多 2 辅）、题目解析和题目知识点也一起给
# （2026-12-06 Tristan 定：识别结果卡上要展示题目解析和题目知识点，单题
# 识别以前没要这两个字段，卡上永远显示不出来）。第一段任务说明家长可在设置页改；第二段
# 输出格式固定只读。错因清单属于任务说明段：build_system_prompt 在拼接时
# 把当前清单（含每类解释）动态缀在任务说明后面、格式段前面，不写死进格式段、
# 不存进提示词配置表；清单改了提示词跟着变。prompt_key="recognize"，
# 和切题（slice）/整图识别（vision）/文本分析（analyze）各用各的 key，不混用。
RECOGNIZE_TASK_PROMPT = """识别这张单题切片图里的这一道题，只认这一道题。
题干和选项只认印的字（含印的拼音），手写不进题干和选项；孩子答案原样录（含手写拼音），认不准写空。
给出简洁正确答案（不写步骤），不确定留空、不编造；请判断孩子答案是否正确，没判断出来就写 null。
错因只从错因分类清单里选一个最贴合的预填，选不出来写待判断，不猜；知识点只从给出的候选里选，1 个主知识点、最多 2 个辅助，选不到留空，不要编新词。
还要给出这道题的错因分析：主错因就是上面的错因；次错因是清单里和主错因不同的另一类，推不出来留空、不猜；正确解题步骤最多 3 步，每步一句话，只按题目和正确答案推导，推不出来留空、不编造。
还要给出题目解析（深入浅出地解析这道题目应该怎么做，要注意什么，有什么坑）和题目知识点（指出本题的相关知识点，最多 3 个）。"""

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
只输出合法 JSON，不输出其他内容：{"question_text": "...", "student_answer": "...", "correct_answer": "...", "is_wrong": true/false/null, "options": [...], "error_type": "...", "error_type_secondary": "...", "error_reason": "...", "knowledge_points": [...], "solution_steps": [...], "explanation": "...", "topic_knowledge_points": [...], "answer_status": "confident / uncertain / not_applicable"}。
error_type 只能从错因分类清单里选一个最贴合的，选不出来写“待判断”；error_type_secondary 只能是清单里除“待判断”外的另一类、且不能和主错因相同，推不出来写空字符串；solution_steps 最多 3 步，每步一句话，推不出来写空数组；knowledge_points 最多 3 个（第 1 个是主知识点）；options 是印刷选项，每个元素必须带编号，如 "A. xxx"，无就 []。explanation 是深入浅出的题目解析；topic_knowledge_points 是本题的相关知识点，最多 3 个。"""

RECOGNIZE_SYSTEM_PROMPT = RECOGNIZE_TASK_PROMPT + "\n" + RECOGNIZE_FORMAT_PROMPT

# 整页识别提示词（Tristan 2026-12-06 10:59 给的新版原文，一字不改存这里，
# 取代 2026-12-06 01:16 那版）。10:59 版相对 01:16 版四处变化：① 开头加
# “建卡的格式务必遵循下方格式”；② #题目解析改成“深入浅出的解析这道题目
# 应该怎么做，要注意什么，有什么坑”；③ #题目知识点改成“指出本题的相关
# 知识点，公式，句法语法”，且不再只在答错时填，每题都填；④ 建完卡后加
# “再次核查卡片格式”。另：“如果小题与小题之间没有”去掉了（关联性）括号。
# 提示词里共 9 个 # 字段头；卡片内部仍保留 knowledge_points 字段（解析
# #知识点 的旧回复/JSON 备选时用，不删字段、不改数据，只改顺序）。
# 注意（2026-12-06 00:45 Tristan 定）：这只是提示词给 AI 的规则，AI 自己
# 按这个规则出卡；系统不合卡——AI 拆成几张就建几张、合成一张就建一张，
# 原样呈现、不改、不合。只换提示词原文，不加任何系统侧合卡逻辑。
# 方便核对（2026-12-06 00:46 Tristan 定）：卡号从 1 按顺序计数、建卡顺序按
# 图片文字顺序、题号和图片一致，都是为了方便核对；系统按 AI 回的原样呈现——
# 卡号、顺序、题号不打乱、不重排，前端本批视图按 AI 返回顺序渲染
#（lastBatchIds，见 static/index.html），卡号原样显示、可改但不重排。
# 分工（2026-12-04 23:53 Tristan 定，2026-12-05 00:46 重申）：系统只负责把
# AI 认出来的信息归类放进错题卡，不再自己加工、判断、补充、改写——AI 给什么
# 就原样归类进卡，缺的留空，不编造、不补步骤。
# 00:46 硬要求：发给 AI 的就是这一版原文，不许再加任何额外提示词——没有
# system 拼接、没有格式约束、没有错因清单、没有候选知识点、没有科目/年级
# 后缀、没有示例。PAPER_FORMAT_PROMPT 已删，vision_recognize_paper 只发
# 一条 user 消息（原文 + 原图），解析走 _parse_hash_paper（# 标记切字段），
# JSON 只作备选。
PAPER_TASK_PROMPT = """你是资深的中小学教师，获取图片上的所有文字图片信息并摘录，获取后，再次对照图片核查，如果有遗漏，将信息补全。然后识别孩子的答案，并给出每道题的正确答案，判断孩子的作业是否正确，并按照下方格式给每道题建立题卡，无论孩子的答案对错，都需要建卡，建卡的顺序要按照图片上的文字顺序来，题号必须和图片上的题号一致，建卡的格式务必遵循下方格式。

#卡号，这个是我们自己的编号，从1开始按顺序计数，每张卡一个号码
#题目，务必包含题目编号前的描述性文字，以及本身的题目和所有候选项，包括本大题下所有的小题，此外，如果几道题目有关联性，那么它们算作一道题目，属于同一大题的不同小题都要放在一起，属于同一题卡。如果小题与小题之间没有，则无需把它们放在同一张卡里。同一题卡内的题目必须要有连贯性。
#配图
#孩子的手写答案
#这道题的正确答案
#批复，给出“正确”或者“做错了”，或者“没做”
#错因，如果孩子答案错误，指出错误原因，如果正确，此处留空
#题目解析，深入浅出的解析这道题目应该怎么做，要注意什么，有什么坑
#题目知识点，指出本题的相关知识点，公式，句法语法

建完卡后，再次核图片，统计题目数量，对比卡片数量，是否有遗漏，再次核对孩子的答案与正确答案，再次核查卡片格式，还有题目如有误判，按错题卡格式，用相同卡号再次创建卡片

最后，统计卡片数量，相同的题卡有更新的只算一张卡。"""

# 整页识别没有输出格式段：OUTPUT_FORMATS["paper"] = ""（见下）。设置页
# /api/prompts 里 paper 环节的 format_prompt 为空串，表示“不发格式约束”。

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


def _thinking_extra_body(config, thinking=None):
    """DeepSeek 思考开关（2026-12-05 20:05 Tristan 定：设置里可选手写
    “带思考 / 不带思考”，默认不带思考；整页和单题识别都走这个设置）：
    thinking=None=走设置（config["vision_thinking"]，"on"=带思考、
    其他值=不带思考，默认 off）；"default"=不传 thinking 参数、走模型默认；
    "disabled"=强制关思考。只对 DeepSeek 发 thinking 字段，GLM 不发。
    返回 extra_body（None=不发）。"""
    if thinking == "default":
        return None
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if provider != "deepseek":
        return None
    if thinking == "disabled":
        return {"thinking": {"type": "disabled"}}
    if str((config or {}).get("vision_thinking") or "off").strip().lower() == "on":
        return None
    return {"thinking": {"type": "disabled"}}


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
    # thinking 参数见 _thinking_extra_body：None=走设置（默认不带思考），
    # "default"=走模型默认（带思考），"disabled"=强制关思考。
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    extra_body = _thinking_extra_body(config, thinking)
    deadline = time.monotonic() + total_timeout
    last_err = None
    empty_models = 0  # 回空内容的模型数（全空时报“没有返回内容”，不报超时/限流）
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
        if not (content or "").strip():
            # 模型回了空内容（content 是空串、不是 None，_call 不拦）：
            # 当作该模型没返回，走下一个模型；流式版同款处理（空流换模型）。
            # 别把空串当成功往下传，否则解析侧只能报一句错的“不是 JSON”
            # （2026-12-06 整页识别红字实报，前 100 字 ''）。
            empty_models += 1
            logger.warning("视觉模型 %s 返回空内容，换下一个模型再试", model)
            continue
        if model != chain[0]:
            logger.info("视觉兜底成功，用到的模型：%s（主模型 %s 限流）", model, chain[0])
        return content, model
    if empty_models and empty_models >= len(chain):
        raise LLMError("视觉模型没有返回内容（输出为空），请点重试识别，不要重新拍")
    if last_err is not None:
        raise LLMError(f"视觉模型全部限流（{len(chain)} 个都 429：{'、'.join(chain)}）：{last_err}")
    raise LLMError(f"视觉调用超时（{total_timeout:g} 秒内未完成），请点重试识别，不要重新拍")


async def _call_stream(model, messages, base_url, api_key, timeout=TIMEOUT,
                       json_mode=True,
                       rate_limit_max_retries=None, other_max_retries=None,
                       rate_limit_backoff=None, rate_limit_max_delay=None,
                       max_tokens=None, extra_body=None):
    """流式 chat/completions（2026-12-05 20:06 Tristan 定：流式回显，卡一张
    一张出、不用等全量）：发 stream:true，逐段 yield delta.content。
    json_mode 只是兼容 _call 的签名，流式不发 response_format（视觉模型
    常见不支持，整页输出本来就不是干净 JSON）。只认 content，
    reasoning_content（带思考时）不 yield、不进卡片。
    429 只在首个 chunk 前重试/换模型；流开始后出错直接抛（半截内容作废）。
    timeout 是每次读块的上限（总预算由调用方按 PAPER_VISION_TIMEOUT 卡）。"""
    if rate_limit_max_retries is None:
        rate_limit_max_retries = RATE_LIMIT_MAX_RETRIES
    if other_max_retries is None:
        other_max_retries = MAX_RETRIES
    if rate_limit_backoff is None:
        rate_limit_backoff = RATE_LIMIT_BACKOFF
    if not api_key:
        raise LLMUnavailable("未配置 API Key（请在系统设置里填 Key）")
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {"model": model, "messages": messages, "temperature": 0.2,
               "stream": True,
               **({"max_tokens": max_tokens} if max_tokens else {})}
    if extra_body:
        payload.update(extra_body)
    rate_retries = 0
    other_retries = 0
    while True:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream("POST", url,
                                         headers={"Authorization": f"Bearer {api_key}"},
                                         json=payload) as r:
                    if r.status_code == 429:
                        detail = ""
                        try:
                            detail = (await r.aread()).decode("utf-8", "ignore")[:200]
                        except Exception:
                            pass
                        if rate_retries >= rate_limit_max_retries:
                            raise LLMError(f"限流 429：{detail}。GLM 限流了，等一两分钟再点重试，不要连点")
                        delay = _retry_after_seconds(r.headers)
                        if delay is None:
                            delay = rate_limit_backoff[min(rate_retries, len(rate_limit_backoff) - 1)]
                        if rate_limit_max_delay is not None:
                            delay = min(delay, rate_limit_max_delay)
                        rate_retries += 1
                        await asyncio.sleep(delay)
                        continue
                    if r.status_code != 200:
                        detail = ""
                        try:
                            detail = (await r.aread()).decode("utf-8", "ignore")[:200]
                        except Exception:
                            pass
                        raise LLMError(f"请求失败 {r.status_code}：{detail}，不重试")
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if not data or data == "[DONE]":
                            continue
                        try:
                            obj = json.loads(data)
                        except Exception:
                            continue
                        choices = obj.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        content = delta.get("content")
                        if content:
                            yield content
                    return
        except (httpx.TimeoutException, httpx.TransportError) as e:
            if other_retries >= other_max_retries:
                raise LLMError(f"LLM 调用失败：超时/网络错误：{e}") from e
            other_retries += 1
            continue


async def _vision_with_fallback_stream(messages, config, total_timeout, max_models=None,
                                       rate_limit_max_retries=0, rate_limit_backoff=None,
                                       rate_limit_max_delay=None, max_tokens=None, thinking=None):
    """流式视觉调用（_vision_with_fallback 的流式版）：先 yield ("model", 模型名)，
    再逐段 yield ("text", 增量文本)。429 没出首个 chunk 就换下一个模型；
    流开始后出错直接抛。thinking 走 _thinking_extra_body（默认不带思考）。"""
    base_url, api_key = config["base_url"], config["api_key"]
    chain = vision_fallback_chain(config)
    if max_models is not None:
        chain = chain[:max_models]
    extra_body = _thinking_extra_body(config, thinking)
    deadline = time.monotonic() + total_timeout
    last_err = None
    for model in chain:
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            break
        try:
            started = False
            async for chunk in _call_stream(
                    model, messages, base_url, api_key,
                    timeout=remaining, json_mode=False,
                    rate_limit_max_retries=rate_limit_max_retries,
                    other_max_retries=0,
                    rate_limit_backoff=rate_limit_backoff,
                    rate_limit_max_delay=rate_limit_max_delay,
                    max_tokens=max_tokens, extra_body=extra_body):
                if not started:
                    started = True
                    yield ("model", model)
                yield ("text", chunk)
            if not started:
                # 空流（没出任何内容）：当作该模型没返回，走下一个模型
                continue
            if model != chain[0]:
                logger.info("视觉兜底成功，用到的模型：%s（主模型 %s 限流）", model, chain[0])
            return
        except LLMError as e:
            if "429" not in str(e) or started:
                raise
            last_err = e
            logger.warning("视觉模型 %s 限流 429，换下一个模型再试：%s", model, e)
            continue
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
    AI 明确给了就用它的；没给/给错时按答案推导：给了正确答案就不标
    uncertain（2026-12-06 修误报：整页 # 文本根本不带 answer_status，
    默认 uncertain 让每张卡都挂红字“初步答案不确定，请核对”，全对的也挂）；
    没给答案才标 uncertain；confident 却没给答案的降成 uncertain
    （不确定的答案不标 confident）。"""
    if v in ("confident", "uncertain", "not_applicable"):
        if v == "confident" and not (correct_answer or "").strip():
            return "uncertain"
        return v
    return "confident" if (correct_answer or "").strip() else "uncertain"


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
    DeepSeek 视觉思考走设置（默认不带思考，见 _thinking_extra_body），
    GLM 不受影响。"""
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
    out["answer_status"] = first.get("answer_status") or (
        "confident" if (first.get("correct_answer") or "").strip() else "uncertain")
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


def _is_placeholder(value):
    """占位写法（不是内容）：整段只有“留空”/“不适用”这类括号短语时算空。
    如“（留空）”“（正确，留空）”“（没做，不适用）”——AI 用它表示该字段
    没有内容，进卡要为空，不能把“留空”二字存进去（2026-12-05 第三版
    语文 AI 输出就是这么写的）。正文里顺带提到“留空”不算。"""
    s = str(value or "").strip()
    if not s:
        return True
    m = re.fullmatch(r"[（(]?[^（）()]{0,12}[）)]?", s)
    return bool(m and ("留空" in s or "不适用" in s or s in ("无", "空")))


def _split_kp_text(value, limit=3):
    """知识点文本拆列表：顿号/逗号/换行拆，去空、去重，最多 limit 个。
    #题目知识点 与 #知识点 共用；字符串或列表都认。占位写法（“（留空）”）
    整段丢掉，不进列表。"""
    if isinstance(value, (list, tuple)):
        parts = [str(x).strip() for x in value]
    else:
        parts = re.split(r"[、，,；;\n]+", str(value or ""))
        parts = [p.strip() for p in parts]
    out = []
    for p in parts:
        if p and not _is_placeholder(p) and p not in out:
            out.append(p)
        if len(out) >= limit:
            break
    return out


def _normalize_recognize_item(data, error_types=None):
    """单题识别返回规范化：接受裸对象或 {"questions": [一道]}；
    题干和孩子答案双空返回 None（调用方按识别失败处理，不拿空字段覆盖原题）。
    错因不在当前清单里一律归待判断（不猜）；次错因不在真错因清单里、
    或和主错因相同的一律留空；解题步骤最多 3 步；知识点最多 3 个（1 主最多 2 辅）；
    is_wrong 没给就是 None（待判断），程序不猜；只认模型给的判。
    批复字符串也认三档（2026-12-05 整页 # 文本用）：正确→False、做错了→True、
    没做→None；其他字符串（true/false/1/0/yes/no）照旧认，认不出的写 None。
    figure_bbox：题目自己的配图区域 [x,y,w,h]，不合法/没有就是 None
    （调用方按无配图处理，不拿整页图冒充）；figure_bboxes 是多张配图区域
    列表（#配图 里多个 [x,y,w,h] 时），合法的才留，最多 5 个。
    新字段（2026-12-05 整页 # 格式）：explanation（题目解析，每道都有）、
    topic_knowledge_points（题目知识点，2026-12-06 10:59 版起每题都填，
    最多 3 个，不走知识库匹配）、figure_text（配图文字，原样存）。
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
    _expl = _s("explanation")
    if isinstance(raw_wrong, bool):
        is_wrong = raw_wrong
    elif isinstance(raw_wrong, (int, float)):
        is_wrong = bool(raw_wrong)
    elif isinstance(raw_wrong, str):
        w = raw_wrong.strip()
        wl = w.lower()
        if len(_verdict_kinds(w)) >= 2 or _is_partial_wrong_verdict(w):
            # 混合/部分做错批复：记 None（待判断），原文写进题目解析开头保真。
            is_wrong = None
            _expl = "批复：" + w + "。" + ("\n" + _expl if _expl else "")
        elif "没做" in w:
            is_wrong = None
        elif any(k in w for k in ("做错", "错误", "不正确")) \
                or wl in ("true", "1", "yes", "是", "对"):
            is_wrong = True
        elif "正确" in w or wl in ("false", "0", "no", "否"):
            is_wrong = False
        else:
            is_wrong = None  # 字符串判读不懂就是待判断，程序不猜
    else:
        is_wrong = None  # 没回就是待判断，程序不猜
    options = _normalize_options(data.get("options"))
    kps = data.get("knowledge_points")
    kps = _split_kp_text(kps) if isinstance(kps, (list, tuple, str)) else []
    _real, allowed = _error_type_list(error_types)
    _allowed_secondary = [n for n in allowed if n != "待判断"]
    et = _s("error_type")
    if et not in allowed:
        et = "待判断"
    et2 = _s("error_type_secondary")
    if et2 not in _allowed_secondary or et2 == et:
        et2 = ""
    _err_reason = _s("error_reason")
    if _is_placeholder(_err_reason):
        _err_reason = ""  # “（留空）”是占位写法，不是错因内容
    steps = data.get("solution_steps")
    steps = [str(s).strip() for s in steps if str(s).strip()][:3] \
        if isinstance(steps, list) else []
    ca = _s("correct_answer")
    ans_status = "not_applicable" if not sa else _parse_answer_status(data.get("answer_status"), ca)
    fig_boxes = data.get("figure_bboxes")
    fig_boxes = [_parse_bbox(b) for b in fig_boxes] \
        if isinstance(fig_boxes, (list, tuple)) else []
    fig_boxes = [b for b in fig_boxes if b][:5]
    return {
        "question_text": qtext, "student_answer": sa, "correct_answer": ca,
        "is_wrong": is_wrong, "options": options, "error_type": et,
        "error_type_secondary": et2,
        "error_reason": _err_reason, "knowledge_points": kps,
        "solution_steps": steps,
        "answer_status": ans_status,
        "figure_bbox": _parse_bbox(data.get("figure_bbox")),
        "figure_bboxes": fig_boxes,
        "explanation": _expl,
        "topic_knowledge_points": _split_kp_text(data.get("topic_knowledge_points")),
        "figure_text": _s("figure_text"),
        # 卡号（2026-12-05 11:43 新提示词：#卡号 是每张卡第一个字段；JSON
        # 备选路径也认 card_no/card_number，原样透传，不加工）。
        "card_no": _s("card_no") or _s("card_number"),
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


def _verdict_kinds(v):
    """批复里出现的 verdict 种类（去重保序）：没做 / 做错了 / 正确。
    “不正确”算做错了，不算正确。一张卡里出现两种以上就是混合批复
    （如 #9“(1) 正确；(2) 没做”），单档 is_wrong 装不下，要保真。"""
    v = str(v or "")
    kinds = []
    if "没做" in v:
        kinds.append("没做")
    if "做错" in v or "错误" in v or "不正确" in v:
        kinds.append("做错了")
    elif "正确" in v:
        kinds.append("正确")
    return kinds


# # 标记表（2026-12-05 Tristan 定：提示词和 AI 输出里每个关键词前面都有
# # 号，就是为了方便提取内容；建卡解析按带 # 的标记切字段，别按纯文本猜，
# 字段名以 # 后面的文字为准）。按长度降序排：#题目知识点 必须先于 #题目 认，
# #这道题的正确答案 先于 #题目，不然前缀会抢错。
_HASH_MARKERS = (
    ("卡号", "card_no"),  # 2026-12-05 11:43 新提示词：每张卡第一个字段
    ("这道题的正确答案", "correct_answer"),
    ("孩子的手写答案", "student_answer"),
    ("孩子手写答案", "student_answer"),  # AI 有时会省掉“的”，两版都认
    ("题目知识点", "topic_knowledge_points"),
    ("题目解析", "explanation"),
    ("题目", "question_text"),
    ("配图", "figure_text"),
    ("批复", "verdict"),
    ("错因", "error_reason"),
    ("知识点", "knowledge_points"),
)


def _parse_figure_boxes(text):
    """从 #配图 文字里抠 [x,y,w,h] 坐标（AI 有时会把配图区域写成数字）：
    全部合法框都留，最多 5 个；没有/不合法返回 []。"""
    boxes = []
    for m in re.finditer(
            r"\[\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,"
            r"\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\]", text or ""):
        b = _parse_bbox([float(g) for g in m.groups()])
        if b and b not in boxes:
            boxes.append(b)
        if len(boxes) >= 5:
            break
    return boxes


def _is_partial_wrong_verdict(v):
    """部分做错的批复：以“第(1)题…做错了；第(4)题做错了”开头，只列了错
    的那几道小题，其余小题对错没写进批复——单档 is_wrong 装不下，按混合
    批复保真（待判断 + 原文写进题目解析开头）。整卡一句话判的
    “做错了（第2小题漏圈了芹菜）”不算，它是整卡做错。"""
    s = str(v or "").strip()
    if "做错" not in s and "错误" not in s:
        return False
    return bool(re.match(r"^第", s))


def _hash_item_to_card(item):
    """# 切字段解析出来的原始字段 dict → 规范化卡片 dict。
    # 文本解析和加粗标题解析共用：批复三档映射、混合批复保真、占位写法
    清空、配图文字转框。"""
    verdict = item.pop("verdict", "")
    kinds = _verdict_kinds(verdict)
    if len(kinds) >= 2 or _is_partial_wrong_verdict(verdict):
        # 混合批复（如 #9“(1) 正确；(2) 没做”）：单档 is_wrong 装不下，
        # 记 None（待判断，等家长核对），原始批复原样写进题目解析开头，
        # 不丢信息；不是系统重判，是 AI 原文。
        is_wrong = None
        _prefix = "批复：" + verdict.strip() + "。"
        _expl = item.get("explanation", "")
        item["explanation"] = _prefix + ("\n" + _expl if _expl else "")
    elif "没做" in verdict:
        is_wrong = None
    elif "做错" in verdict:
        is_wrong = True
    elif "正确" in verdict:
        is_wrong = False
    else:
        is_wrong = None
    fig_text = item.get("figure_text", "")
    boxes = [] if fig_text.strip() in ("", "无", "没有", "无配图", "没有配图") \
        else _parse_figure_boxes(fig_text)
    clean = {}
    for k, v in item.items():
        # 整段只有占位写法（“（留空）”“（正确，留空）”）的字段算空
        clean[k] = "" if _is_placeholder(v) else v
    return {
        # 卡号原样透传（去重在 _paper_recognize_once 做，这里不丢、不改）。
        "card_no": (clean.get("card_no", "") or "").strip(),
        "question_text": clean.get("question_text", ""),
        "figure_text": "" if fig_text.strip() in ("无", "没有", "无配图", "没有配图") else fig_text,
        "figure_bbox": boxes[0] if boxes else None,
        "figure_bboxes": boxes,
        "student_answer": clean.get("student_answer", ""),
        "correct_answer": clean.get("correct_answer", ""),
        "is_wrong": is_wrong,
        "explanation": clean.get("explanation", ""),
        "topic_knowledge_points": _split_kp_text(clean.get("topic_knowledge_points", "")),
        "error_reason": clean.get("error_reason", ""),
        "knowledge_points": _split_kp_text(clean.get("knowledge_points", "")),
    }


# 加粗标题字段名 → 内部字段（2026-12-05 第三版语文 AI 输出变体：没有 # 号，
# 字段是 **题目，配图** / **写上孩子的手写答案** / **给出这道题的正确答案** /
# **批复** / **错因** / **知识点** 这种加粗标题；卡以 ### 第一题 开头）。
_BOLD_MARKERS = (
    ("卡号", "card_no"),  # 2026-12-05 11:43 新提示词：加粗变体也认 **卡号**
    ("给出这道题的正确答案", "correct_answer"),
    ("写上孩子的手写答案", "student_answer"),
    ("孩子的手写答案", "student_answer"),
    ("孩子手写答案", "student_answer"),
    ("题目知识点", "topic_knowledge_points"),
    ("题目解析", "explanation"),
    ("题目，配图", "question_text"),
    ("题目", "question_text"),
    ("配图", "figure_text"),
    ("正确答案", "correct_answer"),
    ("批复", "verdict"),
    ("错因", "error_reason"),
    ("知识点", "knowledge_points"),
)
_BOLD_CARD_HEAD = re.compile(r"^#{1,3}\s*第[一二三四五六七八九十\d]+题")


def _parse_bold_paper(raw):
    """加粗标题变体解析（第三版语文 AI 输出）：卡以 ### 第一题/第二题…
    开头，字段是行首 **标题**；内容可跨行，直到下一个 **标题** 或下一张卡。
    题目里的 [配图：…] 行内标注抽出来进 figure_text，不留在题干里。
    没有加粗标题/卡头的文本返回 []（不和 # 主路抢）。"""
    if not raw or not isinstance(raw, str):
        return []
    cards, cur, cur_field = [], None, None

    def _flush():
        nonlocal cur, cur_field
        if cur is None:
            return
        item = {}
        for k, lines in cur.items():
            item[k] = "\n".join(lines).strip()
        cards.append(_hash_item_to_card(item))
        cur, cur_field = None, None

    def _bold_marker_of(line):
        s = line.strip()
        m = re.match(r"^\*\*(.+?)\*\*\s*[:：]?\s*(.*)$", s)
        if not m:
            return None, None
        name, content = m.group(1).strip(), m.group(2).strip()
        for key_name, key in _BOLD_MARKERS:
            if name == key_name or name.startswith(key_name):
                return key, content
        return None, None

    for line in raw.splitlines():
        s = line.strip()
        if not s:
            # 空行也是换行（2026-12-06 Tristan 定：AI 原文里的回车要保留）：
            # 字段内的空行留下来（拼卡时 join 成 \n\n），前后多余的由
            # _flush 的 .strip() 去掉；不在字段里的空行不留。
            if cur is not None and cur_field is not None:
                cur[cur_field].append("")
            continue
        if s in ("---", "***", "___") or set(s) <= {"-", "*"}:
            continue
        if is_summary_line(s):
            break  # AI 末尾的总结/统计段：不是卡内容，停止解析
        if _BOLD_CARD_HEAD.match(s):
            _flush()
            cur, cur_field = {}, None
            continue
        key, content = _bold_marker_of(line)
        if key is not None:
            if cur is None:
                cur = {}
            if key == "question_text":
                # “题目，配图”标题下的 [配图：…] 行内标注抽进配图字段
                for fm in re.finditer(r"\[配图[：:]([^\]]+)\]", content):
                    cur.setdefault("figure_text", []).append(fm.group(1).strip())
                content = re.sub(r"\[配图[：:][^\]]+\]", "", content).strip()
            cur.setdefault(key, [])
            if content:
                cur[key].append(content)
            cur_field = key
        elif cur is not None and cur_field is not None:
            if cur_field == "question_text":
                for fm in re.finditer(r"\[配图[：:]([^\]]+)\]", line):
                    cur.setdefault("figure_text", []).append(fm.group(1).strip())
                line = re.sub(r"\[配图[：:][^\]]+\]", "", line).rstrip()
                if not line.strip():
                    continue
            cur[cur_field].append(line.rstrip())
    _flush()
    return cards


def _dedupe_cards_by_no(items):
    """同一卡号的纠正卡去重（2026-12-05 11:45 Tristan 定）：AI 按新提示词
    建完卡后核对，发现误判会用相同卡号再建一张纠正卡；同一卡号以后一张
    为准、计数只算一张。无卡号的卡不参与去重（原样保留，不合并、不去重）。
    保留首次出现的位置、内容以后一张为准。返回 (去重后列表, 去掉的张数)。"""
    seen, out, dropped = {}, [], 0
    for it in items:
        no = (it.get("card_no") or "").strip() if isinstance(it, dict) else ""
        if not no:
            out.append(it)
            continue
        if no in seen:
            out[seen[no]] = it
            dropped += 1
        else:
            seen[no] = len(out)
            out.append(it)
    return out, dropped


# （2026-12-06 00:46 Tristan 定：AI 说有几题就几题——系统不数题、不改题数、
# 不补卡；提示词里的“统计题目数量、对比卡片数量”是 AI 自己核对，系统不另行
# 数题。原 _parse_stated_card_count / _check_card_count（建卡后系统数一遍、
# AI 报数对不上就告警）已删；AI 报的卡数只当它自己的核对文字，不进 warning。
# 50 道 PAPER_MAX_QUESTIONS 预算上限仍在，超了明说，见 _paper_items_from_raw。）


# AI 输出末尾的总结/统计段（2026-12-05 Tristan 报：整页识别末尾的
# “题目数量核对：图片包含 4 个大题……总计 20 题”“最终统计：共生成 20 张
# 题卡”“孩子答案与正确率复核：正确题目：1, 2, 5, 6……”被切进卡、进了题库）。
# 规则：文末总结/统计段出现即停，不进任何卡的字段；题干本身就是总结段的
# 卡不建（见 _paper_items_from_raw 的过滤与 app.py 的入库守卫）。
# 只认行首的段标题形态：去行首 markdown（#、-、**）后，段名 + 冒号/句末，
# 或“共生成 N 张题卡 / 总计 N 题”这类计数行。题干里偶尔出现的“统计图…”
# （统计后跟图/表/数据等）不算，避免误杀真题。
_SUMMARY_HEADS = ("题目数量核对", "最终统计", "孩子答案与正确率复核",
                  "答案与正确率复核", "核对说明", "核对结果", "统计结果",
                  "卡片数量")
_SUMMARY_HEADS_COLON = ("总结", "整体情况", "统计")
_SUMMARY_COUNT_RE = re.compile(r"^(共|一共|总计|合计)\s*\**\s*\d+\s*(张|道)?(题|卡)?")
_SUMMARY_GENERATE_RE = re.compile(r"共生成\**\s*\d+\s*张")


def _clean_summary_head(line):
    t = (line or "").strip()
    t = re.sub(r"^[#\-•·*\s]+", "", t)  # 行首 # 标题、- 列表符、** 加粗
    t = re.sub(r"[*#]", "", t[:32]).strip()
    return t


def is_summary_line(line):
    """这一行是不是 AI 输出末尾的总结/统计段开头（出现即停）。"""
    head = _clean_summary_head(line)
    if not head:
        return False
    for h in _SUMMARY_HEADS:
        if head.startswith(h):
            return True
    for h in _SUMMARY_HEADS_COLON:
        if head == h or (head.startswith(h) and head[len(h)] in ("：", ":", "、", "，", " ")):
            return True
    if _SUMMARY_COUNT_RE.match(head) or _SUMMARY_GENERATE_RE.search(head):
        return True
    return False


def is_summary_text(text):
    """一段题干是不是总结/统计段（只看开头第一行非空行）：纯总结段建成的
    坏卡、启动迁移、清理入口共用这一口径。"""
    for line in (text or "").splitlines():
        if line.strip():
            return is_summary_line(line)
    return False


def _parse_hash_paper(raw):
    """按 # 标记切整页识别的自由文本（2026-12-05 Tristan 定，解析主路；
    JSON 只作备选）：每张卡以 #题目 开头，多卡之间可有 --- 分隔线；
    字段按行首 # 标记切，内容可跨行，直到下一个 # 标记。
    #题目知识点 与 #知识点 是两个不同字段，别混（01:16 版提示词不再发
    #知识点头，但旧回复/JSON 备选里的 #知识点 解析仍认，不删）；#配图 内容原样存
    figure_text（写“无”/空 = 没有配图，不建图；含 [x,y,w,h] 数字也解析成
    figure_bbox/figure_bboxes）。批复只认三档：正确→False、做错了→True、
    没做→None。空字段留空、不猜；非 # 文本（没有 #题目）返回 []。
    #卡号（2026-12-05 11:43 新提示词：每张卡第一个字段）：#卡号 在 #题目
    之前出现时先暂存，等下一张 #题目 开卡再归属；容忍“#卡号 1”“#卡号：1”
    “卡号 1”（不带 #）三种写法。"""
    if not raw or not isinstance(raw, str):
        return []

    def _marker_of(line):
        s = line.strip()
        if not s.startswith("#"):
            return None, None
        # 容忍 markdown 二级标题写法（"## 卡号：1" / "## 题目"，2026-12-05
        # 数学卷实报：AI 有时用 ## 开头，单 # 和 ## 都认；"## 一、…"这种
        # 章节标题仍不认（下面 markdown 标题分支会跳过）。
        rest = s.lstrip("#").lstrip()
        for name, key in _HASH_MARKERS:
            if rest == name or rest.startswith(name) and rest[len(name):len(name) + 1] in ("", " ", "：", ":", "，", ","):
                content = rest[len(name):].lstrip(" ：:，,").strip()
                return key, content
        return None, None

    # 裸写卡号（不带 #，如 AI 回的“卡号 1”）：值必须是编号样（1、1-2、
    # 第3题），否则当成上一字段的续写内容，不抢。
    _BARE_CARD_NO = re.compile(r"^卡号\s*[:：]?\s*(.+)$")
    _CARD_NO_VALUE = re.compile(r"^(第)?[一二三四五六七八九十\d]+([-–—][一二三四五六七八九十\d]+)?(题)?$")

    cards, cur, cur_field = [], None, None
    pending_no = None  # #卡号 先于 #题目 出现时暂存，等开卡再归属

    def _flush():
        nonlocal cur, cur_field
        if cur is None:
            return
        item = {}
        for k, lines in cur.items():
            item[k] = "\n".join(lines).strip()
        cards.append(_hash_item_to_card(item))
        cur, cur_field = None, None

    for line in raw.splitlines():
        s = line.strip()
        if not s:
            # 空行也是换行（2026-12-06 Tristan 定：AI 原文里的回车要保留）：
            # 字段内的空行留下来（拼卡时 join 成 \n\n），前后多余的由
            # _flush 的 .strip() 去掉；#卡号 后的空行（cur_field 为空）
            # 和卡外的空行不留。
            if cur is not None and cur_field is not None:
                cur[cur_field].append("")
            continue
        if s in ("---", "***", "___") or set(s) <= {"-", "*"}:
            continue  # 卡间分隔线
        if s.startswith("**#"):
            continue  # 卡号标题行，如 **#题目2**，不是字段内容
        if is_summary_line(s):
            break  # AI 末尾的总结/统计段：不是卡内容，停止解析，不污染最后一张卡
        key, content = _marker_of(line)
        if key is None and not s.startswith("#"):
            # 裸写卡号：短值、无句内标点才认，避免题干里的“卡号…”被抢
            _m = _BARE_CARD_NO.match(s)
            if _m:
                _v = _m.group(1).strip()
                if _v and _CARD_NO_VALUE.match(_v):
                    key, content = "card_no", _v
        if key is None and s.startswith("#"):
            # markdown 章节标题行（如 ### 第一大题 / ### 第二部分），不是字段
            # 内容，不续写上一字段；“总结/整体情况”段在所有卡之后，停止解析。
            if "总结" in s or "整体情况" in s:
                break
            continue
        if key == "question_text":
            _flush()
            cur, cur_field = {"question_text": [content] if content else []}, "question_text"
            if pending_no:
                cur["card_no"] = [pending_no]
                pending_no = None
        elif key == "card_no":
            # 卡号不是内容字段：后续行不续写进来（cur_field 置空）。#卡号 是
            # 每张卡第一个字段，正常在 #题目 之前出现：当前卡已有卡号时，
            # 新来的卡号属于下一张卡，先暂存；当前卡还没卡号时归属本卡
            # （容忍 AI 把 #卡号 写在 #题目 之后）。
            if cur is None or "card_no" in cur:
                pending_no = content
            else:
                cur.setdefault("card_no", [])
                if content:
                    cur["card_no"].append(content)
            cur_field = None
        elif key is not None:
            if cur is None:
                continue  # #题目 之前出现的字段没有归属，丢掉
            cur.setdefault(key, [])
            if content:
                cur[key].append(content)
            cur_field = key
        elif cur is not None and cur_field is not None:
            cur[cur_field].append(line.rstrip())
    _flush()
    return cards


# 自由文本题号行：行首题号开一道题（2026-12-05 数学 11–15 题实报：AI
# 先写了一段“图片文字与图示信息摘录”再列题，没用 #卡号、JSON 也坏了）。
# 只认行首题号：可选 "- " / "## " 前缀、可选“第”、数字后必须跟 . 、 ． ：
# 之一；"." 后必须有空格（"12.5" 是小数不是题号）；"第 11—15 题"（—
# 不是分隔符）、"第 16 题图"（题后不是分隔符）、"(1) ..."（小题序号在
# 括号里）、"⑩(4)②" 都不认，不误切。
# 数学符号（△ ～ ∠ ° √ π ± × ÷ ² ³ / $ \ { } 等）都在内容里，原样保留。
_FREE_TEXT_HEAD = re.compile(
    r"^[#\-•·*\s]{0,4}(?:第\s*)?(\d{1,3})\s*(?:题\s*)?"
    r"(?:[.]\s+|[、．：:]\s*)(.+)$")


def _parse_free_text_paper(raw):
    """自由文本兜底解析：AI 没按 #卡号 / JSON 回卡片、而是先写摘录再按题号
    列题时，按行首题号切卡（每道只有题干，答案/判对留空，等家长核对补填；
    卡号记题号，方便去重和核对）。只有题干、不要编答案——系统不替 AI 补。
    切不出任何题返回 []（调用方再判整页失败）。"""
    if not raw or not isinstance(raw, str):
        return []
    cards, cur = [], None

    def _flush():
        nonlocal cur
        if cur is None:
            return
        text = "\n".join(cur["lines"]).strip()
        if len(text) >= 2:
            cards.append({"card_no": cur["no"], "question_text": text,
                          "figure_text": "", "student_answer": "",
                          "correct_answer": "", "is_wrong": None,
                          "explanation": "", "topic_knowledge_points": [],
                          "error_reason": "", "knowledge_points": []})
        cur = None

    for line in raw.splitlines():
        s = line.strip()
        if not s:
            # 空行也是换行（2026-12-06 Tristan 定）：题内的空行留下来
            # （拼卡时 join 成 \n\n），前后多余的由 _flush 的 .strip() 去掉。
            if cur is not None:
                cur["lines"].append("")
            continue
        if s in ("---", "***", "___") or set(s) <= {"-", "*"}:
            continue
        if s.startswith(("核对说明", "总结", "整体情况")) or is_summary_line(s):
            break  # 末尾核对/总结段不是题，停止解析
        m = _FREE_TEXT_HEAD.match(s)
        if m:
            _flush()
            cur = {"no": m.group(1), "lines": [m.group(2).strip()]}
        elif cur is not None:
            cur["lines"].append(line.rstrip())
    _flush()
    return cards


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


# 整页识别发给模型的 user 消息（2026-12-05 Tristan 定）：就是他那版原文，
# 一字不改，不加科目/年级后缀、不加任何补充说明。subject/grade 参数保留
# 兼容旧调用，但不再拼进消息——发给 AI 的只有原文 + 原图。
# task_instruction 只有提示词测试（POST /api/prompts/paper/test）会传：
# 家长在设置页改完提示词、还没保存也能直接测，测的那次就发改过的文本
# （一字不改、不加任何补充）；生产录入不传，走默认原文。
def _paper_user_text(subject="", grade="", task_instruction=None):
    if task_instruction and str(task_instruction).strip():
        return str(task_instruction)
    return PAPER_TASK_PROMPT


def _paper_items_from_raw(raw, error_types=None):
    """整页输出 → 规范化卡片（非流式和流式收尾共用）：
    解析顺序（2026-12-05 20:10 Tristan 定：# 关键词是主路，JSON 只作
    fallback，JSON 失败绝不直接判整页失败）：
    # 切字段 → 加粗标题 → JSON → 截断抢救 → 自由文本按题号切；
    全部切不出才抛 LLMError（调用方按识别失败处理）。
    返回 (items, warnings)。去重/卡数核对/截断提示在这里做。"""
    hash_items = _parse_hash_paper(raw)
    if not hash_items:
        hash_items = _parse_bold_paper(raw)
    items = [it for it in (_normalize_recognize_item(x, error_types) for x in hash_items) if it]
    top_warnings = []
    total = len(hash_items)
    truncated = False
    if not items:
        data_json = None
        try:
            data_json = _parse_json(raw)
        except LLMError:
            salvaged = _salvage_questions_array(raw)
            if salvaged:
                data_json = {"questions": salvaged}
                truncated = True
            else:
                # JSON 也坏了：自由文本兜底（2026-12-05 数学卷实报：AI 先写
                # 摘录再列题号），按题号切卡；切不出才判整页失败。
                free_items = _parse_free_text_paper(raw)
                if not free_items:
                    # 全部解析路都空手：错不在 JSON——JSON 只是 # 之后的兜底，
                    # 别再原样抛 _parse_json 的“LLM 返回不是 JSON”（2026-12-06
                    # 整页识别红字实报，前 100 字还是 ''，因为模型根本没回内容）。
                    # 空输出和“有输出但切不出题”是两种情况，分开说。
                    if not (raw or "").strip():
                        raise LLMError("模型没有返回任何内容（输出为空），请点“重试识别”再试一次，不要重新拍")
                    raise LLMError(
                        "AI 返回的内容里没有识别出题目（已试 #卡号、JSON、题号切分）"
                        f"（前 100 字：{raw[:100]!r}），请点“重试识别”或手动填写")
                items = [it for it in (_normalize_recognize_item(x, error_types) for x in free_items) if it]
                top_warnings = [f"AI 未按 #卡号 格式回卡片，已按题号切出 {len(items)} 道，"
                                "仅含题干，答案/判对请家长核对补填"]
        if data_json is not None:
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
            if not items:
                # JSON 解析成功但没出题：再试自由文本兜底
                free_items = _parse_free_text_paper(raw)
                if free_items:
                    items = [it for it in (_normalize_recognize_item(x, error_types) for x in free_items) if it]
                    top_warnings = top_warnings + [
                        f"AI 未按 #卡号 格式回卡片，已按题号切出 {len(items)} 道，"
                        "仅含题干，答案/判对请家长核对补填"]
    # 兜底过滤：题干本身就是总结/统计段的卡不建（解析停规则没拦住的漏网，
    # 如 JSON 里整道 question_text 就是“最终统计：共生成 20 张题卡”）。
    _before = len(items)
    items = [it for it in items if not is_summary_text(it.get("question_text") or "")]
    if len(items) < _before:
        top_warnings = top_warnings + [
            f"已跳过 {_before - len(items)} 道题干为总结/统计段的异常内容，未建卡"]
    # 按 #题目 开卡：AI 回几张建几张，不合卡、不改写（2026-12-05 Tristan 定）；
    # 再按卡号去重纠正卡。
    total = len(items)
    # 同一卡号的纠正卡去重（2026-12-05 11:45 Tristan 定）：以后一张为准、
    # 计数只算一张；无卡号的卡不参与去重。AI 报的卡数是它自己的核对，系统
    # 不另行数题、不告警（2026-12-06 00:46 Tristan 定：AI 说几张就几张）。
    items, _dropped = _dedupe_cards_by_no(items)
    if _dropped:
        total -= _dropped
    if truncated:
        top_warnings = top_warnings + [
            f"整页输出被截断，只认出前 {len(items)} 道，剩下的请分批传或手动补"]
    if total > PAPER_MAX_QUESTIONS:
        top_warnings = top_warnings + [
            f"整页共认出 {total} 道题，只取前 {PAPER_MAX_QUESTIONS} 道"]
    return items[:PAPER_MAX_QUESTIONS], top_warnings


async def _paper_recognize_once(data, mime, cfg, timeout, error_types=None,
                               task_instruction=None):
    """整页识别的一次视觉调用：只发一条 user 消息（Tristan 原文 + 原图，
    2026-12-05 定：不发 system 消息，不拼错因清单、候选知识点、格式约束、
    科目/年级后缀、示例——发给 AI 的只有他那版原文）。
    原图直接传给 AI，不切、不缩、不转、不裁（2026-12-04 23:52 Tristan 定，
    撤掉切条修法）；thinking 走设置（默认不带思考；2026-12-05 20:05
    Tristan 定，设置里可选手写带思考/不带思考）；
    detail 写死 original（DeepSeek：auto 目前等于
    original，写死防以后默认变 low 糊了手写小字；只给 DeepSeek 加，GLM
    不加免得不认这个字段）。
    解析顺序（2026-12-05 20:10 Tristan 定：# 是主路，JSON 只作 fallback）：
    先按 # 切文本（_parse_hash_paper，AI 输出不再保证是干净 JSON）；# 切不
    出题再试 JSON 解析；JSON 截断时抢救已完整的题目对象
    （_salvage_questions_array）；JSON 也坏了再按题号切自由文本
    （_parse_free_text_paper）；全部切不出才按解析失败抛。
    返回 (items, warnings, raw, model_used)。"""
    b64 = base64.b64encode(data).decode()
    user_text = _paper_user_text(task_instruction=task_instruction)
    provider = ((cfg or {}).get("provider") or PROVIDER).lower()
    img_ref = {"url": f"data:{mime};base64,{b64}"}
    if provider == "deepseek":
        img_ref["detail"] = "original"
    messages = [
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
        max_tokens=PAPER_MAX_TOKENS)
    items, top_warnings = _paper_items_from_raw(raw, error_types)
    return items[:PAPER_MAX_QUESTIONS], top_warnings, raw, model_used


async def vision_recognize_paper(image_path, subject="", grade="", config=None,
                                 task_instruction=None, candidate_kps=None, error_types=None):
    """第二个录入接口：整页识别。拿一张整页试卷图，原图直接传给 AI
    （2026-12-04 23:52 Tristan 定：不要处理任何图片，不切、不缩、不转、
    不裁），一次认出里面所有题目，不框题目区域：题目、配图、孩子答案、
    正确答案、批复（正确/做错了/没做）、错因和题目知识点（每题都给）
    都由视觉一次给；不补步骤。同一大题内多个有关联的小题放在一起算一道题；
    无论对错都要建卡。
    发给 AI 的只有 Tristan 的提示词原文（PAPER_TASK_PROMPT，一字不改）+
    原图（2026-12-05 00:46 定）：不发 system 消息，不拼错因清单、候选知识
    点、格式约束、科目/年级后缀、示例；生产录入不传 task_instruction，走
    默认原文。只有提示词测试（POST /api/prompts/paper/test）会显式传
    task_instruction，测的那次就发那段文本（同样一字不改、不加补充）。
    逐题规范化复用
    _normalize_recognize_item（和单题同一套校验）；题干答案双空的题丢掉，
    识别出几道就返回几道，最多 PAPER_MAX_QUESTIONS=50 道，超过在
    recognition_warnings 里明说，不静默截断。
    返回 {"questions": [...], "recognition_warnings": [...], "ai_raw_json": raw,
    "vision_model_used": model}。一道可用题都没有、解析失败、超时/
    限流都抛 LLMError，调用方按识别失败处理（只留一张失败卡，不建空题）。
    解析顺序（2026-12-05 20:10 Tristan 定：# 是主路，JSON 只作 fallback）：
    先按 # 标记切自由文本（_parse_hash_paper，AI 输出不再保证是干净 JSON）；
    # 切不出题再试 JSON 解析；JSON 输出被截断（写一半）时抢救已完整的题目
    对象（见 _salvage_questions_array），能救几道回几道 + 警告，不整页报废；
    JSON 也坏了再按题号切自由文本（_parse_free_text_paper），全部切不出才
    判整页失败。同一卡号出现纠正卡时以后一张为准、计数只算一张（无卡号的
    卡不参与去重）；建卡后拿 AI 自己报的卡数对一遍，对不上记 warning 告警。
    预算走整页那套：PAPER_VISION_TIMEOUT=150 秒、最多 2 个模型、429 只重试
    1 次等 5 秒；输出上限 PAPER_MAX_TOKENS=12000；思考走设置（默认不带思考；
    2026-12-05 20:05 Tristan 定），detail=original。
    流式版见 vision_recognize_paper_stream（同一套提示词和解析，卡一张一张出）。
    candidate_kps / error_types 参数保留兼容调用方：candidate_kps 不进提示词；
    error_types 只用于解析侧的 error_type 校验（错因分类归待判断），不进提示词。
    系统只把 AI 认出来的信息归类进卡，不加工、不判断、不补充、不改写
    （2026-12-04 23:53 Tristan 定分工），缺的留空。"""
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, vision_model = config["base_url"], config["api_key"], config["vision_model"]
    else:
        base_url, api_key, vision_model, _ = _provider_cfg(provider)
    with open(image_path, "rb") as f:
        data = f.read()
    mime = _image_mime(data)
    cfg = config or {"provider": provider, "base_url": base_url, "api_key": api_key,
                     "vision_model": vision_model}
    started = time.monotonic()
    try:
        items, all_warnings, raw, model_used = await _paper_recognize_once(
            data, mime, cfg,
            timeout=PAPER_VISION_TIMEOUT, error_types=error_types,
            task_instruction=task_instruction)
    except Exception:
        _log_prompt_call("paper", cfg.get("vision_model", ""), False)
        raise
    _log_prompt_call("paper", model_used or cfg.get("vision_model", ""), bool(items))
    logger.info("整页识别耗时 %.1fs（模型 %s，原图直传）",
                time.monotonic() - started, model_used)
    if not items:
        raise LLMError("整页识别没有返回可用内容（没有识别出题目）")
    return {"questions": items, "recognition_warnings": all_warnings,
            "ai_raw_json": raw, "vision_model_used": model_used}


# 流式增量切卡：行首的卡开头（#卡号 / #题目，容忍 ##；裸写“卡号 1”也算）。
# #题目知识点 / #题目解析 不是开卡（后面跟 知识/解析 时排除）。
_HASH_CARD_START_RE = re.compile(
    r"^#{1,3}\s*(?:卡号|题目)(?![知识解析])|^卡号\s*[:：]?\s*\S", re.M)


async def vision_recognize_paper_stream(image_path, subject="", grade="", config=None,
                                        task_instruction=None, candidate_kps=None, error_types=None):
    """整页识别流式版（2026-12-05 20:06 Tristan 定：流式回显，卡一张一张出、
    不用等全量）：和 vision_recognize_paper 同一套提示词原文 + 原图直传，
    只改成 stream:true 逐段收；# 卡一完整就 yield ("card", item)，最后
    yield ("done", {"questions": [...全部...], "recognition_warnings": [...],
    "ai_raw_json": raw, "vision_model_used": model})。
    # 之外的格式（加粗标题/JSON/自由文本）流里切不出，收尾时按
    _paper_items_from_raw 全量解析后一次性 yield（不断流、不失败）。
    同一卡号的纠正卡：后一张为准，done 里只计一张（调用方更新已插的行，
    不新建）。一道可用题都没有、超时/限流都抛 LLMError。"""
    provider = ((config or {}).get("provider") or PROVIDER).lower()
    if config:
        base_url, api_key, vision_model = config["base_url"], config["api_key"], config["vision_model"]
    else:
        base_url, api_key, vision_model, _ = _provider_cfg(provider)
    with open(image_path, "rb") as f:
        data = f.read()
    mime = _image_mime(data)
    cfg = config or {"provider": provider, "base_url": base_url, "api_key": api_key,
                     "vision_model": vision_model}
    b64 = base64.b64encode(data).decode()
    img_ref = {"url": f"data:{mime};base64,{b64}"}
    if provider == "deepseek":
        img_ref["detail"] = "original"
    messages = [
        {"role": "user", "content": [
            {"type": "text", "text": _paper_user_text()},
            {"type": "image_url", "image_url": img_ref},
        ]},
    ]
    started = time.monotonic()
    text = ""
    model_used = None
    yielded_raw = 0       # 已按 # 切出的原始卡数（_parse_hash_paper 计数）
    yielded_items = []    # 已 yield 的规范化卡片（纠正卡就地更新，不多占一位）
    seen_no = {}          # card_no -> 在 yielded_items 里的下标（纠正卡更新用）
    try:
        async for kind, payload in _vision_with_fallback_stream(
                messages, cfg, PAPER_VISION_TIMEOUT, max_models=UPLOAD_VISION_MAX_MODELS,
                rate_limit_max_retries=UPLOAD_RATE_LIMIT_MAX_RETRIES,
                rate_limit_backoff=UPLOAD_RATE_LIMIT_BACKOFF,
                rate_limit_max_delay=UPLOAD_RATE_LIMIT_MAX_DELAY,
                max_tokens=PAPER_MAX_TOKENS):
            if kind == "model":
                model_used = payload
                continue
            text += payload
            # 行首开卡标记没收全时不能认：SSE 块边界正好落在 "#题目解析" /
            # "#题目知识点" 里的 "#题目" 后面时（match.end() == len(text)，
            # 下一个字还没到），这行会被误认成新卡开头，上一张卡就被提前
            # yield，#题目解析 / #题目知识点 永远丢了——收尾全量解析按
            # yielded_raw 跳过已 yield 的卡，也补不回来（2026-12-06 实测：
            # 同一份原文非流式 6 张全对，流式 1 字一块时 6 张解析全丢）。
            # 只认后面至少还有一个字的开卡标记，没收全的行等下一块再判，
            # 卡晚出一点，不丢字段。
            starts = [m.start() for m in _HASH_CARD_START_RE.finditer(text)
                      if m.end() < len(text)]
            if len(starts) < 2:
                continue
            settled = text[:starts[-1]]
            parsed = _parse_hash_paper(settled)
            for raw_item in parsed[yielded_raw:]:
                yielded_raw += 1
                item = _normalize_recognize_item(raw_item, error_types)
                if item is None:
                    continue
                no = (item.get("card_no") or "").strip()
                if no and no in seen_no:
                    yielded_items[seen_no[no]] = item
                else:
                    if no:
                        seen_no[no] = len(yielded_items)
                    yielded_items.append(item)
                yield ("card", item)
    except Exception:
        _log_prompt_call("paper", cfg.get("vision_model", ""), False)
        raise
    # 收尾：补最后一张 # 卡；流里一张 # 卡都没切出来时整段走全量解析
    # （加粗标题/JSON/自由文本兜底），和非流式同一套解析。
    if yielded_raw == 0:
        items, warnings = _paper_items_from_raw(text, error_types)
        new_items = items
    else:
        full_parsed = _parse_hash_paper(text)
        new_items = []
        for raw_item in full_parsed[yielded_raw:]:
            yielded_raw += 1
            item = _normalize_recognize_item(raw_item, error_types)
            if item is not None:
                new_items.append(item)
        warnings = []
    for item in new_items:
        no = (item.get("card_no") or "").strip()
        if no and no in seen_no:
            yielded_items[seen_no[no]] = item
        else:
            if no:
                seen_no[no] = len(yielded_items)
            yielded_items.append(item)
        yield ("card", item)
    total = len(yielded_items)
    if yielded_raw:
        if total > PAPER_MAX_QUESTIONS:
            warnings = warnings + [
                f"整页共认出 {total} 道题，只取前 {PAPER_MAX_QUESTIONS} 道"]
    yielded_items = yielded_items[:PAPER_MAX_QUESTIONS]
    _log_prompt_call("paper", model_used or cfg.get("vision_model", ""), bool(yielded_items))
    logger.info("整页识别（流式）耗时 %.1fs（模型 %s，原图直传，出 %d 张）",
                time.monotonic() - started, model_used, len(yielded_items))
    if not yielded_items:
        raise LLMError("整页识别没有返回可用内容（没有识别出题目）")
    yield ("done", {"questions": yielded_items, "recognition_warnings": warnings,
                    "ai_raw_json": text, "vision_model_used": model_used})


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
    "paper": "整页识别",
}
# 2026-12-05 Tristan 定：提示词设置区只留建卡这一套（整页识别，
# 他 2026-12-06 01:16 那版原文），其他环节的提示词不在设置区出现、不给改。
# 注意：TASK_PROMPTS / OUTPUT_FORMATS / build_system_prompt 里其他
# 环节的代码常量还留着——问答、分析、变式、单题识别等功能运行时
# 还在用它们，只是家长在设置页看不到、改不到；以后 Tristan 说
# 再看时再决定那些功能的去留，不要在这里顺手删功能。
TASK_PROMPTS = {
    "vision": VISION_TASK_PROMPT,
    "slice": SLICE_TASK_PROMPT,
    "recognize": RECOGNIZE_TASK_PROMPT,
    "paper": PAPER_TASK_PROMPT,
    "analyze": ANALYZE_TASK_PROMPT,
    "qa": QA_TASK_PROMPT,
}
OUTPUT_FORMAT_VERSION = 1
OUTPUT_FORMATS = {
    "vision": VISION_FORMAT_PROMPT,
    "slice": SLICE_FORMAT_PROMPT,
    "recognize": RECOGNIZE_FORMAT_PROMPT,
    # paper 没有输出格式段（2026-12-05 Tristan 定：整页识别只发他的原文，
    # 不发任何格式约束/示例；空串表示“不发”，build_system_prompt("paper")
    # 会因缺格式段报错——整页识别不再走 build_system_prompt，见
    # vision_recognize_paper；设置页只读展示空格式）。
    "paper": "",
    "analyze": ANALYZE_FORMAT_PROMPT,
    "qa": QA_FORMAT_PROMPT,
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
    recognize / analyze 两个环节的清单属于任务说明段，拼在任务说明
    后面、格式段前面，不写死进格式段；不传用默认清单（只有名字）。
    其他环节忽略。"""
    if task_instruction is not None and task_instruction.strip():
        task = task_instruction.strip()
    else:
        cached, _v = _cached_task(prompt_key)
        task = cached or TASK_PROMPTS.get(prompt_key)
    if prompt_key in ("recognize", "analyze"):
        # 清单属于任务说明段：动态拼在任务说明后面、格式段前面，不写死进
        # 格式段、不存进提示词配置表；分类改了下次调用就跟着变。
        # paper 不在这里：整页识别不发错因清单（2026-12-05 Tristan 定，
        # 只发他的原文，见 vision_recognize_paper）。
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
