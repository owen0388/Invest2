# Invest 2.0 上线 · 第一步：只读盘点与方案确认清单

- 盘点时间：2026-11-27 19:45 ~ 20:05 (CST)
- 目标服务器：`180.76.54.211`（百度智能云 `instance-vebw23rp`，Ubuntu 24.04.4 LTS / kernel 6.8.0-124 / systemd 255）
- 本步性质：**纯只读**。未在服务器上执行任何写入、删除、启停、reload 操作。
- **2026-11-28 更新**：方案已定为 **C（本地算 / 线上只读展示）**，执行手册见 `docs/DEPLOY_INVEST2_PLAN_C.md`。本文 §3 清理清单、§4 隔离清单继续有效；§5 内存结论仍成立但不再是阻塞项；§6 中的 `invest2-refresh.timer` 已取消。
- 结论摘要：**旧项目 investWeb 的残留已 100% 定位；但 Invest 2.0 现有代码的实测内存峰值 4.76~5.46 GB，超出本机可用内存 2.14 GB，原样部署必然 OOM。上线前必须先定内存路径（见 §5）。**

---

## 1. 服务器资源实况

| 项目 | 实测值 | 评估 |
| --- | --- | --- |
| CPU | 2 核 Intel Xeon Gold 6271C @2.60GHz | 日更 256 s 可接受 |
| 内存 | 3,387 MB 总量 / 已用 1,244 MB / **可用 2,143 MB** | **偏紧，见 §5** |
| Swap | **0 B（完全未启用）** | 无缓冲，OOM 直接杀进程 |
| 磁盘 | `/dev/vda2` 79 G，已用 16 G，**可用 61 G**（21%） | 充裕；4 GB swap 可放 |
| inode | 已用 177,604 / 5,242,880（4%） | 充裕 |
| 时区 | Asia/Shanghai (CST +0800)，NTP 已同步 | 定时任务可直接用本地时间 |
| 负载 | 0.05 / 0.02 / 0.00 | 空闲 |

**4 GB Swap 检查结果：可行。** 磁盘剩余 61 G，建 `/swapfile` 4 G 无压力；但 swap 是"防猝死"而非"提速"——`vm.swappiness` 当前 60，若真把 5 GB 峰值压进 3.3 GB 内存 + 4 GB swap，pandas 聚合会剧烈换页（详见 §5 方案 D）。

---

## 2. 端口占用与 Invest 2.0 选点

| 端口 | 监听地址 | 归属进程 | PID |
| --- | --- | --- | --- |
| 22 | 0.0.0.0 | sshd | 13461 |
| 80 / 443 | 0.0.0.0 | nginx（master 9200） | 9200 / 3410690 / 3410691 |
| **8000** | 0.0.0.0 | **investweb** uvicorn（待清理） | 4079265 |
| 8100 | 127.0.0.1 | investdata API（**另一个项目，不动**） | 3982886 |
| 3000 | 127.0.0.1 | faceseek node（不动） | 3410595 |
| 428 | 0.0.0.0 | 百度云 has_agent / checkmce（系统组件，不动） | 1445405 等 |
| 781 | *:781 | bcm-agent（百度云组件，不动） | 1219 |
| 53 | 127.0.0.53/54 | systemd-resolved | 13438 |

空闲端口实测：`8010`、`8011`、`8012`、`9000` 均未被占用。

> **选点：`127.0.0.1:8010`**。只绑回环，由 nginx 反代对外，因此**不需要新增任何 ufw 放行规则**（仅用现有 80/443）。

---

## 3. investWeb 残留全量清单（逐条，待第二步删除）

### 3.1 运行中的进程

| 序号 | 对象 | 精确路径 / 值 | 处置 |
| --- | --- | --- | --- |
| P1 | uvicorn 主进程 | PID 4079265，`/opt/investweb/.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --app-dir backend` | 由 systemd 停止（不手杀，避免 Restart=always 拉起） |

### 3.2 systemd 服务

| 序号 | 对象 | 精确路径 | 状态 | 处置 |
| --- | --- | --- | --- | --- |
| S1 | `investweb.service` | `/etc/systemd/system/investweb.service` | enabled / active | `disable --now` + 删文件 |
| — | `investdata-api.service` | `/etc/systemd/system/investdata-api.service` | enabled / active | **不动** |
| — | `investdata-daily.service` / `.timer` | `/etc/systemd/system/investdata-daily.{service,timer}` | enabled | **不动** |
| — | `pm2-faceseek.service` | `/etc/systemd/system/pm2-faceseek.service` | enabled / active | **不动** |

反向依赖核查：`systemctl list-dependencies --reverse investweb.service` 只挂 `multi-user.target`，**停机不会牵连任何其他服务**。

### 3.3 Nginx 配置

| 序号 | 对象 | 精确路径 | 说明 |
| --- | --- | --- | --- |
| N1 | 站点软链 | `/etc/nginx/sites-enabled/investweb` → `../sites-available/investweb` | 删软链 |
| N2 | 站点文件 | `/etc/nginx/sites-available/investweb` | 删文件 |
| — | `/etc/nginx/nginx.conf` | 主配置 | **绝对不动**（含 `include /etc/nginx/conf.d/*.conf;` 第 59 行、`include /etc/nginx/sites-enabled/*;` 第 60 行） |
| — | `/etc/nginx/sites-available/faceseek` + `sites-enabled/faceseek` | — | **不动** |
| — | `/etc/nginx/conf.d/` | 当前**为空目录** | 新配置放这里，天然独立 |

交叉依赖核查：`nginx -T` 全文仅 6 处 `invest` 字样，全部位于 investweb 自身配置块；`faceseek` 配置中**无**对 8000 端口或 invest 域名的引用，删 investweb 不会影响 faceseek。

### 3.4 防火墙

| 序号 | 对象 | 规则 | 处置 |
| --- | --- | --- | --- |
| U1 | IPv4 | `[4] 8000/tcp ALLOW IN Anywhere # investweb` | 删除 |
| U2 | IPv6 | `[8] 8000/tcp (v6) ALLOW IN Anywhere (v6) # investweb` | 删除（先删 8 再删 4，避免编号位移） |

ufw 现状共 8 条：22/80/443/8000 的 v4+v6。只删上面两条，其余 6 条不动。

### 3.5 定时任务

| 检查项 | 结果 |
| --- | --- |
| root crontab | 仅 `*/10 * * * * /home/opt/has/has_control keepalive`（百度云组件，**不动**） |
| `/etc/crontab` | 仅系统默认 run-parts（不动） |
| `/etc/cron.d/` | certbot、e2scrub_all、faceseek-backup、hosteye_upgrade、sysstat —— **均与 investweb 无关，全部不动** |
| systemd timer | `investdata-daily.timer`（另一项目）、sysstat、certbot 等 —— 无 investweb 相关 |
| 应用内调度 | `investweb/backend/app/jobs/scheduler.py` 为进程内 APScheduler，随服务停止即失效，无外部触发 |

**结论：investWeb 无任何独立定时任务残留。**

### 3.6 代码与数据目录

| 序号 | 对象 | 精确路径 | 体积 | 处置 |
| --- | --- | --- | --- | --- |
| D1 | 代码 + venv | `/opt/investweb/`（backend、frontend、config、docs、.venv、.env） | 821 MB | 删目录 |
| D2 | SQLite 主库 | `/opt/investweb/data/invest.db` | 83 MB | 随 D1 删除（可选先备份，见 §7） |
| D3 | WAL / SHM | `/opt/investweb/data/invest.db-wal`（25 MB）、`invest.db-shm`（64 KB） | 25 MB | 随 D1 |
| D4 | 库内备份 | `/opt/investweb/data/backups/` | 477 MB | 随 D1 |
| D5 | 日志 | `/var/log/investweb.log` | 2.9 MB | 删文件 |

`lsof` 核查进程 4079265 实际打开的文件：仅 `/opt/investweb`、`/opt/investweb/data`、`/var/log/investweb.log`、`/usr/bin/python3.12`。**数据完全自包含，无外溢路径。**
`.env` 核查：`DATABASE_URL=sqlite:////opt/investweb/data/invest.db`，`INVESTDATA_BASE_URL=http://127.0.0.1:8100` —— 依赖方向是 investweb → investdata，删 investweb 不影响 investdata。

### 3.7 归档保留（建议不删，移入归档目录）

| 对象 | 精确路径 | 体积 | 建议 |
| --- | --- | --- | --- |
| 代码快照 | `/root/investweb-code-20261121-231447.tgz` | 879 KB | 移入 `/root/archive-investweb-20261127/` |
| Nginx 旧版 | `/root/investweb.conf.bak-before-8080` | 1.8 KB | 同上 |

---

## 4. 明确「不动」清单（多项目隔离红线）

| 类别 | 精确对象 |
| --- | --- |
| 相邻项目 InvestData | `/opt/investdata`（6.7 G）、`investdata-api.service`、`investdata-daily.service`、`investdata-daily.timer`、进程 3982886（:8100） |
| 项目管理 | `/opt/faceseek`、`pm2-faceseek.service`、`/home/faceseek/.pm2`、`:3000`、nginx `sites-available/faceseek`、`/etc/cron.d/faceseek-backup`、`/root/predeploy/var-1115-1342` |
| 其他项目 | `/opt/heyeAgent`（:781 旁路）、`/opt/bcm-agent`、`/opt/bsm-agent`、`/opt/avalokita`、`/opt/knem-*`、`/opt/mellanox`、`/root/miniapp`（25 M）、`/root/deploy`、`/root/data`、`/root/admin`、`/root/fsdeploy` |
| 系统 / 云厂商 | `/etc/nginx/nginx.conf`、`/etc/nginx/sites-available/default`、`/etc/cron.d/{certbot,sysstat,e2scrub_all,hosteye_upgrade}`、`/etc/letsencrypt/`、`/var/www/certbot`、root crontab 的 has_control 行、`/home/opt/has`、ufw 22/80/443 规则 |
| 全局 | 不 `apt upgrade`、不改 sysctl 除新增 swap 外的任何项、不 reload 除 nginx 外的任何服务 |

> 注：`/root/deploy/`、`/root/data/`（characters.json 等）、`/root/admin/` 经内容核对属于 faceseek 项目，**不是 investweb 残留**，已从删除清单剔除。

---

## 5. 本地实测内存峰值（关键阻塞项）

测量方法：Windows 上运行与 systemd timer 完全相同的命令，400~700 ms 采样整棵 python 进程树的 Working Set。

| 场景 | 命令 | 峰值 RSS | 耗时 |
| --- | --- | --- | --- |
| 新鲜度检查 / 已最新路径 | `python scripts/refresh_now.py` | **5,461 MB** | 13 s |
| 完整日更链路 | `python scripts/schedule_daily.py --date 2026-11-27 --findings composite --p8 always` | **4,764 MB** | 256 s |

该次日更结果：`11 个数据集 / 写入 371,203 行 / 门禁拦截 0 / cockpit snapshot rows=175`，链路本身健康。

### 5.1 内存去向（单数据集全量载入实测）

| 数据集 | 行数 | 全量载入后 RSS |
| --- | --- | --- |
| `moneyflow` | 8,533,426 | 4,315 MB |
| `stock_daily_basic` | 8,780,366 | 4,438 MB |
| `stock_daily` | 8,834,596 | 3,853 MB |
| `stock_daily_bwd` | 8,834,596 | 3,585 MB |
| `stock_adj_factor` | 8,814,818 | 3,444 MB |
| `stock_limit` | 8,903,470 | 3,411 MB |
| `margin_detail` | 5,603,904 | 2,456 MB |

根因两条：
1. `check_fresh.latest()` 只是为了取 `trade_date.max()`，却 `read_dataset("stock_daily")` **全量载入 8.83 M 行** → 单这一步就 3.9 GB（刷新路径 5.46 GB 峰值全部来自这里）。
2. research 各模块（`board_dimension`、`roles`、`p8_*`）对 `stock_daily_basic` / `moneyflow` / `margin_detail` 同样全量载入，滚动分位计算所需的实际窗口只有 250 交易日。

### 5.2 容量判定

```
服务器可用内存            2,143 MB
实测需求（峰值）       4,764 ~ 5,461 MB
缺口                   2,621 ~ 3,318 MB
```

**结论：现有代码原样部署到本机，日更必然被 OOM killer 杀掉。** 现成的 `MemoryMax` 护栏只能"让它优雅失败"，不能"让它跑通"。

### 5.3 四条路径（**请选一条**）

| 路径 | 做法 | 峰值预估 | 工期 | 风险 |
| --- | --- | --- | --- | --- |
| **A. 升配 8 GB（推荐）** | 百度云控制台改配置 → 重启 → 其余按原计划 | 无需改造 | 当天 | 最低；停机重启约 2~3 min |
| **B. 代码级削减** | ①`check_fresh.latest()` 改读 parquet 分区元数据（**语义零影响，直接省 4 GB**）②DuckDB `memory_limit=1GB` + `temp_directory` 落盘 ③日更拆 4 个独立进程 + 阶段 `gc.collect()`（④如需再降，research 层改 310 交易日窗口读，但要重跑 P4~P8 对账） | ①②③ 后估 1.5~2.0 GB；加 ④ 后 ≤1.2 GB | 1~1.5 天 | ①② 安全；④ 触碰研究层读入口径，**必须重新出验收报告** |
| **C. 混合（服务器只读）** | 服务器只放 research+findings+index_daily（122 MB），每日由本地算完 rsync | <400 MB | 半天 | 零代码风险，但**违背"服务器独立运行"目标**，依赖本地开机 |
| D. 4 GB swap 硬扛 | 建 swap + 日更加 `nice`/`MemorySwapMax` | 需换出 ≥2.7 GB | 1 h | panda/DuckDB 聚合剧烈换页，256 s 预估 30 min+，且随时可能被 OOM 打断。**不推荐** |

> 建议：**A**。若不能升配，退 **B 的 ①②③**（不动研究口径，先上线，再看是否需要 ④）。
> 无论如何，4 GB swap 都建议建（防猝死），但它是安全网，不是解决方案。

---

## 6. Invest 2.0 拟用部署参数

| 项 | 取值 | 理由 |
| --- | --- | --- |
| 根目录 | `/opt/invest2`（当前不存在，干净） | 全新独立目录 |
| 运行用户 | 新建系统用户 `invest2:invest2` | investweb 当年用 root 跑，本次降权 |
| 虚拟环境 | `/opt/invest2/.venv`（Python 3.12.3 系统自带） | 独立 venv |
| 后端端口 | `127.0.0.1:8010` | 避开 8000/8100/3000；只绑回环，不新增 ufw |
| 服务名 | `invest2-api.service` | 与 investdata-api / investweb 不冲突 |
| 定时器 | `invest2-refresh.timer` + `invest2-refresh.service` | `OnCalendar=Mon..Fri 16:30` 与 `Mon..Fri 19:30` 两行 |
| 降优 | `Nice=10`、`IOSchedulingClass=idle` | 不抢占 investdata/faceseek |
| Nginx 配置 | **新增** `/etc/nginx/conf.d/invest2.conf`（现为空目录，`nginx.conf` 已 include） | 不碰主配置，不碰 sites-enabled/foceseek |
| 域名 | 复用 `invest.mengrengjiu.com`（DNS 已解析到 180.76.54.211） | 证书有效期至 2027-02-17（剩 81 天） |
| 证书 | 复用 `/etc/letsencrypt/live/invest.mengrengjiu.com/`，并在新配置中保留 `location /.well-known/acme-challenge/ { root /var/www/certbot; }` | 续期方式是 webroot，**这一行漏了续期就会失败** |
| 访问保护 | Basic Auth，密码文件 `/etc/nginx/.htpasswd-invest2`（需装 `apache2-utils`） | 公网可访问，必须加密码 |
| IP 直连 | `http://180.76.54.211` → 反代 8010（同样命中 Basic Auth） | 便于排查 |

---

## 7. 迁移数据清单（约 2.55 GB，排除 `data/raw`）

| 目录 | 体积 | 用途 |
| --- | --- | --- |
| `data/normalized/` | 2.4 G | 方案 B 服务器自算的历史底仓（stock_daily 267 M、stock_daily_basic 530 M、moneyflow 697 M、margin_detail 225 M…） |
| `data/research/` | 95 M | 板指/广度/分位/角色/展示快照（API 直接引用） |
| `data/findings/` | 23 M | 复合信号 / ETF 映射 / P8 表 |
| `data/meta.db` | 34 M | SQLite 状态库（sync_state 幂等、ingestion_runs） |
| `config/` + 代码 + `frontend/dist` | ~10 M | — |
| **合计** | **≈ 2.56 GB** | 排除 `data/raw`（3.8 G，仅审计回放用）、`data/logs`（2.5 M） |

传输方式：本地 `tar` 打包 → `scp` 上传 → 服务器解包（不用逐文件 rsync，避免几万小文件拖慢）。按 2.5 G / 常规 5 MB/s 上行估 ≈ 8~10 min。

服务器 `.env`：沿用本地键名（`TUSHARE_TOKEN`、`DATA_DIR=/opt/invest2/data`、`TUSHARE_API_URL`、限速/重试参数），落盘权限 `600`，属主 `invest2:invest2`。

---

## 8. 待你确认的 4 项决策

| # | 决策项 | 我的建议 |
| --- | --- | --- |
| ① | **内存路径选 A / B / C / D** | **A（升配 8 GB）**；不能升配则 B 的 ①②③ |
| ② | Basic Auth 用户名与密码 | 用户名 `invest`，密码我用 16 位随机串生成并在第二步回执里给你（不落盘到明文文件） |
| ③ | `invest.db`（83 MB，另 477 MB 备份）是否先下载到本地留档再删 | 建议先 `scp` 回本地 `D:\Invest2\_legacy\investweb\` 再删；若确认无用则直接随目录删 |
| ④ | 是否复用 `invest.mengrengjiu.com` + 现有证书 | 建议复用（省一次证书申请，且续期链路已通） |

> 另有 2 条已默认执行、如不同意请指出：
> - 归档 `/root/investweb-code-*.tgz` 与 `/root/investweb.conf.bak-before-8080` 到 `/root/archive-investweb-20261127/`（**不删**）；
> - 新建 4 GB `/swapfile`（`vm.swappiness` 调至 10），无论选哪条内存路径都建。

---

## 9. 第二步执行顺序（预演，待"确认执行"）

```
0. 备份：tar /etc/nginx/sites-available/investweb + investweb.service + ufw status → /root/archive-investweb-20261127/
1. systemctl disable --now investweb.service
2. rm /etc/systemd/system/investweb.service && systemctl daemon-reload
3. rm /etc/nginx/sites-enabled/investweb && rm /etc/nginx/sites-available/investweb
4. nginx -t            # 必须 OK
5. systemctl reload nginx
6. ufw delete 8 && ufw delete 4        # 只删 8000 两条
7. rm -rf /opt/investweb && rm -f /var/log/investweb.log
8. 取证：确认 :8000 已消失，faceseek(:3000/:443)、investdata(:8100)、bcm(:781)、has(:428) 全部存活
9. 建 swap 4 G → 建用户 invest2 → /opt/invest2 → venv → pip(内网镜像 mirrors.baidubce.com 已验证 200)
10. 迁移 2.56 GB 数据 + 代码 + frontend/dist → .env(600)
11. 按 §8① 结论落地内存守卫（DuckDB limit / 分阶段 / MemoryMax）
12. 装 invest2-api.service(8010) → 启 → curl 自检
13. 装 invest2-refresh.timer(16:30 + 19:30) → 手动 trigger 一次验证
14. 新增 /etc/nginx/conf.d/invest2.conf（含 acme location + Basic Auth）→ nginx -t → reload
15. 终检：https://invest.mengrengjiu.com 8 个路由 + 驾驶舱；对照第 1 步记录的其他项目端口/服务全部存活
```

---

**清单到此为止，第一步（只读盘点）结束。等你回「确认执行」并指定 §8 的 ①③ 两项，我再动服务器。**
