#!/usr/bin/env python3
"""web-to-llm — turn web pages into clean Markdown / JSON for LLMs.

Zero third-party dependencies (html.parser + urllib). Removes scripts, styles,
navigation, footers and forms; keeps headings, lists, links, code, tables and
images; resolves relative URLs; estimates tokens and can split into chunks.

Usage:
    python web_to_llm.py https://example.com/article
    python web_to_llm.py https://example.com --json --chunks 4000
    python web_to_llm.py --file page.html
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import sys
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

SKIP_TAGS = {
    "script", "style", "noscript", "template", "svg", "canvas", "iframe", "form",
    "nav", "footer", "header", "aside", "button", "select", "option", "textarea",
    "dialog", "menu",
}
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
}
BLOCK_TAGS = {
    "p", "div", "section", "article", "main", "figure", "figcaption", "dl", "dt",
    "dd", "address", "details", "summary",
}
HEADINGS = {f"h{i}": i for i in range(1, 7)}
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = len(CJK_RE.findall(text))
    return cjk + math.ceil((len(text) - cjk) / 4)


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

def _looks_like_text(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return any(x in ct for x in ("text/html", "application/xhtml", "text/plain", "text/markdown"))


def _decode_bytes(raw: bytes, content_type: str = "") -> str:
    m = re.search(r"charset=([\w.-]+)", content_type or "", re.I)
    if not m:
        head = raw[:4096].decode("ascii", "ignore")
        m = re.search(r'<meta[^>]+charset=["\']?\s*([\w.-]+)', head, re.I)
    charset = m.group(1) if m else "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def fetch_url(url: str, timeout: float = 20.0) -> tuple[str, str]:
    """Return (html_text, final_url). Only http/https URLs are accepted."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("only http/https URLs are supported")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; web-to-llm/1.0; +https://github.com/)",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        contentType = resp.headers.get("Content-Type", "")
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        final_url = resp.geturl()
    if encoding == "gzip":
        raw = gzip.decompress(raw)
    elif encoding == "deflate":
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    if not _looks_like_text(contentType):
        raise ValueError(f"unsupported content type: {contentType or 'unknown'}")
    return _decode_bytes(raw, contentType), final_url


# ---------------------------------------------------------------------------
# HTML -> Markdown
# ---------------------------------------------------------------------------

class MarkdownExtractor(HTMLParser):
    def __init__(self, base_url: str = ""):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.out: list[str] = []
        self.skip_stack: list[str] = []
        self.in_pre = False
        self.pre_buf: list[str] = []
        self.in_title = False
        self.title_buf: list[str] = []
        self.title = ""
        self.h1_seen = False
        self.links: list[str] = []
        self.headings: list[str] = []
        self.link_stack: list[dict] = []
        self.list_stack: list[dict] = []
        self.in_table = False
        self.table_rows: list[list[str]] = []
        self.table_row: Optional[list[str]] = None
        self.table_cell: Optional[list[str]] = None
        self.table_depth = 0

    # -- helpers ---------------------------------------------------------
    def _resolve(self, href: str) -> str:
        if not href:
            return ""
        if href.startswith("#") or href.lower().startswith("javascript:"):
            return ""
        absolute = urllib.parse.urljoin(self.base_url, href.strip())
        if absolute.startswith(("http://", "https://")):
            if absolute not in self.links:
                self.links.append(absolute)
            return absolute
        return ""

    def _emit(self, text: str) -> None:
        if self.link_stack:
            self.link_stack[-1]["text"].append(text)
        elif self.table_cell is not None:
            self.table_cell.append(text)
        else:
            self.out.append(text)

    def _emit_block_break(self) -> None:
        if not self.skip_stack and not self.link_stack:
            self.out.append("\n\n")

    # -- parser callbacks -------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}

        if tag == "title":
            self.in_title = True
            self.title_buf = []
            return
        if tag in ("head", "meta", "link", "base"):
            if tag == "base" and attrs_dict.get("href") and not self.base_url:
                self.base_url = attrs_dict["href"]
            return
        if tag in SKIP_TAGS:
            if tag not in VOID_TAGS:
                self.skip_stack.append(tag)
            return
        if self.skip_stack:
            return
        if self.in_title:
            return

        # tables ------------------------------------------------------------
        if tag == "table":
            self.table_depth += 1
            if self.table_depth == 1:
                self.in_table = True
                self.table_rows = []
                return
        if self.in_table:
            if tag == "tr":
                self.table_row = []
            elif tag in ("td", "th"):
                self.table_cell = []
            return

        # blocks ------------------------------------------------------------
        if tag in BLOCK_TAGS:
            self._emit_block_break()
        elif tag == "br":
            self._emit("\n")
        elif tag == "hr":
            self.out.append("\n\n---\n\n")
        elif tag in HEADINGS:
            level = HEADINGS[tag]
            if tag == "h1":
                self.h1_seen = True
            self.out.append("\n\n" + "#" * level + " ")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "code" and not self.in_pre:
            self._emit("`")
        elif tag == "pre":
            self.in_pre = True
            self.pre_buf = []
        elif tag == "blockquote":
            self.out.append("\n\n> ")
        elif tag == "a":
            href = self._resolve(attrs_dict.get("href", ""))
            self.link_stack.append({"href": href, "text": []})
        elif tag == "img":
            src = self._resolve(attrs_dict.get("src", ""))
            alt = attrs_dict.get("alt", "").replace("]", "") or "image"
            if src:
                self._emit(f"![{alt}]({src})")
        elif tag == "li":
            depth = max(0, len(self.list_stack) - 1)
            if self.list_stack and self.list_stack[-1]["type"] == "ol":
                self.list_stack[-1]["n"] += 1
                prefix = f"{self.list_stack[-1]['n']}. "
            else:
                prefix = "- "
            if self.out and not self.out[-1].endswith("\n"):
                self.out.append("\n")
            self.out.append("  " * depth + prefix)
        elif tag in ("ul", "ol"):
            self.list_stack.append({"type": tag, "n": 0})
        if tag in ("ul", "ol", "p", "div", "table", "pre", "blockquote"):
            pass  # breaks handled below for closing tags

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in ("br",):
            if not self.skip_stack:
                self._emit("\n")
        elif tag == "img":
            self.handle_starttag(tag, attrs)
        elif tag == "hr":
            self.handle_starttag(tag, attrs)
        # ignore other self-closing tags

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self.in_title = False
            self.title = " ".join("".join(self.title_buf).split())
            return
        if tag in SKIP_TAGS:
            if tag in self.skip_stack:
                # pop until (and including) the matching tag
                while self.skip_stack:
                    top = self.skip_stack.pop()
                    if top == tag:
                        break
            return
        if self.skip_stack:
            return

        if self.in_table:
            if tag in ("td", "th") and self.table_cell is not None:
                if self.table_row is not None:
                    cell = " ".join("".join(self.table_cell).split()).replace("|", "\\|")
                    self.table_row.append(cell)
                self.table_cell = None
            elif tag == "tr" and self.table_row is not None:
                self.table_rows.append(self.table_row)
                self.table_row = None
            elif tag == "table":
                self.table_depth -= 1
                if self.table_depth == 0:
                    self.in_table = False
                    self._flush_table()
            return

        if tag == "pre" and self.in_pre:
            self.in_pre = False
            content = "".join(self.pre_buf).strip("\n")
            self.out.append("\n\n```\n" + content + "\n```\n\n")
        elif tag in HEADINGS:
            self.out.append("\n\n")
        elif tag in BLOCK_TAGS:
            self.out.append("\n\n")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "code" and not self.in_pre:
            self._emit("`")
        elif tag == "li":
            pass
        elif tag in ("ul", "ol"):
            if self.list_stack:
                self.list_stack.pop()
            self.out.append("\n\n" if not self.list_stack else "\n")
        elif tag == "blockquote":
            self.out.append("\n\n")
        elif tag == "a":
            if self.link_stack:
                link = self.link_stack.pop()
                text = " ".join("".join(link["text"]).split())
                href = link["href"]
                if href and text:
                    marker = f"[{text}]({href})"
                else:
                    marker = text or href
                if marker:
                    if self.link_stack:
                        self.link_stack[-1]["text"].append(marker)
                    elif self.table_cell is not None:
                        self.table_cell.append(marker)
                    else:
                        self.out.append(marker)

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_buf.append(data)
            return
        if self.skip_stack:
            return
        if self.in_table:
            if self.table_cell is not None and data:
                self.table_cell.append(data)
            return
        if self.in_pre:
            self.pre_buf.append(data)
            return
        text = re.sub(r"\s+", " ", data)
        if text.strip() == "":
            # Keep a single separating space only when it exists between words.
            if text and self.out and not self.out[-1].endswith((" ", "\n")):
                self.out.append(" ")
            return
        self._emit(text)

    # -- output -----------------------------------------------------------
    def _flush_table(self) -> None:
        rows = [r for r in self.table_rows if r]
        self.table_rows = []
        if not rows:
            return
        width = max(len(r) for r in rows)
        norm = [r + [""] * (width - len(r)) for r in rows]
        lines = ["| " + " | ".join(norm[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
        lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
        self.out.append("\n\n" + "\n".join(lines) + "\n\n")

    def markdown(self) -> str:
        # Capture heading texts from the generated markdown for metadata.
        md = "".join(self.out)
        md = re.sub(r"[ \t]+\n", "\n", md)
        md = re.sub(r"\n{3,}", "\n\n", md).strip()
        if not self.h1_seen and self.title:
            md = f"# {self.title}\n\n{md}"
        return md + "\n"

    def heading_list(self) -> list[str]:
        md = "".join(self.out)
        return [m.group(2).strip() for m in re.finditer(r"^(#{1,6})\s+(.*)$", md, re.M)]


def html_to_markdown(html: str, base_url: str = "") -> dict:
    parser = MarkdownExtractor(base_url=base_url)
    parser.feed(html)
    parser.close()
    if parser.in_table and parser.table_rows:
        parser._flush_table()
    md = parser.markdown()
    headings = parser.heading_list()
    return {
        "title": parser.title,
        "markdown": md,
        "links": parser.links,
        "headings": headings,
        "chars": len(md),
        "tokens_est": estimate_tokens(md),
    }


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def split_chunks(markdown: str, max_chars: int = 3000) -> list[str]:
    """Split markdown into paragraph-aligned chunks no longer than max_chars."""
    max_chars = max(200, max_chars)
    blocks = [b.strip() for b in re.split(r"\n{2,}", markdown) if b.strip()]
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for block in blocks:
        # Hard-split oversized blocks (long code fences / paragraphs).
        pieces = [block]
        if len(block) > max_chars:
            pieces = [block[i:i + max_chars] for i in range(0, len(block), max_chars)]
        for piece in pieces:
            addition = len(piece) + (2 if current else 0)
            if current and size + addition > max_chars:
                chunks.append("\n\n".join(current))
                current, size = [], 0
                addition = len(piece)
            current.append(piece)
            size += addition
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def extract(url: Optional[str] = None, file: Optional[str] = None, timeout: float = 20.0) -> dict:
    if file:
        html = Path(file).read_text(encoding="utf-8", errors="replace")
        final_url = url or ""
    elif url:
        html, final_url = fetch_url(url, timeout=timeout)
    else:
        raise ValueError("provide a URL or --file")
    result = html_to_markdown(html, base_url=final_url)
    result["url"] = final_url or (url or "")
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="web_to_llm",
        description="Convert web pages to clean Markdown/JSON for LLM context (zero dependencies).",
    )
    p.add_argument("url", nargs="?", help="http(s) URL to fetch")
    p.add_argument("--file", help="read HTML from a local file instead of fetching")
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--json", action="store_true", help="emit JSON with metadata and links")
    p.add_argument("--chunks", nargs="?", const=3000, type=int, metavar="MAX_CHARS",
                   help="split output into paragraph-aligned chunks (default 3000 chars)")
    p.add_argument("-o", "--output", help="write result to file instead of stdout")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.url and not args.file:
        build_parser().error("provide a URL or --file")
    try:
        result = extract(args.url, args.file, timeout=args.timeout)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.chunks:
        result["chunks"] = split_chunks(result["markdown"], args.chunks)
        result["chunk_count"] = len(result["chunks"])

    if args.json:
        text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    elif args.chunks:
        text = "\n\n<!-- chunk -->\n\n".join(result["chunks"]) + "\n"
    else:
        text = result["markdown"]

    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"written {len(text)} chars -> {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())