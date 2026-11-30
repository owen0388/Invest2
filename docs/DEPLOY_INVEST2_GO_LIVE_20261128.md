# Invest 2.0 上线记录（方案 C）

- 执行时间：2026-11-28 11:28 ~ 11:36 (CST)
- 目标：`180.76.54.211`（百度云 `instance-vebw23rp`，Ubuntu 24.04.4 LTS，2 核 / 3.3 GB / nginx 1.24.0）
- 形态：**本地算，线上只读展示**（方案 C）。服务器不采集、不计算、无 Tushare token、无定时任务。
- 访问地址：**https://invest.mengrengjiu.com**（公开，无认证）

---

## 1. 执行前发现的状态偏差（重要）

第一步盘点快照（11-27 20:05）与今日实况不一致：**investWeb 已于 11-28 11:16 被清理**（非本次操作）：

| 项 | 第一步盘点 | 今日 11:28 实况 |
| --- | --- | --- |
| `investweb.service` | enabled / active | 已停止并删除 unit |
| `/opt/investweb` | 821 MB | 已删除 |
| nginx `sites-{available,enabled}/investweb` | 存在 | 已删除并 reload |
| `:8000` 监听 | 在听 | 已消失 |
| `invest.db`（83 MB） | 存在 | **随目录一起消失，未留档** |

因此本次只补做了 4 项残渣清理，未重复删除动作。**`invest.db` 已无法追回**——如果里面有你还需要的历史数据，只能从这之前的其它途径找回（本地/其它备份）。

---

## 2. 本次实际执行项

### 2.1 旧项目收尾

| 动作 | 结果 |
| --- | --- |
| ufw 删除 `[8] 8000/tcp (v6)`、`[4] 8000/tcp` | 已删，剩 6 条（22/80/443 × v4/v6） |
| `/var/log/investweb.log`（3.0 MB） | 已删除 |
| `/root/investweb-code-20261121-231447.tgz`、`/root/investweb.conf.bak-before-8080` | 已移入归档目录 |
| 归档目录 | `/root/archive-investweb-20261127/`（含 ufw/ports/services/crontab 变更前快照） |

### 2.2 独立环境

| 项 | 值 |
| --- | --- |
| Swap | `/swapfile` 4 G 已启用，`/etc/fstab` 已追加，`vm.swappiness=10` |
| 用户 | `invest2`（uid 995，系统用户，home `/opt/invest2`） |
| 根目录 | `/opt/invest2`（backend / frontend/dist / data / deploy / docs） |
| 虚拟环境 | `/opt/invest2/.venv`（Python 3.12.3） |
| SSH 免密 | 本地 `id_ed25519.pub` 已**追加**进 `/root/.ssh/authorized_keys`（原文件已备份为 `.bak-20261128`，原本为空） |
| `.env` | `DATA_DIR=/opt/invest2/data`、`LOG_LEVEL=INFO`，权限 600，**不含 token** |

### 2.3 依赖版本（刻意与本地对齐）

| 包 | 服务器 | 本地 | 说明 |
| --- | --- | --- | --- |
| pandas | 2.2.3 | 2.2.3 | 初装被解析成 3.1.1，**已降级**——pandas 3 默认开启 CoW 与 string dtype，会改变 p8 视图层行为 |
| duckdb | 2.0.1 | 2.0.1 | — |
| pyarrow | 22.0.0 | 22.0.0 | — |
| fastapi | 0.123.9 | 0.123.9 | — |
| SQLAlchemy | 2.0.44 | 2.0.44 | — |
| starlette / uvicorn / numpy | 0.48.0 / 0.38.0 / 2.0.2 | 同 | — |

锁定文件：`deploy/requirements-server.txt`（服务器 `/opt/invest2/requirements-server.txt`）。

### 2.4 数据与代码

| 项 | 量 |
| --- | --- |
| 首传 | 473 文件 / 125.1 MB 原始 → 103.5 MB 压缩包，1m32s |
| 增量验证 | 255 文件 / 61.8 MB 原始 → 54.9 MB，48s |
| 服务器落点 | `data/research` 96 M、`data/findings` 24 M、`data/normalized/index_daily` 3.9 M、`backend` 932 K、`frontend/dist` 248 K |
| 未同步 | `data/raw`（3.8 G）、`data/normalized` 其余数据集、`data/meta.db`（服务器自建空库，避免拷贝活动 WAL） |

### 2.5 服务与网关

| 项 | 值 |
| --- | --- |
| 服务 | `invest2-api.service`（enable + active） |
| 监听 | `127.0.0.1:8010`（不对外，无 ufw 放行） |
| 启动命令 | `.venv/bin/python -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8010 --workers 1` |
| 沙箱 | `ProtectSystem=strict`、`ProtectHome=true`、`ReadWritePaths=/opt/invest2/data`、`MemoryHigh=450M`、`MemoryMax=700M` |
| Nginx | 新增 `/etc/nginx/conf.d/invest2.conf`（`nginx.conf` 未改一行） |
| 证书 | 复用 `/etc/letsencrypt/live/invest.mengrengjiu.com/`（2027-02-17 到期），**保留 ACME webroot location** |
| 认证 | 无（按你的要求公开可看） |

---

## 3. 上线自检结果

### 3.1 接口（经公网 HTTPS + 证书 + nginx 回源）

| 路由 | 状态 | 耗时 |
| --- | --- | --- |
| `/health` | 200 | 0.06 s |
| `/api/meta/status` | 200 | 0.62 s |
| `/api/radar` | 200 | 0.13 s |
| `/api/cockpit` | 200 | 0.17 s |
| `/api/cockpit/stats` | 200 | 0.13 s |
| `/api/rankings/boards` | 200 | 0.19 s |
| `/api/rankings/etfs` | 200 | 0.15 s |
| `/api/rankings/stocks` | 200 | 0.15 s |
| `/api/shadow/ledger` | 200 | 0.16 s |
| `/api/methodology` | 200 | 0.04 s |
| `/api/boards/csi:000932.SH` | 200 | — |
| `/app`（前端） | 200 | 0.04 s |
| `/app/assets/index-ClGAAUdI.js` | 200（222 KB） | — |

- `anchor_date = 2026-11-27`，`stale = false`
- IP 直连 `http://180.76.54.211/api/meta/status` → 200
- `http://invest.mengrengjiu.com/*` → 301 跳 https

### 3.2 其他项目存活（红线复核）

| 项目 | 端口 | 状态 |
| --- | --- | --- |
| faceseek | 127.0.0.1:3000 | 在听，pm2 进程 online（7 D），`https://mengrengjiu.com` → 200 |
| investdata | 127.0.0.1:8100 | 在听，`/docs` → 200 |
| bcm-agent | *:781 | 在听 |
| has_agent | 0.0.0.0:428 | 在听 |
| sshd / nginx | 22 / 80 / 443 | 在听 |
| `:8000` | — | 已消失 |

### 3.3 根路径入口（11:45 追加）

前端挂在 `/app/`，直接访问域名根会命中后端 `GET /` 的 JSON 索引（`{"app":"Invest 2.0","phase":"P0",...}`）。已在 nginx 两个 server 块加精确匹配：

```nginx
location = / { return 302 /app/; }
```

验证：`https://invest.mengrengjiu.com/` → **302 → `/app/` → 200**；`/api/*` 不受影响；IP 直连同样跳转。跳转目标带尾斜杠，与前端 `base: /app/` 对齐。

### 3.4 资源
| 指标 | 执行前 | 执行后 |
| --- | --- | --- |
| 内存 used | 1,244 MB | 988 MB |
| Swap | 0 | 4.0 G（已用 12 KiB） |
| 磁盘 used | 16 G | 20 G（含 4 G swapfile） |
| `invest2-api` RSS | — | 127 ~ 210 MB |

---

## 4. 日常更新（本地一条命令）

```powershell
cd D:\Invest2
.\deploy\publish.ps1                 # 补当天数据 + 推送增量
.\deploy\publish.ps1 -SkipRefresh    # 只推
```

- 推送走 SSH 密钥（已配好），tar + scp + staging + `rsync --chown`，单文件 rename 原子替换。
- **服务器无需重启**，DuckDB 下一请求即读新 parquet。
- 收盘后（15:00 之后）当天数据才发布；过早跑会提示「上游当日数据尚未发布」并以 1 退出，属正常。

---

## 5. 本次踩到并修掉的坑（供以后复用）

1. **Windows `tar` 会剥掉盘符**：`D:\Invest2\data\...` 打包成成员 `Invest2/data/...`，解包后落到 `/opt/invest2/Invest2/`。已改为传**相对路径 + 正斜杠**（`sync_to_server.ps1`），并已用 `tar -tzf` 验证成员名。
2. **`Set-Content -Encoding UTF8` 会写 BOM**，`tar -T` 会把首个文件名读坏。已改用 `[System.IO.File]::WriteAllLines`。
3. **nginx 1.24 不支持 `http2 on;`**（1.25.1+ 才有），必须写 `listen 443 ssl http2;`。
4. **reload 后短暂 404**：旧 worker 仍在用旧配置优雅退出，此时新站点尚未接管，会落到默认 server（faceseek）返回 404。等 1~2 秒即正常，不是配置错误。
5. **依赖解析漂移**：`pip install -r requirements.txt` 在 2026-11 会解析到 pandas 3.x，必须用 `requirements-server.txt` 钉住。
6. **旧 `deploy/invest-api.service` 的入口写错了**（`app.main:app`），真实入口是 `backend/main.py` → `main:app --app-dir backend`。

---

## 6. 遗留事项

| # | 事项 | 建议 |
| --- | --- | --- |
| 1 | `pm2-faceseek.service` 状态为 **inactive (dead)**，但 faceseek 的 node 进程仍在跑（pm2 daemon 拉起，7 天），站点 200 | **不是本次造成**（我今天 11:28 抓的快照里已不在运行列表）。风险是**重启后 faceseek 不会自启**。属其他项目，按红线未动；是否 `systemctl start pm2-faceseek` 请你决定 |
| 2 | `invest.db` 已随 investWeb 目录消失，未留档 | 如无其它备份则不可恢复 |
| 3 | 未注册任何 Windows 计划任务 | 需要自动化时说一声，一条命令可加、随时可撤 |
| 4 | 本地沙箱有失效代理（`127.0.0.1:8565`），从本机 curl 该域名不通 | 与服务器无关，浏览器可直接访问 |

---

## 7. 回滚

| 场景 | 操作 |
| --- | --- |
| 想停用看板 | `systemctl disable --now invest2-api`；`rm /etc/nginx/conf.d/invest2.conf` → `nginx -t` → `systemctl reload nginx` |
| 想换端口/资源 | 改 `/etc/systemd/system/invest2-api.service` 后 `daemon-reload && restart` |
| 想恢复 investWeb | `/root/archive-investweb-20261127/` 有 service 与 nginx 原件；**但代码目录与数据库已不存在**，只能靠其它备份 |
| 删掉 4 G swap | `swapoff /swapfile && rm /swapfile`，并从 `/etc/fstab` 删掉对应行 |
