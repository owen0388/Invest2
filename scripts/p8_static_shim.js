/* 离线快照版的 fetch 垫片。
 *
 * 它只存在于导出的预览目录里，**不进入产品代码**：产品页面仍然只认真实接口。
 * 作用：把 /api/* 的请求在浏览器内用内嵌数据回答，并复刻接口的筛选/排序/分页语义，
 * 使页面在无后端时也能展示真实数字。顶部横幅会明确标注这是静态快照。
 */
(function () {
  var S = window.__P8_SNAPSHOT__;
  if (!S) return;

  var PATHS = {
    "/api/meta/status": function () { return S.meta; },
    "/api/radar": function () { return S.radar; },
    "/api/methodology": function () { return S.methodology; },
    "/api/shadow/ledger": function () { return S.shadow; },
    "/api/cockpit/stats": function () { return S.cockpit_stats; }
  };

  var ZONES = ["风险预警区", "右侧机会区", "左侧击球区", "临界观察区", "趋势持有区", "常态观望"];

  function cockpit(params) {
    var base = S.cockpit;
    if (!base) return null;
    var all = [];
    (base.zones || []).forEach(function (g) { all = all.concat(g.boards || []); });
    var cal = params.get("caliber"), lv = params.get("level"), st = params.get("style");
    var ex = params.get("executable_only"), zn = params.get("zone");
    var rows = all.filter(function (r) {
      if (cal && r.caliber !== cal) return false;
      if (lv && r.level !== lv) return false;
      if (st && r.style !== st) return false;
      if (ex === "true" && !r.executable) return false;
      if (zn && r.zone_label !== zn) return false;
      return true;
    });
    var sub = {};
    (base.zones || []).forEach(function (g) { sub[g.zone_label] = g.zone_subtitle; });
    var groups = ZONES.map(function (z) {
      var bs = rows.filter(function (r) { return r.zone_label === z; });
      if (z === "风险预警区") bs.sort(function (a, b) { return b.risk_level - a.risk_level; });
      else if (z === "趋势持有区" || z === "常态观望") {
        bs.sort(function (a, b) { return (a.pool_rank || 999) - (b.pool_rank || 999); });
      } else bs.sort(function (a, b) { return b.opportunity_readiness - a.opportunity_readiness; });
      return { zone_label: z, zone_subtitle: sub[z] || "", count: bs.length, boards: bs };
    });
    var counts = {};
    groups.forEach(function (g) { counts[g.zone_label] = g.count; });
    var styleCounts = {};
    rows.forEach(function (r) { styleCounts[r.style] = (styleCounts[r.style] || 0) + 1; });
    return Object.assign({}, base, {
      filters: { caliber: cal, level: lv, style: st, executable_only: ex === "true", zone: zn },
      counts: counts,
      total: rows.length,
      style_counts: styleCounts,
      executable_boards: rows.filter(function (r) { return r.executable; }).length,
      zones: groups
    });
  }

  function eq(row, key, val) {
    if (val === null || val === undefined || val === "") return true;
    return String(row[key]) === String(val);
  }

  function sortRows(rows, key, order) {
    var dir = order === "asc" ? 1 : -1;
    return rows.slice().sort(function (a, b) {
      var x = a[key], y = b[key];
      if (x === null || x === undefined) return 1;
      if (y === null || y === undefined) return -1;
      if (typeof x === "number" && typeof y === "number") return (x - y) * dir;
      return String(x).localeCompare(String(y)) * dir;
    });
  }

  function page(rows, params) {
    var limit = parseInt(params.get("limit") || "50", 10);
    var offset = parseInt(params.get("offset") || "0", 10);
    return { total: rows.length, rows: rows.slice(offset, offset + limit) };
  }

  function boards(params) {
    var rows = S.boards.filter(function (r) {
      return eq(r, "caliber", params.get("caliber"))
        && eq(r, "level", params.get("level"))
        && eq(r, "zone_status", params.get("zone"))
        && (params.get("executable") === null || String(r.executable) === params.get("executable"));
    });
    rows = sortRows(rows, params.get("sort") || "strength_pct", params.get("order") || "desc");
    var out = page(rows, params);
    out.sort = params.get("sort") || "strength_pct";
    out.order = params.get("order") || "desc";
    return out;
  }

  function etfs(params) {
    var maxPremium = params.get("max_premium");
    var rows = S.etfs.filter(function (r) {
      if (!eq(r, "caliber", params.get("caliber"))) return false;
      if (!eq(r, "level", params.get("level"))) return false;
      if (!eq(r, "board_id", params.get("board_id"))) return false;
      if (params.get("executable") !== null && String(r.executable) !== params.get("executable")) return false;
      if (maxPremium !== null && (r.premium === null || r.premium === undefined || r.premium > parseFloat(maxPremium))) return false;
      return true;
    });
    rows = sortRows(rows, params.get("sort") || "ret20", params.get("order") || "desc");
    var out = page(rows, params);
    out.cost_hint_annual = 0.011;
    out.coverage_note = "静态快照：筛选在浏览器内模拟。";
    out.deviation_note = S.methodology ? S.methodology.etf_deviation_note : "";
    return out;
  }

  function stocks(params) {
    var board = params.get("board_id");
    var role = params.get("role");
    var keyword = params.get("keyword");
    var riskOnly = params.get("risk");
    var rows = S.stocks.filter(function (r) {
      if (board && r.board_id !== board) return false;
      if (role && String(r.role_tags || "").indexOf(role) < 0) return false;
      if (riskOnly && !(r.risk_tags || "")) return false;
      if (keyword) {
        var k = keyword.toLowerCase();
        if (String(r.ts_code).toLowerCase().indexOf(k) < 0 && String(r.name || "").toLowerCase().indexOf(k) < 0) return false;
      }
      return true;
    });
    rows = sortRows(rows, params.get("sort") || "ret20_pct", params.get("order") || "desc");
    var out = page(rows, params);
    out.role_note = S.methodology ? S.methodology.roles : "";
    out.note = "静态快照仅含中证口径个股；申万口径请用本地服务查看。";
    return out;
  }

  function detail(path) {
    var id = decodeURIComponent(path.replace("/api/boards/", ""));
    if (S.details[id]) return S.details[id];
    return null;
  }

  var realFetch = window.fetch ? window.fetch.bind(window) : null;
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : (input && input.url) || "";
    var qIndex = url.indexOf("?");
    var path = qIndex >= 0 ? url.slice(0, qIndex) : url;
    var params = new URLSearchParams(qIndex >= 0 ? url.slice(qIndex + 1) : "");

    var payload = null;
    if (PATHS[path]) {
      payload = PATHS[path]();
    } else if (path.indexOf("/api/rankings/boards") === 0) {
      payload = boards(params);
    } else if (path.indexOf("/api/rankings/etfs") === 0) {
      payload = etfs(params);
    } else if (path.indexOf("/api/rankings/stocks") === 0) {
      payload = stocks(params);
    } else if (path.indexOf("/api/cockpit") === 0) {
      payload = cockpit(params);
    } else if (path.indexOf("/api/boards/") === 0) {
      payload = detail(path);
      if (!payload) {
        return Promise.resolve(new Response(
          JSON.stringify({ detail: "静态快照未导出该板块的详情（仅含中证 20 个板块）。" }),
          { status: 404, headers: { "Content-Type": "application/json" } }
        ));
      }
    }

    if (payload) {
      var body = Object.assign({}, S.envelope, payload);
      return Promise.resolve(new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" }
      }));
    }
    return realFetch ? realFetch(input, init) : Promise.reject(new Error("静态快照未覆盖该请求：" + url));
  };

  // 顶部横幅：不许让快照冒充实时接口
  function addBanner() {
    if (document.getElementById("p8-static-banner")) return;
    var bar = document.createElement("div");
    bar.id = "p8-static-banner";
    bar.setAttribute("style",
      "position:sticky;top:0;z-index:9999;padding:6px 16px;background:#1f2937;color:#fde68a;" +
      "font:12px/1.5 'Segoe UI','Microsoft YaHei',sans-serif;letter-spacing:.02em");
    bar.textContent = "静态快照版 · 锚点 " + (S.anchor_date || "—") +
      " · 数据与在线接口同源，筛选/排序在浏览器内模拟 · " +
      "个股仅中证口径、板块详情仅中证 20 个 · 生成于 " + (S.generated_at || "").slice(0, 19).replace("T", " ");
    if (document.body) document.body.insertBefore(bar, document.body.firstChild);
  }

  // 快照/垫片是解析期执行的；若 DOM 已就绪（例如被动态注入）就直接插入，避免漏挂
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", addBanner);
  } else {
    addBanner();
  }
})();
