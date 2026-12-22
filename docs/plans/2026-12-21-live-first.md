# 真实采集优先 Implementation Plan

**目标**：保留手动演示，启动和真实任务均不生成虚构数据。

**设计**：沿用 FastAPI、SQLite、原生 JS 和现有 `demo=false` 采集链路，不迁移或删除历史记录。直连探测不作为代理抓取的前置条件。

1. `tests/` 将自动种入断言换成空库启动检查，显式创建演示验证 12 条数据；用离线替身检查 live 来源。
2. `app/manager.py` 移除启动种入逻辑，`app/static/` 首选真实任务，无真实任务时引导输入；`README.md` 更新说明。
3. 运行 `python -m compileall app run.py scripts`、`node --check app/static/app.js` 和相关 pytest；临时库启动 `python run.py`，屏蔽外网，验证任务、分页、导出、取消和删除。
