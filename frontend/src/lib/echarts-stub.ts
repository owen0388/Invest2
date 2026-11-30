/**
 * 离线快照构建专用：把 echarts 解析成本地桩模块。
 *
 * 为什么需要：file:// 下 ES module 会被 CORS 拦截，因此静态导出版必须打成 IIFE；
 * 而 IIFE 不允许 external 依赖。这里让动态 import 落到桩上并抛错，
 * 图表组件会按既有逻辑退回到内置 SVG——与「没装 echarts」时的行为一致。
 */
export function init(): never {
  throw new Error("echarts unavailable in static build");
}
