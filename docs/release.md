# 错题轻记 · 发布说明（docs/release.md）

> 部署固定格式（工作手册 §5）：每次只发版本号、变更点、更新命令、验证项、回滚方法。
> 端口 **8100**（fund-valuation 8000、vin-rouge 9000、Argus 7000，别撞），uvicorn 只绑 `127.0.0.1:8100`，对外走 nginx 反代。
> 服务器上 Tristan 是 root，直接用 root 跑，命令不用 sudo；服务 `User=root`，与其他项目一致，不用 www-data。

## 当前版本

### v0.1.0
- 新增：拍照录入错题，AI 整理成文本
- 新增：每天 15 分钟复习，按 1、2、4、7、15、30 天排期
- 新增：每道题可问这道题，变式题和每周小结

## 更新命令（服务器上执行，以 root 身份）

```bash
# 1. 备份（库 + 图片 + 密钥，缺一不可；先备份再更新）
tar czf wrong-backup-$(date +%F).tar.gz -C /opt/wrong-question-system wrong_questions.db uploads/ settings_secret.key

# 2. 拉取指定版本（首次：git clone https://github.com/Tao314/cuoti-qingji.git /opt/wrong-question-system）
cd /opt/wrong-question-system
git pull origin main

# 3. 更新依赖并重启（或直接跑 bash install.sh，一步到位；GitHub 推文件不保留可执行权限，别用 ./install.sh）
bash install.sh
```

`install.sh` 会做：建 venv、装依赖、装 systemd 服务 `wrong-question`、重启服务、健康检查。
服务文件见 `systemd/wrong-question.service`（WorkingDirectory 按实际代码目录改）。

## nginx 反代（域名按实际定，下面用 `<你的域名>` 占位）

```nginx
server {
    listen 80;
    server_name <你的域名>;
    location / {
        proxy_pass http://127.0.0.1:8100;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        client_max_body_size 5m;   # 拍照单张上限 5MB
        # 上传视觉最长 55 秒、整页识别最长 150 秒（后端已封顶）：
        # proxy_read_timeout 务必放宽到 180 秒，60 秒默认值不够；
        # 不要小于 150 秒，否则整页题多时先报 HTTP 504。
        proxy_read_timeout 180s;
        proxy_connect_timeout 10s;
    }
}
```

```bash
nginx -t && systemctl reload nginx
```

## 验证项

```bash
curl http://127.0.0.1:8100/api/health   # 应返回 {"ok": true, "version": "0.1.0", ...}
```

- 打开反代域名：首页 / 四科学科页 / 重练正常，两个档案（初三/四年级）都在。
- 系统设置页填 GLM Key / DeepSeek Key，点「测试连接」通过。
- 拍一张真实错题（任选一科）：上传 → 同一屏确认 → 今日任务出现 → 做对/做错正常。

## Key 怎么填

不在聊天里发、不进代码、不改环境变量文件。部署好后家长进系统
侧边栏「系统设置」，自己填 GLM Key / DeepSeek Key，点「测试连接」。
Key 加密存在服务端 `settings` 表，前端只显示掩码（****后4位）。

## 回滚

```bash
# 回到上一个版本：切回旧代码 + 重启（数据文件不动，错题不丢）
cd /opt/wrong-question-system
git log --oneline -5            # 找到上一个可用的 commit
git checkout <旧 commit>         # 或 git pull 后发现有问题：git reset --hard <旧 commit>
./.venv/bin/pip install -r requirements.txt
systemctl restart wrong-question
curl http://127.0.0.1:8100/api/health
# 若连旧版也不行：先恢复最近一次备份的 tar 包，再重启
# 注意：settings_secret.key 也要一起恢复，否则已存的 Key 解不开（需重新在设置页填 Key）
```

## 不写死域名

系统里不写死任何域名/地址：前端调接口用相对路径（`/api/...`），图片用相对路径（`/uploads/...`），反代 `server_name` 部署时按实际域名填。
LLM 的 `open.bigmodel.cn` / `api.deepseek.com` 是模型厂商接口地址，不是本系统域名，可在系统设置页改 base_url。
