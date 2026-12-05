function agentNewChat(wid) {
  composerFlush('agent');
  exitComposerFullscreen('agent');
  if (typeof wid === 'string' && wid) CURRENT_AGENT_WORKSPACE = wid;
  if (!CURRENT_AGENT_WORKSPACE) CURRENT_AGENT_WORKSPACE = DEFAULT_WORKSPACE_ID;
  if (CURRENT_AGENT_WORKSPACE) AGENT_COLLAPSED.delete(CURRENT_AGENT_WORKSPACE);
  const prev = composerState('agent');
  const draftId = CURRENT_AGENT_SESSION
    ? '' : composerRestoreDraftSessionId('agent');
  const state = agentEnsureState(draftId || newSessionId());
  state.loaded = true;
  state.title = '';
  state.history = [];
  state.contextData = null;
  state.usage = null;
  state.sessionUsage = null;
  state.abort = null;
  state.running = false;
  state.starting = false;
  state.status = '';
  state.images = [];
  state.files = [];
  state.workspaceId = CURRENT_AGENT_WORKSPACE;
  state.model = $('#agentModel').value;
  // 新会话只在确实存在上一个 Agent 会话时继承 MCP 总开关；
  // 首次进入 Agent 时隐藏复选框可能还残留旧值，不能拿它决定新会话。
  state.mcpEnabled = prev ? prev.mcpEnabled !== false : true;
  // 新会话沿用上一会话的服务器开关与工具勾选；没有可继承配置时默认启用第一台服务器。
  state.mcpServers = {};
  state.localTools = prev && Array.isArray(prev.localTools)
    ? prev.localTools.slice() : null;
  if (prev && prev.mcpInitialized && prev.mcpServers) {
    Object.keys(prev.mcpServers).forEach(sid => {
      const entry = prev.mcpServers[sid];
      state.mcpServers[sid] = {
        enabled: !!entry.enabled,
        tools: (entry.tools || []).slice(),
        availableTools: Array.isArray(entry.availableTools)
          ? entry.availableTools.slice() : undefined,
        initialized: !!entry.initialized,
      };
    });
    state.mcpInitialized = true;
  }
  const enabledServers = agentMcpEnabledServers(state);
  state.server = enabledServers[0] || '';
  state.tools = agentSelectedTools(state);
  AGENT_TOOL_SERVER = enabledServers[0] || (AGENT_SERVERS[0] ? AGENT_SERVERS[0].id : '');
  state.thinking = ($('#agentThinking') && $('#agentThinking').value) || 'default';
  state.root = el('div', 'agent-view');
  state.root.innerHTML = '<div class="empty">选择支持工具调用的模型和 MCP 服务器</div>';
  CURRENT_AGENT_SESSION = state.id;
  agentAttachState(state);
  agentSyncState(state);
  fillSessionSelect('agent', '');
  $('#agentSessionTitle').textContent = '';
  renderImagePreviews('agent');
  renderFileChips('agent');
  composerActivate('agent', state);
  if ($('#agentMcpEnabled')) $('#agentMcpEnabled').checked = state.mcpEnabled;
  fillAgentMcpToolSource();
  renderAgentMcpServers();
  renderAgentLocalTools();
  renderAgentMcpButton();
  if (AGENT_TOOL_SERVER) loadAgentTools(AGENT_TOOL_SERVER);
  else renderAgentTools();
  agentRefreshControls(state);
  renderAgentSessions();
  updateAgentContextMeter();
  renderConversationRail('agent');
  scrollConversationToBottom('agent');
  agentRefreshMcpFromState(state).catch(() => {});
  // 新会话不在这里保存空壳；按现有逻辑，等第一条消息发送后再保存。
}

function ensureAgentComposerState() {
  let state = composerState('agent');
  if (!state) {
    agentNewChat();
    state = composerState('agent');
  }
  return state;
}

async function agentCompact() {
  if (!CURRENT_AGENT_SESSION) return toast('当前会话还没有可压缩的历史');
  const state = agentEnsureState(CURRENT_AGENT_SESSION);
  if (state && (state.running || state.starting || state.backgroundRunning)) {
    return toast('会话正在运行，手动压缩不可用；自动压缩会在步骤边界执行');
  }
  const model = $('#agentModel').value;
  if (!model) return toast('请先选择模型');
  const mcpOn = $('#agentMcpEnabled') ? $('#agentMcpEnabled').checked : true;
  const enabledServers = mcpOn ? agentMcpEnabledServers(state) : [];
  const selectedTools = mcpOn ? agentSelectedTools(state) : [];
  if (state) {
    state.starting = true;
    state.status = '正在压缩上下文…';
    agentRefreshControls(state);
  }
  toast('正在压缩上下文…');
  renderComposerPrimary('agent');
  const compactId = 'compact-' + Date.now().toString(36) + '-' +
    Math.random().toString(36).slice(2, 8);
  let compactOut = null;
  if (state && CURRENT_AGENT_SESSION === state.id) {
    // 先放 running 卡片，用户能立刻看到“正在压缩”，而不是只看到 toast。
    compactOut = agentMsg('assistant', '', nowStamp(), null);
    compactOut.turn.classList.add('running');
    compactOut.title.textContent = '上下文压缩';
    agentRenderInjections(compactOut, [{
      kind: 'compaction',
      id: compactId,
      status: 'running',
      mode: 'summary',
      label: '上下文压缩',
      content: '正在压缩上下文…',
      tag: '压缩中',
    }]);
  }
  try {
    const resp = await fetch(`/api/agent/chat?t=${TOKEN}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model,
        server: enabledServers[0] || '',
        servers: enabledServers,
        compact: true,
        mcp_enabled: mcpOn,
        messages: [{ role: 'user', content: '/compact' }],
        session_id: CURRENT_AGENT_SESSION,
        workspace_id: CURRENT_AGENT_WORKSPACE,
        thinking: ($('#agentThinking') && $('#agentThinking').value) || 'default',
        tools: selectedTools,
        local_tools: agentSelectedLocalTools(state),
      }),
    });
    if (!resp.ok) {
      throw new Error('压缩失败：' + (await resp.text()));
    }
    const raw = await resp.text();
    let compacted = null;
    let compactError = '';
    const injectItems = [];
    raw.split('\n\n').forEach(chunk => {
      const m = /event: (\w+)\ndata: ([\s\S]*)/.exec(chunk);
      if (!m) return;
      try {
        const data = JSON.parse(m[2]);
        if (m[1] === 'inject') {
          (data.items || []).forEach(item => injectItems.push(item));
        } else if (m[1] === 'context') {
          AGENT_CONTEXT_DATA = data;
          if (state) {
            state.contextData = data;
            state.contextModel = state.model;
          }
          updateAgentContextMeter();
        } else if (m[1] === 'done' && data.compacted) {
          compacted = data.compacted;
        } else if (m[1] === 'error') {
          compactError = data.error || '压缩失败';
        }
      } catch (e) {}
    });
    if (compactError) throw new Error(compactError);
    const compactItems = injectItems.length ? injectItems : [{
      kind: 'compaction',
      label: 'Context compaction',
      content: compacted
        ? '（本次手动压缩没有返回摘要，已按工具结果/历史裁剪完成。）'
        : '（本次没有可压缩的历史。）',
      tag: '手动压缩',
      available: false,
      items: 0,
      tokens: 0,
    }];
    if (compactItems.length && state && CURRENT_AGENT_SESSION === state.id &&
        compactOut) {
      // running 卡片按 id 移除，再在同一轮次里放最终摘要/裁剪结果；
      // 不新建第二个“上下文压缩”轮次，避免时间线里出现两张重复卡片。
      compactOut.flow.querySelectorAll('.agent-inject-step').forEach(node => {
        if (node.dataset.compactionId === compactId) node.remove();
      });
      compactOut.turn.classList.remove('running');
      compactOut.title.textContent = '上下文压缩';
      agentRenderInjections(compactOut, compactItems);
      const steps = (() => {
        try { return agentCollectSteps(compactOut); } catch (e) { return []; }
      })();
      if (steps.length) {
        const ts = nowStamp();
        state.history.push({
          role: 'assistant', content: '', ts,
          steps, duration: '', failed: false, label: '上下文压缩',
        });
        state.historyTotal = Math.max(state.historyTotal,
          state.historyStart + state.history.length);
        renderConversationRail('agent');
        await saveAgentState(state);
      }
    }
    if (compacted) {
      toast(`上下文已压缩：${usageTokenLabel(compacted.before)} → ` +
            `${usageTokenLabel(compacted.after)} tokens`);
    }
  } catch (e) {
    if (compactOut && state && CURRENT_AGENT_SESSION === state.id) {
      compactOut.flow.querySelectorAll('.agent-inject-step').forEach(node => {
        if (node.dataset.compactionId === compactId) node.remove();
      });
      compactOut.turn.classList.remove('running');
      compactOut.turn.classList.add('failed');
      compactOut.title.textContent = '上下文压缩失败';
      agentRenderInjections(compactOut, [{
        kind: 'compaction',
        id: compactId,
        status: 'error',
        mode: 'summary',
        label: '上下文压缩',
        content: '压缩失败：' + e.message,
        tag: '失败',
      }]);
    }
    toast('压缩失败：' + e.message);
  } finally {
    if (state) {
      state.starting = false;
      state.status = '';
    }
    if (CURRENT_AGENT_SESSION && AGENT_STATES.has(CURRENT_AGENT_SESSION)) {
      agentRefreshControls(AGENT_STATES.get(CURRENT_AGENT_SESSION));
    } else {
      renderComposerPrimary('agent');
    }
    updateAgentContextMeter();
    agentKickQueue(state);
  }
}

async function agentStopTurn(state) {
  if (!state || !state.id) return;
  try {
    const resp = await fetch(`/api/agent/stop?t=${TOKEN}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: state.id }),
    });
    if (!resp.ok) return;
    const data = await resp.json();
    const pending = Array.isArray(data.pending_steering)
      ? data.pending_steering : [];
    if (!pending.length) return;
    // 已 accepted 但未 claim 的插话不能静默丢；停止后转成会话级排队，
    // 用户能看到并决定下一条消息何时发送。
    pending.forEach(item => {
      const content = item.content;
      const text = contentParts(content).text || '';
      agentQueued(state).push({
        text,
        content,
        ts: item.ts || nowStamp(),
        images: [],
      });
    });
    if (CURRENT_AGENT_SESSION === state.id) renderAgentQueue(state);
    toast('已停止；未注入的插话已保留到排队');
  } catch (e) {}
}

async function agentSend(options) {
  options = options || {};
  const continuedItem = typeof options.continueText === 'string' &&
    options.continueText.trim()
    ? {
        text: options.continueText.trim(),
        content: options.continueText.trim(),
        ts: nowStamp(),
        images: [],
      }
    : null;
  const queuedItem = options.queued || continuedItem;
  const text = queuedItem ? queuedItem.text : $('#agentInput').value.trim();
  const model = $('#agentModel').value;
  const mcpOn = $('#agentMcpEnabled') ? $('#agentMcpEnabled').checked : true;
  if (!text && !imageDraft('agent').length && !fileDraft('agent').length &&
      !queuedItem) return;
  if (!queuedItem && (imagePending('agent') || filePending('agent'))) {
    return toast('图片或文件还在读取，请稍候再发送');
  }
  if (!queuedItem && text === '/compact' && !imageDraft('agent').length &&
      !fileDraft('agent').length) {
    $('#agentInput').value = '';
    $('#agentInput').style.height = 'auto';
    return agentCompact();
  }
  if (!model) return toast('请先选择模型');
  if (!CURRENT_AGENT_SESSION) CURRENT_AGENT_SESSION = newSessionId();
  const state = agentEnsureState(CURRENT_AGENT_SESSION);
  if (!state) return;
  state.interrupted = null;
  agentClearInterruptedNotice(state);
  try { localStorage.setItem('dlqq-agent-session', state.id); } catch (e) {}
  if (imageDraft('agent').length && !modelHasImages('agent')) {
    return toast('当前模型未声明图片输入');
  }
  if (queuedItem && contentParts(queuedItem.content).images.length &&
      !modelHasImages('agent')) {
    return toast('当前模型未声明图片输入');
  }
  if (state.running || state.starting) {
    if (queuedItem) return;
    if (options.mode === 'steer') {
      const steerContent = userMessageContent(text, 'agent');
      if (!steerContent) return;
      const ts = nowStamp();
      const requestId = agentRequestId();
      const pendingSteer = state.turnOut
        ? agentSteerStep(state.turnOut, steerContent, ts, true, requestId)
        : null;
      if (pendingSteer && CURRENT_AGENT_SESSION === state.id) {
        agentScrollIf(true);
      }
      const posted = await agentPostSteer(
        state, steerContent, ts, requestId);
      if (CURRENT_AGENT_SESSION !== state.id) return;
      if (!posted || !posted.accepted) {
        if (pendingSteer && pendingSteer.classList.contains('pending')) {
          pendingSteer.remove();
        }
        enqueueAgentMessage(state, text);
        $('#agentInput').value = '';
        $('#agentInput').style.height = 'auto';
        renderComposerPrimary('agent');
        return toast('当前轮次即将结束，已转为排队发送');
      }
      composerClearForState('agent', state);
      return toast('已插话，将在当前步骤结束后注入');
    }
    enqueueAgentMessage(state, text);
    $('#agentInput').value = '';
    $('#agentInput').style.height = 'auto';
    renderComposerPrimary('agent');
    return toast('已加入排队，当前轮次结束后自动发送');
  }
  if (imageDraft('agent').length && !modelHasImages('agent')) {
    return toast('当前模型未声明图片输入');
  }
  if (state.backgroundRunning) {
    return toast('该会话仍在后台运行，请等待完成或点击停止');
  }
  const enabledServers = mcpOn ? agentMcpEnabledServers(state) : [];
  const selectedTools = mcpOn ? agentSelectedTools(state) : [];
  state.backgroundRunning = false;
  stopBackgroundAgentPolling(state);
  state.starting = true;
  renderComposerPrimary('agent');
  state.loaded = true;
  state.contextData = null;
  state.contextModel = model;
  state.usage = null;
  state.usageModel = model;
  state.workspaceId = CURRENT_AGENT_WORKSPACE;
  state.model = model;
  state.server = enabledServers[0] || '';
  state.mcpEnabled = mcpOn;
  state.thinking = ($('#agentThinking') && $('#agentThinking').value) || 'default';
  state.tools = selectedTools;
  state.status = '运行中…';
  agentSyncState(state);
  exitComposerFullscreen('agent');
  if (!queuedItem) {
    composerClearDraft('agent', state);
    $('#agentInput').value = '';
    $('#agentInput').style.height = 'auto';
  }
  const userContent = queuedItem ? queuedItem.content : userMessageContent(text, 'agent');
  const userTs = queuedItem ? (queuedItem.ts || nowStamp()) : nowStamp();
  const userIndex = state.historyStart + state.history.length;
  state.history.push({ role: 'user', content: userContent, ts: userTs });
  state.historyTotal = Math.max(state.historyTotal, userIndex + 1);
  state.historyOutline = (state.historyOutline || []).concat([{
    index: userIndex, ts: userTs,
    prompt: text.slice(0, 80),
  }]);
  agentMsg('user', userContent, userTs, userIndex);
  if (!queuedItem) {
    clearImages('agent');
    clearFiles('agent');
  }
  updateAgentContextMeter();
  renderConversationRail('agent');
  const out = agentMsg('assistant', '');
  state.turnOut = out;
  out.turn.classList.add('running');
  out.title.textContent = '运行中 · 0 秒';
  const sid = state.id;
  const isActive = () => CURRENT_AGENT_SESSION === sid;
  const turnTimer = setInterval(() => {
    if (!state.abort) return;
    out.title.textContent = `运行中 · ${agentDuration(Date.now() - out.startedAt)}`;
  }, 1000);
  state.running = true;
  state.starting = false;
  state.abort = new AbortController();
  AGENT_ABORT = state.abort;
  agentSetStatus(state, '');
  agentRefreshControls(state);
  renderAgentSessions();
  // 第一条用户消息一进 history 就落盘：新会话此前没有 session 文件，若等模型
  // 回答完再保存，生成中刷新/关闭页面会让会话整个消失。已有会话不重复
  // 预保存，避免大会话在首 token 前多写一次几十 MB 的文件。
  if (!SESSIONS.some(s => s.id === state.id)) {
    await saveAgentState(state);
  }
  let acc = '';
  const cards = [];
  let sawDone = false;
  let sawError = false;
  // 状态文案由明确的回合阶段驱动，不再用“多久没事件”猜工具参数。
  // connecting：请求已发出；waiting：已收到 meta，等模型首包；
  // thinking：已收到 reasoning；tool_args：已收到 tool_pending；
  // tool_running：工具执行中；answer：已收到回答 token；ended：结束。
  let turnPhase = 'connecting';
  const setTurnPhase = (phase, text) => {
    turnPhase = phase;
    agentSetStatus(state, text || '');
  };
  let lastEventAt = Date.now();
  const idleTimer = setInterval(() => {
    if (!state.abort) return;
    if (turnPhase !== 'connecting' && turnPhase !== 'waiting') return;
    if (Date.now() - lastEventAt > 3000) {
      agentSetStatus(state, '仍在等待模型响应…');
    }
  }, 400);
  try {
    const resp = await fetch(`/api/agent/chat?t=${TOKEN}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model,
                             server: enabledServers[0] || '',
                             servers: enabledServers,
                             mcp_enabled: mcpOn,
                             messages: state.history,
                             history_start: state.historyStart,
                             workspace_id: state.workspaceId,
                             session_id: sid,
                             thinking: state.thinking,
                             tools: selectedTools,
                             local_tools: agentSelectedLocalTools(state) }),
      signal: state.abort.signal,
    });
    if (!resp.ok) {
      out.failed = true;
      const a = agentEnsureAnswer(out);
      a.raw = '请求失败：' + (await resp.text());
      a.body.textContent = a.raw;
      return;
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        const ev = /event: (\w+)\ndata: ([\s\S]*)/.exec(chunk);
        if (!ev) continue;
        const data = JSON.parse(ev[2]);
        lastEventAt = Date.now();
        const active = isActive();
        const stick = active ? agentAtBottom() : false;
        if (ev[1] === 'retry') {
          const attempt = Number(data.attempt) || 0;
          const max = Number(data.max_retries) || 5;
          const delay = Math.max(0, Math.round((Number(data.delay_ms) || 0) / 100) / 10);
          setTurnPhase('waiting',
            `模型请求失败，${delay}s 后重试 ${attempt}/${max}…`);
          continue;
        }
        if (ev[1] === 'meta') {
          const serverNames = Array.isArray(data.servers) ? data.servers : [];
          const label = serverNames.length
            ? serverNames.join('、')
            : (data.server || '无 MCP');
          out.meta.textContent = `${label} · ${data.tools} 个工具`;
          if (turnPhase === 'connecting' || turnPhase === 'waiting') {
            setTurnPhase('waiting', '等待模型响应…');
          }
          if (Array.isArray(data.tool_errors) && data.tool_errors.length) {
            toast('部分 MCP 服务器工具加载失败：' + data.tool_errors.join('；'));
          }
        } else if (ev[1] === 'compaction') {
          const id = data.id ? String(data.id) : '';
          if (id && data.status === 'none') {
            out.flow.querySelectorAll('.agent-inject-step').forEach(node => {
              if (node.dataset.compactionId === id) node.remove();
            });
          } else if (id) {
            agentUpsertInjectCard(out, {
              kind: 'compaction',
              id,
              status: data.status || 'running',
              mode: data.mode || 'summary',
              label: '上下文压缩',
              content: data.status === 'error'
                ? '上下文压缩失败'
                : '正在压缩上下文…',
              tag: data.status === 'error' ? '失败' : '压缩中',
            });
          }
          agentScrollIf(stick);
        } else if (ev[1] === 'inject') {
          agentRenderInjections(out, data.items || []);
          agentScrollIf(stick);
        } else if (ev[1] === 'steer') {
          flushAgentAnswers(out);
          const pendingSteer = agentFindPendingSteer(out, data);
          if (pendingSteer) {
            agentMarkSteerDelivered(
              pendingSteer, data.ts || '', data.id || '');
          } else {
            agentSteerStep(out, data.content || '', data.ts || '',
              false, data.id || '');
          }
          agentScrollIf(stick);
        } else if (ev[1] === 'context') {
          state.contextData = data;
          state.contextModel = state.model;
          if (active) {
            agentSyncState(state);
            updateAgentContextMeter();
          }
        } else if (ev[1] === 'reasoning') {
          if (turnPhase !== 'thinking') setTurnPhase('thinking', '模型正在思考…');
          const think = agentEnsureThink(out);
          agentThinkText(think).textContent += data.text || '';
          agentUpdateThinkPreview(think);
          agentScrollIf(stick);
        } else if (ev[1] === 'tool_pending') {
          flushAgentAnswers(out);
          setTurnPhase('tool_args', `准备调用 ${data.name || '工具'}…`);
          let card = agentFindToolCard(cards, data);
          if (!card) {
            card = agentToolCard(data.name, {}, out, '准备中…', data.index);
            cards.push(card);
          } else {
            agentToolStatus(card, '准备中…');
          }
          agentScrollIf(stick);
        } else if (ev[1] === 'tool') {
          flushAgentAnswers(out);
          setTurnPhase('tool_running', `正在调用 ${data.name || '工具'}…`);
          let card = agentFindToolCard(cards, data);
          if (!card) {
            card = agentToolCard(data.name, data.arguments, out, '执行中…', data.index);
            cards.push(card);
          } else {
            card.name = data.name || card.name;
            card.args = data.arguments || {};
            card.details._args = card.args;
            const hint = agentToolArgHint(card.name, card.args);
            card.label.textContent = '调用工具 · ' + agentToolLabel(card.name) +
              (hint ? ' · ' + hint : '');
            card.pre.textContent = JSON.stringify(card.args, null, 2);
            agentToolStatus(card, '执行中…');
          }
          agentScrollIf(stick);
        } else if (ev[1] === 'tool_result') {
          const card = agentFindToolCard(cards, data);
          if (card) {
            card.done = true;
            card.details.dataset.isError = data.is_error ? '1' : '0';
            renderAgentToolResult(card, data.name || card.name,
              data.text, data.is_error);
            if (data.is_error) {
              card.details.classList.add('err');
              agentToolStatus(card, '失败');
            } else {
              agentToolStatus(card, '完成');
            }
          }
          setTurnPhase('waiting', data.is_error
            ? `${data.name} 调用失败，继续生成…`
            : `${data.name} 已完成，继续生成…`);
          agentScrollIf(stick);
        } else if (ev[1] === 'token') {
          if (turnPhase !== 'answer') setTurnPhase('answer', '');
          acc += data.text || '';
          const a = agentEnsureAnswer(out);
          a.raw += data.text || '';
          a.body.dataset.raw = a.raw;
          scheduleStreamMarkdown(a.body, a.raw);
          if (active) updateAgentContextMeter(acc);
          agentScrollIf(stick);
        } else if (ev[1] === 'done') {
          sawDone = true;
          setTurnPhase('ended', '');
          if (data.stopped) out.failed = 'stopped';
          acc = data.text || acc;
          const a = agentEnsureAnswer(out);
          if (data.text) a.raw = data.text;
          flushAgentAnswers(out);
          if (data.usage) {
            state.usage = data.usage;
            state.usageModel = state.model;
            if (data.session_usage) {
              state.sessionUsage = data.session_usage;
              state.sessionUsageModel = state.model;
            }
            if (active) {
              agentSyncState(state);
              updateAgentContextMeter();
            }
          }
          agentScrollIf(stick);
        } else if (ev[1] === 'error') {
          sawError = true;
          setTurnPhase('ended', '');
          out.failed = true;
          const a = agentEnsureAnswer(out);
          a.raw = '错误：' + (data.error || '未知错误');
          flushStreamMarkdown(a.body, a.raw);
          agentScrollIf(stick);
        }
      }
    }
    if (!sawDone && !sawError) {
      // reader 正常 EOF 但没有终态事件：不能显示成“未完成”，要明确提示连接中断。
      out.failed = true;
      const a = agentEnsureAnswer(out);
      const notice = '连接中断：未收到完成事件';
      a.raw = a.raw ? a.raw + '\n\n' + notice : notice;
      flushStreamMarkdown(a.body, a.raw);
    } else if (sawDone && !sawError && !acc && !out.failed && !cards.length) {
      // 正常 done 但没有任何文本或工具结果：按空响应处理，不显示“未完成”。
      out.failed = true;
      const a = agentEnsureAnswer(out);
      a.raw = '模型未返回内容';
      flushStreamMarkdown(a.body, a.raw);
    }
    if (isActive()) updateAgentContextMeter();
  } catch (e) {
    const last = out.answers[out.answers.length - 1];
    if (e.name === 'AbortError') {
      out.failed = 'stopped';
      if (last) {
        last.raw += '（已停止）';
        flushStreamMarkdown(last.body, last.raw);
      }
    } else {
      out.failed = true;
      if (last) {
        last.raw += '\n\n出错：' + e.message;
        flushStreamMarkdown(last.body, last.raw);
      } else {
        const a = agentEnsureAnswer(out);
        a.raw = '出错：' + e.message;
        flushStreamMarkdown(a.body, a.raw);
      }
    }
  } finally {
    turnPhase = 'ended';
    clearInterval(idleTimer);
    clearInterval(turnTimer);
    out.turn.classList.remove('running');
    const elapsed = agentDuration(Date.now() - out.startedAt);
    if (out.failed === 'stopped') out.title.textContent = `已停止 · 用时 ${elapsed}`;
    else if (out.failed) out.title.textContent = `失败 · 用时 ${elapsed}`;
    else if (acc) out.title.textContent = `已完成 · 用时 ${elapsed}`;
    else out.title.textContent = `未完成 · 用时 ${elapsed}`;
    const persistedSteps = (() => {
      try { return agentCollectSteps(out); }
      catch (e) { return []; }
    })();
    // 没有最终回答但已经有工具/思考步骤的中断轮次也要保存时间线；
    // 模型上下文由后端单独保存，不能因此丢掉用户看到的执行记录。
    if (acc || persistedSteps.length) {
      state.history.push({
        role: 'assistant', content: acc, ts: nowStamp(),
        steps: persistedSteps, duration: elapsed,
        failed: out.failed || false,
      });
      state.historyTotal = Math.max(state.historyTotal,
        state.historyStart + state.history.length);
    }
    state.running = false;
    state.starting = false;
    state.abort = null;
    state.status = '';
    state.turnOut = null;
    if (out.status) {
      out.status.textContent = '';
      out.status.title = '';
    }
    if (isActive()) {
      AGENT_ABORT = null;
      agentSyncState(state);
      agentRefreshControls(state);
      updateAgentContextMeter();
    }
    renderAgentSessions();
    renderConversationRail('agent');
    await saveAgentState(state);
    // 排队消息在当前轮次完全落盘后再自动发送，保持一次只运行一轮。
    agentKickQueue(state);
  }
}

function selectedChatConfig(name) {
  return CHAT_CONFIGS.find(c => c.name === name) || null;
}
function selectedServiceConfig(name) {
  return SERVICE_CONFIGS.find(c => c.name === name) || null;
}

function thinkingLabel(value) {
  const labels = { default: 'Default', off: '关闭', on: '开启',
                   low: '低', medium: '中', high: '高',
                   minimal: '最低', max: '最高', xhigh: '超高' };
  return Object.hasOwn(labels, value) ? labels[value] : value;
}

function thinkingAvailable(info) {
  if (!info || info.supported === false) return false;
  if (info.reasoning_efforts && Object.keys(info.reasoning_efforts).length) return true;
  if (Array.isArray(info.values) && info.values.length) return true;
  return info.supported === true;
}

function fillThinkingSelect(select, info) {
  if (!select) return;
  const old = select.value;
  if (!info || info.supported === false) {
    select.innerHTML = '';
    return;
  }
  let values = info.reasoning_efforts && typeof info.reasoning_efforts === 'object'
    ? Object.keys(info.reasoning_efforts)
    : (Array.isArray(info.values) ? info.values.map(String) : []);
  if (!values.length) {
    if (info.supported === true) values = ['off', 'low', 'medium', 'high'];
    else {
      select.innerHTML = '';
      return;
    }
  }
  values = [...new Set(values.filter(Boolean))];
  // Default 表示不传思考等级，总是放在第一项，和 DSH 的模型菜单一致。
  if (values.includes('default')) values = values.filter(v => v !== 'default');
  values.unshift('default');
  select.replaceChildren(...values.map(v => new Option(thinkingLabel(v), v)));
  select.value = old && values.includes(old) ? old : 'default';
}

function estimateTextTokens(text) {
  return Math.ceil(String(text || '').length / 4);
}

function estimateMessagesTokens(messages) {
  let n = 0;
  (messages || []).forEach(m => {
    const c = m && m.content;
    if (Array.isArray(c)) c.forEach(part => {
      if (part && part.type === 'image_url') n += 1200;
      else n += estimateTextTokens((part && part.text) || '');
    });
    else n += estimateTextTokens(c || '');
  });
  return n;
}

function usageTokenLabel(n) {
  if (typeof n !== 'number' || !isFinite(n)) return '—';
  if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
  if (n >= 1000) return (n / 1000).toFixed(1) + 'K';
  return String(Math.round(n));
}

function usageInputTokens(usage) {
  if (!usage) return null;
  if (typeof usage.prompt_tokens === 'number') return usage.prompt_tokens;
  const uncached = typeof usage.uncached_input_tokens === 'number'
    ? usage.uncached_input_tokens : 0;
  const read = typeof usage.cache_read_tokens === 'number' ? usage.cache_read_tokens : 0;
  const write = typeof usage.cache_write_tokens === 'number' ? usage.cache_write_tokens : 0;
  if (uncached + read + write > 0) return uncached + read + write;
  return null;
}

function usageHitText(usage) {
  if (!usage || typeof usage.cache_hit !== 'number') return '缓存 —';
  const pct = Math.max(0, Math.min(100, usage.cache_hit * 100));
  const shown = usage.cache_hit >= 1 ? 100 : Math.min(99.9, pct);
  return '缓存命中 ' + (shown === 100 ? '100' : shown.toFixed(1)) + '%';
}

function usagePairHTML(usage) {
  if (!usage) return '';
  const input = usageInputTokens(usage);
  const output = typeof usage.completion_tokens === 'number'
    ? usage.completion_tokens : null;
  if (input === null && output === null) return '';
  return `<b>${usageTokenLabel(input)}</b> / <b>${usageTokenLabel(output)}</b>`;
}

function usageDockHTML(label, usage) {
  const pair = usagePairHTML(usage);
  return pair ? `${label} ${pair}` : '';
}

function cacheHitPercent(usage) {
  if (!usage || typeof usage.cache_hit !== 'number') return null;
  if (usage.cache_hit >= 1) return 100;
  return Math.min(99.9, Math.max(0, usage.cache_hit * 100));
}

function statusContextValues(kind) {
  const c = kind === 'chat'
    ? (selectedChatConfig($('#chatConfig').value) || {})
    : (AGENT_MODELS.find(x => x.name === $('#agentModel').value) || {});
  const data = kind === 'chat' ? CHAT_CONTEXT_DATA : AGENT_CONTEXT_DATA;
  const total = Number(data ? data.total : (c.context || 1000000)) || 1000000;
  const output = Number(data ? data.output : (c.output || 256000)) || 0;
  let used = data ? Math.max(0, Number(data.used) || 0) : 0;
  if (!data) {
    used = estimateMessagesTokens(kind === 'chat' ? HISTORY : AGENT_HISTORY);
    if (kind === 'agent') {
      let chars = 0;
      agentSelectedToolObjects().forEach(tool => {
        chars += JSON.stringify(tool).length;
      });
      used += Math.ceil(chars / 4);
    }
  }
  return {
    used, total, output,
    contextDefault: c.context_default !== false,
    outputDefault: c.output_default !== false,
  };
}

function usageDetailHTML(label, usage) {
  if (!usage) return '';
  const input = usageInputTokens(usage);
  const output = typeof usage.completion_tokens === 'number'
    ? usage.completion_tokens : null;
  const hit = typeof usage.cache_hit === 'number' ? usageHitText(usage) : '缓存 —';
  const rows = [
    `${label}输入 <b>${usageTokenLabel(input)}</b>，输出 <b>${usageTokenLabel(output)}</b>`,
    `缓存读 <b>${usageTokenLabel(usage.cache_read_tokens)}</b>，` +
      `未缓存输入 <b>${usageTokenLabel(usage.uncached_input_tokens)}</b>，` +
      `缓存写 <b>${usageTokenLabel(usage.cache_write_tokens)}</b>`,
  ];
  if (typeof usage.turns === 'number') rows.push(`累计 <b>${usage.turns}</b> 次请求`);
  rows.push(hit);
  return rows.join('<br>');
}

function openStatusDetail(kind, anchor, which) {
  const usage = kind === 'chat' ? CHAT_USAGE : AGENT_USAGE;
  const sessionUsage = kind === 'chat' ? CHAT_SESSION_USAGE : AGENT_SESSION_USAGE;
  const pop = el('div', 'popmenu');
  const detail = el('div', 'popdetail');
  if (which === 'context') {
    const v = statusContextValues(kind);
    const pct = Math.max(0, Math.min(100, v.used / v.total * 100));
    pop.appendChild(el('div', 'pophead', '上下文占用'));
    detail.innerHTML =
      `已用 <b>${contextLabel(v.used, false)}</b> / 上限 ` +
      `<b>${contextLabel(v.total, v.contextDefault)}</b>（${pct.toFixed(1)}%）<br>` +
      `输出上限 <b>${contextLabel(v.output, v.outputDefault)}</b><br>` +
      `按字符数估算，图片按固定视觉 token 计，不是供应商计费值。`;
  } else if (which === 'cache') {
    pop.appendChild(el('div', 'pophead', '缓存命中'));
    detail.innerHTML =
      (usageDetailHTML('本轮', usage) || '本轮暂无缓存统计') +
      '<br><br>' +
      (usageDetailHTML('会话', sessionUsage) || '会话暂无缓存统计') +
      '<br>命中率 = 缓存读 /（未缓存输入 + 缓存读 + 缓存写）。';
  } else {
    pop.appendChild(el('div', 'pophead', 'Token 用量'));
    detail.innerHTML =
      (usageDetailHTML('本轮', usage) || '本轮暂无用量统计') +
      '<br><br>' +
      (usageDetailHTML('会话', sessionUsage) || '会话暂无累计统计');
  }
  pop.appendChild(detail);
  openPopover(anchor, pop);
}

function renderContextMeter(id, used, total, output, contextDefault, outputDefault,
                            cacheUsage, sessionUsage) {
  const box = $(id);
  if (!box) return;
  const kind = id.indexOf('chat') >= 0 ? 'chat' : 'agent';
  total = Number(total) || 1000000;
  used = Math.max(0, Number(used) || 0);
  const pct = Math.max(0, Math.min(100, used / total * 100));
  box.className = 'statusdock' + (pct >= 95 ? ' err' : (pct >= 80 ? ' warn' : ''));
  box.innerHTML = '';
  const pctText = pct >= 10 ? pct.toFixed(0) + '%' : pct.toFixed(1) + '%';
  const ctx = el('button', 'dockitem dockctx');
  ctx.type = 'button';
  ctx.title = `上下文 ≈ ${contextLabel(used, false)} / ` +
              `${contextLabel(total, contextDefault)}`;
  ctx.innerHTML = `<span class="ring" style="--pct:${pct.toFixed(2)}"></span>` +
                  `<span>${pctText}</span>`;
  ctx.onclick = () => openStatusDetail(kind, ctx, 'context');
  box.appendChild(ctx);
  const cachePct = cacheHitPercent(cacheUsage);
  const cachePctSession = cacheHitPercent(sessionUsage);
  const selected = kind === 'agent'
    ? (AGENT_MODELS.find(x => x.name === $('#agentModel').value) || {})
    : (selectedChatConfig($('#chatConfig').value) || {});
  const ollamaBackend = selected.backend === 'ollama';
  box.appendChild(el('span', 'docksep'));
  const cache = el('button', 'dockitem dockcache');
  cache.type = 'button';
  cache.title = (cachePct !== null || cachePctSession !== null)
    ? '缓存命中率（本轮 / 会话）'
    : (ollamaBackend ? 'Ollama 不提供缓存命中统计'
      : '当前后端或本轮没有提供缓存统计');
  // 和输入/输出 token 一样并列显示本轮与会话，避免只有一个数字时看不出统计范围。
  const cacheText = pct => pct === null ? '—'
    : (pct >= 100 ? '100%' : pct.toFixed(1) + '%');
  cache.innerHTML = `缓存命中 本轮 <b>${cacheText(cachePct)}</b> · ` +
                    `会话 <b>${cacheText(cachePctSession)}</b>`;
  cache.onclick = () => openStatusDetail(kind, cache, 'cache');
  box.appendChild(cache);

  box.appendChild(el('span', 'docksep'));
  const usage = el('button', 'dockitem dockusage');
  usage.type = 'button';
  usage.title = '本轮 / 会话的输入 / 输出 token';
  // 三个指标固定渲染：没有本轮或会话数据时也保留占位。
  usage.innerHTML = (usageDockHTML('本轮', cacheUsage) || '本轮 <b>—</b>') +
                    ' · ' +
                    (usageDockHTML('会话', sessionUsage) || '会话 <b>—</b>');
  usage.onclick = () => openStatusDetail(kind, usage, 'usage');
  box.appendChild(usage);
}

function updateChatContextMeter(extra) {
  const c = selectedChatConfig($('#chatConfig').value) || {};
  if (CHAT_CONTEXT_DATA) {
    renderContextMeter('#chatContextMeter', CHAT_CONTEXT_DATA.used,
                       CHAT_CONTEXT_DATA.total, CHAT_CONTEXT_DATA.output,
                       c.context_default !== false, c.output_default !== false,
                       CHAT_USAGE, CHAT_SESSION_USAGE);
    return;
  }
  const total = c.context || 1000000;
  const output = c.output || 256000;
  const used = estimateMessagesTokens(HISTORY) + estimateTextTokens(extra || '');
  renderContextMeter('#chatContextMeter', used, total, output,
                     c.context_default !== false, c.output_default !== false,
                     CHAT_USAGE, CHAT_SESSION_USAGE);
}

function updateAgentContextMeter(extra) {
  const m = AGENT_MODELS.find(x => x.name === $('#agentModel').value) || {};
  if (AGENT_CONTEXT_DATA) {
    renderContextMeter('#agentContextMeter', AGENT_CONTEXT_DATA.used,
                       AGENT_CONTEXT_DATA.total, AGENT_CONTEXT_DATA.output,
                       m.context_default !== false, m.output_default !== false,
                       AGENT_USAGE, AGENT_SESSION_USAGE);
    return;
  }
  const total = m.context || 1000000;
  const output = m.output || 256000;
  let toolsChars = 0;
  agentSelectedToolObjects().forEach(tool => {
    toolsChars += JSON.stringify(tool).length;
  });
  const used = estimateMessagesTokens(AGENT_HISTORY) +
               estimateTextTokens(extra || '') + Math.ceil(toolsChars / 4);
  renderContextMeter('#agentContextMeter', used, total, output,
                     m.context_default !== false, m.output_default !== false,
                     AGENT_USAGE, AGENT_SESSION_USAGE);
}

