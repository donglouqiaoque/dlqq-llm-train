function agentToolCard(name, args, out, status, index) {
  const details = el('details', 'agent-step agent-tool-step');
  details.dataset.tool = name || '';
  details.dataset.ts = nowStamp();
  details._args = args || {};
  details.open = false;
  const summary = el('summary', 'agent-step-head');
  const labelText = agentToolLabel(name);
  const hint = agentToolArgHint(name, args);
  const label = el('span', 'agent-step-label',
    '调用工具 · ' + labelText + (hint ? ' · ' + hint : ''));
  label.title = hint || name || '';
  const statusEl = el('span', 'agent-step-status', status || '');
  summary.appendChild(el('span', 'agent-step-icon', '🔧'));
  summary.appendChild(label);
  summary.appendChild(statusEl);
  summary.appendChild(el('span', 'agent-step-time', details.dataset.ts));
  const argsBox = el('details', 'agent-tool-args-wrap');
  argsBox.appendChild(el('summary', '', '调用参数'));
  const pre = el('pre', 'agent-tool-args', JSON.stringify(args || {}, null, 2));
  argsBox.appendChild(pre);
  const result = el('div', 'agent-tool-result');
  details.appendChild(summary);
  details.appendChild(argsBox);
  details.appendChild(result);
  out.flow.appendChild(details);
  return { details, summary, label, statusEl, pre, result, name, index, args };
}

function agentToolStatus(card, status) {
  card.statusEl.textContent = status || '';
  card.statusEl.className = 'agent-step-status' +
    (status === '完成' ? ' ok' : status === '失败' ? ' err' : '');
  if (card.details) card.details.dataset.status = status || '';
}

// 上下文注入行：顶部显示本轮 Agent 请求注入的系统提示词、工具、AGENTS.md、工作区、时间等。
function agentInjectCard(item) {
  const compaction = item.kind === 'compaction';
  const kindClass = item.kind === 'system_prompt' ? ' agent-system-prompt-step'
    : item.kind === 'tool_definitions' ? ' agent-tool-definitions-step'
      : item.kind === 'tools' ? ' agent-tool-change-step' : '';
  const details = el('details', 'agent-step agent-inject-step' +
    (compaction ? ' agent-compaction-step' : '') + kindClass);
  // DSH 的 compaction marker 默认折叠；摘要正文展开后按 Markdown 显示。
  details.open = false;
  if (item.id) details.dataset.compactionId = String(item.id);
  const compactionRunning = compaction && item.status === 'running';
  const compactionFailed = compaction && item.status === 'error';
  const ts = item.ts || nowStamp();
  item.ts = ts;
  details.dataset.ts = ts;
  details._injectItem = item;
  const filter = el('summary', 'agent-step-head');
  let mark = '📥';
  let label = '上下文注入 · ' + (item.label || item.kind || '上下文');
  if (compaction) {
    const mode = item.mode || 'summary';
    mark = compactionRunning ? '⏳' : (compactionFailed ? '⚠️' :
      (mode === 'prune' ? '✂️' : '🗜️'));
    label = compactionRunning ? '上下文压缩'
      : compactionFailed ? '上下文压缩失败'
        : mode === 'prune' ? '工具结果裁剪'
          : mode === 'trim' ? '历史裁剪'
            : '上下文压缩';
  } else if (item.kind === 'system_prompt') {
    mark = '📄';
    label = '上下文注入 · 系统提示词';
  } else if (item.kind === 'tool_definitions') {
    mark = '🧰';
    label = '上下文注入 · 工具定义';
  } else if (item.kind === 'tools') {
    mark = '🧰';
    label = '上下文注入 · 工具变更';
  } else if (item.kind === 'model_switch') {
    mark = '🔁';
    label = '上下文注入 · 模型切换';
  }
  filter.appendChild(el('span', 'agent-step-icon', mark));
  filter.appendChild(el('span', 'agent-step-label', label));
  if (compaction) {
    const mode = item.mode || 'summary';
    const counts = compactionRunning ? (item.tag || '压缩中…')
      : compactionFailed ? (item.tag || '失败')
        : mode === 'summary'
          ? (item.items
              ? `已压缩 ${item.items} 项` + (item.tokens ? ` · 约 ${usageTokenLabel(item.tokens)}` : '')
              : '模型上下文 checkpoint')
          : (mode === 'prune'
              ? (item.pruned_items ? `已裁剪 ${item.pruned_items} 项` : '仅裁剪工具结果')
              : '未生成摘要');
    filter.appendChild(el('span', 'agent-inject-tag', counts));
  } else {
    filter.appendChild(el('span', 'agent-inject-tag',
      item.tag || (item.added === false ? '历史前缀' : '本次注入')));
  }
  const content = String(item.content || '');
  if (!compaction) {
    filter.appendChild(el('span', 'agent-inject-size',
      content ? `${content.length} 字符` : '无内容'));
  }
  filter.appendChild(el('span', 'agent-step-time', ts));
  details.appendChild(filter);
  if (item.note) details.appendChild(el('div', 'agent-inject-note', item.note));
  if (compaction) {
    const body = el('div', 'agent-inject-body agent-compaction-body body');
    if (content && typeof renderMarkdown === 'function') {
      renderMarkdown(body, content);
    } else {
      body.textContent = content || '（无内容）';
    }
    details.appendChild(body);
  } else {
    details.appendChild(el('pre', 'agent-inject-body', content || '（无内容）'));
  }
  return details;
}

function agentUpsertInjectCard(out, item) {
  if (!out || !out.flow || !item || typeof item !== 'object') return null;
  const id = item.id ? String(item.id) : '';
  if (id) {
    const existing = [...out.flow.querySelectorAll('.agent-inject-step')]
      .find(node => node.dataset.compactionId === id);
    if (existing) {
      const fresh = agentInjectCard(item);
      existing.replaceWith(fresh);
      return fresh;
    }
  }
  const card = agentInjectCard(item);
  out.flow.appendChild(card);
  return card;
}

function agentRenderInjections(out, items) {
  if (!out || !out.flow) return;
  if (!Array.isArray(items) || !items.length) return;
  items.forEach(item => {
    if (item && typeof item === 'object') agentUpsertInjectCard(out, item);
  });
}

function agentRequestId() {
  if (window.crypto && typeof window.crypto.randomUUID === 'function') {
    return window.crypto.randomUUID();
  }
  return 'steer-' + Date.now().toString(36) + '-' +
    Math.random().toString(36).slice(2, 10);
}

function agentPendingHost(out) {
  if (!out) return null;
  if (!out.pendingBox) {
    out.pendingBox = el('div', 'agent-pending-steers');
    // pending 插话放在当前回答 flow 之后，不进入 answer flow，避免
    // agentEnsureAnswer() 把插话当成 segment 边界。
    if (out.turn) out.turn.appendChild(out.pendingBox);
    else out.flow.appendChild(out.pendingBox);
  }
  return out.pendingBox;
}

function agentSteerStep(out, content, ts, pending, requestId) {
  if (!out || !out.flow) return null;
  const wrap = el('div', 'agent-step agent-steer-step' + (pending ? ' pending' : ''));
  const stamp = ts || nowStamp();
  wrap.dataset.ts = stamp;
  if (requestId) wrap.dataset.requestId = requestId;
  wrap._content = content;
  wrap._out = out;
  const head = el('div', 'agent-steer-head');
  head.appendChild(el('span', 'agent-steer-label', '插话'));
  const status = el('span', 'agent-steer-status',
    pending ? '注入中…' : '已注入');
  head.appendChild(status);
  wrap.appendChild(head);
  const body = el('div', 'agent-steer-body');
  const parts = contentParts(content);
  if (parts.text) body.appendChild(el('span', '', parts.text));
  appendMessageImages(body, parts.images);
  wrap.appendChild(body);
  wrap.appendChild(el('div', 'agent-steer-time', stamp));
  const host = pending ? agentPendingHost(out) : out.flow;
  host.appendChild(wrap);
  return wrap;
}

function agentMarkSteerDelivered(wrap, ts, requestId) {
  if (!wrap) return;
  wrap.classList.remove('pending');
  if (requestId) wrap.dataset.requestId = requestId;
  if (ts) {
    wrap.dataset.ts = ts;
    const time = wrap.querySelector('.agent-steer-time');
    if (time) time.textContent = ts;
  }
  const status = wrap.querySelector('.agent-steer-status');
  if (status) status.textContent = '已注入';
  // claim 后把插话移入真实 transcript 末尾，后续 token 才会从插话下面开始。
  const out = wrap._out;
  if (out && out.flow && wrap.parentNode !== out.flow) {
    out.flow.appendChild(wrap);
  }
}

function agentFindPendingSteer(out, data) {
  if (!out || !out.flow) return null;
  const host = out.turn || out.flow;
  const bubbles = [...host.querySelectorAll('.agent-steer-step.pending')];
  const id = String(data.id || '');
  if (id) {
    const byId = bubbles.find(wrap => wrap.dataset.requestId === id);
    if (byId) return byId;
  }
  const ts = String(data.ts || '');
  const content = data.content;
  return bubbles.find(wrap => (ts && wrap.dataset.ts === ts) ||
    (contentParts(wrap._content).text === contentParts(content).text)) || null;
}

// 把实时时间线序列化到 assistant 历史项里，只供 UI 重开时重建，不参与模型上下文。
function agentCollectSteps(out) {
  const steps = [];
  if (!out || !out.flow) return steps;
  Array.from(out.flow.children).forEach(node => {
    if (!node || !node.classList) return;
    if (node.classList.contains('agent-inject-step') && node._injectItem) {
      steps.push({
        type: 'inject', item: node._injectItem,
        ts: node.dataset.ts || node._injectItem.ts || '',
      });
    } else if (node.classList.contains('agent-think')) {
      const text = Array.from(node.querySelectorAll('.think-text'))
        .map(item => item.textContent || '').join('\n\n');
      if (text) steps.push({ type: 'think', text, ts: node.dataset.ts || '' });
    } else if (node.classList.contains('agent-tool-step')) {
      const result = node.querySelector('.agent-tool-result');
      steps.push({
        type: 'tool', name: node.dataset.tool || '',
        args: node._args || {},
        text: result ? (result.dataset.raw || '') : '',
        isError: node.dataset.isError === '1',
        status: node.dataset.status ||
          (node.classList.contains('err') ? '失败' : '完成'),
        ts: node.dataset.ts || '',
      });
    } else if (node.classList.contains('agent-answer')) {
      const raw = node.dataset.raw || '';
      if (raw) steps.push({ type: 'answer', raw, ts: node.dataset.time || '' });
    } else if (node.classList.contains('agent-steer-step')) {
      // pending 插话还没进入模型上下文；等 SSE steer 确认后再写入可恢复步骤。
      if (!node.classList.contains('pending')) {
        steps.push({ type: 'user', content: node._content || '', ts: node.dataset.ts || '' });
      }
    }
  });
  return steps;
}

function agentAppendSavedAnswer(out, raw, ts, forceNew) {
  let a = null;
  if (forceNew) {
    const body = el('div', 'agent-step agent-answer body');
    body.dataset.raw = '';
    body.dataset.time = ts || '';
    out.flow.appendChild(body);
    a = { body, raw: '' };
    out.answers.push(a);
  } else {
    a = agentEnsureAnswer(out);
  }
  a.raw = raw || '';
  a.body.dataset.raw = a.raw;
  a.body.dataset.time = ts || '';
  if (typeof renderMarkdown === 'function') renderMarkdown(a.body, a.raw);
  else a.body.textContent = a.raw;
}

function agentRenderSavedTurn(m, index, container) {
  const out = agentMsg('assistant', '', m.ts, index, container);
  out.turn.classList.remove('running');
  let hasAnswer = false;
  (m.steps || []).forEach(step => {
    if (!step || typeof step !== 'object') return;
    if (step.type === 'inject') {
      const item = Object.assign({}, step.item || {});
      if (step.ts) item.ts = step.ts;
      out.flow.appendChild(agentInjectCard(item));
    } else if (step.type === 'think') {
      const ts = step.ts || nowStamp();
      const details = el('details', 'agent-step agent-think');
      details.open = false;
      details.dataset.ts = ts;
      const summary = el('summary', 'agent-step-head');
      summary.appendChild(el('span', 'agent-step-icon', '🧠'));
      summary.appendChild(el('span', 'agent-step-label', '思考'));
      summary.appendChild(el('span', 'agent-step-time', ts));
      details.appendChild(summary);
      const flow = el('div', 'think-flow');
      flow.appendChild(el('div', 'think-text', step.text || ''));
      details.appendChild(flow);
      details._think = { box: details, flow };
      out.flow.appendChild(details);
      agentUpdateThinkPreview(details._think);
    } else if (step.type === 'tool') {
      const status = step.status || (step.isError ? '失败' : '完成');
      const card = agentToolCard(step.name || '工具', step.args || {},
        out, status, 0);
      card.details.dataset.ts = step.ts || card.details.dataset.ts || '';
      card.details._args = step.args || {};
      const timeEl = card.summary.querySelector('.agent-step-time');
      if (timeEl) timeEl.textContent = step.ts || '';
      card.done = true;
      card.details.dataset.isError = step.isError ? '1' : '0';
      renderAgentToolResult(card, step.name || '工具', step.text || '',
        !!step.isError);
      if (step.isError) card.details.classList.add('err');
      agentToolStatus(card, status);
    } else if (step.type === 'image') {
      const wrap = el('div', 'agent-step agent-image-step');
      const image = el('img');
      image.src = step.url || '';
      image.alt = '导入图片';
      image.title = '点击查看大图';
      image.loading = 'lazy';
      wrap.appendChild(image);
      out.flow.appendChild(wrap);
    } else if (step.type === 'user') {
      agentSteerStep(out, step.content || '', step.ts || '');
    } else if (step.type === 'answer') {
      if (!step.raw) return;
      agentAppendSavedAnswer(out, step.raw, step.ts, true);
      hasAnswer = true;
    }
  });
  if (!hasAnswer && m.content) {
    agentAppendSavedAnswer(out, m.content, m.ts);
  }
  const duration = m.duration ? ` · 用时 ${m.duration}` : '';
  if (m.label) out.title.textContent = m.label;
  else if (m.failed === 'stopped') out.title.textContent = `已停止${duration}`;
  else if (m.failed) out.title.textContent = `失败${duration}`;
  else out.title.textContent = `已完成${duration}`;
}

function agentFindToolCard(cards, data) {
  if (data.index !== undefined && data.index !== null) {
    const byIndex = cards.find(c => c.index === data.index && !c.done);
    if (byIndex) return byIndex;
  }
  return [...cards].reverse().find(c => c.name === data.name && !c.done);
}

function agentAtBottom() {
  const box = $('#agentBox');
  return box.scrollHeight - box.scrollTop - box.clientHeight < 80;
}

function agentScrollIf(stick) {
  if (!stick) return;
  const box = $('#agentBox');
  box.scrollTop = box.scrollHeight;
}

/* ---------------- 流式 Markdown：约 100ms 节流渲染，done 后再完整渲染 KaTeX ---------------- */
const STREAM_MD_TIMERS = new WeakMap();
const STREAM_MD_RAWS = new WeakMap();

function keepStreamBottom(target) {
  const box = target && target.closest ? target.closest('.msgs') : null;
  if (!box) return;
  if (box.scrollHeight - box.scrollTop - box.clientHeight < 160) {
    box.scrollTop = box.scrollHeight;
  }
}

function scheduleStreamMarkdown(target, raw) {
  if (!target) return;
  STREAM_MD_RAWS.set(target, raw);
  if (typeof renderMarkdown !== 'function') {
    target.textContent = raw;
    return;
  }
  if (STREAM_MD_TIMERS.has(target)) return;
  const timer = setTimeout(() => {
    STREAM_MD_TIMERS.delete(target);
    const latest = STREAM_MD_RAWS.get(target) || '';
    renderMarkdown(target, latest, { streaming: true });
    keepStreamBottom(target);
  }, 100);
  STREAM_MD_TIMERS.set(target, timer);
}

function flushStreamMarkdown(target, raw) {
  if (!target) return;
  target.dataset.raw = raw || '';
  const timer = STREAM_MD_TIMERS.get(target);
  if (timer) {
    clearTimeout(timer);
    STREAM_MD_TIMERS.delete(target);
  }
  STREAM_MD_RAWS.delete(target);
  if (typeof renderMarkdown === 'function') renderMarkdown(target, raw || '');
  else target.textContent = raw || '';
}

function flushAgentAnswers(out) {
  if (!out) return;
  out.answers.forEach(seg => {
    seg.body.dataset.raw = seg.raw;
    flushStreamMarkdown(seg.body, seg.raw);
  });
}

function mergeSessionList(list) {
  if (!Array.isArray(list)) return;
  const byId = new Map((SESSIONS || []).map(s => [s.id, s]));
  list.forEach(s => { if (s && s.id) byId.set(s.id, s); });
  SESSIONS = [...byId.values()].sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
}

function agentEnsureState(id) {
  if (!id) return null;
  let state = AGENT_STATES.get(id);
  if (!state) {
    state = {
      id, history: [], contextData: null, usage: null, sessionUsage: null,
      root: null, abort: null, running: false, loaded: false, status: '',
      backgroundRunning: false, backgroundTimer: null,
      workspaceId: '', model: '', server: '', mcpEnabled: true, tools: [],
      mcpServers: {}, mcpInitialized: false, localTools: null,
      contextModel: '', usageModel: '', sessionUsageModel: '',
      thinking: 'default',
      historyStart: 0, historyTotal: 0, historyHasMore: false,
      historyOutline: [], historyLoading: false, needsRender: false,
      images: [], files: [], starting: false,
      draftText: '', draftCaretStart: 0, draftCaretEnd: 0, draftScrollTop: 0,
      imagePending: 0, filePending: 0,
      interrupted: null,
      queue: [],
      lazyArmed: false, lastScrollTop: 0, programmaticScroll: false,
    };
    AGENT_STATES.set(id, state);
  }
  return state;
}

function agentStateRoot(state) {
  if (!state.root) state.root = el('div', 'agent-view');
  return state.root;
}

function agentSyncState(state) {
  if (!state) return;
  AGENT_HISTORY = state.history;
  // 旧模型留下的 last_context / last_usage 不能当成新模型的当前轮统计；
  // 会话累计 token 保留（跨模型仍有效），但缓存命中率不再混用。
  AGENT_CONTEXT_DATA = (state.contextData &&
    (!state.contextData.model || !state.model ||
     state.contextData.model === state.model)) ? state.contextData : null;
  AGENT_USAGE = (state.usage &&
    (!state.usage.model || !state.model ||
     state.usage.model === state.model) &&
    (!state.usageModel || !state.model ||
     state.usageModel === state.model)) ? state.usage : null;
  let sessionUsage = state.sessionUsage;
  if (sessionUsage && state.sessionUsageModel && state.model &&
      state.sessionUsageModel !== state.model) {
    sessionUsage = { ...sessionUsage, cache_hit: null, cache_measured: false };
  }
  AGENT_SESSION_USAGE = sessionUsage;
  AGENT_ABORT = state.abort;
  renderAgentQueue(state);
}

function agentAttachState(state) {
  if (!state) return;
  const host = $('#agentBox');
  host.replaceChildren(agentStateRoot(state));
}

function agentSetStatus(state, text) {
  if (!state) return;
  state.status = text || '';
  const out = state.turnOut;
  if (out && out.status) {
    out.status.textContent = state.status;
    out.status.title = state.status;
  }
}

function agentClearInterruptedNotice(state) {
  if (!state || !state.root) return;
  state.root.querySelectorAll('.agent-interrupted').forEach(node => node.remove());
}

function agentRenderInterruptedNotice(state) {
  if (!state || !state.interrupted || !state.root) return;
  agentClearInterruptedNotice(state);
  const info = state.interrupted;
  const box = el('div', 'agent-interrupted');
  const text = (info.started_tool_calls
    ? `上次运行被中断，已保存到步骤边界（${info.started_tool_calls} 个工具调用可能未完成）。`
    : '上次运行被中断，已保存到步骤边界。') +
    '可以继续发送消息，未完成的工具结果会按“结果未知”处理。';
  box.appendChild(el('span', 'agent-interrupted-text', text));
  const cont = el('button', 'agent-continue', '继续执行');
  cont.type = 'button';
  cont.title = '用新的 Agent 轮次继续未完成任务';
  cont.onclick = () => {
    state.interrupted = null;
    agentClearInterruptedNotice(state);
    if (state.running || state.starting) return;
    agentSend({
      continueText: '继续执行未完成的任务。如果任务已经完成，请明确说明已完成，不要重复调用工具。',
    });
  };
  box.appendChild(cont);
  state.root.appendChild(box);
}

function agentRefreshControls(state) {
  if (!state || CURRENT_AGENT_SESSION !== state.id) return;
  const out = state.turnOut;
  if (out && out.status) {
    out.status.textContent = state.status || '';
    out.status.title = state.status || '';
  }
  renderComposerPrimary('agent');
  updateModelButton('agent');
}

function agentQueued(state) {
  if (!state) return [];
  if (!Array.isArray(state.queue)) state.queue = [];
  return state.queue;
}

function renderAgentQueue(state) {
  const bar = $('#agentQueueBar');
  if (!bar) return;
  if (!state || CURRENT_AGENT_SESSION !== state.id) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const items = agentQueued(state);
  bar.replaceChildren();
  bar.hidden = !items.length;
  if (!items.length) return;
  bar.appendChild(el('div', 'agent-queue-head', `排队消息 · ${items.length} 条`));
  items.forEach((item, index) => {
    const row = el('div', 'agent-queue-item');
    const label = el('span', 'agent-queue-text',
      `排队 ${index + 1}：${(item.text || '').replace(/\s+/g, ' ').slice(0, 100)}` +
      (item.images && item.images.length ? ` · ${item.images.length} 张图片` : ''));
    row.appendChild(label);
    const textOnly = !item.images?.length && !(typeof item.content === 'string' &&
      item.content.includes('[附件]')) &&
      (typeof item.content === 'string' ||
       (Array.isArray(item.content) &&
        item.content.every(part => part && part.type === 'text')));
    const edit = el('button', '', '改');
    edit.type = 'button';
    edit.title = textOnly ? '编辑排队消息' : '包含非文本内容，暂不支持编辑';
    edit.disabled = !textOnly;
    edit.onclick = async () => {
      if (!textOnly) return;
      const value = await askText({
        title: '编辑排队消息', desc: '', value: item.text || '',
        placeholder: '输入排队消息', confirmText: '保存',
      });
      if (value === null) return;
      const clean = String(value || '').trim();
      if (!clean) return;
      item.text = clean;
      item.content = clean;
      renderAgentQueue(state);
    };
    row.appendChild(edit);
    const remove = el('button', '', '×');
    remove.type = 'button';
    remove.title = '删除排队消息';
    remove.onclick = () => {
      items.splice(index, 1);
      renderAgentQueue(state);
    };
    row.appendChild(remove);
    if (state.running && state.id === CURRENT_AGENT_SESSION) {
      const steer = el('button', '', '插话');
      steer.type = 'button';
      steer.title = '把这条排队消息插话到当前运行轮次';
      steer.onclick = async () => {
        const requestId = agentRequestId();
        const pending = state.turnOut
          ? agentSteerStep(state.turnOut, item.content, item.ts, true, requestId)
          : null;
        const posted = await agentPostSteer(
          state, item.content, item.ts, requestId);
        if (!posted || !posted.accepted) {
          // 只有仍是 pending 时才移除；不要误删已经由 SSE claim 的节点。
          if (pending && pending.classList.contains('pending')) pending.remove();
          return toast('当前轮次已结束，稍后作为普通消息发送');
        }
        items.splice(index, 1);
        renderAgentQueue(state);
        toast('已插话，将在当前步骤结束后注入');
      };
      row.appendChild(steer);
    }
    bar.appendChild(row);
  });
}

async function agentPostSteer(state, content, ts, requestId) {
  if (!state || !state.id) return null;
  try {
    const resp = await fetch(`/api/agent/inbox?t=${TOKEN}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: state.id, content, ts: ts || nowStamp(),
        request_id: requestId || '',
      }),
    });
    if (!resp.ok) return null;
    return await resp.json();
  } catch (e) {
    return null;
  }
}

function enqueueAgentMessage(state, text) {
  const content = userMessageContent(text, 'agent');
  const item = {
    text,
    content,
    ts: nowStamp(),
    images: imageDraft('agent').slice(),
  };
  agentQueued(state).push(item);
  clearImages('agent');
  clearFiles('agent');
  renderAgentQueue(state);
  return item;
}

function agentKickQueue(state) {
  if (!state || CURRENT_AGENT_SESSION !== state.id ||
      state.running || state.starting || state.backgroundRunning) return;
  if (!$('#agentModel') || !$('#agentModel').value) return;
  const first = agentQueued(state)[0];
  if (!first) return;
  if (contentParts(first.content).images.length && !modelHasImages('agent')) return;
  const next = agentQueued(state).shift();
  renderAgentQueue(state);
  setTimeout(() => {
    if (CURRENT_AGENT_SESSION === state.id &&
        !state.running && !state.starting) {
      agentSend({ queued: next });
    }
  }, 0);
}

function agentApplyStateOptions(state) {
  if (state.model && [...$('#agentModel').options].some(o => o.value === state.model)) {
    $('#agentModel').value = state.model;
  }
  if (state.thinking) $('#agentThinking').value = state.thinking;
  if ($('#agentMcpEnabled')) {
    $('#agentMcpEnabled').checked = state.mcpEnabled !== false;
  }
  agentEnsureMcpState(state);
  const enabled = agentMcpEnabledServers(state);
  if (!AGENT_TOOL_SERVER || !enabled.includes(AGENT_TOOL_SERVER)) {
    AGENT_TOOL_SERVER = enabled[0] || (AGENT_SERVERS[0] ? AGENT_SERVERS[0].id : '');
  }
  fillAgentMcpToolSource();
  renderAgentMcpServers();
  renderAgentLocalTools();
  updateAgentThinking();
  updateModelButton('agent');
  renderAgentMcpButton();
  agentSyncState(state);
  // 预加载所有已启用服务器的工具，保证按钮计数和上下文估算准确。
  Promise.all(enabled.map(sid => agentEnsureServerToolsInState(state, sid)))
    .then(() => {
      if (CURRENT_AGENT_SESSION !== state.id) return;
      renderAgentMcpButton();
      updateAgentContextMeter();
    }).catch(() => {});
  if (AGENT_TOOL_SERVER) {
    loadAgentTools(AGENT_TOOL_SERVER).catch(() => {});
  } else {
    AGENT_TOOLS = [];
    AGENT_SELECTED_TOOLS = new Set();
    renderAgentTools();
  }
}

function agentHasUserMessage(state) {
  return !!(state && Array.isArray(state.history) &&
    state.history.some(m => m && m.role === 'user'));
}

async function saveAgentState(state) {
  if (!state || !state.id || state.deleted) return;
  // 空草稿不落盘：只有真正发送过用户消息的 Agent 会话才保存。修改
  // MCP/模型等设置不应在列表里制造“新会话”。
  if (!agentHasUserMessage(state)) return;
  const mcp = agentEnsureMcpState(state);
  const enabledServers = Object.keys(mcp).filter(sid =>
    mcp[sid] && mcp[sid].enabled && AGENT_SERVERS.some(s => s.id === sid));
  const mcpTools = {};
  const mcpAvailableTools = {};
  Object.keys(mcp).forEach(sid => {
    const entry = mcp[sid] || {};
    const tools = entry.tools || [];
    // 只保存已初始化的工具选择：空数组表示“启用但一个都没选”，未初始化则留空让下次默认全选。
    if (entry.initialized || tools.length) mcpTools[sid] = tools.slice();
    if (Array.isArray(entry.availableTools)) {
      mcpAvailableTools[sid] = entry.availableTools.slice();
    }
  });
  const flatTools = [];
  enabledServers.forEach(sid => {
    (mcp[sid].tools || []).forEach(name => {
      if (!flatTools.includes(name)) flatTools.push(name);
    });
  });
  state.server = enabledServers[0] || '';
  state.tools = flatTools;
  const payload = (history, queue) => ({
    id: state.id,
    kind: 'agent',
    workspace_id: state.workspaceId || CURRENT_AGENT_WORKSPACE,
    history,
    history_start: state.historyStart,
    queue,
    model: state.model || '',
    server: state.server,
    servers: enabledServers,
    tools: flatTools,
    mcp_enabled: state.mcpEnabled !== false,
    mcp_servers: enabledServers,
    mcp_tools: mcpTools,
    mcp_available_tools: mcpAvailableTools,
    local_tools: agentSelectedLocalTools(state),
    thinking: state.thinking || 'default',
  });
  const post = async (history, queue) => api('sessions', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload(history, queue)),
  });
  const stripSteps = list => (Array.isArray(list) ? list.map(m => {
    if (!m || typeof m !== 'object') return m;
    const copy = { ...m };
    delete copy.steps;
    return copy;
  }) : []);
  let r = null;
  try {
    r = await post(state.history, agentQueued(state));
  } catch (e) {
    console.error('Agent 会话保存失败，准备去掉 UI steps 重试', e);
  }
  if (!r || !Array.isArray(r.sessions)) {
    // 某些历史步骤里可能残留不可序列化/DOM 引用；会话本身必须保住。
    try {
      r = await post(stripSteps(state.history), []);
    } catch (e) {
      console.error('Agent 会话保存失败', e);
    }
  }
  if (r) {
    if (r.sessions) mergeSessionList(r.sessions);
    if (r.workspaces) WORKSPACES = r.workspaces;
    if (r.session && r.session.title) state.title = r.session.title;
    if (CURRENT_AGENT_SESSION === state.id && state.title) {
      $('#agentSessionTitle').textContent = state.title;
    }
  }
  renderAgentWorkspaces();
}

function agentShowState(state) {
  if (!state) return;
  composerFlush('agent');
  exitComposerFullscreen('agent');
  CURRENT_AGENT_SESSION = state.id;
  try { localStorage.setItem('dlqq-agent-session', state.id); } catch (e) {}
  if (state.workspaceId) CURRENT_AGENT_WORKSPACE = state.workspaceId;
  const meta = SESSIONS.find(s => s.id === state.id);
  if (meta && meta.title) state.title = meta.title;
  agentAttachState(state);
  agentSyncState(state);
  if (state.needsRender) {
    renderHistoryPreservingLive('agent', state);
    state.needsRender = false;
  }
  fillSessionSelect('agent', state.id);
  $('#agentSessionTitle').textContent = state.title || '';
  agentApplyStateOptions(state);
  agentRefreshControls(state);
  updateAgentContextMeter();
  renderImagePreviews('agent');
  renderFileChips('agent');
  composerActivate('agent', state);
  agentRenderInterruptedNotice(state);
  renderAgentMcpButton();
  renderAgentLocalTools();
  const box = $('#agentBox');
  box.scrollTop = box.scrollHeight;
  renderAgentWorkspaces();
  renderConversationRail('agent');
  scrollConversationToBottom('agent');
}

function agentDuration(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  if (sec < 60) return `${sec} 秒`;
  return `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`;
}

function agentVisibleTools() {
  const input = $('#agentToolSearch');
  const q = (input ? input.value : '').trim().toLowerCase();
  if (!q) return AGENT_TOOLS;
  return AGENT_TOOLS.filter(t =>
    (t.name || '').toLowerCase().includes(q) ||
    (t.public_name || '').toLowerCase().includes(q) ||
    (t.description || '').toLowerCase().includes(q));
}

function agentLocalAvailableNames() {
  return (AGENT_LOCAL_TOOLS || []).map(t => String(t.name || '')).filter(Boolean);
}

function agentEnsureLocalToolState(state) {
  if (!state) return [];
  const available = agentLocalAvailableNames();
  if (!available.length) return [];
  if (!Array.isArray(state.localTools)) {
    // 旧会话和新建会话没有该字段：RAGFlow 内置工具可用时默认全选。
    state.localTools = available.slice();
  } else {
    const ok = new Set(available);
    state.localTools = state.localTools.filter(name => ok.has(name));
  }
  return state.localTools.slice();
}

function agentSelectedLocalTools(state) {
  return agentEnsureLocalToolState(state);
}

function renderAgentLocalTools() {
  const box = $('#agentLocalToolList');
  if (!box) return;
  const state = composerState('agent');
  box.innerHTML = '';
  if (!AGENT_LOCAL_TOOLS.length) {
    box.innerHTML = '<div class="muted">未启用（设置 RAGFLOW_API_KEY 后可用）</div>';
    return;
  }
  const selected = new Set(agentEnsureLocalToolState(state));
  AGENT_LOCAL_TOOLS.forEach(t => {
    const row = el('label', 'agent-tool-item');
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = selected.has(t.name);
    cb.onchange = () => {
      if (!state) return;
      const current = new Set(agentSelectedLocalTools(state));
      if (cb.checked) current.add(t.name);
      else current.delete(t.name);
      state.localTools = [...current];
      saveAgentState(state);
      renderAgentLocalTools();
      renderAgentMcpButton();
      updateAgentContextMeter();
    };
    row.appendChild(cb);
    row.appendChild(el('span', '', t.label || t.name || ''));
    row.title = t.description || t.name || '';
    box.appendChild(row);
  });
}

function renderAgentTools() {
  const box = $('#agentToolList');
  const tools = agentVisibleTools();
  box.innerHTML = '';
  if (!AGENT_TOOLS.length) {
    box.innerHTML = '<div class="muted">没有可用工具</div>';
  } else if (!tools.length) {
    box.innerHTML = '<div class="muted">没有匹配的工具</div>';
  } else {
    tools.forEach(t => {
      const row = el('label', 'agent-tool-item');
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = AGENT_SELECTED_TOOLS.has(t.name);
      cb.onchange = () => {
        if (cb.checked) AGENT_SELECTED_TOOLS.add(t.name);
        else AGENT_SELECTED_TOOLS.delete(t.name);
        syncAgentToolState();
        updateAgentToolCount();
      };
      row.appendChild(cb);
      row.appendChild(el('span', '', t.public_name || t.name || ''));
      row.title = (t.description || '') +
        (t.name && t.public_name && t.public_name !== t.name
          ? '\nMCP 工具：' + t.name : '');
      box.appendChild(row);
    });
  }
  updateAgentToolCount();
}

function syncAgentToolState() {
  const state = composerState('agent');
  if (!state || !AGENT_TOOL_SERVER) return;
  const mcp = agentEnsureMcpState(state);
  let entry = mcp[AGENT_TOOL_SERVER];
  if (!entry) {
    entry = { enabled: false, tools: [], initialized: false };
    mcp[AGENT_TOOL_SERVER] = entry;
  }
  entry.tools = [...AGENT_SELECTED_TOOLS];
  entry.initialized = true;
  saveAgentState(state);
}

function updateAgentToolCount() {
  const total = AGENT_TOOLS.length;
  const picked = AGENT_SELECTED_TOOLS.size;
  const shown = agentVisibleTools().length;
  const searching = !!($('#agentToolSearch') && $('#agentToolSearch').value.trim());
  const meta = AGENT_TOOL_SERVER ? agentServerMeta(AGENT_TOOL_SERVER) : null;
  const prefix = meta ? `${meta.name || meta.id} · ` : '';
  $('#agentToolsCount').textContent = total
    ? `${prefix}已选 ${picked} / ${total}` + (searching ? ` · 匹配 ${shown}` : '')
    : (meta ? `${prefix}没有工具` : '');
  renderAgentMcpButton();
  renderComposerPrimary('agent');
  updateAgentContextMeter();
}

async function loadAgentTools(serverId) {
  AGENT_TOOL_SERVER = serverId || '';
  AGENT_TOOLS = [];
  AGENT_SELECTED_TOOLS = new Set();
  if ($('#agentToolSearch')) $('#agentToolSearch').value = '';
  if (!serverId) {
    renderAgentTools();
    return;
  }
  const state = composerState('agent');
  const sessionId = CURRENT_AGENT_SESSION;
  const tools = await agentLoadServerTools(serverId);
  // 等待期间可能已切换会话，旧会话的工具列表不能覆盖当前界面。
  if (sessionId !== CURRENT_AGENT_SESSION || AGENT_TOOL_SERVER !== serverId) return;
  AGENT_TOOLS = tools;
  const mcp = state ? agentEnsureMcpState(state) : {};
  const entry = mcp[serverId];
  if (entry) {
    const oldAvailable = Array.isArray(entry.availableTools)
      ? entry.availableTools.slice() : null;
    if (!entry.initialized) {
      entry.tools = tools.map(t => t.name).filter(Boolean);
      entry.initialized = true;
    } else {
      const available = new Set(tools.map(t => t.name));
      const selected = (entry.tools || []).filter(name => available.has(name));
      if (oldAvailable) {
        tools.forEach(t => {
          if (t.name && !oldAvailable.includes(t.name) &&
              !selected.includes(t.name)) selected.push(t.name);
        });
      }
      entry.tools = selected;
    }
    entry.availableTools = tools.map(t => t.name).filter(Boolean);
    AGENT_SELECTED_TOOLS = new Set(entry.tools);
  } else {
    AGENT_SELECTED_TOOLS = new Set(tools.map(t => t.name));
  }
  renderAgentTools();
}

function updateAgentThinking() {
  // 配置加载/模型切换不能清空当前会话的上下文与 usage 快照；
  // 从当前 state 恢复后再渲染，避免状态栏数据无故消失。
  const state = CURRENT_AGENT_SESSION
    ? AGENT_STATES.get(CURRENT_AGENT_SESSION) : null;
  if (state) {
    agentSyncState(state);
  } else {
    AGENT_CONTEXT_DATA = null;
    AGENT_USAGE = null;
    AGENT_SESSION_USAGE = null;
  }
  const sel = $('#agentThinking');
  if (!sel) return;
  const m = AGENT_MODELS.find(x => x.name === $('#agentModel').value);
  const info = m ? { ...(m.thinking || {}),
                     reasoning_efforts: m.reasoning_efforts || null } : null;
  if (thinkingAvailable(info)) {
    fillThinkingSelect(sel, info);
    sel.disabled = false;
  } else {
    sel.innerHTML = '';
    sel.disabled = true;
  }
  updateModelButton('agent');
  updateAgentContextMeter();
  renderComposerPrimary('agent');
}

async function loadAgentConfigs() {
  const r = await api('agent/configs');
  const models = r.models || [];
  const servers = r.servers || [];
  AGENT_MODELS = models;
  AGENT_SERVERS = servers;
  AGENT_LOCAL_TOOLS = Array.isArray(r.local_tools) ? r.local_tools.slice() : [];
  MCP_STATUS = r.status || MCP_STATUS;
  const oldModel = $('#agentModel').value;
  const options = models.map(m => {
    const label = m.label || m.name;
    return new Option(m.backend === 'openai' ? label + '（API）' : label, m.name);
  });
  $('#agentModel').replaceChildren(...(options.length ? options : [new Option('（没有可用的 Agent 模型）', '')]));
  if (models.some(m => m.name === oldModel)) $('#agentModel').value = oldModel;
  const state = composerState('agent');
  if (state) {
    agentEnsureMcpState(state);
    for (const sid of agentMcpEnabledServers(state)) {
      await agentEnsureServerToolsInState(state, sid);
    }
    if (!AGENT_TOOL_SERVER || !agentMcpEnabledServers(state).includes(AGENT_TOOL_SERVER)) {
      AGENT_TOOL_SERVER = agentMcpEnabledServers(state)[0] ||
        (servers[0] ? servers[0].id : '');
    }
  }
  fillAgentMcpToolSource();
  renderAgentMcpServers();
  renderAgentLocalTools();
  updateAgentThinking();
  renderAgentMcpButton();
  if (AGENT_TOOL_SERVER) await loadAgentTools(AGENT_TOOL_SERVER);
  else renderAgentTools();
  renderAgentMcpButton();
  updateAgentContextMeter();
}

