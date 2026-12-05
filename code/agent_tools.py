# -*- coding: utf-8 -*-
r"""Agent 内置工具（不依赖 MCP 服务器）。

这里定义 Agent 可直接调用的 RAGFlow 工具：
    ragflow_list_datasets  列出当前 RAGFlow 账户可访问的知识库
    ragflow_search         在 RAGFlow 知识库中检索相关片段
    ragflow_llm_search     先用 RAG 页选择的大模型改写问题，再检索 RAGFlow

工具只在 WebUI 进程能读到 RAGFlow API Key 环境变量时启用；工具调用走
code/ragflow_client.py，不经过 MCP 进程。
"""
import json
import os
import re
import time

import common
import cli_client
import openai_client
import ragflow_client

LOCAL_SERVER_ID = "__agent_local__"
LLM_TOOL_NAME = "ragflow_llm_search"
# 大模型检索比普通检索多一层模型改写，容易把泛化的法律术语带进查询。
# 只接受相似度足够高的片段，避免把“法律责任”这类泛化章节当成答案。
LLM_MIN_SIMILARITY = 0.3
OPENAI_APIS_FILE = os.path.join(common.find_root(), ".cache", "openai_apis.json")
LOCAL_LABELS = {
    "ragflow_list_datasets": "RAGFlow 知识库列表",
    "ragflow_search": "RAGFlow 知识库检索",
    LLM_TOOL_NAME: "RAGFlow 大模型检索",
}

DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "ragflow_list_datasets",
            "description": (
                "列出当前 RAGFlow 账户可访问的知识库（数据集）。"
                "当用户问有哪些知识库，或检索前不确定 dataset_ids 时，先调用此工具。"
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ragflow_search",
            "description": (
                "在 RAGFlow 知识库中检索相关片段。用户询问公司制度、法律法规、"
                "产品文档、售后问答等知识库内容时使用。返回命中的片段、文档名和相似度；"
                "dataset_ids 可省略，省略时使用 RAG 页保存的默认知识库，未保存则检索"
                "当前账户全部知识库。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "要检索的自然语言问题。",
                    },
                    "dataset_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": ("可选的知识库 ID 列表。不确定时先调用 "
                                        "ragflow_list_datasets 获取。"),
                    },
                    "top_k": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "description": "返回片段数，默认 5。",
                    },
                },
                "required": ["question"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": LLM_TOOL_NAME,
            "description": (
                "使用 RAG 页选择的大模型先改写检索问题，再检索 RAGFlow "
                "知识库；适合用户问题较口语化、需要模型优化检索词时使用。"
                "返回前会用模型复核片段，过滤只共享关键词但主题不同的结果；"
                "需要先在 RAG 页选择并保存用于检索的 API 或 CLI 大模型。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "要检索的自然语言问题。",
                    },
                    "dataset_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": ("可选的知识库 ID 列表。不确定时先调用 "
                                        "ragflow_list_datasets 获取。"),
                    },
                    "top_k": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "description": "返回片段数，默认 5。",
                    },
                },
                "required": ["question"],
                "additionalProperties": False,
            },
        },
    },
]


def available_definitions():
    """RAGFlow 环境变量可用时返回内置工具定义；否则 Agent 不挂载这些工具。"""
    cfg = ragflow_client.load_config()
    public = ragflow_client.public_config(cfg)
    if not public.get("env_ready"):
        return []
    return [json.loads(json.dumps(item)) for item in DEFINITIONS]


def metadata():
    """给前端工具列表使用的名称、中文标签和说明。"""
    available = available_definitions()
    out = []
    for tool in available:
        fn = tool.get("function") or {}
        name = str(fn.get("name") or "")
        if not name:
            continue
        out.append({
            "name": name,
            "label": LOCAL_LABELS.get(name, name),
            "description": str(fn.get("description") or ""),
        })
    return out


def definitions_for(selected_names):
    """按前端勾选裁剪内置工具；selected_names 为 None 时返回全部可用工具。"""
    available = available_definitions()
    if selected_names is None:
        return available
    wanted = {str(x).strip() for x in selected_names if str(x).strip()}
    return [tool for tool in available
            if str((tool.get("function") or {}).get("name") or "") in wanted]


def names():
    return [item["function"]["name"] for item in DEFINITIONS]


def _api_for_model(model_name):
    """解析 RAG 选择的大模型。

    ``api:<id>/<model>`` 返回 OpenAI 配置和上游模型名；``cli:<provider>/<model>``
    返回 ``(None, 原模型名)``，由 _chat_text 走 CLI 适配器。
    """
    raw = str(model_name or "").strip()
    if raw.startswith("cli:"):
        cli_client.model_info(raw)
        return None, raw
    if not raw.startswith("api:"):
        raise ValueError("RAG 页选择的大模型不是 API 或 CLI 模型")
    rest = raw[4:]
    if "/" not in rest:
        raise ValueError("RAG 页选择的大模型格式不合法")
    api_id, upstream = rest.split("/", 1)
    if not api_id or not upstream:
        raise ValueError("RAG 页选择的大模型格式不合法")
    apis = openai_client.load_apis(OPENAI_APIS_FILE)
    api = openai_client.find_api(apis, api_id)
    if not api:
        raise ValueError("RAG 页选择的大模型对应 API 配置不存在")
    return api, upstream


def _auto_thinking_level(question):
    """按问题长度/分句数量粗略选择思考档位。

    短问题用 low，中等复杂度用 medium，长问题或多条件问题用 high；
    这只是自动档的启发式，用户仍可在工作流里固定档位。
    """
    text = re.sub(r"\s+", "", str(question or ""))
    marks = sum(text.count(x) for x in ("，", "；", "。", "？", "?", "！", "!",
                                        "\n"))
    size = len(text)
    if size <= 18 and marks <= 1:
        return "low"
    if size <= 60 and marks <= 4:
        return "medium"
    return "high"


def _thinking_payload(api, model, level):
    """把思考档位转成当前 API 模型可接受的参数。"""
    if not level or level == "default":
        return {}
    try:
        # 复用 WebUI 已有的模型能力检测和 DeepSeek/OpenAI 参数映射；
        # 懒加载避免核心工具模块在无 Web 环境下导入失败。
        from webui_agent import openai_model_thinking, openai_thinking_payload
        info = openai_model_thinking(api, model)
        return openai_thinking_payload(info, level, api=api)
    except (ImportError, AttributeError, OSError, TypeError, ValueError,
            KeyError):
        pass
    base = str((api or {}).get("base_url") or "").lower()
    name = str((api or {}).get("name") or "").lower()
    deepseek = "deepseek" in base or "deepseek" in name
    if level == "off":
        return {"thinking": {"type": "disabled"}} if deepseek else {}
    payload = {"reasoning_effort": level}
    if deepseek:
        payload["thinking"] = {"type": "enabled"}
    return payload


def _chat_text(api, model, messages, max_tokens=512, thinking=""):
    """调用一次非流式聊天，返回纯文本；API 与 CLI 模型共用。"""
    raw_model = str(model or "")
    if api is None or raw_model.startswith("cli:"):
        result = cli_client.reply(
            raw_model, messages, [], lambda: False, thinking, source="RAG")
        return str((result or {}).get("content") or "").strip()
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    if thinking and thinking != "default":
        payload.update(_thinking_payload(api, model, thinking))
    conn = None
    try:
        conn, resp = openai_client.open_chat(
            api, payload, timeout=openai_client.chat_timeout(api))
        try:
            raw = resp.read().decode("utf-8", errors="replace")
        finally:
            conn.close()
            conn = None
        if resp.status >= 400:
            raise openai_client.OpenAIError(
                f"HTTP {resp.status}: {raw[:500]}")
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise openai_client.OpenAIError(
                f"大模型返回内容无法解析：{raw[:300]}") from e
        choices = data.get("choices") if isinstance(data, dict) else None
        message = (choices[0].get("message")
                   if isinstance(choices, list) and choices and
                   isinstance(choices[0], dict) else {})
        content = message.get("content") if isinstance(message, dict) else ""
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or "") for part in content
                if isinstance(part, dict))
        return str(content or "").strip()
    finally:
        if conn is not None:
            conn.close()


def _rewrite_query(api, model, question, thinking=""):
    """让 API/CLI 大模型把问题改写成一条检索查询。"""
    text = _chat_text(api, model, [
        {"role": "system", "content": (
            "你是知识库检索查询改写器。把用户问题改写成一条简洁、具体、"
            "适合语义检索的查询。必须保留原问题的主语、行为、对象和限定条件；"
            "不得引入原问题没有的主体、法律概念、责任或处罚词。如果原问题"
            "中的关键词有多义词歧义（例如同一词在不同语境指不同对象），用极短"
            "限定语明确对象。如果原问题已经足够明确，就原样输出。只输出查询文本，"
            "不要回答问题，不要解释，不要加引号或列表。")},
        {"role": "user", "content": "用户问题：" + question},
    ], max_tokens=1024, thinking=thinking)
    text = re.sub(r"^(检索查询|检索词|查询|关键词)[:：]\s*", "", text)
    text = re.split(r"[\r\n]+", text, maxsplit=1)[0].strip()
    text = text.strip(" \t\"'“”‘’`")
    if len(text) > 300:
        text = text[:300].strip()
    return text or question


def _decompose_query(api, model, question, thinking="", max_queries=4):
    """把问题拆成多个短检索查询，覆盖合并词展开后的概念。

    例如“公司不交五险一金违法吗”不能只拿整句检索；需要拆出
    “社会保险”“住房公积金”“医疗保险”“用人单位”等短查询分别召回。
    """
    text = _chat_text(api, model, [
        {"role": "system", "content": (
            "你是中文法律知识库的检索查询拆分器。把用户问题拆成 2～"
            f"{max_queries} 个短检索查询。要求：覆盖主体、行为、制度名称、"
            "待遇项目和法律责任；把口语合并词拆开，例如“五险一金”要拆出"
            "社会保险、住房公积金、医疗保险、失业保险等具体项目；"
            "每个查询只表达一个检索主题，不要引入原问题没有的事实，"
            "不要泛化成“法律责任”这种空词。不要回答问题，不要解释。"
            "只输出 JSON：{\"queries\":[\"短查询1\",\"短查询2\"]}。")},
        {"role": "user", "content": "用户问题：" + question},
    ], max_tokens=1024, thinking=thinking)
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return []
    values = data.get("queries") if isinstance(data, dict) else None
    if not isinstance(values, list):
        return []
    out = []
    for value in values:
        query = str(value or "").strip().strip("\"'“”‘’`")
        if not query or query in out:
            continue
        if len(query) > 60:
            query = query[:60].strip()
        if query:
            out.append(query)
        if len(out) >= max_queries:
            break
    return out


def _relevance_filter(api, model, question, chunks, thinking="",
                      diagnostics=None):
    """让大模型复核检索片段，过滤只共享关键词但主题不同的结果。

    RAGFlow 的向量/词法检索可能把“植物”匹配到“植物新品种权”；这里让模型
    看问题原文和片段主题，只保留真正相关的片段。返回 [] 表示明确无相关结果。
    解析失败时保留阈值过滤后的结果，避免因为一次格式错误把所有结果清空。
    """
    if not chunks:
        return []
    lines = []
    for index, chunk in enumerate(chunks, 1):
        content = str(chunk.get("content") or "").strip()
        if len(content) > 1600:
            # 法条/制度文档常把关键条放在长片段后部，截得太短会让复核误判。
            content = content[:1200] + "…" + content[-400:]
        lines.append(
            f"[{index}] 文档：{chunk.get('document') or '未知'}\n内容：{content}")
    prompt = (
        "用户问题中的词可能是多义词。只排除主题明显不同、仅共享关键词的片段；"
        "法条片段经常只规定义务、责任或处罚，不一定直接出现“违法”字样；"
        "只要片段涉及问题中的主体和行为，并包含义务、责任或处理规则，就应保留。"
        "不确定时保留。不要回答问题，不要解释，只返回 JSON："
        "{\"relevant\":[编号...]}；没有任何相关片段返回 {\"relevant\":[]}。"
        "\n\n用户问题：" + question + "\n\n候选片段：\n" +
        "\n\n".join(lines))
    text = _chat_text(api, model, [
        {"role": "system", "content": (
            "你是知识库检索结果相关性审查器。判断每个片段是否有助于回答该问题，"
            "不要要求片段直接写出“违法/不违法”的结论；法条只写义务或责任也算相关。"
            "特别注意同词不同义，例如“植物人”不是“植物”。只输出 JSON 对象。")},
        {"role": "user", "content": prompt},
    ], max_tokens=1024, thinking=thinking)
    if diagnostics is not None:
        diagnostics["raw"] = str(text or "")[:1200]
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return chunks
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return chunks
    values = data.get("relevant") if isinstance(data, dict) else None
    if values is None and isinstance(data, dict):
        values = data.get("indices")
    if diagnostics is not None:
        diagnostics["values"] = values
    if not isinstance(values, list):
        return chunks
    selected = set()
    for value in values:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= number <= len(chunks):
            selected.add(number)
    # 明确的空数组表示模型认为全部不相关；非空但无法解析则保守保留。
    if not values:
        return []
    if not selected:
        return chunks
    return [chunk for index, chunk in enumerate(chunks, 1)
            if index in selected]


def llm_retrieve(question, dataset_ids=None, top_k=None, model=None, cfg=None,
                 source="rag"):
    """用 RAG 页保存的大模型执行检索工作流，并记录流程日志。

    这是 RAG 页「大模型检索」和 Agent 内置工具共用的实现。失败时抛出
    OpenAIError / RAGFlowError / ValueError，由调用方转成 HTTP 或工具错误。
    """
    started = time.time()
    trace = {
        "ts": started,
        "source": source,
        "question": str(question or "").strip(),
        "steps": [],
    }
    try:
        result = _llm_retrieve_impl(
            question, dataset_ids=dataset_ids, top_k=top_k,
            model=model, cfg=cfg, trace=trace)
    except Exception as e:
        trace["error"] = f"{type(e).__name__}: {e}"
        trace["duration_ms"] = int((time.time() - started) * 1000)
        try:
            ragflow_client.append_trace(trace)
        except Exception:
            pass
        raise
    trace["duration_ms"] = int((time.time() - started) * 1000)
    trace["result"] = {
        "count": result.get("count", 0),
        "best_similarity": result.get("best_similarity", 0),
        "model": result.get("model", ""),
        "rewritten_query": result.get("rewritten_query", ""),
        "query_variants": result.get("query_variants", []),
        "subqueries": result.get("subqueries", []),
        "min_similarity": result.get("min_similarity", 0),
        "route": result.get("route", ""),
        "attempts": result.get("attempts", 0),
        "fallback": result.get("fallback", False),
        "low_confidence": result.get("low_confidence", False),
        "rerank_fallback": result.get("rerank_fallback", False),
    }
    try:
        ragflow_client.append_trace(trace)
    except Exception:
        pass
    return result


def _classify_retrieval_route(question):
    """按问题长度和分句数量做简单分类，决定是否需要改写检索。

    短且单一的问题直接检索更稳；只有长问题、多条件或多问句才走改写分支。
    这是无额外模型调用的启发式，后续可以替换成 LLM 分类节点。
    """
    text = re.sub(r"\s+", "", str(question or ""))
    size = len(text)
    clauses = sum(text.count(x) for x in ("，", "；", "。", "？", "?",
                                          "！", "!", "\n"))
    markers = sum(text.count(x) for x in (
        "并且", "而且", "同时", "分别", "如果", "假如", "比较", "区别",
        "哪些", "如何", "怎么", "为什么", "能否", "是否同时"))
    if size > 30 or clauses >= 3 or markers >= 2:
        return "complex", f"长度 {size}、分句 {clauses}、复杂标记 {markers}"
    return "simple", f"长度 {size}、分句 {clauses}"


def _llm_retrieve_impl(question, dataset_ids=None, top_k=None, model=None,
                       cfg=None, trace=None):
    trace = trace if isinstance(trace, dict) else {"steps": []}
    steps = trace.setdefault("steps", [])

    def add_step(name, **fields):
        item = {"step": name}
        item.update(fields)
        steps.append(item)

    question = str(question or "").strip()
    if not question:
        raise ValueError("检索问题不能为空")
    cfg = cfg or ragflow_client.load_config()
    workflow = cfg.get("workflow") if isinstance(cfg.get("workflow"), dict) else {}
    workflow = {
        "rewrite": bool(workflow.get("rewrite", True)),
        "original": bool(workflow.get("original", True)),
        "decompose": bool(workflow.get("decompose", True)),
        "max_subqueries": workflow.get("max_subqueries", 4),
        "rerank": bool(workflow.get("rerank", True)),
        "rerank_fallback": bool(workflow.get("rerank_fallback", True)),
        "min_similarity": workflow.get("min_similarity", LLM_MIN_SIMILARITY),
        "thinking": str(workflow.get("thinking") or "auto").strip().lower(),
        "max_attempts": workflow.get("max_attempts", 2),
    }
    if workflow["thinking"] not in (
            "auto", "default", "off", "low", "medium", "high"):
        workflow["thinking"] = "auto"
    if not workflow["rewrite"] and not workflow["original"]:
        workflow["original"] = True
    try:
        max_attempts = int(workflow["max_attempts"])
    except (TypeError, ValueError):
        max_attempts = 2
    max_attempts = max(1, min(5, max_attempts))
    workflow["max_attempts"] = max_attempts
    try:
        max_subqueries = int(workflow["max_subqueries"])
    except (TypeError, ValueError):
        max_subqueries = 4
    max_subqueries = max(1, min(6, max_subqueries))
    workflow["max_subqueries"] = max_subqueries
    try:
        min_similarity = float(workflow["min_similarity"])
    except (TypeError, ValueError):
        min_similarity = LLM_MIN_SIMILARITY
    min_similarity = max(0.0, min(1.0, min_similarity))
    effective_thinking = workflow["thinking"]
    if effective_thinking == "auto":
        effective_thinking = _auto_thinking_level(question)
    trace["workflow"] = dict(workflow)
    add_step("thinking", configured=workflow["thinking"],
             effective=effective_thinking)

    route, route_reason = _classify_retrieval_route(question)
    trace["route"] = route
    add_step("classify", route=route, reason=route_reason)

    model_name = str(model or cfg.get("llm_model") or "").strip()
    # 简单问题走直搜，不需要改写；但简单问题仍需要拆关键词，
    # 否则“五险一金”这类合并词很难命中具体法条。
    needs_llm = bool(workflow["rerank"] or workflow["decompose"] or
                     (route == "complex" and workflow["rewrite"]))
    api = None
    upstream = ""
    if needs_llm:
        if not model_name:
            raise ValueError(
                "RAG 页尚未选择用于检索的大模型；请先在 RAG 页选择并保存")
        api, upstream = _api_for_model(model_name)

    query = ""
    query_variants = []
    if route == "complex" and workflow["rewrite"]:
        rewrite_started = time.time()
        query = _rewrite_query(
            api, upstream, question, thinking=effective_thinking)
        add_step("rewrite", status="ok", query=query,
                 duration_ms=int((time.time() - rewrite_started) * 1000))
        if workflow["original"]:
            query_variants.append(question)
        candidate = str(query or "").strip()
        if candidate and candidate not in query_variants:
            query_variants.append(candidate)
    else:
        add_step("rewrite", status="skipped",
                 reason="简单问题走直搜" if route == "simple" else "工作流已关闭改写")
    if not query_variants:
        query_variants.append(question)

    subqueries = []
    if workflow["decompose"]:
        decompose_started = time.time()
        subqueries = _decompose_query(
            api, upstream, question, thinking=effective_thinking,
            max_queries=max_subqueries)
        add_step("decompose", status="ok" if subqueries else "empty",
                 queries=subqueries,
                 duration_ms=int((time.time() - decompose_started) * 1000))
        for subquery in subqueries:
            subquery = str(subquery or "").strip()
            if subquery and subquery not in query_variants:
                query_variants.append(subquery)
    else:
        add_step("decompose", status="disabled")

    trace["query_variants"] = list(query_variants)
    trace["subqueries"] = list(subqueries)

    ids = dataset_ids if isinstance(dataset_ids, list) else []
    ids = [str(x).strip() for x in ids if str(x).strip()]
    if not ids:
        ids = list(cfg.get("dataset_ids") or [])
    if not ids:
        ids = [d["id"] for d in ragflow_client.list_datasets(cfg)]
    if not ids:
        raise ragflow_client.RAGFlowError("RAGFlow 当前账户没有可访问的知识库")

    try:
        top_k = int(top_k)
    except (TypeError, ValueError):
        top_k = cfg.get("top_k") or 5
    top_k = max(1, min(20, top_k))
    # 候选集比最终返回略宽，但不要过度放大 page_size：RAGFlow 的
    # 向量召回/rerank 会随候选数增加而变慢，曾出现 15 秒超时。
    candidate_k = min(20, max(top_k + 3, 8))
    add_step("queries", route=route, variants=list(query_variants),
             dataset_ids=ids, top_k=top_k, candidate_k=candidate_k)

    attempt = 1
    effective_min = min_similarity
    best_similarity = 0.0
    fallback = False
    low_confidence = False
    threshold_chunks = []
    ranked = []
    while True:
        found = {}
        for variant in query_variants:
            retrieve_started = time.time()
            raw_chunks = ragflow_client.retrieve(
                cfg, variant, ids, candidate_k)
            variant_best = 0.0
            for chunk in raw_chunks:
                if not isinstance(chunk, dict):
                    continue
                try:
                    score = float(chunk.get("similarity") or 0)
                except (TypeError, ValueError):
                    score = 0.0
                variant_best = max(variant_best, score)
                best_similarity = max(best_similarity, score)
                key = (str(chunk.get("document") or ""),
                       str(chunk.get("dataset") or ""),
                       str(chunk.get("content") or ""))
                previous = found.get(key)
                if previous is None or score > previous[0]:
                    found[key] = (score, chunk)
            add_step("retrieve", attempt=attempt, query=variant,
                     count=len(raw_chunks),
                     best_similarity=round(variant_best, 4),
                     duration_ms=int((time.time() - retrieve_started) * 1000))

        ranked = sorted(found.values(), key=lambda item: item[0],
                        reverse=True)
        threshold_chunks = [dict(chunk) for score, chunk in ranked
                            if score >= effective_min][:candidate_k]
        add_step("similarity_filter", attempt=attempt,
                 min_similarity=effective_min, input=len(found),
                 kept=len(threshold_chunks),
                 best_similarity=round(best_similarity, 4))

        if threshold_chunks:
            add_step("grade", attempt=attempt, status="pass",
                     kept=len(threshold_chunks),
                     best_similarity=round(best_similarity, 4))
            break
        if attempt >= max_attempts:
            fallback = True
            low_confidence = bool(ranked)
            threshold_chunks = [dict(chunk) for score, chunk in ranked[:top_k]]
            add_step("grade", attempt=attempt, status="fail",
                     best_similarity=round(best_similarity, 4))
            add_step("fallback", route="direct_raw",
                     count=len(threshold_chunks),
                     reason="重试达到上限，回退到原始相似度排序")
            break
        add_step("grade", attempt=attempt, status="retry",
                 best_similarity=round(best_similarity, 4))
        effective_min = max(0.05, round(effective_min - 0.05, 2))
        candidate_k = min(20, candidate_k + 3)
        attempt += 1
        add_step("adjust", next_attempt=attempt,
                 min_similarity=effective_min, candidate_k=candidate_k)

    chunks = threshold_chunks
    rerank_error = ""
    rerank_selected = 0
    rerank_fallback = False
    rerank_diag = {}
    if workflow["rerank"] and not fallback and threshold_chunks:
        rerank_started = time.time()
        try:
            selected_chunks = _relevance_filter(
                api, upstream, question, threshold_chunks,
                thinking=effective_thinking, diagnostics=rerank_diag)
            rerank_selected = len(selected_chunks)
            if selected_chunks:
                # 复核只负责排序/挑重点，不能把原始召回的正确答案直接丢掉。
                # 保留复核选中的片段在前的顺序，同时追加其余候选供模型判断。
                selected_keys = {
                    (str(chunk.get("document") or ""),
                     str(chunk.get("dataset") or ""),
                     str(chunk.get("content") or ""))
                    for chunk in selected_chunks
                }
                chunks = list(selected_chunks) + [
                    chunk for chunk in threshold_chunks
                    if (str(chunk.get("document") or ""),
                        str(chunk.get("dataset") or ""),
                        str(chunk.get("content") or "")) not in selected_keys
                ]
                add_step("llm_rerank", status="ok",
                         input=len(threshold_chunks),
                         selected=rerank_selected, kept=len(chunks),
                         raw=rerank_diag.get("raw", ""),
                         values=rerank_diag.get("values"),
                         duration_ms=int((time.time() - rerank_started) * 1000))
            elif workflow["rerank_fallback"]:
                # 复核模型在这套法律语料上经常把正确法条全部判成不相关；
                # 默认回退到原始召回，保证结果至少不比直搜差。
                rerank_fallback = True
                chunks = threshold_chunks
                add_step("llm_rerank", status="fallback",
                         input=len(threshold_chunks), selected=0,
                         kept=len(chunks),
                         raw=rerank_diag.get("raw", ""),
                         values=rerank_diag.get("values"),
                         reason="复核未选中任何片段，回退原始召回",
                         duration_ms=int((time.time() - rerank_started) * 1000))
            else:
                chunks = []
                add_step("llm_rerank", status="empty",
                         input=len(threshold_chunks), selected=0, kept=0,
                         raw=rerank_diag.get("raw", ""),
                         values=rerank_diag.get("values"),
                         reason="复核未选中任何片段，严格模式返回空",
                         duration_ms=int((time.time() - rerank_started) * 1000))
        except openai_client.OpenAIError as e:
            rerank_error = str(e)
            add_step("llm_rerank", status="error", error=rerank_error)
    elif not workflow["rerank"]:
        add_step("llm_rerank", status="disabled")
    elif fallback:
        add_step("llm_rerank", status="skipped",
                 reason="回退直搜保留原始召回，不再硬过滤")
    else:
        add_step("llm_rerank", status="skipped",
                 reason="没有达到相似度阈值的片段")

    # 复核阶段使用更宽的候选集，最终才按用户配置的片段数截断。
    chunks = chunks[:top_k]

    if chunks and rerank_fallback:
        note = "大模型复核未选中片段，已回退原始召回；结果可能需要人工判断"
    elif chunks:
        note = ""
    elif low_confidence:
        note = "重试达到上限，且没有可用的原始召回片段"
    elif threshold_chunks:
        note = "大模型复核后没有与本问题直接相关的片段"
    else:
        note = "没有片段达到最低相似度，该问题可能不在当前知识库覆盖范围内"
    return {
        "question": question,
        "model": model_name,
        "route": route,
        "route_reason": route_reason,
        "rewritten_query": query,
        "query_variants": query_variants,
        "subqueries": subqueries,
        "dataset_ids": ids,
        "chunks": chunks,
        "count": len(chunks),
        "best_similarity": round(best_similarity, 4),
        "min_similarity": min_similarity,
        "effective_min_similarity": effective_min,
        "thinking": effective_thinking,
        "workflow": workflow,
        "attempts": attempt,
        "max_attempts": max_attempts,
        "fallback": fallback,
        "low_confidence": low_confidence,
        "llm_reranked": bool(workflow["rerank"] and not rerank_error and
                             not fallback),
        "rerank_selected": rerank_selected,
        "rerank_fallback": rerank_fallback,
        "rerank_error": rerank_error,
        "note": note,
    }


def execute(name, args):
    """执行内置工具，返回 (text, is_error)。"""
    args = args if isinstance(args, dict) else {}
    cfg = ragflow_client.load_config()
    try:
        if name == "ragflow_list_datasets":
            datasets = ragflow_client.list_datasets(cfg)
            return json.dumps({"datasets": datasets, "count": len(datasets)},
                              ensure_ascii=False, indent=2), False
        if name == LLM_TOOL_NAME:
            question = str(args.get("question") or "").strip()
            if not question:
                return f"{LLM_TOOL_NAME} 缺少 question 参数", True
            try:
                result = llm_retrieve(
                    question, dataset_ids=args.get("dataset_ids"),
                    top_k=args.get("top_k"), cfg=cfg, source="agent")
            except openai_client.OpenAIError as e:
                return f"大模型检索失败：{e}", True
            except (ValueError, RuntimeError, ragflow_client.RAGFlowError, OSError) as e:
                return f"大模型检索失败：{type(e).__name__}: {e}", True
            return json.dumps(result, ensure_ascii=False, indent=2), False
        if name == "ragflow_search":
            question = str(args.get("question") or "").strip()
            if not question:
                return "ragflow_search 缺少 question 参数", True
            dataset_ids = args.get("dataset_ids")
            if not isinstance(dataset_ids, list):
                dataset_ids = []
            dataset_ids = [str(x).strip() for x in dataset_ids if str(x).strip()]
            if not dataset_ids:
                dataset_ids = list(cfg.get("dataset_ids") or [])
            if not dataset_ids:
                # 没有默认知识库时自动检索账户下全部知识库。
                dataset_ids = [d["id"] for d in ragflow_client.list_datasets(cfg)]
            if not dataset_ids:
                return "RAGFlow 当前账户没有可访问的知识库", True
            top_k = args.get("top_k")
            try:
                top_k = int(top_k)
            except (TypeError, ValueError):
                top_k = 5
            top_k = max(1, min(20, top_k))
            chunks = ragflow_client.retrieve(cfg, question, dataset_ids, top_k)
            return json.dumps({
                "question": question,
                "dataset_ids": dataset_ids,
                "chunks": chunks,
                "count": len(chunks),
            }, ensure_ascii=False, indent=2), False
    except ragflow_client.RAGFlowError as e:
        return f"RAGFlow 工具调用失败：{e}", True
    except (OSError, TypeError, ValueError) as e:
        return f"RAGFlow 工具执行失败：{type(e).__name__}: {e}", True
    return f"未知 Agent 内置工具：{name}", True
