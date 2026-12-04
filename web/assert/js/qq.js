/* ---------------- QQ 页：QQ 机器人配置、状态和对话日志 ---------------- */
let QQ_CFG = null;
let QQ_PANE = 'chat';
let QQ_LAST_ID = 0;
let QQ_RUNNING = false;

function qqTime(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n)) return '';
  try {
    return new Date(n * 1000).toLocaleTimeString('zh-CN', { hour12: false });
  } catch (e) {
    return '';
  }
}

function qqSetState(text, ok) {
  const el = $('#qqState');
  if (!el) return;
  el.textContent = text;
  el.style.color = ok === true ? 'var(--ok)' : (ok === false ? 'var(--err)' : '');
}

function qqSetPane(name) {
  QQ_PANE = name === 'log' ? 'log' : 'chat';
  document.querySelectorAll('.subtabs button[data-qq-pane]').forEach(btn => {
    btn.classList.toggle('on', btn.dataset.qqPane === QQ_PANE);
  });
  if ($('#qqChat')) $('#qqChat').style.display = QQ_PANE === 'chat' ? '' : 'none';
  if ($('#qqLog')) $('#qqLog').style.display = QQ_PANE === 'log' ? '' : 'none';
}

function qqAppendChat(entry) {
  const box = $('#qqChat');
  if (!box) return;
  const empty = box.querySelector('.empty');
  if (empty) empty.remove();
  const row = document.createElement('div');
  const out = entry.data && entry.data.direction === 'out';
  row.className = 'qqmsg ' + (out ? 'bot' : 'user');
  const tag = document.createElement('b');
  tag.textContent = out ? 'Agent' : 'QQ 用户';
  const time = document.createElement('span');
  time.className = 'muted';
  time.textContent = qqTime(entry.ts);
  const text = document.createElement('div');
  text.className = 'qqtext';
  text.textContent = entry.text || '';
  row.append(tag, time, text);
  box.appendChild(row);
  box.scrollTop = box.scrollHeight;
}

function qqAppendLog(entry) {
  const box = $('#qqLog');
  if (!box) return;
  const line = document.createElement('div');
  line.className = 'qqlogline ' + (entry.level || 'info');
  line.textContent = `[${qqTime(entry.ts)}] [${entry.level || 'info'}] ${entry.text || ''}`;
  box.appendChild(line);
  box.scrollTop = box.scrollHeight;
}

function qqOnLog(entry) {
  if (!entry || typeof entry !== 'object') return;
  const id = Number(entry.id) || 0;
  if (id && id <= QQ_LAST_ID) return;
  if (id) QQ_LAST_ID = Math.max(QQ_LAST_ID, id);
  if (entry.level === 'chat') {
    qqAppendChat(entry);
  }
  qqAppendLog(entry);
}

async function qqLoadLogs() {
  try {
    const r = await api('qq/logs?since=0');
    if (!r.ok) return;
    qqRenderStatus(r.status);
    const logs = Array.isArray(r.logs) ? r.logs : [];
    const chat = $('#qqChat');
    const log = $('#qqLog');
    if (chat) chat.textContent = '';
    if (log) log.textContent = '';
    QQ_LAST_ID = 0;
    logs.forEach(entry => qqOnLog(entry));
    if (!logs.length) {
      if (chat) chat.innerHTML = '<div class="empty">启动 QQ 服务后，这里显示 QQ 用户与 Agent 的对话</div>';
    }
  } catch (e) {
    /* 日志读取失败不阻断页面 */
  }
}

function qqRenderStatus(status) {
  if (!status) return;
  QQ_RUNNING = !!status.running;
  if ($('#btnQqStart')) $('#btnQqStart').disabled = QQ_RUNNING;
  if ($('#btnQqStop')) $('#btnQqStop').disabled = !QQ_RUNNING;
  qqSetState(QQ_RUNNING ? `运行中 · ${status.tool_count || 0} 个工具` : '未运行',
             QQ_RUNNING ? true : null);
}

function qqFillModels(models, selected) {
  const sel = $('#qqModel');
  if (!sel) return;
  sel.innerHTML = '';
  const list = Array.isArray(models) ? models : [];
  if (!list.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = '（没有可用的 Agent 模型）';
    sel.appendChild(opt);
    sel.disabled = true;
    return;
  }
  sel.disabled = false;
  list.forEach(item => {
    if (!item || item.tool_use === 'none') return;
    const opt = document.createElement('option');
    opt.value = item.name || '';
    opt.textContent = item.label || item.name || '';
    sel.appendChild(opt);
  });
  if (selected && [...sel.options].some(o => o.value === selected)) {
    sel.value = selected;
  }
}

function qqFillWorkspaces(workspaces, selected) {
  const sel = $('#qqWorkspace');
  if (!sel) return;
  sel.innerHTML = '';
  const list = Array.isArray(workspaces) ? workspaces : [];
  list.forEach(item => {
    const opt = document.createElement('option');
    opt.value = item.id || '';
    opt.textContent = item.title || item.path || item.id || '';
    sel.appendChild(opt);
  });
  if (selected && [...sel.options].some(o => o.value === selected)) {
    sel.value = selected;
  }
}

function qqFormConfig() {
  return {
    app_id_env: ($('#qqAppIdEnv') ? $('#qqAppIdEnv').value.trim() : 'QQ_BOT_APP_ID'),
    app_secret_env: ($('#qqAppSecretEnv') ? $('#qqAppSecretEnv').value.trim() : 'QQ_BOT_APP_SECRET'),
    model: ($('#qqModel') ? $('#qqModel').value : ''),
    workspace_id: ($('#qqWorkspace') ? $('#qqWorkspace').value : ''),
    require_mention: !!($('#qqRequireMention') && $('#qqRequireMention').checked),
  };
}

async function qqLoadConfig() {
  try {
    const r = await api('qq/config');
    if (!r.ok) return;
    QQ_CFG = r.config || {};
    qqFillModels(r.models || [], QQ_CFG.model || '');
    qqFillWorkspaces(r.workspaces || [], QQ_CFG.workspace_id || '');
    if ($('#qqAppIdEnv')) $('#qqAppIdEnv').value = QQ_CFG.app_id_env || 'QQ_BOT_APP_ID';
    if ($('#qqAppSecretEnv')) $('#qqAppSecretEnv').value = QQ_CFG.app_secret_env || 'QQ_BOT_APP_SECRET';
    if ($('#qqRequireMention')) $('#qqRequireMention').checked = QQ_CFG.require_mention !== false;
    qqRenderStatus(r.status);
    await qqLoadLogs();
  } catch (e) {
    qqSetState('读取配置失败', false);
  }
}

async function qqSaveConfig() {
  const cfg = qqFormConfig();
  try {
    const r = await api('qq/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(cfg),
    });
    if (!r.ok) return toast('保存 QQ 配置失败：' + (r.error || '未知错误'));
    QQ_CFG = r.config || cfg;
    qqRenderStatus(r.status);
    toast('QQ 配置已保存');
  } catch (e) {
    toast('保存 QQ 配置失败：' + e.message);
  }
}

async function qqStart() {
  const cfg = qqFormConfig();
  if (!cfg.model) return toast('请先选择 QQ 使用的 Agent 模型');
  if ($('#btnQqStart')) $('#btnQqStart').disabled = true;
  qqSetState('启动中…', null);
  try {
    const r = await api('qq/start', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ config: cfg }),
    });
    if (!r.ok) {
      qqSetState('启动失败', false);
      return toast(r.error || 'QQ 服务启动失败');
    }
    qqRenderStatus(r.status);
    toast('QQ 服务已启动');
  } catch (e) {
    qqSetState('启动失败', false);
    toast('QQ 服务启动失败：' + e.message);
  } finally {
    if (!QQ_RUNNING && $('#btnQqStart')) $('#btnQqStart').disabled = false;
  }
}

async function qqStop() {
  try {
    const r = await api('qq/stop', { method: 'POST' });
    if (r.ok) {
      qqRenderStatus(r.status);
      toast('QQ 服务已停止');
    }
  } catch (e) {
    toast('停止 QQ 服务失败：' + e.message);
  }
}

async function qqClear() {
  try {
    await api('qq/logs/clear', { method: 'POST' });
    QQ_LAST_ID = 0;
    if ($('#qqChat')) $('#qqChat').innerHTML =
      '<div class="empty">启动 QQ 服务后，这里显示 QQ 用户与 Agent 的对话</div>';
    if ($('#qqLog')) $('#qqLog').textContent = '';
  } catch (e) {
    toast('清空 QQ 日志失败：' + e.message);
  }
}

async function qqActivate() {
  qqSetPane(QQ_PANE);
  await qqLoadConfig();
}

if ($('#btnQqStart')) {
  $('#btnQqStart').addEventListener('click', qqStart);
  $('#btnQqStop').addEventListener('click', qqStop);
  $('#btnQqSave').addEventListener('click', qqSaveConfig);
  $('#btnQqClear').addEventListener('click', qqClear);
  document.querySelectorAll('.subtabs button[data-qq-pane]').forEach(btn => {
    btn.addEventListener('click', () => qqSetPane(btn.dataset.qqPane));
  });
}
