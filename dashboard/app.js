/* 智汇路由 SmartRoute 管理面板 */
"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];

/* ---------------- 主题系统 ---------------- */
(function initTheme() {
  const saved = localStorage.getItem("zj_theme");
  const prefersLight = window.matchMedia?.("(prefers-color-scheme: light)").matches;
  const theme = saved || (prefersLight ? "light" : "dark");
  if (theme === "light") document.documentElement.setAttribute("data-theme", "light");
  updateThemeToggle();
})();

function applyTheme(theme) {
  if (theme === "light") document.documentElement.setAttribute("data-theme", "light");
  else document.documentElement.removeAttribute("data-theme");
  localStorage.setItem("zj_theme", theme);
  updateThemeToggle();
  // 图表颜色已读 CSS 变量：切换主题后立即重绘，让坐标轴/图例颜色跟随
  if ($(".view:not(.hidden)")?.dataset.view === "dashboard") loadOverview();
}

function updateThemeToggle() {
  const isLight = document.documentElement.getAttribute("data-theme") === "light";
  $$(".theme-seg").forEach((b) =>
    b.classList.toggle("active", b.dataset.theme === (isLight ? "light" : "dark")));
}

document.addEventListener("click", (e) => {
  const seg = e.target.closest?.(".theme-seg");
  if (!seg) return;
  applyTheme(seg.dataset.theme);
});

let ADMIN_TOKEN = localStorage.getItem("sr_admin_token") || "";
let PRESETS = [];
let FREE_CATALOG_CACHE = [];
let CHANNELS = [];
let trendChart = null, channelChart = null;
let logPage = 0, logPageSize = 50;

/* ---------------- 基础 ---------------- */

async function api(path, opts = {}) {
  const headers = Object.assign({"Content-Type": "application/json"}, opts.headers || {});
  if (ADMIN_TOKEN) headers["X-Admin-Token"] = ADMIN_TOKEN;
  // F4：支持 opts.timeout（毫秒）超时中断，避免免费测速/余额等长请求无限悬挂
  const timeoutMs = Number(opts.timeout) > 0 ? Number(opts.timeout) : 0;
  const ctrl = new AbortController();
  const timer = timeoutMs ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  try {
    const resp = await fetch("/admin/api" + path, {
      method: opts.method || "GET",
      headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
      signal: ctrl.signal,
    });
    if (resp.status === 401) { showLogin(); throw new Error("需要登录"); }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || `HTTP ${resp.status}`);
      err.status = resp.status;
      throw err;
    }
    return data;
  } catch (e) {
    if (e && e.name === "AbortError") {
      throw new Error(timeoutMs ? `请求超时（${Math.round(timeoutMs / 1000)} 秒）` : "请求已取消");
    }
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

function toast(msg, type = "ok") {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast " + type;
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), 2600);
}

function fmtTime(ts) {
  if (!ts) return "-";
  const d = new Date(ts * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function fmtTokens(n) {
  n = n || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return String(n);
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/* ---------------- 登录 ---------------- */

async function tryLogin(pwd) {
  const r = await fetch("/admin/api/auth", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: pwd }),
  });
  if (!r.ok) throw new Error("口令错误");
  const data = await r.json();
  ADMIN_TOKEN = data.token;
  localStorage.setItem("sr_admin_token", ADMIN_TOKEN);
  $("#login-mask").classList.add("hidden");
  boot();
}

function showLogin() {
  $("#login-mask").classList.remove("hidden");
  $("#login-pwd").focus();
}

/* ---------------- 视图切换 ---------------- */

function initialView() {
  try {
    const v = localStorage.getItem("zj_last_view");
    if (v && v !== "login" && document.querySelector(`.view[data-view="${v}"]`)) return v;
  } catch (e) { /* 忽略 */ }
  return "dashboard";
}

function switchView(name) {
  $$("nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("hidden", v.dataset.view !== name));
  try { localStorage.setItem("zj_last_view", name); } catch (e) { /* 忽略 */ }
  if (typeof applyVisibleTableWidths === "function") applyVisibleTableWidths();
  if (name === "dashboard") loadOverview();
  if (name === "channels") loadChannels();
  if (name === "routes") loadRoutes();
  if (name === "logs") loadLogs();
  if (name === "keys") loadKeys();
  if (name === "free") loadFree();
  if (name === "playground") loadPlaygroundModels();
  if (name === "settings") loadSettings();
}
$$("nav a").forEach((a) => a.addEventListener("click", () => switchView(a.dataset.view)));

/* ---------------- 仪表盘 ---------------- */

async function loadOverview() {
  try {
    const s = await api("/overview");
    $("#st-total").textContent = s.total;
    $("#st-rate").textContent = s.total ? ((s.success / s.total) * 100).toFixed(1) + "%" : "-";
    $("#st-tokens").textContent = fmtTokens(s.tokens);
    $("#st-latency").textContent = s.avg_latency_ms + " ms";
    $("#st-channels").textContent = `${s.enabled_count} / ${s.channel_count}`;
    $("#gateway-status").textContent = "● 运行中 · 端口 " + (s.port || "");
    renderTrend(s.timeseries);
    renderChannelChart(s.channels);
    loadRecentLogs();
  } catch (e) { /* 已由 api 处理 */ }
}

function renderTrend(series) {
  if (typeof Chart === "undefined") return;
  const ctx = $("#chart-trend");
  const labels = series.map((p) => {
    const d = new Date(p.ts * 1000);
    return String(d.getHours()).padStart(2, "0") + ":00";
  });
  if (trendChart) trendChart.destroy();
  trendChart = new Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets: [
        { label: "成功", data: series.map((p) => p.success), borderColor: "#34d399", backgroundColor: "rgba(52,211,153,.15)", fill: true, tension: .35, pointRadius: 2 },
        { label: "失败", data: series.map((p) => p.error), borderColor: "#f87171", backgroundColor: "rgba(248,113,113,.15)", fill: true, tension: .35, pointRadius: 2 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      scales: { x: { ticks: { color: cssVar("--chart-tick"), maxTicksLimit: 12 }, grid: { color: cssVar("--chart-grid") } },
                y: { beginAtZero: true, ticks: { color: cssVar("--chart-tick"), precision: 0 }, grid: { color: cssVar("--chart-grid") } } },
      plugins: { legend: { labels: { color: cssVar("--chart-legend") } } },
    },
  });
}

function renderChannelChart(chans) {
  if (typeof Chart === "undefined") return;
  if (channelChart) channelChart.destroy();
  channelChart = new Chart($("#chart-channel"), {
    type: "bar",
    data: {
      labels: chans.length ? chans.map((c) => c.name) : ["暂无数据"],
      datasets: [{ label: "请求数", data: chans.length ? chans.map((c) => c.total) : [0], backgroundColor: "#6366f1", borderRadius: 6 }],
    },
    options: {
      indexAxis: "y", responsive: true, maintainAspectRatio: false, animation: false,
      scales: { x: { beginAtZero: true, ticks: { color: cssVar("--chart-tick"), precision: 0 }, grid: { color: cssVar("--chart-grid") } },
                y: { ticks: { color: cssVar("--chart-legend") }, grid: { display: false } } },
      plugins: { legend: { display: false } },
    },
  });
}

async function loadRecentLogs() {
  const { rows } = await api("/logs?limit=8");
  const tb = $("#recent-table tbody");
  tb.innerHTML = rows.map((r) => `
    <tr>
      <td class="dim">${fmtTime(r.ts)}</td>
      <td>${esc(r.model || "-")}</td>
      <td>${esc(r.channel_name || "-")}</td>
      <td>${r.status === "success" ? '<span class="status-ok">成功</span>' : '<span class="status-err">失败</span>'}</td>
      <td class="dim">${r.latency_ms} ms</td>
      <td class="dim">${fmtTokens(r.total_tokens)}</td>
    </tr>`).join("") || `<tr><td colspan="6" class="empty">暂无请求记录</td></tr>`;
}

/* ---------------- 渠道管理 ---------------- */

let chSort = { key: "priority", dir: 1 };
let chFilter = { q: "", status: "" };

async function loadChannels() {
  CHANNELS = await api("/channels");
  renderChannels();
}

function chSortedList() {
  const q = chFilter.q.toLowerCase().trim();
  const list = CHANNELS.filter((c) => {
    if (chFilter.status === "on" && !c.enabled) return false;
    if (chFilter.status === "off" && c.enabled) return false;
    if (q && !((c.name || "").toLowerCase().includes(q) || (c.base_url || "").toLowerCase().includes(q))) return false;
    return true;
  });
  const { key, dir } = chSort;
  list.sort((a, b) => {
    let x = a[key], y = b[key];
    if (key === "name") { x = (a.name || "").toLowerCase(); y = (b.name || "").toLowerCase(); }
    if (x < y) return -dir;
    if (x > y) return dir;
    return 0;
  });
  return list;
}

function editableCell(id, field, val) {
  return `<span class="editable" ondblclick="editCell(this, '${id}', '${field}')" title="双击修改">${esc(val)}</span>`;
}

function chRowHTML(c) {
  const reorder = chSort.key === "priority";
  const online = c.enabled ? '<span class="status-ok">运行</span>' : '<span class="dim">已停用</span>';
  const cooling = c.breaker && c.breaker.open_until > Date.now() / 1000
    ? `<span class="status-err">熔断中 ${Math.ceil(c.breaker.open_until - Date.now() / 1000)}s</span>` : "";
  const keyInfo = (c.key_count || 0) > 1 ? `<span class="tag kind-tag">${c.key_count} 把 Key</span>` : "";
  const qs = c.quota_state;
  const quotaInfo = qs && qs.quota_type !== "paid"
    ? `<div class="quota-line ${qs.skipped ? "status-err" : "dim"}">${esc(qs.text)}</div>` : "";
  const moveBtns = reorder
    ? `<button class="btn icon" onclick="moveChannel('${c.id}', -1)" title="上移">↑</button>
       <button class="btn icon" onclick="moveChannel('${c.id}', 1)" title="下移">↓</button>`
    : "";
  return `<tr draggable="${reorder}" data-cid="${c.id}">
    <td><input type="checkbox" ${c.enabled ? "checked" : ""} onchange="toggleChannel('${c.id}')"></td>
    <td><b>${esc(c.name)}</b>${c.note ? `<div class="dim">${esc(c.note)}</div>` : ""}</td>
    <td class="dim">${esc(c.base_url)}</td>
    <td>${c.models.map((m) => `<span class="tag">${esc(m)}</span>`).join("")}</td>
    <td>${editableCell(c.id, "priority", c.priority)}</td>
    <td>${editableCell(c.id, "weight", c.weight)}</td>
    <td>${online} ${cooling} ${keyInfo}${quotaInfo}</td>
    <td class="ops-cell">
      ${moveBtns}
      <div class="ops-menu">
        <button class="btn small" onclick="toggleOpsMenu(event, '${c.id}')">⋯</button>
        <div class="ops-drop hidden" id="ops-${c.id}">
          <button onclick="testChannel('${c.id}')">🧪 测试</button>
          <button onclick="balanceChannel('${c.id}')">💰 余额</button>
          <button onclick="fetchChannelModels('${c.id}')">📥 拉模型</button>
          <button onclick="editChannel('${c.id}')">✏️ 编辑</button>
          <button class="danger" onclick="delChannel('${c.id}')">🗑 删除</button>
        </div>
      </div>
    </td>
  </tr>`;
}

function renderChannels() {
  const list = chSortedList();
  $("#channel-empty").classList.toggle("hidden", CHANNELS.length > 0);
  $("#ch-count").textContent = CHANNELS.length ? `共 ${CHANNELS.length} 个渠道（筛选后 ${list.length}）` : "";
  $("#channel-table tbody").innerHTML = list.map(chRowHTML).join("");
  $$("#channel-table thead th[data-sort]").forEach((th) => {
    const on = th.dataset.sort === chSort.key;
    th.classList.toggle("sorted", on);
    const arrow = th.querySelector(".sort-arrow");
    if (arrow) arrow.textContent = on ? (chSort.dir > 0 ? "▲" : "▼") : "";
  });
}

window.editCell = (el, id, field) => {
  const input = document.createElement("input");
  input.type = "number";
  input.value = el.textContent.trim();
  input.className = "cell-input";
  el.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const commit = async () => {
    if (done) return;
    done = true;
    const v = parseInt(input.value, 10);
    if (isNaN(v)) return loadChannels();
    try {
      await api(`/channels/${id}`, { method: "PUT", body: { [field]: v } });
      toast(field === "weight" ? "权重已更新" : "优先级已更新");
      loadChannels();
    } catch (e) {
      toast("保存失败：" + e.message, "err");
      loadChannels();
    }
  };
  input.addEventListener("blur", commit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); input.blur(); }
    else if (e.key === "Escape") { done = true; loadChannels(); }
  });
};

function priorityOrder() {
  return [...CHANNELS].sort((a, b) => (a.priority - b.priority) || (a.name || "").localeCompare(b.name || "")).map((c) => c.id);
}

async function reorderChannels(orderedIds) {
  try {
    await api("/channels/reorder", { method: "POST", body: { ordered_ids: orderedIds } });
    chSort = { key: "priority", dir: 1 };
    loadChannels();
  } catch (e) {
    toast("排序失败：" + e.message, "err");
    loadChannels();
  }
}

window.moveChannel = (id, dir) => {
  const order = priorityOrder();
  const i = order.indexOf(id);
  const j = i + dir;
  if (i < 0 || j < 0 || j >= order.length) return;
  [order[i], order[j]] = [order[j], order[i]];
  reorderChannels(order);
};

window.toggleOpsMenu = (ev, id) => {
  ev.stopPropagation();
  const target = $("#ops-" + id);
  const wasHidden = target.classList.contains("hidden");
  $$(".ops-drop").forEach((d) => d.classList.add("hidden"));
  if (wasHidden) target.classList.remove("hidden");
};

document.addEventListener("click", () => $$(".ops-drop").forEach((d) => d.classList.add("hidden")));

// 排序 / 筛选 / 拖拽（一次性绑定）
$$("#channel-table thead th[data-sort]").forEach((th) => {
  th.addEventListener("click", () => {
    const key = th.dataset.sort;
    if (chSort.key === key) chSort.dir = -chSort.dir;
    else chSort = { key, dir: 1 };
    renderChannels();
  });
});
$("#ch-filter").addEventListener("input", (e) => { chFilter.q = e.target.value; renderChannels(); });
$("#ch-status-filter").addEventListener("change", (e) => { chFilter.status = e.target.value; renderChannels(); });

let dragId = null;
$("#channel-table tbody").addEventListener("dragstart", (e) => {
  const tr = e.target.closest("tr[data-cid]");
  if (!tr || chSort.key !== "priority") return;
  dragId = tr.dataset.cid;
  tr.classList.add("dragging");
});
$("#channel-table tbody").addEventListener("dragend", (e) => {
  const tr = e.target.closest("tr[data-cid]");
  if (tr) tr.classList.remove("dragging");
  dragId = null;
});
$("#channel-table tbody").addEventListener("dragover", (e) => e.preventDefault());
$("#channel-table tbody").addEventListener("drop", (e) => {
  e.preventDefault();
  const tr = e.target.closest("tr[data-cid]");
  if (!tr || !dragId || tr.dataset.cid === dragId || chSort.key !== "priority") return;
  const order = priorityOrder();
  const from = order.indexOf(dragId);
  const to = order.indexOf(tr.dataset.cid);
  if (from < 0 || to < 0) return;
  order.splice(from, 1);
  order.splice(to, 0, dragId);
  reorderChannels(order);
});

window.balanceChannel = async (id) => {
  toast("正在查询上游余额…");
  const r = await api(`/channels/${id}/balance`, { method: "POST" });
  if (r.ok) { toast(`💰 ${r.name}: ${r.text}`); loadChannels(); }
  else toast((r.unsupported ? "⚠️ " : "❌ ") + r.text, "err");
};

window.toggleChannel = async (id) => { await api(`/channels/${id}/toggle`, { method: "POST" }); loadChannels(); };
window.delChannel = async (id) => {
  if (!confirm("确定删除该渠道？引用它的路由规则也会一并清除。")) return;
  await api(`/channels/${id}`, { method: "DELETE" });
  toast("已删除"); loadChannels();
};
window.testChannel = async (id) => {
  toast("正在测试连通…");
  const r = await api(`/channels/${id}/test`, { method: "POST" });
  if (r.ok) toast(`连通成功 · ${r.latency_ms}ms · 应答模型 ${r.reply_model || "-"}`);
  else toast("测试失败：" + r.detail, "err");
  loadChannels();
};
window.fetchChannelModels = async (id) => {
  toast("正在拉取上游模型列表…");
  try {
    const r = await api(`/channels/${id}/fetch_models`, { method: "POST" });
    PICKED = (r.models || []).map((m) => ({ id: m.id, free: m.free, _on: m.free === true }));
    if (!PICKED.length) return toast("上游未返回任何模型", "err");
    const ch = CHANNELS.find((c) => c.id === id);
    openChannelModal(ch);
    $("#ch-model-picker").classList.remove("hidden");
    $("#picker-filter").value = "";
    $("#ch-models-hint").textContent = `已拉取 ${PICKED.length} 个模型` +
      (r.free_known ? `，接口标记免费 ${r.free_count} 个` : "（该接口未提供价格信息）");
    pickerRender();
    syncPickerChecks();
  } catch (e) { toast("拉取失败：" + e.message, "err"); }
};

function fillPresetSelect() {
  const sel = $("#ch-preset");
  sel.innerHTML = PRESETS.map((p) => `<option value="${p.key}">${p.icon} ${p.label}</option>`).join("");
  sel.onchange = () => {
    const p = PRESETS.find((x) => x.key === sel.value);
    if (p && p.base_url) $("#ch-baseurl").value = p.base_url;
    if (p && p.models && !$("#ch-models").value.trim()) $("#ch-models").value = p.models.join("\n");
  };
}

function openChannelModal(ch) {
  $("#channel-modal-title").textContent = ch ? "编辑渠道" : "添加渠道";
  $("#ch-name").value = ch ? ch.name : "";
  $("#ch-baseurl").value = ch ? ch.base_url : "";
  $("#ch-key").value = "";  // 加密存储不回显；留空 = 保持原 Key
  $("#ch-key").placeholder = ch && (ch.key_count || 0) > 0
    ? `留空保持原 Key（当前 ${ch.key_count} 把，多 Key 自动轮换）`
    : "每行一个 Key，多 Key 自动轮换；本地 Ollama 可留空";
  $("#ch-models").value = ch ? ch.models.join("\n") : "";
  $("#ch-priority").value = ch ? ch.priority : 100;
  $("#ch-weight").value = ch ? ch.weight : 1;
  $("#ch-timeout").value = ch && ch.timeout ? ch.timeout : "";
  $("#ch-note").value = ch ? (ch.note || "") : "";
  const q = (ch && ch.quota) || {};
  $("#ch-quota-type").value = q.quota_type || "paid";
  $("#ch-quota-remaining").value = q.remaining == null ? "" : q.remaining;
  $("#ch-quota-unit").value = q.quota_unit || "tokens";
  $("#ch-quota-reset").value = q.reset_cycle || "none";
  $("#ch-test-result").textContent = "";
  $("#ch-models-hint").textContent = "";
  $("#ch-model-picker").classList.add("hidden");
  $("#ch-verify-results").classList.add("hidden");
  if (ch) $("#ch-preset").value = ch.preset || "custom";
  $("#ch-preset").dataset.editing = ch ? ch.id : "";
  $("#modal-channel").classList.remove("hidden");
}
window.editChannel = (id) => openChannelModal(CHANNELS.find((c) => c.id === id));

$("#btn-add-channel").addEventListener("click", () => openChannelModal(null));
$("#ch-cancel").addEventListener("click", () => $("#modal-channel").classList.add("hidden"));

$("#ch-test-before-save").addEventListener("click", async () => {
  const probe = {
    name: "(测试)", base_url: $("#ch-baseurl").value.trim(), api_key: $("#ch-key").value,
    models: $("#ch-models").value.split("\n").map((s) => s.trim()).filter(Boolean), timeout: $("#ch-timeout").value,
  };
  if (!probe.base_url || !probe.models.length) return toast("请先填写接口地址和模型", "err");
  $("#ch-test-result").textContent = "测试中…";
  try {
    const r = await api("/channels/__probe__/test", { method: "POST", body: probe });
    $("#ch-test-result").textContent = r.ok ? `✅ 连通成功 ${r.latency_ms}ms` : "❌ " + r.detail;
  } catch (e) { $("#ch-test-result").textContent = "❌ " + e.message; }
});

$("#ch-save").addEventListener("click", async () => {
  const saveBtn = $("#ch-save");
  if (saveBtn.disabled) return;
  saveBtn.disabled = true;
  const oldText = saveBtn.textContent;
  saveBtn.textContent = "保存中…";
  const body = {
    preset: $("#ch-preset").value,
    name: $("#ch-name").value,
    base_url: $("#ch-baseurl").value,
    api_key: $("#ch-key").value,
    models: $("#ch-models").value.split("\n").map((s) => s.trim()).filter(Boolean),
    priority: +$("#ch-priority").value || 100,
    weight: +$("#ch-weight").value || 1,
    timeout: $("#ch-timeout").value === "" ? null : +$("#ch-timeout").value,
    note: $("#ch-note").value,
    quota: {
      quota_type: $("#ch-quota-type").value,
      remaining: $("#ch-quota-remaining").value === "" ? null : +$("#ch-quota-remaining").value,
      quota_unit: $("#ch-quota-unit").value,
      reset_cycle: $("#ch-quota-reset").value,
    },
    enabled: true,
  };
  try {
    const editing = $("#ch-preset").dataset.editing;
    if (editing) await api(`/channels/${editing}`, { method: "PUT", body });
    else await api("/channels", { method: "POST", body });
    $("#modal-channel").classList.add("hidden");
    toast("渠道已保存"); loadChannels();
  } catch (e) { toast(e.message, "err"); }
  finally { saveBtn.disabled = false; saveBtn.textContent = oldText; }
});

/* ---------------- 路由规则 ---------------- */

async function loadRoutes() {
  const [aliases, settings] = await Promise.all([api("/aliases"), api("/settings")]);
  $("#strategy-select").value = settings.default_strategy || "priority";
  const list = $("#alias-list");
  $("#alias-empty").classList.toggle("hidden", aliases.length > 0);
  const chName = (id) => (CHANNELS.find((c) => c.id === id) || {}).name || "?";
  list.innerHTML = aliases.map((a) => `
    <div class="alias-card">
      <div class="alias-head">
        <span class="alias-name">${esc(a.alias)}</span>
        <input type="checkbox" ${a.enabled ? "checked" : ""} onchange="toggleAlias('${a.id}')">
        <span class="muted">${a.enabled ? "启用" : "停用"}</span>
        <span class="spacer"></span>
        <button class="btn small" onclick="editAlias('${a.id}')">编辑</button>
        <button class="btn small danger" onclick="delAlias('${a.id}')">删除</button>
      </div>
      <div class="chain">
        ${a.targets.map((t, i) => (i ? '<span class="arrow">→</span>' : "") +
          `<span class="node">${esc(chName(t.channel_id))} / <b>${esc(t.model)}</b></span>`).join("")}
      </div>
    </div>`).join("");
  window._aliases = aliases;
}

window.toggleAlias = async (id) => {
  const a = window._aliases.find((x) => x.id === id);
  await api(`/aliases/${id}`, { method: "PUT", body: { enabled: !a.enabled } });
  loadRoutes();
};
window.delAlias = async (id) => {
  if (!confirm("删除该路由规则？")) return;
  await api(`/aliases/${id}`, { method: "DELETE" }); loadRoutes();
};
window.editAlias = (id) => openAliasModal(window._aliases.find((x) => x.id === id));

let aliasTargets = [];
function targetRow(t, idx) {
  return `<div class="target-row" data-idx="${idx}">
    <span class="order">${idx + 1}</span>
    <select class="tr-channel" style="flex:1">
      ${CHANNELS.map((c) => `<option value="${c.id}" ${t.channel_id === c.id ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
    </select>
    <input class="tr-model" placeholder="上游模型名" style="flex:1" value="${esc(t.model || "")}">
    <button class="btn small" onclick="moveTarget(${idx},-1)">↑</button>
    <button class="btn small" onclick="moveTarget(${idx},1)">↓</button>
    <button class="btn small danger" onclick="removeTarget(${idx})">✕</button>
  </div>`;
}
window.moveTarget = (idx, d) => {
  const j = idx + d;
  if (j < 0 || j >= aliasTargets.length) return;
  [aliasTargets[idx], aliasTargets[j]] = [aliasTargets[j], aliasTargets[idx]];
  renderTargets();
};
window.removeTarget = (idx) => { aliasTargets.splice(idx, 1); renderTargets(); };
function renderTargets() {
  $("#al-targets").innerHTML = aliasTargets.map((t, i) => targetRow(t, i)).join("");
}

function openAliasModal(alias) {
  $("#alias-modal-title").textContent = alias ? "编辑路由规则" : "新建路由规则";
  $("#al-alias").value = alias ? alias.alias : "";
  aliasTargets = alias ? alias.targets.map((t) => ({ ...t })) : [{ channel_id: CHANNELS[0]?.id || "", model: "" }];
  renderTargets();
  $("#modal-alias").classList.remove("hidden");
}
$("#btn-add-alias").addEventListener("click", () => {
  if (!CHANNELS.length) return toast("请先在「渠道管理」添加渠道", "err");
  openAliasModal(null);
});
$("#al-add-target").addEventListener("click", () => {
  aliasTargets.push({ channel_id: CHANNELS[0]?.id || "", model: "" });
  renderTargets();
});
$("#al-cancel").addEventListener("click", () => $("#modal-alias").classList.add("hidden"));
$("#al-save").addEventListener("click", async () => {
  const rows = $$("#al-targets .target-row");
  const targets = rows.map((r) => ({
    channel_id: r.querySelector(".tr-channel").value,
    model: r.querySelector(".tr-model").value.trim(),
  })).filter((t) => t.model);
  const body = { alias: $("#al-alias").value, targets };
  try {
    const editing = $("#alias-modal-title").textContent === "编辑路由规则"
      ? window._editingAliasId : null;
    if (editing) await api(`/aliases/${editing}`, { method: "PUT", body });
    else await api("/aliases", { method: "POST", body });
    $("#modal-alias").classList.add("hidden");
    toast("路由规则已保存"); loadRoutes();
  } catch (e) { toast(e.message, "err"); }
});
const _origEditAlias = window.editAlias;
window.editAlias = (id) => { window._editingAliasId = id; _origEditAlias(id); };

$("#strategy-select").addEventListener("change", async (e) => {
  await api("/settings", { method: "PUT", body: { default_strategy: e.target.value } });
  const chip = $("#strategy-saved");
  chip.classList.add("show"); setTimeout(() => chip.classList.remove("show"), 1500);
});

/* ---------------- 请求日志 ---------------- */

async function loadLogs() {
  const params = new URLSearchParams({
    limit: logPageSize, offset: logPage * logPageSize,
    status: $("#log-status").value, model: $("#log-model").value,
    q: $("#log-q").value, channel: $("#log-channel").value,
  });
  const { total, rows } = await api("/logs?" + params);
  $("#log-page-info").textContent = `第 ${logPage + 1} 页 · 共 ${total} 条`;
  const tb = $("#log-table tbody");
  tb.innerHTML = rows.map((r, i) => {
    const hasDetail = !!(r.req_summary || r.route_note);
    const main = `
    <tr>
      <td class="dim">${fmtTime(r.ts)}</td>
      <td>${esc(r.model || "-")}</td>
      <td>${esc(r.channel_name || "-")}</td>
      <td>${r.status === "success" ? '<span class="status-ok">成功</span>' : '<span class="status-err">失败</span>'}</td>
      <td class="dim">${r.status_code ?? "-"}</td>
      <td class="dim">${r.latency_ms} ms</td>
      <td class="dim">${r.stream ? "流式" : "-"}</td>
      <td class="dim">${fmtTokens(r.total_tokens)}</td>
      <td class="dim" style="max-width:260px;word-break:break-all">${esc(r.error || "")}
        ${hasDetail ? '<a class="log-toggle" data-i="' + i + '" style="cursor:pointer;color:#8ea6ff">详情</a>' : ""}</td>
    </tr>`;
    const detail = hasDetail ? `
    <tr class="log-detail hidden" data-i="${i}"><td colspan="9" class="dim" style="background:rgba(11,14,31,.4)">
      ${r.req_summary ? `<div>📝 请求：${esc(r.req_summary)}</div>` : ""}
      ${r.route_note ? `<div>🧭 路由：${esc(r.route_note)}</div>` : ""}
    </td></tr>` : "";
    return main + detail;
  }).join("") || `<tr><td colspan="9" class="empty">无记录</td></tr>`;
}
$("#log-table tbody").addEventListener("click", (e) => {
  const a = e.target.closest(".log-toggle");
  if (!a) return;
  const row = document.querySelector(`.log-detail[data-i="${a.dataset.i}"]`);
  if (row) row.classList.toggle("hidden");
});
$("#btn-log-refresh").addEventListener("click", () => { logPage = 0; loadLogs(); });
$("#log-prev").addEventListener("click", () => { if (logPage > 0) { logPage--; loadLogs(); } });
$("#log-next").addEventListener("click", () => { logPage++; loadLogs().catch(() => { logPage--; }); });
$("#btn-clear-logs").addEventListener("click", async () => {
  if (!confirm("确定清空全部请求日志？")) return;
  await api("/logs/clear", { method: "POST" }); toast("日志已清空"); loadLogs();
});
// D3：日志筛选下拉即时查询；关键词/模型输入 350ms 防抖自动查询（输入法组合态不误触发）
for (const id of ["#log-status", "#log-channel"]) {
  $(id)?.addEventListener("change", () => { logPage = 0; loadLogs().catch(() => {}); });
}
let _logDebounceTimer = null;
for (const id of ["#log-q", "#log-model"]) {
  $(id)?.addEventListener("input", (e) => {
    if (e.isComposing) return;
    clearTimeout(_logDebounceTimer);
    _logDebounceTimer = setTimeout(() => { logPage = 0; loadLogs().catch(() => {}); }, 350);
  });
}

async function fillChannelFilter() {
  if (!CHANNELS.length) CHANNELS = await api("/channels");
  $("#log-channel").innerHTML = '<option value="">全部渠道</option>' +
    CHANNELS.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
}

/* ---------------- API Keys ---------------- */

async function loadKeys() {
  const keys = await api("/keys");
  const tb = $("#key-table tbody");
  tb.innerHTML = keys.map((k) => `
    <tr>
      <td>${esc(k.name)}</td>
      <td><code class="key-code">${esc(k.key)}</code>
          <button class="btn small" onclick="copyKey('${k.id}')">复制</button></td>
      <td>${k.enabled ? '<span class="status-ok">启用</span>' : '<span class="dim">停用</span>'}</td>
      <td class="dim">${fmtTime(k.created_at)}</td>
      <td>
        <button class="btn small" onclick="showAccess('${k.id}')">接入配置</button>
        <button class="btn small" onclick="toggleKey('${k.id}')">${k.enabled ? "停用" : "启用"}</button>
        <button class="btn small danger" onclick="delKey('${k.id}')">删除</button>
      </td>
    </tr>`).join("");
}
window.copyKey = (id) => {
  const k = (window._keys || []).find((x) => x.id === id);
  navigator.clipboard.writeText(k ? k.key : "").then(() => toast("已复制到剪贴板"));
};
const _loadKeys = loadKeys;
loadKeys = async () => { window._keys = await api("/keys"); _loadKeys(); };
window.toggleKey = async (id) => { await api(`/keys/${id}/toggle`, { method: "POST" }); loadKeys(); };
window.showAccess = (id) => {
  const k = (window._keys || []).find((x) => x.id === id);
  if (!k) return;
  const model = ($("#pg-model") && $("#pg-model").value) || "auto";
  showAccessBlocks(k.name, k.key, model);
};
$("#access-close").addEventListener("click", () => $("#modal-access").classList.add("hidden"));
window.delKey = async (id) => {
  if (!confirm("删除后使用该密钥的客户端将无法访问，确定？")) return;
  try { await api(`/keys/${id}`, { method: "DELETE" }); loadKeys(); }
  catch (e) { toast(e.message, "err"); }
};
$("#btn-add-key").addEventListener("click", async () => {
  const name = prompt("密钥名称（如：Claude Code 专用）", "新密钥");
  if (name === null) return;
  await api("/keys", { method: "POST", body: { name } });
  toast("密钥已生成"); loadKeys();
});

/* ---------------- Playground ---------------- */

let pgMessages = [];

async function loadPlaygroundModels() {
  try {
    const keys = await api("/keys");
    window._pgKey = (keys.find((k) => k.enabled) || {}).key || "";
  } catch (e) { /* ignore */ }
  // 模型列表 = 渠道模型 ∪ 别名
  const aliasList = await api("/aliases");
  const set = new Set(["auto"]);
  CHANNELS.forEach((c) => c.models.forEach((m) => set.add(m)));
  aliasList.forEach((a) => set.add(a.alias));
  const sel = $("#pg-model");
  const cur = sel.value;
  sel.innerHTML = [...set].map((m) => `<option>${esc(m)}</option>`).join("");
  if (cur) sel.value = cur;
  $("#gw-url").textContent = location.origin + "/v1";
}

function routeChipHTML(m) {
  return `<span class="route-chip">via ${esc(m.route)} · ${m.latency != null ? m.latency : ""}ms</span>`;
}

function msgHTML(m) {
  return `<div class="msg ${m.role}"><span class="msg-text">${esc(m.content)}</span>${m.route ? routeChipHTML(m) : ""}</div>`;
}

function pgRender() {
  const box = $("#pg-messages");
  box.innerHTML = pgMessages.map(msgHTML).join("");
  box.scrollTop = box.scrollHeight;
}

$("#pg-clear").addEventListener("click", () => { pgMessages = []; pgRender(); });

async function pgSend() {
  const input = $("#pg-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  const model = $("#pg-model").value;
  const stream = $("#pg-stream").checked;
  pgMessages.push({ role: "user", content: text });
  pgRender();

  const body = {
    model,
    messages: pgMessages.filter((m) => m.role !== "error").map((m) => ({ role: m.role, content: m.content })),
    temperature: +$("#pg-temp").value || 0.7,
    max_tokens: +$("#pg-maxtok").value || 1024,
    stream,
  };
  const headers = { "Content-Type": "application/json" };
  if (window._pgKey) headers["Authorization"] = "Bearer " + window._pgKey;

  const t0 = performance.now();
  try {
    if (!stream) {
      const resp = await fetch("/v1/chat/completions", { method: "POST", headers, body: JSON.stringify(body) });
      const data = await resp.json();
      if (data.error) throw new Error(data.error.message || "上游错误");
      pgMessages.push({
        role: "assistant", content: data.choices?.[0]?.message?.content || "(空响应)",
        route: decodeURIComponent(resp.headers.get("X-Route-Channel") || "") || null,
        latency: Math.round(performance.now() - t0),
      });
      pgRender();
    } else {
      const msg = { role: "assistant", content: "", route: null, latency: null };
      pgMessages.push(msg);
      const resp = await fetch("/v1/chat/completions", { method: "POST", headers, body: JSON.stringify(body) });
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        throw new Error(data.error?.message || `HTTP ${resp.status}`);
      }
      msg.route = resp.headers.get("X-Route-Channel");
      pgRender(); // 首次渲染空的 assistant 消息（含路由 chip）
      const box = $("#pg-messages");
      const msgEl = box.lastElementChild;
      const textEl = msgEl.querySelector(".msg-text");
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop();
        for (const line of lines) {
          const s = line.trim();
          if (s.startsWith(":")) { // SSE 注释：渠道标识
            const m = s.match(/^:\s*channel=(.+?)(?:\s+model=|$)/);
            if (m && !msg.route) {
              msg.route = m[1];
              const chip = msgEl.querySelector(".route-chip");
              if (chip) chip.innerHTML = routeChipHTML(msg);
              else msgEl.insertAdjacentHTML("beforeend", routeChipHTML(msg));
            }
            continue;
          }
          if (!s.startsWith("data:")) continue;
          const payload = s.slice(5).trim();
          if (payload === "[DONE]") continue;
          try {
            const obj = JSON.parse(payload);
            if (obj.error) throw new Error(obj.error.message || "流式错误");
            const delta = obj.choices?.[0]?.delta?.content || "";
            msg.content += delta;
            textEl.textContent = msg.content; // 增量更新，避免整段重建 + 重放入场动画
            box.scrollTop = box.scrollHeight;
          } catch (e) { if (e.message && !e.message.includes("JSON")) throw e; }
        }
      }
      msg.latency = Math.round(performance.now() - t0);
      const chip = msgEl.querySelector(".route-chip");
      if (chip) chip.innerHTML = routeChipHTML(msg);
      box.scrollTop = box.scrollHeight;
    }
  } catch (e) {
    pgMessages.push({ role: "error", content: "❌ " + e.message });
    pgRender();
  }
}
$("#pg-send").addEventListener("click", pgSend);
$("#pg-input").addEventListener("keydown", (e) => {
  if (e.isComposing || e.keyCode === 229) return; // 中文输入法组合态，回车选字不误发
  if (e.key !== "Enter") return;
  if (e.shiftKey) return; // Shift+Enter 换行
  e.preventDefault();
  pgSend(); // Enter / Ctrl+Enter / Cmd+Enter 均发送
});

/* ---------------- 免费资源在线检索 ---------------- */

let searchTab = "merged";

// 只保留导入所需字段，避免把 alternatives/_source 等内部字段序列化进 data-item
function cleanSearchItem(it) {
  return {
    name: it.name, kind: it.kind, base_url: it.base_url || "",
    models: it.models || [], needs_key: !!it.needs_key,
    quota: it.quota, notes: it.notes, signup: it.signup, checked: it.checked,
  };
}

function srcTypeTag(it) {
  if (it.source_type === "github") return '<span class="tag kind-tag">GitHub 订阅</span>';
  if (it.source_type === "web") return '<span class="tag dim">网页</span>';
  return "";
}

function searchItemHTML(it, showAlts) {
  const kindLabel = KIND_LABEL[it.kind] || it.kind;
  const isPoints = it.kind === "points";
  const addable = !isPoints && it.base_url;
  const checked = (isPoints || it.existing) ? "" : "checked";
  const existingTag = it.existing ? `<span class="tag kind-tag">已有：${esc(it.existing)}</span>` : "";
  const addTag = addable ? '<span class="tag kind-keyless">可加渠道</span>' : "";
  const fromN = it.from_sources ? ` · <span class="muted">${it.from_sources} 源</span>` : "";
  const signup = it.signup ? `<a class="free-link" href="${esc(it.signup)}" target="_blank" rel="noopener">官网/入口 ↗</a>` : "";
  const alts = (showAlts && it.alternatives && it.alternatives.length)
    ? `<div class="search-alts">其他来源：${it.alternatives.map((a) => `${esc(a.name)}（${esc(a.quota || "-")}）`).join("；")}</div>` : "";
  return `<label class="search-item">
    <input type="checkbox" class="search-check" data-item='${esc(JSON.stringify(cleanSearchItem(it)))}' ${checked}>
    <div class="min-w-0">
      <b>${esc(it.name)}</b> <span class="tag kind-${it.kind}">${kindLabel}</span> ${srcTypeTag(it)} ${existingTag} ${addTag}${fromN}
      <div class="muted">🎁 ${esc(it.quota || "-")}${it.checked ? ` · ${esc(it.checked)}` : ""}</div>
      ${signup}${alts}
    </div>
  </label>`;
}

function sourceInfoLine(src) {
  if (!src.ok) return `— ❌ ${esc(src.error || "抓取失败")}${src.meta && src.meta.status ? `（HTTP ${src.meta.status}）` : ""}`;
  const m = src.meta || {};
  const parts = [`解析出 ${(src.items || []).length} 条`];
  if (m.parser) parts.push(`解析方式: ${esc(m.parser)}${m.via_mirror ? "（经镜像获取）" : ""}`);
  const date = m.latest_checked || m.repo_updated || "";
  if (date) parts.push(`源更新日期: ${esc(date)}`);
  if (m.bytes) parts.push(`${Math.max(1, Math.round(m.bytes / 1024))} KB`);
  return `（${parts.join(" · ")}）`;
}

function updateLabelText(u) {
  const names = { quota: "额度", checked: "核对日期", signup: "入口", kind: "类别" };
  return Object.keys(u.new || {}).map((k) => {
    const ov = u.old ? (u.old[k] ?? "-") : "-";
    const nv = u.new[k] ?? "";
    return `${names[k] || k}: <span class="dim">${esc(String(ov).slice(0, 90))}</span> → <b>${esc(String(nv).slice(0, 90))}</b>`;
  }).join("；");
}

function renderUpdatesBlock(r) {
  const box = $("#search-updates");
  if (!box) return;
  const seen = new Set();
  const rows = [];
  for (const it of (r.merged || [])) {
    const u = it.update_candidate;
    if (!u || seen.has(u.id)) continue;
    seen.add(u.id);
    const payload = Object.assign({ id: u.id }, u.new || {});
    rows.push(`<label class="search-item update-row">
      <input type="checkbox" class="update-check" data-update='${esc(JSON.stringify(payload))}'>
      <div class="min-w-0"><b>🔄 更新已有：${esc(u.name)}</b> <span class="tag kind-tag">可更新</span>
      <div class="muted">${updateLabelText(u)}</div>
      <div class="dim">默认不勾选；勾选后点「导入所选」只更新该条目的额度/日期等字段，不会新建重复条目。</div></div>
    </label>`);
  }
  box.innerHTML = rows.length
    ? `<div class="muted" style="margin-bottom:6px">发现 ${rows.length} 条已有条目可更新（需手动勾选并确认才会写入）：</div>${rows.join("")}`
    : "";
}

function renderSearchMerged(r) {
  const merged = r.merged || [];
  const addable = merged.filter((it) => it.kind !== "points" && it.base_url).length;
  const updN = new Set(merged.filter((it) => it.update_candidate).map((it) => it.update_candidate.id)).size;
  $("#search-summary").textContent = merged.length
    ? `去重后 ${merged.length} 条，其中可直接加渠道 ${addable} 条` + (updN ? `，可更新已有 ${updN} 条` : "") + "；产品内积分已排到末尾并默认不勾选。"
    : "没有解析到任何条目";
  $("#search-results").innerHTML = merged.map((it) => searchItemHTML(it, true)).join("") || '<div class="empty">没有解析到任何条目</div>';
  $("#search-import").disabled = merged.length === 0;
}

function renderSearchAll(r) {
  let html = "";
  let total = 0, dup = 0;
  for (const src of r.sources) {
    const label = src.type === "github" ? "🐙" : "📄";
    html += `<div class="search-source">${src.ok ? "✅" : "❌"} ${label} ${esc(src.name || "")} <span class="muted">${esc(src.url)}</span> ${src.ok ? sourceInfoLine(src) : sourceInfoLine(src)}</div>`;
    if (!src.ok) continue;
    for (const it of src.items) {
      total++;
      if (it.existing) dup++;
      html += searchItemHTML(it, false);
    }
  }
  $("#search-summary").textContent = total ? `共 ${total} 条：新条目 ${total - dup}（已默认勾选，可取消），疑似已有 ${dup} 条与积分类（默认未勾选）。` : "没有解析到任何条目";
  $("#search-results").innerHTML = html || '<div class="empty">没有解析到任何条目</div>';
  $("#search-import").disabled = total === 0;
}

function renderSearchResults() {
  const r = window._searchResult;
  if (!r) return;
  renderUpdatesBlock(r);
  if (searchTab === "merged") renderSearchMerged(r);
  else renderSearchAll(r);
  $$("#search-tabs .search-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === searchTab));
}

$("#search-tabs").addEventListener("click", (e) => {
  const b = e.target.closest(".search-tab");
  if (!b) return;
  searchTab = b.dataset.tab;
  renderSearchResults();
});

async function openFreeSearchModal() {
  $("#modal-free-search").classList.remove("hidden");
  $("#search-progress").textContent = "正在获取上次缓存并抓取最新源页面（最多约 30 秒）…";
  $("#search-updates").innerHTML = "";
  $("#search-results").innerHTML = "";
  $("#search-summary").textContent = "";
  const btn = $("#search-import");
  btn.disabled = true;
  searchTab = "merged";
  window._searchResult = null;
  $$("#search-tabs .search-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === "merged"));
  // 1) 有缓存先秒显
  try {
    const c = await api("/free/cache");
    if (c && c.cached) {
      window._searchResult = c;
      renderSearchResults();
      btn.disabled = !(c.merged || []).length;
      $("#search-progress").textContent = `已秒显上次检索结果（${timeAgo(c.ts)}），正在后台刷新最新…`;
    }
  } catch (e) { /* 忽略缓存读取失败，直接抓取 */ }
  // 2) 后台强制刷新（服务端在途时返回 409，沿用缓存）
  try {
    const r = await api("/free/search", { method: "POST", timeout: 70000 });
    window._searchResult = r;
    renderSearchResults();
    $("#search-progress").textContent = `刚刚完成检索（${timeAgo(r.ts)}）` + (r.updatable_count ? `，发现 ${r.updatable_count} 条可更新已有条目` : "");
    refreshFreeMeta().catch(() => {});
  } catch (e) {
    const msg = e.status === 409 ? "已有检索进行中，请稍候…（已显示上次缓存）" : "检索失败：" + e.message;
    $("#search-progress").textContent = msg;
    if (!window._searchResult) btn.disabled = true;
  }
}
$("#btn-free-search").addEventListener("click", openFreeSearchModal);

$("#search-cancel").addEventListener("click", () => $("#modal-free-search").classList.add("hidden"));
$("#search-import").addEventListener("click", async () => {
  const btn = $("#search-import");
  const items = $$("#search-results .search-check:checked").map((cb) => JSON.parse(cb.dataset.item));
  const updates = $$("#search-updates .update-check:checked").map((cb) => JSON.parse(cb.dataset.update));
  if (!items.length && !updates.length) return toast("没有勾选任何条目或更新", "err");
  btn.disabled = true;
  try {
    const body = { items };
    if (updates.length) body.updates = updates;
    const r = await api("/free/import", { method: "POST", body });
    $("#modal-free-search").classList.add("hidden");
    const parts = [`导入 ${(r.created || []).length} 条`];
    if (updates.length) parts.push(`更新已有 ${(r.updated || []).length} 条`);
    if ((r.skipped || []).length) parts.push(`跳过 ${r.skipped.length} 条`);
    toast(parts.join("，"));
    loadFree();
  } catch (e) { toast("导入失败：" + e.message, "err"); }
  finally { btn.disabled = false; }
});

/* ---------------- 渠道模型获取/验证 ---------------- */

let PICKED = []; // [{id, free}]

function pickerRender() {
  const kw = ($("#picker-filter").value || "").toLowerCase().trim();
  const list = PICKED.filter((m) => !kw || m.id.toLowerCase().includes(kw));
  const freeKnown = PICKED.some((m) => m.free !== null);
  $("#picker-info").textContent = `共 ${PICKED.length} 个模型` +
    (freeKnown ? `，其中接口标记免费 ${PICKED.filter((m) => m.free === true).length} 个` : "（该接口未提供价格信息，无法自动判断免费）") +
    (kw ? ` · 过滤后 ${list.length} 个` : "");
  $("#picker-list").innerHTML = list.map((m) => `
    <label class="picker-item">
      <input type="checkbox" class="pk-check" data-id="${esc(m.id)}">
      <span>${esc(m.id)}</span>
      ${m.free === true ? '<span class="tag kind-keyless">免费</span>' : ""}
      ${m.free === false ? '<span class="tag dim">付费</span>' : ""}
    </label>`).join("") || '<div class="empty">无匹配项</div>';
}

function modalProbeBody() {
  return {
    name: "（获取模型）",
    base_url: $("#ch-baseurl").value.trim(),
    api_key: $("#ch-key").value,
    models: $("#ch-models").value.split("\n").map((s) => s.trim()).filter(Boolean),
    timeout: $("#ch-timeout").value === "" ? null : +$("#ch-timeout").value,
  };
}

async function fetchModelsIntoPicker(editingId) {
  const hint = $("#ch-models-hint");
  hint.textContent = "正在拉取上游模型列表…";
  try {
    const r = editingId
      ? await api(`/channels/${editingId}/fetch_models`, { method: "POST" })
      : await api("/channels/__probe__/fetch_models", { method: "POST", body: modalProbeBody() });
    PICKED = r.models || [];
    if (!PICKED.length) { hint.textContent = "上游未返回任何模型"; return; }
    hint.textContent = `已拉取 ${PICKED.length} 个模型`;
    $("#ch-model-picker").classList.remove("hidden");
    $("#picker-filter").value = "";
    // 默认勾选：免费标记明确的免费模型；无价格信息时不默认勾选
    PICKED.forEach((m) => (m._on = m.free === true));
    pickerRender();
    syncPickerChecks();
  } catch (e) {
    hint.textContent = "拉取失败：" + e.message;
  }
}

function syncPickerChecks() {
  const on = new Set(PICKED.filter((m) => m._on).map((m) => m.id));
  $$("#picker-list .pk-check").forEach((cb) => (cb.checked = on.has(cb.dataset.id)));
}

$("#ch-fetch-models").addEventListener("click", async () => {
  const editing = $("#ch-preset").dataset.editing;
  if (editing) await fetchModelsIntoPicker(editing);
  else await fetchModelsIntoPicker(null);
});

$("#ch-verify-models").addEventListener("click", async () => {
  const models = $("#ch-models").value.split("\n").map((s) => s.trim()).filter(Boolean);
  const hint = $("#ch-models-hint");
  if (!models.length) { hint.textContent = "请先在模型列表里填写或获取模型"; return; }
  if (models.length > 30) { hint.textContent = "最多验证 30 个模型，请精简列表"; return; }
  hint.textContent = `正在实测 ${models.length} 个模型（每个发 1 token 最小对话）…`;
  $("#ch-verify-results").classList.remove("hidden");
  $("#ch-verify-results").innerHTML = '<div class="muted">验证中…</div>';
  try {
    const editing = $("#ch-preset").dataset.editing;
    const r = editing
      ? await api(`/channels/${editing}/verify_models`, { method: "POST", body: { models } })
      : await api("/channels/__probe__/verify_models", { method: "POST", body: { ...modalProbeBody(), models } });
    const rows = r.results.map((x) => `
      <div class="verify-row ${x.ok ? "v-ok" : "v-err"}">
        ${x.ok ? "✅" : "❌"} <code>${esc(x.model)}</code>
        ${x.ok ? `可用 · ${x.latency_ms}ms` : esc(x.error || "不可用")}
      </div>`).join("");
    $("#ch-verify-results").innerHTML = `
      <div class="row" style="margin-bottom:8px">
        <b>实测结果：${r.ok_count}/${r.results.length} 可用</b>
        <span class="spacer"></span>
        <button class="btn small" id="verify-keep-ok">仅保留可用项</button>
      </div>${rows}`;
    hint.textContent = `验证完成：${r.ok_count} 个可用`;
    $("#verify-keep-ok").addEventListener("click", () => {
      const ok = r.results.filter((x) => x.ok).map((x) => x.model);
      $("#ch-models").value = ok.join("\n");
      toast(`已保留 ${ok.length} 个可用模型`);
      $("#ch-verify-results").classList.add("hidden");
    });
  } catch (e) {
    $("#ch-verify-results").innerHTML = `<div class="status-err">验证失败：${esc(e.message)}</div>`;
    hint.textContent = "";
  }
});

$("#picker-list").addEventListener("change", (e) => {
  if (e.target.classList.contains("pk-check")) {
    const m = PICKED.find((x) => x.id === e.target.dataset.id);
    if (m) m._on = e.target.checked;
  }
});
$("#picker-filter").addEventListener("input", () => { pickerRender(); syncPickerChecks(); });
$("#picker-all-free").addEventListener("click", () => { PICKED.forEach((m) => (m._on = m.free === true)); pickerRender(); syncPickerChecks(); });
$("#picker-all").addEventListener("click", () => { PICKED.forEach((m) => (m._on = true)); pickerRender(); syncPickerChecks(); });
$("#picker-clear").addEventListener("click", () => { PICKED.forEach((m) => (m._on = false)); pickerRender(); syncPickerChecks(); });
$("#picker-apply").addEventListener("click", () => {
  const on = PICKED.filter((m) => m._on).map((m) => m.id);
  // 合并：保留 textarea 里手填的、不在拉取列表中的项
  const manual = $("#ch-models").value.split("\n").map((s) => s.trim()).filter(Boolean)
    .filter((id) => !PICKED.some((m) => m.id === id));
  const merged = [...new Set([...manual, ...on])];
  $("#ch-models").value = merged.join("\n");
  $("#ch-model-picker").classList.add("hidden");
  toast(`已应用 ${on.length} 个模型` + (manual.length ? `（另保留手填 ${manual.length} 个）` : ""));
});

/* ---------------- 首次运行引导向导 ---------------- */

let wzStep = 1, wzSel = null;

async function maybeShowWizard() {
  try {
    const s = await api("/settings");
    if (!s.onboarded) showWizard();
  } catch (e) { /* ignore */ }
}

function showWizard() {
  wzStep = 1; wzSel = null;
  const provs = [
    ...PRESETS.filter((p) => p.key !== "custom").map((p) => ({ type: "preset", ...p })),
    ...FREE_CATALOG_CACHE.filter((e) => e.base_url).map((e) => ({ type: "free", label: e.name, base_url: e.base_url, models: e.models, icon: "🆓", hint: e.quota })),
  ];
  $("#wizard-providers").innerHTML = provs.map((p, i) => `
    <label class="wprov" data-i="${i}">
      <span class="wprov-icon">${p.icon || "🔌"}</span>
      <span class="wprov-name">${esc(p.label)}</span>
      <span class="muted">${esc((p.hint || p.notes || "").slice(0, 46))}</span>
    </label>`).join("");
  window._wzProviders = provs;
  $$("#wizard-providers .wprov").forEach((el) => el.addEventListener("click", () => {
    $$("#wizard-providers .wprov").forEach((x) => x.classList.remove("sel"));
    el.classList.add("sel");
    wzSel = provs[+el.dataset.i];
  }));
  wzGo(1);
  $("#wizard").classList.remove("hidden");
}

function wzGo(n) {
  wzStep = n;
  $$(".wizard-pane").forEach((p) => p.classList.toggle("hidden", +p.dataset.pane !== n));
  $$(".wstep").forEach((s) => s.classList.toggle("active", +s.dataset.step === n));
  $("#wizard-back").classList.toggle("hidden", n === 1);
  $("#wizard-next").textContent = n === 2 ? "创建渠道并完成" : n === 3 ? "完成" : "下一步";
  if (n === 2 && wzSel) {
    $("#wz-baseurl").value = wzSel.base_url || "";
    $("#wz-name").value = wzSel.label || wzSel.name || "";
    $("#wz-models").value = "";
    $("#wz-key").value = "";
    $("#wz-status").textContent = "";
  }
}

$("#wizard-back").addEventListener("click", () => wzGo(Math.max(1, wzStep - 1)));
$("#wizard-skip").addEventListener("click", async () => {
  await api("/settings", { method: "PUT", body: { onboarded: true } });
  $("#wizard").classList.add("hidden");
});
$("#wizard-next").addEventListener("click", async () => {
  if (wzStep === 1) {
    if (!wzSel) return toast("先选择一个服务商", "err");
    wzGo(2);
  } else if (wzStep === 2) {
    const body = {
      preset: wzSel.type === "preset" ? wzSel.key : "custom",
      name: $("#wz-name").value || wzSel.label || "新渠道",
      base_url: $("#wz-baseurl").value.trim(),
      api_key: $("#wz-key").value,
      models: $("#wz-models").value.split("\n").map((s) => s.trim()).filter(Boolean),
    };
    if (!body.base_url) return toast("接口地址不能为空", "err");
    if (!body.models.length) return toast("至少需要一个模型（可点「自动获取模型」）", "err");
    $("#wz-status").textContent = "创建中…";
    try {
      const ch = await api("/channels", { method: "POST", body });
      CHANNELS.push(ch);
      let msg = "✅ 渠道已创建";
      try { // 顺手做一次连通测试
        const t = await api(`/channels/${ch.id}/test`, { method: "POST" });
        msg = t.ok ? `✅ 渠道已创建并测试通过（${t.latency_ms}ms）` : `⚠️ 渠道已创建，但测试未通过：${t.detail}`;
      } catch (e) { /* 忽略 */ }
      $("#wz-done-msg").textContent = msg;
      await renderAccessBlocks(body.models[0], "#wz-access-card");
      wzGo(3);
    } catch (e) { $("#wz-status").textContent = "创建失败：" + e.message; }
  } else {
    await api("/settings", { method: "PUT", body: { onboarded: true } });
    $("#wizard").classList.add("hidden");
    switchView("channels");
  }
});

$("#wz-fetch").addEventListener("click", async () => {
  $("#wz-status").textContent = "正在拉取模型…";
  try {
    const r = await api("/channels/__probe__/fetch_models", {
      method: "POST",
      body: { name: "(向导)", base_url: $("#wz-baseurl").value.trim(), api_key: $("#wz-key").value, models: [] },
    });
    const ms = (r.models || []).map((m) => m.id);
    if (!ms.length) { $("#wz-status").textContent = "上游未返回模型"; return; }
    // 免费优先置顶
    ms.sort((a, b) => 0);
    const freeOnes = (r.models || []).filter((m) => m.free === true).map((m) => m.id);
    $("#wz-models").value = (freeOnes.length ? freeOnes : ms).slice(0, 30).join("\n");
    $("#wz-status").textContent = `拉取到 ${r.total} 个模型` +
      (r.free_count ? `，已自动填入 ${freeOnes.length || Math.min(r.total, 30)} 个` + (freeOnes.length ? "免费模型" : "") : "，已填入前 30 个");
  } catch (e) { $("#wz-status").textContent = "拉取失败：" + e.message; }
});

$("#wz-test").addEventListener("click", async () => {
  $("#wz-status").textContent = "测试中…";
  try {
    const r = await api("/channels/__probe__/test", {
      method: "POST",
      body: { name: "(向导)", base_url: $("#wz-baseurl").value.trim(), api_key: $("#wz-key").value,
              models: $("#wz-models").value.split("\n").map((s) => s.trim()).filter(Boolean) },
    });
    $("#wz-status").textContent = r.ok ? `✅ 连通成功 ${r.latency_ms}ms` : "❌ " + (r.detail || "").slice(0, 80);
  } catch (e) { $("#wz-status").textContent = "测试失败：" + e.message; }
});

/* ---------------- 接入配置一键复制 ---------------- */

function copyText(t) {
  navigator.clipboard.writeText(t).then(() => toast("已复制到剪贴板"));
}

function accessBlocks(keyName, keyValue, model) {
  const base = location.origin + "/v1";
  return [
    ["① 通用信息（ChatBox / NextChat / LobeChat 等）",
     `Base URL：${base}\nAPI Key：${keyValue}\n模型名：${model || "auto"}`],
    ["② 环境变量（Claude Code / Codex CLI 等）",
     `set OPENAI_BASE_URL=${base}\nset OPENAI_API_KEY=${keyValue}`],
    ["③ curl 自测命令",
     `curl ${base}/chat/completions -H "Authorization: Bearer ${keyValue}" -H "Content-Type: application/json" -d "{\\"model\\":\\"${model || "auto\\"}","messages":[{"role":"user","content":"你好"}]}"`],
    ["④ 供导入工具使用的 JSON",
     JSON.stringify({ name: keyName, base_url: base, api_key: keyValue, model: model || "auto" }, null, 2)],
  ];
}

async function renderAccessBlocks(model, target = "#access-blocks") {
  let kv = (window._keys || []).find((k) => k.enabled);
  if (!kv) {
    try {
      window._keys = await api("/keys");
      kv = (window._keys || []).find((k) => k.enabled);
    } catch (e) { /* 面板口令场景忽略 */ }
  }
  showAccessBlocksTo(kv ? kv.name : "默认密钥", kv ? kv.key : "（到 API Keys 页生成后复制）", model, target);
}

function showAccessBlocksTo(keyName, keyValue, model, target = "#access-blocks") {
  if (target === "#access-blocks") $("#access-key-name").textContent = keyName;
  $(target).innerHTML = accessBlocks(keyName, keyValue, model).map(([title, text]) => `
    <div class="access-block">
      <div class="row" style="margin-bottom:4px"><b>${title}</b>
        <span class="spacer"></span>
        <button class="btn small" onclick='copyText(${JSON.stringify(text)})'>复制</button>
      </div>
      <pre class="code" style="margin:0">${esc(text)}</pre>
    </div>`).join("");
}

function showAccessBlocks(keyName, keyValue, model) {
  showAccessBlocksTo(keyName, keyValue, model, "#access-blocks");
  $("#modal-access").classList.remove("hidden");
}

/* ---------------- 免费资源 ---------------- */

let FREE = [];

function timeAgo(ts) {
  if (!ts) return "";
  const s = Math.max(1, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return s + " 秒前";
  if (s < 3600) return Math.floor(s / 60) + " 分钟前";
  if (s < 86400) return Math.floor(s / 3600) + " 小时前";
  return Math.floor(s / 86400) + " 天前";
}

function freeResultHTML(r) {
  if (!r) return '<div class="free-result dim">尚未测试</div>';
  const when = timeAgo(r.ts);
  if (r.ok) {
    return `<div class="free-result status-ok">✅ ${r.mode === "probe" ? "地址可达" : "测试通过"} · ${r.latency_ms}ms · ${esc(when)}<span class="dim"> ${esc(r.detail || "")}</span></div>`;
  }
  return `<div class="free-result status-err">❌ 失败 · ${esc(when)}<span class="dim"> ${esc(r.detail || "")}</span></div>`;
}

const KIND_LABEL = { tier: "免费层", limited: "限时免费", keyless: "免 Key 公益", points: "产品内积分" };

let FREE_META = null;
let freeAutoInFlight = false;

async function refreshFreeMeta() {
  const m = await api("/free/meta");
  FREE_META = m;
  const line = $("#free-meta-line");
  if (line) {
    const parts = [`内置 ${m.builtin_count} 条（目录核对于 ${m.builtin_checked}）`];
    if (m.custom_count) parts.push(`自定义 ${m.custom_count} 条`);
    if (m.last_attempt_ts) parts.push(`上次在线检索：${timeAgo(m.last_attempt_ts)}`);
    if (m.latest_source_date) parts.push(`源页面最新更新：${m.latest_source_date}`);
    line.textContent = parts.join(" · ");
  }
  const extra = $("#free-meta-extra");
  if (extra) {
    extra.innerHTML = "";
    if (m.updatable_count > 0) {
      const b = document.createElement("button");
      b.className = "btn small accent-cyan";
      b.textContent = `🔄 有 ${m.updatable_count} 条可更新`;
      b.title = "点开在线检索，勾选「更新已有」后确认才写入目录";
      b.addEventListener("click", openFreeSearchModal);
      extra.appendChild(b);
    }
    const info = document.createElement("span");
    info.className = "muted";
    if (!m.auto_check) info.textContent = "自动检查已关闭（可在设置页开启）";
    else if (m.next_auto_ts) info.textContent = `下次自动检查：${new Date(m.next_auto_ts * 1000).toLocaleString()}（只更新缓存，不改目录）`;
    else info.textContent = "24 小时自动检查已开启（只更新缓存，不改目录）";
    extra.appendChild(info);
  }
  return m;
}

// C5：打开免费资源页时若距上次检索 >24h，后台静默检查一次
function maybeAutoCheckFree(m) {
  if (freeAutoInFlight || !m || !m.auto_check) return;
  const now = Math.floor(Date.now() / 1000);
  const last = m.last_attempt_ts || 0;
  if (last && now - last < 86400) return;
  if (m.next_auto_ts && now < m.next_auto_ts) return;
  let localTs = 0;
  try { localTs = Number(localStorage.getItem("zj_free_auto_ts") || 0); } catch (e) {}
  if (localTs && now - localTs < 600) return; // 多标签页/快速切换视图的本地防抖（10 分钟）
  freeAutoInFlight = true;
  try { localStorage.setItem("zj_free_auto_ts", String(now)); } catch (e) {}
  api("/free/auto_check", { method: "POST", timeout: 70000 })
    .then((r) => {
      if (!r || r.busy || r.skipped) return;
      if (r.updatable_count > 0) {
        toast(`自动检查完成：发现 ${r.updatable_count} 条可更新（未改目录，可点「在线检索」确认）`);
      }
      refreshFreeMeta().catch(() => {});
    })
    .catch(() => {})
    .finally(() => { freeAutoInFlight = false; });
}

async function loadFree() {
  FREE = await api("/free/list");
  FREE_CATALOG_CACHE = FREE;
  const okCount = FREE.filter((e) => e.result && e.result.ok).length;
  const sumEl = $("#free-summary");
  if (sumEl) sumEl.textContent = FREE.length ? `共 ${FREE.length} 条，最近测速通过 ${okCount} 条。` : "";
  $("#free-list").innerHTML = FREE.map((e) => {
    const kindTag = `<span class="tag kind-${e.kind}">${KIND_LABEL[e.kind] || "免费层"}</span>`;
    const keyTag = e.needs_key ? '<span class="tag">需注册 Key</span>' : '<span class="tag kind-keyless">免 Key</span>';
    const customTag = e.custom ? '<span class="tag kind-tag">自定义</span>' : "";
    const updTag = e.overridden ? '<span class="tag kind-keyless" title="由在线检索的「更新已有条目」写入">已在线更新</span>' : "";
    const checked = `<span class="dim">额度核对：${esc(e.checked || "-")}</span>`;
    const signup = e.signup ? `<a class="free-link" href="${esc(e.signup)}" target="_blank" rel="noopener">官网/注册 ↗</a>` : "";
    const keyInput = e.needs_key && e.base_url
      ? `<input type="password" class="free-key" data-id="${e.id}" placeholder="粘贴 API Key（留空只测地址可达）">` : "";
    return `<div class="panel free-card" data-id="${e.id}">
      <div class="free-head">
        <b>${esc(e.name)}</b> ${kindTag} ${keyTag} ${customTag} ${updTag}
        <span class="spacer"></span>
        ${signup}
        <button class="btn small" onclick="freeTest('${e.id}')">测试</button>
        ${e.base_url ? `<button class="btn small primary" onclick="freeAddChannel('${e.id}')">添加为渠道</button>` : ""}
        ${e.custom ? `<button class="btn small" onclick="freeEditCustom('${e.id}')">编辑</button>
        <button class="btn small danger" onclick="freeDelCustom('${e.id}')">删除</button>` : ""}
      </div>
      <div class="free-quota">🎁 ${esc(e.quota || "-")} ${checked}</div>
      ${e.notes ? `<div class="muted">${esc(e.notes)}</div>` : ""}
      <div class="free-models">${e.models.map((m) => `<span class="tag">${esc(m)}</span>`).join("")}</div>
      ${keyInput}
      ${freeResultHTML(e.result)}
    </div>`;
  }).join("") || '<div class="empty">目录为空</div>';
  try {
    const m = await refreshFreeMeta();
    maybeAutoCheckFree(m);
  } catch (e) { /* 摘要加载失败不影响目录展示 */ }
}

async function freeTest(id) {
  const keyInput = document.querySelector(`.free-key[data-id="${id}"]`);
  const key = keyInput ? keyInput.value.trim() : "";
  const card = document.querySelector(`.free-card[data-id="${id}"]`);
  const resBox = card.querySelector(".free-result");
  if (resBox) resBox.outerHTML = '<div class="free-result dim">测试中，请稍候…</div>';
  try {
    const r = await api("/free/test", { method: "POST", body: { id, api_key: key }, timeout: 45000 });
    const entry = FREE.find((x) => x.id === id);
    if (entry) entry.result = r;
    const box = card.querySelector(".free-result");
    box.outerHTML = freeResultHTML(r);
  } catch (e) {
    const box = card.querySelector(".free-result");
    if (box) box.outerHTML = `<div class="free-result status-err">❌ ${esc(e.message)}</div>`;
  }
}

$("#btn-free-test-all").addEventListener("click", async () => {
  const btn = $("#btn-free-test-all");
  btn.disabled = true;
  btn.textContent = "测速中 0/" + FREE.length;
  for (const e of FREE) {
    btn.textContent = `测速中 ${FREE.indexOf(e) + 1}/${FREE.length}`;
    await freeTest(e.id);
  }
  btn.disabled = false;
  btn.textContent = "⚡ 全部测速";
  toast("全部测速完成");
});

function freeAddChannel(id) {
  const e = FREE.find((x) => x.id === id);
  if (!e) return;
  if (!e.base_url) { toast("该条目接口地址未配置，先点「编辑」补全 base_url", "err"); return; }
  openChannelModal(null);
  $("#ch-preset").value = "custom";
  $("#ch-name").value = e.name;
  $("#ch-baseurl").value = e.base_url;
  $("#ch-models").value = e.models.join("\n");
  $("#ch-note").value = `来自免费目录（${e.quota || "额度以官网为准"}）`;
  const kindMap = { tier: "free_tier", keyless: "keyless", limited: "limited", points: "points" };
  $("#ch-quota-type").value = kindMap[e.kind] || "paid";
  $("#channel-modal-title").textContent = "从免费目录添加渠道";
  if (!e.needs_key) toast("免 Key 服务：直接点「保存」即可");
}

function openFreeCustomModal(entry) {
  window._editingFreeId = entry ? entry.id : "";
  $("#free-custom-modal-title").textContent = entry ? "编辑自定义条目" : "自定义免费服务条目";
  $("#fc-name").value = entry ? entry.name : "";
  $("#fc-baseurl").value = entry ? (entry.base_url || "") : "";
  $("#fc-models").value = entry ? entry.models.join("\n") : "";
  $("#fc-needskey").checked = entry ? !!entry.needs_key : true;
  $("#fc-kind").value = entry ? (entry.kind || "tier") : "tier";
  $("#fc-quota").value = entry ? (entry.quota || "") : "";
  $("#fc-signup").value = entry ? (entry.signup || "") : "";
  $("#fc-notes").value = entry ? (entry.notes || "") : "";
  $("#fc-err").textContent = "";
  $("#modal-free-custom").classList.remove("hidden");
}
window.freeEditCustom = (id) => openFreeCustomModal(FREE.find((x) => x.id === id));

$("#btn-free-add-custom").addEventListener("click", () => openFreeCustomModal(null));
$("#fc-cancel").addEventListener("click", () => $("#modal-free-custom").classList.add("hidden"));
$("#fc-save").addEventListener("click", async () => {
  const body = {
    name: $("#fc-name").value,
    base_url: $("#fc-baseurl").value,
    models: $("#fc-models").value.split("\n").map((s) => s.trim()).filter(Boolean),
    needs_key: $("#fc-needskey").checked,
    kind: $("#fc-kind").value,
    quota: $("#fc-quota").value,
    signup: $("#fc-signup").value,
    notes: $("#fc-notes").value,
  };
  try {
    if (window._editingFreeId) {
      body.touch_checked = true;
      await api(`/free/custom/${window._editingFreeId}`, { method: "PUT", body });
    } else {
      await api("/free/custom", { method: "POST", body });
    }
    $("#modal-free-custom").classList.add("hidden");
    toast("条目已保存"); loadFree();
  } catch (e) { $("#fc-err").textContent = e.message; }
});
window.freeDelCustom = async (id) => {
  if (!confirm("删除该自定义条目？")) return;
  await api(`/free/custom/${id}`, { method: "DELETE" });
  toast("已删除"); loadFree();
};
window.freeTest = freeTest;
window.freeAddChannel = freeAddChannel;

/* ---------------- 设置：免费资源检索源管理（C1：网页类 / GitHub 订阅类） ---------------- */

const DEFAULT_FREE_SOURCES_V2 = [
  { id: "web_aihot", type: "web", name: "AIHOT 免费 Token 聚合", url: "https://aihot.news/free-tokens", enabled: true },
  { id: "web_jidan", type: "web", name: "赛博鸡蛋 免费 API 表格", url: "https://jidan.si/deals/free-api", enabled: true },
  { id: "gh_awesome_freellm", type: "github", name: "awesome-freellm-apis 中文清单（每日同步）", url: "https://raw.githubusercontent.com/open-free-llm-api/awesome-freellm-apis/main/README.zh-CN.md", enabled: true },
  { id: "gh_cybird_free_llm", type: "github", name: "FREE-LLM-API-Provider 清单（带接口地址）", url: "https://raw.githubusercontent.com/CYBIRD-D/FREE-LLM-API-Provider/main/README.zh-CN.md", enabled: true },
];
let FREE_SOURCES = [];   // 设置页编辑态的 v2 检索源列表
let SRC_STATUS = {};     // url -> {ok, text} 检测/上次缓存状态

function srcTypeLabel(t) { return t === "github" ? "GitHub 订阅" : "网页"; }

function renderSourceList() {
  for (const type of ["web", "github"]) {
    const box = $(type === "web" ? "#src-list-web" : "#src-list-github");
    if (!box) continue;
    const rows = FREE_SOURCES.map((s, idx) => ({ s, idx })).filter((x) => (x.s.type === type));
    box.innerHTML = rows.map(({ s, idx }) => {
      const st = SRC_STATUS[s.url];
      const badge = st
        ? `<span class="src-badge ${st.ok ? "ok" : "err"}" title="${esc(st.text)}">${esc(st.text)}</span>`
        : '<span class="src-badge idle">未检测</span>';
      return `<div class="src-row" data-idx="${idx}">
        <input type="checkbox" class="src-on" ${s.enabled ? "checked" : ""} title="启用/停用">
        <div class="src-main"><div class="src-name">${esc(s.name || s.url)}</div>
        <a class="src-url" href="${esc(s.url)}" target="_blank" rel="noopener" title="${esc(s.url)}">${esc(s.url)}</a></div>
        ${badge}
        <button class="btn small src-test" type="button">检测</button>
        <button class="btn small danger src-del" type="button">删除</button>
      </div>`;
    }).join("") || `<div class="muted" style="padding:6px 0">暂无${srcTypeLabel(type)}源；点右上角添加，或点下方「恢复默认源」。</div>`;
  }
}

function toggleSrcAddRow(kind, show) {
  const box = $(kind === "gh" ? "#src-add-gh" : "#src-add-web");
  if (box) box.classList.toggle("hidden", !show);
}

function addFreeSource(kind) {
  const isGh = kind === "github";
  const nameEl = $(isGh ? "#src-gh-name" : "#src-web-name");
  const urlEl = $(isGh ? "#src-gh-url" : "#src-web-url");
  const url = (urlEl.value || "").trim();
  if (!/^https?:\/\/[^\s/$.?#].[^\s]*$/i.test(url)) {
    $("#src-msg").textContent = "地址需为 http/https 开头的完整网址";
    return;
  }
  if (FREE_SOURCES.some((s) => s.url === url)) { $("#src-msg").textContent = "该地址已在列表中"; return; }
  if (FREE_SOURCES.length >= 20) { $("#src-msg").textContent = "最多 20 个检索源，请先删除不用的源"; return; }
  FREE_SOURCES.push({ id: "", type: isGh ? "github" : "web", name: (nameEl.value || "").trim().slice(0, 60), url, enabled: true });
  nameEl.value = ""; urlEl.value = "";
  toggleSrcAddRow(isGh ? "gh" : "web", false);
  $("#src-msg").textContent = "已添加，点「保存设置」后生效";
  renderSourceList();
}

$("#free-src-panel")?.addEventListener("change", (e) => {
  const row = e.target.closest(".src-row");
  if (!row) return;
  const idx = Number(row.dataset.idx);
  if (e.target.classList.contains("src-on") && FREE_SOURCES[idx]) {
    FREE_SOURCES[idx].enabled = e.target.checked;
    $("#src-msg").textContent = "已修改启用状态，点「保存设置」后生效";
  }
});

$("#free-src-panel")?.addEventListener("click", async (e) => {
  const row = e.target.closest(".src-row");
  if (!row) return;
  const idx = Number(row.dataset.idx);
  const s = FREE_SOURCES[idx];
  if (!s) return;
  if (e.target.closest(".src-del")) {
    FREE_SOURCES.splice(idx, 1);
    renderSourceList();
    $("#src-msg").textContent = "已删除，点「保存设置」后生效";
    return;
  }
  const testBtn = e.target.closest(".src-test");
  if (testBtn) {
    testBtn.disabled = true;
    testBtn.textContent = "检测中…";
    $("#src-msg").textContent = `正在检测：${s.name || s.url}…`;
    try {
      const r = await api("/free/sources/test", { method: "POST", body: { type: s.type, name: s.name, url: s.url }, timeout: 60000 });
      const m = r.meta || {};
      const date = m.latest_checked || m.repo_updated || "";
      SRC_STATUS[s.url] = r.ok
        ? { ok: true, text: `✅ ${r.item_count} 条 · ${m.parser || r.kind || ""}${m.via_mirror ? " · 镜像" : ""}${date ? " · " + date : ""}` }
        : { ok: false, text: `❌ ${r.error || "失败"}` };
      $("#src-msg").textContent = r.ok ? `检测通过：解析出 ${r.item_count} 条${r.sample && r.sample.length ? "（如：" + r.sample.slice(0, 3).join("、") + "）" : ""}` : `检测失败：${r.error || "未知原因"}`;
    } catch (err) {
      SRC_STATUS[s.url] = { ok: false, text: `❌ ${err.message}` };
      $("#src-msg").textContent = "检测失败：" + err.message;
    }
    renderSourceList();
  }
});

$("#btn-src-add-web")?.addEventListener("click", () => toggleSrcAddRow("web", $("#src-add-web").classList.contains("hidden")));
$("#btn-src-add-gh")?.addEventListener("click", () => toggleSrcAddRow("gh", $("#src-add-gh").classList.contains("hidden")));
$("#src-web-cancel")?.addEventListener("click", () => toggleSrcAddRow("web", false));
$("#src-gh-cancel")?.addEventListener("click", () => toggleSrcAddRow("gh", false));
$("#src-web-ok")?.addEventListener("click", () => addFreeSource("web"));
$("#src-gh-ok")?.addEventListener("click", () => addFreeSource("github"));
$("#btn-src-reset")?.addEventListener("click", () => {
  if (!confirm("恢复默认的 4 个检索源（2 个网页 + 2 个 GitHub 订阅）？当前自定义源将被替换，点「保存设置」后生效。")) return;
  FREE_SOURCES = DEFAULT_FREE_SOURCES_V2.map((s) => Object.assign({}, s));
  renderSourceList();
  $("#src-msg").textContent = "已恢复默认源，点「保存设置」后生效";
});

/* ---------------- 设置 ---------------- */

// 勾选「启动时不显示主窗口」时顺手勾上「关闭窗口时最小化到托盘」，
// 避免从托盘恢复主窗口后点关闭反而直接退出服务
$("#set-start-min")?.addEventListener("change", () => {
  if ($("#set-start-min").checked) $("#set-tray").checked = true;
});

async function loadSettings() {
  const s = await api("/settings");
  $("#set-port").value = s.port;
  $("#set-host").value = s.host;
  $("#set-autostart").checked = !!s.autostart;
  $("#set-tray").checked = !!s.tray_on_close;
  $("#set-start-min").checked = !!s.start_minimized;
  $("#set-auth").checked = !!s.auth_required;
  $("#set-timeout").value = s.timeout_seconds;
  $("#set-ctimeout").value = s.connect_timeout;
  $("#set-cool-fails").value = s.cooldown_failures;
  $("#set-cool-sec").value = s.cooldown_seconds;
  $("#set-free-auto").checked = s.free_auto_check !== false;
  FREE_SOURCES = (s.free_sources_v2 || []).map((x) => Object.assign({}, x));
  $("#src-msg").textContent = "";
  renderSourceList();
  $("#gw-url").textContent = `${location.protocol}//${s.host === "0.0.0.0" ? location.hostname : s.host}:${s.port}/v1`;
  // 用最近一次检索缓存的状态预填每个源的徽标（不联网）
  api("/free/meta").then((m) => {
    for (const sm of (m.sources || [])) {
      if (SRC_STATUS[sm.url] || !sm.checked) continue;
      const date = sm.latest_checked || sm.repo_updated || "";
      SRC_STATUS[sm.url] = sm.ok
        ? { ok: true, text: `上次: ${sm.item_count} 条 · ${sm.parser || ""}${date ? " · " + date : ""}` }
        : { ok: false, text: `上次失败: ${sm.error || "未知"}` };
    }
    renderSourceList();
  }).catch(() => {});
}

$("#btn-clear-pwd").addEventListener("click", async () => {
  await api("/settings", { method: "PUT", body: { clear_admin_password: true } });
  toast("面板口令已清除，刷新后无需登录");
});
/* ---------------- 备份与恢复 ---------------- */

$("#btn-backup-export").addEventListener("click", async () => {
  if (!confirm("导出备份文件？注意：文件包含明文 API Key，请妥善保管。")) return;
  try {
    const cfg = await api("/backup?sanitize=false");
    const blob = new Blob([JSON.stringify(cfg, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    const d = new Date();
    a.href = URL.createObjectURL(blob);
    a.download = `ZhuanJia-backup-${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}${String(d.getDate()).padStart(2, "0")}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    $("#backup-msg").textContent = "已导出 " + a.download;
  } catch (e) { $("#backup-msg").textContent = "导出失败：" + e.message; }
});

$("#btn-backup-import").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  try {
    const cfg = JSON.parse(await f.text());
    if (!confirm("导入将覆盖当前渠道/路由/密钥/免费条目配置，确定继续？")) return;
    const r = await api("/restore", { method: "POST", body: { config: cfg } });
    $("#backup-msg").textContent = `已恢复：渠道 ${r.channels} · 规则 ${r.aliases} · 密钥 ${r.api_keys} · 免费 ${r.free_custom}`;
    toast("恢复成功，即将刷新页面");
    setTimeout(() => location.reload(), 1200);
  } catch (err) {
    $("#backup-msg").textContent = "导入失败：" + err.message;
    toast("导入失败：" + err.message, "err");
  }
});

$("#btn-save-settings").addEventListener("click", async () => {
  const btn = $("#btn-save-settings");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "保存中…";
  const body = {
    port: +$("#set-port").value,
    host: $("#set-host").value,
    auth_required: $("#set-auth").checked,
    autostart: $("#set-autostart").checked,
    tray_on_close: $("#set-tray").checked,
    start_minimized: $("#set-start-min").checked,
    free_sources_v2: FREE_SOURCES,
    free_auto_check: $("#set-free-auto").checked,
    timeout_seconds: +$("#set-timeout").value,
    connect_timeout: +$("#set-ctimeout").value,
    cooldown_failures: +$("#set-cool-fails").value,
    cooldown_seconds: +$("#set-cool-sec").value,
  };
  const pwd = $("#set-adminpwd").value;
  if (pwd) body.admin_password = pwd;
  let r = null;
  try {
    r = await api("/settings", { method: "PUT", body });
  } catch (e) {
    $("#settings-msg").textContent = "保存失败：" + e.message;
    toast("保存失败：" + e.message, "err");
    btn.disabled = false;
    btn.textContent = "保存设置";
    return;
  }
  btn.disabled = false;
  btn.textContent = "保存设置";
  $("#settings-msg").textContent = "已保存" + (r.restart_required ? " · 端口/地址修改需重启程序生效" : "");
  toast("设置已保存");
  setTimeout(() => ($("#settings-msg").textContent = ""), 4000);
});

/* ---------------- 表格列宽拖拽 + 记忆 ----------------
 * 说明：表头（thead）是静态 HTML，tbody 重绘不影响列宽；
 * 宽度按列名存 localStorage["zj_colw_<tableId>"]，刷新/切视图/重开浏览器自动套用；
 * 首次拖动某表时才切到 table-layout:fixed（避免影响未拖过的表默认排版）；
 * 双击列右边缘恢复默认宽度。 */
const COL_MIN_W = 60;
const RESUMABLE_TABLE_IDS = ["channel-table", "log-table", "key-table", "recent-table"];

function colKeyOf(th, idx) {
  return (th.dataset.colkey || th.textContent || "").trim() || ("col" + idx);
}

function loadColWidths(tableId) {
  try {
    const raw = localStorage.getItem("zj_colw_" + tableId);
    const obj = raw ? JSON.parse(raw) : null;
    return obj && typeof obj === "object" ? obj : null;
  } catch (e) { return null; }
}

function saveColWidths(tableId, map) {
  try {
    if (map) localStorage.setItem("zj_colw_" + tableId, JSON.stringify(map));
    else localStorage.removeItem("zj_colw_" + tableId);
  } catch (e) { /* 隐私模式/配额满时忽略 */ }
}

function tableIsVisible(tbl) {
  return !!(tbl && tbl.offsetParent !== null && tbl.getBoundingClientRect().width > 0);
}

function applyColumnWidths(tbl, widths) {
  const ths = [...tbl.querySelectorAll("thead th")];
  let total = 0;
  ths.forEach((th, i) => {
    const key = colKeyOf(th, i);
    const def = tbl._colDefaults ? tbl._colDefaults[key] : null;
    let w = widths && widths[key] != null ? Number(widths[key]) : def;
    if (!Number.isFinite(w) || w < COL_MIN_W) w = def || COL_MIN_W;
    w = Math.round(w);
    th.style.width = w + "px";
    total += w;
  });
  if (ths.length) {
    tbl.style.tableLayout = "fixed";
    tbl.style.width = total + "px";
    tbl.classList.add("col-fixed");
    tbl.dataset.colFixed = "1";
  }
}

function ensureColFixed(tbl) {
  if (tbl.dataset.colFixed === "1") return true;
  if (!tableIsVisible(tbl)) return false;
  const ths = [...tbl.querySelectorAll("thead th")];
  if (!ths.length) return false;
  // 先按当前自动布局测量每列默认宽度
  if (!tbl._colDefaults) {
    const defaults = {};
    ths.forEach((th, i) => { defaults[colKeyOf(th, i)] = Math.max(COL_MIN_W, Math.round(th.getBoundingClientRect().width)); });
    tbl._colDefaults = defaults;
  }
  applyColumnWidths(tbl, null);
  return true;
}

function currentWidthMap(tbl) {
  const map = {};
  [...tbl.querySelectorAll("thead th")].forEach((th, i) => {
    map[colKeyOf(th, i)] = Math.round(th.getBoundingClientRect().width);
  });
  return map;
}

function resetColumnWidth(tbl, th, idx) {
  const key = colKeyOf(th, idx);
  const defs = tbl._colDefaults || {};
  if (!defs[key]) return;
  const map = currentWidthMap(tbl);
  // 若所有列都已回到默认宽度（误差 1px 内）→ 整体退出固定布局
  const allDefault = Object.keys(defs).every((k) => Math.abs((map[k] || 0) - defs[k]) <= 1 || k === key);
  if (allDefault) {
    [...tbl.querySelectorAll("thead th")].forEach((t) => { t.style.width = ""; });
    tbl.style.tableLayout = "";
    tbl.style.width = "";
    tbl.classList.remove("col-fixed");
    tbl.dataset.colFixed = "";
    saveColWidths(tbl.id, null);
    return;
  }
  map[key] = defs[key];
  applyColumnWidths(tbl, map);
  saveColWidths(tbl.id, currentWidthMap(tbl));
}

function startColumnDrag(tbl, th, idx, ev) {
  if (!ensureColFixed(tbl)) return;
  ev.preventDefault();
  ev.stopPropagation();
  const startX = ev.clientX;
  const startW = Math.max(COL_MIN_W, Math.round(th.getBoundingClientRect().width));
  const resizer = ev.currentTarget;
  resizer.classList.add("active");
  document.body.classList.add("col-resizing");
  const onMove = (e) => {
    const w = Math.max(COL_MIN_W, Math.round(startW + (e.clientX - startX)));
    th.style.width = w + "px";
    const ths = [...tbl.querySelectorAll("thead th")];
    tbl.style.width = ths.reduce((s, t) => s + Math.round(t.getBoundingClientRect().width), 0) + "px";
  };
  const onUp = () => {
    resizer.classList.remove("active");
    document.body.classList.remove("col-resizing");
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    saveColWidths(tbl.id, currentWidthMap(tbl));
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

function initResizableTables() {
  for (const id of RESUMABLE_TABLE_IDS) {
    const tbl = document.getElementById(id);
    if (!tbl || tbl.dataset.colInit === "1") continue;
    tbl.dataset.colInit = "1";
    // 包一层横向滚动容器
    if (tbl.parentElement && !tbl.parentElement.classList.contains("tbl-wrap")) {
      const wrap = document.createElement("div");
      wrap.className = "tbl-wrap";
      tbl.parentElement.insertBefore(wrap, tbl);
      wrap.appendChild(tbl);
    }
    // 表头插入拖拽手柄
    [...tbl.querySelectorAll("thead th")].forEach((th, idx) => {
      th.title = th.title || "拖动右边缘调整列宽，双击恢复默认";
      const h = document.createElement("span");
      h.className = "col-resizer";
      h.title = "拖动调整列宽；双击恢复默认";
      h.addEventListener("mousedown", (e) => startColumnDrag(tbl, th, idx, e));
      h.addEventListener("dblclick", (e) => {
        e.preventDefault(); e.stopPropagation();
        ensureColFixed(tbl);
        resetColumnWidth(tbl, th, idx);
      });
      h.addEventListener("click", (e) => e.stopPropagation());
      th.appendChild(h);
    });
  }
}

function applyVisibleTableWidths() {
  for (const id of RESUMABLE_TABLE_IDS) {
    const tbl = document.getElementById(id);
    if (!tbl || !tableIsVisible(tbl)) continue;
    const saved = loadColWidths(id);
    if (!saved) continue;
    // 已有记忆宽度：套用（首次确保默认宽度快照存在）
    if (tbl._colDefaults == null) {
      const defaults = {};
      [...tbl.querySelectorAll("thead th")].forEach((th, i) => {
        defaults[colKeyOf(th, i)] = Math.max(COL_MIN_W, Math.round(th.getBoundingClientRect().width));
      });
      tbl._colDefaults = defaults;
    }
    applyColumnWidths(tbl, saved);
  }
}

/* ---------------- 启动 ---------------- */

async function boot() {
  try {
    PRESETS = await api("/presets");
    CHANNELS = await api("/channels");
  } catch (e) { return; } // 401 已弹出登录
  fillPresetSelect();
  fillChannelFilter();
  $("#gw-url").textContent = location.origin + "/v1";
  switchView(initialView());
  setInterval(() => {
    if ($(".view:not(.hidden)")?.dataset.view === "dashboard") loadOverview();
  }, 30000);
}

$("#login-btn").addEventListener("click", () => tryLogin($("#login-pwd").value).catch(() => $("#login-err").classList.remove("hidden")));
$("#login-pwd").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#login-btn").click(); });

// 表格列宽拖拽初始化（脚本位于 body 末尾，DOM 已就绪）
initResizableTables();

(async () => {
  // 探测是否需要登录：请求一个只读接口
  try {
    const r = await fetch("/admin/api/presets", { headers: ADMIN_TOKEN ? { "X-Admin-Token": ADMIN_TOKEN } : {} });
    if (r.status === 401) { showLogin(); return; }
    PRESETS = await r.json();
    CHANNELS = await api("/channels");
    fillPresetSelect();
    fillChannelFilter();
    $("#gw-url").textContent = location.origin + "/v1";
    switchView(initialView());
    api("/free/list").then((l) => { FREE_CATALOG_CACHE = l; }).catch(() => {});
    maybeShowWizard();
    setInterval(() => {
      if ($(".view:not(.hidden)")?.dataset.view === "dashboard") loadOverview();
    }, 30000);
  } catch (e) {
    showLogin();
  }
})();
