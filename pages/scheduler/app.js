/* 随机定时任务面板
 *
 * 通信走 AstrBot 的插件页面 bridge。不同版本全局名不同：
 *   新版文档：window.AstrBotPluginView
 *   4.27.x  ：window.AstrBotPluginPage
 * 两者 API 一致，这里做兼容。
 */

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const PLUGIN = "astrbot_plugin_random_scheduler";

/* ---------------------------------------------------------------- 状态 */
const state = {
  tasks: [],
  selected: null,
  detail: null,
  meta: null,
  editing: null,     // null = 新建；否则是任务 id
  context: null,
  busy: false,
};

/* ---------------------------------------------------------------- 工具 */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "html") node.innerHTML = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v);
  }
  for (const child of [].concat(children)) {
    if (child == null) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

/** 秒数 -> 人话 */
function human(seconds) {
  if (seconds == null) return "";
  const s = Math.max(0, Math.round(seconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const parts = [];
  if (d) parts.push(`${d}天`);
  if (h) parts.push(`${h}小时`);
  if (m) parts.push(`${m}分`);
  if (!parts.length) parts.push(`${s}秒`);
  return parts.join("");
}

let toastTimer = null;
function toast(message, isError = false) {
  const node = $("#toast");
  node.textContent = message;
  node.classList.toggle("err", isError);
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, isError ? 5000 : 2600);
}

function showError(message) {
  const box = $("#modal-error");
  if (!message) { box.hidden = true; box.textContent = ""; return; }
  box.textContent = message;
  box.hidden = false;
}

/* ---------------------------------------------------------------- API */
async function api(endpoint, params) {
  if (!bridge) throw new Error("AstrBot bridge 未加载，请刷新页面");
  return bridge.apiGet(endpoint, params || {});
}

async function post(endpoint, body) {
  if (!bridge) throw new Error("AstrBot bridge 未加载，请刷新页面");
  return bridge.apiPost(endpoint, body || {});
}

/* ---------------------------------------------------------------- 列表 */
function statusOf(task) {
  if (task.paused) return "paused";
  if (!task.enabled) return "off";
  if (task.last_ok === false) return "err";
  return "on";
}

function renderStats(overview) {
  const box = $("#stats");
  box.innerHTML = "";
  if (!overview) return;

  const cards = [
    ["任务总数", overview.task_count, false],
    ["运行中", overview.enabled_count, false],
    ["累计执行", overview.total_runs, false],
    ["时区", overview.timezone, true],
  ];
  for (const [k, v, small] of cards) {
    box.append(
      el("div", { class: "stat" }, [
        el("div", { class: "k", text: k }),
        el("div", { class: `v${small ? " small" : ""}`, text: String(v ?? "—") }),
      ])
    );
  }
  $("#server-info").textContent =
    `时区 ${overview.timezone} · 服务器时间 ${overview.server_time}` +
    (overview.scheduler_running ? "" : " · ⚠ 调度器未运行");
}

function renderList() {
  const box = $("#task-list");
  box.innerHTML = "";

  if (!state.tasks.length) {
    box.append(
      el("div", { class: "empty-list" }, [
        el("div", { text: "还没有任务" }),
        el("div", { class: "muted", text: "点击右上角「新建任务」创建第一条随机计划" }),
      ])
    );
    return;
  }

  for (const task of state.tasks) {
    const active = task.id === state.selected;
    const dot = el("span", { class: `dot ${statusOf(task)}` });
    const tags = [];
    tags.push(
      el("span", {
        class: "tag mode",
        text: task.mode === "daily" ? "每日次数" : "间隔随机",
      })
    );
    if (task.source !== "runtime") {
      tags.push(el("span", { class: "tag config", text: "配置" }));
    }

    const meta = [task.run_count ? `已跑 ${task.run_count}${task.max_runs ? "/" + task.max_runs : ""}` : "未跑过"]
      .join(" · ");

    const nextLine = task.next_run_at
      ? el("div", { class: "ti-next" }, [
          "下次 ",
          el("b", { text: task.next_run_text }),
          task.next_in_seconds != null ? ` · ${human(task.next_in_seconds)}后` : "",
        ])
      : el("div", { class: "ti-next" }, [
          el("span", {
            class: "muted",
            text: task.paused ? "已暂停" : (task.exhausted ? "已无后续计划" : "尚未排期"),
          }),
        ]);

    const item = el(
      "button",
      {
        class: `task-item${active ? " active" : ""}`,
        onclick: () => selectTask(task.id),
      },
      [
        el("div", { class: "ti-head" }, [dot, el("span", { class: "ti-name", text: task.name }), ...tags]),
        el("div", { class: "ti-meta", text: meta }),
        nextLine,
      ]
    );
    box.append(item);
  }
}

/* ---------------------------------------------------------------- 详情 */
function renderDetail() {
  const box = $("#detail");
  box.innerHTML = "";
  const task = state.detail;
  if (!task) {
    box.append(
      el("div", { class: "empty" }, [
        el("p", { text: "从左侧选择一个任务查看详情" }),
        el("p", { class: "muted", text: "或点击右上角「新建任务」创建一条随机时间计划" }),
      ])
    );
    return;
  }

  // —— 头部 ——
  const head = el("div", { class: "detail-head" }, [
    el("div", {}, [
      el("h2", { class: "detail-title", text: task.name }),
      el("div", { class: "detail-id", text: task.id }),
    ]),
    el("div", { class: "detail-actions" }, [
      el("button", {
        class: "btn small",
        text: task.paused ? "继续" : "暂停",
        onclick: () => act(task.id, task.paused ? "resume" : "pause"),
      }),
      el("button", { class: "btn small", text: "重掷", onclick: () => act(task.id, "reroll") }),
      el("button", { class: "btn small", text: "立刻执行", onclick: () => act(task.id, "run_now") }),
      el("button", {
        class: "btn small primary",
        text: "编辑",
        onclick: () => openEditor(task.id),
      }),
      el("button", {
        class: "btn small danger",
        text: "删除",
        onclick: () => confirmDelete(task),
      }),
    ]),
  ]);
  box.append(head);

  // —— 下次触发（大字） ——
  if (task.next_run_at) {
    box.append(
      el("div", { class: "big-next" }, [
        el("div", { class: "k", text: "下次触发" }),
        el("div", { class: "v", text: task.next_run_text }),
        el("div", {
          class: "d",
          text: task.next_in_seconds != null ? `还有 ${human(task.next_in_seconds)}` : "",
        }),
      ])
    );
  } else {
    box.append(
      el("div", { class: "big-next warn" }, [
        el("div", { class: "k", text: "下次触发" }),
        el("div", { class: "v", text: task.paused ? "已暂停" : "无后续计划" }),
        el("div", {
          class: "d",
          text: task.paused
            ? "点击上方「继续」恢复调度"
            : (task.exhausted ? "已到结束时间或用完次数上限" : "尚未排期"),
        }),
      ])
    );
  }

  // —— 关键信息 ——
  const kv = el("div", { class: "kv" });
  const rows = [
    ["计划", task.schedule],
    ["模式", task.mode === "daily" ? "每日次数随机" : "间隔随机"],
    ["目标会话", task.umo || "（未设置）", true],
    ["来源", task.source === "runtime" ? "面板 / 指令创建" : "WebUI 配置（静态）"],
    ["已执行", `${task.run_count} 次${task.max_runs ? ` / 上限 ${task.max_runs}` : ""}`],
    ["最近一次", task.last_run_text || "—"],
  ];
  for (const [k, v, mono] of rows) {
    kv.append(
      el("div", { class: "kv-row" }, [
        el("div", { class: "k", text: k }),
        el("div", { class: `v${mono ? " mono" : ""}`, text: String(v ?? "—") }),
      ])
    );
  }
  box.append(kv);

  if (task.last_error) {
    box.append(
      el("div", { class: "error", style: "margin-bottom:14px", text: `上次错误：${task.last_error}` })
    );
  }

  // —— 提示词 ——
  box.append(el("h3", { class: "section", text: `提示词${task.variant_count ? `（随机池 ${task.variant_count} 条）` : ""}` }));
  box.append(el("div", { class: "prompt-box", text: task.prompt || "（空）" }));

  // —— 执行记录 ——
  if (task.runs && task.runs.length) {
    box.append(el("h3", { class: "section", text: "最近执行" }));
    const runs = el("div", { class: "runs" });
    for (const run of task.runs) {
      const ok = run.ok;
      runs.append(
        el("div", { class: `run-row ${ok ? "ok" : "fail"}` }, [
          el("span", { class: "ic", text: ok ? "✓" : "✕" }),
          el("span", { class: "txt", text: run.text || run.error || "（无内容）" }),
          el("span", { class: "t", text: `${run.at_text}${run.mode ? " · " + run.mode : ""}` }),
        ])
      );
    }
    box.append(runs);
  }
}

/* ---------------------------------------------------------------- 动作 */
async function act(taskId, action) {
  if (state.busy) return;
  state.busy = true;
  try {
    const result = await post("task/action", { id: taskId, action });
    if (result && result.message) toast(result.message);
    await refresh();
  } catch (error) {
    toast(error.message || "操作失败", true);
  } finally {
    state.busy = false;
  }
}

async function confirmDelete(task) {
  if (!window.confirm(`确定删除任务「${task.name}」？此操作不可撤销。`)) return;
  await act(task.id, "delete");
  if (state.selected === task.id) {
    state.selected = null;
    state.detail = null;
    renderDetail();
  }
}

/* ---------------------------------------------------------------- 编辑器 */
function fillSelect(select, items, { placeholder = null, value = "" } = {}) {
  select.innerHTML = "";
  if (placeholder !== null) {
    select.append(el("option", { value: "", text: placeholder }));
  }
  let matched = false;
  for (const item of items) {
    const opt = el("option", { value: item.id, text: item.name || item.id });
    if (String(item.id) === String(value)) { opt.selected = true; matched = true; }
    select.append(opt);
  }
  if (value && !matched) {
    const opt = el("option", { value, text: value });
    opt.selected = true;
    select.append(opt);
  }
}

function defaultRaw() {
  const meta = state.meta || {};
  return {
    name: "",
    enabled: true,
    umo: meta.default_umo || (meta.known_umos && meta.known_umos[0]) || "",
    prompt: "",
    prompt_variants: "",
    system_prompt: "",
    provider_id: "",
    persona_id: "",
    mode: "interval",
    interval_min_minutes: 30,
    interval_max_minutes: 90,
    times_per_day: 3,
    min_gap_minutes: 60,
    active_windows: "",
    days_of_week: "",
    start_at: "",
    end_at: "",
    max_runs: 0,
    prefix: "",
    send_message: true,
    use_agent_loop: false,
  };
}

function applyModeVisibility() {
  const mode = $("#f-mode").value;
  for (const node of $$("[data-mode]")) {
    node.hidden = node.dataset.mode !== mode;
  }
}

function openEditor(taskId) {
  state.editing = taskId || null;
  const isEdit = Boolean(taskId);
  const task = isEdit ? state.detail : null;
  const raw = isEdit && task ? { ...defaultRaw(), ...task.raw } : defaultRaw();

  $("#modal-title").textContent = isEdit ? `编辑任务 · ${task.name}` : "新建任务";
  showError("");

  $("#f-name").value = raw.name || "";
  $("#f-umo").value = raw.umo || "";
  $("#f-prompt").value = raw.prompt || "";
  $("#f-variants").value = raw.prompt_variants || "";
  $("#f-mode").value = raw.mode === "daily" ? "daily" : "interval";
  $("#f-agent").value = raw.use_agent_loop ? "1" : "0";
  $("#f-min").value = raw.interval_min_minutes ?? 30;
  $("#f-max").value = raw.interval_max_minutes ?? 90;
  $("#f-times").value = raw.times_per_day ?? 3;
  $("#f-gap").value = raw.min_gap_minutes ?? 60;
  $("#f-win").value = raw.active_windows || "";
  $("#f-days").value = raw.days_of_week || "";
  $("#f-start").value = raw.start_at || "";
  $("#f-end").value = raw.end_at || "";
  $("#f-runs").value = raw.max_runs ?? 0;
  $("#f-prefix").value = raw.prefix || "";
  $("#f-enabled").value = raw.enabled === false ? "0" : "1";
  $("#f-sys").value = raw.system_prompt || "";
  $("#f-send").checked = raw.send_message !== false;

  const meta = state.meta || {};
  fillSelect($("#f-provider"), meta.providers || [], {
    placeholder: "跟随会话当前模型",
    value: raw.provider_id || "",
  });
  fillSelect($("#f-persona"), meta.personas || [], {
    placeholder: "跟随会话默认人格",
    value: raw.persona_id || "",
  });

  const known = meta.known_umos || [];
  $("#umo-hint").textContent = known.length
    ? `已知会话：${known.slice(0, 3).join("   ")}`
    : "格式 platform:类型:会话ID，例如 aiocqhttp:FriendMessage:123456";

  applyModeVisibility();
  $("#preview-body").innerHTML = '<span class="muted">点「按当前参数算一下」，看看它接下来会落在什么时候</span>';
  $("#modal").hidden = false;
  $("#f-name").focus({ preventScroll: true });
}

function closeEditor() {
  $("#modal").hidden = true;
  state.editing = null;
  showError("");
}

function collectRaw() {
  return {
    name: $("#f-name").value.trim(),
    umo: $("#f-umo").value.trim(),
    prompt: $("#f-prompt").value,
    prompt_variants: $("#f-variants").value,
    mode: $("#f-mode").value,
    use_agent_loop: $("#f-agent").value === "1",
    interval_min_minutes: Number($("#f-min").value || 30),
    interval_max_minutes: Number($("#f-max").value || 90),
    times_per_day: Number($("#f-times").value || 1),
    min_gap_minutes: Number($("#f-gap").value || 0),
    active_windows: $("#f-win").value.trim(),
    days_of_week: $("#f-days").value.trim(),
    start_at: $("#f-start").value.trim(),
    end_at: $("#f-end").value.trim(),
    max_runs: Number($("#f-runs").value || 0),
    prefix: $("#f-prefix").value.trim(),
    enabled: $("#f-enabled").value === "1",
    system_prompt: $("#f-sys").value,
    provider_id: $("#f-provider").value,
    persona_id: $("#f-persona").value,
    send_message: $("#f-send").checked,
  };
}

async function saveTask() {
  const raw = collectRaw();
  if (!raw.name) { showError("请填写任务名称"); return; }
  if (!raw.umo) { showError("请填写目标会话"); return; }
  if (!raw.prompt.trim() && !raw.prompt_variants.trim()) {
    showError("请填写固定提示词，或至少一条随机提示词");
    return;
  }
  showError("");
  $("#modal-save").disabled = true;
  try {
    const body = { raw };
    if (state.editing) body.id = state.editing;
    const result = await post("task/save", body);
    toast(result.message || "已保存");
    closeEditor();
    if (result.id) state.selected = result.id;
    await refresh();
    if (result.id) await selectTask(result.id);
  } catch (error) {
    showError(error.message || "保存失败");
  } finally {
    $("#modal-save").disabled = false;
  }
}

async function previewTask() {
  const raw = collectRaw();
  const box = $("#preview-body");
  box.textContent = "计算中…";
  try {
    const result = await post("preview", { raw });
    box.innerHTML = "";
    if (!result.samples || !result.samples.length) {
      box.append(el("span", { class: "muted", text: result.empty_reason || "算不出后续时刻" }));
      return;
    }
    box.append(el("div", { class: "preview-desc", text: result.schedule }));
    result.samples.forEach((sample, index) => {
      box.append(
        el("div", { class: "preview-item" }, [
          el("span", { class: "when", text: `${index === 0 ? "▶ " : "   "}${sample.text}` }),
          el("span", { class: "in", text: human(sample.in_seconds) + "后" }),
        ])
      );
    });
  } catch (error) {
    box.textContent = error.message || "试算失败";
  }
}

/* ---------------------------------------------------------------- 刷新 */
async function refresh() {
  try {
    const [overview, list] = await Promise.all([api("overview"), api("tasks")]);
    renderStats(overview);
    state.tasks = list.tasks || [];
    renderList();

    // 选中项可能已被外部删除
    if (state.selected && !state.tasks.some((t) => t.id === state.selected)) {
      state.selected = null;
      state.detail = null;
      renderDetail();
    }
    if (state.selected) {
      state.detail = await api("task", { id: state.selected });
      renderDetail();
    }
  } catch (error) {
    $("#task-list").innerHTML = "";
    $("#task-list").append(
      el("div", { class: "empty-list" }, [
        el("div", { text: "加载失败" }),
        el("div", { class: "muted", text: error.message || String(error) }),
      ])
    );
  }
}

async function selectTask(taskId) {
  state.selected = taskId;
  renderList();
  try {
    state.detail = await api("task", { id: taskId });
    renderDetail();
  } catch (error) {
    toast(error.message || "加载详情失败", true);
  }
}

/* ---------------------------------------------------------------- 启动 */
async function boot() {
  if (!bridge) {
    $("#task-list").innerHTML =
      '<div class="empty-list"><div>bridge 未加载</div>' +
      '<div class="muted">请从 AstrBot WebUI 的插件详情页打开此面板</div></div>';
    return;
  }
  try {
    state.context = await bridge.ready();
  } catch (_) {
    /* 某些版本 ready() 不 resolve，忽略继续 */
  }
  try {
    state.meta = await api("meta");
  } catch (_) {
    state.meta = {};
  }
  await refresh();

  // 每 20 秒静默刷新一次，让倒计时保持新鲜
  setInterval(() => {
    if ($("#modal").hidden && !state.busy) refresh();
  }, 20000);
}

/* 事件绑定 */
$("#btn-refresh").addEventListener("click", () => { refresh(); toast("已刷新"); });
$("#btn-new").addEventListener("click", () => openEditor(null));
$("#modal-close").addEventListener("click", closeEditor);
$("#modal-cancel").addEventListener("click", closeEditor);
$("#modal-save").addEventListener("click", saveTask);
$("#btn-preview").addEventListener("click", previewTask);
$("#f-mode").addEventListener("change", applyModeVisibility);
$("#modal").addEventListener("click", (event) => {
  if (event.target === $("#modal")) closeEditor();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("#modal").hidden) closeEditor();
});

boot();
