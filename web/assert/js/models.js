function contextLabel(n, isDefault) {
  const v = n === 0 ? 0 : (Number(n) || 1000000);
  let text;
  if (v >= 1000000) text = (v / 1000000).toFixed(v % 1000000 ? 1 : 0) + 'M';
  else if (v >= 1000) text = (v / 1000).toFixed(v % 1000 ? 1 : 0) + 'K';
  else text = String(v);
  return text + (isDefault ? '（默认）' : '');
}

function modelCapacityLabel(n, isDefault) {
  return isDefault ? '未知（供应商默认）' : contextLabel(n, false);
}

function renderApiModels(models, ok, error) {
  renderProviderModels($('#apiModels'), models, error, true);
}

function renderProviderModels(box, models, error, editable) {
  box.innerHTML = '';
  if (error) {
    box.appendChild(el('div', 'muted', '检测失败：' + error));
    return;
  }
  models = models || [];
  if (!models.length) {
    box.innerHTML = '<div class="empty">启动时自动检测，或点【检测模型】</div>';
    return;
  }
  models.forEach(m => {
    const row = el('div', 'sigrow');
    const name = el('span', 'name', m.title || m.name || '');
    const tool = el('span', 'muted',
      m.kind === 'embedding' ? '类型：嵌入' :
      ('类型：对话 · 工具：' + (m.tool_use === 'native' ? '支持' :
        (m.tool_use === 'none' ? '不支持' : '未知'))));
    const input = (m.input_modalities || ['text']).includes('image')
      ? '输入：文本+图片' : '输入：文本';
    const think = m.thinking || {};
    let thinkText;
    if (m.kind === 'embedding') {
      thinkText = '思考：不适用';
    } else if (m.reasoning_efforts && Object.keys(m.reasoning_efforts).length) {
      thinkText = '思考：' + Object.keys(m.reasoning_efforts).map(thinkingLabel).join('/');
    } else if (think.supported === false) {
      thinkText = '思考：不支持';
    } else if (think.values && think.values.length) {
      thinkText = '思考：' + think.values.map(thinkingLabel).join('/');
    } else if (think.supported === true) {
      thinkText = '思考：未配置档位';
    } else {
      thinkText = '思考：未知';
    }
    const thinkEl = el('span', 'muted', thinkText);
    const ctxEl = el('span', 'muted',
      '上下文：' + modelCapacityLabel(m.context, m.context_default));
    const outEl = el('span', 'muted',
      '输出：' + modelCapacityLabel(m.output, m.output_default));
    row.appendChild(name);
    row.appendChild(tool);
    row.appendChild(el('span', 'muted', input));
    row.appendChild(thinkEl);
    row.appendChild(ctxEl);
    row.appendChild(outEl);
    if (editable) {
      if (API_MODEL_SELECTED === m.name) row.classList.add('selected');
      row.title = '点击编辑模型能力';
      row.onclick = () => selectApiModel(m);
    }
    box.appendChild(row);
  });
}

function modelEffortMap(m) {
  if (m && m.reasoning_efforts && typeof m.reasoning_efforts === 'object') {
    return { ...m.reasoning_efforts };
  }
  const info = (m && m.thinking) || {};
  if (Array.isArray(info.values) && info.values.length) {
    const out = Object.create(null);
    info.values.forEach(v => { out[v] = v === 'off' ? null : v; });
    return out;
  }
  return null;
}

function selectApiModel(m, toggle = true) {
  const card = $('#apiModelEdit');
  const item = OPENAI_APIS.find(a => a.id === API_EDIT_ID);
  if (toggle && API_MODEL_SELECTED === m.name && card.style.display !== 'none') {
    API_MODEL_SELECTED = null;
    card.style.display = 'none';
    renderApiModels((item || {}).models || []);
    return;
  }
  API_MODEL_SELECTED = m.name;
  card.style.display = '';
  $('#apiModelLabel').textContent = m.name;
  const ov = (API_MODEL_OVERRIDES || {})[m.name] || {};
  const context = ov.context != null ? ov.context : (m.context_default ? '' : m.context);
  const output = ov.output != null ? ov.output : (m.output_default ? '' : m.output);
  $('#apiModelContext').value = context;
  $('#apiModelContext').placeholder = m.context_default ? '供应商默认' : contextLabel(m.context, false);
  $('#apiModelOutput').value = output;
  $('#apiModelOutput').placeholder = m.output_default ? '供应商默认' : contextLabel(m.output, false);
  bindCustomChoice($('#apiModelOutputField'), $('#apiModelCustomOutputField'),
                   ov.output_field || 'max_tokens');
  $('#apiModelTool').value = ov.tool_use || m.tool_use || 'unknown';
  const inputs = ov.input_modalities || m.input_modalities || ['text'];
  $('#apiModelText').checked = inputs.includes('text');
  $('#apiModelImage').checked = inputs.includes('image');
  const efforts = Object.hasOwn(ov, 'reasoning_efforts') ? ov.reasoning_efforts : modelEffortMap(m);
  $('#apiModelReason').checked = !!efforts;
  renderReasonRows(efforts);
  renderApiModels((OPENAI_APIS.find(a => a.id === API_EDIT_ID) || {}).models || []);
}

const API_REASON_LEVELS = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];

function bindCustomChoice(select, custom, value, onChange) {
  const preset = [...select.options].some(option => option.value && option.value === value);
  select.value = preset ? value : '';
  custom.value = preset ? '' : value;
  custom.hidden = preset;
  select.onchange = () => {
    custom.hidden = !!select.value;
    if (!custom.hidden) custom.focus();
    if (onChange) onChange();
  };
  custom.oninput = onChange || null;
}

function addReasonRow(level, value) {
  const box = $('#apiModelReasonRows');
  const row = el('div', 'reasonrow');
  const sel = el('select', '', '');
  sel.setAttribute('aria-label', '档位名称');
  API_REASON_LEVELS.forEach(v => sel.add(new Option(v, v)));
  sel.add(new Option('自定义…', ''));
  const custom = el('input', 'reason-name');
  custom.type = 'text';
  custom.placeholder = '自定义档位名称';
  custom.setAttribute('aria-label', custom.placeholder);
  const input = el('input', 'reason-value');
  input.type = 'text';
  input.placeholder = 'API 参数值';
  input.setAttribute('aria-label', input.placeholder);
  input.value = value ?? '';
  input.disabled = level === 'off';
  let previous = level;
  bindCustomChoice(sel, custom, level, () => {
    const next = sel.value || custom.value.trim();
    input.disabled = next === 'off';
    if (input.disabled) input.value = '';
    else if (!input.value || input.value === previous) input.value = next;
    previous = next;
  });
  const del = el('button', '', '删除');
  del.onclick = () => row.remove();
  row.appendChild(sel);
  row.appendChild(custom);
  row.appendChild(input);
  row.appendChild(del);
  box.appendChild(row);
  $('#apiModelReasonState').textContent = '已配置';
}

function renderReasonRows(efforts) {
  const box = $('#apiModelReasonRows');
  box.innerHTML = '';
  if (!efforts) {
    $('#apiModelReasonState').textContent = '未启用';
    return;
  }
  Object.entries(efforts).forEach(([level, value]) => {
    if (level !== 'default') addReasonRow(level, value);
  });
  if (!box.children.length) addReasonRow('off', null);
  $('#apiModelReasonState').textContent = '已启用';
}

function readReasonRows() {
  const out = Object.create(null);
  $('#apiModelReasonRows').querySelectorAll('.reasonrow').forEach(row => {
    const level = row.querySelector('select').value || row.querySelector('.reason-name').value.trim();
    if (!level) throw new Error('请填写自定义档位名称');
    if (level === 'default') throw new Error('default 是供应商默认档位，请换一个名称');
    if (Object.hasOwn(out, level)) throw new Error('档位名称重复：' + level);
    out[level] = level === 'off' ? null : row.querySelector('.reason-value').value.trim() || null;
  });
  if (!Object.keys(out).length) throw new Error('请添加档位，或取消启用推理等级');
  return out;
}

async function saveApiModel() {
  if (!API_EDIT_ID || !API_MODEL_SELECTED) return toast('先选择一个模型');
  const outputField = $('#apiModelOutputField').value || $('#apiModelCustomOutputField').value.trim();
  if (!outputField) return toast('请填写最大输出的请求字段名');
  let efforts = null;
  if ($('#apiModelReason').checked) {
    try { efforts = readReasonRows(); }
    catch (err) { return toast(err.message); }
  }
  const modalities = [];
  if ($('#apiModelText').checked) modalities.push('text');
  if ($('#apiModelImage').checked) modalities.push('image');
  const override = {
    context: $('#apiModelContext').value.trim() || null,
    output: $('#apiModelOutput').value.trim() || null,
    output_field: outputField,
    tool_use: $('#apiModelTool').value,
    input_modalities: modalities,
    reasoning_efforts: efforts,
  };
  if (!override.input_modalities.length) return toast('至少选择一种输入类型');
  return persistApiModel(override);
}

function resetApiModel() {
  return persistApiModel(null);
}

async function persistApiModel(override) {
  const apiId = API_EDIT_ID;
  const modelName = API_MODEL_SELECTED;
  if (!apiId || !modelName) return toast('先选择一个模型');
  const r = await api('openai/model', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_id: apiId, model: modelName, override: override || {} }),
  });
  if (!r.ok) return toast((override ? '保存失败：' : '恢复失败：') + (r.error || '未知错误'));
  const item = OPENAI_APIS.find(a => a.id === apiId);
  if (item) {
    item.models = r.models || item.models;
    item.model_overrides = r.overrides || {};
    if (apiId === API_EDIT_ID) {
      API_MODEL_OVERRIDES = item.model_overrides;
      const model = item.models.find(m => m.name === modelName);
      if (!override && model && API_MODEL_SELECTED === modelName) selectApiModel(model, false);
      else renderApiModels(item.models);
    }
  }
  await loadChatConfigs();
  await loadAgentConfigs();
  toast(override ? '模型设置已保存' : '已恢复检测值');
}

function apiFillForm(item) {
  API_EDIT_ID = item ? (item.id || '') : '';
  API_MODEL_SELECTED = null;
  API_MODEL_OVERRIDES = (item && item.model_overrides) || {};
  const card = $('#apiModelEdit');
  if (card) card.style.display = 'none';
  $('#apiName').value = item ? (item.name || '') : '';
  $('#apiBaseURL').value = item ? (item.base_url || '') : '';
  $('#apiKeyEnv').value = item ? (item.api_key_env || '') : '';
  $('#apiKeyState').textContent = item
    ? (item.api_key_env
        ? (item.key_set ? '环境变量已设置' : '环境变量未设置')
        : '无需 Key')
    : '';
  renderApiModels(item ? (item.models || []) : [], item ? item.ok : false,
                  item ? item.error : '');
  $('#apiTestState').innerHTML = '';
  $('#apiState').textContent = item
    ? (item.ok ? `已检测 ${ (item.models || []).length } 个模型`
               : (item.error ? '检测失败' : '未检测'))
    : '新配置未保存';
}

function apiReadForm() {
  return {
    id: API_EDIT_ID,
    name: $('#apiName').value.trim(),
    base_url: $('#apiBaseURL').value.trim(),
    api_key_env: $('#apiKeyEnv').value.trim(),
  };
}

async function loadApiConfigs(preferredId) {
  const r = await api('openai/configs');
  OPENAI_APIS = r.apis || [];
  const sel = $('#apiSelect');
  const old = preferredId !== undefined ? preferredId : sel.value;
  sel.innerHTML = '<option value="">（新配置）</option>' + OPENAI_APIS.map(a =>
    `<option value="${a.id}">${a.name}</option>`).join('');
  const pick = OPENAI_APIS.some(a => a.id === old) ? old
    : (OPENAI_APIS[0] ? OPENAI_APIS[0].id : '');
  sel.value = pick;
  apiFillForm(OPENAI_APIS.find(a => a.id === pick) || null);
}

async function detectOpenAIApis() {
  try {
    const r = await api('openai/detect', { method: 'POST' });
    if (!r.ok) toast('API 检测失败：' + (r.error || '未知错误'));
  } catch (e) {
    toast('API 检测失败：' + e.message);
  }
}

async function saveApiConfig() {
  const item = apiReadForm();
  if (!item.name) return toast('请填写 API 名称');
  if (!item.base_url) return toast('请填写 Base URL');
  const list = OPENAI_APIS.map(a => ({
    id: a.id, name: a.name, base_url: a.base_url, api_key_env: a.api_key_env,
  }));
  const idx = API_EDIT_ID ? list.findIndex(x => x.id === API_EDIT_ID) : -1;
  if (idx >= 0) list[idx] = item;
  else list.push(item);
  const r = await api('openai/configs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ apis: list }),
  });
  if (!r.ok) return toast('保存失败：' + (r.error || '未知错误'));
  OPENAI_APIS = r.apis || [];
  const saved = OPENAI_APIS.find(a => a.name === item.name);
  await loadApiConfigs(saved ? saved.id : '');
  await loadChatConfigs();
  await loadAgentConfigs();
  toast('API 配置已保存并检测模型');
}

async function deleteApiConfig() {
  if (!API_EDIT_ID) return toast('当前不是已保存的 API');
  if (!confirm('删除这个 API 配置？')) return;
  const list = OPENAI_APIS.filter(a => a.id !== API_EDIT_ID);
  const r = await api('openai/configs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ apis: list.map(a => ({
      id: a.id, name: a.name, base_url: a.base_url, api_key_env: a.api_key_env,
    })) }),
  });
  if (!r.ok) return toast('删除失败：' + (r.error || '未知错误'));
  await loadApiConfigs('');
  await loadChatConfigs();
  await loadAgentConfigs();
  toast('已删除');
}

async function detectCurrentApi() {
  const item = apiReadForm();
  const box = $('#apiTestState');
  box.textContent = '检测中…';
  try {
    const r = await api('openai/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api: item }),
    });
    if (!r.ok) {
      box.textContent = '失败：' + (r.error || '未知错误');
      return;
    }
    const models = r.models || [];
    renderApiModels(models, true, '');
    box.textContent = models.length
      ? `检测成功，可用模型 ${models.length} 个`
      : '检测成功，但 /models 没有返回模型';
    if (item.id) {
      // 三段刷新互相独立：Agent 配置失败不能阻止 Chat/API 模型列表刷新。
      try { await loadApiConfigs(item.id); }
      catch (e) { console.error('[api-detect] reload api', e && (e.stack || e)); }
      try { await loadChatConfigs(); }
      catch (e) { console.error('[api-detect] reload chat', e && (e.stack || e)); }
      try { await loadAgentConfigs(); }
      catch (e) { console.error('[api-detect] reload agent', e && (e.stack || e)); }
    }
  } catch (e) {
    console.error('[api-detect]', e && (e.stack || e));
    box.textContent = '失败：' + e.message;
  }
}

function agentMsg(role, text, ts, historyIndex, container, avatar) {
  const parts = contentParts(text);
  text = parts.text;
  const state = container ? null : AGENT_STATES.get(CURRENT_AGENT_SESSION);
  const host = container || $('#agentBox');
  const box = state ? agentStateRoot(state) : host;
  if (state && CURRENT_AGENT_SESSION === state.id) {
    if (box.parentNode !== host) host.replaceChildren(box);
  }
  const empty = box.querySelector('.empty');
  if (empty) empty.remove();
  const wrap = el('div', 'msg ' + (role === 'user' ? 'user' : 'bot agent-msg'));
  if (historyIndex !== undefined && historyIndex !== null) {
    wrap.dataset.historyIndex = String(historyIndex);
  }
  wrap.appendChild(el('div', 'avatar', avatar ||
    (role === 'user' ? (container ? 'QQ' : '你') : 'AI')));
  let body = null;
  let bubble = null;
  let turn = null;
  let title = null;
  let status = null;
  let meta = null;
  let flow = null;
  if (role === 'user') {
    bubble = el('div', 'bubble');
    body = el('div', 'body', text || '');
    appendMessageImages(body, parts.images);
    bubble.appendChild(body);
    const umeta = el('div', 'meta');
    umeta.appendChild(el('span', '', ts || (container ? '' : nowStamp())));
    bubble.appendChild(umeta);
    wrap.appendChild(bubble);
  } else {
    turn = el('div', 'agent-turn collapsed');
    const head = el('button', 'agent-turn-head');
    head.type = 'button';
    head.title = '折叠/展开思考和工具调用';
    head.setAttribute('aria-expanded', 'false');
    head.appendChild(el('span', 'agent-turn-caret'));
    title = el('span', 'agent-turn-title', '运行中…');
    status = el('span', 'agent-turn-status');
    meta = el('span', 'agent-turn-meta');
    head.appendChild(title);
    head.appendChild(status);
    head.appendChild(meta);
    head.onclick = () => {
      turn.classList.toggle('collapsed');
      head.setAttribute('aria-expanded',
        turn.classList.contains('collapsed') ? 'false' : 'true');
    };
    turn.appendChild(head);
    flow = el('div', 'agent-flow');
    turn.appendChild(flow);
    wrap.appendChild(turn);
  }
  box.appendChild(wrap);
  host.scrollTop = host.scrollHeight;
  return { body, bubble, turn, title, status, meta, flow, answers: [], startedAt: Date.now() };
}

function agentEnsureThink(out) {
  let last = out.flow.lastElementChild;
  if (!last || !last.classList.contains('agent-think')) {
    const details = el('details', 'agent-step agent-think');
    details.open = false;
    const ts = nowStamp();
    details.dataset.ts = ts;
    const summary = el('summary', 'agent-step-head');
    summary.appendChild(el('span', 'agent-step-icon', '🧠'));
    summary.appendChild(el('span', 'agent-step-label', '思考'));
    summary.appendChild(el('span', 'agent-step-time', ts));
    details.appendChild(summary);
    const flow = el('div', 'think-flow');
    details.appendChild(flow);
    details._think = { box: details, flow };
    out.flow.appendChild(details);
    last = details;
  }
  return last._think;
}

function agentEnsureAnswer(out) {
  let last = out.flow.lastElementChild;
  if (!last || !last.classList.contains('agent-answer')) {
    last = el('div', 'agent-step agent-answer body');
    last.dataset.raw = '';
    last.dataset.time = nowStamp();
    out.flow.appendChild(last);
    out.answers.push({ body: last, raw: '' });
  }
  return out.answers[out.answers.length - 1];
}

function agentThinkText(think) {
  let last = think.flow.lastElementChild;
  if (!last || !last.classList.contains('think-text')) {
    last = el('div', 'think-text');
    think.flow.appendChild(last);
  }
  return last;
}

// 折叠状态只显示思考内容的最后一行；展开后交给完整 think-flow。
function agentThinkPreviewText(think) {
  if (!think || !think.flow) return '';
  // 先保留原始换行，按行取最后一条非空内容。不能先把换行折叠成空格，
  // 也不能按句号/问号切分，否则预览会显示半句话并随标点跳变。
  const text = Array.from(think.flow.querySelectorAll('.think-text'))
    .map(node => node.textContent || '').join('\n');
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  let last = lines.length ? lines[lines.length - 1] : text.trim();
  if (!last) return '';
  // 长行保留开头并在末尾省略，和输入框/代码预览的阅读方向一致。
  return last.length > 110 ? last.slice(0, 110) + '…' : last;
}

function agentUpdateThinkPreview(think) {
  if (!think || !think.box) return;
  const summary = think.box.querySelector('summary');
  if (!summary) return;
  let preview = summary.querySelector('.agent-think-preview');
  if (!preview) {
    preview = el('span', 'agent-think-preview');
    const time = summary.querySelector('.agent-step-time');
    summary.insertBefore(preview, time || null);
    think.box._preview = preview;
  }
  preview.textContent = agentThinkPreviewText(think);
  preview.title = preview.textContent;
}

const TOOL_LABELS = {
  ragflow_llm_search: 'RAGFlow 大模型检索',
  ragflow_search: '检索 RAGFlow', ragflow_list_datasets: 'RAGFlow 知识库',
  dlqq_read_file: '读取文件', dlqq_read_bin_file: '读取二进制',
  dlqq_read_office_file: '读取 Office',
  dlqq_create_file: '创建文件', dlqq_overwrite_file: '覆盖文件',
  dlqq_append_file: '追加内容', dlqq_clear_file: '清空文件',
  dlqq_delete_file: '删除文件', dlqq_rename_file: '重命名文件',
  dlqq_move_file: '移动文件', dlqq_copy_file: '复制文件',
  dlqq_replace_text_in_file: '替换文本', dlqq_remove_text_in_file: '删除文本',
  dlqq_replace_lines_in_file: '替换行', dlqq_remove_lines_in_file: '删除行',
  dlqq_insert_text_in_file: '插入文本', dlqq_replace_text_in_dir: '批量替换',
  dlqq_list_dir_files: '列出目录', dlqq_list_dir_tree: '目录树',
  dlqq_search_file: '查找文件', dlqq_search_dir: '查找目录',
  dlqq_search_text_in_file: '搜索文件', dlqq_search_text_in_dir: '搜索目录',
  dlqq_run_command: '执行命令', dlqq_run_powershell: 'PowerShell',
  dlqq_run_pwsh: 'PowerShell 7', dlqq_build_project: '构建项目',
  dlqq_get_tool_list: '工具列表', dlqq_get_mcp_properties: 'MCP 配置',
  dlqq_set_mcp_properties: '设置 MCP 配置',
  dlqq_get_current_time: '当前时间', dlqq_get_tools_env: '开发环境',
  dlqq_get_cwd_path: '当前目录', dlqq_get_command_list: '后台命令',
  dlqq_get_command_log: '命令日志',
  dlqq_write_bin_file: '写入二进制', dlqq_convert_office_file: '转换 Office',
  dlqq_zip: '压缩', dlqq_unzip: '解压',
};

function agentToolLabel(name) {
  // 模型侧 MCP 工具名是 mcp__<server>__<raw>；TOOL_LABELS 的键是原始工具名。
  // 必须先解析公共名再查表，否则已知工具永远命中不到中文映射。
  let raw = String(name || '');
  let server = '';
  if (raw.startsWith('mcp__')) {
    const rest = raw.slice(5);
    const sep = rest.indexOf('__');
    if (sep > 0) {
      server = rest.slice(0, sep);
      raw = rest.slice(sep + 2);
    }
  }
  const label = TOOL_LABELS[raw];
  if (label) return label;
  // 未知工具仍显示原始名；多服务器重名时再补充服务器名，避免默认把
  // 已知中文标题拉长成“读取文件 · dlqq-mcp”。
  if (server) return `${raw} · ${server}`;
  // 未知工具保留原始下划线；把下划线替换成空格会让 qq_send_file
  // 之类的工具名看起来像少了标识符分隔符。
  return raw.replace(/^dlqq_/, '') || '工具';
}

function agentToolPath(args) {
  if (!args || typeof args !== 'object') return '';
  for (const key of ['file_path', 'path', 'dir_path', 'directory',
                     'source_path', 'target_path', 'file']) {
    const value = args[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

function agentToolShortPath(path) {
  const parts = String(path || '').split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : '';
}

function agentToolArgHint(name, args) {
  if (!args || typeof args !== 'object') return '';
  if (args.command) return String(args.command).replace(/\s+/g, ' ').slice(0, 46);
  if (args.question) return String(args.question).slice(0, 46);
  if (args.query) return String(args.query).slice(0, 46);
  if (args.pattern) return String(args.pattern).slice(0, 46);
  if (args.ssid) return String(args.ssid).slice(0, 46);
  const path = agentToolPath(args);
  return path ? agentToolShortPath(path) : '';
}

function toolResultHead(icon, title, meta, badges) {
  const head = el('div', 'tool-result-head');
  head.appendChild(el('span', 'agent-step-icon', icon || '📄'));
  const name = el('span', 'tool-result-title', title || '返回结果');
  name.title = title || '';
  head.appendChild(name);
  (badges || []).forEach(item => {
    if (!item || !item.text) return;
    head.appendChild(el('span', 'tool-result-badge' +
      (item.kind ? ' ' + item.kind : ''), item.text));
  });
  if (meta) head.appendChild(el('span', 'tool-result-meta', meta));
  return head;
}

function toolRawDetails(text) {
  const wrap = el('details', 'tool-raw');
  wrap.appendChild(el('summary', '', '查看原始返回'));
  const pre = el('pre', 'tool-text');
  pre.textContent = String(text || '');
  wrap.appendChild(pre);
  return wrap;
}

function toolDiffLines(text) {
  const lines = String(text || '').split(/\r?\n/);
  const body = [];
  let adds = 0;
  let dels = 0;
  for (const line of lines) {
    let m = /^([+-])\s*(\d+)\s*\|\s?(.*)$/.exec(line);
    if (m) {
      body.push({ kind: m[1] === '+' ? 'add' : 'del', ln: m[2], text: m[3],
                  sign: m[1] });
      if (m[1] === '+') adds += 1; else dels += 1;
      continue;
    }
    m = /^\s+(\d+)\s*\|\s?(.*)$/.exec(line);
    if (m) {
      body.push({ kind: 'ctx', ln: m[1], text: m[2], sign: '' });
      continue;
    }
    if (/^@@/.test(line)) {
      body.push({ kind: 'hunk', ln: '', text: line, sign: '' });
      continue;
    }
    if (line.trim()) body.push({ kind: 'meta', ln: '', text: line, sign: '' });
  }
  return body.some(item => item.kind === 'add' || item.kind === 'del')
    ? { body, adds, dels } : null;
}

function renderToolDiff(name, args, text, diff) {
  const box = document.createElement('div');
  const path = agentToolPath(args);
  box.appendChild(toolResultHead('📝', path || agentToolLabel(name),
    `${diff.adds} 增加 / ${diff.dels} 删除`,
    [{ text: '+' + diff.adds, kind: 'add' }, { text: '-' + diff.dels, kind: 'del' }]));
  const wrap = el('div', 'tool-diff');
  const body = el('div', 'tool-diff-body');
  const maxLines = 1600;
  diff.body.slice(0, maxLines).forEach(item => {
    const row = el('div', 'tool-diff-line ' + item.kind);
    row.appendChild(el('span', 'ln', item.ln || ''));
    row.appendChild(el('span', 'sign', item.sign || ''));
    row.appendChild(el('span', '', item.text));
    body.appendChild(row);
  });
  if (diff.body.length > maxLines) {
    body.appendChild(el('div', 'tool-diff-line meta',
      `…… 仅展示前 ${maxLines} 行，完整内容见原始返回`));
  }
  wrap.appendChild(body);
  box.appendChild(wrap);
  box.appendChild(toolRawDetails(text));
  return box;
}

function renderToolSearch(name, args, text) {
  if (!/^找到\s+\d+\s+处匹配/m.test(text) &&
      !/^\[\d+\]\s+\S+/m.test(text)) return null;
  const blocks = text.split(/\r?\n(?=\[\d+\]\s)/);
  const hits = [];
  blocks.forEach(block => {
    const head = /^\[(\d+)\]\s*(.+)$/m.exec(block);
    if (!head) return;
    const line = /第\s*(\d+)\s*行[:：]\s*(.*)/m.exec(block);
    const ctx = /上下文[:：]\s*\n([\s\S]*)$/m.exec(block);
    hits.push({
      index: head[1],
      path: head[2].trim(),
      lineNo: line ? line[1] : '',
      lineText: line ? line[2] : '',
      context: ctx ? ctx[1].replace(/\s+$/, '') : '',
    });
  });
  if (!hits.length) return null;
  const total = /找到\s+(\d+)\s+处匹配/m.exec(text);
  const box = document.createElement('div');
  box.appendChild(toolResultHead('🔎', agentToolArgHint('', args) || '搜索结果',
    total ? `共 ${total[1]} 处匹配` : `${hits.length} 处匹配`));
  const list = el('div', 'tool-search');
  hits.forEach(hit => {
    const card = el('div', 'tool-search-hit');
    card.appendChild(el('div', 'tool-search-path', hit.path));
    if (hit.lineNo) {
      card.appendChild(el('div', 'tool-search-line',
        `第 ${hit.lineNo} 行${hit.lineText ? '：' + hit.lineText : ''}`));
    }
    if (hit.context) {
      const pre = el('pre', 'tool-search-context', hit.context);
      card.appendChild(pre);
    }
    list.appendChild(card);
  });
  box.appendChild(list);
  box.appendChild(toolRawDetails(text));
  return box;
}

function renderToolTree(name, args, text) {
  if (!/[├└]──|目录结构[:：]/.test(text)) return null;
  const dir = agentToolPath(args) ||
    (/目录结构[:：]\s*(.+)/.exec(text) || [])[1] || '目录树';
  const stat = /统计[:：]\s*(.+)/.exec(text);
  const box = document.createElement('div');
  box.appendChild(toolResultHead('📁', dir, stat ? stat[1] : ''));
  const pre = el('pre', 'tool-tree');
  pre.textContent = text;
  box.appendChild(pre);
  return box;
}

function looksLineNumbered(text) {
  const lines = String(text || '').split(/\r?\n/).filter(line => line.trim()).slice(0, 20);
  if (!lines.length) return false;
  let hits = 0;
  lines.forEach(line => { if (/^\s*\d+\s*\|/.test(line)) hits += 1; });
  return hits >= Math.min(3, lines.length);
}

function renderToolRead(name, args, text) {
  const bin = name === 'dlqq_read_bin_file';
  if (!bin && !looksLineNumbered(text)) return null;
  const path = agentToolPath(args);
  const lineCount = String(text || '').split(/\r?\n/).filter(line => line.trim()).length;
  let range = '';
  if (args && (args.start_line != null || args.end_line != null)) {
    range = `第 ${args.start_line || 1}–${args.end_line || '末尾'} 行`;
  }
  const box = document.createElement('div');
  box.appendChild(toolResultHead(bin ? '🧬' : '📄', path || agentToolLabel(name),
    [range, bin ? `${text.length} 字符 HEX` : `${lineCount} 行`].filter(Boolean).join(' · ')));
  const pre = el('pre', 'tool-code');
  pre.textContent = text;
  box.appendChild(pre);
  return box;
}

function renderToolJson(text) {
  const trimmed = String(text || '').trim();
  if (!trimmed || !(trimmed.startsWith('{') || trimmed.startsWith('['))) return null;
  let value = null;
  try { value = JSON.parse(trimmed); } catch (e) { return null; }
  const box = document.createElement('div');
  const keys = value && typeof value === 'object' && !Array.isArray(value)
    ? Object.keys(value).length : (Array.isArray(value) ? value.length : 0);
  box.appendChild(toolResultHead('{}', 'JSON 返回',
    Array.isArray(value) ? `${keys} 项` : `${keys} 个字段`));
  const pre = el('pre', 'tool-json', JSON.stringify(value, null, 2));
  box.appendChild(pre);
  return box;
}

function renderToolKeyValue(text) {
  const lines = String(text || '').split(/\r?\n/).filter(line => line.trim());
  if (lines.length < 3) return null;
  const rows = [];
  for (const line of lines) {
    const m = /^([^:：]{1,50})[:：]\s*(.+)$/.exec(line);
    if (!m) return null;
    rows.push({ key: m[1].trim(), value: m[2] });
  }
  const box = document.createElement('div');
  box.appendChild(toolResultHead('🧾', '返回字段', `${rows.length} 项`));
  const table = el('div', 'tool-kv');
  rows.forEach(row => {
    const item = el('div', 'tool-kv-row');
    item.appendChild(el('span', 'tool-kv-key', row.key));
    item.appendChild(el('span', 'tool-kv-value', row.value));
    table.appendChild(item);
  });
  box.appendChild(table);
  box.appendChild(toolRawDetails(text));
  return box;
}

function renderAgentToolResult(card, name, text, isError) {
  const result = card.result;
  result.innerHTML = '';
  const raw = String(text || '');
  result.dataset.raw = raw;
  if (isError) {
    const box = el('div', 'tool-result-error');
    box.textContent = raw || '工具调用失败。';
    result.appendChild(box);
    return;
  }
  if (!raw.trim()) {
    result.appendChild(el('div', 'tool-empty', '工具没有返回内容。'));
    return;
  }
  const diff = toolDiffLines(raw);
  if (diff) {
    result.appendChild(renderToolDiff(name, card.args, raw, diff));
    return;
  }
  const search = renderToolSearch(name, card.args, raw);
  if (search) {
    result.appendChild(search);
    return;
  }
  const tree = renderToolTree(name, card.args, raw);
  if (tree) {
    result.appendChild(tree);
    return;
  }
  const read = renderToolRead(name, card.args, raw);
  if (read) {
    result.appendChild(read);
    return;
  }
  const json = renderToolJson(raw);
  if (json) {
    result.appendChild(json);
    return;
  }
  const kv = renderToolKeyValue(raw);
  if (kv) {
    result.appendChild(kv);
    return;
  }
  result.appendChild(toolResultHead('📃', agentToolLabel(name),
    `${raw.length} 字符`));
  const pre = el('pre', 'tool-text', raw);
  result.appendChild(pre);
}

let cliProviders = [];

function renderCliProvider() {
  const provider = cliProviders.find(item => item.name === $('#cliSelect').value);
  if (!provider) return;
  $('#cliStatus').textContent = provider.available
    ? [provider.login, `${provider.models.length} 个模型`].join(' · ')
    : '未找到可执行文件，请检查安装和 PATH';
  renderProviderModels($('#cliModels'), provider.models, provider.error, false);
  if (!provider.models.length && !provider.error) {
    $('#cliModels').replaceChildren(el('div', 'empty', '没有检测到可用模型'));
  }
}

async function detectCli(refreshMenus = true) {
  const button = $('#btnCliDetect');
  if (button.disabled) return;
  button.disabled = true;
  const status = $('#cliStatus');
  status.textContent = '正在检测…';
  try {
    const result = await api('cli');
    if (!result.ok) throw new Error(result.error || '检测失败');
    cliProviders = result.tools;
    const select = $('#cliSelect');
    const previous = select.value;
    select.replaceChildren(...cliProviders.map(p => new Option(p.label, p.name)));
    if (cliProviders.some(p => p.name === previous)) select.value = previous;
    renderCliProvider();
    if (refreshMenus) await Promise.all([loadChatConfigs(), loadAgentConfigs()]);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

$('#cliSelect').addEventListener('change', renderCliProvider);
$('#btnCliDetect').addEventListener('click', () => detectCli());

const cliLogBox = $('#cliLog');
const cliLogCall = $('#cliLogCall');
let cliTerminal = null;
let cliLogId = '', cliLogCursor = 0, cliCallList = '';
let cliLogBusy = false, cliLogTimer;

function showCliLogs(show) {
  $('#cliModelsRow').hidden = show;
  $('#cliLogControls').hidden = cliLogBox.hidden = !show;
  for (const [button, active] of [[$('#btnCliModels'), !show], [$('#btnCliLogs'), show]]) {
    button.classList.toggle('on', active);
    button.setAttribute('aria-pressed', String(active));
  }
  refreshCliLog();
}

function fitCliLog() {
  if (!cliLogBox.clientWidth || !cliLogBox.clientHeight) return;
  if (!cliTerminal) {
    cliTerminal = new Terminal({
      convertEol: true, disableStdin: true, scrollback: 10000, fontSize: 12,
      fontFamily: 'Consolas, "Courier New", monospace',
      theme: { background: '#0a0c10', foreground: '#d8dee9' },
    });
    cliTerminal.open(cliLogBox);
  }
  const screen = cliLogBox.querySelector('.xterm-screen');
  const width = screen.clientWidth / cliTerminal.cols;
  const height = screen.clientHeight / cliTerminal.rows;
  if (width && height) {
    const viewport = cliLogBox.querySelector('.xterm-viewport');
    cliTerminal.resize(Math.max(2, Math.floor((viewport.clientWidth - 16) / width)),
                       Math.max(1, Math.floor((cliLogBox.clientHeight - 16) / height)));
  }
}

function renderCliCalls(calls, requested) {
  const list = JSON.stringify(calls);
  if (cliCallList === list) return;
  cliCallList = list;
  const options = calls.map(c => new Option(`${c.started} · ${c.title} · ${c.status}`, c.id));
  const latest = options.length ? '跟随最新调用 · ' + options[0].text : '跟随最新调用';
  cliLogCall.replaceChildren(new Option(latest, ''), ...options);
  if (calls.some(c => c.id === requested)) cliLogCall.value = requested;
}

async function refreshCliLog() {
  clearTimeout(cliLogTimer);
  if (cliLogBusy || !cliLogBox.clientWidth || document.hidden) return;
  cliLogBusy = true;
  const requested = cliLogCall.value;
  let delay = 500;
  try {
    const query = new URLSearchParams({call: requested, previous: cliLogId, cursor: cliLogCursor});
    const data = await api('cli/logs?' + query);
    if (!data.ok) throw new Error(data.error || '读取日志失败');
    if (!cliLogBox.clientWidth || document.hidden) return;
    if (requested !== cliLogCall.value) {
      delay = 0;
      return;
    }
    renderCliCalls(data.calls, requested);
    $('#cliLogNotice').textContent = data.id ? '' : '暂无 CLI 调用';
    let text = data.text || '';
    if (cliLogId !== data.id || (data.id && cliLogCursor !== data.start)) {
      // xterm.reset() 会保留未结束的 OSC 序列。回放另一段输出时换一个解析器。
      if (cliTerminal && cliLogId) {
        cliTerminal.dispose();
        cliTerminal = null;
      }
      if (data.start > 0) text = '〔早期输出已移出缓冲区〕\r\n' + text;
    }
    if (!cliTerminal) fitCliLog();
    // 交给同一个终端解析器连续写入，保留跨请求的回车、退格、颜色和光标状态。
    if (text) await new Promise(resolve => cliTerminal.write(text, resolve));
    cliLogId = data.id;
    cliLogCursor = data.next || 0;
    if (data.more || cliLogCall.value !== requested) delay = 0;
  } catch (error) {
    $('#cliLogNotice').textContent = '日志读取失败：' + error.message;
    delay = 2000;
  } finally {
    cliLogBusy = false;
    if (cliLogBox.clientWidth && !document.hidden) cliLogTimer = setTimeout(refreshCliLog, delay);
  }
}

$('#btnCliModels').addEventListener('click', () => showCliLogs(false));
$('#btnCliLogs').addEventListener('click', () => showCliLogs(true));
cliLogCall.addEventListener('change', refreshCliLog);
new ResizeObserver(() => {
  if (cliLogBox.clientWidth) fitCliLog();
  refreshCliLog();
}).observe(cliLogBox);
document.addEventListener('visibilitychange', refreshCliLog);
