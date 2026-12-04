const SESSION_SWITCH_SEQ = { chat: 0, agent: 0 };

async function openSession(kind, id) {
  if (!id) return;
  composerFlush(kind);
  const switchSeq = (SESSION_SWITCH_SEQ[kind] || 0) + 1;
  SESSION_SWITCH_SEQ[kind] = switchSeq;
  if (kind === 'agent') {
    const existing = AGENT_STATES.get(id);
    if (existing && existing.loaded) {
      agentShowState(existing);
      return;
    }
  } else {
    const existing = CHAT_STATES.get(id);
    if (existing && existing.loaded) {
      chatShowState(existing);
      return;
    }
  }
  SESSION_LOADING = true;
  try {
    const r = await api('sessions?id=' + encodeURIComponent(id) +
      `&history_page=1&history_turns=${HISTORY_TURNS}`);
    if (switchSeq !== SESSION_SWITCH_SEQ[kind]) return;
    if (!r.ok || !r.session) return;
    const data = r.session;
    WORKSPACES = r.workspaces || WORKSPACES;
    if (kind === 'chat') {
      const state = chatEnsureState(data.id || newSessionId());
      state.id = data.id || state.id;
      state.loaded = true;
      state.title = data.title || '';
      state.history = data.history || [];
      state.historyStart = r.history_start ?? 0;
      state.historyTotal = r.history_total ?? state.history.length;
      state.historyHasMore = !!r.history_has_more;
      state.historyOutline = r.history_outline || [];
      state.config = data.config || '';
      state.model = state.config;
      state.contextData = data.last_context || null;
      state.contextModel = state.contextData && state.contextData.model
        ? state.contextData.model : '';
      if (state.contextData && state.contextData.model && state.model &&
          state.contextData.model !== state.model) {
        state.contextData = null;
        state.contextModel = '';
      }
      state.usage = data.last_usage || null;
      state.usageModel = (data.usage_model ||
        (state.usage && state.usage.model) || '');
      state.sessionUsage = data.usage_totals || null;
      state.sessionUsageModel = data.usage_model ||
        (data.last_usage && data.last_usage.model) || '';
      if (state.usage && ((state.usage.model && state.model &&
          state.usage.model !== state.model) ||
          (data.usage_model && state.model &&
           data.usage_model !== state.model))) {
        state.usage = null;
      }
      state.thinking = data.thinking || 'default';
      state.root = el('div', 'chat-view');
      CURRENT_CHAT_SESSION = state.id;
      try { localStorage.setItem('dlqq-chat-session', state.id); } catch (e) {}
      chatAttachState(state);
      chatSyncState(state);
      renderChatHistory(state);
      renderImagePreviews('chat');
      renderFileChips('chat');
      fillSessionSelect('chat', data.id);
      $('#chatSessionTitle').textContent = data.title || '';
      if (data.config && [...$('#chatConfig').options].some(o => o.value === data.config)) {
        $('#chatConfig').value = data.config;
        updateChatBackend();
      }
      chatSyncState(state);
      chatRefreshControls(state);
      updateChatContextMeter();
      composerActivate('chat', state);
      renderConversationRail('chat');
      scrollConversationToBottom('chat');
    } else {
      const state = agentEnsureState(data.id || newSessionId());
      state.id = data.id || state.id;
      state.loaded = true;
      state.title = data.title || '';
      state.workspaceId = data.workspace_id || CURRENT_AGENT_WORKSPACE;
      state.model = data.model || '';
      state.usage = data.last_usage || null;
      state.usageModel = (data.usage_model ||
        (state.usage && state.usage.model) || '');
      state.sessionUsage = data.usage_totals || null;
      state.sessionUsageModel = data.usage_model ||
        (data.last_usage && data.last_usage.model) || '';
      if (state.usage && ((state.usage.model && state.model &&
          state.usage.model !== state.model) ||
          (data.usage_model && state.model &&
           data.usage_model !== state.model))) {
        state.usage = null;
      }
      state.server = data.server || '';
      state.mcpEnabled = data.mcp_enabled !== false;
      state.localTools = Array.isArray(data.local_tools)
        ? data.local_tools.map(String) : null;
      state.mcpServers = {};
      state.mcpInitialized = false;
      if ('mcp_servers' in data || 'mcp_tools' in data) {
        state.mcpInitialized = true;
        const enabledIds = Array.isArray(data.mcp_servers)
          ? data.mcp_servers.map(String) : [];
        const toolMap = (data.mcp_tools && typeof data.mcp_tools === 'object' &&
                         !Array.isArray(data.mcp_tools)) ? data.mcp_tools : {};
        const availableMap = (data.mcp_available_tools &&
                              typeof data.mcp_available_tools === 'object' &&
                              !Array.isArray(data.mcp_available_tools))
          ? data.mcp_available_tools : {};
        const ids = new Set([...AGENT_SERVERS.map(s => s.id),
                             ...enabledIds, ...Object.keys(toolMap),
                             ...Object.keys(availableMap)]);
        ids.forEach(sid => {
          const names = Array.isArray(toolMap[sid]) ? toolMap[sid].slice() : [];
          state.mcpServers[sid] = {
            enabled: enabledIds.includes(sid),
            tools: names,
            availableTools: Array.isArray(availableMap[sid])
              ? availableMap[sid].slice() : undefined,
            initialized: Object.prototype.hasOwnProperty.call(toolMap, sid),
          };
        });
      }
      state.thinking = data.thinking || 'default';
      state.tools = Array.isArray(data.tools) ? data.tools.slice() : [];
      state.history = data.history || [];
      state.queue = Array.isArray(data.queue) ? data.queue.slice() : [];
      state.backgroundRunning = !!data.running;
      if (state.backgroundRunning) {
        state.status = '后台运行中…';
        startBackgroundAgentPolling(state);
        toast('该会话仍在后台运行，完成后会自动刷新', 8000);
      } else {
        state.status = '';
        stopBackgroundAgentPolling(state);
      }
      state.historyStart = r.history_start ?? 0;
      state.historyTotal = r.history_total ?? state.history.length;
      state.historyHasMore = !!r.history_has_more;
      state.historyOutline = r.history_outline || [];
      state.contextData = data.last_context || null;
      state.contextModel = state.contextData && state.contextData.model
        ? state.contextData.model : '';
      if (state.contextData && state.contextData.model && state.model &&
          state.contextData.model !== state.model) {
        state.contextData = null;
        state.contextModel = '';
      }
      state.interrupted = data.interrupted || null;
      // 旧会话还没有 last_context 时，用最后一轮真实 prompt_tokens 兜底，
      // 不再用当前历史重新估算出一个和上次显示不一致的数值。
      if (!state.contextData && state.usage &&
          Number(state.usage.prompt_tokens) > 0) {
        const modelInfo = AGENT_MODELS.find(x => x.name === state.model) || {};
        state.contextData = {
          used: Number(state.usage.prompt_tokens),
          total: modelInfo.context || 1000000,
          output: modelInfo.output || 256000,
        };
      }
      state.root = el('div', 'agent-view');
      CURRENT_AGENT_SESSION = state.id;
      try { localStorage.setItem('dlqq-agent-session', state.id); } catch (e) {}
      if (state.workspaceId && WORKSPACES.some(w => w.id === state.workspaceId)) {
        CURRENT_AGENT_WORKSPACE = state.workspaceId;
      }
      agentAttachState(state);
      agentSyncState(state);
      renderAgentHistory(state);
      setTimeout(() => agentKickQueue(state), 0);
      renderImagePreviews('agent');
      renderFileChips('agent');
      fillSessionSelect('agent', data.id);
      $('#agentSessionTitle').textContent = data.title || '';
      if (data.model) $('#agentModel').value = data.model;
      if (data.thinking) $('#agentThinking').value = data.thinking;
      agentApplyStateOptions(state);
      agentRefreshControls(state);
      updateAgentContextMeter();
      composerActivate('agent', state);
      agentRenderInterruptedNotice(state);
      renderConversationRail('agent');
      scrollConversationToBottom('agent');
    }
    renderSessionLists();
  } finally {
    SESSION_LOADING = false;
  }
}

function stopBackgroundAgentPolling(state) {
  if (state && state.backgroundTimer) {
    clearInterval(state.backgroundTimer);
    state.backgroundTimer = null;
  }
}

function startBackgroundAgentPolling(state) {
  if (!state || !state.id || state.backgroundTimer) return;
  state.backgroundTimer = setInterval(async () => {
    const sid = state.id;
    try {
      const r = await api('sessions?id=' + encodeURIComponent(sid) +
        `&history_page=1&history_turns=${HISTORY_TURNS}`);
      if (!r.ok || !r.session) return;
      if (r.session.running) return;
      stopBackgroundAgentPolling(state);
      state.backgroundRunning = false;
      state.status = '';
      const meta = SESSIONS.find(s => s.id === sid);
      if (meta) meta.running = false;
      renderSessionLists();
      // 后台轮次已落盘：丢弃旧的前端时间线，重新读取最终历史。
      AGENT_STATES.delete(sid);
      if (CURRENT_AGENT_SESSION === sid) {
        await openSession('agent', sid);
      }
      toast('后台任务已完成，已刷新会话');
    } catch (e) {
      /* 后端断开时保留轮询，下次重试 */
    }
  }, 2000);
}

async function setAgentWorkspace(wid) {
  if (!wid || wid === CURRENT_AGENT_WORKSPACE) return;
  CURRENT_AGENT_WORKSPACE = wid;
  AGENT_COLLAPSED.delete(wid);
  CURRENT_AGENT_SESSION = '';
  fillSessionSelect('agent', '');
  renderSessionLists();
  const latest = SESSIONS.filter(s => s.kind === 'agent' && s.workspace_id === wid)
    .sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0))[0];
  if (latest) await openSession('agent', latest.id);
  else agentNewChat();
}

async function addAgentWorkspace() {
  const path = await askText({
    title: '添加 Agent 工作区',
    message: '输入已有绝对路径，或点击“浏览…”从本机选择目录。该工作区的会话和 MCP 工具都会使用这个目录。',
    placeholder: '例如：E:\\projects\\my-project',
    confirmText: '添加',
    browse: true,
  });
  if (!path) return;
  try {
    const r = await api('workspaces', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: path.trim() }),
    });
    if (!r.ok) return toast(r.error || '添加工作区失败');
    WORKSPACES = r.workspaces || WORKSPACES;
    if (r.workspace && r.workspace.id) await setAgentWorkspace(r.workspace.id);
    else renderSessionLists();
  } catch (e) {
    toast('添加工作区失败');
  }
}

async function importAgentDshSession(file) {
  const fileInput = $('#agentDshFile');
  if (fileInput) fileInput.value = '';
  if (!file) return;
  if (!/\.zip$/i.test(file.name || '')) {
    return toast('请选择 DSH 导出的 session ZIP');
  }
  const wsId = CURRENT_AGENT_WORKSPACE || DEFAULT_WORKSPACE_ID;
  const ws = WORKSPACES.find(w => w.id === wsId) || {};
  const target = ws.title || ws.path || '当前工作区';
  if (!confirm(`将 DSH 会话导入到工作区“${target}”？\n\nDSH 原工作区可能不同，导入结果会显示原路径。`)) {
    return;
  }
  const btn = $('#btnAgentImportDsh');
  if (btn) btn.disabled = true;
  toast('正在导入 DSH 会话…', 120000);
  try {
    const resp = await fetch(
      `/api/sessions/import-dsh?t=${encodeURIComponent(TOKEN)}` +
      `&workspace_id=${encodeURIComponent(wsId)}` +
      `&name=${encodeURIComponent(file.name || '')}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/zip' },
        body: file,
      });
    let r = null;
    try { r = await resp.json(); } catch (e) { r = null; }
    if (!resp.ok || !r || !r.ok) {
      return toast('导入失败：' + ((r && r.error) || `HTTP ${resp.status}`), 8000);
    }
    SESSIONS = r.sessions || SESSIONS;
    WORKSPACES = r.workspaces || WORKSPACES;
    if (r.session && r.session.workspace_id) {
      CURRENT_AGENT_WORKSPACE = r.session.workspace_id;
    }
    mergeSessionList(SESSIONS);
    renderSessionLists();
    if (r.session && r.session.id) {
      await openSession('agent', r.session.id);
    }
    const stats = r.stats || {};
    let msg = `DSH 会话已导入：${stats.user_messages || 0} 条提问、` +
      `${stats.final_answers || 0} 条最终回答、${stats.images_total || 0} 张图片`;
    if (r.original_cwd && r.workspace && r.workspace.path &&
        r.original_cwd.replace(/[\\/]+$/, '').toLowerCase() !==
        String(r.workspace.path).replace(/[\\/]+$/, '').toLowerCase()) {
      msg += `；原工作区：${r.original_cwd}`;
    }
    toast(msg, 8000);
  } catch (e) {
    toast('导入失败：' + e.message, 8000);
  } finally {
    if (btn) btn.disabled = false;
    const input = $('#agentDshFile');
    if (input) input.value = '';
  }
}

async function renameWorkspace(w) {
  if (!w || w.id === DEFAULT_WORKSPACE_ID) {
    return toast('默认工作区不允许改名');
  }
  const title = await askText({
    title: '重命名工作区',
    message: '只修改显示名称，不会移动或重命名磁盘目录。',
    value: w.title || '',
    placeholder: '工作区名称',
    confirmText: '保存',
  });
  if (title == null) return;
  try {
    const r = await api('workspaces', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'rename', id: w.id, title: title.trim() }),
    });
    if (!r.ok) return toast(r.error || '改名失败');
    WORKSPACES = r.workspaces || WORKSPACES;
    renderSessionLists();
  } catch (e) {
    toast('改名失败');
  }
}

function confirmWorkspaceDelete(target) {
  const mask = $('#deleteWorkspaceModal');
  if (!mask || !target) return Promise.resolve(false);
  if (!mask.hidden) return Promise.resolve(false);
  const nameEl = $('#deleteWorkspaceName');
  const pathEl = $('#deleteWorkspacePath');
  const input = $('#deleteWorkspaceInput');
  const pathInput = $('#deleteWorkspacePathInput');
  const ok = $('#deleteWorkspaceOk');
  const cancel = $('#deleteWorkspaceCancel');
  nameEl.textContent = target.name;
  pathEl.textContent = target.path || '';
  input.value = '';
  pathInput.value = '';
  ok.disabled = true;
  mask.hidden = false;
  const normPath = value => String(value || '').trim()
    .replace(/[\\/]+/g, '\\').replace(/\\+$/, '').toLowerCase();
  let resolve;
  let done = false;
  const finish = value => {
    if (done) return;
    done = true;
    mask.hidden = true;
    input.oninput = null;
    pathInput.oninput = null;
    input.onkeydown = null;
    pathInput.onkeydown = null;
    mask.onclick = null;
    ok.onclick = null;
    cancel.onclick = null;
    resolve(value);
  };
  const promise = new Promise(r => { resolve = r; });
  const check = () => {
    ok.disabled = !(input.value.trim() === target.name &&
                    normPath(pathInput.value) === normPath(target.path));
  };
  const onKey = event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      finish(false);
    } else if (event.key === 'Enter' && !ok.disabled) {
      event.preventDefault();
      finish(true);
    }
  };
  input.oninput = check;
  pathInput.oninput = check;
  input.onkeydown = onKey;
  pathInput.onkeydown = onKey;
  mask.onclick = event => { if (event.target === mask) finish(false); };
  ok.onclick = () => { if (!ok.disabled) finish(true); };
  cancel.onclick = () => finish(false);
  setTimeout(() => input.focus(), 0);
  return promise;
}

async function deleteWorkspace(w) {
  if (!w || !w.id) return;
  if (w.id === DEFAULT_WORKSPACE_ID) {
    return toast('默认工作区不允许删除');
  }
  const pathName = String(w.path || '').split(/[\\/]/).filter(Boolean).pop() || '';
  const name = String(w.title || '').trim() || pathName || w.id;
  if (!(await confirmWorkspaceDelete({ name, path: w.path || '' }))) return;
  try {
    const r = await api('workspaces', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: 'delete', id: w.id, confirm_name: name,
        confirm_path: String(w.path || ''),
      }),
    });
    if (!r.ok) return toast(r.error || '删除工作区失败');
    WORKSPACES = r.workspaces || WORKSPACES;
    if (r.sessions) SESSIONS = r.sessions;
    const fallbackId = (r.default || {}).id || DEFAULT_WORKSPACE_ID;
    AGENT_STATES.forEach(state => {
      if (state.workspaceId === w.id) state.workspaceId = fallbackId;
    });
    if (CURRENT_AGENT_WORKSPACE === w.id) {
      CURRENT_AGENT_WORKSPACE = fallbackId;
      CURRENT_AGENT_SESSION = '';
      AGENT_COLLAPSED.delete(fallbackId);
      agentNewChat();
    }
    fillSessionSelect('agent');
    renderAgentWorkspaces();
    renderSessionLists();
    toast('工作区已删除，会话已移入默认工作区');
  } catch (e) {
    toast('删除工作区失败');
  }
}

async function renameSession(id) {
  const s = SESSIONS.find(x => x.id === id);
  if (!s) return;
  const title = await askText({
    title: '重命名会话',
    message: '给这个会话起一个容易识别的名字（最多 10 个字）。',
    value: s.title || '新会话',
    placeholder: '会话名称（最多 10 个字）',
    confirmText: '保存',
    maxlength: 10,
  });
  if (title == null) return;
  try {
    const r = await api('sessions/rename', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, title: title.trim() || '新会话' }),
    });
    if (!r.ok) return toast(r.error || '改名失败');
    const item = SESSIONS.find(x => x.id === id);
    if (item) item.title = r.session.title;
    const cur = id === CURRENT_CHAT_SESSION ? CURRENT_CHAT_SESSION : CURRENT_AGENT_SESSION;
    if (cur === id) $('#' + (s.kind || 'chat') + 'SessionTitle').textContent = r.session.title;
    fillSessionSelect('chat');
    fillSessionSelect('agent');
    renderSessionLists();
  } catch (e) {
    toast('改名失败');
  }
}

async function moveSession(s) {
  if (!s || s.kind !== 'agent') return;
  const options = WORKSPACES.map(w => ({
    value: w.id,
    label: (w.title || w.path || '工作区') + '  —  ' + (w.path || ''),
  }));
  if (!options.length) return toast('没有可用工作区');
  const wid = await askChoice({
    title: '更改会话工作区',
    message: '移动后，下一次 MCP 工具调用会使用新工作区的绝对路径。',
    options,
    value: s.workspace_id || CURRENT_AGENT_WORKSPACE,
    confirmText: '移动',
  });
  if (!wid || wid === s.workspace_id) return;
  try {
    const r = await api('sessions/move', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: s.id, workspace_id: wid }),
    });
    if (!r.ok) return toast(r.error || '移动会话失败');
    SESSIONS = r.sessions || SESSIONS;
    const item = SESSIONS.find(x => x.id === s.id);
    if (item) item.workspace_id = wid;
    AGENT_COLLAPSED.delete(wid);
    if (CURRENT_AGENT_SESSION === s.id) {
      CURRENT_AGENT_WORKSPACE = wid;
    }
    const movedState = AGENT_STATES.get(s.id);
    if (movedState) movedState.workspaceId = wid;
    renderSessionLists();
    toast('会话已移动');
  } catch (e) {
    toast('移动会话失败');
  }
}

function sessionDeleteTarget(session) {
  const title = String((session && session.title) || '新会话').trim() || '新会话';
  if (!session || session.kind !== 'agent') {
    return { workspace: '对话', name: title };
  }
  const wid = String(session.workspace_id || '');
  const ws = WORKSPACES.find(w => w.id === wid) || {};
  const workspace = String(ws.title || ws.path || wid || '未命名工作区').trim()
                    || '未命名工作区';
  return { workspace, name: title };
}

function confirmSessionDelete(target) {
  const mask = $('#deleteSessionModal');
  if (!mask || !target) return Promise.resolve(false);
  if (!mask.hidden) return Promise.resolve(false);
  const wsName = $('#deleteSessionWorkspaceName');
  const sessionName = $('#deleteSessionName');
  const wsInput = $('#deleteSessionWorkspaceInput');
  const nameInput = $('#deleteSessionNameInput');
  const ok = $('#deleteSessionOk');
  const cancel = $('#deleteSessionCancel');
  wsName.textContent = target.workspace;
  sessionName.textContent = target.name;
  wsInput.value = '';
  nameInput.value = '';
  ok.disabled = true;
  mask.hidden = false;
  const check = () => {
    ok.disabled = !(wsInput.value.trim() === target.workspace &&
                    nameInput.value.trim() === target.name);
  };
  const onKey = event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      finish(false);
    } else if (event.key === 'Enter') {
      if (!ok.disabled) {
        event.preventDefault();
        finish(true);
      }
    }
  };
  let done = false;
  const finish = value => {
    if (done) return;
    done = true;
    mask.hidden = true;
    wsInput.oninput = null;
    nameInput.oninput = null;
    wsInput.onkeydown = null;
    nameInput.onkeydown = null;
    mask.onclick = null;
    ok.onclick = null;
    cancel.onclick = null;
    resolve(value);
  };
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  wsInput.oninput = check;
  nameInput.oninput = check;
  wsInput.onkeydown = onKey;
  nameInput.onkeydown = onKey;
  mask.onclick = event => { if (event.target === mask) finish(false); };
  ok.onclick = () => { if (!ok.disabled) finish(true); };
  cancel.onclick = () => finish(false);
  setTimeout(() => wsInput.focus(), 0);
  return promise;
}

async function deleteSession(id) {
  if (!id) return;
  const session = SESSIONS.find(s => s.id === id);
  if (!session) return toast('会话不存在或已被删除');
  const target = sessionDeleteTarget(session);
  if (!(await confirmSessionDelete(target))) return;
  const runState = AGENT_STATES.get(id);
  const chatState = CHAT_STATES.get(id);
  try {
    localStorage.removeItem(composerDraftKey('chat', id));
    localStorage.removeItem(composerDraftKey('agent', id));
  } catch (e) {}
  composerForgetDraftSession('chat', id);
  composerForgetDraftSession('agent', id);
  // 先中止正在生成的轮次，但不提前删除前端状态；后端确认删除成功后再清理。
  if (runState && runState.abort) runState.abort.abort();
  if (chatState && chatState.abort) chatState.abort.abort();
  try {
    const r = await api('sessions/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        id,
        confirm_workspace: target.workspace,
        confirm_name: target.name,
      }),
    });
    if (!r.ok) return toast('删除失败：' + (r.error || '确认信息不正确'));
    if (runState) {
      runState.deleted = true;
      AGENT_STATES.delete(id);
    }
    if (chatState) {
      chatState.deleted = true;
      CHAT_STATES.delete(id);
    }
    SESSIONS = r.sessions || SESSIONS.filter(s => s.id !== id);
    const wasChat = CURRENT_CHAT_SESSION === id;
    const wasAgent = CURRENT_AGENT_SESSION === id;
    if (wasChat) {
      CURRENT_CHAT_SESSION = '';
      $('#chatSessionTitle').textContent = '';
    }
    if (wasAgent) {
      CURRENT_AGENT_SESSION = '';
      $('#agentSessionTitle').textContent = '';
    }
    fillSessionSelect('chat');
    fillSessionSelect('agent');
    renderSessionLists();
    if (wasChat) newChatSession();
    if (wasAgent) agentNewChat();
    toast('会话已永久删除');
  } catch (e) {
    toast('删除失败');
  }
}

async function saveCurrentSession(kind) {
  if (SESSION_LOADING) return;
  const history = kind === 'chat' ? HISTORY : AGENT_HISTORY;
  if (!history.length) return;
  const id = kind === 'chat' ? CURRENT_CHAT_SESSION : CURRENT_AGENT_SESSION;
  let mcpFields = {};
  if (kind === 'agent') {
    const state = AGENT_STATES.get(CURRENT_AGENT_SESSION);
    const enabledServers = state ? agentMcpEnabledServers(state) : [];
    const mcpTools = {};
    if (state) {
      const mcp = agentEnsureMcpState(state);
      Object.keys(mcp).forEach(sid => {
        const entry = mcp[sid] || {};
        if (entry.initialized || (entry.tools || []).length) {
          mcpTools[sid] = (entry.tools || []).slice();
        }
      });
    }
    mcpFields = {
      server: enabledServers[0] || '',
      tools: state ? agentSelectedTools(state) : [],
      mcp_servers: enabledServers,
      mcp_tools: mcpTools,
      local_tools: state ? agentSelectedLocalTools(state) : [],
    };
  }
  const body = {
    id,
    kind,
    workspace_id: kind === 'agent' ? CURRENT_AGENT_WORKSPACE : '',
    history,
    config: kind === 'chat' ? $('#chatConfig').value : '',
    model: kind === 'agent' ? $('#agentModel').value : '',
    ...mcpFields,
    mcp_enabled: kind === 'agent'
      ? !!((AGENT_STATES.get(CURRENT_AGENT_SESSION) || {}).mcpEnabled !== false) : false,
    thinking: kind === 'agent' ? ($('#agentThinking') || {}).value || 'default'
                               : ($('#chatThinking') || {}).value || 'default',
  };
  try {
    const r = await api('sessions', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok || !r.session) return;
    if (kind === 'chat') CURRENT_CHAT_SESSION = r.session.id;
    else {
      CURRENT_AGENT_SESSION = r.session.id;
      if (r.session.workspace_id) CURRENT_AGENT_WORKSPACE = r.session.workspace_id;
    }
    SESSIONS = r.sessions || SESSIONS;
    WORKSPACES = r.workspaces || WORKSPACES;
    fillSessionSelect(kind, r.session.id);
    $('#' + kind + 'SessionTitle').textContent = r.session.title || '';
    renderSessionLists();
  } catch (e) {
    /* 会话保存失败不阻塞对话 */
  }
}

async function deleteCurrentSession(kind) {
  const id = kind === 'chat' ? CURRENT_CHAT_SESSION : CURRENT_AGENT_SESSION;
  if (!id) return toast('当前会话还没有保存');
  await deleteSession(id);
}

function newChatSession() {
  composerFlush('chat');
  exitComposerFullscreen('chat');
  const draftId = CURRENT_CHAT_SESSION ? '' : composerRestoreDraftSessionId('chat');
  const state = chatEnsureState(draftId || newSessionId());
  state.loaded = true;
  state.title = '';
  state.history = [];
  state.contextData = null;
  state.usage = null;
  state.sessionUsage = null;
  state.abort = null;
  state.running = false;
  state.starting = false;
  state.images = [];
  state.files = [];
  state.config = $('#chatConfig').value;
  state.thinking = ($('#chatThinking') && $('#chatThinking').value) || 'default';
  state.root = el('div', 'chat-view');
  state.root.innerHTML = '<div class="empty">选择对话模型后开始对话</div>';
  CURRENT_CHAT_SESSION = state.id;
  chatAttachState(state);
  chatSyncState(state);
  fillSessionSelect('chat', '');
  $('#chatSessionTitle').textContent = '';
  renderImagePreviews('chat');
  renderFileChips('chat');
  composerActivate('chat', state);
  renderChatSessions();
  chatRefreshControls(state);
  updateChatContextMeter();
  renderConversationRail('chat');
  scrollConversationToBottom('chat');
}

function modelHasImages(kind) {
  if (kind === 'chat') {
    const c = CHAT_CONFIGS.find(x => x.name === $('#chatConfig').value) || {};
    return (c.input_modalities || ['text']).includes('image');
  }
  const m = AGENT_MODELS.find(x => x.name === $('#agentModel').value) || {};
  return (m.input_modalities || ['text']).includes('image');
}

function imageDraft(kind, create = false) {
  const state = kind === 'chat'
    ? CHAT_STATES.get(CURRENT_CHAT_SESSION)
    : AGENT_STATES.get(CURRENT_AGENT_SESSION);
  if (state) {
    if (!Array.isArray(state.images)) state.images = [];
    return state.images;
  }
  if (create) {
    if (!CURRENT_CHAT_SESSION && kind === 'chat') CURRENT_CHAT_SESSION = newSessionId();
    if (!CURRENT_AGENT_SESSION && kind === 'agent') CURRENT_AGENT_SESSION = newSessionId();
    const st = kind === 'chat'
      ? chatEnsureState(CURRENT_CHAT_SESSION)
      : agentEnsureState(CURRENT_AGENT_SESSION);
    st.loaded = true;
    st.images = [];
    return st.images;
  }
  return kind === 'chat' ? CHAT_IMAGES : AGENT_IMAGES;
}

function composerSessionId(kind) {
  let id = kind === 'chat' ? CURRENT_CHAT_SESSION : CURRENT_AGENT_SESSION;
  if (!id) {
    id = newSessionId();
    if (kind === 'chat') CURRENT_CHAT_SESSION = id;
    else CURRENT_AGENT_SESSION = id;
  }
  return id;
}

function fileState(kind, create = false) {
  const id = kind === 'chat' ? CURRENT_CHAT_SESSION : CURRENT_AGENT_SESSION;
  let state = id ? (kind === 'chat' ? CHAT_STATES.get(id) : AGENT_STATES.get(id)) : null;
  if (!state && create) {
    state = kind === 'chat'
      ? chatEnsureState(composerSessionId('chat'))
      : agentEnsureState(composerSessionId('agent'));
    state.loaded = true;
  }
  if (state && !Array.isArray(state.files)) state.files = [];
  return state;
}

function fileDraft(kind, create = false) {
  const state = fileState(kind, create);
  return state ? state.files : [];
}

function clearFiles(kind) {
  const files = fileDraft(kind);
  files.length = 0;
  renderFileChips(kind);
}

function renderFileChips(kind) {
  const box = $('#' + kind + 'Files');
  if (!box) return;
  const files = fileDraft(kind);
  box.innerHTML = '';
  files.forEach((file, i) => {
    const chip = el('div', 'filechip');
    chip.appendChild(el('span', 'fname', file.name || '附件'));
    const path = el('span', 'fpath', file.path || '');
    path.title = file.path || '';
    chip.appendChild(path);
    const del = el('button', '', '×');
    del.type = 'button';
    del.title = '移除附件';
    del.onclick = () => {
      files.splice(i, 1);
      renderFileChips(kind);
      renderComposerPrimary(kind);
    };
    chip.appendChild(del);
    box.appendChild(chip);
  });
}

// 浏览器不能提供普通文件的原始绝对路径，只能先缓存到 .cache 再追加缓存路径。
async function addTextFiles(kind, files) {
  const list = [...(files || [])].filter(Boolean);
  if (!list.length) return;
  const accepted = [];
  list.forEach(file => {
    const name = file.name || '';
    if (!/\.(txt|md)$/i.test(name)) {
      toast('只支持 .txt / .md 文本文件：' + name);
      return;
    }
    if (file.size > 1024 * 1024) {
      toast('文本文件不能超过 1MB：' + name);
      return;
    }
    accepted.push(file);
  });
  if (!accepted.length) return;
  const targetState = fileState(kind, true);
  const draft = targetState.files;
  const sid = targetState.id;
  const bump = delta => {
    targetState.filePending = Math.max(0,
      (targetState.filePending || 0) + delta);
  };
  bump(accepted.length);
  if (composerState(kind) === targetState) renderComposerPrimary(kind);
  for (const file of accepted) {
    try {
      const content = await file.text();
      const r = await api('attachments', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sid, name: file.name, content }),
      });
      if (!r.ok) {
        toast(r.error || '文件缓存失败：' + file.name);
        continue;
      }
      draft.push({ name: r.name || file.name, path: r.path || '', size: r.size || 0 });
    } catch (e) {
      toast('文件读取失败：' + file.name);
    } finally {
      bump(-1);
      // 异步返回时可能已切到别的会话；只更新发起附件的会话 DOM。
      if (composerState(kind) === targetState) {
        renderFileChips(kind);
        renderComposerPrimary(kind);
      }
    }
  }
}

function filePending(kind) {
  const state = composerState(kind);
  if (state && typeof state.filePending === 'number') return state.filePending;
  return FILE_PENDING[kind] || 0;
}

function attachmentLines(kind) {
  return fileDraft(kind).filter(f => f.path)
    .map(f => `[附件] ${f.path}`);
}

function userMessageContent(text, kind) {
  let full = String(text || '');
  const lines = attachmentLines(kind);
  if (lines.length) {
    full = full ? `${full}\n\n${lines.join('\n')}` : lines.join('\n');
  }
  const images = imageDraft(kind);
  if (!images.length) return full;
  const content = [];
  if (full) content.push({ type: 'text', text: full });
  images.forEach(url => content.push({ type: 'image_url',
                                       image_url: { url } }));
  return content;
}

function renderImagePreviews(kind) {
  const box = $('#' + kind + 'Images');
  const images = imageDraft(kind);
  box.innerHTML = '';
  images.forEach((url, i) => {
    const thumb = el('div', 'imgthumb');
    const img = el('img');
    img.src = url;
    img.alt = '待发送图片';
    img.title = '点击查看大图';
    thumb.appendChild(img);
    const del = el('button', '', '×');
    del.type = 'button';
    del.title = '移除图片';
    del.onclick = () => {
      images.splice(i, 1);
      renderImagePreviews(kind);
    };
    thumb.appendChild(del);
    box.appendChild(thumb);
  });
  renderComposerPrimary(kind);
}

function imagePending(kind) {
  const state = composerState(kind);
  if (state && typeof state.imagePending === 'number') return state.imagePending;
  return IMAGE_PENDING[kind] || 0;
}

function addImages(kind, files) {
  if (!modelHasImages(kind)) {
    toast('当前模型未声明图片输入');
    return;
  }
  let targetState = composerState(kind);
  const images = imageDraft(kind, true);
  if (!targetState) targetState = composerState(kind);
  if (!targetState) return;
  const incoming = [...(files || [])].filter(
    file => file && file.type && file.type.startsWith('image/'));
  if (!incoming.length) return;
  const remaining = Math.max(0, 4 - images.length);
  if (incoming.length > remaining) {
    toast(remaining > 0 ? '最多只能添加 4 张图片' : '已经有 4 张待发送图片');
  }
  const accepted = incoming.slice(0, remaining);
  if (!accepted.length) return;
  const batch = new Array(accepted.length);
  let left = accepted.length;
  const bump = delta => {
    targetState.imagePending = Math.max(0,
      (targetState.imagePending || 0) + delta);
  };
  bump(accepted.length);
  if (composerState(kind) === targetState) renderComposerPrimary(kind);
  const finish = () => {
    if (left > 0) return;
    const valid = batch.filter(Boolean);
    if (valid.length) images.push(...valid);
    if (composerState(kind) === targetState) renderImagePreviews(kind);
  };
  accepted.forEach((file, index) => {
    if (file.size > 6 * 1024 * 1024) {
      toast('图片不能超过 6MB');
      left -= 1;
      bump(-1);
      finish();
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      batch[index] = String(reader.result || '');
      left -= 1;
      bump(-1);
      finish();
    };
    reader.onerror = () => {
      left -= 1;
      bump(-1);
      finish();
    };
    reader.readAsDataURL(file);
  });
}

function clipboardFiles(dt) {
  const files = [];
  if (!dt) return files;
  for (const item of dt.items || []) {
    if (item.kind !== 'file') continue;
    const file = item.getAsFile();
    if (file) files.push(file);
  }
  if (!files.length) {
    for (const file of dt.files || []) files.push(file);
  }
  return files;
}

function handleComposerPaste(kind, event) {
  const dt = event.clipboardData;
  if (!dt) return;
  // 生成的会话也允许粘贴附件：附件先进入当前草稿，发送/排队/插话时
  // 继续走 userMessageContent() 的附件链路；发送按钮的 pending 校验会
  // 阻止“附件还没读完就发送”。不再用 busy 直接拦截粘贴。
  const files = clipboardFiles(dt);
  const images = files.filter(f => f.type && f.type.startsWith('image/'));
  const texts = files.filter(f => /\.(txt|md)$/i.test(f.name || ''));
  if (images.length) {
    const hasText = [...(dt.items || [])].some(
      item => item.kind === 'string' && item.type === 'text/plain');
    if (!hasText) event.preventDefault();
    addImages(kind, images);
  }
  if (texts.length) {
    event.preventDefault();
    addTextFiles(kind, texts);
  }
}

function clearImages(kind) {
  const images = imageDraft(kind);
  images.length = 0;
  renderImagePreviews(kind);
}

