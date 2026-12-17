/**
 * 模板编译自检。
 *
 * 本项目不使用 .vue 单文件组件（沙箱内无法安装 @vitejs/plugin-vue），模板以字符串形式
 * 写在 TS 里——这类模板的语法错误只有在浏览器运行时才会暴露。这个脚本用 Vue 自带的
 * 编译器把所有组件的 template 先编译一遍，把「页面一打开就白屏」的风险提前到构建期。
 *
 * 用法：node scripts/check_templates.mjs
 */
import { build } from "esbuild";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const entry = `
import { compile } from "vue";
import Radar from "../src/views/Radar";
import Chains from "../src/views/Chains";
import ChainDetail from "../src/views/ChainDetail";
import NodeDetail from "../src/views/NodeDetail";
import Commodities from "../src/views/Commodities";
import CommodityDetail from "../src/views/CommodityDetail";
import CompanyDetail from "../src/views/CompanyDetail";
import Boards from "../src/views/Boards";
import Etfs from "../src/views/Etfs";
import Stocks from "../src/views/Stocks";
import BoardDetail from "../src/views/BoardDetail";
import Shadow from "../src/views/Shadow";
import Methodology from "../src/views/Methodology";
import StatusBar from "../src/components/StatusBar";
import DataTable from "../src/components/DataTable";
import LineChart from "../src/components/LineChart";
import App from "../src/App";

const roots = { Radar, Chains, ChainDetail, NodeDetail, Commodities, CommodityDetail, CompanyDetail, Boards, Etfs, Stocks, BoardDetail, Shadow, Methodology, StatusBar, DataTable, LineChart, App };

function collect(comp, name, seen, out) {
  if (!comp || typeof comp !== "object" || seen.has(comp)) return;
  seen.add(comp);
  if (typeof comp.template === "string") out.push({ name, template: comp.template });
  const children = comp.components || {};
  for (const [k, v] of Object.entries(children)) collect(v, name + " > " + k, seen, out);
}

const items = [];
const seen = new Set();
for (const [name, comp] of Object.entries(roots)) collect(comp, name, seen, items);

let failed = 0;
for (const item of items) {
  try {
    compile(item.template, { onError: (e) => { throw e; }, onWarn: () => {} });
    console.log("ok   " + item.name);
  } catch (e) {
    failed += 1;
    console.error("FAIL " + item.name + ": " + e.message);
  }
}
if (failed > 0) {
  console.error("\\n模板编译失败：" + failed + " 个");
  process.exit(1);
}
console.log("\\n全部 " + items.length + " 个模板编译通过");
`;

const dir = join(process.cwd(), ".check");
mkdirSync(dir, { recursive: true });
const file = join(dir, "entry.ts");
writeFileSync(file, entry, "utf-8");

await build({
  entryPoints: [file],
  bundle: true,
  format: "esm",
  platform: "node",
  outfile: join(dir, "out.mjs"),
  logLevel: "silent",
  alias: { vue: "vue/dist/vue.esm-bundler.js" },
  loader: { ".css": "empty" },
  // 只做模板编译，不跑浏览器逻辑：补一个最小 window 桩，避免路由模块在 import 期报错
  banner: {
    js: "globalThis.window = globalThis.window || { location: { hash: '' }, addEventListener() {}, setInterval() { return 0; }, clearInterval() {} };",
  },
});

await import(pathToFileURL(join(dir, "out.mjs")).href);
