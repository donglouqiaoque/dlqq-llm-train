/* RAG / RAGFlow 页面：连接配置、知识库列表和检索测试。 */
let RAG_CFG = null;
let RAG_LOADED = false;
let RAG_DATASETS = [];

function ragNumber(id, fallback) {
  const n = Number($('#' + id).value);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

function ragForm() {
  return {
    base_url: $('#ragBaseUrl').value.trim(),
    port: ragNumber('ragPort', 9380),
    api_key_env: $('#ragApiKeyEnv').value.trim() || 'RAGFLOW_API_KEY',
    timeout: ragNumber('ragTimeout', 15),
    top_k: ragNumber('ragTopK', 5),
    dataset_ids: [...$('#ragDatasets').selectedOptions].map(o => o.value),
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
  $('#ragTimeout').value = RAG_CFG.timeout || 15;
  $('#ragTopK').value = RAG_CFG.top_k || 5;
  $('#ragApiKeyEnv').value = RAG_CFG.api_key_env || 'RAGFLOW_API_KEY';
  ragRenderEnvState();
  const ids = RAG_CFG.dataset_ids || [];
  if (!RAG_DATASETS.length && ids.length) {
    RAG_DATASETS = ids.map(id => ({ id, name: String(id) }));
  }
  ragRenderDatasets(ids);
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

function ragActivate() {
  if (!RAG_LOADED) loadRagConfig();
}

if ($('#btnRagSave')) {
  $('#btnRagSave').addEventListener('click', () => saveRagConfig('RAGFlow 配置已保存'));
  $('#btnRagTest').addEventListener('click', testRagConnection);
  $('#btnRagReload').addEventListener('click', testRagConnection);
  $('#btnRagRetrieve').addEventListener('click', retrieveRag);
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
