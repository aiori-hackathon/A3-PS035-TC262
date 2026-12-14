"""Lightweight deterministic BM25 retriever over curated FRR & operations runbooks."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from app.resolve.schemas import RunbookCitation

KB_PATH = Path(__file__).resolve().parent / "runbooks" / "frr_troubleshooting_kb.json"
TOKEN_RE = re.compile(r"[a-z0-9_]+")
MAX_TOP_K = 5


def _tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall((text or "").lower())


class RunbookKnowledgeBase:
    """In-memory deterministic BM25 index over verified troubleshooting runbooks."""

    def __init__(self, kb_path: Path = KB_PATH, *, k1: float = 1.5, b: float = 0.75) -> None:
        self.kb_path = kb_path
        self.k1 = k1
        self.b = b
        raw = json.loads(kb_path.read_text(encoding="utf-8"))
        self._entries: list[dict[str, Any]] = list(raw.get("entries", []))
        self._entries_by_id: dict[str, dict[str, Any]] = {
            str(entry["chunk_id"]): entry for entry in self._entries
        }
        self._doc_tokens: list[list[str]] = []
        self._doc_freqs: list[Counter[str]] = []
        self._idf: dict[str, float] = {}
        self._avgdl: float = 1.0
        self._build_index()

    def _build_index(self) -> None:
        df: Counter[str] = Counter()
        total_len = 0
        for entry in self._entries:
            searchable = " ".join([
                str(entry.get("section", "")),
                str(entry.get("category", "")),
                str(entry.get("applicable_conditions", "")),
                str(entry.get("content", "")),
                str(entry.get("limitations", "")),
            ])
            tokens = _tokenize(searchable)
            freqs = Counter(tokens)
            self._doc_tokens.append(tokens)
            self._doc_freqs.append(freqs)
            total_len += len(tokens)
            for term in freqs:
                df[term] += 1

        n_docs = max(1, len(self._entries))
        self._avgdl = max(1.0, total_len / n_docs)
        for term, freq in df.items():
            # Standard Okapi BM25 IDF with +1 smoothing so single-doc matches stay positive.
            self._idf[term] = math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))

    def valid_chunk_ids(self) -> set[str]:
        return set(self._entries_by_id.keys())

    def get_entry(self, chunk_id: str) -> dict[str, Any] | None:
        return self._entries_by_id.get(chunk_id)

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 3,
        min_score: float = 0.5,
    ) -> list[RunbookCitation]:
        """Return bounded top-k RunbookCitation objects ordered deterministically."""
        bounded_k = max(1, min(MAX_TOP_K, int(top_k)))
        q_tokens = _tokenize(query)
        if not q_tokens or not self._entries:
            return []

        scored: list[tuple[float, str, dict[str, Any]]] = []
        for idx, entry in enumerate(self._entries):
            freqs = self._doc_freqs[idx]
            dl = max(1, len(self._doc_tokens[idx]))
            score = 0.0
            for term in set(q_tokens):
                tf = freqs.get(term, 0)
                if tf == 0:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / self._avgdl))
                score += idf * ((tf * (self.k1 + 1.0)) / denom)
            if score >= min_score:
                scored.append((round(score, 4), str(entry["chunk_id"]), entry))

        scored.sort(key=lambda item: (-item[0], item[1]))
        citations: list[RunbookCitation] = []
        for score, chunk_id, entry in scored[:bounded_k]:
            citations.append(
                RunbookCitation(
                    doc_id=str(entry["doc_id"]),
                    chunk_id=chunk_id,
                    source_title=str(entry["source_title"]),
                    source_url=str(entry["source_url"]),
                    section=str(entry["section"]),
                    category=str(entry["category"]),
                    applicable_conditions=str(entry["applicable_conditions"]),
                    limitations=str(entry["limitations"]),
                    excerpt=str(entry["content"])[:1500],
                    relevance_score=score,
                )
            )
        return citations


_DEFAULT_KB: RunbookKnowledgeBase | None = None


def get_knowledge_base() -> RunbookKnowledgeBase:
    global _DEFAULT_KB
    if _DEFAULT_KB is None:
        _DEFAULT_KB = RunbookKnowledgeBase()
    return _DEFAULT_KB


def retrieve_runbooks(query: str, *, top_k: int = 3, min_score: float = 0.5) -> list[RunbookCitation]:
    """Retrieve relevant verified runbook citations using deterministic BM25."""
    return get_knowledge_base().retrieve(query, top_k=top_k, min_score=min_score)
