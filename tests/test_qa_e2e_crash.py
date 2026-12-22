"""QA 独立验收：服务进程被终止后重启的恢复行为（临时数据目录 + 随机端口）。"""
from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path

from qa_e2e_helpers import AppServer, wait_until


def test_restart_recovers_interrupted_task_and_does_not_reseed():
    root = Path(tempfile.mkdtemp(prefix="mapslead_qa_crash_"))
    data_dir = root / "data"
    srv = AppServer(root=root, data_dir=data_dir)
    srv2 = None
    srv3 = None
    try:
        srv.start()
        with srv.client() as client:
            assert client.get("/api/tasks").json()["tasks"] == []

            r = client.post("/api/tasks", json={"demo": True})
            assert r.status_code == 201
            tid = r.json()["id"]

            def _partial_running():
                t = client.get(f"/api/tasks/{tid}").json()
                return t if t["status"] == "running" and t["results_count"] >= 1 else None

            running = wait_until(_partial_running, timeout=20.0, interval=0.08, message="demo running with partial results")
            partial = running["results_count"]
            assert 1 <= partial < 12

        # 模拟服务被强制终止（未优雅关闭）
        srv.stop()

        # 同一数据目录重启：不重复种入种子任务；中断任务标记 failed 且保留已有结果
        srv2 = AppServer(root=root, data_dir=data_dir)
        srv2.start()
        with srv2.client() as client2:
            tasks = client2.get("/api/tasks").json()["tasks"]
            assert [t["id"] for t in tasks] == [tid]

            recovered = client2.get(f"/api/tasks/{tid}").json()
            assert recovered["status"] == "failed", recovered
            assert recovered["error"] and "中断" in recovered["error"]
            assert recovered["finished_at"]
            assert recovered["results_count"] == partial, (recovered["results_count"], partial)
            res = client2.get(f"/api/tasks/{tid}/results?limit=50").json()
            assert res["total"] == partial
            # 被中断的任务仍可删除
            assert client2.delete(f"/api/tasks/{tid}").json() == {"ok": True}

        # 再次正常重启：仍不重新种入
        srv2.stop()
        srv3 = AppServer(root=root, data_dir=data_dir)
        srv3.start()
        with srv3.client() as client3:
            tasks3 = client3.get("/api/tasks").json()["tasks"]
            assert tasks3 == []
    finally:
        for s in (srv, srv2, srv3):
            if s is not None:
                try:
                    s.stop()
                except Exception:
                    pass
        shutil.rmtree(root, ignore_errors=True)
