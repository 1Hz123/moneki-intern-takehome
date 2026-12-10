"""分词：英文/数字按词切，中文按二元组切。

中文句子没有空格，按空白切会把整句当成一个词，BM25 永远命中不了。
这里不用第三方分词库（只依赖标准库），中文按相邻两字切二元组：
“净营业额” -> 净营 / 营业 / 业额。二元组不需要词典，召回与精度都够用。
"""

from __future__ import annotations

import re
import unicodedata

#: 分词规则变了，索引缓存必须失效。
TOKENIZER_VERSION = "tokenizer-3"

#: 中文里几乎不携带信息的字。只用在“查询覆盖率”上，索引照常保留全部词。
STOP_CHARS = frozenset("的了吗呢是在有和与及或就都也还把被给对从向于个些这那哪什么怎样如何多少几请帮我你他它可以能要想会一下少吧啊呀们么样过得着为所")
STOP_WORDS = frozenset(["the", "a", "an", "of", "to", "in", "is", "are", "and", "or", "for", "on", "at", "it", "this", "that", "how", "what"])

#: 汉字区间：基本区、扩展 A、兼容区。
_CJK_RANGES = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_RUN = re.compile(f"[{_CJK_RANGES}]+")
#: 英文与数字按连续字母数字切；标点、空白都是分隔符。
_LATIN_RUN = re.compile(r"[a-z0-9]+")


def normalise(text: str) -> str:
    """全角转半角、统一大小写，比较与分词都走这一层。"""
    return unicodedata.normalize("NFKC", text or "").lower()


def _cjk_tokens(run: str) -> list[str]:
    """一段连续汉字 -> 相邻两字的二元组；只有一个字时保留这个单字。"""
    if len(run) == 1:
        return [run]
    return [run[index : index + 2] for index in range(len(run) - 1)]


def tokenize(text: str) -> list[str]:
    """英文/数字按词、中文按二元组，产出喂给 BM25 的词表。"""
    normalised = normalise(text)
    tokens: list[str] = []
    cursor = 0
    for match in _CJK_RUN.finditer(normalised):
        tokens.extend(_LATIN_RUN.findall(normalised[cursor : match.start()]))
        tokens.extend(_cjk_tokens(match.group(0)))
        cursor = match.end()
    tokens.extend(_LATIN_RUN.findall(normalised[cursor:]))
    return tokens


def content_tokens(text: str) -> list[str]:
    """去掉虚词之后的查询词，用来算“这个问题被文档覆盖了多少”。"""
    kept = []
    for token in tokenize(text):
        if token in STOP_WORDS:
            continue
        if all(char in STOP_CHARS for char in token):
            continue
        kept.append(token)
    return kept
