# 错题轻记（cuoti-qingji）

前台照“学霸错题本”绿风格：左侧深绿侧边栏，右侧浅底卡片；首页总览、数学学科页、错题重练三页，公式用 KaTeX 渲染。**先做数学**（2026-12-02 Tristan 定）：上传默认 subject=数学，前台只显示数学；subject 字段保留可扩展，以后加科只改 `GRADE_SUBJECTS`/`ACTIVE_SUBJECTS`，不改表。

## 版本

### v0.1.0
- 新增：拍照录入错题，AI 整理成文本
- 新增：每天 15 分钟复习，按 1、2、4、7、15、30 天排期
- 新增：每道题可问这道题，变式题和每周小结

版本号同步：`APP_VERSION`（app.py）/ README 本节 / `/api/health` 的 `version` 字段。

## 启动

```bash
cd ~/workspace/wrong-question-system
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8100
# 打开 http://127.0.0.1:8100/
```

无真 Key 也能跑：LLM 失败时上传保留草稿（status=failed），同一屏手动填后确认。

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
| `GLM_VISION_MODEL` | | `glm-4.6v-flash` |
| `GLM_TEXT_MODEL` | | `glm-4.7-flash` |
| `DEEPSEEK_API_KEY` | DeepSeek Key | — |
| `DEEPSEEK_BASE_URL` | | `https://api.deepseek.com/v1` |
| `DEEPSEEK_VISION_MODEL` | 实验版 | `deepseek-v4-flash-vision-exp` |
| `DEEPSEEK_TEXT_MODEL` | | `deepseek-chat` |
| `LLM_TIMEOUT` | 超时（秒），重试 1 次 | `40` |
| `WQ_DB` | SQLite 路径 | `./wrong_questions.db` |

## 接口

- `GET /api/profiles` / `PUT /api/profiles/{id}`
- `GET /api/settings`（只返回掩码）/ `PUT /api/settings` / `POST /api/settings/test`（只返回通/不通，不回显 Key）
- `GET /api/subjects`（当前只返回 ["数学"]）/ `GET /api/stats?profile=`（总数/已掌握/掌握率/连续天数/本周复习）
- `POST /api/questions/upload`（form: profile, subject, file；只产 draft/failed，科目强制为数学）
- `POST /api/questions/{id}/confirm?profile=`（题目+正确答案必填）
- `GET /api/today?profile=`（15 分钟硬停，按 simple 1 / normal 2 / hard 3 分钟权重）
- `POST /api/reviews`（idempotency_key 防重复）
- `GET /api/questions?profile=&subject=&status=` / `GET /api/questions/{id}` / `PUT /api/questions/{id}` / `DELETE /api/questions/{id}`
- `POST /api/questions/{id}/ask` / `GET /api/questions/{id}/qa`
- `POST /api/questions/{id}/variant`（真功能：错2次以上、每题最多1道；自检不过只存 draft + needs_review，不推给孩子；无 Key 返回 502 明示去设置页填 Key）
- `GET /api/admin/review-queue?profile=`（待审校：needs_review / 识别失败 / AI 推测错因的草稿题；家长与 Muse 后台同一处看）/ `POST /api/admin/review/{id}`（通过并进复习 + 留审校日志 admin_reviews）
- `GET /api/weekly?profile=&week=`（每周小结：新增/复习数/做对率/薄弱 Top3/连续天数，只读）
- `GET /api/weak-points?profile=` / `GET /api/health`（含 DB、uploads、密钥文件存在性）

## 变式题与审校规则

变式题用文本 LLM 按原题知识点+题型改数/改条件生成，单独存（`variant_of` 指向原题、`is_variant=1`），不计入原题复习次数；生成后过两道自检（纯规则：与原题不同、有答案、步骤能推出答案、无 `[?]` 占位；LLM 二次核验答案+步骤自洽），任一不过标 `needs_review`、只存 draft。家长/后台在「待审校」页通过后才进复习计划，通过时留一条 `admin_reviews` 日志（审校人默认 muse）。家长手动确认错题时也清 `needs_review`（确认=已复核）。

## 不写死域名

系统里不写死任何域名/地址：前端调接口用相对路径（`/api/...`），图片用相对路径（`/uploads/...`），反代 `server_name` 部署时按实际域名填（见 `docs/release.md`，用 `<你的域名>` 占位）。LLM 的 `open.bigmodel.cn` / `api.deepseek.com` 是模型厂商接口地址，可在设置页改 base_url；KaTeX 走公共 CDN `cdn.jsdelivr.net`。`tests/test_phase3.py` 里有扫查测试，部署方域名、服务器名、示例域名一旦出现在代码/文档里即失败。

## 复习逻辑

间隔 1/2/4/7/15/30 天，`interval_stage` 递进；做对进下一档，做错退回第 0 档、次日再来；
下次日期从**上次实际复习日**算；走完 30 天档标记 mastered；错 2 次以上最多 1 道变式（Phase 3 已实现）。

## 数据

6 张表：profiles / questions / reviews / ai_qa / attachments / admin_reviews。
SQLite WAL + `busy_timeout=5000` + 外键；图片存 `uploads/<profile>/`，库只存相对路径；
备份要库 + 图片 + `settings_secret.key` 一起（见 `docs/release.md`）。种子档案：初三孩子（限 5 道）、四年级孩子（限 3 道）。

## 测试

```bash
bash scripts/test-fast.sh   # 快速：pytest 全过
bash scripts/test-full.sh   # 全量：pytest + 启动冒烟（/api/health）
```

## 部署

端口 **8100**（fund 8000、vin-rouge 9000、Argus 7000，别撞），
uvicorn 绑 127.0.0.1:8100。版本、更新命令、验证项、回滚见 `docs/release.md`；
服务文件见 `systemd/wrong-question.service`，一键安装见根目录 `install.sh`（以 root 身份跑）。
