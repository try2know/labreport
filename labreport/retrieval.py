"""Dependency-free Chinese/English lexical retrieval for section context packs."""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

_CJK_RE = re.compile(r"[\u3400-\u9fff]+")
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")

ROLE_WEIGHTS = {
    "task": 1.45,
    "rubric": 1.5,
    "template": 0.95,
    "data": 1.2,
    "code": 0.95,
    "reference": 0.65,
    "unknown": 1.0,
    "sample": 0.0,
}


def tokenize(text: str) -> list[str]:
    tokens = _WORD_RE.findall(text.lower())
    for run in _CJK_RE.findall(text):
        tokens.extend(run)  # single CJK chars aid rare technical terms
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))  # bigrams improve phrase precision
    return tokens


class BM25Index:
    def __init__(self, documents: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.docs = documents
        self.tfs = [Counter(d) for d in documents]
        self.lengths = [len(d) for d in documents]
        self.avgdl = (sum(self.lengths) / len(self.lengths)) if self.lengths else 1.0
        df: Counter[str] = Counter()
        for terms in documents:
            df.update(set(terms))
        n = len(documents)
        self.idf = {t: math.log(1 + (n - freq + 0.5) / (freq + 0.5)) for t, freq in df.items()}

    def scores(self, query: str) -> list[float]:
        q_terms = Counter(tokenize(query))
        scores: list[float] = []
        for i, tf in enumerate(self.tfs):
            score = 0.0
            dl = self.lengths[i] or 1
            for term, qf in q_terms.items():
                f = tf.get(term, 0)
                if not f:
                    continue
                idf = self.idf.get(term, 0.0)
                denom = f + self.k1 * (1 - self.b + self.b * dl / max(self.avgdl, 1.0))
                score += qf * idf * (f * (self.k1 + 1) / denom)
            scores.append(score)
        return scores


_LABEL_CELLS = {"姓名", "学生姓名", "学号", "班级", "指导教师", "教师姓名", "身份证号", "联系电话", "手机号", "邮箱"}


def block_label(block: dict[str, Any]) -> str:
    src = str(block.get("source", ""))
    # Mask a plausible Chinese personal name used as a filename prefix (e.g. 张三_任务书.pdf).
    src = re.sub(r"(^|/)[\u4e00-\u9fff]{2,4}(?=_)", r"\1[姓名已隐藏]", src)
    page = block.get("page")
    loc = f" 第{page}页" if page else ""
    return f"{block.get('id', '?')} | {src}{loc} | {block.get('kind', 'text')}"


def redact_private_text(text: str) -> str:
    """Mask common personal identifiers in prompt excerpts; raw local cache stays unchanged."""
    text = re.sub(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+", "[邮箱已隐藏]", text)
    text = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "[手机号已隐藏]", text)
    text = re.sub(r"(?<!\d)\d{12,18}(?!\d)", "[长编号已隐藏]", text)
    text = re.sub(
        r"(姓名|学生姓名|学号|班级|指导教师|教师姓名|身份证号|联系电话|手机号|邮箱)(\s*[:：]\s*)([^|\s，。；;]{1,20})",
        r"\1\2[已隐藏]",
        text,
    )
    return text


def format_block(block: dict[str, Any], per_block_chars: int = 1800) -> str:
    text = redact_private_text(str(block.get("text", "")).strip())
    if len(text) > per_block_chars:
        text = text[:per_block_chars] + "\n…（单块截断，完整原文在本地 extracted 缓存）"
    if block.get("kind") == "table" and block.get("data"):
        rows = block["data"][:40]
        # Redact every cell: raw table data must never bypass the text redaction.
        rendered_lines = []
        for row in rows:
            cells = [
                redact_private_text(str(cell).strip().replace("\n", " / "))
                for cell in row
            ]
            for idx in range(len(cells) - 1):
                if cells[idx].strip() in _LABEL_CELLS and cells[idx + 1].strip():
                    cells[idx + 1] = "[已隐藏]"
            rendered_lines.append(" | ".join(cells))
        rendered = "\n".join(rendered_lines)
        text = rendered[:per_block_chars]
    return f"〔来源 {redact_private_text(block_label(block))}〕\n{text}"


def retrieve_excerpts(
    blocks: list[dict[str, Any]],
    query: str,
    *,
    char_budget: int = 9000,
    top_k: int = 14,
    exclude_sample: bool = True,
    exclude_roles: tuple[str, ...] | list[str] | set[str] = ("sample", "personal"),
    role_weights: dict[str, float] | None = None,
) -> str:
    excluded = set(exclude_roles)
    candidates = []
    for i, b in enumerate(blocks):
        roles = b.get("roles") or [b.get("primary_role", "unknown")]
        primary = b.get("primary_role", roles[0] if roles else "unknown")
        if (exclude_sample and "sample" in roles) or (excluded & set(roles)):
            continue
        candidates.append((i, b, primary))
    if not candidates or char_budget <= 0:
        return ""

    weights = role_weights or ROLE_WEIGHTS
    index = BM25Index([tokenize(str(b.get("text", ""))) for _, b, _ in candidates])
    raw_scores = index.scores(query)
    scored = []
    for score, (i, b, primary) in zip(raw_scores, candidates):
        weight = max((weights.get(r, 1.0) for r in b.get("roles", [primary])), default=1.0)
        bonus = 1.15 if b.get("kind") == "heading" else 1.0
        scored.append((score * weight * bonus, i, b))
    # Prefer high lexical score; if all zero (very generic query), keep original document order.
    if any(score > 0 for score, _, _ in scored):
        scored.sort(key=lambda item: (-item[0], item[1]))
    else:
        scored.sort(key=lambda item: item[1])

    parts: list[str] = []
    used = 0
    for _, _, block in scored[:top_k]:
        piece = format_block(block)
        if parts and used + len(piece) + 2 > char_budget:
            continue
        remaining = max(0, char_budget - used - 2)
        if remaining < 120:
            break
        if len(piece) > remaining:
            piece = piece[:remaining] + "…"
        parts.append(piece)
        used += len(piece) + 2
    return "\n\n".join(parts)
