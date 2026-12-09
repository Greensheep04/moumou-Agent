"use strict";

const $ = (id) => document.getElementById(id);

const TERMINAL_STREAM_STOP = new Set([
  "completed", "human_accepted", "quality_rejected", "agent_incomplete",
  "interrupted", "error", "failed", "dead",
]);

const STATUS_LABELS = {
  starting: "正在启动", running: "正在运行", waiting: "等待确认", stopping: "正在停止",
  interrupted: "已中断", last_saved: "历史运行中", human_accepted: "审阅已通过",
  quality_rejected: "审阅未通过", agent_incomplete: "未完成", error: "运行出错",
  agent_completed_quality_unreviewed: "已交付，待审阅", pending: "待审阅",
  DONE: "已完成", READY: "已就绪", RUNNING: "执行中", WAITING_HUMAN: "等待答复",
  BLOCKED: "遇到阻塞", DEAD: "未完成", PENDING: "等待依赖", FAILED: "执行失败",
};

const ROLE_LABELS = {
  planner: "主规划代理", lead: "技术负责人", dev: "开发代理", qa: "测试代理",
  release: "发布代理", chief_editor: "总编辑", reporter: "记者代理",
  fact_checker: "事实核查员", editor: "编辑代理", fund_manager: "基金经理",
  research: "投研代理", risk: "风控代理", marketing: "市场代理",
};

const ROLE_COUNT = 10;

function readIdSet(storageKey) {
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey) || "[]");
    return new Set(Array.isArray(raw) ? raw.map(String) : []);
  } catch {
    return new Set();
  }
}

function writeIdSet(storageKey, setObj) {
  try {
    localStorage.setItem(storageKey, JSON.stringify([...setObj]));
  } catch {
    // Ignore storage quota errors in restricted browsing modes.
  }
}

const TOOL_LABELS = {
  web_search: "联网检索", read_source: "精读来源", source_history: "查询来源库",
  source_access_audit: "审计来源记录", verify_source_quote: "批量引文核验",
  verify_artifact_quote: "终稿引文核验", read_file: "读取文件", write_file: "写入文件",
  apply_patch: "批量修改文件", delete_file: "删除文件", list_files: "查看目录",
  search_files: "搜索文件", shell: "执行命令", run_python: "运行 Python",
  check_delivery: "预检交付物", submit_plan: "提交协作计划", submit_result: "提交成果",
  ask_human: "向你确认", report_blocked: "报告阻塞",
};

const state = {
  id: null,
  scenario: "",
  stream: null,
  snapshot: null,
  settings: null,
  events: new Map(),
  eventsByTask: new Map(),
  liveTurns: new Map(),
  tab: "agents",
  workspace: null,
  path: "",
  drafts: new Map(),
  staged: new Set(),
  consumed: new Set(),
  pendingKey: "",
  lastDetailKey: "",
  lastAgentsStructKey: "",
  lastWorkspaceOwners: "",
  lastResultsKey: "",
  lastPhasesKey: "",
  uiOpen: new Map(),
  rounds: new Map(),
  activeTrails: new Map(),
  requestPhase: new Map(),
  trails: [],
  roleOrder: [],
  lastProgress: "",
  stopRequested: false,
  focusTask: null,
  composerMode: "followup",
  previewState: null,
  serverError: "",
  localError: "",
  dismissedServerError: "",
  focusedRequests: new Set(),
  confirmBypass: false,
  pinnedRuns: readIdSet("moumou-pinned-runs"),
  archivedRuns: readIdSet("moumou-archived-runs"),
  lastArchivedRun: null,
  undoTimer: null,
  allRunsCache: [],
};

const activeOperations = new Map();
let browserRequest = 0;

function statusText(status) {
  return STATUS_LABELS[status] || status || "状态未知";
}

function statusTone(status) {
  if (["starting", "running", "RUNNING", "READY"].includes(status)) return "running";
  if (["waiting", "WAITING_HUMAN", "PENDING", "stopping", "last_saved"].includes(status)) return "waiting";
  if (["human_accepted", "DONE", "completed"].includes(status)) return "success";
  if (["error", "FAILED", "DEAD", "BLOCKED", "quality_rejected", "agent_incomplete", "interrupted"].includes(status)) return "error";
  return "";
}

function roleLabel(role, taskId = "") {
  if (ROLE_LABELS[role]) return ROLE_LABELS[role];
  if (!role && /^t\d+$/.test(taskId)) return "主代理";
  return role || "代理";
}

function syncRoleOrder(tasks) {
  for (const task of (tasks || [])) {
    const key = task?.role || task?.id;
    if (key && !state.roleOrder.includes(key)) state.roleOrder.push(key);
  }
}

function roleColorIndex(role, taskId = "", tasks = null) {
  if (tasks) syncRoleOrder(tasks);
  const key = String(role || taskId || "default");
  let idx = state.roleOrder.indexOf(key);
  if (idx === -1) {
    state.roleOrder.push(key);
    idx = state.roleOrder.length - 1;
  }
  return idx % ROLE_COUNT;
}

function eventRoleKey(event, tasks) {
  const task = (tasks || []).find((item) => item.id === event.task);
  return task?.role || event.role || (event.agent ? event.agent.split("@")[0] : "");
}

function eventRoleName(event, tasks) {
  return roleLabel(eventRoleKey(event, tasks), event.task || "");
}

function eventRoleIdx(event, tasks) {
  return roleColorIndex(eventRoleKey(event, tasks), event.task || "", tasks);
}

function toolLabel(tool) {
  return TOOL_LABELS[tool] || tool || "执行工具";
}

function formatTime(at) {
  if (!at) return "";
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString("zh-HK", {hour12: false});
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return s + " 秒";
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem ? `${m} 分 ${rem} 秒` : `${m} 分`;
}

function formatCompactDuration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return s + "s";
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem ? `${m}m ${rem}s` : `${m}m`;
}

function formatBytes(bytes) {
  if (bytes === undefined || bytes === null) return "";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

function elapsed(start, end = Date.now()) {
  return Math.max(0, Math.round((end - new Date(start).getTime()) / 1000));
}

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined && text !== null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}

function svgIcon(paths, size = 14, cls = "") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  if (cls) svg.setAttribute("class", cls);
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  for (const [tag, attrs] of paths) {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    svg.append(el);
  }
  return svg;
}

function folderSvg() {
  return svgIcon([["path", {d: "M1.8 4.2A1.2 1.2 0 0 1 3 3h3l1.4 1.5H13a1.2 1.2 0 0 1 1.2 1.2v6.1A1.2 1.2 0 0 1 13 13H3a1.2 1.2 0 0 1-1.2-1.2V4.2z"}]], 14, "file-icon");
}

function fileSvg() {
  return svgIcon([
    ["path", {d: "M4 2h5.2L12.5 5.3V13a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1z"}],
    ["polyline", {points: "9 2 9 5.5 12.5 5.5"}],
  ], 14, "file-icon");
}

function eyeSvg() {
  return svgIcon([
    ["path", {d: "M1.5 8s2.4-4 6.5-4 6.5 4 6.5 4-2.4 4-6.5 4-6.5-4-6.5-4z"}],
    ["circle", {cx: "8", cy: "8", r: "1.9"}],
  ], 15);
}

function downloadSvg() {
  return svgIcon([
    ["path", {d: "M8 2.5v7.5"}],
    ["polyline", {points: "5 7.2 8 10.2 11 7.2"}],
    ["path", {d: "M3 13h10"}],
  ], 15);
}

function chevronSvg() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "chevron");
  svg.setAttribute("width", "12");
  svg.setAttribute("height", "12");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.8");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  const pl = document.createElementNS(ns, "polyline");
  pl.setAttribute("points", "6 4 10 8 6 12");
  svg.append(pl);
  return svg;
}

function button(text, fn, cls = "btn-secondary btn-sm") {
  const el = node("button", text, cls);
  el.type = "button";
  el.addEventListener("click", fn);
  return el;
}

function apiPath(suffix = "", params = {}) {
  const query = new URLSearchParams(params);
  if (state.scenario) query.set("scenario", state.scenario);
  const qs = query.toString();
  return "/api/runs/" + state.id + suffix + (qs ? "?" + qs : "");
}

async function api(url, data, method = undefined) {
  const httpMethod = method || (data === undefined ? "GET" : "POST");
  const init = {method: httpMethod};
  if (data !== undefined) {
    init.headers = {"Content-Type": "application/json"};
    init.body = JSON.stringify(data);
  }
  const response = await fetch(url, init);
  let result = {};
  try {
    result = await response.json();
  } catch {
    result = {};
  }
  if (!response.ok) {
    const err = new Error(typeof result.detail === "string" ? result.detail : "请求无法处理，请检查输入。");
    err.status = response.status;
    err.code = result.code || "";
    throw err;
  }
  return result;
}

function syncErrorBanner() {
  const visibleServer = state.serverError && state.serverError !== state.dismissedServerError
    ? state.serverError
    : "";
  const message = state.localError || visibleServer;
  $("error-text").textContent = message;
  $("error").hidden = !message;
}

function setError(message = "") {
  state.localError = message || "";
  syncErrorBanner();
}

function setServerError(message = "") {
  const next = message || "";
  if (next !== state.serverError) {
    state.serverError = next;
    if (!next || next !== state.dismissedServerError) {
      state.dismissedServerError = "";
    }
  }
  syncErrorBanner();
}

function dismissError() {
  if (state.localError) {
    state.localError = "";
  } else if (state.serverError) {
    state.dismissedServerError = state.serverError;
  }
  syncErrorBanner();
}

/* ======================== Safe Zero-Dependency Markdown Renderer ======================== */

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatInlineMd(raw) {
  const codeSlots = [];
  let text = escapeHtml(raw).replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = codeSlots.length;
    codeSlots.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  text = text.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeSlots[Number(idx)] || "");
  return text;
}

function renderMarkdownHtml(mdText) {
  const lines = String(mdText || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      const codeLines = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      out.push(`<pre class="md-code-block"><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
      continue;
    }
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      out.push("<hr>");
      i++;
      continue;
    }
    const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      out.push(`<h${level}>${formatInlineMd(hMatch[2].trim())}</h${level}>`);
      i++;
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const parseRow = (r) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
      const headers = parseRow(line);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        bodyRows.push(parseRow(lines[i]));
        i++;
      }
      const thead = "<thead><tr>" + headers.map((h) => `<th>${formatInlineMd(h)}</th>`).join("") + "</tr></thead>";
      const tbody = "<tbody>" + bodyRows.map((row) =>
        "<tr>" + headers.map((_, c) => `<td>${formatInlineMd(row[c] || "")}</td>`).join("") + "</tr>"
      ).join("") + "</tbody>";
      out.push(`<table>${thead}${tbody}</table>`);
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      const quoteLines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quoteLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      out.push(`<blockquote>${formatInlineMd(quoteLines.join("\n")).replace(/\n/g, "<br>")}</blockquote>`);
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(`<li>${formatInlineMd(lines[i].replace(/^\s*[-*+]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${formatInlineMd(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }
    if (!line.trim()) {
      i++;
      continue;
    }
    const para = [];
    while (
      i < lines.length && lines[i].trim()
      && !/^\s*(?:```|#{1,4}\s|>\s?|[-*+]\s|\d+\.\s|([-*_])\1{2,}\s*$)/.test(lines[i])
      && !(lines[i].includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1]))
    ) {
      para.push(lines[i]);
      i++;
    }
    out.push(`<p>${formatInlineMd(para.join("\n")).replace(/\n/g, "<br>")}</p>`);
  }
  return out.join("\n");
}

function markdownNode(text) {
  const div = node("div", undefined, "md-body");
  div.innerHTML = renderMarkdownHtml(text);
  return div;
}

/* ======================== Session List & Run Lifecycle ======================== */

let scrollProgressRaf = 0;

function updateScrollProgress() {
  const thread = $("thread");
  const bar = $("scroll-progress");
  if (!thread || !bar) return;
  const max = thread.scrollHeight - thread.clientHeight;
  const ratio = max > 4 ? Math.min(1, Math.max(0, thread.scrollTop / max)) : 0;
  bar.style.transform = `scaleX(${ratio.toFixed(4)})`;
}

function scheduleScrollProgress() {
  updateScrollProgress();
  if (scrollProgressRaf) return;
  scrollProgressRaf = requestAnimationFrame(() => {
    scrollProgressRaf = 0;
    updateScrollProgress();
  });
}

function updateArchivedNote() {
  const note = $("archived-count-note");
  const restoreBtn = $("restore-archived-runs");
  if (!note || !restoreBtn) return;
  const n = state.archivedRuns.size;
  note.textContent = n ? `当前已隐藏 ${n} 条归档会话` : "当前无隐藏会话";
  restoreBtn.disabled = n === 0;
}

function showUndoToast(title, runId) {
  state.lastArchivedRun = runId;
  const toast = $("undo-toast");
  const bar = $("undo-bar");
  $("undo-text").textContent = `已归档「${title}」`;
  toast.hidden = false;
  bar.style.transition = "none";
  bar.style.transform = "scaleX(1)";
  requestAnimationFrame(() => {
    bar.style.transition = "transform 5000ms linear";
    bar.style.transform = "scaleX(0)";
  });
  clearTimeout(state.undoTimer);
  state.undoTimer = setTimeout(() => {
    toast.hidden = true;
    state.lastArchivedRun = null;
  }, 5000);
}

function undoArchive() {
  if (!state.lastArchivedRun) return;
  const runId = state.lastArchivedRun;
  state.archivedRuns.delete(runId);
  writeIdSet("moumou-archived-runs", state.archivedRuns);
  state.lastArchivedRun = null;
  clearTimeout(state.undoTimer);
  $("undo-toast").hidden = true;
  renderRunsList();
  updateArchivedNote();
  selectRun(runId);
}

function togglePinRun(runId) {
  if (state.pinnedRuns.has(runId)) state.pinnedRuns.delete(runId);
  else state.pinnedRuns.add(runId);
  writeIdSet("moumou-pinned-runs", state.pinnedRuns);
  renderRunsList();
}

function archiveRun(runId, title) {
  state.archivedRuns.add(runId);
  state.pinnedRuns.delete(runId);
  writeIdSet("moumou-archived-runs", state.archivedRuns);
  writeIdSet("moumou-pinned-runs", state.pinnedRuns);
  updateArchivedNote();
  if (state.id === runId) {
    const nextRun = state.allRunsCache.find((r) => !state.archivedRuns.has(r.id));
    if (nextRun) selectRun(nextRun.id);
    else {
      resetRun(null);
      localStorage.removeItem("moumou-active-run");
    }
  }
  renderRunsList();
  showUndoToast(title, runId);
}

function renderRunsList() {
  const visible = state.allRunsCache.filter((r) => !state.archivedRuns.has(r.id));
  visible.sort((a, b) => Number(state.pinnedRuns.has(b.id)) - Number(state.pinnedRuns.has(a.id)));
  if (!visible.length) {
    const empty = node("div", undefined, "empty-state");
    empty.append(
      node("strong", state.allRunsCache.length ? "会话已全部归档" : "暂无历史会话"),
      node("span", state.allRunsCache.length ? "可在「设置 → 外观与偏好」中一键恢复归档。" : "在下方输入任务即可开始协作，或展开上方挂载已有运行。"),
    );
    $("runs").replaceChildren(empty);
    return;
  }
  $("runs").replaceChildren(...visible.map((run) => {
    const isPinned = state.pinnedRuns.has(run.id);
    const el = node("div", undefined, "run-item" + (run.id === state.id ? " selected" : ""));
    el.tabIndex = 0;
    el.setAttribute("role", "button");

    const top = node("div", undefined, "run-item-top");
    const titleWrap = node("div", undefined, "run-item-title-wrap");
    if (isPinned) titleWrap.append(node("span", "置顶", "run-item-pin"));
    const title = node("span", run.title, "run-item-title");
    title.title = run.title;
    titleWrap.append(title);

    const actions = node("div", undefined, "row-actions");
    const pinBtn = node("button", isPinned ? "取消" : "置顶", "row-btn");
    pinBtn.type = "button";
    pinBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      togglePinRun(run.id);
    });
    const archBtn = node("button", "归档", "row-btn danger");
    archBtn.type = "button";
    archBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      archiveRun(run.id, run.title);
    });
    actions.append(pinBtn, archBtn);
    top.append(titleWrap, actions);

    const meta = node("div", undefined, "run-item-meta");
    meta.append(
      node("span", "", "status-dot " + statusTone(run.status)),
      node("span", statusText(run.status)),
    );
    el.append(top, meta);
    el.addEventListener("click", () => selectRun(run.id));
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        selectRun(run.id);
      }
    });
    return el;
  }));
}

async function listRuns() {
  const {runs, history_root} = await api("/api/runs");
  const rootEl = $("history-root");
  rootEl.textContent = history_root;
  rootEl.title = history_root;
  state.allRunsCache = runs || [];
  renderRunsList();
  updateArchivedNote();
}

function isRunActiveStatus(status) {
  return ["running", "waiting", "starting"].includes(status);
}

function hideComposerConfirm() {
  const bar = $("composer-confirm");
  if (bar) bar.hidden = true;
}

function updateComposerModeUI() {
  const hasPending = Boolean(state.snapshot?.pending?.length);
  const runningActive = Boolean(state.id && isRunActiveStatus(state.snapshot?.status));
  const canFollowup = Boolean(state.id && state.snapshot?.can_followup);
  $("composer-mode-bar").hidden = !canFollowup || hasPending;
  const isFollowup = canFollowup && state.composerMode === "followup";
  $("mode-followup").classList.toggle("active", isFollowup);
  $("mode-followup").setAttribute("aria-pressed", isFollowup ? "true" : "false");
  $("mode-new").classList.toggle("active", !isFollowup);
  $("mode-new").setAttribute("aria-pressed", !isFollowup ? "true" : "false");

  const compose = $("compose");
  const goalInput = $("goal-input");
  const sendBtn = $("send-task");
  const sendLabel = sendBtn.querySelector(".btn-label");
  compose.classList.toggle("is-deferred", hasPending);
  goalInput.rows = hasPending ? 1 : 2;
  sendBtn.className = hasPending ? "btn-secondary magnetic" : "btn-primary magnetic";
  if (!runningActive || isFollowup) hideComposerConfirm();

  let btnText = "发送任务";
  if (hasPending) {
    goalInput.placeholder = "请先处理上方的确认请求";
    btnText = "发送新任务";
    $("compose-hint").textContent = "当前任务仍在运行，发送将开启新会话";
  } else if (!state.id) {
    goalInput.placeholder = "输入任务目标、限制条件与期望交付物…";
    btnText = "发送任务";
    $("compose-hint").textContent = "Ctrl / ⌘ + Enter 发送";
  } else if (isFollowup) {
    const nextIdx = (state.snapshot?.phases?.length || 1) + 1;
    goalInput.placeholder = `输入第 ${nextIdx} 轮追发任务（将继承当前工作区文件与团队记忆）…`;
    btnText = "继续追发";
    $("compose-hint").textContent = "将在当前会话内续跑 · Ctrl / ⌘ + Enter 发送";
  } else if (runningActive) {
    goalInput.placeholder = "输入新任务要求（将开启一个全新独立会话）…";
    btnText = "发送新任务";
    $("compose-hint").textContent = "当前任务仍在运行，发送将开启新会话";
  } else {
    goalInput.placeholder = "输入新任务要求（将开启一个全新独立会话）…";
    btnText = "发送新任务";
    $("compose-hint").textContent = state.snapshot?.web ? "将开启全新会话" : "当前为只读历史运行 · 发送将开启新会话";
  }
  if (sendLabel) sendLabel.textContent = btnText;
  else sendBtn.textContent = btnText;
}

function resetRun(id, scenario = "") {
  state.stream?.close();
  browserRequest++;
  Object.assign(state, {
    id, scenario, stream: null, snapshot: null, pendingKey: "",
    lastDetailKey: "", lastAgentsStructKey: "", lastWorkspaceOwners: "", lastResultsKey: "", lastPhasesKey: "",
    workspace: null, path: "", trails: [], roleOrder: [], lastProgress: "",
    stopRequested: false, focusTask: null, composerMode: "followup",
    serverError: "", localError: "", dismissedServerError: "",
  });
  state.uiOpen.clear();
  state.focusedRequests.clear();
  state.confirmBypass = false;
  hideComposerConfirm();
  state.rounds.clear();
  state.activeTrails.clear();
  state.requestPhase.clear();
  state.events.clear();
  state.eventsByTask.clear();
  state.liveTurns.clear();
  state.staged.clear();
  state.consumed.clear();
  activeOperations.clear();
  ["rounds", "pending", "detail-body"].forEach((k) => $(k).replaceChildren());
  $("welcome").hidden = Boolean(id);
  $("run-status").hidden = !id;
  $("run-status").textContent = id ? "正在读取" : "";
  $("run-status").className = "status-pill";
  $("run-model").hidden = true;
  $("run-title").textContent = id ? "正在载入运行…" : "新建任务";
  $("connection").textContent = "";
  $("inspector-summary").textContent = "";
  ["scenario", "stop", "run-controls", "focus-bar"].forEach((k) => { $(k).hidden = true; });
  setError();
  const thread = $("thread");
  if (thread) thread.scrollTo({top: 0, behavior: "instant"});
  updateComposerModeUI();
  scheduleScrollProgress();
  if (!id) renderDetail(true);
}

function openEventStream(id, scenario) {
  state.stream?.close();
  const stream = new EventSource(apiPath("/events"));
  state.stream = stream;
  stream.addEventListener("update", (e) => {
    if (state.stream !== stream) return;
    const payload = JSON.parse(e.data);
    $("connection").textContent = "";
    addEvents(payload.events, payload.snapshot);
    render(payload.snapshot);
    if (TERMINAL_STREAM_STOP.has(payload.snapshot.status)) {
      stream.close();
      state.stream = null;
      finalizeAllLiveTurns();
    }
  });
  stream.onerror = () => {
    if (state.stream === stream && state.snapshot && !TERMINAL_STREAM_STOP.has(state.snapshot.status)) {
      $("connection").textContent = "连接重连中…";
    }
  };
}

async function selectRun(id, scenario = "") {
  resetRun(id, scenario);
  const revision = browserRequest;
  localStorage.setItem("moumou-active-run", id);
  try {
    const snapshot = await api(apiPath());
    if (revision !== browserRequest) return;
    state.scenario = snapshot.scenario;
    render(snapshot);
    openEventStream(id, state.scenario);
    listRuns().catch((failure) => setError(failure.message));
  } catch (failure) {
    if (revision === browserRequest) setError(failure.message);
  }
}

/* ======================== Per-Round Containers & Unified Work Trail ======================== */

function phaseNumber(phase) {
  const m = String(phase || "").match(/(\d+)$/);
  return m ? Number(m[1]) : 1;
}

function phaseFromTaskId(taskId) {
  const m = String(taskId || "").match(/^t(\d+)(?:\.|$)/);
  return m ? `task_${m[1]}` : "";
}

function phaseOfEvent(event, snapshot) {
  if (event?.phase && /^task_\d+$/.test(event.phase)) return event.phase;
  const fromTask = phaseFromTaskId(event?.task);
  if (fromTask) return fromTask;
  if (event?.request?.task_id) {
    const reqPhase = phaseFromTaskId(event.request.task_id);
    if (reqPhase) {
      if (event.request.id) state.requestPhase.set(event.request.id, reqPhase);
      return reqPhase;
    }
  }
  if (event?.response?.request_id && state.requestPhase.has(event.response.request_id)) {
    return state.requestPhase.get(event.response.request_id);
  }
  const latest = snapshot?.phases?.length ? snapshot.phases[snapshot.phases.length - 1].phase : "task_1";
  const resolved = latest || "task_1";
  if (event?.request?.id) state.requestPhase.set(event.request.id, resolved);
  return resolved;
}

function ensureRound(phase) {
  const key = phase || "task_1";
  const existing = state.rounds.get(key);
  if (existing) return existing;
  const num = phaseNumber(key);
  const section = node("section", undefined, "round");
  section.dataset.phase = key;
  if (num > 1) {
    section.append(node("div", `第 ${num} 轮`, "phase-divider"));
  }
  const goal = node("div", undefined, "round-goal");
  const activity = node("div", undefined, "round-activity");
  const answer = node("div", undefined, "round-answer");
  section.append(goal, activity, answer);

  const container = $("rounds");
  let inserted = false;
  for (const child of container.children) {
    if (phaseNumber(child.dataset.phase) > num) {
      container.insertBefore(section, child);
      inserted = true;
      break;
    }
  }
  if (!inserted) container.append(section);
  const entry = {phase: key, num, section, goal, activity, answer};
  state.rounds.set(key, entry);
  return entry;
}

function eventTimestampMs(event) {
  const raw = event?.start || event?.at;
  if (!raw) return Date.now();
  const ts = new Date(raw).getTime();
  return Number.isNaN(ts) ? Date.now() : ts;
}

function ensureWorkTrail(phase, parent, event) {
  const key = phase || "task_1";
  for (const [otherPhase] of state.activeTrails) {
    if (otherPhase !== key) closeActiveTrail(otherPhase);
  }
  const existing = state.activeTrails.get(key);
  if (existing) return existing;
  const startedAt = eventTimestampMs(event);
  const el = node("div", undefined, "work-trail is-active");
  const toggle = node("button", undefined, "work-trail-toggle");
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", "false");
  const dot = node("span", "", "trail-live-dot");
  const headline = node("span", "正在处理…", "work-trail-headline");
  const duration = node("span", "", "work-trail-duration");
  const chev = chevronSvg();
  chev.classList.add("work-trail-chevron");
  toggle.append(dot, headline, duration, chev);

  const drawer = node("div", undefined, "work-trail-drawer");
  const drawerInner = node("div", undefined, "work-trail-drawer-inner");
  const list = node("div", undefined, "work-trail-list");
  drawerInner.append(list);
  drawer.append(drawerInner);
  el.append(toggle, drawer);

  toggle.addEventListener("click", () => {
    const open = el.classList.toggle("is-open");
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    scheduleScrollProgress();
    setTimeout(scheduleScrollProgress, 260);
  });

  const trail = {
    phase: key,
    el, toggle, dot, headline, duration, list,
    startedAt, lastAt: startedAt,
    thinkCount: 0, stepCount: 0,
    liveHeadline: "",
    active: true,
  };
  state.activeTrails.set(key, trail);
  state.trails.push(trail);
  (parent || ensureRound(key).activity).append(el);
  return trail;
}

function updateTrailTiming(trail, nowMs = Date.now()) {
  if (!trail) return;
  const endMs = trail.active ? Math.max(nowMs, trail.startedAt) : Math.max(trail.lastAt, trail.startedAt);
  const sec = Math.max(0, Math.round((endMs - trail.startedAt) / 1000));
  trail.duration.textContent = sec > 0 ? formatCompactDuration(sec) : (trail.active ? "0s" : "");
}

function setTrailHeadline(trail, text, event) {
  if (!trail) return;
  const ts = eventTimestampMs(event);
  if (ts > trail.lastAt) trail.lastAt = ts;
  if (text) {
    trail.liveHeadline = text;
    if (trail.active) {
      trail.headline.textContent = text;
      trail.headline.title = text;
    }
  }
  updateTrailTiming(trail);
}

function settleTrailSummary(trail) {
  if (!trail) return;
  const parts = [];
  if (trail.thinkCount) parts.push(`思考 ${trail.thinkCount} 轮`);
  if (trail.stepCount) parts.push(`执行 ${trail.stepCount} 步`);
  const summary = parts.length ? parts.join(" · ") : (trail.liveHeadline || "已完成处理");
  trail.headline.textContent = summary;
  trail.headline.title = trail.liveHeadline || summary;
  updateTrailTiming(trail);
}

function closeActiveTrail(phase) {
  if (phase) {
    const trail = state.activeTrails.get(phase);
    if (!trail) return;
    trail.active = false;
    trail.el.classList.remove("is-active");
    settleTrailSummary(trail);
    state.activeTrails.delete(phase);
    return;
  }
  for (const [key] of [...state.activeTrails]) {
    closeActiveTrail(key);
  }
}

function updateActiveTrailTiming() {
  const now = Date.now();
  for (const trail of state.activeTrails.values()) {
    if (trail.active) updateTrailTiming(trail, now);
  }
}

/* ======================== Live Streaming Thinking & Content ======================== */

function getOrCreateLiveTurn(event, snapshot) {
  const reqId = event.request_id || `${event.task}:${event.step || "live"}`;
  let turn = state.liveTurns.get(reqId);
  if (turn) return turn;
  const roleName = eventRoleName(event, snapshot?.tasks);
  const rIdx = eventRoleIdx(event, snapshot?.tasks);
  turn = {
    reqId, task: event.task || "", roleName, roleIdx: rIdx,
    thinkingItem: null, thinkingLabel: null, thinkingBody: null, thinkingText: "",
    contentWrap: null, contentCard: null, contentBody: null, contentText: "", cursor: null,
    done: false,
  };
  state.liveTurns.set(reqId, turn);
  return turn;
}

function handleStreamEvent(event, snapshot, phase, fragment) {
  const turn = getOrCreateLiveTurn(event, snapshot);
  if (event.channel === "reasoning" && event.delta) {
    const trail = ensureWorkTrail(phase, fragment, event);
    if (!turn.thinkingItem) {
      const item = node("div", undefined, "trail-item trail-thinking is-live");
      item.dataset.task = turn.task;
      item.dataset.roleIdx = String(turn.roleIdx);
      if (state.focusTask && turn.task && turn.task !== state.focusTask) item.hidden = true;
      const head = node("div", undefined, "trail-thinking-head");
      const label = node("span", `${turn.roleName} · 思考思路`, "trail-thinking-label");
      label.dataset.roleIdx = String(turn.roleIdx);
      const meta = node("span", "思考中…", "trail-thinking-meta");
      head.append(label, meta);
      const body = node("div", "", "trail-thinking-body");
      item.append(head, body);
      trail.list.append(item);
      trail.thinkCount += 1;
      turn.thinkingItem = item;
      turn.thinkingLabel = meta;
      turn.thinkingBody = body;
    }
    turn.thinkingText += event.delta;
    turn.thinkingBody.textContent = turn.thinkingText;
    if (trail.el.classList.contains("is-open")) {
      turn.thinkingBody.scrollTop = turn.thinkingBody.scrollHeight;
    }
    const tail = turn.thinkingText.trim().split(/\n+/).pop() || "";
    const shortTail = tail.length > 72 ? tail.slice(-72) : tail;
    setTrailHeadline(trail, shortTail ? `${turn.roleName} · 思考中：${shortTail}` : `${turn.roleName} · 正在思考`, event);
    scheduleScrollProgress();
    return;
  }
  if (event.channel === "content" && event.delta) {
    if (!turn.contentCard) {
      closeActiveTrail(phase);
      const wrap = node("div", undefined, "stream-turn");
      wrap.dataset.task = turn.task;
      if (state.focusTask && turn.task && turn.task !== state.focusTask) wrap.hidden = true;
      const card = node("div", undefined, "stream-content-card");
      card.dataset.roleIdx = String(turn.roleIdx);
      const head = node("div", undefined, "stream-role-tag");
      head.dataset.roleIdx = String(turn.roleIdx);
      head.append(node("span", "", "status-dot running"), node("span", `${turn.roleName}${turn.task ? " · " + turn.task : ""}`));
      const body = node("div", "", "md-body");
      const cursor = node("span", "", "stream-cursor");
      card.append(head, body, cursor);
      wrap.append(card);
      (fragment || ensureRound(phase).activity).append(wrap);
      turn.contentWrap = wrap;
      turn.contentCard = card;
      turn.contentBody = body;
      turn.cursor = cursor;
    }
    turn.contentText += event.delta;
    turn.contentBody.textContent = turn.contentText;
    scheduleScrollProgress();
    return;
  }
  if (event.channel === "done") {
    finalizeLiveTurn(turn);
  }
}

function finalizeLiveTurn(turn) {
  if (!turn || turn.done) return;
  turn.done = true;
  if (turn.thinkingItem) {
    turn.thinkingItem.classList.remove("is-live");
    if (turn.thinkingLabel) {
      turn.thinkingLabel.textContent = `${turn.thinkingText.length} 字`;
    }
  }
  if (turn.cursor) turn.cursor.remove();
  if (turn.contentCard && turn.contentText.trim()) {
    turn.contentBody.innerHTML = renderMarkdownHtml(turn.contentText);
    const dot = turn.contentCard.querySelector(".status-dot");
    if (dot) dot.className = "status-dot success";
  } else if (turn.contentWrap) {
    turn.contentWrap.remove();
  }
  scheduleScrollProgress();
}

function finalizeAllLiveTurns() {
  for (const turn of state.liveTurns.values()) {
    finalizeLiveTurn(turn);
  }
  closeActiveTrail();
}

/* ======================== Activity Log & Tool Cards ======================== */

function progressText(event, tasks) {
  const who = eventRoleName(event, tasks);
  if (event.event === "delegate") {
    if (event.tool === "plan_applied" && event.count) return `${who}已拆解并派发 ${event.count} 个子任务。`;
    if (event.tool === "child_blocked") return `${who}遇到阻塞，等待上级处理。`;
    if (event.tool === "child_resumed") return `${who}已安排恢复受阻任务。`;
    if (event.tool === "recovery_exhausted") return `${who}结束了对受阻任务的恢复。`;
  }
  if (event.event === "published_version" && event.count) {
    const files = (event.files || []).join("、");
    const extra = event.count > (event.files || []).length ? ` 等 ${event.count} 份文件` : "";
    return `${who}已发布 ${files}${extra}。`;
  }
  if (event.event === "acceptance" && event.tool === "verdict" && event.count) {
    return who + (event.status === "error" ? "的机器验收有检查项未通过。" : `已通过全部 ${event.count} 项机器验收。`);
  }
  if (event.event === "llm" && event.status === "error") {
    return who + (event.timeout ? "的模型请求超时。" : "的模型请求出错。");
  }
  if (["blocked", "blocker_reported"].includes(event.event)) return `${who}报告了任务阻塞。`;
  if (event.event === "budget_wrapup") return `${who}进入时间预算收尾阶段。`;
  if (event.event === "instructor_task_posted") return `团队已收到 ${event.task.toUpperCase()} 任务指令。`;
  return "";
}

function activityHeadline(event, tasks) {
  const who = eventRoleName(event, tasks);
  if (event.event === "tool_started" || event.event === "tool") {
    const target = event.args_preview ? ` · ${event.args_preview}` : "";
    return `${who} · ${toolLabel(event.tool)}${target}`;
  }
  if (event.event === "llm_request_started") {
    return `${who} · 正在思考`;
  }
  if (event.event === "llm") {
    return event.status === "error" ? `${who} · 模型请求出错` : `${who} · 完成一轮思考`;
  }
  const milestone = progressText(event, tasks);
  if (milestone) return milestone;
  return "";
}

function buildActivityRow(event, tasks) {
  const row = node("div", undefined, "trail-item tool-row");
  row.dataset.task = event.task || "";
  const rIdx = eventRoleIdx(event, tasks);
  row.dataset.roleIdx = String(rIdx);
  if (state.focusTask && event.task && event.task !== state.focusTask) row.hidden = true;
  const head = node("div", undefined, "tool-row-head");
  const main = node("div", undefined, "tool-row-main");

  const isTool = ["tool", "tool_started"].includes(event.event);
  const isModel = ["llm", "llm_request_started"].includes(event.event);
  const isErr = event.status === "error";
  const badgeCls = "tool-badge" + (isErr ? " err" : isTool ? " tool" : "");

  const who = eventRoleName(event, tasks);
  let badgeText = who;
  let targetText = "";

  if (isTool) {
    badgeText = `${who} · ${toolLabel(event.tool)}`;
    targetText = event.args_preview || event.tool || "";
    if (event.event === "tool_started") targetText = (targetText ? targetText + " · " : "") + "执行中…";
  } else if (isModel) {
    badgeText = `${who} · 模型推理`;
    if (event.event === "llm_request_started") {
      targetText = `第 ${event.step || ""} 步请求中…`.trim();
    } else {
      const parts = [];
      if (event.tokens_out) parts.push(`输出 ${event.tokens_out} tok`);
      if (isErr) parts.push(event.timeout ? "超时" : "出错");
      else parts.push("完成");
      targetText = parts.join(" · ");
    }
  } else if (event.event === "acceptance") {
    badgeText = `${who} · 机器验收`;
    targetText = event.tool || "";
  } else {
    const labelMap = {
      delegate: "任务委派", role: "准备角色", published_version: "发布版本",
      declared_files_published: "声明交付", blocked: "任务阻塞",
      budget_wrapup: "预算收尾", instructor_task_posted: "发布任务", blocker_reported: "报告阻塞",
    };
    badgeText = `${who} · ${labelMap[event.event] || event.event}`;
    targetText = event.version || (event.files ? event.files.join(", ") : "");
  }

  const badgeEl = node("span", badgeText, badgeCls);
  if (!isErr) badgeEl.dataset.roleIdx = String(rIdx);
  main.append(badgeEl);
  if (targetText) {
    const tEl = node("span", targetText, "tool-target");
    tEl.title = targetText;
    main.append(tEl);
  }

  const timeParts = [formatTime(event.start || event.at)];
  if (["llm", "tool"].includes(event.event) && event.start && event.at) {
    timeParts.push(elapsed(event.start, new Date(event.at).getTime()) + "s");
  }
  head.append(main, node("span", timeParts.filter(Boolean).join(" · "), "tool-time"));
  row.append(head);

  if (event.output_preview) {
    row.append(node("pre", event.output_preview, "tool-output"));
  }
  return row;
}

function recordExecution(event, tasks, phase, fragment) {
  const isModel = ["llm", "llm_request_started"].includes(event.event);
  const key = event.key && [event.task, isModel ? "model" : "tool", event.key].join("/");
  const isStart = event.event.endsWith("_started");
  const isFinish = ["llm", "tool"].includes(event.event);
  const active = isFinish && key && activeOperations.get(key);
  if (active) {
    const updated = buildActivityRow(event, tasks);
    active.row.replaceWith(updated);
    activeOperations.delete(key);
    if (active.trail) setTrailHeadline(active.trail, activityHeadline(event, tasks), event);
    return;
  }
  const trail = ensureWorkTrail(phase, fragment, event);
  const row = buildActivityRow(event, tasks);
  trail.list.append(row);
  trail.stepCount += 1;
  setTrailHeadline(trail, activityHeadline(event, tasks), event);
  if (isStart && key) activeOperations.set(key, {event, row, trail});
}

function pushMiniEvent(event, tasks) {
  const tid = event.task;
  if (!tid) return;
  let list = state.eventsByTask.get(tid);
  if (!list) {
    list = [];
    state.eventsByTask.set(tid, list);
  }
  const time = formatTime(event.at);
  let text = "";
  if (event.event === "tool_started" || event.event === "tool") {
    const suffix = event.event === "tool_started" ? "执行中…" : (event.status === "error" ? "失败" : "完成");
    text = `${toolLabel(event.tool)}${event.args_preview ? " · " + event.args_preview : ""} (${suffix})`;
  } else if (event.event === "llm") {
    const sec = event.start ? elapsed(event.start, new Date(event.at).getTime()) + "s" : "";
    text = sec ? `模型推理完成 · ${sec}` : "模型推理完成";
  } else if (event.event === "published_version") {
    text = `已发布 ${(event.files || []).join(", ")}`;
  } else if (event.event === "acceptance" && event.tool === "verdict") {
    text = `机器验收${event.status === "error" ? "未通过" : "通过"}`;
  }
  if (!text) return;
  list.push({time, text});
  if (list.length > 16) list.shift();
}

function addEvents(events, snapshot) {
  if (!events || !events.length) return;
  const thread = $("thread");
  const follow = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 100;
  const fragments = new Map();
  function fragFor(phase) {
    let frag = fragments.get(phase);
    if (!frag) {
      frag = document.createDocumentFragment();
      fragments.set(phase, frag);
    }
    return frag;
  }

  for (const event of events) {
    if (state.events.has(event.id)) continue;
    state.events.set(event.id, event);
    const phase = phaseOfEvent(event, snapshot);
    const fragment = fragFor(phase);
    if (event.type === "stream") {
      handleStreamEvent(event, snapshot, phase, fragment);
      continue;
    }
    if (event.type === "activity") {
      pushMiniEvent(event, snapshot.tasks);
      if (event.event === "instructor_task_posted") {
        closeActiveTrail();
      }
      const progress = progressText(event, snapshot.tasks);
      if (progress && state.lastProgress !== progress) {
        state.lastProgress = progress;
        const trail = ensureWorkTrail(phase, fragment, event);
        const p = node("p", progress, "trail-item progress-milestone");
        p.dataset.task = event.task || "";
        if (state.focusTask && event.task && event.task !== state.focusTask) p.hidden = true;
        trail.list.append(p);
        setTrailHeadline(trail, progress, event);
      }
      recordExecution(event, snapshot.tasks, phase, fragment);
    } else {
      closeActiveTrail(phase);
      const card = node("details", undefined, "human-event");
      const prefix = event.type === "request" ? "代理请求确认" : event.type === "answer" ? "你的答复" : "团队通知";
      const decisionLabel = {approve: "已批准", revise: "打回修改", reject: "已拒绝"}[event.response?.decision];
      const answerBody = decisionLabel
        ? (event.response?.text ? `[${decisionLabel}] ${event.response.text}` : `[${decisionLabel}]`)
        : (event.response?.text || event.response?.decision);
      const text = event.request?.summary || answerBody || event.text || "";
      if (event.response) {
        state.staged.delete(event.response.request_id);
        state.consumed.add(event.response.request_id);
      }
      const summary = node("summary");
      summary.append(chevronSvg(), node("span", `${prefix} · ${formatTime(event.at)}`));
      card.append(summary, node("pre", text));
      fragment.append(card);
    }
  }
  for (const [phase, frag] of fragments) {
    if (frag.childNodes.length) ensureRound(phase).activity.append(frag);
  }
  if (follow) thread.scrollTop = thread.scrollHeight;
  scheduleScrollProgress();
}

/* ======================== Subagent Focus Filter ======================== */

function setFocusTask(taskId) {
  state.focusTask = state.focusTask === taskId ? null : taskId;
  const focused = state.focusTask;
  if (focused) {
    const task = (state.snapshot?.tasks || []).find((t) => t.id === focused);
    $("focus-label").textContent = `聚焦：${roleLabel(task?.role, focused)} (${focused})`;
    $("focus-bar").dataset.roleIdx = String(roleColorIndex(task?.role, focused, state.snapshot?.tasks));
    $("focus-bar").hidden = false;
  } else {
    delete $("focus-bar").dataset.roleIdx;
    $("focus-bar").hidden = true;
  }
  for (const act of document.querySelectorAll("#rounds .round-activity")) {
    for (const el of act.children) {
      if (el.classList.contains("work-trail")) {
        const items = [...el.querySelectorAll(".trail-item")];
        let visible = 0;
        for (const item of items) {
          const match = !focused || !item.dataset.task || item.dataset.task === focused;
          item.hidden = !match;
          if (match) visible++;
        }
        el.hidden = Boolean(focused && visible === 0);
        continue;
      }
      const tid = el.dataset.task;
      el.hidden = Boolean(focused && tid && tid !== focused);
    }
  }
  renderDetail(false);
  scheduleScrollProgress();
}

/* ======================== Main Render Loop ======================== */

function render(snapshot) {
  const statusChanged = state.snapshot?.status !== snapshot.status;
  state.snapshot = snapshot;
  syncRoleOrder(snapshot.tasks);

  $("run-title").textContent = snapshot.title;
  const pill = $("run-status");
  pill.hidden = false;
  pill.textContent = statusText(snapshot.status);
  pill.className = "status-pill " + statusTone(snapshot.status);

  const modelChip = $("run-model");
  const modelParts = [
    snapshot.model?.model || (typeof snapshot.model === "string" ? snapshot.model : ""),
    snapshot.reasoning_effort ? `思考:${snapshot.reasoning_effort}` : "",
  ].filter(Boolean);
  if (modelParts.length) {
    modelChip.textContent = modelParts.join(" · ");
    modelChip.hidden = false;
  } else {
    modelChip.hidden = true;
  }

  $("scenario").hidden = snapshot.scenarios.length < 2;
  if ($("scenario").options.length !== snapshot.scenarios.length) {
    $("scenario").replaceChildren(...snapshot.scenarios.map((item) => new Option(item.name, item.id)));
  }
  $("scenario").value = snapshot.scenario;

  // Render phase goals into each round's .round-goal in chronological order
  const phases = snapshot.phases?.length ? snapshot.phases : (snapshot.goal ? [{phase: "task_1", goal: snapshot.goal}] : []);
  const phasesKey = JSON.stringify(phases.map((p) => [p.phase, p.goal]));
  if (phasesKey !== state.lastPhasesKey && phases.length) {
    state.lastPhasesKey = phasesKey;
    for (const p of phases) {
      const round = ensureRound(p.phase || "task_1");
      const bubble = node("div", undefined, "user-bubble");
      const head = node("div", undefined, "user-bubble-head");
      head.append(node("span", "你"));
      bubble.append(head, node("div", p.goal));
      round.goal.replaceChildren(bubble);
    }
  }

  // Render final Markdown answer cards into each round's .round-answer
  const resultsKey = JSON.stringify(snapshot.results);
  if (state.lastResultsKey !== resultsKey) {
    state.lastResultsKey = resultsKey;
    for (const r of state.rounds.values()) r.answer.replaceChildren();
    (snapshot.results || []).forEach((result, idx) => {
      const phase = result.phase || `task_${idx + 1}`;
      const round = ensureRound(phase);
      const card = node("article", undefined, "result-card");
      const head = node("div", undefined, "result-card-head");
      const title = node("div", undefined, "result-card-title");
      const phaseNum = String(phaseNumber(phase));
      title.append(
        node("span", "", "status-dot " + statusTone(result.review || result.status)),
        node("span", (snapshot.results || []).length > 1 ? `第 ${phaseNum} 轮交付答复` : "团队交付答复"),
      );
      const right = node("div", undefined, "title-meta");
      if (result.review) {
        right.append(node("span", statusText(result.review), "status-pill " + statusTone(result.review)));
      }
      if (result.finished_at) {
        right.append(node("span", formatTime(result.finished_at), "meta-chip"));
      }
      head.append(title, right);
      card.append(head, markdownNode(result.summary || "任务已完成，可在右侧「交付物」面板在线预览或下载文件。"));
      if (result.files && result.files.length) {
        const filesRow = node("div", undefined, "result-card-files");
        for (const f of result.files.slice(0, 10)) {
          filesRow.append(node("span", f, "file-pill"));
        }
        card.append(filesRow);
      }
      round.answer.append(card);
    });
  }

  // Only update serverError from snapshot; preserve localError across SSE pushes
  setServerError(snapshot.error || "");

  renderPending(snapshot.pending);
  renderDetail();
  liveStatus();
  updateComposerModeUI();
  scheduleScrollProgress();
  if (statusChanged) listRuns().catch(() => {});
}

function liveStatus() {
  updateActiveTrailTiming();
  const snapshot = state.snapshot;
  const status = snapshot?.status;
  const output = $("current-activity");
  const active = ["running", "waiting", "starting", "stopping", "last_saved"].includes(status);
  if (!active) state.stopRequested = false;
  const stopping = status === "stopping" || state.stopRequested;
  const stopBtn = $("stop");
  stopBtn.hidden = !snapshot?.stoppable && !stopping;
  stopBtn.disabled = stopping;
  stopBtn.textContent = stopping ? "正在停止…" : "停止运行";
  $("run-controls").hidden = !active;
  if (!active) return;

  const waiting = snapshot.pending.length > 0;
  const runningIds = new Set((snapshot.tasks || []).filter((t) => t.status === "RUNNING").map((t) => t.id));
  const ops = [...activeOperations.values()].map((item) => item.event).filter((ev) => runningIds.has(ev.task));
  const tool = ops.findLast((ev) => ev.event === "tool_started");
  const last = tool || ops.at(-1);

  if (stopping) output.textContent = "正在安全停止并保存当前记录…";
  else if (waiting) output.textContent = "等待你的确认或审阅决定";
  else if (status === "last_saved") output.textContent = "已打开保存的运行记录";
  else if (last) {
    const action = tool
      ? `${toolLabel(tool.tool)}${tool.args_preview ? " · " + tool.args_preview : ""}`
      : "模型正在流式思考与生成";
    output.textContent = `${eventRoleName(last, snapshot.tasks)} · ${action} · ${elapsed(last.at)} 秒`;
  } else {
    output.textContent = state.staged.size ? "已收到你的答复，正在唤醒代理继续执行…" : "正在调度团队执行…";
  }
}

/* ======================== Pending Human Requests (Question / Approval / Review) ======================== */

function renderPending(pending) {
  const list = pending || [];
  const key = JSON.stringify(list.map((item) => item.archive_sha256));
  if (key === state.pendingKey) return;
  state.pendingKey = key;
  $("pending").replaceChildren(...list.map(questionCard));
  scheduleScrollProgress();
  if (list.length) {
    const reqId = list[0]?.request?.id;
    if (reqId && !state.focusedRequests.has(reqId)) {
      state.focusedRequests.add(reqId);
      requestAnimationFrame(() => {
        const firstCard = $("pending").querySelector(".question-card");
        const focusTarget = firstCard?.querySelector('input[type="radio"], textarea, button:not(:disabled)');
        focusTarget?.focus();
      });
    }
  }
}

function questionCard(item) {
  const request = item.request;
  const form = node("form", undefined, "question-card");
  const head = node("div", undefined, "question-head");
  const titleMap = {question: "需要你的澄清", approval: "需要操作授权", review: "请审阅阶段交付"};
  head.append(node("span", `${titleMap[request.kind] || "需要处理"} · ${roleLabel(request.role, request.task_id)}`, "question-title"));
  if (request.kind === "approval" && (request.action || request.action_class)) {
    const tag = [request.action, request.action_class].filter(Boolean).join(" / ");
    head.append(node("span", tag, "question-action-tag"));
  }
  form.append(head);
  form.append(node("p", request.summary, "question-summary"));
  if (request.context) form.append(node("p", request.context, "question-context"));
  if (request.kind === "approval" && request.payload) {
    form.append(node("pre", JSON.stringify(request.payload, null, 2), "question-payload"));
  }

  const hasOptions = request.kind === "question" && (request.options || []).length > 0;
  const draftKey = state.id + ":" + request.id;
  const noteKey = draftKey + ":note";
  const errEl = node("p", "", "question-error");
  const errId = "q-err-" + String(request.id || Math.random().toString(36).slice(2)).replace(/[^a-zA-Z0-9_-]/g, "_");
  errEl.id = errId;
  errEl.setAttribute("role", "alert");
  errEl.hidden = true;
  function showCardError(msg = "") {
    errEl.textContent = msg;
    errEl.hidden = !msg;
  }

  if (hasOptions) {
    const optList = node("div", undefined, "option-list");
    for (const option of request.options) {
      const label = node("label", undefined, "option-row");
      const radio = node("input");
      Object.assign(radio, {type: "radio", name: "choice", value: option});
      radio.checked = state.drafts.get(draftKey) === option;
      radio.addEventListener("change", () => {
        state.drafts.set(draftKey, option);
        showCardError("");
      });
      label.append(radio, node("span", option));
      optList.append(label);
    }
    form.append(optList);
  }

  const input = node("textarea");
  input.rows = request.kind === "question" ? (hasOptions ? 3 : 4) : 2;
  input.required = request.kind === "question" && !hasOptions;
  input.placeholder = hasOptions
    ? "补充约束或直接输入自定义答复（可选，将与所选项一并发送）"
    : (request.kind === "question" ? "输入你的答复，支持多段文字" : "备注说明（选择「打回修改」时请写明具体修改要求）");
  input.setAttribute("aria-label", input.placeholder);
  input.setAttribute("aria-describedby", errId);
  const textKey = hasOptions ? noteKey : draftKey;
  input.value = state.drafts.get(textKey) || "";
  input.addEventListener("input", () => {
    state.drafts.set(textKey, input.value);
    showCardError("");
  });
  form.append(input, errEl);

  const actions = node("div", undefined, "question-actions");
  const canRevise = request.kind === "review" && (request.options || []).includes("revise");
  const btns = request.kind === "question"
    ? [["发送答复", "", "btn-primary"]]
    : (canRevise
      ? [["批准通过", "approve", "btn-primary"], ["打回修改", "revise", "btn-secondary"], ["拒绝", "reject", "btn-danger"]]
      : [["批准", "approve", "btn-primary"], ["拒绝", "reject", "btn-danger"]]);
  for (const [label, val, cls] of btns) {
    const b = node("button", label, cls);
    Object.assign(b, {type: "submit", value: val});
    actions.append(b);
  }
  form.append(actions);

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const decision = e.submitter?.value || null;
    const chosen = hasOptions ? (new FormData(form).get("choice") || "") : "";
    const note = input.value.trim();
    const text = hasOptions ? (chosen && note ? `${chosen}\n${note}` : (chosen || note)) : input.value;
    if (request.kind === "question" && !String(text || "").trim()) {
      showCardError("请选择一个选项，或在输入框填写自定义答复。");
      input.focus();
      return;
    }
    if (decision === "revise" && !note) {
      showCardError("打回修改前，请先在备注框写明需要补充或修改的具体要求。");
      input.focus();
      return;
    }
    showCardError("");
    const revision = browserRequest;
    const allBtns = [...form.querySelectorAll("button")];
    allBtns.forEach((b) => { b.disabled = true; });
    try {
      await api(apiPath("/answer"), {
        archive_sha256: item.archive_sha256,
        response: {request_id: request.id, text: text || null, decision},
      });
      if (revision !== browserRequest) return;
      state.drafts.delete(draftKey);
      state.drafts.delete(noteKey);
      if (!state.consumed.has(request.id)) {
        state.staged.add(request.id);
        form.replaceChildren(node("p", "答复已提交，正在通知代理继续执行…", "question-context"));
      }
    } catch (failure) {
      if (revision === browserRequest) showCardError(failure.message);
      allBtns.forEach((b) => { b.disabled = false; });
    }
  });
  return form;
}

/* ======================== Right Inspector: Live Subagents, Workspace, Deliverables ======================== */

function subagentLiveLine(task) {
  if (task.status === "RUNNING") {
    if (task.active_tool) {
      return `正在执行 ${toolLabel(task.active_tool)}${task.last_args ? " · " + task.last_args : ""}`;
    }
    return "模型正在思考与生成…";
  }
  if (task.status === "WAITING_HUMAN") return "等待你的确认或授权";
  if (task.status === "PENDING") return task.deps?.length ? `等待前置完成：${task.deps.join(", ")}` : "等待调度";
  if (task.status === "DONE") {
    if (task.files_count) return `已完成 · 发布 ${task.files_count} 份文件`;
    return "已完成";
  }
  if (task.blocker?.reason) return `阻塞：${task.blocker.reason}`;
  if (task.error) return `出错：${String(task.error).slice(0, 80)}`;
  return statusText(task.status);
}

function getUiOpen(key, defaultOpen) {
  if (state.uiOpen.has(key)) return state.uiOpen.get(key);
  const val = Boolean(defaultOpen);
  state.uiOpen.set(key, val);
  return val;
}

function buildSubagentCard(task) {
  const openKey = "agent:" + task.id;
  const isOpen = getUiOpen(openKey, task.status === "RUNNING");
  const card = node(
    "div",
    undefined,
    "subagent-card"
      + (task.parent ? " child" : "")
      + (isOpen ? " is-open" : ""),
  );
  card.dataset.task = task.id;
  card.dataset.roleIdx = String(roleColorIndex(task.role, task.id, state.snapshot?.tasks));

  const summary = node("button", undefined, "subagent-summary");
  summary.type = "button";
  summary.setAttribute("aria-expanded", isOpen ? "true" : "false");
  const top = node("div", undefined, "subagent-top");
  const idWrap = node("div", undefined, "subagent-id");
  const chev = chevronSvg();
  chev.classList.add("subagent-chevron");
  const dot = node("span", "", "status-dot");
  const roleEl = node("span", roleLabel(task.role, task.id), "subagent-role");
  const taskIdEl = node("span", task.id, "subagent-task-id");
  idWrap.append(chev, dot, roleEl, taskIdEl);
  const stateEl = node("span", "", "subagent-state");
  top.append(idWrap, stateEl);

  const stats = node("div", undefined, "subagent-stats");
  const liveLine = node("div", "", "subagent-live-line");
  summary.append(top, stats, liveLine);
  summary.addEventListener("click", () => {
    const nextOpen = card.classList.toggle("is-open");
    summary.setAttribute("aria-expanded", nextOpen ? "true" : "false");
    state.uiOpen.set(openKey, nextOpen);
  });

  const drawer = node("div", undefined, "subagent-drawer");
  const drawerInner = node("div", undefined, "subagent-drawer-inner");
  const body = node("div", undefined, "subagent-body");
  const actionBar = node("div", undefined, "subagent-actions");
  const focusBtn = button("聚焦此代理", () => setFocusTask(task.id), "subagent-action");
  const wsBtn = button("查看工作区", () => {
    state.workspace = task.id;
    state.path = "";
    switchTab("workspace");
  }, "subagent-action");
  actionBar.append(focusBtn, wsBtn);
  body.append(actionBar);

  const miniWrap = node("div", undefined, "subagent-trace-mini");
  miniWrap.hidden = true;
  body.append(miniWrap);

  const extraWrap = node("div", undefined, "subagent-extra");
  extraWrap.hidden = true;
  body.append(extraWrap);

  const promptKey = "prompt:" + task.id;
  const promptDetails = node("details", undefined, "subagent-prompt-box");
  promptDetails.open = getUiOpen(promptKey, false);
  promptDetails.addEventListener("toggle", () => {
    state.uiOpen.set(promptKey, promptDetails.open);
  });
  const promptText = node("div", task.goal || "", "subagent-prompt-text");
  promptDetails.append(node("summary", "查看原始任务指令"), promptText);
  body.append(promptDetails);

  drawerInner.append(body);
  drawer.append(drawerInner);
  card.append(summary, drawer);
  card._refs = {dot, roleEl, stateEl, stats, liveLine, focusBtn, wsBtn, miniWrap, extraWrap, promptText};
  patchSubagentCard(card, task);
  return card;
}

function patchSubagentCard(card, task) {
  const refs = card._refs;
  if (!refs) return;
  const tone = statusTone(task.status);
  const focused = state.focusTask === task.id;
  card.dataset.roleIdx = String(roleColorIndex(task.role, task.id, state.snapshot?.tasks));
  card.classList.toggle("running", task.status === "RUNNING");
  card.classList.toggle("focused", focused);

  refs.dot.className = "status-dot " + tone;
  refs.roleEl.textContent = roleLabel(task.role, task.id);
  refs.stateEl.textContent = statusText(task.status);
  refs.stateEl.className = "subagent-state " + tone;

  const statItems = [];
  if (task.llm_calls) statItems.push(`思考 ${task.llm_calls} 步`);
  if (task.tool_calls) statItems.push(`工具 ${task.tool_calls} 次`);
  if (task.elapsed_s !== null && task.elapsed_s !== undefined) statItems.push(formatDuration(task.elapsed_s));
  if (task.files_count) statItems.push(`${task.files_count} 文件`);
  if (!statItems.length) statItems.push(formatTime(task.updated_at) || "就绪");
  const statsSig = statItems.join("|");
  if (refs.stats.dataset.sig !== statsSig) {
    refs.stats.dataset.sig = statsSig;
    refs.stats.replaceChildren(...statItems.map((s) => node("span", s)));
  }

  const liveText = subagentLiveLine(task);
  if (refs.liveLine.textContent !== liveText) {
    refs.liveLine.textContent = liveText;
    refs.liveLine.title = liveText;
  }

  refs.focusBtn.textContent = focused ? "取消聚焦" : "聚焦此代理";
  refs.focusBtn.classList.toggle("active", focused);
  refs.wsBtn.hidden = !task.workspace;

  const miniEvents = state.eventsByTask.get(task.id) || [];
  const recentMini = miniEvents.slice(-6);
  const miniSig = JSON.stringify(recentMini);
  if (refs.miniWrap.dataset.sig !== miniSig) {
    const wasAtBottom = (refs.miniWrap.scrollHeight - refs.miniWrap.scrollTop - refs.miniWrap.clientHeight) < 8;
    const prevScrollTop = refs.miniWrap.scrollTop;
    refs.miniWrap.dataset.sig = miniSig;
    refs.miniWrap.hidden = !recentMini.length;
    refs.miniWrap.replaceChildren(...recentMini.map((item) => {
      const row = node("div", undefined, "mini-event");
      if (typeof item === "string") {
        row.textContent = item;
      } else {
        if (item.time) row.append(node("span", item.time, "mini-time"));
        row.append(node("span", item.text));
      }
      return row;
    }));
    refs.miniWrap.scrollTop = wasAtBottom ? refs.miniWrap.scrollHeight : prevScrollTop;
  }

  const extraItems = [];
  if (task.result_summary) extraItems.push(["mini-event", `交付摘要：${task.result_summary}`]);
  if (task.blocker) extraItems.push(["mini-event", `阻塞原因：${task.blocker.reason || ""}`]);
  if (task.error) extraItems.push(["mini-event", `错误信息：${String(task.error).slice(0, 240)}`]);
  if (task.deps?.length) extraItems.push(["subagent-stats", `依赖节点：${task.deps.join(", ")}`]);
  const extraSig = JSON.stringify(extraItems);
  if (refs.extraWrap.dataset.sig !== extraSig) {
    refs.extraWrap.dataset.sig = extraSig;
    refs.extraWrap.hidden = !extraItems.length;
    refs.extraWrap.replaceChildren(...extraItems.map(([cls, text]) => node("div", text, cls)));
  }

  if (refs.promptText.textContent !== (task.goal || "")) {
    refs.promptText.textContent = task.goal || "";
  }
}

function renderDetail(force = false) {
  const detail = $("detail-body");
  const snapshot = state.snapshot;
  if (!snapshot) {
    state.lastAgentsStructKey = "";
    const empty = node("div", undefined, "empty-state");
    empty.append(
      node("strong", "尚未选中运行"),
      node("span", "发送新任务或从左侧打开历史运行后，这里会实时展示各子代理的进度、工作区文件与可预览交付物。"),
    );
    detail.replaceChildren(empty);
    return;
  }

  const tasks = snapshot.tasks || [];
  const runningCount = tasks.filter((t) => t.status === "RUNNING").length;
  const doneCount = tasks.filter((t) => t.status === "DONE").length;
  $("inspector-summary").textContent = tasks.length
    ? (runningCount ? `${runningCount} 运行中 · ${doneCount}/${tasks.length}` : `${doneCount}/${tasks.length} 已完成`)
    : "";

  // Workspace tab: ONLY rebuild dropdown/list when owner list changes
  if (state.tab === "workspace") {
    state.lastAgentsStructKey = "";
    const owners = tasks.filter((t) => t.workspace);
    const ownerKey = JSON.stringify(owners.map((t) => [t.id, t.role]));
    if (!force && state.lastWorkspaceOwners === ownerKey && $("file-list")) return;
    state.lastWorkspaceOwners = ownerKey;
    state.lastDetailKey = "workspace:" + ownerKey;
    if (!owners.length) {
      const empty = node("div", undefined, "empty-state");
      empty.append(node("strong", "等待工作区就绪"), node("span", "代理开始执行后可在此浏览私有工作区文件。"));
      detail.replaceChildren(empty);
      return;
    }
    if (!owners.some((t) => t.id === state.workspace)) state.workspace = owners[0].id;
    const toolbar = node("div", undefined, "ws-toolbar");
    const select = node("select", undefined, "field");
    select.setAttribute("aria-label", "工作区所属代理");
    select.replaceChildren(...owners.map((t) => new Option(`${roleLabel(t.role, t.id)} (${t.id})`, t.id)));
    select.value = state.workspace;
    select.addEventListener("change", () => {
      state.workspace = select.value;
      loadWorkspace("");
    });
    const refreshBtn = button("刷新目录", () => loadWorkspace(state.path), "btn-secondary btn-sm");
    toolbar.append(select, refreshBtn);
    const listWrap = node("div");
    listWrap.id = "file-list";
    detail.replaceChildren(toolbar, listWrap);
    loadWorkspace(state.path);
    return;
  }

  if (state.tab === "agents") {
    if (!tasks.length) {
      state.lastAgentsStructKey = "";
      state.lastDetailKey = "agents:empty";
      const empty = node("div", undefined, "empty-state");
      empty.append(node("strong", "等待任务拆解"), node("span", "主代理分析完目标后，各专职子代理将出现在这里。"));
      detail.replaceChildren(empty);
      return;
    }
    const structKey = JSON.stringify(tasks.map((t) => [t.id, t.parent || "", t.phase || "task_1"]));
    if (force || state.lastAgentsStructKey !== structKey || !detail.querySelector(".subagent-card")) {
      state.lastAgentsStructKey = structKey;
      const phases = [...new Set(tasks.map((t) => t.phase || "task_1"))];
      const multiPhase = phases.length > 1;
      const frag = document.createDocumentFragment();
      for (const phase of phases) {
        if (multiPhase) {
          const num = phase.replace("task_", "");
          frag.append(node("div", `第 ${num} 轮`, "phase-group-label"));
        }
        for (const task of tasks.filter((t) => (t.phase || "task_1") === phase)) {
          frag.append(buildSubagentCard(task));
        }
      }
      detail.replaceChildren(frag);
    } else {
      for (const task of tasks) {
        const card = detail.querySelector(`.subagent-card[data-task="${CSS.escape(task.id)}"]`);
        if (card) patchSubagentCard(card, task);
      }
    }
    state.lastDetailKey = "agents:" + structKey;
    return;
  }

  // Deliverables tab: key depends ONLY on publications (not tasks)
  state.lastAgentsStructKey = "";
  const pubs = snapshot.publications || [];
  const delivKey = JSON.stringify(["deliveries", pubs]);
  if (!force && state.lastDetailKey === delivKey) return;
  state.lastDetailKey = delivKey;

  if (!pubs.length) {
    const empty = node("div", undefined, "empty-state");
    empty.append(node("strong", "等待文件发布"), node("span", "各代理通过验收并发布文件后，可在此在线宽屏预览或下载。"));
    detail.replaceChildren(empty);
    return;
  }
  detail.replaceChildren(...pubs.map((pub) => {
    const pubKey = `pub:${pub.task}:${pub.version.slice(0, 8)}`;
    const block = node("details", undefined, "delivery-group");
    block.open = getUiOpen(pubKey, /^t\d+$/.test(pub.task));
    block.addEventListener("toggle", () => {
      state.uiOpen.set(pubKey, block.open);
    });
    const pubTask = tasks.find((t) => t.id === pub.task);
    const groupTitle = `${roleLabel(pubTask?.role, pub.task)} · ${pub.files.length} 个文件`;
    const summary = node("summary");
    const left = node("span");
    left.append(chevronSvg(), node("span", ` ${groupTitle}`));
    summary.append(left, node("span", pub.version.slice(0, 8), "subagent-task-id"));
    const items = node("div", undefined, "delivery-items");
    for (const file of pub.files) {
      const row = node("div", undefined, "delivery-row");
      const nameEl = node("span", file.path, "delivery-path");
      nameEl.title = file.path;
      const btns = node("div", undefined, "delivery-btns");
      const dlUrl = apiPath("/artifact", {task: pub.task, version: pub.version, path: file.path});
      const openPreview = () => openArtifactPreview(pub.task, pub.version, file.path, dlUrl);
      row.addEventListener("click", openPreview);
      const prevBtn = node("button", undefined, "delivery-icon-btn");
      prevBtn.type = "button";
      prevBtn.setAttribute("aria-label", `预览 ${file.path}`);
      prevBtn.title = `预览 ${file.path}`;
      prevBtn.append(eyeSvg());
      prevBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        openPreview();
      });
      const dl = node("a", undefined, "delivery-icon-btn");
      dl.href = dlUrl;
      dl.download = "";
      dl.setAttribute("aria-label", `下载 ${file.path}`);
      dl.title = `下载 ${file.path}`;
      dl.append(downloadSvg());
      dl.addEventListener("click", (e) => e.stopPropagation());
      btns.append(prevBtn, dl);
      row.append(nameEl, btns);
      items.append(row);
    }
    block.append(summary, items);
    return block;
  }));
}

async function loadWorkspace(path) {
  state.path = path;
  const revision = browserRequest;
  const owner = state.workspace;
  const target = $("file-list");
  if (!target) return;
  try {
    const result = await api(apiPath("/workspace", {task: owner, path}));
    if (revision !== browserRequest || target !== $("file-list") || owner !== state.workspace || state.path !== path) return;
    if (result.items) {
      const wrap = document.createDocumentFragment();
      const crumb = node("div", undefined, "ws-breadcrumb");
      crumb.append(node("span", path || "/"));
      if (path) {
        crumb.append(button("上级目录", () => loadWorkspace(path.split("/").slice(0, -1).join("/")), "btn-secondary btn-sm"));
      }
      wrap.append(crumb);
      const list = node("div", undefined, "file-list");
      for (const item of result.items) {
        const nextPath = path ? path + "/" + item.name : item.name;
        const row = button("", () => {
          if (item.directory) loadWorkspace(nextPath);
          else openWorkspacePreview(owner, nextPath);
        }, "file-row");
        const nameSpan = node("span", undefined, "file-name");
        nameSpan.append(item.directory ? folderSvg() : fileSvg(), node("span", item.name));
        row.append(
          nameSpan,
          node("span", item.directory ? "目录" : formatBytes(item.size), "file-size"),
        );
        list.append(row);
      }
      if (!result.items.length) {
        list.append(node("div", "空目录", "empty-state"));
      }
      wrap.append(list);
      target.replaceChildren(wrap);
    } else {
      openPreviewModal({
        title: path,
        kind: result.kind || "text",
        text: result.text || "",
        size: result.size,
        downloadUrl: null,
      });
    }
  } catch (failure) {
    if (revision === browserRequest && target === $("file-list") && path === state.path) {
      const errBox = node("div", undefined, "empty-state");
      errBox.append(node("strong", "无法读取目录"), node("span", failure.message));
      target.replaceChildren(errBox, button("返回根目录", () => loadWorkspace(""), "btn-secondary btn-sm"));
    }
  }
}

/* ======================== Centered Wide Preview Modal ======================== */

async function openWorkspacePreview(taskId, filePath) {
  try {
    const result = await api(apiPath("/workspace", {task: taskId, path: filePath}));
    const kind = result.kind || "text";
    openPreviewModal({
      title: filePath,
      kind,
      text: result.text || "",
      size: result.size,
      downloadUrl: null,
      htmlUrl: kind === "html" ? apiPath("/workspace-html", {task: taskId, path: filePath}) : null,
    });
  } catch (failure) {
    setError(failure.message);
  }
}

async function openArtifactPreview(taskId, version, filePath, downloadUrl) {
  try {
    const result = await api(apiPath("/artifact-preview", {task: taskId, version, path: filePath}));
    const kind = result.kind || "text";
    openPreviewModal({
      title: filePath,
      kind,
      text: result.text || "",
      size: result.size,
      downloadUrl,
      htmlUrl: kind === "html" ? apiPath("/artifact-html", {task: taskId, version, path: filePath}) : null,
    });
  } catch (failure) {
    setError(failure.message);
  }
}

function renderModalBody() {
  const st = state.previewState;
  if (!st) return;
  const body = $("preview-body");
  if (!st.raw && st.kind === "markdown") {
    body.replaceChildren(markdownNode(st.text));
  } else if (!st.raw && st.kind === "html") {
    const frame = document.createElement("iframe");
    frame.className = "modal-iframe";
    frame.setAttribute("sandbox", "allow-scripts");
    if (st.htmlUrl) frame.src = st.htmlUrl;
    else frame.srcdoc = st.text;
    body.replaceChildren(frame);
  } else {
    body.replaceChildren(node("pre", st.text, "modal-code"));
  }
  const toggleBtn = $("preview-toggle-raw");
  if (st.kind === "markdown" || st.kind === "html") {
    toggleBtn.hidden = false;
    toggleBtn.textContent = st.raw ? (st.kind === "html" ? "交互预览" : "排版视图") : "查看源码";
  } else {
    toggleBtn.hidden = true;
  }
}

function openPreviewModal({title, kind, text, size, downloadUrl, htmlUrl = null}) {
  state.previewState = {title, kind, text, size, downloadUrl, htmlUrl, raw: false};
  $("preview-title").textContent = title;
  $("preview-meta").textContent = [kind.toUpperCase(), formatBytes(size)].filter(Boolean).join(" · ");
  const dl = $("preview-download");
  if (downloadUrl) {
    dl.href = downloadUrl;
    dl.hidden = false;
  } else {
    dl.hidden = true;
  }
  renderModalBody();
  $("preview-modal").hidden = false;
}

function closePreviewModal() {
  $("preview-modal").hidden = true;
  state.previewState = null;
}

/* ======================== Tabs, Theme, Layout Collapse & Events ======================== */

function switchTab(tabName) {
  state.tab = tabName;
  const tabIndexMap = {agents: 0, workspace: 1, deliveries: 2};
  const tabsEl = $("detail-tabs");
  if (tabsEl) tabsEl.style.setProperty("--tab-index", String(tabIndexMap[tabName] ?? 0));
  document.querySelectorAll(".tab-btn").forEach((item) => {
    const active = item.dataset.tab === tabName;
    item.classList.toggle("active", active);
    item.setAttribute("aria-selected", active ? "true" : "false");
  });
  renderDetail(true);
}

function applyTheme(theme) {
  const normalized = theme === "light" ? "metal" : theme;
  const resolved = ["minimal", "metal", "dark"].includes(normalized) ? normalized : "metal";
  document.documentElement.setAttribute("data-theme", resolved);
  localStorage.setItem("moumou-theme", resolved);
  if (resolved !== "dark") {
    localStorage.setItem("moumou-light-theme", resolved);
  }
  $("theme-card-minimal")?.classList.toggle("active", resolved === "minimal");
  $("theme-card-metal")?.classList.toggle("active", resolved === "metal");
  $("theme-card-dark")?.classList.toggle("active", resolved === "dark");
  scheduleScrollProgress();
}

function applyLayoutCollapse() {
  const left = localStorage.getItem("moumou-left-collapsed") === "1";
  const right = localStorage.getItem("moumou-right-collapsed") === "1";
  $("layout").classList.toggle("left-collapsed", left);
  $("layout").classList.toggle("right-collapsed", right);
  $("expand-left").hidden = !left;
  scheduleScrollProgress();
  setTimeout(scheduleScrollProgress, 280);
}

applyTheme(localStorage.getItem("moumou-theme") || "metal");
applyLayoutCollapse();

$("theme-toggle").addEventListener("click", () => {
  const cur = document.documentElement.getAttribute("data-theme");
  if (cur === "dark") {
    const preferredLight = localStorage.getItem("moumou-light-theme");
    applyTheme(preferredLight === "minimal" ? "minimal" : "metal");
  } else {
    applyTheme("dark");
  }
});
$("theme-card-minimal")?.addEventListener("click", () => applyTheme("minimal"));
$("theme-card-metal")?.addEventListener("click", () => applyTheme("metal"));
$("theme-card-dark")?.addEventListener("click", () => applyTheme("dark"));

$("collapse-left").addEventListener("click", () => {
  localStorage.setItem("moumou-left-collapsed", "1");
  applyLayoutCollapse();
});
$("expand-left").addEventListener("click", () => {
  localStorage.setItem("moumou-left-collapsed", "0");
  applyLayoutCollapse();
});
$("toggle-right").addEventListener("click", () => {
  const next = localStorage.getItem("moumou-right-collapsed") === "1" ? "0" : "1";
  localStorage.setItem("moumou-right-collapsed", next);
  applyLayoutCollapse();
});

$("error-dismiss").addEventListener("click", dismissError);
$("clear-focus").addEventListener("click", () => setFocusTask(null));
$("thread").addEventListener("scroll", scheduleScrollProgress, {passive: true});
window.addEventListener("resize", scheduleScrollProgress, {passive: true});
$("rounds").addEventListener("toggle", scheduleScrollProgress, true);
$("rounds").addEventListener("transitionend", scheduleScrollProgress);
$("layout").addEventListener("transitionend", scheduleScrollProgress);
if (typeof ResizeObserver !== "undefined") {
  const scrollObserver = new ResizeObserver(scheduleScrollProgress);
  scrollObserver.observe($("thread"));
  scrollObserver.observe($("rounds"));
}

$("undo-action").addEventListener("click", undoArchive);
$("restore-archived-runs")?.addEventListener("click", () => {
  state.archivedRuns.clear();
  writeIdSet("moumou-archived-runs", state.archivedRuns);
  renderRunsList();
  updateArchivedNote();
  setSettingsFeedback("已恢复全部已归档历史会话。", "ok");
});

$("preview-close").addEventListener("click", closePreviewModal);
$("preview-modal").addEventListener("click", (e) => {
  if (e.target === $("preview-modal")) closePreviewModal();
});
$("preview-toggle-raw").addEventListener("click", () => {
  if (!state.previewState) return;
  state.previewState.raw = !state.previewState.raw;
  renderModalBody();
});
$("preview-copy").addEventListener("click", async () => {
  if (!state.previewState) return;
  try {
    await navigator.clipboard.writeText(state.previewState.text);
    const btn = $("preview-copy");
    btn.textContent = "已复制 ✓";
    setTimeout(() => { btn.textContent = "复制内容"; }, 1400);
  } catch {
    setError("浏览器未授权剪贴板写入。");
  }
});

/* ======================== Settings & API Key Management ======================== */

function setSettingsFeedback(message = "", kind = "ok") {
  const el = $("settings-feedback");
  if (!el) return;
  el.textContent = message;
  el.className = "settings-feedback " + kind;
  el.hidden = !message;
}

function switchSettingsTab(tabName) {
  document.querySelectorAll(".settings-nav-btn").forEach((btn) => {
    const active = btn.dataset.stab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  ["api", "appearance", "guide"].forEach((name) => {
    const panel = $(`settings-panel-${name}`);
    if (panel) panel.hidden = name !== tabName;
  });
}

function selectedSettingsProfile() {
  return $("setting-profile-hkgai")?.checked ? "hkgai" : "deepseek";
}

function syncProfileFields(profileName) {
  const s = state.settings;
  if (!s) return;
  const p = s.profiles[profileName] || s.profiles[s.profile];
  if (!p) return;

  const statusPill = $("setting-key-status");
  const curBox = $("setting-current-key-box");
  const curMask = $("setting-current-key-masked");
  const curSrc = $("setting-current-key-source");
  const apiInput = $("setting-api-key");

  if (p.configured) {
    const src = p.source === "env_file" ? "来自本地 .env" : "来自系统环境变量";
    statusPill.textContent = `已配置（${src}）`;
    statusPill.className = "key-status-pill ready";
    if (curBox && curMask && curSrc) {
      curBox.hidden = false;
      curMask.textContent = p.masked_key;
      curSrc.textContent = `${p.key_env} · ${src}`;
    }
    if (apiInput) apiInput.placeholder = `已自动导入 ${p.masked_key}，如需更换请粘贴新密钥`;
  } else {
    statusPill.textContent = `未配置（${p.primary_key_env}）`;
    statusPill.className = "key-status-pill";
    if (curBox) curBox.hidden = true;
    if (apiInput) apiInput.placeholder = "粘贴新的 API Key（仅在本机脱敏保存，不回传明文）";
  }
  $("setting-delete-llm").hidden = !p.in_env_file;

  const baseEl = $("setting-base-url");
  baseEl.placeholder = p.default_base_url;
  baseEl.value = p.base_url !== p.default_base_url ? p.base_url : "";

  const modelEl = $("setting-model");
  modelEl.placeholder = p.default_model;
  modelEl.value = p.model !== p.default_model ? p.model : "";

  $("setting-default-effort").value = p.reasoning_effort || "auto";
}

function syncSettingsUI() {
  const s = state.settings;
  if (!s) return;

  $("setup-banner").hidden = Boolean(s.ready);
  $("settings-status-dot").classList.toggle("needs-key", !s.ready);
  const activeSpec = s.profiles[s.profile];
  $("settings-status-label").textContent = s.ready
    ? (s.profile === "deepseek" ? "DeepSeek" : "HKGAI")
    : "需配密钥";

  for (const pname of ["deepseek", "hkgai"]) {
    const badge = $(`profile-badge-${pname}`);
    const info = s.profiles?.[pname];
    if (badge && info) {
      badge.textContent = info.configured ? `已导入 ${info.masked_key}` : "未配置";
      badge.className = "profile-key-badge" + (info.configured ? " ready" : "");
    }
  }

  $("setting-profile-hkgai").checked = s.profile === "hkgai";
  $("setting-profile-deepseek").checked = s.profile === "deepseek";
  syncProfileFields(s.profile);

  const searchPill = $("setting-search-status");
  const searchInput = $("setting-serpapi-key");
  if (s.search?.configured) {
    const src = s.search.source === "env_file" ? "本地 .env" : "系统环境变量";
    searchPill.textContent = `已配置 · ${s.search.masked_key}（${src}）`;
    searchPill.className = "key-status-pill ready";
    if (searchInput) searchInput.placeholder = `已自动导入 ${s.search.masked_key}，如需更换请粘贴新密钥`;
  } else {
    searchPill.textContent = "未配置（可选）";
    searchPill.className = "key-status-pill";
    if (searchInput) searchInput.placeholder = "可选：输入 SerpApi Key";
  }
  $("setting-delete-search").hidden = !s.search?.in_env_file;

  const sb = $("setting-sandbox-badge");
  if (sb) {
    sb.textContent = s.approval_mode === "manual"
      ? "手动审批模式"
      : (s.sandbox_available ? "工作区沙箱已启用" : "本机标准模式（未开启沙箱）");
  }
  updateArchivedNote();
  if (activeSpec) {
    $("settings-env-note").textContent = `仅本机写入 ${s.env_file_name} (0600)`;
  }
}

async function loadSettings() {
  try {
    state.settings = await api("/api/settings");
    syncSettingsUI();
  } catch {
    // Do not interrupt historical run viewing if settings probe fails silently.
  }
}

function openSettingsModal(tab = "api", bannerMsg = "", bannerKind = "ok") {
  switchSettingsTab(tab);
  setSettingsFeedback(bannerMsg, bannerKind);
  if (state.settings) syncSettingsUI();
  $("settings-modal").hidden = false;
  if (tab === "api") {
    requestAnimationFrame(() => $("setting-api-key")?.focus());
  }
}

function closeSettingsModal() {
  $("settings-modal").hidden = true;
  setSettingsFeedback();
}

$("open-settings").addEventListener("click", () => openSettingsModal("api"));
$("setup-banner-btn").addEventListener("click", () => openSettingsModal("api", "请粘贴并保存当前模型服务商的 API Key，保存后即可发送任务。", "warn"));
$("settings-close").addEventListener("click", closeSettingsModal);
$("settings-modal").addEventListener("click", (e) => {
  if (e.target === $("settings-modal")) closeSettingsModal();
});
document.querySelectorAll(".settings-nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchSettingsTab(btn.dataset.stab));
});
["setting-profile-hkgai", "setting-profile-deepseek"].forEach((id) => {
  $(id).addEventListener("change", () => syncProfileFields(selectedSettingsProfile()));
});

function wireSecretToggle(inputId, btnId) {
  const input = $(inputId);
  const btn = $(btnId);
  btn.addEventListener("click", () => {
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    btn.textContent = show ? "隐藏" : "显示";
  });
}
wireSecretToggle("setting-api-key", "setting-api-key-toggle");
wireSecretToggle("setting-serpapi-key", "setting-serpapi-toggle");

$("settings-save").addEventListener("click", async () => {
  const saveBtn = $("settings-save");
  const profile = selectedSettingsProfile();
  const payload = {
    profile,
    base_url: $("setting-base-url").value.trim(),
    model: $("setting-model").value.trim(),
    reasoning_effort: $("setting-default-effort").value,
  };
  const apiKey = $("setting-api-key").value.trim();
  const searchKey = $("setting-serpapi-key").value.trim();
  if (apiKey) payload.api_key = apiKey;
  if (searchKey) payload.serpapi_api_key = searchKey;

  saveBtn.disabled = true;
  try {
    state.settings = await api("/api/settings", payload, "PUT");
    // Immediately wipe raw secrets from DOM inputs after secure write
    $("setting-api-key").value = "";
    $("setting-serpapi-key").value = "";
    $("setting-api-key").type = "password";
    $("setting-api-key-toggle").textContent = "显示";
    $("setting-serpapi-key").type = "password";
    $("setting-serpapi-toggle").textContent = "显示";
    syncSettingsUI();
    setSettingsFeedback("配置已安全保存至本地并热生效，新任务将立即使用当前设置。", "ok");
  } catch (failure) {
    setSettingsFeedback(failure.message, "err");
  } finally {
    saveBtn.disabled = false;
  }
});

$("settings-test").addEventListener("click", async () => {
  const btn = $("settings-test");
  btn.disabled = true;
  setSettingsFeedback("正在验证服务端点与 API Key 连通性…", "warn");
  try {
    const res = await api("/api/settings/test", {
      profile: selectedSettingsProfile(),
      base_url: $("setting-base-url").value.trim() || null,
      api_key: $("setting-api-key").value.trim() || null,
    });
    setSettingsFeedback(res.message, res.ok ? "ok" : "err");
  } catch (failure) {
    setSettingsFeedback(failure.message, "err");
  } finally {
    btn.disabled = false;
  }
});

$("setting-delete-llm").addEventListener("click", async () => {
  const pName = selectedSettingsProfile();
  const keyEnv = state.settings?.profiles?.[pName]?.key_env;
  if (!keyEnv) return;
  try {
    const res = await api(`/api/settings/keys/${encodeURIComponent(keyEnv)}`, undefined, "DELETE");
    state.settings = res;
    syncSettingsUI();
    const note = res.still_in_env
      ? "已从本地 .env 移除密钥（注意：当前启动终端的环境变量中仍保留该 Key，若需彻底禁用请同时清理启动终端环境）。"
      : "已彻底从本地 .env 删除该 API Key。";
    setSettingsFeedback(note, res.still_in_env ? "warn" : "ok");
  } catch (failure) {
    setSettingsFeedback(failure.message, "err");
  }
});

$("setting-delete-search").addEventListener("click", async () => {
  try {
    const res = await api("/api/settings/keys/SERPAPI_API_KEY", undefined, "DELETE");
    state.settings = res;
    syncSettingsUI();
    setSettingsFeedback("已从本地 .env 移除联网搜索密钥 SERPAPI_API_KEY。", "ok");
  } catch (failure) {
    setSettingsFeedback(failure.message, "err");
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!$("settings-modal").hidden) closeSettingsModal();
    else if (!$("preview-modal").hidden) closePreviewModal();
  } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && state.lastArchivedRun) {
    const activeEl = document.activeElement;
    if (!activeEl || !["INPUT", "TEXTAREA"].includes(activeEl.tagName)) {
      e.preventDefault();
      undoArchive();
    }
  }
});

/* ======================== Interactive Magnetic Robot, Backlight & Magnetic CTAs ======================== */

function initDesktopMicroInteractions() {
  const canHover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const robot = $("brand-robot");
  const eyes = $("robot-eyes");

  if (robot) {
    let boopTimer = null;
    let blinkTimer = null;
    robot.addEventListener("click", () => {
      robot.classList.remove("is-boop", "blink-single", "blink-double", "blink-wink");
      void robot.offsetWidth;
      robot.classList.add("is-boop");
      clearTimeout(boopTimer);
      boopTimer = setTimeout(() => robot.classList.remove("is-boop"), 360);

      // 75% probability to play one of three expressive blinks when clicked
      if (Math.random() < 0.75) {
        const modes = ["blink-single", "blink-double", "blink-wink"];
        const pick = modes[Math.floor(Math.random() * modes.length)];
        robot.classList.add(pick);
        clearTimeout(blinkTimer);
        blinkTimer = setTimeout(() => robot.classList.remove(pick), 480);
      }
    });
  }

  if (!reducedMotion) {
    document.addEventListener("pointerdown", (e) => {
      const target = e.target.closest(".btn-primary, .starter-card, .effort-trigger");
      if (!target || target.disabled) return;
      const r = target.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const rip = document.createElement("span");
      rip.className = "ripple-ring";
      rip.style.left = `${(e.clientX - r.left).toFixed(1)}px`;
      rip.style.top = `${(e.clientY - r.top).toFixed(1)}px`;
      target.appendChild(rip);
      const cleanup = () => rip.remove();
      rip.addEventListener("animationend", cleanup, {once: true});
      setTimeout(cleanup, 520);
    }, {passive: true});
  }

  if (!canHover || reducedMotion) return;

  let tx = window.innerWidth * 0.5;
  let ty = window.innerHeight * 0.28;
  let cx = tx;
  let cy = ty;
  let ex = 0;
  let ey = 0;
  let pointerInside = true;
  let rafId = 0;

  function tickPointerMotion() {
    cx += (tx - cx) * 0.14;
    cy += (ty - cy) * 0.14;
    document.documentElement.style.setProperty("--mx", cx.toFixed(1) + "px");
    document.documentElement.style.setProperty("--my", cy.toFixed(1) + "px");

    let eyeMoving = false;
    if (robot && eyes) {
      let targetEx = 0;
      let targetEy = 0;
      if (pointerInside) {
        const rect = robot.getBoundingClientRect();
        if (rect.width > 0) {
          const rx = rect.left + rect.width / 2;
          const ry = rect.top + rect.height / 2;
          const dx = tx - rx;
          const dy = ty - ry;
          const dist = Math.hypot(dx, dy, 120);
          targetEx = Math.max(-2.0, Math.min(2.0, (dx / dist) * 2.4));
          targetEy = Math.max(-1.5, Math.min(1.5, (dy / dist) * 1.9));
        }
      }
      ex += (targetEx - ex) * 0.18;
      ey += (targetEy - ey) * 0.18;
      eyes.style.transform = `translate3d(${ex.toFixed(2)}px, ${ey.toFixed(2)}px, 0)`;
      eyeMoving = Math.abs(targetEx - ex) > 0.03 || Math.abs(targetEy - ey) > 0.03;
    }

    if (Math.abs(tx - cx) > 0.4 || Math.abs(ty - cy) > 0.4 || eyeMoving) {
      rafId = requestAnimationFrame(tickPointerMotion);
    } else {
      rafId = 0;
    }
  }

  function schedulePointerTick() {
    if (!rafId) rafId = requestAnimationFrame(tickPointerMotion);
  }

  window.addEventListener("pointermove", (e) => {
    pointerInside = true;
    tx = e.clientX;
    ty = e.clientY;
    schedulePointerTick();
  }, {passive: true});

  document.addEventListener("mouseleave", () => {
    pointerInside = false;
    schedulePointerTick();
  });

  if (robot) {
    robot.addEventListener("pointermove", (e) => {
      const r = robot.getBoundingClientRect();
      const dx = Math.max(-6, Math.min(6, ((e.clientX - r.left) / r.width - 0.5) * 12));
      const dy = Math.max(-6, Math.min(6, ((e.clientY - r.top) / r.height - 0.5) * 12));
      robot.style.transform = `translate3d(${dx.toFixed(1)}px, ${dy.toFixed(1)}px, 0)`;
    });
    robot.addEventListener("pointerleave", () => {
      robot.style.transform = "";
    });
  }

  document.querySelectorAll(".magnetic").forEach((btn) => {
    btn.addEventListener("pointermove", (e) => {
      if (btn.disabled) return;
      const r = btn.getBoundingClientRect();
      const label = btn.querySelector(".btn-label");
      const dx = Math.max(-8, Math.min(8, ((e.clientX - r.left) / r.width - 0.5) * 16));
      const dy = Math.max(-5, Math.min(5, ((e.clientY - r.top) / r.height - 0.5) * 10));
      btn.style.transform = `translate3d(${dx.toFixed(1)}px, ${dy.toFixed(1)}px, 0)`;
      if (label) label.style.transform = `translate3d(${(dx * 0.35).toFixed(1)}px, ${(dy * 0.35).toFixed(1)}px, 0)`;
    });
    btn.addEventListener("pointerleave", () => {
      btn.style.transform = "";
      const label = btn.querySelector(".btn-label");
      if (label) label.style.transform = "";
    });
  });
}

initDesktopMicroInteractions();

document.querySelectorAll(".starter-card").forEach((card) => {
  card.addEventListener("click", () => {
    $("goal-input").value = card.dataset.prompt || "";
    $("goal-input").focus();
  });
});

$("mode-followup").addEventListener("click", () => {
  state.composerMode = "followup";
  updateComposerModeUI();
});
$("mode-new").addEventListener("click", () => {
  state.composerMode = "new";
  updateComposerModeUI();
});

$("new-task").addEventListener("click", () => {
  resetRun(null);
  localStorage.removeItem("moumou-active-run");
  $("goal-input").focus();
  listRuns().catch((failure) => setError(failure.message));
});
$("scenario").addEventListener("change", () => selectRun(state.id, $("scenario").value));
$("stop").addEventListener("click", async () => {
  const revision = browserRequest;
  state.stopRequested = true;
  liveStatus();
  try {
    await api(apiPath("/stop"), {});
  } catch (failure) {
    if (revision !== browserRequest) return;
    state.stopRequested = false;
    liveStatus();
    setError(failure.message);
  }
});

document.querySelectorAll(".tab-btn").forEach((tab) => {
  tab.addEventListener("click", () => switchTab(tab.dataset.tab));
});

const effortSelect = $("reasoning-effort");
const effortPicker = $("effort-picker");
const effortTrigger = $("effort-trigger");
const effortCurrent = $("effort-current");
const EFFORT_LABELS = {
  auto: "自动",
  none: "关闭（极速）",
  low: "轻度",
  high: "深度",
  max: "最强",
};

function setEffortValue(val, persist = true) {
  if (!EFFORT_LABELS[val]) return;
  effortSelect.value = val;
  effortCurrent.textContent = EFFORT_LABELS[val];
  effortPicker.dataset.effort = val;
  if (persist) localStorage.setItem("moumou-reasoning-effort-v2", val);
  document.querySelectorAll(".effort-option").forEach((opt) => {
    const selected = opt.dataset.value === val;
    opt.classList.toggle("selected", selected);
    opt.setAttribute("aria-selected", selected ? "true" : "false");
  });
}

function setEffortOpen(open) {
  effortPicker.classList.toggle("open", open);
  effortTrigger.setAttribute("aria-expanded", open ? "true" : "false");
}

const savedEffort = localStorage.getItem("moumou-reasoning-effort-v2");
setEffortValue(savedEffort && EFFORT_LABELS[savedEffort] ? savedEffort : effortSelect.value, false);

effortTrigger.addEventListener("click", (e) => {
  e.stopPropagation();
  setEffortOpen(!effortPicker.classList.contains("open"));
});
document.querySelectorAll(".effort-option").forEach((opt) => {
  opt.addEventListener("click", () => {
    setEffortValue(opt.dataset.value);
    setEffortOpen(false);
  });
});
document.addEventListener("click", (e) => {
  if (effortPicker.classList.contains("open") && !effortPicker.contains(e.target)) {
    setEffortOpen(false);
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && effortPicker.classList.contains("open")) {
    setEffortOpen(false);
    effortTrigger.focus();
  }
});
effortSelect.addEventListener("change", () => setEffortValue(effortSelect.value));

$("goal-input").addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
    e.preventDefault();
    $("compose").requestSubmit();
  }
});

$("confirm-new-run").addEventListener("click", () => {
  hideComposerConfirm();
  state.confirmBypass = true;
  $("compose").requestSubmit();
  state.confirmBypass = false;
});
$("cancel-new-run").addEventListener("click", () => {
  hideComposerConfirm();
  $("goal-input").focus();
});

$("compose").addEventListener("submit", async (e) => {
  e.preventDefault();
  const submit = $("send-task");
  const input = $("goal-input");
  const submitted = input.value;
  if (!submitted.trim()) return;

  if (state.settings && !state.settings.ready) {
    openSettingsModal("api", "请先填写并保存当前模型服务商的 API Key，配置完成后即可发起任务。", "warn");
    return;
  }

  const doFollowup = Boolean(state.id && state.snapshot?.can_followup && state.composerMode === "followup");
  const runningActive = Boolean(state.id && isRunActiveStatus(state.snapshot?.status));
  if (!doFollowup && runningActive && !state.confirmBypass) {
    $("composer-confirm").hidden = false;
    $("confirm-new-run").focus();
    return;
  }
  hideComposerConfirm();
  submit.disabled = true;
  try {
    if (doFollowup) {
      await api(apiPath("/followup"), {
        goal: submitted,
        reasoning_effort: effortSelect.value === "auto" ? null : effortSelect.value,
      });
      if (input.value === submitted) input.value = "";
      const snap = await api(apiPath());
      render(snap);
      openEventStream(state.id, state.scenario);
    } else {
      const {id} = await api("/api/runs", {
        goal: submitted,
        reasoning_effort: effortSelect.value === "auto" ? null : effortSelect.value,
      });
      if (input.value === submitted) input.value = "";
      await selectRun(id);
    }
    setError();
  } catch (failure) {
    if (failure.code === "missing_api_key") {
      await loadSettings();
      openSettingsModal("api", failure.message, "warn");
    } else {
      setError(failure.message);
    }
  } finally {
    submit.disabled = false;
  }
});

$("open-run").addEventListener("submit", async (e) => {
  e.preventDefault();
  const submit = e.submitter;
  const input = $("run-path");
  const submitted = input.value;
  if (submit) submit.disabled = true;
  try {
    const {id} = await api("/api/open", {path: submitted});
    if (input.value === submitted) input.value = "";
    await selectRun(id);
    setError();
  } catch (failure) {
    setError(failure.message);
  } finally {
    if (submit) submit.disabled = false;
  }
});

setInterval(liveStatus, 1000);
loadSettings();
listRuns().then(() => {
  const saved = localStorage.getItem("moumou-active-run");
  const exists = saved && state.allRunsCache.some((r) => r.id === saved);
  if (exists && !state.archivedRuns.has(saved)) {
    selectRun(saved);
  } else {
    if (saved && !exists) localStorage.removeItem("moumou-active-run");
    resetRun(null);
  }
}).catch((failure) => setError(failure.message));
