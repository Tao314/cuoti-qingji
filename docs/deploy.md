# 错题整理系统 · 服务器部署（只写文档，不真的部署）

端口：**8100**，uvicorn 只绑 `127.0.0.1:8100`，对外走 nginx 反代。
端口对照：fund-valuation 8000、vin-rouge 9000、Argus 7000，8100 不撞。

## 部署步骤（服务器上执行）

```bash
# 1. 拉代码（目录按实际定，下面以 /opt/wrong-question-system 为例）
cd /opt/wrong-question-system
git pull origin main   # 或首次：git clone <仓库地址> /opt/wrong-question-system

# 2. 建 venv、装依赖
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 3. 装 systemd 服务（文件见 deploy/wrong-question.service，
#    WorkingDirectory/User 按实际改，不写死示例路径）
sudo cp deploy/wrong-question.service /etc/systemd/system/wrong-question.service
sudo systemctl daemon-reload
sudo systemctl enable --now wrong-question
sudo systemctl status wrong-question

# 4. nginx 反代（域名按实际定，下面用 <你的域名> 占位）
```

nginx 示例（只放行 80/443，服务本身不对外暴露端口）：

```nginx
server {
    listen 80;
    server_name <你的域名>;
    location / {
        proxy_pass http://127.0.0.1:8100;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        client_max_body_size 5m;   # 拍照单张上限 5MB
    }
}
```

```bash
sudo nginx -t && sudo systemctl reload nginx
curl http://127.0.0.1:8100/api/health   # 应返回 {"ok": true, ...}
```

## Key 怎么填

不在聊天里发、不进代码、不改环境变量文件。部署好后家长进系统
侧边栏「系统设置」，自己填 GLM Key / DeepSeek Key，点「测试连接」。
Key 加密存在服务端 `settings` 表，前端只显示掩码（****后4位）。

## 备份（库 + 图片一起，缺一不可）

```bash
# 停服务再拷，避免 SQLite 写一半（或用 sqlite3 .backup）
sudo systemctl stop wrong-question
tar czf wrong-backup-$(date +%F).tar.gz -C /opt/wrong-question-system wrong_questions.db uploads/ settings_secret.key
sudo systemctl start wrong-question
```

恢复：解包回同一目录，`settings_secret.key` 也要一起恢复，否则
已存的 Key 解不开（需重新在设置页填 Key）。

## 回滚

```bash
# 回到上一个版本：切回旧代码 + 重启（数据文件不动，错题不丢）
cd /opt/wrong-question-system
git log --oneline -5            # 找到上一个可用的 commit
git checkout <旧 commit>         # 或 git pull 后发现有问题：git reset --hard <旧 commit>
.venv/bin/pip install -r requirements.txt
sudo systemctl restart wrong-question
curl http://127.0.0.1:8100/api/health
# 若连旧版也不行：先恢复最近一次备份的 tar 包，再重启
```

## 本地验收（仍以本地为准）

```bash
cd ~/workspace/wrong-question-system
.venv/bin/python -m pytest tests/ -q
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8100
# 打开 http://127.0.0.1:8100/ ：首页 / 数学 / 重练三页 200，上传-确认-复习-问答走一遍
```

## 不写死域名

系统里不写死任何域名/地址：前端调接口用相对路径（`/api/...`），图片用相对路径（`/uploads/...`），反代 `server_name` 部署时按实际域名填。
LLM 的 `open.bigmodel.cn` / `api.deepseek.com` 是模型厂商的接口地址，不是本系统域名，可在系统设置页改 base_url。
