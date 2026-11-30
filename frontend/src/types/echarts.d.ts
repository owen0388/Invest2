/**
 * ECharts 是可选依赖：本地未安装时由内置 SVG 渲染兜底。
 * 这里只声明本项目用到的最小接口，避免为了类型去硬装整个库。
 */
declare module "echarts" {
  export interface EChartsInstance {
    setOption(option: unknown, notMerge?: boolean): void;
    resize(): void;
    dispose(): void;
  }
  export function init(el: HTMLElement, theme?: string, opts?: Record<string, unknown>): EChartsInstance;
}
