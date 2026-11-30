import { defineConfig } from "vite";

// 离线快照构建：单文件 IIFE + 相对路径，可以直接双击 index.html 打开。
export default defineConfig({
  base: "./",
  define: {
    __VUE_OPTIONS_API__: "true",
    __VUE_PROD_DEVTOOLS__: "false",
    __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: "false",
  },
  resolve: {
    alias: {
      vue: "vue/dist/vue.esm-bundler.js",
      echarts: "/src/lib/echarts-stub.ts",
    },
  },
  build: {
    outDir: "dist-static",
    emptyOutDir: true,
    target: "es2019",
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        format: "iife",
        inlineDynamicImports: true,
        entryFileNames: "assets/app.js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
});
