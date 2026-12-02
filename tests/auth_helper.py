"""登录态辅助：旧测试的 client 在模块导入后调 ensure_login，保证在登录态下跑。

共享测试库 /tmp/wq_test.db 里第一个注册的就是管理员 admin；注册入口
关闭后走登录。密码不写在各测试文件里，只在这里出现一次。
"""
ADMIN_USER = "admin"
ADMIN_PASS = "admin12345"


def ensure_login(client):
    r = client.post("/api/auth/register",
                    json={"username": ADMIN_USER, "password": ADMIN_PASS})
    if r.status_code == 200:
        return r.json()
    assert r.status_code == 403, r.text  # 已有管理员，注册入口关闭
    r = client.post("/api/auth/login",
                    json={"username": ADMIN_USER, "password": ADMIN_PASS})
    assert r.status_code == 200, r.text
    return r.json()
