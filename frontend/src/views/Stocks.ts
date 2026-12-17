/** 模块 2-3：个股全榜（明确不设单一买入分）。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, toRefs, watch } from "vue";
import { api, isAbortError } from "../api";
import type { BoardRow, MarketRegime, StockRow } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import MarketRegimeBar from "../components/MarketRegimeBar";
import { moneyFromQian, moneyFromWan, num, pct, roleList, roleNames, riskList, score, valueTone } from "../lib/format";
import { navigate } from "../lib/router";
import { isReplayMode, showFuture } from "../lib/replay";
import { resetStocksState, stocksState } from "../lib/viewState";

export default defineComponent({
  name: "StocksView",
  components: { DataTable, MarketRegimeBar },
  setup() {
    const rows = ref<StockRow[]>([]);
    const marketRegime = ref<MarketRegime | null>(null);
    const total = ref(0);
    const error = ref("");
    const boards = ref<BoardRow[]>([]);
    const {
      boardId, role, rhythm, riskOnly, dedup, qualityOnly, keyword, sort, order, page,
    } = toRefs(stocksState);
    const pageSize = 100;
    let ac: AbortController | null = null;
    let kwTimer: ReturnType<typeof setTimeout> | null = null;
    let shouldRestoreScroll = stocksState.scrollY > 0;

    async function loadBoards() {
      try {
        const res = await api.boards({ sort: "strength_pct", order: "desc", limit: 500 });
        boards.value = res.rows;
      } catch {
        boards.value = [];
      }
    }

    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        const res = await api.stocks({
          board_id: boardId.value || undefined,
          role: role.value || undefined,
          rhythm: rhythm.value || undefined,
          risk: riskOnly.value ? "1" : undefined,
          dedup: dedup.value ? "true" : "false",
          quality_only: qualityOnly.value ? "true" : "false",
          keyword: keyword.value.trim() || undefined,
          sort: sort.value, order: order.value, limit: pageSize,
          offset: (page.value - 1) * pageSize,
        }, ac.signal);
        rows.value = res.rows;
        total.value = res.total;
        if (res.market_regime) marketRegime.value = res.market_regime;
        if (shouldRestoreScroll) {
          shouldRestoreScroll = false;
          const y = stocksState.scrollY;
          window.requestAnimationFrame(() => window.scrollTo(0, y));
        }
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(() => {
      void Promise.all([loadBoards(), load()]);
    });
    onBeforeUnmount(() => {
      stocksState.scrollY = window.scrollY;
      ac?.abort();
      if (kwTimer) clearTimeout(kwTimer);
    });
    function resetFilters() {
      resetStocksState();
      void load();
    }
    watch([boardId, role, rhythm, riskOnly, dedup, qualityOnly, sort, order], () => {
      page.value = 1;
      void load();
    });
    watch(keyword, () => {
      if (kwTimer) clearTimeout(kwTimer);
      kwTimer = setTimeout(() => {
        page.value = 1;
        void load();
      }, 300);
    });
    const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));
    function goPage(next: number) {
      const clamped = Math.max(1, Math.min(totalPages.value, next));
      if (clamped !== page.value) {
        page.value = clamped;
        void load();
      }
    }
    const stockRowKey = (r: Record<string, unknown>) => `${r.board_id ?? ""}@${r.ts_code ?? ""}`;
    function openCompany(key: unknown) {
      stocksState.scrollY = window.scrollY;
      const s = String(key ?? "");
      const code = s.includes("@") ? s.split("@")[1] : s;
      if (code) navigate("company", code);
    }

    const boardNameMap = computed(() => {
      const m: Record<string, string> = {};
      for (const b of boards.value) m[b.board_id] = b.board_name;
      return m;
    });

    const epTone = (v: number | null | undefined): string => {
      if (v === null || v === undefined || !Number.isFinite(v)) return "tone-na";
      const pctVal = v <= 1 ? v * 100 : v;
      if (pctVal >= 80) return "tone-cheap";      // 高 EP = 低估值（便宜）
      if (pctVal <= 20) return "tone-expensive";  // 低 EP = 高估值（偏贵）
      return "tone-mid";
    };

    const baseColumns: Column[] = [
      { key: "ts_code", label: "代码", width: "84px" },
      { key: "name", label: "名称", width: "80px", ellipsis: true },
      {
        key: "board_id", label: "所属板块", width: "92px", ellipsis: true,
        format: (r) => boardNameMap.value[String(r.board_id ?? "")] || String(r.board_id ?? "–"),
      },
      {
        key: "role_tags", label: "角色", width: "96px", ellipsis: true,
        format: (r) => roleNames(r.role_tags as string, "/"),
        tone: (r) => (roleList(r.role_tags as string).includes("leader") ? "danger-cell" : ""),
      },
      {
        key: "rhythm_label", label: "入场节奏 / 策略", width: "162px", ellipsis: true,
        format: (r) => (
          r.strategy_label ? String(r.strategy_label)
          : r.rhythm_code === "GOLDEN_CAPITULATION" ? "★ 黄金冰点"
          : r.is_prime_right ? String(r.prime_right_tag || "★ 优选右侧")
          : String(r.rhythm_label || "–")
        ),
        tone: (r) => {
          if (r.rhythm_code === "SHORT_OVERHEAT") return "warn-cell";
          if (r.strategy_label || r.is_prime_right || r.rhythm_code === "GOLDEN_CAPITULATION" || r.rhythm_code === "CAPITULATION" || r.rhythm_code === "LEFT_TRIAL" || r.rhythm_code === "RIGHT_SWEET") return "ok";
          return "";
        },
      },
      {
        key: "board_sync_tag", label: "共振 / 胜率与中位涨幅", width: "228px", ellipsis: true,
        format: (r) => String(r.strategy_summary || r.board_sync_tag || r.prime_right_horizons || "—"),
        tone: (r) => {
          if (r.board_sync_tone === "risk" && !r.strategy_summary) return "danger-cell";
          if (r.board_sync_tone === "edge" && !r.strategy_summary) return "warn-cell";
          if (r.strategy_summary || r.board_sync_tone === "left" || r.board_sync_tone === "trend" || r.is_prime_right) return "ok";
          return "";
        },
      },
      {
        key: "risk_tags", label: "排雷", width: "120px", ellipsis: true,
        format: (r) => riskList(r.risk_tags as string).join("、") || "—",
        tone: (r) => (riskList(r.risk_tags as string).length ? "warn-cell" : ""),
      },
      {
        key: "composite_score", label: "综合赔率", align: "right", width: "74px",
        hint: "7年实证4维综合分（0-100，越高赔率越优；右侧池首选排序）",
        format: (r) => (r.composite_score === null || r.composite_score === undefined ? "–" : Number(r.composite_score).toFixed(1)),
        tone: (r) => ((r.composite_score as number) >= 70 ? "ok" : (r.composite_score as number) <= 30 ? "warn-cell" : ""),
      },
      {
        key: "valuation_odds", label: "综合估值", align: "right", width: "74px",
        hint: "BP 50% + EP 25% + 自身3年PB低位 25%（越高越便宜；冰点池首选排序，60日首尾差+17.5%）",
        format: (r) => (r.valuation_odds === null || r.valuation_odds === undefined ? "–" : Number(r.valuation_odds).toFixed(1)),
        tone: (r) => ((r.valuation_odds as number) >= 70 ? "tone-cheap" : (r.valuation_odds as number) <= 25 ? "tone-expensive" : ""),
      },
      {
        key: "ret20", label: "20日涨跌", align: "right",
        format: (r) => pct(r.ret20 as number), tone: (r) => ((r.ret20 as number) >= 0 ? "up" : "down"),
      },
      { key: "dd20", label: "20日回撤", align: "right", format: (r) => pct(r.dd20 as number) },
      {
        key: "pb_pct", label: "PB分位", align: "right",
        format: (r) => score(r.pb_pct as number), tone: (r) => valueTone(r.pb_pct as number),
      },
      {
        key: "ep_pct", label: "EP分位", align: "right",
        hint: "EP = 1/PE_TTM；分位越高代表估值越便宜（绿），越低代表越贵（红）",
        format: (r) => score(r.ep_pct as number), tone: (r) => epTone(r.ep_pct as number),
      },
      { key: "circ_mv", label: "流通市值", align: "right", format: (r) => moneyFromWan(r.circ_mv as number) },
      { key: "amt20", label: "20日均额", align: "right", format: (r) => moneyFromQian(r.amt20 as number) },
      {
        key: "v_close_fwd", label: "展示价", align: "right",
        hint: "动态前复权（v_close_fwd），与回测后复权口径分离",
        format: (r) => num(r.v_close_fwd as number),
      },
    ];

    const columns = computed<Column[]>(() => {
      if (!isReplayMode.value || !showFuture.value) return baseColumns;
      return [
        ...baseColumns,
        {
          key: "fwd5_ret", label: "后5日实测", align: "right",
          format: (r) => pct(r.fwd5_ret as number),
          tone: (r) => (r.fwd5_ret === null || r.fwd5_ret === undefined ? "" : (r.fwd5_ret as number) >= 0 ? "up" : "down"),
        },
        {
          key: "fwd20_ret", label: "后20日实测", align: "right",
          format: (r) => pct(r.fwd20_ret as number),
          tone: (r) => (r.fwd20_ret === null || r.fwd20_ret === undefined ? "" : (r.fwd20_ret as number) >= 0 ? "up" : "down"),
        },
      ];
    });

    const leaderWarn = computed(() =>
      rows.value.filter((r) => roleList(r.role_tags).includes("leader")).length,
    );

    return {
      rows, total, marketRegime, error, boards, boardId, role, rhythm, riskOnly, dedup, qualityOnly, keyword, sort, order,
      columns, load, resetFilters, leaderWarn, loadBoards, page, totalPages, goPage, stockRowKey, openCompany,
    };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>个股全榜</h1>
          <p class="sub">角色是结构化标签，不是评分；<strong>本页不设任何单一买入分</strong></p>
        </div>
        <div class="head-meta"><span>共 {{ total }} 条</span></div>
      </header>

      <div class="callout danger">
        <strong>领涨龙头 = 追涨反转风险区</strong>：P7 实证领涨龙头组合毛超额 −13.5%~−20.9%（不含成本），
        在 A 股个股层面 1 个月动量表现为反转。此标签用于<strong>提示风险</strong>，不是买入候选。
        当前列表中带「领涨龙头」标签 {{ leaderWarn }} 条。
      </div>

      <MarketRegimeBar v-if="marketRegime" :regime="marketRegime" :slim="true" />

      <div class="filters">
        <label>板块
          <select v-model="boardId">
            <option value="">全市场（同一股票可能重复出现）</option>
            <option v-for="b in boards" :key="b.board_id" :value="b.board_id">
              {{ b.board_name }}（{{ b.caliber === 'csi_exact' ? '中证' : '申万' }} {{ b.level }}）
            </option>
          </select>
        </label>
        <label>角色
          <select v-model="role">
            <option value="">全部</option>
            <option value="leader">领涨龙头（追涨风险）</option>
            <option value="core">核心中军</option>
            <option value="elastic">业绩弹性</option>
            <option value="follow">板块跟随</option>
            <option value="excluded">财务排雷</option>
          </select>
        </label>
        <label>入场节奏
          <select v-model="rhythm">
            <option value="">全部节奏 / 策略</option>
            <option value="GOLDEN_CAP_PRO">★ 黄金冰点 Pro（股息超大单/低估质优 · 20日74~77%）</option>
            <option value="QOQ_INFLECTION">★ 真单季扣非环比与斜率拐点（周期/全A · 120日55~57%）</option>
            <option value="PRIME_RIGHT_PRO">★ 优选右侧 Pro（多头均线/业绩加速/高股息 · 雷1.3%）</option>
            <option value="PR_S5">★ 优选右侧·缩量回踩低估（0~3%+缩量+估值结构≥70）</option>
            <option value="PR_LEAD">★ 优选右侧·低位板块领涨（板块低位+个股缩量）</option>
            <option value="PR_MA60">★ 优选右侧·精准回踩MA60（紧贴线上0~2.5%）</option>
            <option value="PR_MA60_RECLAIM">★ 优选右侧·轻穿MA60快收（1~3日轻穿快速收回）</option>
            <option value="PR_PULLBACK">★ 优选右侧·缩量回踩非高位（60日&lt;20%+PASS）</option>
            <option value="PRIME_RIGHT">★ 优选右侧（以上全部合并）</option>
            <option value="DIVIDEND_DIP">★ 高股息深度低估买阴（红利压舱石 · 60日58.7%）</option>
            <option value="PANIC_PULLBACK">★ 强趋势大盘急跌倒车接人（20日58.3%）</option>
            <option value="PEAD_ACCEL">★ PEAD财报双加速波段（60日P75 +17%）</option>
            <option value="GOLDEN_CAPITULATION">黄金冰点（全量）</option>
            <option value="CAPITULATION">极限冰点抄底</option>
            <option value="LEFT_TRIAL">左侧止跌试错</option>
            <option value="RIGHT_SWEET">普通右侧（全部温和启动）</option>
            <option value="SHORT_OVERHEAT">急涨乖离·等回踩</option>
            <option value="BEAR_WEAK">下跌通道·忌接飞刀</option>
          </select>
        </label>
        <label>排序
          <select v-model="sort">
            <option value="composite_score">4维实证综合分（推荐·右侧首选）</option>
            <option value="valuation_odds">综合估值赔率（推荐·冰点抄底首选）</option>
            <option value="fundamental_accel">景气加速度（营收/扣非/ROE）</option>
            <option value="dv_ratio">股息率 (TTM)</option>
            <option value="ret20_pct">20日涨幅分位</option>
            <option value="pb_pct">PB分位</option>
            <option value="ep_pct">EP分位</option>
            <option value="amt_pct">流动性分位</option>
            <option value="circ_mv">流通市值</option>
          </select>
        </label>
        <label>方向
          <select v-model="order">
            <option value="desc">降序</option>
            <option value="asc">升序</option>
          </select>
        </label>
        <label class="inline"><input type="checkbox" v-model="dedup" /> 按股票去重</label>
        <label class="inline"><input type="checkbox" v-model="qualityOnly" /> 仅看优质流动股（剔ST/排雷/均额≥5000万）</label>
        <label class="inline"><input type="checkbox" v-model="riskOnly" /> 只看带排雷标签</label>
        <label>搜索
          <input v-model="keyword" placeholder="代码或名称" @keyup.enter="load" />
        </label>
        <button class="btn" @click="load">查询</button>
        <button class="btn ghost" type="button" @click="resetFilters">重置筛选</button>
      </div>

      <div class="panel">
        <p class="hint-line">
          分位列均为<strong>状态分位（0–100），非预测收益</strong>；PB 分位越高越贵，EP 分位越高越便宜。
          排雷原因来自 P1 已落盘的 PIT 字段（ST / 预亏 / 扣非为负 / 高负债 / 经营现金流为负）。
        </p>
        <div v-if="error" class="danger">{{ error }}</div>
        <DataTable :columns="columns" :rows="rows" :row-key="stockRowKey" :clickable="true" @row-click="openCompany" />
        <div v-if="totalPages > 1" class="filters" style="margin-top: 10px; justify-content: flex-end;">
          <button class="btn" :disabled="page <= 1" @click="goPage(page - 1)">上一页</button>
          <span class="muted">第 {{ page }} / {{ totalPages }} 页（共 {{ total }} 条）</span>
          <button class="btn" :disabled="page >= totalPages" @click="goPage(page + 1)">下一页</button>
        </div>
      </div>
    </section>
  `,
});
