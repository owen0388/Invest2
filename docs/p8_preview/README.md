# P8 看板 · 离线快照版

双击 `index.html` 即可打开，无需后端、无需联网。

## 这份快照是什么

* 数据来自 `app.p8.api` 的**同一批处理函数**，与在线接口同源同口径，锚点日期见页面顶部横幅；
* 页面顶部固定显示「静态快照版」横幅，**不会冒充实时接口**；
* 筛选 / 排序 / 分页由浏览器内垫片（`scripts/p8_static_shim.js`）模拟，语义对齐接口；
* 覆盖范围：全部 175 个板块、176 条板块-ETF 映射、中证口径 1,368 条个股、20 个中证板块详情。
  申万口径个股与其余板块详情在快照中不可用，会明确提示。

## 重新生成

```bash
cd frontend && npx vite build --config vite.static.config.ts
cd .. && python scripts/export_p8_static.py
```

## 想要实时版

在本机（非受限环境）任选其一：

```bash
start_dashboard.bat                 # 一键：构建前端 + 起服务 + 开浏览器
python scripts/run_dashboard.py     # uvicorn（需 asyncio 可用）
python scripts/serve_p8.py          # 同步版服务（无 asyncio 依赖）
```

访问 `http://127.0.0.1:8000/app`。
