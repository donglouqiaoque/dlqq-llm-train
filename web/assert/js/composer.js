/* ---------------- 输入区控件：主按钮 / 浮层 / 模型菜单 / MCP / ＋菜单 ---------------- */
let ACTIVE_POP = null;
let ACTIVE_POP_ANCHOR = null;

function popOutside(event) {
  if (!ACTIVE_POP) return;
  if (ACTIVE_POP.contains(event.target)) return;
  if (ACTIVE_POP_ANCHOR && ACTIVE_POP_ANCHOR.contains(event.target)) return;
  closePopover();
}

function popEsc(event) {
  if (event.key !== 'Escape') return;
  event.preventDefault();
  closePopover(true);
}

function closePopover(restoreFocus) {
  if (!ACTIVE_POP) return;
  const node = ACTIVE_POP;
  const anchor = ACTIVE_POP_ANCHOR;
  ACTIVE_POP = null;
  ACTIVE_POP_ANCHOR = null;
  document.removeEventListener('mousedown', popOutside, true);
  document.removeEventListener('keydown', popEsc, true);
  // MCP/工具全屏面板是常驻节点，只隐藏；＋/模型菜单是临时节点，直接移除。
  if (node.id === 'agentMcpPop') node.hidden = true;
  else node.remove();
  if (node.id === 'agentMcpPop') {
    document.body.classList.remove('tool-fullscreen-open');
  }
  if (restoreFocus && anchor && anchor.isConnected) anchor.focus();
}

function openPopover(anchor, node) {
  if (!anchor || !node) return;
  closePopover();
  if (!node.isConnected) document.body.appendChild(node);
  node.hidden = false;
  node.style.visibility = 'hidden';
  if (node.classList.contains('tool-fullscreen')) {
    // 工具列表使用全屏面板，不再跟随输入区按钮定位。
    node.style.left = '';
    node.style.top = '';
    node.style.visibility = '';
    node.scrollTop = 0;
    const panel = node.querySelector('.tool-panel');
    if (panel) panel.scrollTop = 0;
    document.body.classList.add('tool-fullscreen-open');
  } else {
    const r = anchor.getBoundingClientRect();
    const w = node.offsetWidth;
    const h = node.offsetHeight;
    const left = Math.max(12, Math.min(window.innerWidth - w - 12, r.left));
    let top = r.top - h - 8;
    if (top < 12) top = r.bottom + 8;
    node.style.left = left + 'px';
    node.style.top = Math.max(12, Math.min(window.innerHeight - h - 12, top)) + 'px';
    node.style.visibility = '';
  }
  ACTIVE_POP = node;
  ACTIVE_POP_ANCHOR = anchor;
  setTimeout(() => {
    document.addEventListener('mousedown', popOutside, true);
    document.addEventListener('keydown', popEsc, true);
  }, 0);
}

function composerState(kind) {
  return kind === 'chat' ? CHAT_STATES.get(CURRENT_CHAT_SESSION)
                         : AGENT_STATES.get(CURRENT_AGENT_SESSION);
}

function composerRunning(kind) {
  const state = composerState(kind);
  if (state && (state.running || state.starting || state.backgroundRunning)) return true;
  return kind === 'chat' && !!chatAbort;
}

function composerHasContent(kind) {
  const input = $(kind === 'chat' ? '#chatInput' : '#agentInput');
  return !!((input && input.value.trim()) ||
            imageDraft(kind).length || fileDraft(kind).length);
}

function composerModelReady(kind) {
  return kind === 'chat' ? !!$('#chatConfig').value : !!$('#agentModel').value;
}

function composerEnvReady(kind) {
  if (kind !== 'chat') return true;
  const c = selectedChatConfig($('#chatConfig').value);
  if (c && ['ollama', 'openai', 'cli'].includes(c.backend)) return true;
  if (!ENV_DETECTED || !PY.chat.info) return true;
  return pyPass(PY.chat.info, false);
}

function composerPendingTotal(kind) {
  return imagePending(kind) + filePending(kind);
}

var COMPOSER_FULLSCREEN = null;

function composerInput(kind) {
  return $(kind === 'chat' ? '#chatInput' : '#agentInput');
}

function composerBox(kind) {
  const input = composerInput(kind);
  return input ? input.closest('.composer') : null;
}

function composerFullscreenButton(kind) {
  return $(kind === 'chat'
    ? '#chatComposerFullscreen' : '#agentComposerFullscreen');
}

function composerAutoGrow(kind) {
  const input = composerInput(kind);
  if (!input) return;
  if (COMPOSER_FULLSCREEN && COMPOSER_FULLSCREEN.kind === kind) return;
  // 空闲时至少留 3 行，避免空输入框缩成一条细线；内容多了再自动长高。
  const minHeight = 68;
  input.style.height = 'auto';
  input.style.height = Math.min(Math.max(input.scrollHeight, minHeight), 150) + 'px';
}

function syncComposerFullscreenButton(kind) {
  const btn = composerFullscreenButton(kind);
  if (!btn) return;
  const active = !!(COMPOSER_FULLSCREEN && COMPOSER_FULLSCREEN.kind === kind);
  btn.setAttribute('aria-expanded', active ? 'true' : 'false');
  btn.title = active ? '退出全屏（Esc）' : '全屏输入（Esc 退出）';
  btn.textContent = active ? '⤡' : '⛶';
}

function enterComposerFullscreen(kind) {
  const input = composerInput(kind);
  const box = composerBox(kind);
  if (!input || !box || COMPOSER_FULLSCREEN) return;
  COMPOSER_FULLSCREEN = {
    kind,
    height: input.style.height,
    start: input.selectionStart,
    end: input.selectionEnd,
    scrollTop: input.scrollTop,
    boxScrollTop: box.scrollTop,
  };
  const saved = COMPOSER_FULLSCREEN;
  input.style.height = '';
  box.classList.add('fullscreen');
  document.body.classList.add('composer-fullscreen');
  syncComposerFullscreenButton(kind);
  setTimeout(() => {
    if (COMPOSER_FULLSCREEN !== saved) return;
    input.focus();
    try {
      input.setSelectionRange(saved.start, saved.end);
    } catch (e) {}
  }, 0);
}

function exitComposerFullscreen(kind) {
  if (!COMPOSER_FULLSCREEN) return;
  if (kind && COMPOSER_FULLSCREEN.kind !== kind) return;
  const saved = COMPOSER_FULLSCREEN;
  COMPOSER_FULLSCREEN = null;
  const input = composerInput(saved.kind);
  const box = composerBox(saved.kind);
  if (box) {
    box.classList.remove('fullscreen');
    box.scrollTop = saved.boxScrollTop || 0;
  }
  document.body.classList.remove('composer-fullscreen');
  if (input) {
    input.style.height = saved.height || 'auto';
    if (!saved.height) composerAutoGrow(saved.kind);
    input.focus();
    try { input.setSelectionRange(saved.start, saved.end); } catch (e) {}
    input.scrollTop = saved.scrollTop || 0;
  }
  syncComposerFullscreenButton(saved.kind);
}

function toggleComposerFullscreen(kind) {
  if (COMPOSER_FULLSCREEN && COMPOSER_FULLSCREEN.kind === kind) {
    exitComposerFullscreen(kind);
  } else {
    exitComposerFullscreen();
    enterComposerFullscreen(kind);
  }
}

function composerFullscreenEsc(event) {
  if (event.key !== 'Escape' || !COMPOSER_FULLSCREEN) return;
  if (event.isComposing || event.keyCode === 229) return;
  if (event.defaultPrevented) return;
  const viewer = $('#imageViewer');
  if (viewer && !viewer.hidden) return;
  if (document.querySelector('.modal-mask:not([hidden])')) return;
  if (ACTIVE_POP) return;
  event.preventDefault();
  exitComposerFullscreen();
}

/* ---------------- 会话级草稿：文本/光标/滚动 ---------------- */
function composerDraftKey(kind, id) {
  return `dlqq-${kind}-draft.${id}`;
}

function composerDraftSessionKey(kind) {
  return `dlqq-last-${kind}-draft-session`;
}

function composerRememberDraftSession(kind, state) {
  if (!state || !state.id) return;
  const hasDraft = !!state.draftText ||
    (Array.isArray(state.files) && state.files.length > 0);
  if (!hasDraft) return;
  try { localStorage.setItem(composerDraftSessionKey(kind), state.id); } catch (e) {}
}

function composerForgetDraftSession(kind, id) {
  try {
    if (!id || localStorage.getItem(composerDraftSessionKey(kind)) === id) {
      localStorage.removeItem(composerDraftSessionKey(kind));
    }
  } catch (e) {}
}

function composerRestoreDraftSessionId(kind) {
  try {
    const id = localStorage.getItem(composerDraftSessionKey(kind)) || '';
    if (!id) return '';
    // 已保存的会话走正常会话恢复；只有尚未落盘的草稿会话才用指针恢复。
    if ((SESSIONS || []).some(session => session.id === id)) return '';
    if (!localStorage.getItem(composerDraftKey(kind, id))) return '';
    return id;
  } catch (e) {
    return '';
  }
}

function composerReadStoredDraft(kind, id) {
  if (!id) return null;
  try {
    const raw = localStorage.getItem(composerDraftKey(kind, id));
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (typeof data.text !== 'string') return null;
    return {
      text: data.text,
      files: Array.isArray(data.files)
        ? data.files.filter(f => f && f.path).map(f => ({
            name: String(f.name || '附件'),
            path: String(f.path),
            size: Number(f.size) || 0,
          }))
        : [],
    };
  } catch (e) {
    return null;
  }
}

function composerSaveStoredDraft(kind, id, text, files) {
  if (!id) return;
  const safeFiles = Array.isArray(files)
    ? files.filter(f => f && f.path).map(f => ({
        name: String(f.name || '附件'),
        path: String(f.path),
        size: Number(f.size) || 0,
      }))
    : [];
  try {
    if (!text && !safeFiles.length) {
      localStorage.removeItem(composerDraftKey(kind, id));
    } else {
      localStorage.setItem(composerDraftKey(kind, id), JSON.stringify({
        version: 1, text: text || '', files: safeFiles,
        updatedAt: Date.now(),
      }));
    }
  } catch (e) {}
}

function composerFlush(kind) {
  const state = composerState(kind);
  const input = composerInput(kind);
  if (!state || !input) return;
  state.draftText = input.value;
  state.draftCaretStart = input.selectionStart || 0;
  state.draftCaretEnd = input.selectionEnd || 0;
  state.draftScrollTop = input.scrollTop || 0;
  composerSaveStoredDraft(kind, state.id, state.draftText, state.files);
  composerRememberDraftSession(kind, state);
}

async function composerValidateRestoredFiles(kind, state) {
  const files = (state.files || []).filter(f => f && f.path);
  if (!files.length) return;
  try {
    const r = await api('attachments/check', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: files.map(f => f.path) }),
    });
    const valid = new Set((r.items || [])
      .filter(item => item && item.ok).map(item => item.path));
    const before = state.files.length;
    state.files = state.files.filter(f => !f.path || valid.has(f.path));
    if (state.files.length !== before) {
      if (composerState(kind) === state) {
        renderFileChips(kind);
        renderComposerPrimary(kind);
      }
      toast('部分恢复的附件已不存在，已从草稿中移除');
    }
  } catch (e) {}
}

function composerActivate(kind, state) {
  if (!state) return;
  const input = composerInput(kind);
  if (!input) return;
  if (!state._draftLoaded) {
    state._draftLoaded = true;
    const saved = composerReadStoredDraft(kind, state.id);
    if (saved) {
      if (!state.draftText) state.draftText = saved.text;
      if (!state.files || !state.files.length) {
        state.files = saved.files.slice();
        if (state.files.length) composerValidateRestoredFiles(kind, state);
      }
    }
  }
  input.value = state.draftText || '';
  input.scrollTop = state.draftScrollTop || 0;
  try {
    input.setSelectionRange(state.draftCaretStart || 0,
                            state.draftCaretEnd || 0);
  } catch (e) {}
  composerAutoGrow(kind);
  renderImagePreviews(kind);
  renderFileChips(kind);
  renderComposerPrimary(kind);
}

function composerNoteInput(kind) {
  const state = composerState(kind);
  const input = composerInput(kind);
  if (!state || !input) return;
  state.draftText = input.value;
  state.draftCaretStart = input.selectionStart || 0;
  state.draftCaretEnd = input.selectionEnd || 0;
  state.draftScrollTop = input.scrollTop || 0;
  clearTimeout(state._draftTimer);
  state._draftTimer = setTimeout(() => {
    if (composerState(kind) === state) {
      composerSaveStoredDraft(kind, state.id, state.draftText, state.files);
      composerRememberDraftSession(kind, state);
    }
  }, 200);
}

function composerClearDraft(kind, state) {
  if (!state) return;
  state.draftText = '';
  state.draftCaretStart = 0;
  state.draftCaretEnd = 0;
  state.draftScrollTop = 0;
  clearTimeout(state._draftTimer);
  composerSaveStoredDraft(kind, state.id, '');
  composerForgetDraftSession(kind, state.id);
}

function composerClearForState(kind, state) {
  if (!state) return;
  if (Array.isArray(state.images)) state.images.length = 0;
  if (Array.isArray(state.files)) state.files.length = 0;
  composerClearDraft(kind, state);
  const input = composerInput(kind);
  if (input && composerState(kind) === state) {
    input.value = '';
    input.style.height = 'auto';
  }
  if (composerState(kind) === state) {
    renderImagePreviews(kind);
    renderFileChips(kind);
    renderComposerPrimary(kind);
  }
}

// 同一个位置两态：空闲显示 ↑（发送），生成中显示 ■（停止）。
function renderComposerPrimary(kind) {
  const btn = $(kind === 'chat' ? '#btnSend' : '#btnAgentSend');
  if (!btn) return;
  const state = composerState(kind);
  if (kind === 'agent') {
    const busy = composerRunning('agent');
    const has = composerHasContent('agent');
    const pending = composerPendingTotal('agent') > 0;
    const ready = composerModelReady('agent') && composerEnvReady('agent');
    [$('#btnAgentQueue'), $('#btnAgentSteer')].forEach((action, index) => {
      if (!action) return;
      action.hidden = !busy;
      action.disabled = !busy || !has || pending || !ready;
      action.title = index === 0
        ? '排队发送（Enter；当前轮次结束后自动发送）'
        : '插话发送（Ctrl+Enter；在当前步骤边界注入）';
    });
  }
  // 提交前的准备阶段（例如本地模型检测环境）还没有 AbortController，显示加载而不是停止。
  if (state && state.starting && !state.running && !state.abort) {
    btn.classList.remove('stop');
    btn.classList.add('primary');
    btn.textContent = '…';
    btn.title = '正在开始…';
    btn.disabled = true;
    return;
  }
  btn.classList.remove('stop');
  if (composerRunning(kind)) {
    btn.textContent = '■';
    btn.title = kind === 'agent'
      ? '停止生成（输入框 Enter 排队，Ctrl+Enter 插话）' : '停止生成';
    btn.disabled = false;
    btn.classList.remove('primary');
    btn.classList.add('stop');
    return;
  }
  btn.classList.add('primary');
  if (composerPendingTotal(kind) > 0) {
    btn.textContent = '…';
    btn.title = '正在读取图片或文件';
    btn.disabled = true;
    return;
  }
  btn.textContent = '↑';
  btn.title = '发送';
  btn.disabled = !composerHasContent(kind) || !composerModelReady(kind) ||
                 !composerEnvReady(kind);
}

function composerPrimaryAction(kind) {
  const state = composerState(kind);
  if (state && (state.running || state.starting || state.backgroundRunning)) {
    // 客户端断开 SSE 不再等同于停止；显式停止必须通知后端取消运行中的轮次。
    if (kind === 'agent' && state.id) {
      // 先向后端要回尚未 claim 的插话并转为排队，再 abort 本地 SSE。
      agentStopTurn(state);
      if (state.backgroundRunning && !state.abort) {
        state.status = '正在停止后台任务…';
        toast('正在停止后台任务…');
        return;
      }
    }
    if (state.abort) state.abort.abort();
    else if (kind === 'chat' && chatAbort) chatAbort.abort();
    else if (kind === 'agent' && AGENT_ABORT) AGENT_ABORT.abort();
    return;
  }
  if (composerPendingTotal(kind) > 0) return;
  if (kind === 'chat') send();
  else agentSend();
}

function thinkingSelect(kind) {
  return kind === 'chat' ? $('#chatThinking') : $('#agentThinking');
}

function updateModelButton(kind) {
  const btn = $(kind === 'chat' ? '#btnChatModel' : '#btnAgentModel');
  if (!btn) return;
  const sel = kind === 'chat' ? $('#chatConfig') : $('#agentModel');
  setModelButtonLabel(btn, sel, thinkingSelect(kind));
}

function setModelButtonLabel(btn, sel, think) {
  const opt = sel && sel.selectedOptions && sel.selectedOptions[0];
  let label = opt ? opt.textContent.trim() : '选择模型';
  if (!sel || !sel.value) label = '选择模型';
  // 关闭仍沿用旧行为不在按钮上占位；Default 要显示，表示当前不传思考参数。
  const level = think && think.value && think.value !== 'off'
    ? ' · ' + thinkingLabel(think.value) : '';
  btn.textContent = label + level + ' ▾';
  btn.title = label + (level ? '（推理等级' + level.replace(' · ', '') + '）' : '');
}

function openModelMenu(kind) {
  const anchor = $(kind === 'chat' ? '#btnChatModel' : '#btnAgentModel');
  const sel = kind === 'chat' ? $('#chatConfig') : $('#agentModel');
  const think = thinkingSelect(kind);
  if (!anchor || !sel) return;
  showModelChoices(anchor, sel, think, value => {
    sel.value = value;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const state = composerState(kind);
    if (state) {
      if (kind === 'chat') state.config = value;
      else state.model = value;
    }
    updateModelButton(kind);
    closePopover();
    openModelMenu(kind);
  }, value => {
    think.value = value;
    const state = composerState(kind);
    if (state) state.thinking = value;
    if (kind === 'chat') {
      if (state) chatSyncState(state);
      updateChatContextMeter();
    } else {
      if (state) agentSyncState(state);
      updateAgentContextMeter();
    }
    updateModelButton(kind);
    if (state && state.history && state.history.length) {
      if (kind === 'chat') saveChatState(state);
      else saveAgentState(state);
    }
    closePopover(true);
  });
}

function showModelChoices(anchor, sel, think, chooseModel, chooseLevel) {
  const pop = el('div', 'popmenu model-choices');
  pop.appendChild(el('div', 'pophead', '模型'));
  const options = [...sel.options].filter(o => o.value && !o.disabled);
  if (!options.length) {
    pop.appendChild(el('div', 'popempty', '没有可用模型'));
  } else {
    const items = [];
    let search = null;
    if (options.length > 8) {
      search = document.createElement('input');
      search.type = 'search';
      search.className = 'popsearch';
      search.placeholder = '搜索模型';
      pop.appendChild(search);
    }
    options.forEach(opt => {
      const item = el('button', 'popitem' + (opt.value === sel.value ? ' on' : ''));
      item.type = 'button';
      item.appendChild(el('span', '', opt.textContent.trim()));
      if (opt.value === sel.value) item.appendChild(el('span', 'tag', '当前'));
      item.onclick = () => chooseModel(opt.value);
      items.push(item);
      pop.appendChild(item);
    });
    if (search) {
      search.oninput = () => {
        const q = search.value.trim().toLowerCase();
        items.forEach(item => {
          item.style.display = !q ||
            item.textContent.toLowerCase().includes(q) ? '' : 'none';
        });
      };
    }
  }
  if (think && think.options.length) {
    pop.appendChild(el('div', 'popsep'));
    pop.appendChild(el('div', 'pophead', '推理等级'));
    [...think.options].forEach(opt => {
      const item = el('button', 'popitem' + (opt.value === think.value ? ' on' : ''));
      item.type = 'button';
      item.appendChild(el('span', '', opt.textContent.trim()));
      if (opt.value === think.value) item.appendChild(el('span', 'tag', '当前'));
      item.onclick = () => chooseLevel(opt.value);
      pop.appendChild(item);
    });
  }
  openPopover(anchor, pop);
}

function agentServerMeta(serverId) {
  return AGENT_SERVERS.find(s => s.id === serverId) || { id: serverId, name: serverId };
}

// 每个会话保存一份 { serverId: { enabled, tools, initialized } }；每台服务器独立开关。
function agentEnsureMcpState(state) {
  if (!state) return {};
  if (!state.mcpServers || typeof state.mcpServers !== 'object') state.mcpServers = {};
  const known = new Set(AGENT_SERVERS.map(s => s.id));
  if (known.size) {
    Object.keys(state.mcpServers).forEach(sid => {
      if (!known.has(sid)) delete state.mcpServers[sid];
    });
  }
  if (!state.mcpInitialized) {
    if (!AGENT_SERVERS.length) return state.mcpServers;
    state.mcpInitialized = true;
    const legacyServer = state.server || '';
    if (legacyServer && known.has(legacyServer)) {
      state.mcpServers[legacyServer] = {
        enabled: state.mcpEnabled !== false,
        tools: Array.isArray(state.tools) ? state.tools.slice() : [],
        initialized: true,
      };
    } else {
      // 新会话默认启用全部已配置服务器；每台服务器的工具首次加载后默认全选。
      // 之前只启用第一台，用户看到的“默认全开”和实际状态不一致。
      const enabledDefault = state.mcpEnabled !== false;
      AGENT_SERVERS.forEach(server => {
        const cached = agentServerToolNames(server.id);
        state.mcpServers[server.id] = {
          enabled: enabledDefault,
          tools: cached,
          initialized: cached.length > 0,
        };
      });
    }
  }
  return state.mcpServers;
}

function agentEnableAllMcpServers(state) {
  const mcp = agentEnsureMcpState(state);
  AGENT_SERVERS.forEach(server => {
    let entry = mcp[server.id];
    if (!entry) {
      entry = { enabled: true, tools: [], initialized: false };
      mcp[server.id] = entry;
    }
    entry.enabled = true;
  });
}

function agentMcpEnabledServers(state) {
  const st = state || composerState('agent');
  const mcp = agentEnsureMcpState(st);
  return Object.keys(mcp).filter(sid =>
    mcp[sid] && mcp[sid].enabled && AGENT_SERVERS.some(s => s.id === sid));
}

function agentServerToolNames(serverId) {
  const status = MCP_STATUS[serverId];
  if (status && Array.isArray(status.tools)) {
    return status.tools.map(t => t.name).filter(Boolean);
  }
  return [];
}

async function agentLoadServerTools(serverId) {
  if (!serverId) return [];
  let status = MCP_STATUS[serverId];
  if (!status || !Array.isArray(status.tools) ||
      !status.tools.every(t => t && t.public_name)) {
    try {
      const r = await api('agent/tools?server=' + encodeURIComponent(serverId));
      status = { ok: !!r.ok, tools: r.tools || [], error: r.error || '' };
      MCP_STATUS[serverId] = status;
    } catch (e) {
      status = { ok: false, tools: [], error: e.message };
      MCP_STATUS[serverId] = status;
    }
  }
  return status.tools || [];
}

// 确保某台服务器的工具已加载；第一次启用时默认全选，已初始化则按保存的勾选过滤。
async function agentEnsureServerToolsInState(state, serverId) {
  const tools = await agentLoadServerTools(serverId);
  if (!state) return tools;
  const mcp = agentEnsureMcpState(state);
  let entry = mcp[serverId];
  if (!entry) {
    entry = { enabled: false, tools: [], initialized: false };
    mcp[serverId] = entry;
  }
  const names = tools.map(t => t.name).filter(Boolean);
  const oldAvailable = Array.isArray(entry.availableTools)
    ? entry.availableTools.slice() : null;
  if (!entry.initialized) {
    entry.tools = names.slice();
    entry.initialized = true;
  } else {
    const available = new Set(names);
    const selected = (entry.tools || []).filter(name => available.has(name));
    // 服务器重连/刷新后新增的工具默认勾选，保证 Agent 能立即看到并使用；
    // 移除的工具从勾选中删掉。
    if (oldAvailable) {
      names.forEach(name => {
        if (!oldAvailable.includes(name) && !selected.includes(name)) {
          selected.push(name);
        }
      });
    }
    entry.tools = selected;
  }
  entry.availableTools = names;
  return tools;
}

// MCP 重连/刷新后同步 Agent 侧缓存、工具勾选和工具来源面板。
function syncAgentServerToolState(serverId, tools, oldTools) {
  if (!serverId || !Array.isArray(tools)) return;
  const names = tools.map(t => t.name).filter(Boolean);
  const oldNames = Array.isArray(oldTools)
    ? oldTools.map(t => t && t.name).filter(Boolean) : null;
  let changed = false;
  AGENT_STATES.forEach(state => {
    const mcp = state.mcpServers || {};
    const entry = mcp[serverId];
    if (!entry) return;
    const previousAvailable = Array.isArray(entry.availableTools)
      ? entry.availableTools.slice() : oldNames;
    const available = new Set(names);
    let selected = (entry.tools || []).filter(name => available.has(name));
    if (!entry.initialized) {
      selected = names.slice();
      entry.initialized = true;
    } else if (previousAvailable) {
      names.forEach(name => {
        if (!previousAvailable.includes(name) && !selected.includes(name)) {
          selected.push(name);
        }
      });
    }
    if (selected.length !== (entry.tools || []).length ||
        selected.some((name, i) => name !== (entry.tools || [])[i])) {
      changed = true;
    }
    entry.tools = selected;
    entry.availableTools = names;
  });
  const state = composerState('agent');
  if (state) {
    fillAgentMcpToolSource();
    renderAgentMcpServers();
    renderAgentMcpButton();
    if (AGENT_TOOL_SERVER === serverId) loadAgentTools(serverId);
    renderAgentTools();
    updateAgentContextMeter();
    if (changed) saveAgentState(state).catch(() => {});
  }
  if (MCP_EDIT_ID === serverId) mcpApplyStatus(serverId);
}

async function applyMcpStatusEvent(data) {
  if (!data || !data.server_id) return;
  const sid = data.server_id;
  const old = MCP_STATUS[sid] || {};
  const oldTools = Array.isArray(old.tools) ? old.tools : null;
  const next = Object.assign({}, old);
  ['ok', 'state', 'tools', 'error', 'attempts', 'last_error'].forEach(key => {
    if (key in data) next[key] = data[key];
  });
  MCP_STATUS[sid] = next;
  if (Array.isArray(data.tools)) {
    syncAgentServerToolState(sid, data.tools, oldTools);
  }
  if (MCP_EDIT_ID === sid) mcpApplyStatus(sid);
  if (!AGENT_SERVERS.some(s => s.id === sid)) {
    await loadAgentConfigs();
  }
}

async function agentRefreshMcpFromState(state) {
  if (!state || composerState('agent') !== state) return;
  if ($('#agentMcpEnabled')) {
    $('#agentMcpEnabled').checked = state.mcpEnabled !== false;
  }
  agentEnsureMcpState(state);
  let enabled = agentMcpEnabledServers(state);
  if (!AGENT_TOOL_SERVER || !enabled.includes(AGENT_TOOL_SERVER)) {
    AGENT_TOOL_SERVER = enabled[0] ||
      (AGENT_SERVERS[0] ? AGENT_SERVERS[0].id : '');
  }
  fillAgentMcpToolSource();
  renderAgentMcpServers();
  renderAgentMcpButton();
  updateAgentContextMeter();
  if (!enabled.length) return;
  try {
    await Promise.all(enabled.map(sid => agentEnsureServerToolsInState(state, sid)));
  } catch (e) {
    return;
  }
  if (composerState('agent') !== state) return;
  enabled = agentMcpEnabledServers(state);
  fillAgentMcpToolSource();
  renderAgentMcpServers();
  renderAgentMcpButton();
  updateAgentContextMeter();
  if (!AGENT_TOOL_SERVER) return;
  try {
    await loadAgentTools(AGENT_TOOL_SERVER);
  } catch (e) {
    return;
  }
  if (composerState('agent') !== state) return;
  fillAgentMcpToolSource();
  renderAgentMcpButton();
  updateAgentContextMeter();
}

function agentSelectedTools(state) {
  const st = state || composerState('agent');
  const out = [];
  agentMcpEnabledServers(st).forEach(sid => {
    const entry = agentEnsureMcpState(st)[sid];
    (entry.tools || []).forEach(name => {
      if (!out.includes(name)) out.push(name);
    });
  });
  return out;
}

function agentSelectedToolObjects(state) {
  const st = state || composerState('agent');
  const out = [];
  agentMcpEnabledServers(st).forEach(sid => {
    const selected = new Set((agentEnsureMcpState(st)[sid].tools) || []);
    agentServerToolNames(sid).forEach(tool => {
      if (selected.has(tool.name) && !out.some(t => t.name === tool.name)) out.push(tool);
    });
  });
  return out;
}

function fillAgentMcpToolSource() {
  const sel = $('#agentMcp');
  if (!sel) return;
  const state = composerState('agent');
  const enabled = agentMcpEnabledServers(state);
  const ids = enabled.length ? enabled : AGENT_SERVERS.map(s => s.id);
  sel.innerHTML = ids.length
    ? ids.map(sid => {
        const meta = agentServerMeta(sid);
        return `<option value="${esc(sid)}">${esc(meta.name || sid)}` +
               `${enabled.includes(sid) ? '' : '（未启用）'}</option>`;
      }).join('')
    : '<option value="">（没有 MCP 服务器）</option>';
  if (ids.includes(AGENT_TOOL_SERVER)) sel.value = AGENT_TOOL_SERVER;
  else if (ids.length) {
    AGENT_TOOL_SERVER = ids[0];
    sel.value = AGENT_TOOL_SERVER;
  } else {
    AGENT_TOOL_SERVER = '';
  }
}

function renderAgentMcpButton() {
  const btn = $('#btnAgentMcp');
  if (!btn) return;
  const state = composerState('agent');
  const cb = $('#agentMcpEnabled');
  // 有会话状态时以 state 为准，避免隐藏复选框还停留在上一个会话，
  // 把新会话错误显示成“MCP 关”，甚至反向覆盖 state.mcpEnabled。
  let enabled;
  if (state) {
    enabled = state.mcpEnabled !== false;
    if (cb) cb.checked = enabled;
  } else {
    enabled = cb ? cb.checked : true;
  }
  if (state) state.mcpEnabled = enabled;
  const total = AGENT_SERVERS.length;
  const localSelected = state ? agentSelectedLocalTools(state) : [];
  const localCount = localSelected.length;
  const enabledIds = enabled ? agentMcpEnabledServers(state) : [];
  const picked = enabledIds.reduce(
    (sum, sid) => sum + ((agentEnsureMcpState(state)[sid] || {}).tools || []).length, 0);
  const totalTools = localCount + picked;
  btn.textContent = `工具 · ${totalTools}`;
  btn.classList.toggle('off', totalTools === 0);
  btn.disabled = false;
  btn.title = `工具列表：已选 ${totalTools} 个（内置 ${localCount}，MCP ${picked}）`;
  if ($('#agentMcpState')) {
    $('#agentMcpState').textContent = !total
      ? '没有 MCP 服务器'
      : (enabled ? `MCP 开 · ${enabledIds.length}/${total} 台 · ${picked} 个工具`
                 : 'MCP 关');
  }
  if ($('#agentToolList')) $('#agentToolList').classList.toggle('off', !enabled);
}

function renderAgentMcpServers() {
  const box = $('#agentMcpServerList');
  if (!box) return;
  const state = composerState('agent');
  const mcp = state ? agentEnsureMcpState(state) : {};
  const masterOn = $('#agentMcpEnabled') ? $('#agentMcpEnabled').checked : true;
  box.innerHTML = '';
  if (!AGENT_SERVERS.length) {
    box.innerHTML = '<div class="popempty">没有配置 MCP 服务器</div>';
    return;
  }
  AGENT_SERVERS.forEach(server => {
    const entry = mcp[server.id] || { enabled: false, tools: [] };
    const row = el('label', 'mcp-server-row' + (entry.enabled ? '' : ' disabled'));
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = !!entry.enabled;
    cb.disabled = !state || !masterOn;
    cb.onchange = async () => {
      if (!state) return;
      const entries = agentEnsureMcpState(state);
      let current = entries[server.id];
      if (!current) {
        current = { enabled: false, tools: [], initialized: false };
        entries[server.id] = current;
      }
      current.enabled = cb.checked;
      // 先按用户点击立即刷新，避免工具列表请求稍慢时看起来“勾了还是关闭”。
      fillAgentMcpToolSource();
      renderAgentMcpServers();
      renderAgentMcpButton();
      updateAgentContextMeter();
      if (cb.checked) await agentEnsureServerToolsInState(state, server.id);
      if (composerState('agent') !== state) return;
      fillAgentMcpToolSource();
      renderAgentMcpServers();
      renderAgentMcpButton();
      updateAgentContextMeter();
      if (AGENT_TOOL_SERVER) await loadAgentTools(AGENT_TOOL_SERVER);
      saveAgentState(state);
    };
    row.appendChild(cb);
    row.appendChild(el('span', 'sname', server.name || server.id));
    row.appendChild(el('span', 'scount',
      entry.enabled ? `${(entry.tools || []).length} 工具` : '已关闭'));
    row.title = server.name || server.id;
    box.appendChild(row);
  });
}

async function openAgentMcpMenu() {
  const anchor = $('#btnAgentMcp');
  const pop = $('#agentMcpPop');
  if (!anchor || !pop) return;
  if (!pop.dataset.closeBound) {
    pop.dataset.closeBound = '1';
    pop.addEventListener('click', e => {
      if (e.target === pop) closePopover(true);
    });
  }
  // MCP 开关需要挂在具体会话状态上；还没开始对话时先建立草稿会话。
  let state = composerState('agent');
  if (!state) {
    agentNewChat();
    state = composerState('agent');
  }
  if ($('#agentMcpEnabled')) {
    $('#agentMcpEnabled').checked = state ? state.mcpEnabled !== false : true;
  }
  if (state) agentEnsureMcpState(state);
  const enabled = agentMcpEnabledServers(state);
  for (const sid of enabled) await agentEnsureServerToolsInState(state, sid);
  if (!AGENT_TOOL_SERVER || !enabled.includes(AGENT_TOOL_SERVER)) {
    AGENT_TOOL_SERVER = enabled[0] || (AGENT_SERVERS[0] ? AGENT_SERVERS[0].id : '');
  }
  fillAgentMcpToolSource();
  renderAgentMcpServers();
  renderAgentLocalTools();
  renderAgentMcpButton();
  if (AGENT_TOOL_SERVER) await loadAgentTools(AGENT_TOOL_SERVER);
  else renderAgentTools();
  openPopover(anchor, pop);
}

function exportConversation(kind) {
  const state = composerState(kind);
  if (!state || !state.history.length) return toast('当前会话还没有内容');
  const lines = state.history.map(msg => {
    const parts = contentParts(msg.content);
    const role = msg.role === 'user' ? '用户' : '助手';
    const ts = msg.ts ? ` · ${msg.ts}` : '';
    let text = `## ${role}${ts}\n\n${parts.text || ''}`;
    if (parts.images.length) text += `\n\n（含 ${parts.images.length} 张图片）`;
    return text;
  });
  const blob = new Blob([`# ${state.title || '会话'}\n\n` + lines.join('\n\n') + '\n'],
                        { type: 'text/markdown;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = (state.title || '会话') + '.md';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function openPlusMenu(kind) {
  const anchor = $(kind === 'chat' ? '#btnChatPlus' : '#btnAgentPlus');
  if (!anchor) return;
  const pop = el('div', 'popmenu');
  const add = (icon, label, fn) => {
    const item = el('button', 'popitem');
    item.type = 'button';
    item.appendChild(el('span', 'ico', icon));
    item.appendChild(el('span', '', label));
    item.onclick = fn;
    pop.appendChild(item);
  };
  add('🖼', '图片', () => {
    closePopover();
    $(kind === 'chat' ? '#chatImageInput' : '#agentImageInput').click();
  });
  add('📄', '文本文件（.txt / .md）', () => {
    closePopover();
    $(kind === 'chat' ? '#chatFileInput' : '#agentFileInput').click();
  });
  pop.appendChild(el('div', 'popsep'));
  pop.appendChild(el('div', 'pophead', '指令'));
  if (kind === 'agent') {
    add('✂', '压缩上下文', () => {
      closePopover();
      agentCompact();
    });
  }
  add('⤓', '导出会话 Markdown', () => {
    closePopover();
    exportConversation(kind);
  });
  add('⚙', '模型与思考等级', () => {
    closePopover();
    openModelMenu(kind);
  });
  openPopover(anchor, pop);
}

function mcpFillForm(item) {
  MCP_EDIT_ID = item ? (item.id || '') : '';
  $('#mcpName').value = item ? (item.name || '') : '';
  $('#mcpTransport').value = item && item.transport === 'http' ? 'http' : 'stdio';
  $('#mcpCommand').value = item ? (item.command || '') : '';
  $('#mcpArgs').value = item ? (item.args || '') : '';
  $('#mcpCwd').value = item ? (item.cwd || '') : '';
  $('#mcpUrl').value = item ? (item.url || '') : '';
  mcpTransportChanged();
  mcpApplyStatus(MCP_EDIT_ID);
}

function mcpRenderTools(tools) {
  const box = $('#mcpTools');
  box.innerHTML = '';
  if (!tools.length) {
    box.appendChild(el('div', 'empty', '还没有获取到工具'));
    return;
  }
  tools.forEach(t => {
    const row = el('div', 'sigrow');
    row.appendChild(el('div', 'name', t.name || ''));
    row.appendChild(el('div', 'muted', t.description || ''));
    box.appendChild(row);
  });
}

async function loadMcpConfigs(preferredId) {
  const r = await api('mcp/configs');
  MCP_SERVERS = r.servers || [];
  MCP_STATUS = r.status || {};
  const sel = $('#mcpSelect');
  const old = preferredId !== undefined ? preferredId : sel.value;
  sel.innerHTML = '<option value="">（新配置）</option>' + MCP_SERVERS.map(s =>
    `<option value="${s.id}">${s.name}</option>`).join('');
  const pick = MCP_SERVERS.some(s => s.id === old) ? old
    : (MCP_SERVERS[0] ? MCP_SERVERS[0].id : '');
  sel.value = pick;
  mcpFillForm(MCP_SERVERS.find(s => s.id === pick) || null);
  await loadAgentConfigs();
}

async function detectMcpServers() {
  const r = await api('mcp/detect', { method: 'POST' });
  if (!r.ok) return toast('MCP 检测失败：' + (r.error || '未知错误'));
  MCP_STATUS = r.status || {};
  const cur = MCP_SERVERS.find(s => s.id === MCP_EDIT_ID) || null;
  mcpFillForm(cur);
  await loadAgentConfigs();
}

async function restartMcpServer() {
  if (!MCP_EDIT_ID) return toast('先选择一个已保存的 MCP 服务器');
  const sid = MCP_EDIT_ID;
  $('#mcpTestState').textContent = '重连中…';
  try {
    const r = await api('mcp/restart', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: sid }),
    });
    if (!r.ok) {
      $('#mcpTestState').textContent = '重连失败：' + (r.error || '未知错误');
      return;
    }
    const oldTools = (MCP_STATUS[sid] || {}).tools;
    MCP_STATUS[sid] = { ok: true, state: 'connected',
                        tools: r.tools || [], error: '' };
    mcpApplyStatus(sid);
    syncAgentServerToolState(sid, r.tools || [], oldTools);
    await loadAgentConfigs();
  } catch (e) {
    $('#mcpTestState').textContent = '重连失败：' + e.message;
  }
}

async function saveMcpConfig() {
  const item = mcpReadForm();
  if (!item.name) return toast('请填写 MCP 名称');
  if (item.transport === 'stdio' && !item.command) return toast('请填写 STDIO 命令');
  if (item.transport === 'http' && !item.url) return toast('请填写 HTTP URL');
  const list = MCP_SERVERS.slice();
  const idx = MCP_EDIT_ID ? list.findIndex(x => x.id === MCP_EDIT_ID) : -1;
  if (idx >= 0) list[idx] = item;
  else list.push(item);
  const r = await api('mcp/configs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ servers: list }),
  });
  if (!r.ok) return toast('保存失败：' + (r.error || '未知错误'));
  const saved = (r.servers || []).find(s => s.name === item.name &&
    s.transport === item.transport) || (r.servers || [])[0];
  await loadMcpConfigs(saved ? saved.id : '');
  toast('MCP 配置已保存');
}

async function deleteMcpConfig() {
  if (!MCP_EDIT_ID) return toast('当前不是已保存的服务器');
  if (!confirm('删除这个 MCP 服务器配置？')) return;
  const list = MCP_SERVERS.filter(s => s.id !== MCP_EDIT_ID);
  const r = await api('mcp/configs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ servers: list }),
  });
  if (!r.ok) return toast('删除失败：' + (r.error || '未知错误'));
  await loadMcpConfigs('');
  toast('已删除');
}

async function testMcpConfig() {
  const item = mcpReadForm();
  if (!item.name) return toast('请填写 MCP 名称');
  if (item.transport === 'stdio' && !item.command) return toast('请填写 STDIO 命令');
  if (item.transport === 'http' && !item.url) return toast('请填写 HTTP URL');
  const btn = $('#btnMcpTest');
  btn.disabled = true;
  $('#mcpTestState').textContent = '连接中…';
  try {
    const r = await api('mcp/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server: item }),
    });
    if (!r.ok) {
      $('#mcpTestState').textContent = '失败：' + (r.error || '未知错误');
      return;
    }
    MCP_TOOLS = r.tools || [];
    mcpRenderTools(MCP_TOOLS);
    $('#mcpTestState').textContent = `已连接 · ${MCP_TOOLS.length} 个工具`;
    if (MCP_EDIT_ID) {
      const oldTools = (MCP_STATUS[MCP_EDIT_ID] || {}).tools;
      MCP_STATUS[MCP_EDIT_ID] = { ok: true, state: 'connected',
                                  tools: MCP_TOOLS, error: '' };
      syncAgentServerToolState(MCP_EDIT_ID, MCP_TOOLS, oldTools);
      await loadAgentConfigs();
    }
  } catch (e) {
    $('#mcpTestState').textContent = '失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

