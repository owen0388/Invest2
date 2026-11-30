import { defineConfig } from "vite";

// 前端只做展示：开发期把 /api 代理到本地 FastAPI，生产期由 FastAPI 直接托管 dist。
export default defineConfig({
  base: "/app/",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
  },
  define: {
    __VUE_OPTIONS_API__: "true",
    __VUE_PROD_DEVTOOLS__: "false",
    __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: "false",
  },
  resolve: {
    alias: {
      // 用带编译器的构建：本项目不依赖 .vue 单文件组件，模板写在 TS 里
      vue: "vue/dist/vue.esm-bundler.js",
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
