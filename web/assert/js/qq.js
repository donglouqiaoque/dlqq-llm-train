/* ---------------- QQ 页：QQ 机器人配置、状态和对话日志 ---------------- */
let QQ_CFG = null;
let QQ_PANE = 'chat';
let QQ_LAST_ID = 0;
let QQ_RUNNING = false;
let qqPeers = [];
let qqModels = [];
const qqModelSaves = new Map();
let qqSelected = '';
let qqHistoryRequest = 0;
let qqTreeRequest = 0;
let qqNameVersion = 0;
const qqNameUpdates = new Map();

function qqMergePeerName(peer) {
  const existing = qqPeers.find(p => p.id === peer.id);
  if (existing) {
    existing.display_name = peer.display_name;
    existing.title = existing.alias || peer.display_name || peer.title;
  } else {
    qqPeers.push(peer);
  }
}

function qqWorkspaceName(peer) {
  if (!peer || !peer.id) return;
  qqNameUpdates.set(peer.id, {version: ++qqNameVersion, peer});
  qqMergePeerName(peer);
  qqRenderTree();
}

function qqApplySnapshot(peers, startedVersion) {
  qqPeers = peers;
  // 资料推送可能早于正在传输的旧 HTTP 快照，保留此次请求期间到达的新名称。
  for (const {version, peer} of qqNameUpdates.values()) {
    if (version <= startedVersion) continue;
    qqMergePeerName(peer);
  }
}
const qqCollapsed = new Set();

function qqTime(ts) {
  if (!ts) return '';
  if (typeof ts === 'string' && !Number.isFinite(Number(ts))) return ts;
  const n = Number(ts);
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
  $('#qqLayout').style.display = QQ_PANE === 'chat' ? '' : 'none';
  $('#btnQqClear').hidden = QQ_PANE !== 'log';
  if ($('#qqLog')) $('#qqLog').style.display = QQ_PANE === 'log' ? '' : 'none';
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
  if ($('#qq').classList.contains('on') && ['chat', 'session', 'workspace'].includes(entry.level)) {
    const sid = entry.data && entry.data.session_id;
    if (entry.level === 'chat' && entry.data.direction === 'in' && sid === qqSelected) {
      agentMsg('user', entry.text, qqTime(entry.ts), null, $('#qqChat'));
    } else {
      const peer = qqSelectedPeer();
      const follow = entry.level === 'session' && peer && peer.id === entry.data.workspace_id
        && peer.current === qqSelected;
      qqRefreshTree(follow ? sid : '').catch(e => qqSetState(e.message, false));
    }
  }
  qqAppendLog(entry);
}

async function qqLoadLogs() {
  try {
    const r = await api('qq/logs?since=0');
    if (!r.ok) return;
    qqRenderStatus(r.status);
    const logs = Array.isArray(r.logs) ? r.logs : [];
    const log = $('#qqLog');
    if (log) log.textContent = '';
    QQ_LAST_ID = 0;
    logs.forEach(entry => {
      qqAppendLog(entry);
      QQ_LAST_ID = Math.max(QQ_LAST_ID, Number(entry.id) || 0);
    });
  } catch (e) {
    /* 日志读取失败不阻断页面 */
  }
}

function qqRenderStatus(status) {
  if (!status) return;
  QQ_RUNNING = !!status.running;
  if ($('#btnQqStart')) $('#btnQqStart').disabled = QQ_RUNNING;
  if ($('#btnQqStop')) $('#btnQqStop').disabled = !QQ_RUNNING;
  qqSetState(QQ_RUNNING ? `运行中 · 内置 ${status.local_tool_count || 0} 个 · MCP ${status.mcp_tool_count || 0} 个工具` : '未运行',
             QQ_RUNNING ? true : null);
}

function qqFillModels(session) {
  const sel = $('#qqModel');
  const settings = session && (qqModelSaves.get(session.id) || session);
  const selected = settings?.model;
  const options = qqModels.map(m => new Option(m.label || m.name, m.name));
  if (!selected || !options.some(o => o.value === selected)) {
    const text = selected ? selected + '（不可用）' :
      (options.length ? '选择模型' : '没有可用的 Agent 模型');
    const placeholder = new Option(text, selected || '');
    placeholder.disabled = true;
    options.unshift(placeholder);
  }
  sel.replaceChildren(...options);
  sel.value = selected || '';
  const model = qqModels.find(m => m.name === selected);
  const think = $('#qqThinking');
  const info = model && {...model.thinking, reasoning_efforts:model.reasoning_efforts};
  fillThinkingSelect(think, thinkingAvailable(info) ? info : null);
  const level = settings?.thinking || 'default';
  think.value = [...think.options].some(o => o.value === level) ? level : 'default';
  const button = $('#btnQqModel');
  button.disabled = !session || !qqModels.length || qqModelSaves.has(session.id);
  setModelButtonLabel(button, sel, think);
}

function qqOpenModelMenu() {
  const peer = qqSelectedPeer();
  if (!peer) return;
  const sid = qqSelected;
  const modelSelect = $('#qqModel');
  const thinkSelect = $('#qqThinking');
  showModelChoices($('#btnQqModel'), modelSelect, thinkSelect,
    model => qqSaveModelChoice(peer.id, sid, model),
    thinking => qqSaveModelChoice(peer.id, sid, modelSelect.value, thinking));
}

async function qqSaveModelChoice(wid, sid, model, thinking) {
  closePopover(true);
  if (sid !== qqSelected || qqModelSaves.has(sid)) return;
  qqModelSaves.set(sid, {model, thinking});
  $('#btnQqModel').disabled = true;
  let saved = false;
  try {
    const r = await api('qq/session/model', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({workspace_id:wid, session_id:sid, model, thinking})});
    if (!r.ok) throw new Error(r.error || '会话模型保存失败');
    await qqRefreshTree();
    saved = true;
  } catch (e) {
    toast(e.message);
  } finally {
    qqModelSaves.delete(sid);
    qqRenderTree();
  }
  // 与 Agent 页一致，选完模型可以在同一菜单继续选择该模型支持的档位。
  if (saved && thinking === undefined && sid === qqSelected && !ACTIVE_POP &&
      $('#qq').classList.contains('on')) qqOpenModelMenu();
}

function qqSelectedPeer() {
  return qqPeers.find(peer => peer.sessions.some(s => s.id === qqSelected));
}

function qqRenderTree() {
  const tree = $('#qqTree');
  tree.replaceChildren();
  if (!qqSelectedPeer()) qqSelected = qqPeers[0]?.current || '';
  for (const peer of qqPeers) {
    const group = el('div', 'wsgroup');
    const expanded = !qqCollapsed.has(peer.id);
    const header = el('div', 'wsrow');
    const head = el('button', 't', (expanded ? '▾ ' : '▸ ') + peer.title);
    head.title = peer.path;
    head.setAttribute('aria-expanded', String(expanded));
    head.onclick = () => {
      if (expanded) qqCollapsed.add(peer.id);
      else qqCollapsed.delete(peer.id);
      qqRenderTree();
    };
    const rename = el('button', '', '✎');
    rename.title = '设置聊天显示名';
    rename.setAttribute('aria-label', '设置聊天显示名');
    rename.onclick = async () => {
      const name = await askText({ title: '聊天显示名', value: peer.alias || peer.display_name || '',
        placeholder: '留空使用 QQ 名称', maxlength: 80 });
      if (name === null) return;
      try {
        const r = await api('qq/workspace/name', { method:'POST', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({workspace_id: peer.id, name}) });
        if (!r.ok) throw new Error(r.error || '保存显示名失败');
        await qqRefreshTree();
      } catch (e) { toast(e.message); }
    };
    const acts = el('span', 'acts');
    const add = el('button', '', '＋');
    add.title = '在此工作区新建会话';
    add.setAttribute('aria-label', '在' + peer.title + '新建会话');
    add.onclick = () => qqSessionCommand(true, peer).catch(e => toast(e.message));
    acts.append(add, rename);
    header.append(head, acts);
    group.append(header);
    if (expanded) {
      const pathLabel = peer.path + (peer.display_name ? '（' + peer.display_name + '）' : '');
      group.append(el('div', 'wspath', pathLabel));
      for (const session of peer.sessions) {
        const name = session.title + (session.id === peer.current ? '（当前）' : '');
        const row = el('div', 'sessionrow child');
        const select = el('button', 't', name);
        select.title = name;
        row.classList.toggle('on', session.id === qqSelected);
        select.onclick = () => {
          qqSelected = session.id;
          $('#qqChat').replaceChildren();
          qqRenderTree();
          qqLoadHistory().catch(e => qqSetState(e.message, false));
        };
        const actions = el('span', 'acts');
        const edit = el('button', '', '✎');
        edit.title = '重命名会话';
        edit.setAttribute('aria-label', '重命名会话 ' + session.title);
        edit.onclick = () => qqEditSession(peer, session, 'rename').catch(e => toast(e.message));
        actions.append(edit);
        if (session.id !== peer.current) {
          const remove = el('button', '', '×');
          remove.title = '删除会话';
          remove.setAttribute('aria-label', '删除会话 ' + session.title);
          remove.onclick = () => qqEditSession(peer, session, 'delete').catch(e => toast(e.message));
          actions.append(remove);
        }
        row.append(select, actions);
        group.append(row);
      }
    }
    tree.append(group);
  }
  if (!qqPeers.length) tree.append(el('div', 'empty', '收到 QQ 消息后创建工作区'));
  const peer = qqSelectedPeer();
  qqFillModels(peer?.sessions.find(s => s.id === qqSelected));
  $('#btnQqUseSession').disabled = !peer || peer.current === qqSelected;
  $('#qqSessionTitle').textContent = peer
    ? peer.title + ' / ' + peer.sessions.find(s => s.id === qqSelected).title : '选择会话';
}

async function qqLoadHistory() {
  const request = ++qqHistoryRequest;
  const peer = qqSelectedPeer();
  const box = $('#qqChat');
  if (!peer) return box.replaceChildren();
  const r = await api('qq/history?' + new URLSearchParams({ workspace: peer.id, session: qqSelected }));
  if (request !== qqHistoryRequest) return;
  box.replaceChildren();
  if (!r.ok) throw new Error(r.error || '会话读取失败');
  for (const m of r.history) {
    if (!['user', 'assistant'].includes(m.role)) continue;
    if (m.role === 'user') agentMsg('user', m.content, qqTime(m.ts), null, box);
    else agentRenderSavedTurn(m, null, box);
  }
  if (!box.childElementCount) box.append(el('div', 'empty', '暂无消息'));
  box.scrollTop = box.scrollHeight;
}

async function qqRefreshTree(followSession = '') {
  const request = ++qqTreeRequest;
  const nameVersion = qqNameVersion;
  const previous = qqSelected;
  const r = await api('qq/workspaces');
  if (request !== qqTreeRequest) return;
  if (!r.ok) throw new Error(r.error || '工作区读取失败');
  const previousPeer = qqSelectedPeer()?.id;
  qqApplySnapshot(r.workspaces, nameVersion);
  if (followSession && qqSelected === previous) qqSelected = followSession;
  if (!qqSelectedPeer() && previousPeer) {
    qqSelected = qqPeers.find(p => p.id === previousPeer)?.current || '';
  }
  qqRenderTree();
  await qqLoadHistory();
}

async function qqEditSession(peer, session, action) {
  const body = {workspace_id: peer.id, session_id: session.id};
  if (action === 'rename') {
    const title = await askText({title:'重命名会话', value:session.title, maxlength:80});
    if (title === null || title.trim() === session.title) return;
    if (!title.trim()) return toast('会话名称不能为空');
    body.title = title.trim();
  } else {
    if (!(await confirmSessionDelete({workspace:peer.title, name:session.title}))) return;
    body.confirm_workspace = peer.title;
    body.confirm_name = session.title;
  }
  const r = await api('qq/session/' + action, {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body)});
  await qqRefreshTree();
  if (!r.ok) throw new Error(r.error || '会话更新失败');
}

async function qqSessionCommand(create, peer = qqSelectedPeer()) {
  const nameVersion = qqNameVersion;
  if (!peer) return;
  const index = peer.sessions.findIndex(s => s.id === qqSelected);
  const command = create ? 'new' : String(peer.sessions[index].number || index + 1);
  const r = await api('qq/session', { method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ workspace_id: peer.id, command }) });
  if (!r.ok) return toast(r.error || '会话切换失败');
  ++qqTreeRequest;
  qqApplySnapshot(r.workspaces, nameVersion);
  qqSelected = qqPeers.find(p => p.id === peer.id).current;
  qqCollapsed.delete(peer.id);
  qqRenderTree();
  await qqLoadHistory();
}

async function qqMoveRoot() {
  $('#btnQqMove').disabled = true;
  try {
    const pick = await api('workspaces/pick', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({scope:'qq'}) });
    if (!pick.ok) throw new Error(pick.error || '目录选择失败');
    const path = pick.path;
    if (!path || path === $('#qqRoot').value ||
        !window.confirm('将 QQ 根工作区及其全部内容移动到 ' + path + '？')) return;
    const r = await api('qq/root', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({path}) });
    if (!r.ok) throw new Error(r.error || '移动失败');
    $('#qqRoot').value = r.root;
    await qqRefreshTree();
    toast('QQ 根工作区已更新');
  } catch (e) {
    toast(e.message);
  } finally {
    $('#btnQqMove').disabled = false;
  }
}

function qqFormConfig() {
  return {
    app_id_env: ($('#qqAppIdEnv') ? $('#qqAppIdEnv').value.trim() : 'QQ_BOT_APP_ID'),
    app_secret_env: ($('#qqAppSecretEnv') ? $('#qqAppSecretEnv').value.trim() : 'QQ_BOT_APP_SECRET'),
    require_mention: !!($('#qqRequireMention') && $('#qqRequireMention').checked),
  };
}

async function qqLoadConfig() {
  try {
    const r = await api('qq/config');
    if (!r.ok) return;
    QQ_CFG = r.config || {};
    qqModels = (r.models || []).filter(m => m && m.tool_use !== 'none');
    $('#qqRoot').value = r.root;
    await qqRefreshTree();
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
  $('#btnQqModel').onclick = qqOpenModelMenu;
  $('#btnQqUseSession').onclick = () => qqSessionCommand(false).catch(e => toast(e.message));
  $('#btnQqMove').onclick = qqMoveRoot;
  $('#btnQqStart').addEventListener('click', qqStart);
  $('#btnQqStop').addEventListener('click', qqStop);
  $('#btnQqSave').addEventListener('click', qqSaveConfig);
  $('#btnQqClear').addEventListener('click', qqClear);
  document.querySelectorAll('.subtabs button[data-qq-pane]').forEach(btn => {
    btn.addEventListener('click', () => qqSetPane(btn.dataset.qqPane));
  });
}
