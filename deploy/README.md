# 部署到远程服务器

## 先说结论

| 方案 | 首次拷贝 | 日常增量 | 服务器负载 | 依赖本地机器 | 适用场景 |
| --- | --- | --- | --- | --- | --- |
| **A. 本地计算 + 同步结果（推荐）** | **~122 MB** | 30~80 MB | 极低（纯只读 parquet） | 是（每天开机） | 个人/小团队看板 |
| B. 整体搬到服务器，服务器自己采集+计算 | ~2.5 GB | 0（服务器自己拉） | 计算时 CPU 峰值，需 Tushare 出网 | 否 | 想彻底托管、不依赖本地机器 |
| C. 只同步展示快照 | < 2 MB | < 2 MB | 极低 | 是 | 只在外网看结论，不看详情曲线 |

**选 A**。理由：看板只读 `data/research` + `data/findings` + `data/normalized/index_daily`，
真正被 API 引用的数据一共 **122 MB**（research 95M + findings 23M + index_daily 3.9M）。
把 6.3 GB 全搬上去没有意义——其中 3.8 GB 的 `data/raw` 是审计/回放用的原始分片，服务端一次都用不到。

```
data/normalized/  2.4 GB   ← 只有 index_daily(3.9M) 被 API 引用
data/raw/         3.8 GB   ← 服务端完全不需要
data/research/     95 MB   ← 全部需要（板指/广度/分位/角色/展示快照）
data/findings/     23 MB   ← 全部需要（复合信号/ETF 映射/P8 表）
```

---

## 方案 A：本地算，服务器只读展示

### 1. 服务器准备（Ubuntu 22.04 示例）

```bash
sudo apt update && sudo apt install -y python3-venv python3-pip nginx rsync
sudo mkdir -p /opt/invest2 && sudo chown "$USER:$USER" /opt/invest2
```

### 2. 首次上传（本地 Windows，PowerShell）

```powershell
# 需要先配好 SSH 免密（ssh-copy-id 或把公钥加到服务器 ~/.ssh/authorized_keys）
powershell -ExecutionPolicy Bypass -File deploy\sync_to_server.ps1 `
    -Target "user@1.2.3.4" -RemoteRoot "/opt/invest2" -Full
```

脚本做三件事：打包（tar，不是逐个 scp 几万个小文件）→ 上传 → 服务器端解包到暂存目录再并入。

### 3. 服务器安装依赖并构建前端

```bash
cd /opt/invest2
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

前端二选一：
- 本地已 `cd frontend && npm run build`，同步脚本会带上 `frontend/dist`；
- 或在服务器构建（需要 node 18+）：`cd frontend && npm ci && npm run build`。

### 4. 起服务

```bash
sudo cp deploy/invest-api.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now invest-api
sudo cp deploy/nginx.conf /etc/nginx/sites-available/invest2
sudo ln -sf /etc/nginx/sites-available/invest2 /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

访问 `http://服务器IP/app`。

### 5. 日常同步

本地每天刷新完成后推一次即可：

```powershell
powershell -ExecutionPolicy Bypass -File deploy\sync_to_server.ps1 -Target "user@1.2.3.4"
```

（只打包「近 3 天修改过」的文件，`-Days 7` 可放宽。）

**不需要重启服务**：`views.query()` 每次请求都新建 DuckDB 连接并在结束后关闭，
新 parquet 文件在下一个请求就生效。

---

## 方案 B：服务器自己采集 + 计算

适合「本地机器不能常开」的情况。

1. 首次传 `data/normalized`、`data/research`、`data/findings`（约 2.5 GB，不含 raw）：
   ```powershell
   powershell -File deploy\sync_to_server.ps1 -Target "user@host" -Full -IncludeNormalized
   ```
2. 服务器放 `.env`（Tushare token），并确认能出网。
3. cron（服务器时区若为 UTC，16:30 CST = 08:30 UTC）：
   ```cron
   30 8 * * 1-5 cd /opt/invest2 && .venv/bin/python scripts/refresh_now.py >> logs/refresh.log 2>&1
   ```
4. `refresh_now.py` 自身幂等：无缺失就空转，不会重复拉数据。

代价：服务器要装 pandas/pyarrow/duckdb，首次全量重算（`--findings always`）会吃 CPU 几分钟；
磁盘要留够（`data/raw` 会继续增长）。

---

## 方案 C：只同步展示快照

只传 `data/research/p8_*` 与 `data/findings/p8_*`（合计 < 2 MB），服务器 API 只读快照。
优点：几乎零成本；缺点：板块详情页的走势/广度曲线会缺失（那些读 `board_trend` / `board_breadth`）。
适合「只想在外网扫一眼今天哪几个区有东西」。

---

## 安全与权限

- `uvicorn` 只监听 `127.0.0.1:8000`，由 nginx 反代；
- 建议开 basic auth（`deploy/nginx.conf` 里已留注释）或干脆只开 SSH 隧道：
  `ssh -L 8000:127.0.0.1:8000 user@host`，然后本地开 `http://127.0.0.1:8000/app`；
- 服务账号对 `data/` **只读**即可（方案 A 的服务器不写任何数据）：`chmod -R a-w /opt/invest2/data`；
  将来要跑方案 B 再改回可写。

---

## 几个容易踩的坑

1. **不要直接 `scp -r data/`**：数万个 parquet 小文件，逐文件握手会把 122 MB 传成半小时。用 tar 打包。
2. **覆盖正在被读的 parquet 会短暂失败**：同步脚本先解到 `$RemoteRoot/.sync_staging`，再 `rsync -a` 并入，
   单文件替换是原子的，最坏情况是某次请求读旧文件，不会报错。
3. **时区**：数据里的交易日是字符串 `trade_date`，不受服务器时区影响；但 `/api/meta/status` 的
   `checked_at` 是 UTC 时间，属正常。
4. **nginx 超时**：首次冷查询要扫 parquet，`proxy_read_timeout` 给到 60s，别用默认值。
5. **不要同步 `frontend/node_modules`**：脚本已排除；服务器只需 `dist`。
6. **本地机器关机的那天就没有新数据**——这是方案 A 的固有代价。要避免就上方案 B。
