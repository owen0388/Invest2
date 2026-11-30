# Invest 2.0 上线 · 方案 C 执行手册（本地算 / 线上只读展示）

- 定稿时间：2026-11-28
- 决策：**方案 C**。本地 Windows 跑完整研究链路，服务器只做「同步 + 只读展示」。
- 取代：第一步清单里的「方案 B（服务器独立运行）」。第一步的**盘点结论与清理清单继续有效**，仅部署形态变化。
- **执行状态：已于 2026-11-28 11:36 上线** → 实际执行结果与偏差见 `docs/DEPLOY_INVEST2_GO_LIVE_20261128.md`。与下文的三处差异：①**不启用 Basic Auth**（公开访问）；②investWeb 主体在上线前已被清理，本次只补 4 项残渣；③nginx 1.24 必须写 `listen 443 ssl http2;`，不能用 `http2 on;`。

---

## 1. 为什么改 C 是合理的（实测支撑）

| 对比项 | 方案 B（服务器自算） | 方案 C（本方案） |
| --- | --- | --- |
| 服务器内存需求 | **4,764 ~ 5,461 MB**（实测峰值） | **< 400 MB**（只读 parquet） |
| 本机可用内存 | 2,143 MB → 必然 OOM | 富余 1.7 GB |
| 服务器需装的依赖 | 全量 + Tushare 出网 + token | 仅 fastapi/uvicorn/duckdb/pandas |
| 服务器要写的目录 | `data/` 全量可写 + 2.5 GB 底仓 | 只有 `data/logs` 与空 `meta.db` |
| 敏感信息 | Tushare token 要落到服务器 | **token 不进服务器** |
| 更新时延 | 自动 | 手动一键（数据本身是 T+0 收盘后才有，低频） |

一条结论：本机 256 s 的日更放到 2 核机器上跑不动，而看板本身是低频查看的，没有理由为它付这代价。

---

## 2. 架构

```
[本地 Windows D:\Invest2]
   refresh_now.py  →  产出 data/research + data/findings + data/normalized/index_daily
        │
        └─ deploy\publish.ps1 （= refresh + tar + scp + rsync）
                 │  SSH 密钥（root@180.76.54.211）
                 ▼
[服务器 180.76.54.211]
   /opt/invest2/
     backend/            ← 只读代码
     frontend/dist/      ← 静态资源
     data/research|findings|normalized/index_daily   ← 每次原子替换
     data/logs/          ← 唯一可写目录
     .venv/
   systemd: invest2-api.service  → 127.0.0.1:8010（User=invest2, MemoryMax=700M）
   nginx:   /etc/nginx/conf.d/invest2.conf → https://invest.mengrengjiu.com（Basic Auth）
```

**服务器上没有任何定时计算任务**，因此不部署 `invest2-refresh.timer`（原方案 B 的 16:30/19:30 双触发取消）。更新由本地 `publish.ps1` 触发。

---

## 3. 服务器变更清单

### 3.1 新增（全部为新文件/新目录，不与任何现存项目交叉）

| 对象 | 精确路径 |
| --- | --- |
| 部署根目录 | `/opt/invest2`（当前不存在） |
| 运行用户 | `invest2`（系统用户，`/bin/bash`，home=`/opt/invest2`） |
| 虚拟环境 | `/opt/invest2/.venv` |
| 数据 | `/opt/invest2/data/{research,findings,normalized/index_daily,logs}` |
| 服务 | `/etc/systemd/system/invest2-api.service` |
| Nginx | `/etc/nginx/conf.d/invest2.conf`（该目录当前为空） |
| 密码文件 | `/etc/nginx/.htpasswd-invest2` |
| Swap | `/swapfile` 4 G + `/etc/fstab` 追加一行 + `vm.swappiness=10` |
| SSH 公钥 | `/root/.ssh/authorized_keys` **追加**本地 `id_ed25519.pub`（先备份原文件） |

### 3.2 删除（investWeb，逐条对应第一步清单编号）

| 清单编号 | 对象 |
| --- | --- |
| S1 | `investweb.service`（`disable --now` + 删 `/etc/systemd/system/investweb.service`） |
| N1/N2 | `/etc/nginx/sites-enabled/investweb`、`/etc/nginx/sites-available/investweb` |
| U1/U2 | ufw `8000/tcp` 的 v4 与 v6 两条 |
| D1~D4 | `/opt/investweb`（821 M，含 `invest.db` 83 M、`-wal` 25 M、`backups` 477 M） |
| D5 | `/var/log/investweb.log`（2.9 M） |

### 3.3 只归档不删

`/root/investweb-code-20261121-231447.tgz`、`/root/investweb.conf.bak-before-8080` → `/root/archive-investweb-20261127/`

### 3.4 绝对不动（复核用）

`/etc/nginx/nginx.conf`、`/etc/nginx/sites-available/{default,faceseek}`、`/opt/investdata`（6.7 G）、`investdata-api.service`、`investdata-daily.{timer,service}`、`pm2-faceseek.service`、`/opt/faceseek`、`/opt/{heyeAgent,bcm-agent,bsm-agent,avalokita}`、`/etc/cron.d/*`、root crontab、`/etc/letsencrypt/`、`/var/www/certbot`、`/opt/investweb` 之外的任何 `/opt/*` 目录。

---

## 4. 第二步执行序列（收到「确认执行」后逐条跑）

> 约定：每条 `nginx -t` 通过才 `reload`；任何一步失败立即停手并回报，不猜测继续。

### A. 取证与备份

```bash
mkdir -p /root/archive-investweb-20261127
cp -a /etc/nginx/sites-available/investweb        /root/archive-investweb-20261127/
cp -a /etc/systemd/system/investweb.service       /root/archive-investweb-20261127/
ufw status numbered                             > /root/archive-investweb-20261127/ufw-before.txt
mv /root/investweb-code-*.tgz /root/investweb.conf.bak-before-8080 /root/archive-investweb-20261127/
ss -tlnp > /root/archive-investweb-20261127/ports-before.txt
systemctl list-units --type=service --state=running > /root/archive-investweb-20261127/services-before.txt
```

### B. 停掉并删除 investWeb

```bash
systemctl disable --now investweb.service
rm -f /etc/systemd/system/investweb.service
systemctl daemon-reload
rm -f /etc/nginx/sites-enabled/investweb /etc/nginx/sites-available/investweb
nginx -t                                  # 必须 successful
systemctl reload nginx
ufw status numbered                       # 重新确认 8000 两条的编号后再删
ufw delete <v6编号> ; ufw delete <v4编号>
rm -rf /opt/investweb
rm -f /var/log/investweb.log
```

### C. 系统准备（新增，不修改既有项目）

```bash
# 4 GB swap
fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
sysctl -w vm.swappiness=10
grep -q '^vm.swappiness' /etc/sysctl.conf || echo 'vm.swappiness=10' >> /etc/sysctl.conf

# 独立用户与目录
useradd --system --create-home --home-dir /opt/invest2 --shell /bin/bash invest2 || true
mkdir -p /opt/invest2/data/{research,findings,logs} /opt/invest2/data/normalized/index_daily

# 免密（本地公钥追加，不动其它行）
cp -a /root/.ssh/authorized_keys /root/.ssh/authorized_keys.bak-20261128 2>/dev/null || true
mkdir -p /root/.ssh && chmod 700 /root/.ssh && touch /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys
# 追加本地 D:\Users\owen0\.ssh\id_ed25519.pub 的整行
```

### D. 依赖安装

```bash
cd /opt/invest2 && python3 -m venv .venv
.venv/bin/pip install -U pip -q
.venv/bin/pip install -r requirements.txt -q      # 走内网镜像 mirrors.baidubce.com（已验证 200）
.venv/bin/python -c "import duckdb,fastapi,pandas,pyarrow;print('deps ok')"
```

### E. 数据与代码上传（本地执行）

```powershell
.\deploy\sync_to_server.ps1 -Full          # 472 文件 / 125 MB 原始（research+findings+index_daily+backend+frontend）
```

`meta.db` 不同步：服务器自建空库，避免拷到写入中的 WAL 文件。

### F. 配置与环境

```bash
cat > /opt/invest2/.env <<'ENV'
DATA_DIR=/opt/invest2/data
LOG_LEVEL=INFO
ENV
chmod 600 /opt/invest2/.env
chown -R invest2:invest2 /opt/invest2
```

> 服务器 `.env` **不含** `TUSHARE_TOKEN`——线上不采集，最小权限。

### G. 后端服务

```bash
install -m 644 /opt/invest2/deploy/invest2-api.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now invest2-api
sleep 3 && curl -s http://127.0.0.1:8010/health | head -c 400
```

### H. Nginx + Basic Auth

```bash
PASS=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-16)
printf 'invest:%s\n' "$(openssl passwd -apr1 "$PASS")" > /etc/nginx/.htpasswd-invest2
chmod 640 /etc/nginx/.htpasswd-invest2 && chown root:www-data /etc/nginx/.htpasswd-invest2
install -m 644 /opt/invest2/deploy/invest2-nginx.conf /etc/nginx/conf.d/invest2.conf
nginx -t && systemctl reload nginx
echo "BasicAuth 密码：$PASS"     # 只在此处回执给你，不落明文文件
```

### I. 上线自检

1. `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8010/health` → 200
2. 无密码访问 `https://invest.mengrengjiu.com/api/meta/status` → **401**（认证生效）
3. 带密码访问 → 200，返回最新 `trade_date`
4. `/app`、`/api/radar`、`/api/cockpit`、`/api/rankings/boards`、`/api/rankings/etfs`、`/api/rankings/stocks`、`/api/shadow/ledger`、`/api/methodology` 全部 200
5. 对照 `ports-before.txt` 逐项确认：`3000`(faceseek)、`8100`(investdata)、`781`(bcm)、`428`(has)、`80/443/22` 全部存活；`8000` 已消失
6. `systemctl is-active investdata-api pm2-faceseek` → 均 active
7. `df -h` 磁盘占用变化（预期 -821 M）、`free -h` 确认 swap 4 G 已挂

### J. 回滚

| 失败点 | 回滚 |
| --- | --- |
| 后端起不来 | `systemctl stop invest2-api`，看 `data/logs/api.err.log` |
| Nginx 配置错 | 删 `/etc/nginx/conf.d/invest2.conf` → `nginx -t` → `reload` |
| 想恢复 investWeb | `/root/archive-investweb-20261127/` 里有 service + nginx 原件；`invest.db` 需从本地 `_legacy` 备份回填（见决策②） |

---

## 5. 日常运维（本地一条命令）

```powershell
cd D:\Invest2
.\deploy\publish.ps1            # 补数据 + 推送（16:30 后发现当天数据未发布会自动跳过并提示）
.\deploy\publish.ps1 -SkipRefresh   # 只推
```

- 服务器无需重启，DuckDB 下一请求即读新 parquet（rsync 单文件 rename 原子替换）。
- 如需自动化，可后置一个 Windows 计划任务（工作日 16:40 / 19:40 各一次调用 `publish.ps1`），一条命令可撤销；当前按你的要求**不注册**。

---

## 6. 与第一步清单的衔接

- §3 清理清单：**全部保留有效**，执行顺序见本文 §4-B。
- §5 内存结论：仍然成立，但方案 C 下不再是阻塞项（服务器只跑只读 API）。
- §6 部署参数：端口 8010、服务名 `invest2-api.service`、`/opt/invest2`、独立 venv **沿用**；域名与证书复用**沿用**；原 `invest2-refresh.timer` **取消**。
- §8 决策①②③④：②③④ 仍需你确认，① 已由"选 C"回答。
