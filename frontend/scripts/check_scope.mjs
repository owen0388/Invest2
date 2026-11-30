/**
 * 模板作用域自检（第二阶段）。
 *
 * 编译通过只能证明模板语法合法；「模板里用了 setup 没返回的变量」要到浏览器里才会暴露，
 * 表现是整页白屏。这里调用每个视图的 setup()，把返回的键与模板里出现的标识符对齐，
 * 把这类错误提前到构建期。
 *
 * 用法：node scripts/check_scope.mjs
 */
import { build } from "esbuild";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const entry = `
import Radar from "../src/views/Radar";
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

export const COMPS = { Radar, Boards, Etfs, Stocks, BoardDetail, Shadow, Methodology, StatusBar, DataTable, LineChart, App };
`;

const dir = join(process.cwd(), ".check");
mkdirSync(dir, { recursive: true });
const file = join(dir, "scope.ts");
writeFileSync(file, entry, "utf-8");

const out = join(dir, "scope.mjs");
await build({
  entryPoints: [file],
  bundle: true,
  format: "esm",
  platform: "node",
  outfile: out,
  logLevel: "silent",
  alias: { vue: "vue/dist/vue.esm-bundler.js" },
  loader: { ".css": "empty" },
  banner: {
    js: "globalThis.window = globalThis.window || { location: { hash: '' }, addEventListener() {}, setInterval() { return 0; }, clearInterval() {} };",
  },
});

const { COMPS } = await import(pathToFileURL(out).href);

const GLOBALS = new Set([
  "true", "false", "null", "undefined", "in", "of", "typeof", "new", "return", "if", "else",
  "Math", "Number", "String", "Object", "Array", "JSON", "Date", "Boolean", "parseInt", "parseFloat",
  "console", "item", "index",
]);

function setupKeys(comp) {
  const props = {};
  for (const k of Object.keys(comp.props || {})) props[k] = undefined;
  const ctx = { attrs: {}, slots: {}, emit() {}, expose() {} };
  const warn = console.warn;
  console.warn = () => {};
  try {
    const ret = comp.setup ? comp.setup(props, ctx) : {};
    console.warn = warn;
    const keys = new Set(Object.keys(comp.props || {}));
    if (ret && typeof ret === "object") Object.keys(ret).forEach((k) => keys.add(k));
    return keys;
  } catch (e) {
    console.warn = warn;
    throw e;
  }
}

function expressions(template) {
  // 只取「必须由作用域提供」的表达式：插值、条件、属性绑定。
  // :class / :style 里多是字面量键名，噪声太大，不纳入检查。
  const list = [];
  const mustache = /\{\{([\s\S]*?)\}\}/g;
  let m;
  while ((m = mustache.exec(template))) list.push(m[1]);
  const cond = /\sv-(?:if|else-if|show)="([^"]*)"/g;
  while ((m = cond.exec(template))) list.push(m[1]);
  const bind = /\s:([\w-]+)="([^"]*)"/g;
  while ((m = bind.exec(template))) {
    if (["class", "style", "key"].includes(m[1])) continue;
    list.push(m[2]);
  }
  // 去掉字符串字面量，避免把 'csi_exact' 这类值当成标识符
  return list.map((e) => e.replace(/'[^']*'/g, "''").replace(/"[^"]*"/g, '""'));
}

function localsOf(template) {
  const locals = new Set();
  const re = /v-for="\(?([^)"]*?)\)?\s+in\s+/g;
  let m;
  while ((m = re.exec(template))) {
    m[1].split(",").forEach((s) => locals.add(s.trim()));
  }
  return locals;
}

let failed = 0;
for (const [name, comp] of Object.entries(COMPS)) {
  if (!comp || typeof comp.template !== "string") {
    console.log("skip " + name + "（无 template）");
    continue;
  }
  let keys;
  try {
    keys = setupKeys(comp);
  } catch (e) {
    failed += 1;
    console.error("FAIL " + name + " setup 抛错: " + e.message);
    continue;
  }
  const locals = localsOf(comp.template);
  const missing = new Set();
  for (const expr of expressions(comp.template)) {
    for (const token of expr.match(/[A-Za-z_$][\w$]*/g) || []) {
      if (GLOBALS.has(token)) continue;
      if (locals.has(token)) continue;
      if (keys.has(token)) continue;
      // 属性访问的尾部（a.b 里的 b）不要求是顶层键
      const before = expr.indexOf(token) > 0 ? expr[expr.indexOf(token) - 1] : "";
      if (before === ".") continue;
      missing.add(token);
    }
  }
  if (missing.size) {
    failed += 1;
    console.error("FAIL " + name + "：模板引用了未返回的变量 -> " + [...missing].join(", "));
  } else {
    console.log("ok   " + name + "（" + keys.size + " 个绑定）");
  }
}

if (failed) {
  console.error("\n作用域检查失败：" + failed + " 个组件");
  process.exit(1);
}
console.log("\n全部组件模板作用域检查通过");
