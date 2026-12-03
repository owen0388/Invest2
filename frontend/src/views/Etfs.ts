/** 模块 2-2：ETF 全榜。 */
import { defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { EtfRow } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import { navigate } from "../lib/router";
import { moneyFromQian, num, pct, score, scoreTone } from "../lib/format";

export default defineComponent({
  name: "EtfsView",
  components: { DataTable },
  setup() {
    const rows = ref<EtfRow[]>([]);
    const total = ref(0);
    const error = ref("");
    const caliber = ref("");
    const sort = ref("ret20");
    const order = ref("desc");
    const premiumCap = ref("");

    let ac: AbortController | null = null;
    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        const res = await api.etfs({
          caliber: caliber.value || undefined,
          sort: sort.value, order: order.value, limit: 200,
          max_premium: premiumCap.value === "" ? undefined : Number(premiumCap.value),
        }, ac.signal);
        rows.value = res.rows;
        total.value = res.total;
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => ac?.abort());
    watch([caliber, sort, order, premiumCap], load);

    const columns: Column[] = [
      { key: "etf_code", label: "ETF", width: "86px" },
      { key: "etf_name", label: "名称", width: "148px", ellipsis: true },
      {
        key: "board_name", label: "所属板块", width: "120px", ellipsis: true,
        format: (r) => `${r.board_name ?? "–"}（${r.caliber === "csi_exact" ? "中证" : "申万"} ${r.level}）`,
      },
      {
        key: "strength_pct", label: "板块强度", align: "right",
        format: (r) => score(r.strength_pct as number), tone: (r) => scoreTone(r.strength_pct as number),
      },
      {
        key: "ret20", label: "20日动量", align: "right",
        format: (r) => pct(r.ret20 as number), tone: (r) => ((r.ret20 as number) >= 0 ? "up" : "down"),
      },
      {
        key: "ret60", label: "60日动量", align: "right",
        format: (r) => pct(r.ret60 as number), tone: (r) => ((r.ret60 as number) >= 0 ? "up" : "down"),
      },
      { key: "dd20", label: "20日回撤", align: "right", format: (r) => pct(r.dd20 as number) },
      { key: "overlap", label: "纯度", align: "right", format: (r) => pct(r.overlap as number) },
      { key: "amt20", label: "20日均额", align: "right", format: (r) => moneyFromQian(r.amt20 as number) },
      {
        key: "premium", label: "折溢价", align: "right",
        hint: "收盘价 / 单位净值 − 1；高于 +3% 标红预警",
        format: (r) => pct(r.premium as number, 2),
        tone: (r) => ((r.premium as number) > 0.03 ? "danger-cell" : ((r.premium as number) < -0.03 ? "warn-cell" : "")),
      },
      {
        key: "board_deviation", label: "对板指偏离", align: "right",
        hint: "ETF 与板指日收益差的 60 日标准差（年化）；含成分差异与折溢价，不是跟踪误差",
        format: (r) => pct(r.board_deviation as number),
      },
      {
        key: "cost_hint_annual", label: "实现成本", align: "right",
        format: (r) => pct(r.cost_hint_annual as number, 1),
        hint: "历史 IS 段 ETF 净超额落后板指的幅度（含无 ETF 可执行时的现金空位），不是单只 ETF 费率",
      },
    ];

    return { rows, total, error, caliber, sort, order, premiumCap, columns, load, navigate };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>ETF 全榜</h1>
          <p class="sub">只列出能映射到板块的 ETF；未覆盖的板块在雷达页标为「不可执行」，不此处凑数</p>
        </div>
        <div class="head-meta"><span>共 {{ total }} 只</span></div>
      </header>

      <div class="filters">
        <label>口径
          <select v-model="caliber">
            <option value="">全部</option>
            <option value="csi_exact">中证精确</option>
            <option value="sw_upper_bound">申万上界</option>
          </select>
        </label>
        <label>排序
          <select v-model="sort">
            <option value="ret20">20日动量</option>
            <option value="ret60">60日动量</option>
            <option value="amt20">20日均额</option>
            <option value="premium">折溢价</option>
            <option value="board_deviation">对板指偏离</option>
            <option value="strength_pct">板块强度</option>
          </select>
        </label>
        <label>方向
          <select v-model="order">
            <option value="desc">降序</option>
            <option value="asc">升序</option>
          </select>
        </label>
        <label>折溢价上限
          <select v-model="premiumCap">
            <option value="">不限</option>
            <option value="0.01">≤ 1%</option>
            <option value="0.03">≤ 3%</option>
          </select>
        </label>
      </div>

      <div class="panel">
        <p class="hint-line">
          ETF 收益为<strong>复权（全收益）</strong>口径；板块强度列为状态分位（0–100），非预测收益。
          历史 IS 段 ETF 相对板指落后约 3.4pp/年（多数来自无 ETF 可执行时的现金空位），勿按板指收益直接外推。
          「对板指偏离」不是跟踪误差——它含成分差异与折溢价，详见「口径与声明」页。
        </p>
        <div v-if="error" class="danger">{{ error }}</div>
        <DataTable :columns="columns" :rows="rows" row-key="etf_board_key" clickable
                   @row-click="(id) => navigate('board', String(String(id).split('@')[1] || ''))" />
      </div>
    </section>
  `,
});
