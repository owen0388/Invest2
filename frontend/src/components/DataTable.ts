/** 通用表格：列定义自带格式化与配色，避免每个页面各写一套渲染逻辑。 */
import { defineComponent } from "vue";
import type { PropType } from "vue";

export interface Column {
  key: string;
  label: string;
  align?: "left" | "right" | "center";
  hint?: string;
  width?: string;
  ellipsis?: boolean;
  format?: (row: Record<string, unknown>) => string;
  tone?: (row: Record<string, unknown>) => string;
}

export default defineComponent({
  name: "DataTable",
  props: {
    columns: { type: Array as PropType<Column[]>, required: true },
    rows: { type: Array as PropType<Record<string, unknown>[]>, required: true },
    rowKey: {
      type: [String, Function] as PropType<string | ((row: Record<string, unknown>) => string)>,
      default: "board_id",
    },
    clickable: { type: Boolean, default: false },
    empty: { type: String, default: "暂无数据" },
    maxHeight: { type: String, default: "" },
  },
  emits: ["row-click"],
  setup(props, { emit }) {
    function keyOf(row: Record<string, unknown>, idx: number): string {
      if (typeof props.rowKey === "function") return props.rowKey(row);
      const v = row[props.rowKey];
      return v === null || v === undefined ? String(idx) : String(v);
    }
    function cell(col: Column, row: Record<string, unknown>): string {
      if (col.format) return col.format(row);
      const v = row[col.key];
      if (v === null || v === undefined) return "–";
      if (typeof v === "number") return Number.isFinite(v) ? v.toFixed(2) : "–";
      if (typeof v === "boolean") return v ? "是" : "否";
      return String(v);
    }
    function tone(col: Column, row: Record<string, unknown>): string {
      return col.tone ? col.tone(row) : "";
    }
    function click(row: Record<string, unknown>) {
      if (props.clickable) {
        const val = typeof props.rowKey === "function" ? props.rowKey(row) : row[props.rowKey];
        emit("row-click", val);
      }
    }
    return { keyOf, cell, tone, click };
  },
  template: `
    <div class="table-wrap" :style="maxHeight ? { maxHeight: maxHeight, overflow: 'auto' } : {}">
      <table class="dt">
        <thead>
          <tr>
            <th v-for="c in columns" :key="c.key" :style="{ textAlign: c.align || 'left', width: c.width }">
              {{ c.label }}
              <span v-if="c.hint" class="th-hint" :title="c.hint">?</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(r, i) in rows" :key="keyOf(r, i)"
              :class="{ clickable: clickable }" @click="click(r)">
            <td v-for="c in columns" :key="c.key" :style="{ textAlign: c.align || 'left' }"
                :class="[tone(c, r), c.ellipsis ? 'cell-ellipsis' : '']"
                :title="c.ellipsis ? cell(c, r) : undefined">
              {{ cell(c, r) }}
            </td>
          </tr>
          <tr v-if="!rows.length"><td :colspan="columns.length" class="empty">{{ empty }}</td></tr>
        </tbody>
      </table>
    </div>
  `,
});
