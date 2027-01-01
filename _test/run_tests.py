"""
CI / 本地一键测试入口。
- 关掉 18001 上残留的进程
- 重置 _test/test.db 并播种 admin
- 起 uvicorn 子进程
- 跑 integration_test.py
- 关闭子进程并以退出码返回结果

用法： python _test/run_tests.py
"""
import os
import shutil
import sys
import time
import socket
import subprocess
import signal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 18001
DB_PATH = ROOT / "_test" / "test.db"
DB_URL = "sqlite:///./_test/test.db"
ENV = {
    **os.environ,
    "DATABASE_URL": DB_URL,
    "PYTHONIOENCODING": "utf-8",
    # 测试用 HTTP。不关 Secure 时会话 cookie 不会随请求返回。
    "SESSION_HTTPS_ONLY": "0",
}


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        try:
            # TIME_WAIT 不应挡住下一轮测试。真正的监听进程仍会让 bind 失败。
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))
            return False
        except OSError:
            return True


def wait_port(port: int, timeout: float = 20.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        with socket.socket() as s:
            try:
                s.connect(("127.0.0.1", port))
                return True
            except OSError:
                time.sleep(0.3)
    return False


def reset_db():
    if DB_PATH.exists():
        DB_PATH.unlink()
    # 在子进程里 init + 种 admin，免得污染主进程的 settings 缓存
    code = (
        "from app import models;"
        "from app.database import init_db, SessionLocal;"
        "init_db();"
        "from app.models import AdminUser;"
        "from passlib.hash import bcrypt;"
        "db=SessionLocal();"
        "db.add(AdminUser(username='admin', password_hash=bcrypt.hash('test123456'),"
        " role='superadmin', store=''));"
        "db.commit()"
    )
    r = subprocess.run(
        [sys.executable, "-c", code], env=ENV, cwd=ROOT, capture_output=True, text=True
    )
    if r.returncode != 0:
        print("DB 初始化失败：", r.stderr)
        sys.exit(2)


def run_apply_units() -> int:
    print("[0/4] TNR 预填与本机草稿")
    prefill = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_tnr_apply_prefill.py")],
        cwd=ROOT,
    )
    if prefill.returncode != 0:
        return prefill.returncode
    print("[0/4] TNR 缝合方式固定皮外")
    suture = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_tnr_suture_preference.py")],
        cwd=ROOT,
    )
    if suture.returncode != 0:
        return suture.returncode
    print("[0/4] 公开门店与绝育说明")
    geo = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_public_geo.py")],
        cwd=ROOT,
    )
    if geo.returncode != 0:
        return geo.returncode
    print("[0/4] 处方住院保存")
    rx_hosp = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_prescription_hospitalization.py")],
        cwd=ROOT,
    )
    if rx_hosp.returncode != 0:
        return rx_hosp.returncode
    print("[0/4] 客户累计消费")
    spend = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_customer_lifetime_spend.py")],
        cwd=ROOT,
    )
    if spend.returncode != 0:
        return spend.returncode
    print("[0/4] 员工小程序接诊助手草稿")
    agent = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_staff_agent.py")],
        cwd=ROOT,
    )
    if agent.returncode != 0:
        return agent.returncode
    print("[0/4] 每日汇报只读当日预约")
    day_appts = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_day_appointments.py")],
        cwd=ROOT,
    )
    if day_appts.returncode != 0:
        return day_appts.returncode
    print("[0/4] 收费单拆单后同步不重复挂账")
    split_sync = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_invoice_split_sync.py")],
        cwd=ROOT,
    )
    if split_sync.returncode != 0:
        return split_sync.returncode
    print("[0/4] 我的订单列表分页详情与照片权限")
    my_apps = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_my_applications_list_detail.py")],
        cwd=ROOT,
    )
    if my_apps.returncode != 0:
        return my_apps.returncode
    print("[0/4] 盘点差异成本汇总")
    stocktake_cost = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_stocktake_cost_summary.py")],
        cwd=ROOT,
    )
    if stocktake_cost.returncode != 0:
        return stocktake_cost.returncode
    print("[0/4] 领养管理闭环")
    adoption = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_adoption_closed_loop.py")],
        cwd=ROOT,
    )
    if adoption.returncode != 0:
        return adoption.returncode
    print("[0/4] 横岗店 TNR 临时每日名额")
    extra_slot = subprocess.run(
        [sys.executable, str(ROOT / "_test" / "test_tnr_henggang_extra_slot.py")],
        cwd=ROOT,
    )
    if extra_slot.returncode != 0:
        return extra_slot.returncode
    node = shutil.which("node")
    if not node:
        print("[x] 未找到 node，无法跑申请页草稿单测")
        return 1
    draft = subprocess.run([node, str(ROOT / "_test" / "test_tnr_apply_draft.js")], cwd=ROOT)
    return draft.returncode


def main():
    unit_code = run_apply_units()
    if unit_code != 0:
        sys.exit(unit_code)
    if port_in_use(PORT):
        print(f"[!] 端口 {PORT} 被占用，请手动关闭后重试。")
        sys.exit(3)

    print(f"[1/3] 重置 DB {DB_PATH}")
    reset_db()

    print(f"[2/3] 启动 uvicorn @ 127.0.0.1:{PORT}")
    log = open(ROOT / "_test" / "server.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        env=ENV, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
    )

    try:
        if not wait_port(PORT, 25.0):
            print("[x] 服务器启动超时，查 _test/server.log")
            log.close()
            print((ROOT / "_test" / "server.log").read_text(encoding="utf-8", errors="replace"))
            sys.exit(4)

        print(f"[3/4] 跑集成测试")
        result = subprocess.run(
            [sys.executable, str(ROOT / "_test" / "integration_test.py")],
            env=ENV, cwd=ROOT,
        )
        print(f"[4/4] 跑拍摄模式测试")
        filming = subprocess.run(
            [sys.executable, str(ROOT / "_test" / "test_filming_mode.py")],
            env={**ENV, "FILMING_HTTP": "1"},
            cwd=ROOT,
        )
        sys.exit(result.returncode or filming.returncode)
    finally:
        if proc.poll() is None:
            if os.name == "nt":
                proc.terminate()
            else:
                proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        log.close()


if __name__ == "__main__":
    main()
