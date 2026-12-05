/* RAG / RAGFlow 页面：连接配置、知识库列表和检索测试。 */
let RAG_CFG = null;
let RAG_LOADED = false;
let RAG_DATASETS = [];
let RAG_LLM_MODELS = [];
let RAG_LLM_MODELS_LOADED = false;
let RAG_PANE = 'config';

function ragWorkflowForm() {
  return {
    rewrite: !!($('#wfRewrite') && $('#wfRewrite').checked),
    original: !!($('#wfOriginal') && $('#wfOriginal').checked),
    decompose: !!($('#wfDecompose') && $('#wfDecompose').checked),
    max_subqueries: Math.max(1, Math.min(6,
      Number($('#wfMaxSubqueries') && $('#wfMaxSubqueries').value) || 4)),
    rerank: !!($('#wfRerank') && $('#wfRerank').checked),
    rerank_fallback: !!($('#wfRerankFallback') && $('#wfRerankFallback').checked),
    min_similarity: Math.max(0, Math.min(1,
      Number($('#wfMinSimilarity') && $('#wfMinSimilarity').value) || 0.3)),
    thinking: ($('#wfThinking') && $('#wfThinking').value) || 'auto',
    max_attempts: Math.max(1, Math.min(5,
      Number($('#wfMaxAttempts') && $('#wfMaxAttempts').value) || 2)),
  };
}

function ragFillWorkflow(cfg) {
  const wf = (cfg && cfg.workflow) || {};
  if ($('#wfRewrite')) $('#wfRewrite').checked = wf.rewrite !== false;
  if ($('#wfOriginal')) $('#wfOriginal').checked = wf.original !== false;
  if ($('#wfDecompose')) $('#wfDecompose').checked = wf.decompose !== false;
  if ($('#wfMaxSubqueries')) {
    const n = Number(wf.max_subqueries);
    $('#wfMaxSubqueries').value = Number.isFinite(n) ? n : 4;
  }
  if ($('#wfRerank')) $('#wfRerank').checked = wf.rerank !== false;
  if ($('#wfRerankFallback')) $('#wfRerankFallback').checked = wf.rerank_fallback !== false;
  if ($('#wfThinking')) {
    const level = String(wf.thinking || 'auto');
    $('#wfThinking').value = ['auto', 'default', 'off', 'low', 'medium', 'high']
      .includes(level) ? level : 'auto';
  }
  if ($('#wfMinSimilarity')) {
    const n = Number(wf.min_similarity);
    $('#wfMinSimilarity').value = Number.isFinite(n) ? n : 0.3;
  }
  if ($('#wfMaxAttempts')) {
    const n = Number(wf.max_attempts);
    $('#wfMaxAttempts').value = Number.isFinite(n) ? n : 2;
  }
  ragRenderWorkflowModel();
}

function ragRenderWorkflowModel() {
  const el = $('#ragWorkflowModel');
  if (!el) return;
  const sel = $('#ragLlmModel');
  const text = sel && sel.value
    ? (sel.options[sel.selectedIndex] || {}).textContent || sel.value : '';
  el.textContent = text
    ? `当前用于查询改写/复核的大模型：${text}`
    : '当前未选择 API/CLI 大模型；查询改写和大模型复核需要先在「配置」页选择模型。';
}

async function loadRagLogs() {
  const box = $('#ragLogList');
  if (!box) return;
  try {
    const r = await api('rag/logs?limit=50');
    ragRenderLogs(Array.isArray(r.logs) ? r.logs : []);
  } catch (e) {
    box.textContent = '';
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = '读取检索日志失败：' + e.message;
    box.appendChild(empty);
  }
}

function ragFormatLogTime(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n)) return '';
  try {
    return new Date(n * 1000).toLocaleString('zh-CN', { hour12: false });
  } catch (e) {
    return '';
  }
}

function ragFormatLogValue(value) {
  if (Array.isArray(value)) return value.join('、');
  if (value && typeof value === 'object') return JSON.stringify(value);
  return String(value == null ? '' : value);
}

function ragRenderLogs(logs) {
  const box = $('#ragLogList');
  if (!box) return;
  box.textContent = '';
  if (!logs.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = '暂无检索日志';
    box.appendChild(empty);
    return;
  }
  const stepLabels = {
    classify: '问题分类',
    thinking: '思考等级',
    rewrite: '查询改写',
    decompose: '查询拆分',
    queries: '检索查询',
    retrieve: 'RAGFlow 检索',
    similarity_filter: '相似度过滤',
    grade: '证据判定',
    adjust: '重试调整',
    fallback: '回退直搜',
    llm_rerank: '大模型复核',
  };
  logs.forEach(log => {
    const card = document.createElement('div');
    card.className = 'raglog';
    const head = document.createElement('div');
    head.className = 'raglog-head';
    const source = document.createElement('span');
    source.className = 'tag';
    source.textContent = log.source === 'agent' ? 'Agent 工具' : '配置页';
    const time = document.createElement('span');
    time.textContent = ragFormatLogTime(log.ts);
    const q = document.createElement('span');
    q.className = 'rq';
    q.textContent = log.question || '（空问题）';
    const status = document.createElement('span');
    const ok = !log.error;
    status.className = ok ? 'ok' : 'err';
    status.textContent = ok
      ? `${(log.result && log.result.count) || 0} 个片段 · ${log.duration_ms || 0} ms`
      : '失败';
    head.append(source, time, q, status);
    card.appendChild(head);

    const list = document.createElement('ul');
    list.className = 'raglog-steps';
    const steps = Array.isArray(log.steps) ? log.steps : [];
    steps.forEach((step, index) => {
      const li = document.createElement('li');
      li.className = 'raglog-step';
      const n = document.createElement('span');
      n.className = 'n';
      n.textContent = String(index + 1);
      const txt = document.createElement('span');
      txt.className = 'txt';
      const label = document.createElement('b');
      label.textContent = (stepLabels[step.step] || step.step || '步骤') + '：';
      txt.appendChild(label);
      const fields = Object.keys(step).filter(k => k !== 'step')
        .map(k => `${k}=${ragFormatLogValue(step[k])}`).join(' · ');
      txt.appendChild(document.createTextNode(fields || '完成'));
      li.append(n, txt);
      list.appendChild(li);
    });
    if (steps.length) card.appendChild(list);
    if (log.error) {
      const err = document.createElement('div');
      err.className = 'raglog-error';
      err.textContent = log.error;
      card.appendChild(err);
    }
    box.appendChild(card);
  });
}

function ragSetPane(name) {
  RAG_PANE = name === 'workflow' || name === 'logs' ? name : 'config';
  document.querySelectorAll('.ragtabs button[data-rag-pane]').forEach(btn => {
    btn.classList.toggle('on', btn.dataset.ragPane === RAG_PANE);
  });
  document.querySelectorAll('.ragpane').forEach(pane => {
    pane.classList.toggle('on', pane.id ===
      ({ config: 'ragConfigPane', workflow: 'ragWorkflowPane',
         logs: 'ragLogsPane' }[RAG_PANE]));
  });
  try { localStorage.setItem('ragPane', RAG_PANE); } catch (e) { /* 忽略存储限制 */ }
  if (RAG_PANE === 'workflow') ragRenderWorkflowModel();
  if (RAG_PANE === 'logs') loadRagLogs();
}


function ragNumber(id, fallback) {
  const n = Number($('#' + id).value);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

function ragForm() {
  const modelSel = $('#ragLlmModel');
  return {
    base_url: $('#ragBaseUrl').value.trim(),
    port: ragNumber('ragPort', 9380),
    api_key_env: $('#ragApiKeyEnv').value.trim() || 'RAGFLOW_API_KEY',
    timeout: ragNumber('ragTimeout', 30),
    top_k: ragNumber('ragTopK', 5),
    dataset_ids: [...$('#ragDatasets').selectedOptions].map(o => o.value),
    // 模型列表尚未加载时不要用空值覆盖已保存的模型。
    llm_model: (modelSel && modelSel.value) ||
      (RAG_CFG && RAG_CFG.llm_model) || '',
    workflow: ragWorkflowForm(),
  };
}

function ragSetState(text, ok) {
  const el = $('#ragState');
  if (el) el.textContent = text || '';
  const test = $('#ragTestState');
  if (test) {
    test.textContent = text || '未检测';
    test.style.color = ok === true ? 'var(--ok)' : (ok === false ? 'var(--err)' : '');
  }
}

function ragErrorText(message) {
  const text = String(message || '未知错误');
  if (/Network is unreachable|Errno 101|ConnectError/i.test(text)) {
    return text + '（RAGFlow 服务端无法访问模型服务或外网；请检查 RAGFlow 的 ' +
      'embedding/rerank 模型配置和容器网络）';
  }
  return text;
}

function ragSyncPortFromBase() {
  try {
    const url = new URL($('#ragBaseUrl').value.trim());
    if (url.port) $('#ragPort').value = url.port;
  } catch (e) { /* 用户还没填完整地址 */ }
}

function ragSyncBasePort() {
  try {
    const raw = $('#ragBaseUrl').value.trim();
    if (!raw) return;
    const url = new URL(raw);
    if (!url.port) return;
    const port = $('#ragPort').value.trim() || '9380';
    url.port = port;
    $('#ragBaseUrl').value = url.toString().replace(/\/$/, '');
  } catch (e) { /* 用户还没填完整地址 */ }
}

function ragRenderDatasets(preferred) {
  const sel = $('#ragDatasets');
  if (!sel) return;
  let wanted = new Set(preferred || []);
  // RAGFlow 的检索接口要求至少一个 dataset_ids；只有一个知识库时默认选中，
  // 多个知识库时也至少选中第一个，避免用户点了测试却提交空数组。
  if (!wanted.size && RAG_DATASETS.length) wanted.add(RAG_DATASETS[0].id);
  sel.textContent = '';
  for (const item of RAG_DATASETS) {
    const opt = document.createElement('option');
    opt.value = item.id;
    opt.textContent = item.name && item.name !== item.id
      ? `${item.name}  (${item.id})` : String(item.id);
    opt.selected = wanted.has(item.id);
    sel.appendChild(opt);
  }
  // 保存的默认 dataset_ids 可能已经不在当前账户里；不能再留下空选择，
  // 否则“测试连接/检索”会提交空数组被 RAGFlow 拒绝。
  if (RAG_DATASETS.length && ![...sel.options].some(o => o.selected)) {
    sel.options[0].selected = true;
  }
  const state = $('#ragDatasetState');
  if (state) {
    state.textContent = RAG_DATASETS.length
      ? `共 ${RAG_DATASETS.length} 个知识库；Ctrl/Cmd 可多选`
      : '没有可用知识库，或尚未拉取';
  }
}

function ragApplyProbeDatasets(datasets) {
  const clean = (Array.isArray(datasets) ? datasets : [])
    .filter(item => item && (item.id || item.name))
    .map(item => ({
      id: String(item.id || item.name),
      name: String(item.name || item.id),
    }));
  if (!clean.length) return;
  RAG_DATASETS = clean;
  const selected = [...$('#ragDatasets').selectedOptions].map(o => o.value);
  const preferred = selected.length ? selected : ((RAG_CFG && RAG_CFG.dataset_ids) || []);
  ragRenderDatasets(preferred);
}

function ragFillConfig(cfg) {
  RAG_CFG = cfg || {};
  $('#ragBaseUrl').value = RAG_CFG.base_url || 'http://127.0.0.1';
  $('#ragPort').value = RAG_CFG.port || 9380;
  $('#ragTimeout').value = RAG_CFG.timeout || 30;
  $('#ragTopK').value = RAG_CFG.top_k || 5;
  $('#ragApiKeyEnv').value = RAG_CFG.api_key_env || 'RAGFLOW_API_KEY';
  ragRenderEnvState();
  const ids = RAG_CFG.dataset_ids || [];
  if (!RAG_DATASETS.length && ids.length) {
    RAG_DATASETS = ids.map(id => ({ id, name: String(id) }));
  }
  ragRenderDatasets(ids);
  ragFillWorkflow(RAG_CFG);
  ragApplyLlmModelSelection();
}

function ragApplyLlmModelSelection() {
  const sel = $('#ragLlmModel');
  if (!sel || sel.disabled) return;
  const wanted = RAG_CFG && RAG_CFG.llm_model;
  if (wanted && [...sel.options].some(o => o.value === wanted)) {
    sel.value = wanted;
  }
}

async function saveRagLlmModel() {
  const sel = $('#ragLlmModel');
  const model = sel ? sel.value : '';
  if (!model) return;
  if (RAG_CFG) RAG_CFG.llm_model = model;
  try {
    const r = await api('rag/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ llm_model: model }),
    });
    if (r.ok && r.config) {
      RAG_CFG = { ...(RAG_CFG || {}), ...r.config };
      ragRenderEnvState();
    }
  } catch (e) {
    $('#ragLlmState').textContent = '保存大模型选择失败：' + e.message;
    $('#ragLlmState').style.color = 'var(--err)';
  }
}

function ragRenderEnvState() {
  const el = $('#ragEnvState');
  if (!el) return;
  const typed = ($('#ragApiKeyEnv') && $('#ragApiKeyEnv').value.trim()) || '';
  const name = typed || (RAG_CFG && RAG_CFG.api_key_env) || 'RAGFLOW_API_KEY';
  const ready = !!(RAG_CFG && RAG_CFG.env_ready &&
                   (!RAG_CFG.api_key_env || RAG_CFG.api_key_env === name));
  if (!ready) {
    el.textContent = `环境变量 ${name} 未设置或尚未检测；设置后重启 WebUI`;
    el.style.color = 'var(--err)';
  } else {
    el.textContent = `环境变量 ${name} 已设置`;
    el.style.color = 'var(--ok)';
  }
}

async function loadRagConfig(force) {
  if (RAG_LOADED && !force) return;
  try {
    const r = await api('rag/config');
    if (r.ok && r.config) {
      ragFillConfig(r.config);
      RAG_LOADED = true;
      ragSetState(r.config.env_ready ? '环境变量已设置' : '环境变量未设置', null);
    }
  } catch (e) {
    ragSetState('读取配置失败：' + e.message, false);
  }
}

async function loadRagLlmModels(force) {
  if (RAG_LLM_MODELS_LOADED && !force) return;
  const sel = $('#ragLlmModel');
  const btn = $('#btnRagLlmRetrieve');
  if (!sel) return;
  try {
    const r = await api('rag/models');
    RAG_LLM_MODELS = Array.isArray(r.models) ? r.models : [];
    RAG_LLM_MODELS_LOADED = true;
    let saved = '';
    try { saved = localStorage.getItem('ragLlmModel') || ''; } catch (e) { saved = ''; }
    const configured = (RAG_CFG && RAG_CFG.llm_model) || '';
    const previous = configured || saved || sel.value;
    sel.innerHTML = '';
    if (!RAG_LLM_MODELS.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = '（没有可用的 API/CLI 大模型）';
      sel.appendChild(opt);
      sel.disabled = true;
      if (btn) btn.disabled = true;
      ragRenderWorkflowModel();
      return;
    }
    RAG_LLM_MODELS.forEach(item => {
      const opt = document.createElement('option');
      opt.value = item.name || '';
      opt.textContent = item.label || item.name || '';
      opt.title = item.model || item.name || '';
      sel.appendChild(opt);
    });
    sel.disabled = false;
    if (previous && RAG_LLM_MODELS.some(item => item.name === previous)) {
      sel.value = previous;
    }
    if (btn) btn.disabled = false;
    ragRenderWorkflowModel();
    sel.onchange = () => {
      try { localStorage.setItem('ragLlmModel', sel.value || ''); } catch (e) { /* 忽略存储限制 */ }
      ragRenderWorkflowModel();
      saveRagLlmModel();
    };
    // 首次加载时把选中的模型写回配置，Agent 内置工具才能拿到同一个模型；
    // 配置已加载后再同步，避免提前用默认值覆盖服务端已保存的选择。
    if (RAG_CFG && sel.value && sel.value !== configured) {
      saveRagLlmModel();
    }
  } catch (e) {
    RAG_LLM_MODELS_LOADED = false;
    sel.innerHTML = '<option value="">读取大模型列表失败</option>';
    sel.disabled = true;
    if (btn) btn.disabled = true;
    $('#ragLlmState').textContent = '读取大模型列表失败：' + e.message;
  }
}

async function saveRagWorkflow() {
  const workflow = ragWorkflowForm();
  if (!workflow.rewrite && !workflow.original) {
    toast('查询改写和原问题检索至少保留一项');
    $('#wfOriginal').checked = true;
    return;
  }
  const state = $('#ragWorkflowState');
  try {
    const r = await api('rag/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ workflow }),
    });
    if (!r.ok) {
      if (state) state.textContent = '保存失败：' + (r.error || '未知错误');
      return;
    }
    RAG_CFG = { ...(RAG_CFG || {}), ...(r.config || {}) };
    ragFillWorkflow(RAG_CFG);
    if (state) state.textContent = '工作流已保存';
    toast('RAG 检索工作流已保存');
  } catch (e) {
    if (state) state.textContent = '保存失败：' + e.message;
  }
}

async function saveRagConfig(logMessage) {
  const r = await api('rag/config', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(ragForm()),
  });
  if (!r.ok) {
    ragSetState('保存失败：' + (r.error || '未知错误'), false);
    if (logMessage) toast('保存失败：' + (r.error || '未知错误'));
    return false;
  }
  ragFillConfig(r.config);
  RAG_LOADED = true;
  ragSetState('配置已保存', true);
  if (logMessage) toast(logMessage);
  return true;
}

async function testRagConnection() {
  const selected = [...$('#ragDatasets').selectedOptions].map(o => o.value);
  ragSetState('正在连接 RAGFlow…', null);
  $('#btnRagTest').disabled = true;
  try {
    const body = ragForm();
    body.dataset_ids = selected;
    const r = await api('rag/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      ragSetState('连接失败：' + ragErrorText(r.error), false);
      $('#ragDatasetState').textContent = '连接失败，请检查地址、端口和环境变量';
      applyRagflowEnvStatus({
        ok: false, status: 'error', error: r.error || '未知错误',
      });
      return;
    }
    RAG_DATASETS = r.datasets || [];
    if (r.config) {
      const keepSelected = selected.length ? selected : (r.config.dataset_ids || []);
      RAG_CFG = r.config;
      ragRenderDatasets(keepSelected);
      $('#ragBaseUrl').value = r.config.base_url || $('#ragBaseUrl').value;
      $('#ragPort').value = r.config.port || 9380;
      $('#ragApiKeyEnv').value = r.config.api_key_env || 'RAGFLOW_API_KEY';
      ragRenderEnvState();
    }
    ragSetState(`连接成功，${RAG_DATASETS.length} 个知识库`, true);
    applyRagflowEnvStatus({
      ok: true, status: 'ok', reachable: true,
      dataset_count: RAG_DATASETS.length, error: '',
      base_url: (r.config && r.config.base_url) || '',
      port: (r.config && r.config.port) || 9380,
      api_key_env: (r.config && r.config.api_key_env) || 'RAGFLOW_API_KEY',
    });
    toast(`RAGFlow 连接成功，发现 ${RAG_DATASETS.length} 个知识库`);
  } catch (e) {
    ragSetState('连接失败：' + e.message, false);
    applyRagflowEnvStatus({ ok: false, status: 'error', error: e.message });
  } finally {
    $('#btnRagTest').disabled = false;
    $('#btnRagRetrieve').disabled = false;
  }
}

function ragRenderResults(chunks) {
  const box = $('#ragResults');
  if (!box) return;
  box.textContent = '';
  if (!chunks.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = '没有命中片段';
    box.appendChild(empty);
    return;
  }
  chunks.forEach((chunk, index) => {
    const card = document.createElement('div');
    card.className = 'ragresult';
    const head = document.createElement('div');
    head.className = 'ragresult-head';
    const doc = document.createElement('span');
    doc.className = 'r-doc';
    doc.textContent = chunk.document || `片段 ${index + 1}`;
    const ds = document.createElement('span');
    ds.textContent = chunk.dataset ? `知识库：${chunk.dataset}` : '';
    const score = document.createElement('span');
    score.className = 'r-score';
    const value = chunk.similarity;
    score.textContent = typeof value === 'number'
      ? `相似度 ${(value * 100).toFixed(1)}%` : '';
    head.append(doc, ds, score);
    const pre = document.createElement('pre');
    pre.textContent = chunk.content || '';
    card.append(head, pre);
    box.appendChild(card);
  });
}

async function retrieveRag() {
  const question = $('#ragQuestion').value.trim();
  if (!question) {
    toast('请先输入检索问题');
    $('#ragQuestion').focus();
    return;
  }
  const selected = [...$('#ragDatasets').selectedOptions].map(o => o.value);
  if (!selected.length) {
    toast('请先选择至少一个知识库');
    $('#ragDatasets').focus();
    return;
  }
  ragSetState('正在检索…', null);
  $('#ragRetrieveState').textContent = '正在请求 RAGFlow…';
  $('#btnRagRetrieve').disabled = true;
  try {
    const body = ragForm();
    body.question = question;
    body.dataset_ids = selected;
    const r = await api('rag/retrieve', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      $('#ragRetrieveState').textContent = '检索失败：' + ragErrorText(r.error);
      ragRenderResults([]);
      return;
    }
    ragRenderResults(r.chunks || []);
    $('#ragRetrieveState').textContent = `命中 ${r.count || 0} 个片段`;
    ragSetState(`检索成功，${r.count || 0} 个片段`, true);
  } catch (e) {
    $('#ragRetrieveState').textContent = '检索失败：' + e.message;
    ragRenderResults([]);
  } finally {
    $('#btnRagRetrieve').disabled = false;
  }
}

async function llmRetrieveRag() {
  const question = $('#ragQuestion').value.trim();
  if (!question) {
    toast('请先输入检索问题');
    $('#ragQuestion').focus();
    return;
  }
  const model = $('#ragLlmModel').value;
  if (!model) {
    toast('请先选择用于检索的 API/CLI 大模型');
    return;
  }
  const selected = [...$('#ragDatasets').selectedOptions].map(o => o.value);
  if (!selected.length) {
    toast('请先选择至少一个知识库');
    $('#ragDatasets').focus();
    return;
  }
  ragSetState('正在执行检索工作流…', null);
  $('#ragLlmState').textContent = '正在分类问题并检索知识库…';
  $('#ragLlmState').style.color = '';
  $('#btnRagLlmRetrieve').disabled = true;
  try {
    const body = ragForm();
    body.question = question;
    body.model = model;
    body.dataset_ids = selected;
    const r = await api('rag/llm_retrieve', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      $('#ragLlmState').textContent = '大模型检索失败：' + ragErrorText(r.error);
      $('#ragLlmState').style.color = 'var(--err)';
      ragRenderResults([]);
      ragSetState('大模型检索失败', false);
      return;
    }
    ragRenderResults(r.chunks || []);
    const query = r.query || question;
    const count = r.count || 0;
    const route = r.route === 'simple' ? '简单问题直搜' : '复杂问题分支';
    const attempts = r.attempts || 1;
    const fallback = r.fallback ? ' · 回退直搜' : '';
    const subqueries = Array.isArray(r.subqueries) ? r.subqueries : [];
    const splitInfo = subqueries.length ? ` · 拆分 ${subqueries.length} 个查询` : '';
    const rerankFallback = r.rerank_fallback
      ? ' · 复核未选中，已回退原始召回' : '';
    if (!count) {
      const best = typeof r.best_similarity === 'number'
        ? `${(r.best_similarity * 100).toFixed(1)}%` : '未知';
      const floor = typeof r.min_similarity === 'number'
        ? `${(r.min_similarity * 100).toFixed(0)}%` : '';
      const note = r.note ? `：${r.note}` : '';
      $('#ragLlmState').textContent =
        `没有找到足够相关的片段（${route} · 第 ${attempts} 轮${fallback}；` +
        `最高相似度 ${best}${floor ? `，最低要求 ${floor}` : ''}）${note}`;
      $('#ragLlmState').style.color = 'var(--err)';
      ragSetState('大模型检索未命中相关片段', false);
    } else {
      const queryText = r.route === 'simple' ? question : query;
      $('#ragLlmState').textContent =
        `${route} · 第 ${attempts} 轮${fallback}${splitInfo} · 查询：${queryText} · 命中 ${count} 个片段${rerankFallback}`;
      $('#ragLlmState').style.color = (r.low_confidence || r.rerank_fallback)
        ? '#e3a15c' : 'var(--ok)';
      ragSetState(`检索成功，${count} 个片段`, true);
    }
  } catch (e) {
    $('#ragLlmState').textContent = '大模型检索失败：' + e.message;
    $('#ragLlmState').style.color = 'var(--err)';
    ragRenderResults([]);
  } finally {
    $('#btnRagLlmRetrieve').disabled = !$('#ragLlmModel').value;
    if (RAG_PANE === 'logs') loadRagLogs();
  }
}

async function ragActivate() {
  let pane = 'config';
  try { pane = localStorage.getItem('ragPane') || 'config'; } catch (e) { pane = 'config'; }
  ragSetPane(pane);
  // 先读配置里的 llm_model 和 workflow，再拉模型列表，避免首次加载时
  // 默认模型覆盖服务端已经保存的选择。
  await loadRagConfig();
  await loadRagLlmModels();
  ragRenderWorkflowModel();
  if (RAG_PANE === 'logs') loadRagLogs();
}

if ($('#btnRagSave')) {
  document.querySelectorAll('.ragtabs button[data-rag-pane]').forEach(btn => {
    btn.addEventListener('click', () => ragSetPane(btn.dataset.ragPane));
  });
  $('#btnRagSave').addEventListener('click', () => saveRagConfig('RAGFlow 配置已保存'));
  $('#btnRagTest').addEventListener('click', testRagConnection);
  $('#btnRagReload').addEventListener('click', testRagConnection);
  $('#btnRagRetrieve').addEventListener('click', retrieveRag);
  $('#btnRagLlmRetrieve').addEventListener('click', llmRetrieveRag);
  $('#btnRagWorkflowSave').addEventListener('click', saveRagWorkflow);
  $('#btnRagLogsRefresh').addEventListener('click', loadRagLogs);
  $('#btnRagLogsClear').addEventListener('click', async () => {
    try {
      await api('rag/logs/clear', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      ragRenderLogs([]);
    } catch (e) {
      toast('清空检索日志失败：' + e.message);
    }
  });
  $('#ragBaseUrl').addEventListener('change', ragSyncPortFromBase);
  $('#ragPort').addEventListener('change', ragSyncBasePort);
  $('#ragApiKeyEnv').addEventListener('input', ragRenderEnvState);
  $('#ragQuestion').addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      retrieveRag();
    }
  });
}
