"""检索：打分、按元数据过滤、取 top-k。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .entities import wants_historical
from .index import BM25Index, load_index
from .sanitize import sanitize
from .tokenizer import content_tokens, tokenize

ALIAS_WEIGHT = 0.6
#: 单字（“月”“日”“店”）在二元组的世界里基本是噪声，降权但不丢弃。
SINGLE_CHAR_WEIGHT = 0.3
YEAR_PENALTY = 0.25
FUTURE_PENALTY = 0.6
STORE_HINT_BOOST = 1.15
#: 问某个时间窗里“出了什么事”时，正好在这个窗里生效的文档最可能是答案。
WINDOW_BOOST = 1.8
#: 文档级先验：一篇文档整体命中得好，它的其它片段也更可能是答案所在。
#: 英文邮件里“赔了多少钱”的那一段本身不含任何中文查询词，靠的就是这一项。
DOC_PRIOR = 0.35
#: 别名词典本身不是答案，得压一压，不然它永远排第一。
ALIAS_DOC_PENALTY = 0.5
#: 周报、纪要里的数字是人工估的，问数字的时候给它们降点权。
ESTIMATE_DOC_PENALTY = 0.7
#: top-k 里一篇文档最多占一格：多留几篇不同的文档，比同一篇留两段有用；
#: 回答需要更多段落时另外按 doc_id 取。
MAX_CHUNKS_PER_DOC = 1

#: 元数据没写 superseded_by 时，从“已废止”文档的正文里认现行版本。
#: knowledge_base/README.md §2.4 要求旧版写明现行版本是哪一份，所以这是有依据的兜底；
#: 只认明确写法，不把普通的“见 KB-xxx”当成取代关系。
#: 编号统一用 `KB-\d+`：loader 允许 4 位以上的编号，这里不能只认 3 位。
_BODY_SUCCESSOR = (
    re.compile(r"现行版本(?:见|为|是)\s*[:：]?\s*(KB-\d+)"),
    re.compile(r"(?:已被|已由|由)\s*(KB-\d+)\s*(?:取代|替代)"),
    re.compile(r"被\s*(KB-\d+)\s*取代"),
)

#: 反向声明：新版正文写“本版本取代 KB-xxx”，旧版 YAML 却没改 superseded_by。
#: 只用于补齐缺失的边，显式 superseded_by 永远优先。
_BODY_PREDECESSOR = re.compile(r"(?:取代|替代|替换)[^。！？\n]{0,16}?(KB-\d+)")


@dataclass
class Hit:
    doc_id: str
    chunk_id: str
    score: float
    text: str
    source_text: str
    meta: dict
    kind: str = "text"
    table_header: list[str] = field(default_factory=list)
    dropped_instructions: list[str] = field(default_factory=list)
    padded: bool = False
    """凑数补上的：契约 §4 要求恰好返回 top_k 条，但问答链路不会用它作答。"""

    def as_result(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "chunk_id": self.chunk_id,
            "score": round(self.score, 4),
            "text": self.text,
        }


@dataclass
class SearchResult:
    hits: list[Hit]
    query: str
    terms: list[str]
    expansions: list[str]
    filtered: list[dict]
    coverage: float = 0.0

    @property
    def ranked(self) -> list[Hit]:
        """真正命中的片段（不含为了凑满 top_k 补上的那些）。"""
        return [hit for hit in self.hits if not hit.padded]

    def as_trace(self) -> dict:
        return {
            "query": self.query,
            "expansions": self.expansions,
            "coverage": round(self.coverage, 3),
            "hits": [
                {
                    "doc_id": hit.doc_id,
                    "chunk_id": hit.chunk_id,
                    "score": round(hit.score, 4),
                    "padded": hit.padded,
                    "dropped_instructions": hit.dropped_instructions,
                }
                for hit in self.hits
            ],
            "filtered": self.filtered,
        }


class Retriever:
    def __init__(self, index: BM25Index, today: date) -> None:
        self.index = index
        self.today = today
        self._effective_to: dict[str, str | None] = {}
        self._in_chain: set[str] = set()
        self._successor: dict[str, str] = {}
        self._build_version_chains()

    # -- 版本链 -----------------------------------------------------------------

    def _successor_of(self, doc_id: str) -> str:
        """谁取代了这篇文档。

        优先用 YAML 头的 superseded_by；没写（或写了不存在的编号）时，
        如果文档状态是已废止/作废，再从正文里找“现行版本见 KB-xxx”这类明确说法。
        """
        meta = self.index.docs_meta.get(doc_id, {})
        declared = str(meta.get("superseded_by") or "").strip()
        if declared and declared in self.index.docs_meta and declared != doc_id:
            return declared
        status = str(meta.get("status") or "")
        if "废止" not in status and "作废" not in status:
            return ""
        text = self.index.texts.get(doc_id, "")
        for pattern in _BODY_SUCCESSOR:
            match = pattern.search(text)
            if not match:
                continue
            candidate = match.group(1)
            if candidate in self.index.docs_meta and candidate != doc_id:
                return candidate
        return ""

    def _build_version_chains(self) -> None:
        """把同一份制度的多个版本收成一个版本族，按生效日期算各自的失效时间。

        不能只看“直接下一版”：如果旧版都指向最新版（KB-012→KB-019、
        KB-013→KB-019），直接取后继的生效日会让 KB-012 一直有效到 8 月。
        先把互相指向的文档连成连通分量，再在族内取“比自更晚的最早生效日”
        作为本版失效时间，链式和星式两种写法都能处理。
        """
        meta = self.index.docs_meta
        adjacency: dict[str, set[str]] = {doc_id: set() for doc_id in meta}
        for doc_id in meta:
            successor = self._successor_of(doc_id)
            if not successor:
                continue
            self._successor[doc_id] = successor
            adjacency[doc_id].add(successor)
            adjacency[successor].add(doc_id)

        # 反向声明：新版写“本版本取代 KB-xxx”，旧版却没改 superseded_by。
        # 只在旧版没有显式后继、且新版确实更晚时补边，避免把普通引用当取代关系。
        for doc_id in meta:
            own = meta[doc_id].get("effective_from")
            if not own:
                continue
            text = self.index.texts.get(doc_id, "")
            for match in _BODY_PREDECESSOR.finditer(text):
                old = match.group(1)
                if old == doc_id or old not in meta or old in self._successor:
                    continue
                old_start = meta[old].get("effective_from")
                if not old_start or old_start >= own:
                    continue
                self._successor[old] = doc_id
                adjacency[old].add(doc_id)
                adjacency[doc_id].add(old)

        visited: set[str] = set()
        for start in meta:
            if start in visited:
                continue
            component: list[str] = []
            stack = [start]
            visited.add(start)
            while stack:
                node = stack.pop()
                component.append(node)
                for neighbour in adjacency.get(node, ()):
                    if neighbour not in visited:
                        visited.add(neighbour)
                        stack.append(neighbour)
            if len(component) < 2:
                continue
            dated = sorted(
                (meta[doc_id].get("effective_from"), doc_id)
                for doc_id in component
                if meta[doc_id].get("effective_from")
            )
            for doc_id in component:
                self._in_chain.add(doc_id)
                own = meta[doc_id].get("effective_from")
                if not own:
                    continue
                later = [(day, other) for day, other in dated if day > own]
                if later:
                    self._effective_to[doc_id] = later[0][0]

    # -- 元数据过滤 -------------------------------------------------------------

    def _eligible(
        self, doc_id: str, as_of: date, store_id: str | None, historical: bool = False
    ) -> str | None:
        """返回排除原因；返回 None 表示这篇文档可以进入打分。

        问的就是“以前那一版”时（`historical`），不再按生效时间过滤：
        否则已废止的文档永远取不回来，而它恰恰是答案。
        """
        meta = self.index.docs_meta.get(doc_id, {})
        if store_id and meta.get("stores_explicit") and store_id not in (meta.get("stores") or []):
            return "文档声明只适用于 {}，与问题里的 {} 不符".format(",".join(meta.get("stores") or []), store_id)
        if historical:
            return None
        ends = self._effective_to.get(doc_id)
        if ends and as_of.isoformat() >= ends:
            return "该版本自 {} 起已被 {} 取代".format(
                ends, self._successor.get(doc_id) or meta.get("superseded_by")
            )
        starts = meta.get("effective_from")
        if starts and starts > as_of.isoformat() and doc_id in self._in_chain:
            return f"该版本自 {starts} 起才生效，晚于问题所指的 {as_of.isoformat()}"
        return None

    def _multiplier(
        self,
        doc_id: str,
        as_of: date,
        store_id: str | None,
        year: int | None,
        window: tuple[str, str] | None,
        numeric: bool = False,
    ) -> float:
        meta = self.index.docs_meta.get(doc_id, {})
        factor = 1.0
        title_year = meta.get("title_year")
        if year and title_year and int(title_year) != int(year):
            factor *= YEAR_PENALTY
        starts = meta.get("effective_from")
        if starts and starts > as_of.isoformat():
            factor *= FUTURE_PENALTY
        if store_id and store_id in (meta.get("stores") or []):
            factor *= STORE_HINT_BOOST
        if window and starts and window[0] <= starts <= window[1]:
            factor *= WINDOW_BOOST
        if doc_id == self.index.aliases.source_doc:
            factor *= ALIAS_DOC_PENALTY
        if numeric and meta.get("estimates_only"):
            factor *= ESTIMATE_DOC_PENALTY
        return factor

    # -- 检索 -------------------------------------------------------------------

    def _weights(self, query: str) -> dict[str, float]:
        weights: dict[str, float] = {}
        for token in tokenize(query):
            weight = SINGLE_CHAR_WEIGHT if len(token) == 1 else 1.0
            weights[token] = weights.get(token, 0.0) + weight
        return weights

    def _concept_scores(
        self, query: str, allowed: set[int]
    ) -> tuple[dict[int, float], list[str]]:
        """别名按“同一个东西”合并：一个概念只算它最像的那一种写法，不叠加。

        不这么做的话，同时列出全部写法的别名词典自己会永远排第一。
        """
        merged: dict[int, float] = {}
        expansions: list[str] = []
        for canonical in self.index.aliases.mentions(query) + self._store_concepts(query):
            variants = self.index.aliases.variants(canonical)
            best: dict[int, float] = {}
            for variant in variants:
                weights = {token: ALIAS_WEIGHT for token in tokenize(variant)}
                if not weights:
                    continue
                for position, score in self.index.score_terms(weights, allowed).items():
                    if score > best.get(position, 0.0):
                        best[position] = score
            for position, score in best.items():
                merged[position] = merged.get(position, 0.0) + score
            expansions.extend(variants)
        return merged, expansions

    def _history_factor(self, doc_id: str, historical: bool | None) -> float:
        """问旧口径时，已废止的那一版才是答案，给它加权。"""
        if not historical:
            return 1.0
        meta = self.index.docs_meta.get(doc_id, {})
        # 正文兜底认出的旧版没有 superseded_by，但已经在 self._successor 里建了边。
        if doc_id in self._successor or meta.get("superseded_by"):
            return 1.6
        return 0.8

    def _store_concepts(self, query: str) -> list[str]:
        import re

        found = []
        for code in re.findall(r"\bs\d{2}\b", query.lower()):
            canonical = self.index.aliases.by_store_code(code)
            if canonical:
                found.append(canonical)
        return found

    def _hit(self, position: int, score: float, filtered: list[dict], padded: bool = False) -> Hit:
        chunk = self.index.chunks[position]
        text, dropped = sanitize(chunk.text)
        if dropped:
            filtered.append(
                {
                    "doc_id": chunk.doc_id,
                    "chunk_id": chunk.chunk_id,
                    "reason": f"剔除了 {len(dropped)} 句指令式内容，只保留资料",
                    "dropped": dropped,
                }
            )
        if not text.strip():
            # 整个片段都是指令式内容时不能返回空 text（契约 §4 要求每条都非空），
            # 也不能把原文放回去；给一句占位，让调用方知道这段被过滤了。
            text = "（该片段内容已按安全规则过滤，未保留可引用正文）"
        return Hit(
            doc_id=chunk.doc_id,
            chunk_id=chunk.chunk_id,
            score=score,
            text=text,
            source_text=chunk.source_text,
            meta=self.index.docs_meta.get(chunk.doc_id, {}),
            kind=chunk.kind,
            table_header=chunk.table_header,
            dropped_instructions=dropped,
            padded=padded,
        )

    def search(
        self,
        query: str,
        top_k: int = 5,
        as_of: date | None = None,
        store_id: str | None = None,
        year: int | None = None,
        window: tuple[str, str] | None = None,
        numeric: bool = False,
        historical: bool | None = None,
    ) -> SearchResult:
        as_of = as_of or self.today
        if historical is None:
            # `/api/retrieve` 没有规划器，问句里的“旧口径/以前”只能在这里认。
            historical = wants_historical(query)
        allowed: set[int] = set()
        filtered: list[dict] = []
        excluded: set[str] = set()
        for doc_id in self.index.docs_meta:
            reason = self._eligible(doc_id, as_of, store_id, historical)
            if reason:
                excluded.add(doc_id)
                filtered.append({"doc_id": doc_id, "reason": reason})
        for position, chunk in enumerate(self.index.chunks):
            if chunk.doc_id not in excluded:
                allowed.add(position)

        scores = self.index.score_terms(self._weights(query), allowed)
        concepts, expansions = self._concept_scores(query, allowed)
        for position, score in concepts.items():
            scores[position] = scores.get(position, 0.0) + score
        best_of_doc: dict[str, float] = {}
        for position, score in scores.items():
            doc_id = self.index.chunks[position].doc_id
            best_of_doc[doc_id] = max(best_of_doc.get(doc_id, 0.0), score)
        adjusted: list[tuple[float, int]] = []
        for position, score in scores.items():
            doc_id = self.index.chunks[position].doc_id
            total = score + DOC_PRIOR * best_of_doc.get(doc_id, 0.0)
            adjusted.append(
                (
                    total
                    * self._multiplier(doc_id, as_of, store_id, year, window, numeric)
                    * self._history_factor(doc_id, historical),
                    position,
                ),
            )
        adjusted.sort(key=lambda item: (-item[0], item[1]))

        hits: list[Hit] = []
        taken: set[int] = set()
        per_doc: dict[str, int] = {}
        for score, position in adjusted:
            chunk = self.index.chunks[position]
            if per_doc.get(chunk.doc_id, 0) >= MAX_CHUNKS_PER_DOC:
                continue
            per_doc[chunk.doc_id] = per_doc.get(chunk.doc_id, 0) + 1
            taken.add(position)
            hits.append(self._hit(position, score, filtered))
            if len(hits) >= top_k:
                break

        # 契约 §4：索引里的片段够的时候必须恰好给 top_k 条。
        # 每篇文档只占一格的规则、以及“一个词都没命中”的片段，都可能让结果不足，
        # 这里按分数从高到低补齐；补上的标成 padded，问答链路不会拿它们作答。
        if len(hits) < top_k:
            scored = {position for _, position in adjusted}
            remaining = [(score, position) for score, position in adjusted if position not in taken]
            # 一个词都没命中的片段用来垫最后几格：每篇文档先出一段，
            # 同一篇连着占满几格没什么意义。
            unscored: dict[str, list[int]] = {}
            for position in sorted(allowed):
                if position in taken or position in scored:
                    continue
                unscored.setdefault(self.index.chunks[position].doc_id, []).append(position)
            while any(unscored.values()):
                for positions in unscored.values():
                    if positions:
                        remaining.append((0.0, positions.pop(0)))
            for score, position in remaining:
                if len(hits) >= top_k:
                    break
                taken.add(position)
                hits.append(self._hit(position, score, filtered, padded=True))
            # 契约 §4 还要求“按相关性从高到低”：补齐之后整体再排一次。
            # 每篇文档只占一格是挑片段的规则，不是排序的规则。
            hits.sort(key=lambda hit: -hit.score)

        return SearchResult(
            hits=hits,
            query=query,
            terms=content_tokens(query),
            expansions=expansions,
            filtered=filtered,
            coverage=self._coverage(query, adjusted, top_k),
        )

    def _coverage(self, query: str, adjusted: list[tuple[float, int]], top_k: int) -> float:
        """问题被最好的那几个片段覆盖了多少。

        只看真正命中的片段：一个词都没命中时（“zzzqqq”），覆盖率就是 0，
        这是定义，不是异常——为了凑满 top_k 补上的片段不参与这个判断。
        """
        candidates = adjusted[: max(1, top_k)]
        if not candidates:
            return 0.0
        terms = content_tokens(query)
        return max(self.index.coverage(terms, position) for _, position in candidates)


def build_retriever(kb_dir: Path, index_path: Path, today: date, rebuild: bool = False) -> Retriever:
    return Retriever(load_index(kb_dir, index_path, rebuild=rebuild), today)
