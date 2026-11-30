"""硅基拍档只读资料库接入（独立模块，不改 Atlas 默认对话与系统提示）。"""

from partner.qa import answer
from partner.vault import (VAULT_ROOT, doc_count, list_docs, read_doc, ready,
                           reload, search)

__all__ = ["answer", "VAULT_ROOT", "doc_count", "list_docs", "read_doc",
           "ready", "reload", "search"]
