/**
 * 折线图。
 *
 * 按需引入 tree-shaken ECharts Core（LineChart + Grid + Tooltip + Legend + CanvasRenderer），
 * 仅在初始化异常时退回内置 SVG，避免裸模块 external 导致浏览器加载失败及 v-if 挂载死锁。
 */
import { computed, defineComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { PropType } from "vue";
import type { ECharts } from "echarts/core";
import { replayDate, showFuture } from "../lib/replay";

let echartsReady: Promise<typeof import("echarts/core")> | null = null;
function loadEcharts(): Promise<typeof import("echarts/core")> {
  if (!echartsReady) {
    echartsReady = Promise.all([
      import("echarts/core"),
      import("echarts/charts"),
      import("echarts/components"),
      import("echarts/renderers"),
    ]).then(([core, charts, comps, renderers]) => {
      core.use([
        charts.LineChart,
        comps.GridComponent,
        comps.LegendComponent,
        comps.TooltipComponent,
        comps.DataZoomComponent,
        comps.MarkLineComponent,
        comps.MarkAreaComponent,
        renderers.CanvasRenderer,
      ]);
      return core;
    });
  }
  return echartsReady;
}

export interface Serie {
  name: string;
  color: string;
  points: (number | null)[];
  yAxisIndex?: 0 | 1;
  dashed?: boolean;
}

export default defineComponent({
  name: "LineChart",
  props: {
    labels: { type: Array as PropType<string[]>, required: true },
    series: { type: Array as PropType<Serie[]>, required: true },
    height: { type: Number, default: 220 },
    valueFormat: { type: Function as PropType<(v: number) => string>, default: undefined },
    rightValueFormat: { type: Function as PropType<(v: number) => string>, default: undefined },
    dualAxis: { type: Boolean, default: false },
    leftAxisName: { type: String, default: "" },
    rightAxisName: { type: String, default: "" },
    zoomable: { type: Boolean, default: true },
    syncGroup: { type: String, default: "" },
    selectedDate: { type: String, default: "" },
  },
  emits: ["select-date"],
  setup(props, { emit }) {
    const host = ref<HTMLElement | null>(null);
    const useEcharts = ref(false);
    let chart: ECharts | null = null;
    let resizeObs: ResizeObserver | null = null;

    const bounds = computed(() => {
      const vals: number[] = [];
      props.series.forEach((s) => s.points.forEach((v) => {
        if (v !== null && Number.isFinite(v)) vals.push(v as number);
      }));
      if (!vals.length) return { min: 0, max: 1 };
      const min = Math.min(...vals);
      const max = Math.max(...vals);
      return min === max ? { min: min - 1, max: max + 1 } : { min, max };
    });

    function path(points: (number | null)[]): string {
      const { min, max } = bounds.value;
      const n = Math.max(points.length - 1, 1);
      let d = "";
      let started = false;
      points.forEach((v, i) => {
        if (v === null || !Number.isFinite(v)) {
          started = false;
          return;
        }
        const x = (i / n) * 100;
        const y = 100 - ((v - min) / (max - min)) * 100;
        d += `${started ? "L" : "M"}${x.toFixed(2)},${y.toFixed(2)} `;
        started = true;
      });
      return d.trim();
    }

    const paths = computed(() => props.series.map((s) => ({ ...s, d: path(s.points) })));
    const yMax = computed(() => (props.valueFormat ? props.valueFormat(bounds.value.max) : bounds.value.max.toFixed(2)));
    const yMin = computed(() => (props.valueFormat ? props.valueFormat(bounds.value.min) : bounds.value.min.toFixed(2)));
    const xFirst = computed(() => props.labels[0] ?? "");
    const xLast = computed(() => props.labels[props.labels.length - 1] ?? "");

    async function initEcharts(): Promise<boolean> {
      try {
        const core = await loadEcharts();
        await nextTick();
        if (!host.value) return false;
        useEcharts.value = true;
        await nextTick();
        chart = core.init(host.value);
        if (props.syncGroup) {
          chart.group = props.syncGroup;
          core.connect(props.syncGroup);
        }
        chart.getZr().on("click", (params: { offsetX: number; offsetY: number }) => {
          if (!chart || !props.labels.length) return;
          const pt = [params.offsetX, params.offsetY];
          if (chart.containPixel("grid", pt)) {
            const coord = chart.convertFromPixel({ seriesIndex: 0 }, pt);
            const idx = Array.isArray(coord) ? Math.round(coord[0]) : -1;
            if (idx >= 0 && idx < props.labels.length) {
              emit("select-date", props.labels[idx]);
            }
          }
        });
        draw();
        if (typeof ResizeObserver !== "undefined") {
          resizeObs = new ResizeObserver(() => chart?.resize());
          resizeObs.observe(host.value);
        }
        return true;
      } catch {
        useEcharts.value = false;
        return false;
      }
    }

    function draw() {
      if (!chart) return;
      const fmtVal = (v: unknown): string => {
        if (typeof v !== "number" || !Number.isFinite(v)) return "–";
        return props.valueFormat ? props.valueFormat(v) : v.toFixed(2);
      };
      const fmtRight = (v: unknown): string => {
        if (typeof v !== "number" || !Number.isFinite(v)) return "–";
        return props.rightValueFormat ? props.rightValueFormat(v) : v.toFixed(2);
      };
      const yAxisOpt = props.dualAxis
        ? [
            {
              type: "value",
              name: props.leftAxisName || undefined,
              nameTextStyle: { fontSize: 10, color: "#57606a" },
              scale: true,
              axisLabel: { fontSize: 10, formatter: (v: number) => fmtVal(v) },
            },
            {
              type: "value",
              name: props.rightAxisName || undefined,
              nameTextStyle: { fontSize: 10, color: "#059669" },
              scale: true,
              splitLine: { show: false },
              axisLabel: { fontSize: 10, color: "#059669", formatter: (v: number) => fmtRight(v) },
            },
          ]
        : {
            type: "value",
            scale: true,
            axisLabel: {
              fontSize: 10,
              formatter: (v: number) => fmtVal(v),
            },
          };
      chart.setOption({
        animation: false,
        grid: { left: props.dualAxis ? 62 : 56, right: props.dualAxis ? 58 : 16, top: props.dualAxis ? 34 : 28, bottom: props.zoomable ? 48 : 24 },
        tooltip: { trigger: "axis" },
        legend: { top: 0, textStyle: { fontSize: 11 } },
        xAxis: { type: "category", data: props.labels, axisLabel: { fontSize: 10 } },
        yAxis: yAxisOpt,
        dataZoom: props.zoomable
          ? [
              { type: "inside", xAxisIndex: 0, filterMode: "none" },
              {
                type: "slider",
                xAxisIndex: 0,
                height: 18,
                bottom: 4,
                borderColor: "#e3e7ec",
                backgroundColor: "#f6f7f9",
                fillerColor: "rgba(31, 111, 235, 0.16)",
                handleSize: "85%",
                textStyle: { fontSize: 10, color: "#7c8794" },
              },
            ]
          : [],
        series: props.series.map((s, idx) => {
          const rAnchor = replayDate.value;
          const hasReplayAnchor = Boolean(idx === 0 && rAnchor && props.labels.includes(rAnchor));
          const hasFutureZone = Boolean(hasReplayAnchor && showFuture.value && props.labels[props.labels.length - 1] > rAnchor);
          const markLines: Record<string, unknown>[] = [];
          if (idx === 0 && props.selectedDate && props.labels.includes(props.selectedDate)) {
            markLines.push({
              xAxis: props.selectedDate,
              lineStyle: { color: "#1f6feb", type: "dashed", width: 1.4 },
              label: { show: true, formatter: props.selectedDate, fontSize: 10 },
            });
          }
          if (hasReplayAnchor && rAnchor !== props.selectedDate) {
            markLines.push({
              xAxis: rAnchor,
              lineStyle: { color: "#d97706", type: "dashed", width: 1.6 },
              label: { show: true, formatter: `回放锚点 ${rAnchor}`, fontSize: 10, color: "#b45309" },
            });
          }
          return {
            name: s.name,
            type: "line",
            yAxisIndex: props.dualAxis ? (s.yAxisIndex ?? 0) : 0,
            showSymbol: false,
            lineStyle: { width: s.dashed ? 1.25 : 1.8, color: s.color, type: s.dashed ? "dashed" : "solid" },
            itemStyle: { color: s.color },
            data: s.points,
            markLine: markLines.length
              ? { symbol: ["none", "none"], silent: true, data: markLines }
              : undefined,
            markArea: hasFutureZone
              ? {
                  silent: true,
                  itemStyle: { color: "rgba(217, 119, 6, 0.08)" },
                  label: { show: true, position: "insideTop", formatter: "后续走势验证区", fontSize: 10, color: "#b45309" },
                  data: [[{ xAxis: rAnchor }, { xAxis: props.labels[props.labels.length - 1] }]],
                }
              : undefined,
          };
        }),
      }, true);
    }

    onMounted(async () => {
      const ok = await initEcharts();
      if (!ok) {
        useEcharts.value = false;
      } else {
        await nextTick();
        chart?.resize();
      }
    });

    watch(
      () => [props.labels, props.series, props.selectedDate, replayDate.value, showFuture.value],
      () => draw(),
      { deep: true },
    );

    onBeforeUnmount(() => {
      if (resizeObs) resizeObs.disconnect();
      resizeObs = null;
      if (chart) chart.dispose();
      chart = null;
    });

    return { host, useEcharts, paths, yMax, yMin, xFirst, xLast };
  },
  template: `
    <div class="chart" :style="{ height: height + 'px' }">
      <div v-show="useEcharts" ref="host" class="chart-host" :style="{ width: '100%', height: height + 'px' }"></div>
      <svg v-if="!useEcharts" viewBox="0 0 100 100" preserveAspectRatio="none" class="chart-svg" role="img">
        <line v-for="g in [0, 25, 50, 75, 100]" :key="g" :x1="0" :x2="100" :y1="g" :y2="g"
              stroke="var(--grid)" stroke-width="0.25" />
        <path v-for="s in paths" :key="s.name" :d="s.d" fill="none"
              :stroke="s.color" stroke-width="0.9" vector-effect="non-scaling-stroke" />
      </svg>
      <div v-if="!useEcharts" class="chart-axis chart-axis-y">
        <span>{{ yMax }}</span>
        <span>{{ yMin }}</span>
      </div>
      <div v-if="!useEcharts" class="chart-axis chart-axis-x">
        <span>{{ xFirst }}</span>
        <span>{{ xLast }}</span>
      </div>
      <div v-if="!useEcharts" class="chart-legend">
        <span v-for="s in series" :key="s.name" class="legend-item">
          <i :style="{ background: s.color }"></i>{{ s.name }}
        </span>
      </div>
    </div>
  `,
});
