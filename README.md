# 错题轻记（cuoti-qingji）

前台照“学霸错题本”绿风格：左侧深绿侧边栏，右侧浅底卡片；首页总览、学科页、错题重练，公式用 KaTeX 渲染。**学科按孩子设**（2026-12-02 Tristan 定：家长设置孩子，每个孩子单独设学科）：学科池 9 科——数学、语文、英语、科学、物理、化学、生物、历史、地理；每个孩子从池子里勾选至少 1 科，新建时默认按年级推荐四科（数学/语文/英语/科学）；侧边栏、学科页、拍照科目选择器都按当前孩子的学科动态生成。拍照提示词只有一句话——“把图片里的每一道题识别出来”（2026-12-02 Tristan 定，照他在 DeepSeek 网页版的用法），第一阶段只做试卷录入员、不当老师，不按科目分。

## 版本

### v0.1.0 · 发布于 2026-12-02
- 新增：拍照录入错题，AI 整理成文本
- 新增：每天 15 分钟复习，按 1、2、4、7、15、30 天排期
- 新增：每道题可问这道题，变式题和每周小结
- 新增：登录界面，第一个注册的是管理员
- 新增：一次上传多张图片，逐张识别、逐张核对，每道题前面打勾，只把勾选的题确认进题库（不勾的不进，仍留草稿）
- 修复：视觉识别失败——视觉调用去掉 `response_format`（很多视觉模型不支持，会 400），超时放宽到 60 秒，上传压缩时按 EXIF 转正（横拍的照片不再横着发给模型），测试连接同时测文本和视觉（视觉用 64x64 纯色小图探针，1x1 会被 GLM 报 400/1210），识别失败时核对卡上显示服务端真实报错
- 修复：GLM 限流 429——`_call()` 遇 429 按 retry-after 等（没有就按 5/10/20 秒指数退避），最多重试 3 次；多图上传每张之间歇 2 秒再发下一张；视觉用图再压到最长边 1600px、JPEG 80；429 时核对卡写清“等一两分钟再点重试识别，不要连点”，并加“重试识别”按钮（用已存原图再识别，不用重新上传）
- 修复：视觉 429 是模型级共享配额饱和（连 1x1 探针都 429）——视觉走兜底链：glm-5.3-flash → glm-4.6v-flash → glm-4v-flash → glm-4.1v-thinking-flash，只有 429 才换模型、每个模型最多 1 次、总耗时不超 60 秒；报错带 GLM 的 code/message（如 1302 限流、1305 过载、1113 余额不足）；设置页可填“视觉备用模型”，留空=默认链、填了只用填的那个；测试连接视觉也走兜底链并报实际用到的模型
- 修复：测试连接点了没反应——按钮一禁用就没任何变化、测试要等几十秒：点下立刻在页面写“正在测试…（最多约 30 秒）”、按钮改成“测试中…”，测完恢复；失败也写页面上，不只靠 alert；整轮封顶 30 秒（文本一半预算、视觉拿剩下），前端再兜一道 40 秒超时；探针图从 1x1 换成 64x64 纯色 PNG（GLM 不认 1x1，报 400/1210 图片格式错误）；文本 429 1305 是 GLM 高峰过载，等一等再试，不用改代码
- 改：视觉默认模型换成 glm-5.3-flash（Tristan 账号里有【新用户专享】1500 万 GLM-5.3-Flash 资源包，赠送、生效中，付费档不像免费 glm-4.6v-flash 高峰 429）；兜底链首位也是它：glm-5.3-flash → glm-4.6v-flash → glm-4v-flash → glm-4.1v-thinking-flash；文本模型仍是 glm-4.7-flash 免费不变
- 修复：上传 HTTP 504 超时——上传/重识视觉总耗时封顶 55 秒（proxy_read_timeout 务必 90 秒，60 秒默认值只剩 5 秒余量），兜底最多试 2 个模型（主模型 + 第一个备用），429 同一模型只重试 1 次、只等 5 秒；超时直接留草稿，核对卡写“识别超时，请点重试识别，不要重新拍”；前端 504 时写清“服务器等太久了（504），请点重试识别，不要重新拍”；反代 proxy_read_timeout 建议 90 秒（见 docs/release.md）
- 提速：视觉识别慢——慢在模型逐 token 生成长 JSON（一页最多 10 道题×11 个字段加完整步骤），不是图片上传（Tristan 实测一张图只有 302K，压缩尺寸 1600px 不再往下压）；提示词从 1122 字精简到约 840 字、步骤最多 3 步、知识点最多 2 个，输出上限 max_tokens=4096，上传总预算 45 秒放宽到 55 秒
- 第一阶段只录题目 + 孩子答案（2026-12-02 Tristan 定）：视觉提示词只录两样，每道题 3 个字段（question_text、student_answer、is_wrong）；题干只认印的字（含印的拼音），手写不进题干；孩子答案原样录（含手写拼音），认不准写空；正确答案、知识点、步骤第一阶段不输出，后端补空，确认进题库时再补答案
- 第二阶段每道题单独 AI 分析（2026-12-02 Tristan 定，ChatGPT 评审 https://chatgpt.com/c/6b1030ff-82b0-83ea-bd3a-965c76a59d48 后定）：第一阶段只做试卷录入员、不当老师；第二阶段用另一套提示词 ANALYZE_SYSTEM_PROMPT（文本模型，不传图）对每道题单独分析，分析出正确答案、错因、知识点、正确步骤（最多 3 步），异步补到这道题上，不阻塞第一阶段的草稿展示；只补空字段，人工已填的不覆盖；分析失败字段留空后补、不丢题；分析出答案后重算 is_wrong。P0：DeepSeek deepseek-flash 默认开思考模式（强度 high）可能是慢的主因，单题视觉调用关思考（extra_body thinking disabled，只对 DeepSeek，GLM 不受影响），上线前先对比关思考前后的准确率；整页识别也走思考设置（默认不带思考，2026-12-05 20:05 Tristan 定：设置里可选手写带思考/不带思考，整页和单题都走它；上线前先对比关思考前后的准确率）；max_tokens 先测 3000；耗时分段（整轮耗时、解析耗时）和 token 数记日志（首 token 要流式才能量，非流式不记）；图片不盲目压（302K 已很小，detail 不切 low，免得糊手写小字）
- 错解原样录下来（2026-12-02 Tristan 补）：每道题必须把孩子手写的错误答案原样录下来（student_answer），和正确答案并列，以后复习时对照看为什么错；核对卡、编辑卡、解析卡、复习页上错解和正确答案并排显示（`.ans-pair` 两列，手机上也保持两列），不要只显示正确答案
- 新增：一张试卷认多道题——视觉返回 questions 数组，一张图最多建 10 道题（共用同一张原图，每道都有“录入这道题”勾选）；认不准的字段写空或标 [?] 不猜；旧单题格式仍兼容
- 改：整页试卷录入上限 10 道→50 道（2026-12-03 Tristan 定，网页版 DeepSeek 一张试卷几十道都能认）：视觉只做轻识别（题目+答案+对错+题目配图区域），错因/知识点/步骤由后台 Worker 文本分析逐题另补；超 50 道只取前 50 道并明说，不静默截断；输出被截断时抢救已完整的题；总预算 150 秒、反代 proxy_read_timeout 同步放宽到 180 秒；识别出的题不存整页图作原图（original_image 留空、卡片不显示整页图，核对靠文本），题目自己的配图按 AI 给的区域从整页图截出来存配图，没有配图/截不出来就不建图
- 改：整页录入走异步（2026-12-04 修 iPhone 上传 Load failed）：整页识别最长 150 秒，同步等结果时手机浏览器 60 秒没收到数据就断连（Safari 报 Load failed）、反代默认 60 秒也断；改成 POST /api/questions/paper-entry-async 只收图、落盘、查重、建 paper_jobs 任务秒回 job_id，Worker 在后台认，前端每 3 秒轮询 paper-entry-status，认完自动出现；失败时 Worker 只留一张 failed 卡，卡上可重试识别；同步 paper-entry 口子保留（桌面端/测试/兼容）
- 改：整页识别流式回显 + 思考选项（2026-12-05 20:05/20:06 Tristan 定）：设置 → LLM 里加“识别时思考”选项（不带思考默认、带思考），整页和单题识别都走它；Worker 走流式（stream:true），# 卡一完整就插草稿、回写任务进度，前端轮询时逐张出卡并提示“卡片还在生成中，已出 X 张，请稍等，不要离开页面”，全部生成完提示消失、显示完整总览；流建不起来时退回非流式全量识别
- 改：整页解析 # 优先、JSON 只作 fallback（2026-12-05 20:10 Tristan 定，数学 11–15 题实报）：AI 没按 #卡号 回卡片时系统以前走 JSON 解析失败就整页失败；现在按 # 切字段 → 加粗标题 → JSON → 截断抢救 → 自由文本按题号切，全部切不出才判失败；"## 卡号" 这种 markdown 二级标题写法也认；数学符号（△ ～ ∠ ° √ π ± × ÷ ² ³）、分数（(√5−1)/2、LaTeX $\frac{\sqrt{5}-1}{2}$）在解析、建卡、展示、入库、重做对照、编辑里都原样保留，KaTeX 只渲染 $...$ 里的公式、失败时留原文不丢字
- 改：配图可人工补（2026-12-03 Tristan 定）：AI 没截出配图时，题卡上有“补充配图”（自己传一张截图）和“框选配图”（展开整页图/原图拖框、后端裁剪保存为配图）两个入口；已有配图的传图/框选都会替换成新的，只留一张
- 改：移动端拍照录入（2026-12-03 Tristan 定）：录入入口多一个“拍照录入”按钮，只在移动端（粗指针）显示，点开直接调手机后置相机；拍完选这是单题还是整页试卷，再走对应接口（单题直接录入/整页试卷录入）；桌面端没有这个按钮，上传文件入口不变
- 改：识别范围改成所有题目（2026-12-02 Tristan 定）——以前只认做错的题，现在图上所有题目都认，全对/做错/没做都进结果，每道带 is_wrong（做错了 true，全对/没做 false，存 questions.is_wrong 列，老库自动加列、默认 1）；草稿卡上做错的默认勾选、全对/没做的默认不勾选，卡上标明“做错了”或“全对/没做”，底部只确认勾选的题，未勾选的留在草稿里；模型没回 is_wrong 默认 true（第一阶段没有正确答案，推断不了是否做错，默认当错题进待审校）
- 修复：空题——识别失败/超时/一道都没认出来时不建空题，只在前端显示失败卡写清原因（失败卡上可手动录入，题目+正确答案必填才建草稿）；重识一道有效题都没认出来时不动原题文本，只标失败；设置页加“一键清理空题”，删掉题目为空的草稿/失败题（已确认的不动），各列表也不再显示空题；“本周新增”只算有题干的真题
- 修复：待审校计数/筛选——页头“共 N 条待审校”就取本次渲染的同一份数组，不再另算；待审校学科筛选跟随导航当前学科，不再留单独下拉；切孩子档案时待审校页正开着也重载，不再显示上一个孩子的卡
- 修复：切孩子档案后学科内容不跟着切换——以前 loadAll 只重载首页（另补了待审校），停在学科页/重练/分析/变式/计划页时还是旧孩子的数据；现在切档案后按当前所在页重载（学科页走 showSubject：标题、统计、错题列表按新档案 + 当前学科重拉），新孩子没有当前学科时自动切到该孩子第一科；同时清掉上个孩子的在练轮次、编辑卡和未确认草稿，避免错档案确认
- 学科入口全站只留一处：顶部导航里的学科切换；学科页/首页/工具区各页标题旁与筛选区的重复学科下拉全部去掉（待审校页的 `#reviewq-subject` 已删，筛选改成跟随 `curSubject`）
- 修复：上传失败卡上没有“重试识别”——一道都没认出来时后端不建空题、失败卡只有手动录入，重试按钮只在有 id 的草稿卡上才有；现在失败卡上直接有“重试识别”按钮，点它用前端暂存的原图 File 再调一次上传，不用重新拍，成功则失败卡换成草稿卡、仍失败只改卡上原因、按钮还在；504 失败也一样能点（极小概率服务端第一次请求事后落了草稿导致重复，确认时只勾一道即可）
- 修复：“＋ 添加错题”只在学科页出现——顶栏只有一个全局按钮，所有页面共用，工具区/家长区/首页右上角都看得到；现在按钮初始隐藏，`showSubject()` 显示、`show()`（首页/工具区/家长区）隐藏，学科页是唯一入口
- 修复：手写字被当成题干（2026-12-02 Tristan 纠正）——以前提示词要求字段必须填，AI 为了填满 question_text，把孩子手写的字当题干认进去了；现在提示词明确“题干只认印的字，手写只进答案：题干只认试卷上印的字，孩子手写的字只进 student_answer，绝不能把手写字当题干；题干认不准就写空，不要拿手写字凑”，question_text 允许为空（题干和答案双空才是真空题）；空题干但答案在的草稿保留、等人工补题干，确认进题库时才要求题干必填，重识回来的空题干不覆盖原有题干，一键清理只删双空的真空草稿；识别完成后页面上不再显示原图（草稿卡里的 `<img>` 已删，全站无一处贴图），只显示已识别的题目文本，原图只留作附件存库；第二阶段（补步骤、变式、问答）本来就只用已识别文本、不传图，全站只有第一阶段识别和测试连接探针能发图
- 新增：PDF/Word 也能导入（2026-12-03）——上传支持 .pdf/.docx（.doc 不支持，提示转 .docx）；PDF 用 PyMuPDF 按页转图走同一视觉识别（最多 10 页、超页提示），Word 用 python-docx 按题号切题（没题号整篇算一道、最多 30 块，不调视觉）；三路共用同一识别管线、同一草稿卡、同一确认流程；依赖加 PyMuPDF>=1.24、python-docx>=1.1
- 新增：确认两层 + 判重——识别确认（核对题干/答案）→ 收录确认（勾选进题库），建草稿时就建分析任务（有题干或孩子答案都建，Worker 异步跑、只补空字段，确认时正确答案已预填、只核对改错，确认后不再重复建）；confirm 时按题干查重（去空白/标点后相同或前 30 字相同算重复），命中只提示、不自动删/合并，重复记录记 question_relations
- 新增：AI 后台任务队列——ai_tasks 持久化队列 + 单进程内轻量 Worker（启动时跑、5 秒轮询）；分析只传题目+孩子答案+家长确认答案（文本模型、不传图），只做错因+知识点+步骤（正确答案第一阶段已给），只补空字段、人工已填不覆盖，失败有限重试 3 次，空结果也算失败；启动时把超时 10 分钟的 processing 任务放回 pending；GET /api/analysis/tasks、POST /api/analysis/{id}/retry
- 新增：分类第一期——学科（必选）+ 标准知识点（1 主最多 2 辅）+ 主错因（7 类固定：概念不清、知识遗忘、方法错误、审题错误、计算错误、表达错误、粗心失误，加待判断；可选一个次错因）；第二阶段分析时后端按年级+学科筛候选知识点名给 AI 选，AI 不能编新 ID，后端按名/别名映射并校验适用年级；匹配状态 matched/pending/unmatched，未匹配保留自由文字、允许自定义，仍算分析成功；人工改的分类优先，重新分析不覆盖；错题库按知识点/错因/匹配状态筛选；标准知识点库先内置 35 点种子（九个学科常用知识点），453 点子集导入是第三期（2026-12-04 已导：数学 124 + 语文 146 + 英语语法/词汇 66 + 科学 48，含先修闭包向上 2 层，共 634 点、906 条先修边；语文课文式点按 domain 聚合为 4 组；AI 候选名带 external_id 编号，匹配先认编号、认不上标待归类）；来源许可和数据版本记在 /api/knowledge-points/library/meta
- 新增：提示词两段式——每环节提示词分任务说明（家长可改，存 ai_prompt_configs 表 + ai_prompt_history 历史表，版本号+1）+ 输出格式（固定只读，代码常量 OUTPUT_FORMATS，调用时统一 build_system_prompt 拼接）；正文一字不动；格式部分前端不可改、后端不接受前端传来的格式覆盖；保存即生效（内存缓存）、恢复默认也产生新版本、试运行验 JSON 不每次调 AI；AI 调用日志只记环节/版本/模型/结果，不存完整提示词
- 数据库：questions 加生命周期字段（collection_status/analysis_status/review_status/consecutive_wrong/total_review_count/last_review_at/mastered_at/archived_at/deleted_at/difficult 等，老库自动加列）；reviews 加 session_id/stage_before/stage_after/hint_used/independent_correct；新表 ai_tasks、question_relations、review_sessions、ai_prompt_configs、ai_prompt_history、knowledge_points、question_knowledge_points、student_knowledge_stats、student_knowledge_summaries；删除改软删（只管理员，回收站可恢复/彻底删）
- 最小可用线（2026-12-03 Tristan 定）：本次验收范围是导入（拍照/PDF/Word）→ 确认（两层+判重）→ 分析（逐题+知识点匹配+错因分类）→ 进错题库 → 每天复习（现有 /api/today + /api/reviews，15 分钟封顶、艾宾浩斯 1/2/4/7/15/30 天推进）；复习场次控制等新引擎表和接口已建好留作基础，验收时不算在内；变式验证接入掌握、知识点总结生成、薄弱 Top 10、打印、菜单重排、流程说明、知识图谱 453 点导入都留后面，等导入线验收通过再开工
- 改：题目录入分原始图和干净文本两轨（2026-12-03 Tristan 定，取代上面“共用同一张原图”和“页面上不再显示原图”两处）——上传的整张图只是临时输入，识别时模型同时回每道题在图里的区域 bbox，后端按区域裁剪、一题一张切片存为该题的原始图（只含这一道题，含孩子解答）；模型没给坐标时不拿整张图凑数，标“待人工切题”，整张图暂存为切题源，家长/Muse 在审核页框选区域裁剪（借鉴 ZhiTi 框选切题）后才能过审，切完源图没人用就删掉；干净文本只认印的字（题干+选项+配图），手写答案/批注/涂改一律不进文本，填空括号里被填上手写答案的还原成空括号；题目本身的配图（图/表/公式图）按 figure_bbox 另裁一张存 figure_images，和原图分开；Word 内嵌图直接当题目配图；重做时孩子只看干净题目（文字+选项+原配图），原图只在家长核对、AI 分析复核时点“看原图”展开看；识别提示词按 ChatGPT 方案改到 739 字（bbox 区域状态 + 答案状态说明，400 字放不下），识别/分析各用各的 prompt_key，两段式不变；代码默认变了时，没被家长改过的提示词行跟进新默认（版本+1、记历史），家长改过的不动
- 新增：切片原图摆正（2026-12-03 Tristan 定：“转正”是指图片方向摆正，方便后期阅读）——保存切片时先按 EXIF 方向自动摆正；微信等渠道常抹掉 EXIF，没 EXIF 的图用视觉模型给的顶层 image_rotation（顺时针转多少度文字才摆正，0/90/180/270）摆正，整张图先按模型方向转正、再按摆正后的 bbox 裁切片（裁剪加 3% 留白、坐标限制在图内）；两个都没给的标“方向待确认”（orientation_status='unknown'），审核页显示；审核页每张原图（切片和待切的整张暂存图）都有左转/右转 90° 按钮（POST /api/questions/{id}/rotate），只动图片文件，不动文本、不动审核状态，转完记 'confirmed'；重识别时模型给了方向也把已有切片转正；干净文本不受方向影响
- 新增：题目录入两道审核关卡（2026-12-03 Tristan 定）——Muse 审核 + 家长审核，两道都通过才正式收录（collection_status 置 collected）、进复习；任一道没过留在待审校，队列里标“待两道审核 / 待 Muse 审核 / 待家长审核”；Muse 审核走 POST /api/admin/review/{id}/muse（approve/fix/reject），家长审核走现有确认流程；两道审核发现问题都能直接改文本（题干、答案、选项、知识点、错因、判题），改完以最后一次修改为准，重分析不覆盖人工改过的内容（只补空字段，错因/知识点改过记 manual）；没切题的过不了审；已收录的老题两道都算通过
- 底线：原始图片永久保留（2026-12-03 Tristan 定）——审核改的只是文本，原图不改、不删、不覆盖；编辑、重识别、确认、审核都不动 original_image 和附件；整张上传图是临时输入，切完即删，只有待切题的源图暂存到切完为止
- 新增：题库批量删除（2026-12-03 Tristan 定）——学科页（题库）每道题前有勾选框，正式、草稿、待审核、待人工切题、识别失败都能勾；顶部全选 + “批量删除（n 道）”按钮，删除前确认一次，写清删几道、含哪些状态；走单删同一逻辑：POST /api/questions/batch-delete，同一事务软删进回收站、可恢复，仅管理员能删（普通用户 403）；任一道不存在/已删就整批拒绝、一道都不删；统计口径本次不动
- 新增：科学 3.3 声音试卷做回归测试——真图存 tests/fixtures/science-sound-2.jpg（1170x2080，横拍 90°、EXIF 方向却是 1，EXIF 帮不上忙）；2026-12-04 Tristan 批进公开库的三张样本图（语文 yuwen-paper-sample.jpg 1170x1375、科学 science-sound-1.jpg / science-sound-2.jpg 各 1170x2080）逐张核过干净：姓名/学号栏是空的，没有填过的姓名、学号、分数，只有手写答案；旧的 tests/fixtures/yuwen-unit1-test.jpg（带孩子班级/学号/姓名/分数）和 yuwen-unit1-local.jpg 已删，硬依赖旧图的测试全改用新三张图
- 改：题目录入分两步，第一步只切题建卡（2026-12-03 Tristan 定，第二步先不做）——上传先调切题视觉（prompt_key `slice`，只框区域、不识别文字，bbox 0～1000 `[x1,y1,x2,y2]`，失败不拿整张图兜底），按 bbox 裁剪、一题一张卡片，卡片里只有切片图、文本全空；卡片数 = 切出的题数，重叠 bbox 去重、同一张图重复上传不重复建卡（提示“已经切过卡片了”）；没切出来的不建空卡，只写“有 N 道没切出来”+ 待人工切题，人工框选切好后走 `POST /api/questions/crop-new` 出卡片；不自动摆正——上传前用户自己把图转正（入口、草稿卡、待切提示里都有这句），只留 EXIF 转正老逻辑 + 审核页手动旋转按钮；切题提示词也在设置页“提示词设置”里可改（任务说明可改、格式固定只读，走同一个 `ai_prompt_configs` / `build_system_prompt`）；切片图在卡片里直接显示（“看原图”折叠已删），手机端按卡宽自适应，加载失败显示“图加载失败，可重试”；老数据回填：整张图当单题图的老行标待人工切题、原图区不再显示整张图；分析任务改回顾录确认时建（上传/手动录入不再提前建）
- 修复：重复上传全去重时上传接口 500——`_save_draft_rows` 返回空时 `**ds[0]` 越界，改成回“已经切过卡片了”+ duplicates 计数，不建卡
- 测试图：tests/fixtures/ 三张公开样本（2026-12-04 Tristan 批进公开库）：语文 yuwen-paper-sample.jpg、科学 science-sound-1.jpg、science-sound-2.jpg；整页识别原图直传（2026-12-04 23:52 Tristan 定：不切条、不做任何图片处理），新版提示词回归 tests/test_paper_prompt_align.py
- 测试：283 项全过（旧 279，方向测试删 5、切题新测 9）
- 改：重复上传允许（2026-12-05 Tristan 定：重复只提醒、不拦截、不合并）——整页/单题/切题三路上传同一张图都照常建卡，查重拦截分支已拆；重复数只在总览里由 duplicate-check 另算（“X 道在题库内有相同题目”）
- 新增：错题重做可选本次做几道（2026-12-05 Tristan 定）——重做开始前（选孩子/选科目/随机做那一步）选本次做 5 / 10 / 20 道或全部到期题（默认全部），做到选的数量就停，做完显示已完成 X 道、还剩 Y 道；只限本次的数量，不是每日上限，做完再开始还能继续做


版本号同步：`APP_VERSION` + `RELEASE_DATE`（app.py，升版本时只改这两处）/ README 本节 / `/api/health` 的 `version` + `released_at` 字段；前端页脚和设置页从 `/api/health` 读，不写死在页面里。

## 推前检查（每次改提示词相关代码、每次推之前都要重新核对一遍）
- 整页识别发给 AI 的 prompt 只有 Tristan 原文：`tests/test_paper_prompt_align.py` 里的回归测试每次跑都会断言（system + user 消息拼起来 == `llm.py` 里的 `PAPER_TASK_PROMPT`，错因清单、候选知识点、格式约束、科目/年级后缀、示例，有任何附加文字测试就挂）。
- 上传图片用原图：前端传、后端存、发给 AI 的都是原图字节（不压缩、不裁剪、不切条），见 `tests/test_no_compress.py` 和 `tests/test_paper_prompt_align.py` 里的原图直传断言。
- 录入入口只留两个：上传图片、拍照，都是先预览、确认后才识别，都能取消（见 `tests/test_add_button.py`）。

## 启动

```bash
cd ~/workspace/wrong-question-system
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8100
# 打开 http://127.0.0.1:8100/
```

无真 Key 也能跑：LLM 失败时上传不建空题，只显示失败原因，失败卡上可手动录入（题目+正确答案必填才建草稿）；复习、查看都不受影响。

## 登录（2026-12-02 Tristan 定：第一个注册的是管理员）

首次打开直接跳登录页（`/login`）。还没有账号时登录页显示注册入口，
第一个注册的用户自动成为管理员；注册后入口关闭，新账号由管理员在
系统设置 → 用户管理里创建。

孩子账号（2026-12-13 Tristan 定）：用户管理建账号时可绑定孩子档案，
绑了就是孩子账号——只能看自己的东西，进不了录入、编辑、删除、设置和
用户管理。孩子登录后的界面和 Muse 错题空间一模一样（2026-12-13 定）：
六菜单总览（统计卡+学科分布）/已录入错题（按学科筛选、卡片展开、图片
点击看原图放大）/复习（按学科分组待复习）/错因与知识点（按学科分组）/
题库（学科→知识点变式选择题、选项每轮打乱、立即批题讲正确用法与错因
分析、只练错题、得分入库）/知识库（按学科建库：核心概念/词汇、规则与
方法、易错区分），当前板块持久化不自动跳转。知识库/题库内容从彤彤/灿灿
空间迁移（彤彤知识库英语 36/数学 25/物理 12、题库 76 道；灿灿知识库
数学 16/语文 12、题库 37 道），存 `child_knowledge_library` /
`child_quiz_items` 按档案区分，`seed_child_space.json` 幂等种子导入
（INSERT OR IGNORE，不覆盖已有内容与练习记录）；错题/统计/复习用库里
孩子自己的数据。家长界面不变（另加「单词库」菜单）。
英语单词库（2026-12-13 Tristan 定）：2024 人教新版七/八/九年级全册
词表（七上 10 单元 327 词、七下 8 单元 459 词、八上 8 单元 530 词、
八下 8 单元 593 词、九上 8 单元 470 词、九下 5 单元 248 词，共 2627
词条；公开词表 flyabc.fun/words 逐单元核对、另一来源交叉核对，只取
单词/短语、音标、词性、中文释义、单元），存 `english_words` 表，
`seed_english_words_g7/g8/g9.json` 幂等种子导入。孩子端知识库-英语下
「单词库」区按年级→册→单元切换、搜索跨年级，她错过的词自动标
「错过」（与英语错题卡答案词匹配，原形/变形都算）；小学孩子暂空
待积累、不塞初中词。英语题库题里点英文单词/短语弹中文释义（优先
查单词库，常用词兜底），点词不触发选项选择。
不绑定的家长账号看全部、权限不变。预置两个孩子账号：用户名「彤彤」
初始密码 tong 绑档案 1、「灿灿」初始密码 can 绑档案 2，部署重启后自动
补建（幂等：账号已存在不覆盖，孩子改过的密码不会被重置）。孩子账号
首次登录强制改密码（新密码至少 6 位），改完才能进。

- 密码只存 PBKDF2 哈希（标准库，不引新依赖），不存明文。
- 登录态是服务端 sessions 表 + HttpOnly Cookie（7 天），登出即删会话；
  账号停用即吊销全部会话。不用 JWT。
- 未登录调接口一律 401，前台自动跳登录页；`/api/health` 不用登录。
- 权限：家长账号（未绑定档案）权限一致——看/改/删错题、改孩子档案/学科、改系统设置、复习、上传、问答、添加新用户、改密码都能做；孩子账号（绑定档案）按上段隔离，只看自己。角色字段（admin/user）只作标识，权限区分看是否绑定档案。
- 老库兼容：无 users 表的旧库启动时自动建表，旧错题/档案不动，
  首次打开提示注册管理员。

## 系统设置（Key 的填法，2026-12-02 Tristan 定）

Key 由家长在侧边栏「系统设置」里自己填，不在聊天里发、不进代码、
不改环境变量文件。设置页可填：LLM 提供商（glm/deepseek）、GLM Key、
DeepSeek Key、视觉/文本模型名（默认已填好，只改 Key 就能用）、测试连接。
Key 加密（Fernet）存服务端 `settings` 表，加密密钥存本地文件
`settings_secret.key`（600 权限，首次启动自动生成，备份要连它一起拷，
否则已存 Key 解不开）；前端只显示掩码（****后4位），接口永不返回完整
Key，日志不打 Key。环境变量只作本地开发后备，设置页的值优先。

## 环境变量（本地开发后备；生产用设置页）

| 变量 | 说明 | 默认 |
|---|---|---|
| `LLM_PROVIDER` | `glm` / `deepseek` | `glm` |
| `GLM_API_KEY` | 智谱 Key（open.bigmodel.cn） | — |
| `GLM_BASE_URL` | | `https://open.bigmodel.cn/api/paas/v4` |
| `GLM_VISION_MODEL` | | `glm-5.3-flash` |
| `GLM_VISION_FALLBACK_MODEL` | 视觉备用模型（可选，留空=默认兜底链） | — |
| `GLM_TEXT_MODEL` | | `glm-4.7-flash` |
| `DEEPSEEK_API_KEY` | DeepSeek Key | — |
| `DEEPSEEK_BASE_URL` | | `https://api.deepseek.com/v1` |
| `DEEPSEEK_VISION_MODEL` | | `deepseek-flash` |
| `DEEPSEEK_TEXT_MODEL` | | `deepseek-chat` |
| `LLM_TIMEOUT` | 文本超时（秒），重试 1 次 | `40` |
| `LLM_VISION_TIMEOUT` | 视觉超时（秒），看图更慢 | `60` |
| `WQ_DB` | SQLite 路径 | `./wrong_questions.db` |

## 接口

- `GET /api/auth/status`（是否已有账号，公开）/ `POST /api/auth/register`（仅首个注册开放）/ `POST /api/auth/login` / `POST /api/auth/logout` / `GET /api/auth/me`
- `GET /api/admin/users` / `POST /api/admin/users` / `PUT /api/admin/users/{id}`（管用户：建账号、改密码、停用、改角色；任何登录账号都能用）
- `GET /api/profiles` / `POST /api/profiles` / `PUT /api/profiles/{id}` / `DELETE /api/profiles/{id}`（孩子管理：新建时名字/年级/学科/上限，学科默认按年级推荐四科；停用/启用；删除默认只停用档案、错题保留可再启用，`?delete_questions=true` 才连错题一起彻底删；至少保留一个启用的孩子档案；`GET /api/profiles?include_inactive=1` 登录用户可见停用的）
- `GET /api/settings`（只返回掩码）/ `PUT /api/settings` / `POST /api/settings/test`（文本+视觉都测，只返回通/不通，不回显 Key；视觉用 64x64 纯色小图探针）
- `GET /api/subjects?profile=`（该孩子自己的学科列表；不传 profile 返回 9 科池，供设置页勾选）/ `GET /api/stats?profile=`（总数/已掌握/掌握率/连续天数/本周复习/按科分组 by_subject，按该孩子学科分组）
- `POST /api/questions/upload`（form: profile, subject, file；只产 draft/failed，科目不在该孩子学科里返回 400，不静默归为数学；后端一次一张，前端可一次选多张逐张调，每张之间歇 2 秒防 GLM 限流，逐张核对、逐题勾选，只确认勾选的题；一张图可认出多道题，最多 10 道，共用同一张原图；识别失败/一道都没认出来时不建空题，只回 questions=[] + 失败原因）
- `POST /api/questions/manual`（JSON: profile, subject, question_text 必填，student_answer/correct_answer 等可选；手动录入建一条有题干的草稿，空题目 400）
- `POST /api/questions/cleanup-empty-drafts?profile=`（一键清理该档案下题目为空的草稿/失败题，已确认的不动，返回删掉的数量）
- `POST /api/questions/{id}/re-recognize?profile=`（重试识别：用已存原图再调一次视觉，不用重新上传；失败也返回 200 + failed，429 时警告写清等一两分钟再点重试；一道有效题都没认出来时不动原题文本）
- `POST /api/questions/{id}/confirm?profile=`（题目+正确答案必填）
- `GET /api/today?profile=`（不限量不限时，到期题全返回）
- `POST /api/reviews`（idempotency_key 防重复）
- `GET /api/questions?profile=&subject=&status=` / `GET /api/questions/{id}` / `PUT /api/questions/{id}` / `DELETE /api/questions/{id}`
- `POST /api/questions/{id}/ask` / `GET /api/questions/{id}/qa`
- `GET /api/admin/review-queue?profile=&subject=`（待审校：needs_review / 识别失败 / AI 推测错因的草稿题；家长与 Muse 后台同一处看；空题不进队列）/ `POST /api/admin/review/{id}`（通过并进复习 + 留审校日志 admin_reviews）
- `GET /api/weekly?profile=&week=`（每周小结：新增/复习数/做对率/薄弱 Top3/连续天数，只读；新增只算有题干的真题）
- `GET /api/weak-points?profile=` / `GET /api/health`（含 DB、uploads、密钥文件存在性）
- `GET /api/assistant/wrong-question-context` / `POST /api/assistant/wrong-questions`（Kristen 批卷错题输入口，见下节）

## Kristen 批卷录入口

以后由 Kristen 批试卷、只录错题时，走专门的结构化批量 API，不走图片识别流程。两个接口都必须登录（沿用现有 Cookie 登录态）：

1. 先查上下文，确认孩子、学科和当前错因分类：

```bash
curl -b cookies.txt 'http://127.0.0.1:8100/api/assistant/wrong-question-context?profile_id=2&subject=数学'
```

返回可用孩子 `profiles`（`id/name/grade/subjects`）、当前错因分类 `error_types`、难度可选值、提交说明、完整示例，以及该孩子年级 + 学科下可对接的标准库知识点候选 `knowledge_point_candidates`（每项含 `id/name/external_id/domain/aliases`）。不带参数时按第一个孩子及其第一门学科给候选；批卷时应带上本次的 `profile_id` 和 `subject`。

2. 再批量提交错题（一次 1–50 道）。有图片时优先用 multipart，这样整张试卷图不用转成 base64 塞进对话上下文：`payload` 字段放 JSON，每个图片文件字段名就是 payload 里引用的 `attachment_key`。

```bash
curl -b cookies.txt \
  -F 'payload=@wrong-questions.json;type=application/json' \
  -F 'source-1=@paper.jpg;type=image/jpeg' \
  -F 'figure-1=@figure.png;type=image/png' \
  -X POST http://127.0.0.1:8100/api/assistant/wrong-questions
```

浏览器里调用时同样用 `FormData`：`form.append('payload', JSON.stringify(payload))`，再 `form.append('source-1', paperFile)`、`form.append('figure-1', figureFile)`；文件字段名必须和 payload 里的 `attachment_key` 一致。批次级整页/整卷图放 `source_images`，题目配图、几何图、图表、孩子作答局部图放每题的 `figure_images`。

没有图片或图片很小时也可继续用 JSON；图片对象内嵌 `data_base64` 或 `data_url`：

```bash
curl -b cookies.txt -H 'Content-Type: application/json' \
  -X POST http://127.0.0.1:8100/api/assistant/wrong-questions \
  --data @wrong-questions.json
```

完整 JSON 示例：

```json
{
  "profile_id": 2,
  "subject": "数学",
  "source_title": "四年级数学单元卷",
  "source_date": "2026-12-13",
  "request_id": "kristen-2026-12-13-math-001",
  "confirm": false,
  "source_images": [
    {"attachment_key": "source-1", "filename": "paper.jpg", "content_type": "image/jpeg"}
  ],
  "questions": [
    {
      "card_no": "1",
      "question_no": "5",
      "question_text": "北京到青岛全程 653 千米……第二段路程的速度是多少？",
      "options": ["①②③", "①②③④", "①③⑤", "①②⑤"],
      "figure_text": "",
      "figure_images": [
        {"attachment_key": "figure-1", "filename": "figure.png", "content_type": "image/png"}
      ],
      "student_answer": "D",
      "correct_answer": "C",
      "error_reason": "漏用了第一段已行驶的 188 千米，误选了无关的第一段行驶时间。",
      "error_type": "知识点遗漏",
      "error_type_secondary": "",
      "explanation": "第二段路程为 653-188=465 千米，再除以第二段行驶时间 5 小时。",
      "topic_knowledge_points": ["筛选有用信息", "速度=路程÷时间"],
      "knowledge_points": [],
      "solution_steps": ["653-188=465（千米）", "465÷5=93（千米/时）"],
      "difficulty": "normal",
      "user_note": ""
    }
  ]
}
```

口径：

- 只录批改后确认做错或漏做的题，系统固定 `is_wrong=1`；每题 `question_text`、`correct_answer`、`error_reason`、`explanation` 必填，漏做时 `student_answer` 可留空。
- `confirm=false`（默认）建待确认卡（`draft + pending_collected`），家长在系统里核对后点录入；`confirm=true` 才直接入库（`confirmed + collected`）并记录 `collected_at`。
- 每批必须给唯一 `request_id`。网络重试时原样重发同一 `request_id`，接口返回第一次建的 `question_ids` 并标 `idempotent_replay=true`，不会重复建卡。
- 整批一个事务：任一题校验失败，整批不入库；改好后可用同一 `request_id` 重发。
- `difficulty` 只收 `easy` / `normal` / `hard`（`easy` 在库内沿用现有值 `simple`）；非法值返回 400。
- `error_type` 优先从 context 返回的清单里选；不在清单时按现有规则归一/分类，`error_reason` 原文保留。
- 题干与已有题重复时不拦截，响应每题给 `duplicate_of` 警告并建重复关联，沿用现有“重复只提醒”规则。
- Kristen 已给解析、错因和知识点，卡片直接记 `analysis_status='success'`，不建 AI 分析任务；来源、试卷名、日期、提交账号和原题号记在 `ai_raw_json` 里追溯。
- **图片附件**：`source_images` 是批次级整页/整卷图，最多 10 张；第一张存每道题的 `source_image`，其余全部路径记入每道题 `ai_raw_json.source_images` 并建 `source` 附件关联，不丢图。每题 `figure_images` 最多 5 张，存入卡片现有 `figure_images` 字段，现有卡片展示可直接显示，并建 `figure` 附件关联。不要只写 `figure_text` 代替真实配图。
- 图片两种传法：multipart 时 payload 只写 `{"attachment_key": "source-1"}`，文件字段名写 `source-1`；JSON 时每项写 `{"filename": "paper.jpg", "content_type": "image/jpeg", "data_base64": "<base64>"}`，或 `{"data_url": "data:image/jpeg;base64,<base64>"}`，也可直接把 data URL 字符串放进数组。同一 `attachment_key` 多次引用只落盘一份。
- 图片只收真实 JPG/JPEG/PNG/WebP/GIF/HEIC/HEIF，服务端按图片内容校验，不只看扩展名；单张最多 5MB，整批最多 60 张、总计最多 30MB。原图不压缩、不裁剪（HEIC/HEIF 沿用现有转 JPEG）；原文件名只作追溯记录并净化路径，落盘文件名用 uuid，数据库只存 `uploads/<profile>/...` 相对路径，可通过 `/uploads/<相对路径>` 访问。非法图片、缺附件或 multipart 有未引用文件时整批返回 400，不建卡、不留孤儿文件，改好后可同 `request_id` 重发。
- **知识点对接知识库**：`knowledge_points` 和 `topic_knowledge_points` 都走现有标准库匹配与关联逻辑。提交时可直接带 context 候选的 `id`（或 `external_id`），也可带标准库名称/别名；能匹配上的建 `question_knowledge_points` ID 关联，卡片文字换成标准库正式名。匹配不上的保留原文、标待归类（`kp_match_status='unmatched'`），不丢词、不编造 ID。响应逐题回报 `knowledge_point_links`（已关联的 `id/name/external_id/is_primary`）、`knowledge_points_unlinked`（未匹配待归类的原文）和 `kp_match_status`。
- 响应包含 `created_count`、`question_ids`、每题 `id/card_no/question_no/duplicate_of/collection_status`、整批 `collection_status` 和 `message`；逐题另含 `source_image`、`source_images`、`figure_images`、`source_image_count`、`figure_image_count`、`attachment_count`，整批另含 `source_images` 与附件数量。相同 `request_id` 重放返回第一次的路径，不重复建卡、不重复写图片。

## 审校规则

家长/后台在「待审校」页通过后才进复习计划，通过时留一条 `admin_reviews` 日志（审校人默认 muse）。家长手动确认错题时也清 `needs_review`（确认=已复核）。

## 不写死域名

系统里不写死任何域名/地址：前端调接口用相对路径（`/api/...`），图片用相对路径（`/uploads/...`），反代 `server_name` 部署时按实际域名填（见 `docs/release.md`，用 `<你的域名>` 占位）。LLM 的 `open.bigmodel.cn` / `api.deepseek.com` 是模型厂商接口地址，可在设置页改 base_url；KaTeX 走公共 CDN `cdn.jsdelivr.net`。`tests/test_phase3.py` 里有扫查测试，部署方域名、服务器名、示例域名一旦出现在代码/文档里即失败。

## 复习逻辑

间隔 1/2/4/7/15/30 天，`interval_stage` 递进；做对进下一档，做错退回第 0 档、次日再来；
下次日期从**上次实际复习日**算；走完 30 天档标记 mastered。

## 数据

6 张表：profiles（含 subjects JSON、active）/ questions / reviews / ai_qa / attachments / admin_reviews
+ users / sessions（登录）。
SQLite WAL + `busy_timeout=5000` + 外键；图片存 `uploads/<profile>/`，库只存相对路径；
备份要库 + 图片 + `settings_secret.key` 一起（见 `docs/release.md`）。种子档案：初三孩子（限 5 道）、四年级孩子（限 3 道），老库启动时自动补 subjects 列、两娃迁移成默认四科。

## 测试

```bash
bash scripts/test-fast.sh   # 快速：pytest 全过
bash scripts/test-full.sh   # 全量：pytest + 启动冒烟（/api/health）
```

## 部署

端口 **8100**（fund 8000、vin-rouge 9000、Argus 7000，别撞），
uvicorn 绑 127.0.0.1:8100。版本、更新命令、验证项、回滚见 `docs/release.md`；
服务文件见 `systemd/wrong-question.service`，一键安装见根目录 `install.sh`（以 root 身份跑）。

知识点库来源：xiaoyang111222/cn-math-taxonomy（CC BY-NC 4.0），https://github.com/xiaoyang111222/cn-math-taxonomy

## 待办（长期决定）

- **孩子和家长的账户分开（Tristan 2026-12-04 17:07 定，界面一期里不做，等一期做完再单独做）**：孩子有自己的账号，只能看自己的错题、做重练，看不到设置/管理/删除；家长账号管全部。实施时再改权限、再建孩子账号，现在不改。
