// 业务编排: 表单收集 + 任务操作 (添加/取消/删除/刷新/清除)
import { $, escapeHtml } from "../utils/dom.js";
import { saveForm, restoreImportFormat, saveImportFormat } from "../utils/storage.js";
import { validateM3u8Source, validateResolutionLimit } from "../utils/validate.js";
import { FIELD_DEFS, declaredFieldKeys, materializeFormatDecl, parseImportText, removeFormatField } from "../utils/importFormat.js";
import { EXPORT_STATUSES, exportSelection, exportFileName } from "../utils/exportTasks.js";
import { createTask, createBatchTasks, listTasks, cancelTask, cancelPendingTasks, removeTask } from "../api/client.js";
import { taskCard } from "../components/taskCard.js";
import { subscribe, unsubscribe, isSubscribed, setOnStreamClosed, setOnStatusChange } from "../components/eventStream.js";

// 已知任务状态缓存 (id -> status), 用来判断是否需要轮询
const knownStatuses = new Map();
let pollTimer = null;
const POLL_INTERVAL_MS = 2000;

// 更新顶部任务统计总览
function updateSummary() {
  let running = 0, pending = 0, total = 0;
  for (const id of taskCard.all()) {
    total++;
    const s = knownStatuses.get(id) || (taskCard.get(id)?.statusEl?.textContent);
    if (s === "running") running++;
    else if (s === "pending") pending++;
  }
  $("sumRunning").textContent = running;
  $("sumPending").textContent = pending;
  $("sumTotal").textContent = total;
}

// 根据当前任务状态决定是否启动/停止轮询:
// - 有 pending 但没有任何 running 订阅: 开启轮询, 等 pending 转为 running 后补订 stream
// - 有 running 订阅: stream 关闭时会主动触发 refresh, 不需要轮询
// - 都没有 (全终态): 停掉轮询
function syncPoll() {
  let hasRunning = false;
  let hasPending = false;
  for (const s of knownStatuses.values()) {
    if (s === "running") hasRunning = true;
    else if (s === "pending") hasPending = true;
  }
  if (hasPending && !hasRunning) {
    if (!pollTimer) pollTimer = setInterval(refresh, POLL_INTERVAL_MS);
  } else if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

// 上传选项 (不含 path): path 决定"是否上传"、以及批量导入时每行的远程文件名,
// 其余选项 (token/ondup/重试/删分片) 一律跟着表单走.
// token 优先级: 这里的值 (前端) > .env 的 ACCESS_TOKEN (仅兜底)
function collectUploadOptions() {
  return {
    type: "yunpan",
    token: $("upload_token").value.trim() || null,
    ondup: $("upload_ondup").value,
    max_retries: parseInt($("upload_retries").value) || 5,
    delete_after_upload: $("upload_delete").checked,
  };
}

function collectRequest(overrides = {}) {
  const headersRaw = $("headers").value.trim();
  const headers = headersRaw
    ? headersRaw.split(/\r?\n/).map(s => s.trim()).filter(Boolean)
    : null;

  const req = {
    m3u8_input: $("m3u8_input").value.trim(),
    output: $("output").value.trim() || "output.ts",
    base_url: $("base_url").value.trim() || null,
    workers: parseInt($("workers").value) || 10,
    retries: parseInt($("retries").value) || 3,
    timeout: parseInt($("timeout").value) || 5,
    proxy: $("proxy").value.trim() || null,
    keep_temp: $("keep_temp").checked,
    headers: headers,
    key_param: $("key_param").value.trim() || null,
    segments: $("segments").value.trim() || null,
    resolution: $("resolution").value.trim() || null,
    no_merge: $("no_merge").checked,
    no_disk: $("no_disk").checked,
  };
  const uploadPath = $("upload").value.trim();
  if (uploadPath) {
    // path 决定"是否上传": 远程目录留空则本次任务不上传
    req.upload = Object.assign(collectUploadOptions(), { path: uploadPath });
  }
  return Object.assign(req, overrides);
}

async function addTask() {
  const req = collectRequest();
  if (!req.m3u8_input) { alert("请输入 M3U8 URL 或路径"); return; }
  const urlError = validateM3u8Source(req.m3u8_input);
  if (urlError) {
    alert("M3U8 地址无效: " + urlError);
    $("m3u8_input").focus();
    return;
  }
  const resError = validateResolutionLimit(req.resolution);
  if (resError) {
    alert("清晰度上限无效: " + resError);
    $("resolution").focus();
    return;
  }

  $("btnAdd").disabled = true;
  try {
    const { task_id } = await createTask(req);
    saveForm();  // 提交成功后记住本次表单
    taskCard.ensure({
      id: task_id, input: req.m3u8_input,
      output: req.output,
      upload: req.upload ? req.upload.path : null,
      status: "pending",
    });
    taskCard.bindControls(task_id, doCancel, doRemove);
    // 不直接订阅: pending 任务不浪费 stream 连接,
    // 由下一轮 refresh (立即或轮询) 在任务转 running 后补订
    knownStatuses.set(task_id, "pending");
    updateSummary();
    syncPoll();
    refresh();  // 立即拉一次, 大多数情况下任务此刻已经 running
  } catch (e) {
    alert("请求异常: " + e.message);
  } finally {
    $("btnAdd").disabled = false;
  }
}

async function doCancel(id) {
  if (!confirm("确定要取消吗?")) return;
  try {
    // 后端 cancel() 会立即把状态推进到 cancelled (若非终态),
    // 并在响应里返回最新 status. 直接用响应里的 status 更新卡片,
    // 不必再发一次 listTasks. pending 任务无 stream 订阅者, 也能
    // 立即看到终态; running 任务 stream 仍开着, 后续进度会覆盖 UI.
    const { status } = await cancelTask(id);
    if (!status) return;
    taskCard.setStatus(id, status);
    knownStatuses.set(id, status);
    updateSummary();
    syncPoll();
  } catch (e) { /* ignore */ }
}

async function doRemove(id) {
  unsubscribe(id);
  try {
    const resp = await removeTask(id);
    if (!resp.ok) { alert("删除失败(任务未结束?)"); return; }
  } catch (e) { return; }
  taskCard.remove(id);
  updateSummary();
}

export async function refresh() {
  try {
    const { tasks: list } = await listTasks();
    for (const snap of list) {
      taskCard.apply(snap);
      taskCard.bindControls(snap.id, doCancel, doRemove);
      knownStatuses.set(snap.id, snap.status);
      // 只订阅 running 任务: pending 任务的 stream 只会空闲等待,
      // 等任务真正转 running 后再补订即可
      if (snap.status === "running" && !isSubscribed(snap.id)) {
        subscribe(snap.id);
      }
    }
    syncPoll();
    updateSummary();
  } catch (e) { /* ignore */ }
}

// 任意 stream 关闭 (任务进入终态 / 流异常 / 主动取消) 时主动拉一次列表,
// 把已经从 pending 转入 running 的任务补订上 stream
setOnStreamClosed(() => { refresh(); });

async function clearDone() {
  for (const id of taskCard.all().slice()) {
    if (taskCard.isTerminal(id)) await doRemove(id);
  }
  updateSummary();
}

// ---- 批量操作: 导出任务 (按状态多选) / 取消全部等待中 ----

// 拉一次最新的任务列表; 失败时提示并返回 null
async function fetchTasksOrAlert() {
  try {
    const { tasks = [] } = await listTasks();
    return tasks;
  } catch (e) {
    alert("获取任务列表失败: " + e.message);
    return null;
  }
}

// 导出任务: 打开弹窗时拉一次快照, 预览计数与最终导出都基于同一份快照,
// 用户看到的「N 个」就是导出的 N 个 (快照不跨弹窗复用, 关闭即丢).
let exportSnapshot = null;

function selectedExportStatuses() {
  return [...$("exportOptions").querySelectorAll("input:checked")].map(i => i.value);
}

// status -> 任务数 (0 也显示: 让「这个状态没有可导出的」一眼可见)
function countByStatus(list) {
  const counts = new Map();
  for (const t of list || []) counts.set(t.status, (counts.get(t.status) || 0) + 1);
  return counts;
}

function statusLabel(value) {
  const def = EXPORT_STATUSES.find(s => s.value === value);
  return def ? def.label : value;
}

function renderExportOptions() {
  const box = $("exportOptions");
  box.innerHTML = "";
  const counts = countByStatus(exportSnapshot);
  for (const st of EXPORT_STATUSES) {
    const n = counts.get(st.value) || 0;
    const row = document.createElement("label");
    row.className = "export-opt" + (n ? "" : " is-empty");
    row.innerHTML = `<input type="checkbox" value="${st.value}"${st.value === "pending" ? " checked" : ""} />`
      + `<span class="badge status ${st.value}">${st.value}</span>`
      + `<span class="title">${st.label}</span>`
      + `<span class="count">${n} 个</span>`;
    row.querySelector("input").addEventListener("change", updateExportPreview);
    box.appendChild(row);
  }
  updateExportPreview();
}

// 预览 = 选中任务总数与分项; 无命中时禁用「导出」
function updateExportPreview() {
  const statuses = selectedExportStatuses();
  const { picked } = exportSelection(exportSnapshot, statuses);
  const counts = countByStatus(picked);
  const parts = statuses.filter(s => counts.get(s)).map(s => `${statusLabel(s)} ${counts.get(s)}`);
  $("exportPreview").textContent = picked.length
    ? `已选 ${picked.length} 个任务 (${parts.join(", ")})`
    : (statuses.length ? "所选状态没有任务，请勾选其他状态" : "请至少勾选一种状态");
  $("btnExportOk").disabled = picked.length === 0;
}

async function openExportModal() {
  const list = await fetchTasksOrAlert();
  if (!list) return;
  exportSnapshot = list;
  renderExportOptions();
  $("exportModal").style.display = "flex";
}

function closeExportModal() {
  $("exportModal").style.display = "none";
  exportSnapshot = null;
}

// 导出选中状态的任务, 下载为 .txt (可直接用批量导入的"选择 .txt 文件"导回)
function exportTasks() {
  const statuses = selectedExportStatuses();
  const { text, picked } = exportSelection(exportSnapshot, statuses);
  if (!picked.length) { alert("所选状态没有任务"); return; }

  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = exportFileName(statuses, Date.now());
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  closeExportModal();
}

// 取消所有排队中的任务 (running / 已终态不受影响), 由后端一次性处理
async function cancelAllPending() {
  const list = await fetchTasksOrAlert();
  if (!list) return;
  const pending = list.filter(t => t.status === "pending");
  if (!pending.length) { alert("没有等待中的任务"); return; }
  if (!confirm(`确定要取消 ${pending.length} 个等待中的任务吗?`)) return;

  const btn = $("btnCancelPending");
  btn.disabled = true;
  try {
    const { cancelled = [] } = await cancelPendingTasks();
    for (const id of cancelled) {
      if (taskCard.has(id)) taskCard.setStatus(id, "cancelled");
      knownStatuses.set(id, "cancelled");
    }
    refresh();  // 未渲染的卡片走一次列表刷新补齐终态
  } catch (e) {
    alert("批量取消失败: " + e.message);
  } finally {
    btn.disabled = false;
    updateSummary();
    syncPoll();
  }
}

// ---- 批量导入 ----

// 每行任务的基线: 当前表单快照 + 上传选项.
// path 由每行的声明列给出 (必填), 所以基线里不带 path;
// 表单的远程目录不参与批量导入 (行内 path 整体替换它).
function importBaseTask() {
  return Object.assign({}, collectRequest(), { upload: collectUploadOptions() });
}

// 字段 chips: FIELD_DEFS 是唯一来源. 已选中的 chip 高亮, 再点一次就从声明里移除;
// 未选中的点击插入到光标处并自动补分隔符.
const chipButtons = new Map();

function renderImportChips() {
  const box = $("importChips");
  box.innerHTML = "";
  chipButtons.clear();
  for (const def of FIELD_DEFS) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip";
    chip.textContent = def.key;
    chip.setAttribute("aria-pressed", "false");
    chip.addEventListener("click", () => toggleImportField(def));
    chipButtons.set(def.key, chip);
    box.appendChild(chip);
  }
  syncImportChips();
}

// chips 的「已选」状态与解析器同源 (空声明 ≡ 默认 path url)
function syncImportChips() {
  const on = new Set(declaredFieldKeys($("importFormat").value));
  for (const def of FIELD_DEFS) {
    const chip = chipButtons.get(def.key);
    if (!chip) continue;
    const active = on.has(def.key);
    chip.classList.toggle("on", active);
    chip.setAttribute("aria-pressed", active ? "true" : "false");
    chip.title = def.label + (def.required ? " (必填)" : "")
      + (active ? " — 已选, 点击从格式里移除" : " — 点击插入到格式里");
  }
}

// 反选: 已选中的列从声明里移除, 未选中的插入到光标处
function toggleImportField(def) {
  const input = $("importFormat");
  if (!declaredFieldKeys(input.value).includes(def.key)) {
    // 空声明 ≡ 默认两列: 先写实, 否则这次插入会把高亮着的 path / url 挤掉
    input.value = materializeFormatDecl(input.value);
    insertImportField(def.key);  // 插入路径内部已保存并刷新 chips / 预览
    return;
  }
  input.value = removeFormatField(input.value, def.key);
  const caret = input.value.length;
  input.setSelectionRange(caret, caret);
  input.focus();
  saveImportFormat(input.value);
  syncImportChips();
  updateImportPreview();
}

function insertImportField(name) {
  const input = $("importFormat");
  const value = input.value;
  // 只有输入框真的拿到焦点时 selectionStart 才代表光标; 否则(点 chip 时常见)追加到末尾
  const focused = document.activeElement === input;
  let pos = focused && input.selectionStart != null ? input.selectionStart : value.length;
  // 光标落在词中间时退到词尾, 避免把已有字段名劈开
  while (pos < value.length && !/[,，\s]/.test(value[pos])) pos++;
  const left = value.slice(0, pos);
  const right = value.slice(pos);
  const sepLeft = left && !/[,，\s]$/.test(left) ? ", " : "";
  const sepRight = right && !/^[,，\s]/.test(right) ? ", " : "";
  input.value = left + sepLeft + name + sepRight + right;
  const caret = (left + sepLeft + name).length;
  input.setSelectionRange(caret, caret);
  input.focus();
  saveImportFormat(input.value);
  syncImportChips();
  updateImportPreview();
}

// 输入中: 把上一次校验留下的「请先修正」门槛解除 (预览/错误列表保持上次结果).
// 不在这里重新校验: 点击「导入」或失焦时才算数, 否则打字中间态会一直红屏.
function markValidationStale() {
  $("btnImportOk").disabled = false;
  $("btnImportOk").title = "";
}

// 声明级错误显示在格式输入框下方 (行级错误仍在 #importErrors)
function renderFormatError(declError) {
  const box = $("importFormatError");
  if (declError) {
    box.textContent = "导入格式错误: " + declError;
    box.style.display = "";
  } else {
    box.textContent = "";
    box.style.display = "none";
  }
}

// 更新弹窗中的有效/错误统计 + 错误明细, 并按校验结果开关"导入"按钮
function updateImportPreview() {
  const { declError, tasks, errors, lineTokenCount } = parseImportText(
    $("importText").value, $("importFormat").value, importBaseTask());
  renderFormatError(declError);

  const bits = [];
  if (tasks.length) {
    bits.push(tasks.length + " 条有效");
    // token 三态: 行内 > 表单 > .env 兜底 (行内 vs 表单由前端统计, 后端只收到合并后的值)
    if (lineTokenCount) bits.push(`token: 行内 ${lineTokenCount} 行 + 表单`);
    else bits.push($("upload_token").value.trim() ? "token: 表单" : "token: 仅 .env 兜底");
  }
  if (errors.length) bits.push(errors.length + " 条校验未通过");
  $("importPreview").textContent = bits.length ? bits.join("，") : "";

  const errBox = $("importErrors");
  if (errors.length) {
    errBox.innerHTML = errors.slice(0, 30)
      .map(e => `<div>第 ${e.line} 行${e.field ? " " + escapeHtml(e.field) : ""}: ${escapeHtml(e.reason)}`
        + (e.text ? ` — <code>${escapeHtml(e.text)}</code>` : "") + `</div>`).join("")
      + (errors.length > 30 ? `<div>... 另有 ${errors.length - 30} 条</div>` : "");
    errBox.style.display = "";
  } else {
    errBox.innerHTML = "";
    errBox.style.display = "none";
  }

  // 声明错误或行级错误时禁用导入按钮, 修好后自动恢复
  $("btnImportOk").disabled = !!declError || errors.length > 0;
  $("btnImportOk").title = declError ? "请先修正导入格式"
    : (errors.length ? "请先修正校验未通过的行" : "");
  return { declError, tasks, errors };
}

function loadImportFile(file) {
  const reader = new FileReader();
  reader.onload = () => {
    $("importText").value = String(reader.result || "");
    updateImportPreview();
  };
  reader.readAsText(file);
}

function stripBom(text) {
  return text.charAt(0) === "\ufeff" ? text.slice(1) : text;
}

// 浮在导入文本框边上的「粘贴」按钮: 读剪贴板、**替换**整段内容 (不自动提交).
// 剪贴板 API 只在 https / localhost 下可用, 读不到就明确让用户手贴 Ctrl+V.
function initPasteButton() {
  const btn = $("btnImportPaste"), input = $("importText"), msg = $("importPasteError");
  const showErr = (text) => { msg.textContent = text; msg.style.display = ""; };
  const hideErr = () => { msg.textContent = ""; msg.style.display = "none"; };
  btn.addEventListener("click", () => {
    if (!navigator.clipboard || !navigator.clipboard.readText) {
      showErr("这个浏览器/打开方式不给读剪贴板，请手动 Ctrl+V。");
      return;
    }
    navigator.clipboard.readText().then((text) => {
      text = stripBom(String(text || ""));
      if (!text.trim()) {
        showErr("剪贴板里没有文本。");
        return;
      }
      hideErr();
      input.value = text;  // 替换而非追加
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
      updateImportPreview();  // 整段替换是离散动作, 与「选择 .txt 文件」一样立即校验出结果
    }, () => {
      showErr("浏览器没给读剪贴板的权限，点地址栏旁的允许后重试，或手动 Ctrl+V。");
    });
  });
  input.addEventListener("input", hideErr);  // 用户手动改了内容, 旧的粘贴报错就该消失
}

function openImportModal() {
  $("importResult").style.display = "none";
  $("importResult").innerHTML = "";
  $("importPasteError").textContent = "";
  $("importPasteError").style.display = "none";
  updateImportPreview();
  $("importModal").style.display = "flex";
  $("importText").focus();
}

function closeImportModal() {
  $("importModal").style.display = "none";
  $("importFile").value = "";
  $("importHelp").open = false;  // 收起「详细说明」, 下次打开是干净状态
}

async function importTasks() {
  const { declError, tasks, errors } = updateImportPreview();
  // 硬闸: 声明错误 / 行级错误都不请求接口, 先让用户修正
  if (declError) {
    alert("导入格式错误: " + declError);
    $("importFormat").focus();
    return;
  }
  if (errors.length) {
    alert(`有 ${errors.length} 行校验未通过，请先修正后再导入`);
    $("importText").focus();
    return;
  }
  if (!tasks.length) { alert("没有可导入的有效任务"); return; }

  // 表单级参数 (清晰度上限) 不在逐行校验范围内, 这里单独把关
  const resError = validateResolutionLimit($("resolution").value.trim());
  if (resError) {
    alert("清晰度上限无效: " + resError);
    closeImportModal();
    $("resolution").focus();
    return;
  }

  $("btnImportOk").disabled = true;
  try {
    const { created = [], skipped = [], errors = [] } = await createBatchTasks(tasks);
    const out = $("importResult");
    const lines = [];
    lines.push(`<div class="ok">成功创建 ${created.length} 个任务</div>`);
    // 回显服务端实际使用的 token 来源: 表单/请求 > .env 兜底. 直接告诉你
    // "我填的 token 用上了没", 不用再去挖请求体.
    const sources = [...new Set(created.map(c => c.token_source).filter(Boolean))];
    if (sources.length) {
      const label = sources.map(s => s === "task" ? "表单/行内 token" : ".env 的 ACCESS_TOKEN (兜底)").join(" / ");
      lines.push(`<div class="hint" style="margin-top:4px">上传 token 来源: ${escapeHtml(label)}</div>`);
    }
    if (skipped.length) {
      lines.push(`<div class="warn">跳过 ${skipped.length} 个:</div>`);
      for (const s of skipped.slice(0, 50))
        lines.push(`<div class="warn">第 ${s.line} 行: ${s.reason} ${s.input || s.output || ""}</div>`);
    }
    if (errors.length) {
      lines.push(`<div class="err">失败 ${errors.length} 个:</div>`);
      for (const e of errors.slice(0, 50))
        lines.push(`<div class="err">第 ${e.line} 行: ${e.reason}</div>`);
    }
    out.innerHTML = lines.join("");
    out.style.display = "";
    saveForm();
    refresh();  // 渲染新任务卡片并订阅进度
  } catch (e) {
    alert("批量导入请求异常: " + e.message);
  } finally {
    $("btnImportOk").disabled = false;
  }
}

// 启动时绑定按钮事件
export function bindPage() {
  setOnStatusChange(updateSummary);
  $("btnAdd").addEventListener("click", addTask);
  $("btnRefresh").addEventListener("click", refresh);
  $("btnClearDone").addEventListener("click", clearDone);
  $("btnExportTasks").addEventListener("click", openExportModal);
  $("btnExportOk").addEventListener("click", exportTasks);
  $("btnExportCancel").addEventListener("click", closeExportModal);
  $("btnCancelPending").addEventListener("click", cancelAllPending);
  initPasteButton();
  $("btnImport").addEventListener("click", openImportModal);
  $("btnImportCancel").addEventListener("click", closeImportModal);
  $("btnImportOk").addEventListener("click", importTasks);
  $("btnImportFile").addEventListener("click", () => $("importFile").click());
  $("importFile").addEventListener("change", (e) => {
    const f = e.target.files && e.target.files[0];
    if (f) loadImportFile(f);
    e.target.value = "";  // 允许再次选择同一文件
  });
  // 校验时机: 失焦 / 点「导入」/ 离散动作(chips、重置、选择 .txt、打开弹窗)时做,
  // 输入过程中不校验 —— 打字途中有大量中间态(半个列名、半行 URL、引号还没闭合),
  // 实时报错只会制造噪音。输入时只把「导入」按钮的旧门槛解除, 以便再次点击触发校验。
  $("importText").addEventListener("input", markValidationStale);
  $("importFormat").addEventListener("input", () => {
    saveImportFormat($("importFormat").value);  // 记忆与校验无关, 输入即存
    syncImportChips();  // 手打列名时 chips 高亮跟着走, 点击行为才不会反直觉
    markValidationStale();
  });
  $("importText").addEventListener("blur", updateImportPreview);
  $("importFormat").addEventListener("blur", updateImportPreview);
  $("btnFormatReset").addEventListener("click", () => {
    $("importFormat").value = "";  // 空 = 默认 path url
    saveImportFormat("");
    syncImportChips();
    updateImportPreview();
  });
  const savedFormat = restoreImportFormat();
  if (savedFormat != null) $("importFormat").value = savedFormat;
  renderImportChips();
  updateImportPreview();
  $("importModal").addEventListener("click", (e) => {
    if (e.target === $("importModal")) closeImportModal();
  });
  $("exportModal").addEventListener("click", (e) => {
    if (e.target === $("exportModal")) closeExportModal();
  });
  // 点「详细说明」面板外面任意处收起它 (原生 details 不会自己关)
  document.addEventListener("click", (e) => {
    const help = $("importHelp");
    if (help.open && !help.contains(e.target)) help.open = false;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closeImportModal(); closeExportModal(); }
  });
}
