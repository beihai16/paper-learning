"""PDF 处理：提取正文/页码/章节，原文依据校验，简单全文检索，页面渲染。"""
from __future__ import annotations

import math
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

import pymupdf

# ---------------------------------------------------------------- 提取

HEADING_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+){0,2})\.?|[IVX]+\.|[A-Z]\.)\s+[A-Z][A-Za-z0-9 ,:\-–&/()']{2,80}$"
    r"|^[一二三四五六七八九十]{1,3}、\s*\S.{0,40}$"
    r"|^(?:\d+(?:\.\d+){0,2})[.、]?\s*[一-鿿][^。；，,;]{1,30}$"
)
REF_HEADING_RE = re.compile(r"^\s*(references|bibliography|参考文献)\s*$", re.I | re.M)


def extract_pdf(path: Path) -> dict:
    """返回 {title, pages: [(page_no, text)], sections: [...], warnings: [...]}。页码从 1 开始。"""
    doc = pymupdf.open(path)
    pages: list[tuple[int, str]] = []
    warnings: list[str] = []
    low_text_pages = []
    for i, page in enumerate(doc):
        text = page.get_text("text", sort=True) or ""
        text = _clean(text)
        pages.append((i + 1, text))
        if len(text.strip()) < 200:
            low_text_pages.append(i + 1)
    if low_text_pages:
        warnings.append(
            f"第 {', '.join(map(str, low_text_pages[:15]))} 页可提取文字很少（可能是图片页/扫描页），"
            "这些页面的内容无法可靠用于出题和批改。"
        )
    warnings.append("公式、表格和图片内容通过纯文本提取，可能顺序错乱或缺失；涉及这些内容的检查点会附带说明。")

    sections = _sections_from_toc(doc) or _sections_from_text(pages)
    title = (doc.metadata or {}).get("title") or ""
    if not title or len(title) < 5 or title.lower().startswith(("microsoft", "untitled")):
        title = _guess_title(doc)
    doc.close()
    return {"title": title.strip() or path.stem, "pages": pages, "sections": sections, "warnings": warnings}


def _clean(text: str) -> str:
    text = text.replace("­", "")
    text = re.sub(r"-\n(?=[a-z])", "", text)        # 断词连字符
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _sections_from_toc(doc) -> list[dict]:
    toc = doc.get_toc(simple=True)
    return [{"level": lvl, "title": t.strip(), "page": p} for lvl, t, p in toc if t.strip()]


def _sections_from_text(pages: list[tuple[int, str]]) -> list[dict]:
    out = []
    for page_no, text in pages:
        for line in text.splitlines():
            line = line.strip()
            if 4 <= len(line) <= 90 and HEADING_RE.match(line):
                out.append({"level": line.split()[0].count(".") + 1, "title": line, "page": page_no})
    return out[:80]


def _guess_title(doc) -> str:
    try:
        page = doc[0]
        best, best_size = "", 0.0
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    t = span["text"].strip()
                    if t.lower().startswith("arxiv:"):
                        continue  # arXiv 页边水印
                    if len(t) > 8 and span["size"] > best_size:
                        best, best_size = t, span["size"]
        return best
    except Exception:
        return ""


def render_page_png(path: Path, page_no: int, zoom: float = 1.6) -> bytes:
    doc = pymupdf.open(path)
    try:
        page = doc[page_no - 1]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
        return pix.tobytes("png")
    finally:
        doc.close()


# ---------------------------------------------------------------- 送给模型的正文

def build_paper_text(pages: list[tuple[int, str]], max_chars: int) -> tuple[str, bool]:
    """拼接带页码标记的正文。超长时先去掉参考文献部分，再截断。返回 (text, truncated)。"""
    blocks = [(p, t) for p, t in pages]
    full = _join(blocks)
    if len(full) <= max_chars:
        return full, False
    # 去掉参考文献之后的内容（保留附录前的正文）
    trimmed = []
    for p, t in blocks:
        m = REF_HEADING_RE.search(t)
        if m:
            trimmed.append((p, t[: m.start()] + "\n[参考文献部分已省略]"))
            break
        trimmed.append((p, t))
    text = _join(trimmed)
    if len(text) <= max_chars:
        return text, True
    return text[:max_chars] + "\n[……正文过长，后续内容已截断]", True


def _join(blocks: list[tuple[int, str]]) -> str:
    return "\n\n".join(f"[[第{p}页]]\n{t}" for p, t in blocks)


# ---------------------------------------------------------------- 原文依据校验

def _norm(s: str) -> str:
    s = s.lower()
    s = re.sub(r"-\s+", "", s)
    s = re.sub(r"[\s　]+", " ", s)
    s = re.sub(r"[“”\"'‘’`]", "", s)
    return s.strip()


def verify_quote(quote: str, page_no: int | None, pages: dict[int, str]) -> dict:
    """检查模型给出的引文是否真实出现在原文中。

    返回 {status: verified | page_corrected | approximate | unverified, page, score}。
    """
    nq = _norm(quote)
    if len(nq) < 8:
        return {"status": "unverified", "page": page_no, "score": 0.0}
    order = ([page_no] if page_no in pages else []) + [p for p in pages if p != page_no]
    for p in order:
        if nq in _norm(pages[p]):
            return {"status": "verified" if p == page_no else "page_corrected", "page": p, "score": 1.0}
    # 近似匹配：在页面中寻找最长公共片段
    best_p, best = page_no, 0.0
    for p in order:
        npg = _norm(pages[p])
        if not npg:
            continue
        m = SequenceMatcher(None, nq, npg, autojunk=False).find_longest_match(0, len(nq), 0, len(npg))
        ratio = m.size / len(nq)
        if ratio > best:
            best, best_p = ratio, p
        if ratio >= 0.95:
            break
    if best >= 0.6:
        return {"status": "approximate", "page": best_p, "score": round(best, 2)}
    return {"status": "unverified", "page": page_no, "score": round(best, 2)}


# ---------------------------------------------------------------- 简单检索

def _tokens(text: str) -> list[str]:
    text = text.lower()
    words = re.findall(r"[a-z][a-z0-9\-]{2,}", text)
    cjk = re.findall(r"[一-鿿]", text)
    bigrams = [cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)]
    return words + bigrams


STOP = set("the and for with that this from are was were which have has been our their its into than then also can not but these those such use used using based".split())


class PaperIndex:
    """按段落切分的 TF-IDF 检索，为出题/批改/提示提供相关原文片段。"""

    def __init__(self, pages: list[tuple[int, str]], chunk_chars: int = 700):
        self.chunks: list[tuple[int, str]] = []
        for p, t in pages:
            buf = ""
            for para in re.split(r"\n\s*\n", t):
                if len(buf) + len(para) > chunk_chars and buf:
                    self.chunks.append((p, buf.strip()))
                    buf = ""
                buf += para + "\n"
            if buf.strip():
                self.chunks.append((p, buf.strip()))
        self.tfs = [Counter(w for w in _tokens(c) if w not in STOP) for _, c in self.chunks]
        df: Counter = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = max(len(self.chunks), 1)
        self.idf = {w: math.log((n + 1) / (c + 0.5)) for w, c in df.items()}

    def search(self, query: str, k: int = 3) -> list[dict]:
        qt = [w for w in _tokens(query) if w not in STOP]
        if not qt:
            return []
        scores = []
        for i, tf in enumerate(self.tfs):
            s = sum((1 + math.log(tf[w])) * self.idf.get(w, 0) for w in set(qt) if tf.get(w))
            if s > 0:
                scores.append((s, i))
        scores.sort(reverse=True)
        return [{"page": self.chunks[i][0], "text": self.chunks[i][1], "score": round(s, 2)} for s, i in scores[:k]]
