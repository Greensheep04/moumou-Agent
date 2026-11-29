"use strict";

const $ = (id) => document.getElementById(id);
const TERMINAL_STREAM_STOP = new Set([
  "completed", "human_accepted", "quality_rejected", "agent_incomplete",
  "interrupted", "error", "failed", "dead",
]);
const state = {
  id: null, scenario: "", stream: null, snapshot: null, events: new Map(),
  tab: "agents", workspace: null, path: "", drafts: new Map(), staged: new Set(),
  pendingKey: "", lastDetail: "", lastResults: "", consumed: new Set(),
  executionDetails: null, lastProgress: "", stopRequested: false,
};
const names = {
  starting: "正在启动", running: "正在运行", waiting: "等待答复", stopping: "正在停止",
  interrupted: "已中断", last_saved: "最后记录：运行中", human_accepted: "审阅已通过",
  quality_rejected: "审阅未通过", agent_incomplete: "未完成", error: "运行出错",
  agent_completed_quality_unreviewed: "已交付，待审阅",
  DONE: "已完成", READY: "已就绪", RUNNING: "正在执行", WAITING_HUMAN: "等待答复",
  BLOCKED: "遇到阻塞", DEAD: "未完成", PENDING: "等待依赖", FAILED: "执行失败",
};
const statusText = (status) => names[status] || status || "状态未知";
const activeOperations = new Map();
let browserRequest = 0;

function node(tag, text, cls) {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = text;
  if (cls) result.className = cls;
  return result;
}

function button(text, fn, cls = "plain") {
  const element = node("button", text, cls);
  element.type = "button";
  element.addEventListener("click", fn);
  return element;
}

function apiPath(suffix = "", params = {}) {
  const query = new URLSearchParams(params);
  if (state.scenario) query.set("scenario", state.scenario);
  return "/api/runs/" + state.id + suffix + "?" + query;
}

async function api(url, data) {
  const response = await fetch(url, data === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) {
    throw new Error(typeof result.detail === "string" ? result.detail : "请求无法处理，请检查输入。");
  }
  return result;
}

function error(message = "") {
  $("error").textContent = message;
  $("error").hidden = !message;
}

async function listRuns() {
  const {runs, history_root} = await api("/api/runs");
  $("history-root").textContent = history_root;
  $("runs").replaceChildren(...runs.map((run) => {
    const element = button("", () => selectRun(run.id), "run" + (run.id === state.id ? " selected" : ""));
    element.append(node("span", run.title, "run-name"), node("small", statusText(run.status)));
    return element;
  }));
}

function resetRun(id, scenario = "") {
  state.stream?.close();
  browserRequest++;
  Object.assign(state, {
    id, scenario, stream: null, snapshot: null, pendingKey: "", lastDetail: "", lastResults: "",
    workspace: null, path: "",
  });
  state.events.clear();
  state.staged.clear();
  state.consumed.clear();
  activeOperations.clear();
  state.executionDetails = null;
  state.lastProgress = "";
  state.stopRequested = false;
  ["activity", "answers", "pending", "goal", "detail-body"].forEach((id) => $(id).replaceChildren());
  $("welcome").hidden = Boolean(id);
  $("goal-input").placeholder = id ? "输入下一项任务" : "输入任务要求";
  $("compose-hint").textContent = id ? "在新会话中运行" : "支持多段文字和换行";
  $("send-task").textContent = id ? "发送新任务" : "发送任务";
  $("run-status").hidden = !id;
  $("run-status").textContent = id ? "正在读取" : "";
  $("run-title").textContent = id ? "运行详情" : "新建任务";
  $("connection").textContent = "";
  ["scenario", "stop", "goal", "run-controls"].forEach((id) => { $(id).hidden = true; });
  error();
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
      }
    });
    stream.onerror = () => {
      if (state.stream === stream) $("connection").textContent = "正在重新连接";
    };
    listRuns().catch((failure) => error(failure.message));
  } catch (failure) {
    if (revision === browserRequest) error(failure.message);
  }
}

function time(at) {
  return at ? new Date(at).toLocaleTimeString("zh-HK", {hour12: false}) : "";
}

function activityText(event) {
  const label = {
    llm_request_started: "开始请求模型", tool_started: "开始执行",
    llm: "模型请求结束", tool: "工具执行结束", delegate: "安排子任务",
    acceptance: "执行验收", role: "准备代理角色", published_version: "发布版本",
    declared_files_published: "已声明交付", blocked: "任务阻塞", budget_wrapup: "开始收尾",
    instructor_task_posted: "发布任务", blocker_reported: "报告阻塞",
  }[event.event] || event.event;
  const context = [event.agent || event.task, label];
  if (event.tool && ["tool", "tool_started", "acceptance"].includes(event.event)) context.push(event.tool);
  if (event.version) context.push(event.version);
  if (event.status === "error") context.push("出现错误");
  if (event.status === "cancelled") context.push("已中断");
  if (["llm", "tool"].includes(event.event) && event.start) {
    context.push(elapsed(event.start, new Date(event.at).getTime()) + " 秒");
  }
  return context.filter(Boolean).join(" · ");
}

function elapsed(start, end = Date.now()) {
  return Math.max(0, Math.round((end - new Date(start).getTime()) / 1000));
}

function roleName(event, tasks) {
  const task = tasks.find((item) => item.id === event.task);
  if (task?.parent === null || /^t[12]$/.test(event.task)) return "主代理";
  const role = task?.role || event.agent?.split("@")[0] || event.task;
  return {
    research: "研究代理", risk: "风险代理", dev: "开发代理", qa: "验收代理",
    release: "发布代理", fund_manager: "基金经理", marketing: "市场代理",
  }[role] || role || "代理";
}

function toolActivity(tool) {
  return {
    web_search: "正在搜索资料", read_source: "正在阅读资料", read_file: "正在读取文件",
    write_file: "正在写入文件", apply_patch: "正在修改文件", shell: "正在执行命令",
    run_python: "正在运行 Python", check_delivery: "正在检查交付文件",
    list_files: "正在查看工作区", search_files: "正在查找文件",
  }[tool] || "正在执行工具";
}

function progressText(event, tasks) {
  const who = roleName(event, tasks);
  if (event.event === "delegate") {
    if (event.tool === "plan_applied" && event.count) return who + "已安排 " + event.count + " 个子任务。";
    if (event.tool === "child_blocked") return who + "遇到阻塞，等待上级处理。";
    if (event.tool === "child_resumed") return who + "已安排恢复受阻任务。";
    if (event.tool === "recovery_exhausted") return who + "结束了对受阻任务的恢复。";
  }
  if (event.event === "published_version" && event.count) {
    const files = event.files.join("、");
    const remaining = event.count > event.files.length ? "等 " + event.count + " 份文件" : "";
    return who + "已发布 " + files + remaining + "。";
  }
  if (event.event === "acceptance" && event.tool === "verdict" && event.count) {
    return who + (event.status === "error" ? "的交付有验收项未通过。" : "的交付已通过验收。");
  }
  if (event.event === "llm" && event.status === "error") {
    return who + (event.timeout ? "的模型请求超时。" : "的模型请求出错。");
  }
  if (["blocked", "blocker_reported"].includes(event.event)) return who + "报告了任务阻塞。";
  if (event.event === "budget_wrapup") return who + "开始整理已有成果。";
  if (event.event === "instructor_task_posted") return "团队已收到 " + event.task.toUpperCase() + " 的任务。";
  return "";
}

function recordExecution(event, fragment) {
  const model = ["llm", "llm_request_started"].includes(event.event);
  const key = event.key && [event.task, model ? "model" : "tool", event.key].join("/");
  const start = event.event.endsWith("_started");
  const finish = ["llm", "tool"].includes(event.event);
  const active = finish && activeOperations.get(key);
  if (active) {
    active.row.lastChild.textContent = activityText(event);
    activeOperations.delete(key);
    return;
  }
  if (!state.executionDetails) {
    const details = node("details", undefined, "execution-details");
    const summary = node("summary");
    const rows = node("div");
    details.append(summary, rows);
    fragment.append(details);
    state.executionDetails = {summary, rows, count: 0};
  }
  const group = state.executionDetails;
  const row = node("div", undefined, "event");
  row.append(node("time", time(event.start || event.at)), node("span", activityText(event)));
  group.rows.append(row);
  group.summary.textContent = "执行详情 · " + (++group.count) + " 条";
  if (start && key) activeOperations.set(key, {event, row});
}

function addEvents(events, snapshot) {
  if (!events.length) return;
  const thread = $("thread");
  const follow = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 85;
  const fragment = document.createDocumentFragment();
  for (const event of events) {
    if (state.events.has(event.id)) continue;
    state.events.set(event.id, event);
    if (event.type === "activity") {
      const progress = progressText(event, snapshot.tasks);
      if (progress && state.lastProgress !== progress) {
        state.executionDetails = null;
        state.lastProgress = progress;
        fragment.append(node("p", progress, "progress"));
      }
      recordExecution(event, fragment);
    } else {
      state.executionDetails = null;
      const card = node("details", undefined, "human-event");
      const prefix = event.type === "request" ? "代理请求" : event.type === "answer" ? "已收到答复" : "代理消息";
      const decisionLabel = {approve: "已批准", revise: "打回修改", reject: "已拒绝"}[event.response?.decision];
      const answerBody = decisionLabel
        ? (event.response?.text ? `[${decisionLabel}] ${event.response.text}` : `[${decisionLabel}]`)
        : (event.response?.text || event.response?.decision);
      const text = event.request?.summary || answerBody || event.text;
      if (event.response) {
        state.staged.delete(event.response.request_id);
        state.consumed.add(event.response.request_id);
      }
      card.append(node("summary", prefix + " · " + time(event.at)), node("pre", text));
      fragment.append(card);
    }
  }
  $("activity").append(fragment);
  if (follow) thread.scrollTop = thread.scrollHeight;
}

function render(snapshot) {
  const statusChanged = state.snapshot?.status !== snapshot.status;
  state.snapshot = snapshot;
  $("run-title").textContent = snapshot.title;
  $("run-status").textContent = statusText(snapshot.status);
  $("scenario").hidden = snapshot.scenarios.length < 2;
  if ($("scenario").options.length !== snapshot.scenarios.length) {
    $("scenario").replaceChildren(...snapshot.scenarios.map((item) => new Option(item.name, item.id)));
  }
  $("scenario").value = snapshot.scenario;
  if ($("goal").textContent !== snapshot.goal && snapshot.goal) {
    $("goal").replaceChildren(node("div", snapshot.goal, "bubble"));
    $("goal").hidden = false;
  }
  const key = JSON.stringify(snapshot.results);
  if (state.lastResults !== key) {
    state.lastResults = key;
    $("answers").replaceChildren(...snapshot.results.map((result) => {
      const card = node("article", undefined, "result");
      card.append(node("strong", "Agent 答复"), node("div", result.summary || "可在交付物中查看文件。"));
      if (result.review) card.append(node("small", statusText(result.review), "meta"));
      return card;
    }));
  }
  if (snapshot.error) error(snapshot.error);
  renderPending(snapshot.pending);
  renderDetail();
  liveStatus();
  if (statusChanged) listRuns().catch(() => {});
}

function liveStatus() {
  const snapshot = state.snapshot;
  const status = snapshot?.status;
  const output = $("current-activity");
  const active = ["running", "waiting", "starting", "stopping", "last_saved"].includes(status);
  if (!active) state.stopRequested = false;
  const stopping = status === "stopping" || state.stopRequested;
  const stop = $("stop");
  stop.hidden = !snapshot?.stoppable && !stopping;
  stop.disabled = stopping;
  stop.textContent = stopping ? "正在停止…" : "停止运行";
  $("run-controls").hidden = !active;
  if (!active) return;
  const waiting = snapshot.pending.length > 0;
  const operations = [...activeOperations.values()].map((item) => item.event).filter(
    (event) => snapshot.tasks.some((task) => task.id === event.task && task.status === "RUNNING"),
  );
  const tool = operations.findLast((event) => event.event === "tool_started");
  const last = tool || operations.at(-1);
  if (stopping) output.textContent = "正在停止运行并保存记录";
  else if (waiting) output.textContent = "代理在等你的答复";
  else if (status === "last_saved") output.textContent = "已打开保存的运行记录";
  else if (last) {
    const action = tool ? toolActivity(tool.tool) : "正在等待模型回复";
    output.textContent = roleName(last, snapshot.tasks) + " · " + action + " · " + elapsed(last.at) + " 秒";
  } else output.textContent = state.staged.size ? "答复已提交，等待代理接收" : "等待下一条运行记录";
}

function renderPending(pending) {
  const key = JSON.stringify(pending.map((item) => item.archive_sha256));
  if (key === state.pendingKey) return;
  state.pendingKey = key;
  $("pending").replaceChildren(...pending.map(questionCard));
}

function questionCard(item) {
  const request = item.request;
  const form = node("form", undefined, "question");
  const title = {question: "需要确认", approval: "需要授权", review: "审阅结果"}[request.kind];
  form.append(node("strong", title + " · " + (request.role || request.agent_id)));
  form.append(node("p", request.summary));
  if (request.context) form.append(node("p", request.context, "meta"));
  if (request.kind === "approval") {
    form.append(node("pre", JSON.stringify(request.payload, null, 2)));
  }
  const choice = request.kind === "question" && request.options.length;
  const draftKey = state.id + ":" + request.id;
  const noteKey = draftKey + ":note";
  if (choice) {
    for (const option of request.options) {
      const label = node("label", undefined, "option");
      const radio = node("input");
      Object.assign(radio, {type: "radio", name: "choice", value: option});
      radio.checked = state.drafts.get(draftKey) === option;
      radio.addEventListener("change", () => state.drafts.set(draftKey, option));
      label.append(radio, node("span", option));
      form.append(label);
    }
  }
  const input = node("textarea");
  input.rows = request.kind === "question" ? (choice ? 3 : 4) : 2;
  input.required = request.kind === "question" && !choice;
  input.placeholder = choice
    ? "补充约束或直接输入自定义答复（可选，将与所选项一并提交）"
    : (request.kind === "question" ? "输入答复，可使用多段文字" : "备注（打回修改时请填写具体意见）");
  input.setAttribute("aria-label", input.placeholder);
  const textDraftKey = choice ? noteKey : draftKey;
  input.value = state.drafts.get(textDraftKey) || "";
  input.addEventListener("input", () => state.drafts.set(textDraftKey, input.value));
  form.append(input);
  const canRevise = request.kind === "review" && (request.options || []).includes("revise");
  const labels = request.kind === "question"
    ? [["发送答复", ""]]
    : (canRevise
      ? [["批准", "approve"], ["打回修改", "revise"], ["拒绝", "reject"]]
      : [["批准", "approve"], ["拒绝", "reject"]]);
  for (const [label, value] of labels) {
    const element = node("button", label, value === "reject" || value === "revise" ? "plain" : "primary");
    Object.assign(element, {type: "submit", value});
    form.append(element);
  }
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const decision = e.submitter.value || null;
    const chosen = choice ? (new FormData(form).get("choice") || "") : "";
    const note = input.value.trim();
    const text = choice ? (chosen && note ? `${chosen}\n${note}` : (chosen || note)) : input.value;
    if (request.kind === "question" && !String(text || "").trim()) {
      error("请选择一个选项，或在输入框填写自定义答复。");
      input.focus();
      return;
    }
    if (decision === "revise" && !note) {
      error("打回修改前，请先在备注框写明需要补充或修改的具体要求。");
      input.focus();
      return;
    }
    const revision = browserRequest;
    const buttons = [...form.querySelectorAll("button")];
    buttons.forEach((b) => { b.disabled = true; });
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
        $("current-activity").textContent = "答复已提交，等待代理接收";
        form.replaceChildren(node("p", "答复已提交，等待代理接收"));
      }
      error();
    } catch (failure) {
      if (revision === browserRequest) error(failure.message);
      buttons.forEach((b) => { b.disabled = false; });
    }
  });
  return form;
}

function renderDetail(force = false) {
  const snapshot = state.snapshot;
  if (!snapshot) return;
  const filtered = snapshot.tasks;
  const detail = $("detail-body");
  const key = JSON.stringify([state.tab, filtered, snapshot.publications]);
  if (!force && state.lastDetail === key) return;
  state.lastDetail = key;
  if (state.tab === "agents") {
    const opened = new Set([...detail.querySelectorAll("details[open]")].map((row) => row.dataset.task));
    detail.replaceChildren(...filtered.map((task) => {
      const row = node("details", undefined, "agent");
      row.dataset.task = task.id;
      row.open = opened.has(task.id);
      row.append(node("summary", task.role + " · " + statusText(task.status)));
      row.append(node("p", task.goal), node("p", task.id + " · " + time(task.updated_at), "meta"));
      if (task.parent) row.append(node("p", "上级任务 " + task.parent, "meta"));
      if (task.deps.length) row.append(node("p", "依赖 " + task.deps.join(", "), "meta"));
      if (task.blocker) row.append(node("p", task.blocker.reason), node("p", task.blocker.required_input));
      if (task.error) row.append(node("p", task.error));
      if (task.superseded_by) row.append(node("p", "替换任务 " + task.superseded_by, "meta"));
      return row;
    }));
    if (!filtered.length) detail.append(node("p", "等待任务分配", "meta"));
  } else if (state.tab === "deliveries") {
    detail.replaceChildren(...snapshot.publications.map((publication) => {
      const block = node("details", undefined, "agent");
      block.open = publication.task === "t1" || publication.task === "t2";
      block.append(node("summary", publication.task + " · " + publication.version));
      for (const file of publication.files) {
        const link = node("a", file.path);
        link.href = apiPath("/artifact", {task: publication.task, version: publication.version, path: file.path});
        link.download = "";
        block.append(link);
      }
      return block;
    }));
    if (!snapshot.publications.length) detail.append(node("p", "等待文件发布", "meta"));
  } else {
    const owners = filtered.filter((task) => task.workspace);
    if (!owners.length) {
      detail.replaceChildren(node("p", "等待工作区", "meta"));
      return;
    }
    if (!owners.some((task) => task.id === state.workspace)) state.workspace = owners[0].id;
    const select = node("select");
    select.setAttribute("aria-label", "工作区所属代理");
    select.replaceChildren(...owners.map((task) => new Option(task.role + " · " + task.id, task.id)));
    select.value = state.workspace;
    select.addEventListener("change", () => {
      state.workspace = select.value;
      loadWorkspace("");
    });
    detail.replaceChildren(select, node("div"));
    detail.lastChild.id = "file-list";
    loadWorkspace(state.path);
  }
}

async function loadWorkspace(path) {
  state.path = path;
  const revision = browserRequest;
  const owner = state.workspace;
  const target = $("file-list");
  if (!target) return;
  try {
    const result = await api(apiPath("/workspace", {task: owner, path}));
    if (revision !== browserRequest || target !== $("file-list")
        || owner !== state.workspace || state.path !== path) return;
    target.replaceChildren(node("p", path || "工作区根目录", "meta"));
    if (path) {
      target.append(button("返回上级", () => loadWorkspace(path.split("/").slice(0, -1).join("/"))));
    }
    if (result.items) target.append(...result.items.map((item) => button(
      (item.directory ? "📁 " : "") + item.name,
      () => loadWorkspace(path ? path + "/" + item.name : item.name), "file",
    )));
    else target.append(node("pre", result.text, "preview"));
  } catch (failure) {
    if (revision === browserRequest && target === $("file-list") && path === state.path) {
      target.replaceChildren(node("p", failure.message, "meta"),
        button("返回工作区", () => loadWorkspace("")));
    }
  }
}

$("new-task").addEventListener("click", () => {
  resetRun(null);
  localStorage.removeItem("moumou-active-run");
  $("goal-input").focus();
  listRuns().catch((failure) => error(failure.message));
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
    error(failure.message);
  }
});
document.querySelectorAll(".tab").forEach((tab) => tab.addEventListener("click", () => {
  state.tab = tab.dataset.tab;
  document.querySelectorAll(".tab").forEach((item) => {
    item.classList.toggle("active", item === tab);
    item.setAttribute("aria-pressed", item === tab ? "true" : "false");
  });
  renderDetail(true);
}));
const effortSelect = $("reasoning-effort");
const savedEffort = localStorage.getItem("moumou-reasoning-effort");
if (savedEffort && [...effortSelect.options].some((o) => o.value === savedEffort)) {
  effortSelect.value = savedEffort;
}
effortSelect.addEventListener("change", () => {
  localStorage.setItem("moumou-reasoning-effort", effortSelect.value);
});
for (const [formId, url, getData, clearId] of [
  ["compose", "/api/runs", () => ({
    goal: $("goal-input").value,
    reasoning_effort: effortSelect.value,
  }), "goal-input"],
  ["open-run", "/api/open", () => ({path: $("run-path").value}), "run-path"],
]) {
  $(formId).addEventListener("submit", async (e) => {
    e.preventDefault();
    const submit = e.submitter;
    const input = $(clearId);
    const submitted = input.value;
    submit.disabled = true;
    try {
      const {id} = await api(url, getData());
      if (input.value === submitted) input.value = "";
      await selectRun(id);
    } catch (failure) { error(failure.message); }
    finally { submit.disabled = false; }
  });
}
setInterval(liveStatus, 1000);
listRuns().then(() => {
  const saved = localStorage.getItem("moumou-active-run");
  if (saved) selectRun(saved);
}).catch((failure) => error(failure.message));
