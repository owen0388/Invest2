/** 通达信式「键盘精灵」：全站任意页面直接敲字母/代码即可弹出并回车直达个股/板块/产业链。 */
import { computed, defineComponent, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { api } from "../api";
import type { SearchIndexItem } from "../api";
import { navigate } from "../lib/router";

const KIND_META: Record<string, { label: string; cls: string }> = {
  s: { label: "个股", cls: "kw-kind-s" },
  f: { label: "期货", cls: "kw-kind-f" },
  b: { label: "板块", cls: "kw-kind-b" },
  c: { label: "产业链", cls: "kw-kind-c" },
  n: { label: "环节", cls: "kw-kind-n" },
};

const KIND_ORDER: Record<string, number> = { s: 0, f: 1, c: 2, n: 3, b: 4 };

// 全局导出开关，方便顶栏按钮也能主动唤起键盘精灵
export const wizardOpen = ref(false);
export const wizardQuery = ref("");

export function openKeyboardWizard(initial = ""): void {
  wizardQuery.value = initial;
  wizardOpen.value = true;
}

export default defineComponent({
  name: "KeyboardWizard",
  setup() {
    const items = ref<SearchIndexItem[]>([]);
    const loading = ref(false);
    const activeIdx = ref(0);
    const inputEl = ref<HTMLInputElement | null>(null);
    let loaded = false;

    async function ensureLoaded() {
      if (loaded || loading.value) return;
      loading.value = true;
      try {
        const res = await api.searchIndex();
        items.value = res.items || [];
        loaded = true;
      } catch {
        // 静默容错，不阻断主页面
      } finally {
        loading.value = false;
      }
    }

    const matches = computed(() => {
      const q = wizardQuery.value.trim().toLowerCase();
      if (!q) return [] as SearchIndexItem[];
      const scored: { prio: number; kindPrio: number; len: number; item: SearchIndexItem }[] = [];
      for (const it of items.value) {
        const [kind, , shortCode, name, py, sub] = it;
        const nameL = name.toLowerCase();
        const codeL = shortCode.toLowerCase();
        let prio = 99;
        if (py === q || codeL === q || nameL === q) prio = 0;
        else if (py.startsWith(q) || codeL.startsWith(q) || nameL.startsWith(q)) prio = 1;
        else if (py.includes(q) || codeL.includes(q) || nameL.includes(q) || sub.toLowerCase().includes(q)) prio = 2;
        if (prio < 99) {
          scored.push({ prio, kindPrio: KIND_ORDER[kind] ?? 9, len: name.length, item: it });
        }
      }
      scored.sort((a, b) => a.prio - b.prio || a.kindPrio - b.kindPrio || a.len - b.len);
      return scored.slice(0, 12).map((x) => x.item);
    });

    watch(wizardQuery, () => {
      activeIdx.value = 0;
    });

    watch(wizardOpen, (isOpen) => {
      if (isOpen) {
        void ensureLoaded();
        void nextTick(() => {
          const el = inputEl.value;
          if (el) {
            el.focus();
            el.setSelectionRange(el.value.length, el.value.length);
          }
        });
      }
    });

    function close() {
      wizardOpen.value = false;
      wizardQuery.value = "";
      activeIdx.value = 0;
    }

    function jump(item: SearchIndexItem) {
      const [kind, id] = item;
      close();
      if (kind === "s") navigate("company", id);
      else if (kind === "f") navigate("commodity", id);
      else if (kind === "b") navigate("board", id);
      else if (kind === "c") navigate("chain", id);
      else if (kind === "n") navigate("node", id);
    }

    function isEditableTarget(target: EventTarget | null): boolean {
      const el = target as HTMLElement | null;
      if (!el) return false;
      const tag = el.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
      return Boolean(el.isContentEditable);
    }

    function onGlobalKeydown(ev: KeyboardEvent) {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (wizardOpen.value) {
        if (ev.key === "Escape") {
          ev.preventDefault();
          close();
        }
        return;
      }
      if (isEditableTarget(ev.target)) return;
      // 直接敲字母/数字或 "/" 立即弹出通达信键盘精灵
      if (/^[a-zA-Z0-9]$/.test(ev.key)) {
        ev.preventDefault();
        openKeyboardWizard(ev.key.toLowerCase());
      } else if (ev.key === "/") {
        ev.preventDefault();
        openKeyboardWizard("");
      }
    }

    function onInputKeydown(ev: KeyboardEvent) {
      const list = matches.value;
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        if (list.length) activeIdx.value = (activeIdx.value + 1) % list.length;
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        if (list.length) activeIdx.value = (activeIdx.value - 1 + list.length) % list.length;
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        const hit = list[activeIdx.value] || list[0];
        if (hit) jump(hit);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        close();
      }
    }

    onMounted(() => {
      window.addEventListener("keydown", onGlobalKeydown);
      // 页面空闲时预热拼音索引，敲键盘零等待
      window.setTimeout(() => { void ensureLoaded(); }, 800);
    });
    onUnmounted(() => {
      window.removeEventListener("keydown", onGlobalKeydown);
    });

    function kindLabel(k: string): string {
      return KIND_META[k]?.label || "标的";
    }
    function kindCls(k: string): string {
      return KIND_META[k]?.cls || "";
    }

    return {
      wizardOpen, wizardQuery, loading, matches, activeIdx, inputEl,
      close, jump, onInputKeydown, kindLabel, kindCls,
    };
  },
  template: `
    <div v-if="wizardOpen" class="kw-box" @click.stop>
      <div class="kw-head">
        <strong>⌨ 键盘精灵</strong>
        <span class="muted">拼音首字母 / 代码 / 名称（↑↓选择 · Enter直达 · Esc关闭）</span>
        <button type="button" class="kw-close" @click="close">✕</button>
      </div>
      <input ref="inputEl"
             v-model="wizardQuery"
             type="text"
             class="kw-input"
             placeholder="例：gzmt / zwjd / 600519 / 机器人…"
             autocomplete="off"
             @keydown="onInputKeydown" />
      <div class="kw-list">
        <div v-if="loading && !matches.length" class="kw-empty">正在加载全市场拼音索引…</div>
        <div v-else-if="!wizardQuery.trim()" class="kw-empty">直接输入拼音首字母（如 gzmt、zjxc、zwjd）或 6 位代码</div>
        <div v-else-if="!matches.length" class="kw-empty">未找到匹配「{{ wizardQuery }}」的标的</div>
        <div v-for="(it, idx) in matches" :key="it[0] + ':' + it[1]"
             class="kw-item"
             :class="{ active: idx === activeIdx }"
             @mouseenter="activeIdx = idx"
             @click="jump(it)">
          <span class="kw-kind" :class="kindCls(it[0])">{{ kindLabel(it[0]) }}</span>
          <span class="kw-code">{{ it[2] }}</span>
          <strong class="kw-name">{{ it[3] }}</strong>
          <span class="kw-py">{{ it[4].toUpperCase() }}</span>
          <span class="kw-sub">{{ it[5] }}</span>
        </div>
      </div>
    </div>
  `,
});
