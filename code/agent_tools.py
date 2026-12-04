# -*- coding: utf-8 -*-
r"""Agent 内置工具（不依赖 MCP 服务器）。

这里定义 Agent 可直接调用的 RAGFlow 工具：
    ragflow_list_datasets  列出当前 RAGFlow 账户可访问的知识库
    ragflow_search         在 RAGFlow 知识库中检索相关片段

工具只在 WebUI 进程能读到 RAGFlow API Key 环境变量时启用；工具调用走
code/ragflow_client.py，不经过 MCP 进程。
"""
import json

import ragflow_client

LOCAL_SERVER_ID = "__agent_local__"
LOCAL_LABELS = {
    "ragflow_list_datasets": "RAGFlow 知识库列表",
    "ragflow_search": "RAGFlow 知识库检索",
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


def execute(name, args):
    """执行内置工具，返回 (text, is_error)。"""
    args = args if isinstance(args, dict) else {}
    cfg = ragflow_client.load_config()
    try:
        if name == "ragflow_list_datasets":
            datasets = ragflow_client.list_datasets(cfg)
            return json.dumps({"datasets": datasets, "count": len(datasets)},
                              ensure_ascii=False, indent=2), False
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
