#!/usr/bin/env python3
"""普通网页文章抓取：入箱工具对 yt-dlp 不认识的链接（博客、新闻、专栏等）的兜底解析。

只用标准库，做法是 readability 的简化版：给正文文本块打分选出正文容器，再把容器里的段落、标题、
列表、引用、代码块和表格按顺序转成 Markdown，同时取页面元信息（标题、作者、发布时间、封面）。
抓不到正文（登录后可见、纯前端渲染、访问限制）时如实返回很短的正文，由调用方的质量门禁判定。
"""

from __future__ import annotations

import codecs
import datetime as dt
import gzip
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("Asia/Shanghai")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_5) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}
FETCH_TIMEOUT_SECONDS = 30
MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 30000  # 笔记里最多保留的正文长度，超出部分截断并在笔记里注明。
MAX_IMAGE_COUNT = 32
MIN_TEXT_CHARS = 120  # 达到这个字数才算抓到了正文；更少时只保留标题和元信息。
SHORT_TEXT_CHARS = 500  # 达到这个字数才算完整正文；更少时质量门禁记为需核验。
MIN_BLOCK_CHARS = 25  # 参与打分的最短文本块，更短的多是导航、按钮和小标题。
BR = "\x00"  # <br> 的占位符：先压掉源码里的换行，再把它还原成换行。
CJK = r"\u2e80-\u2eff\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"

VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
# 整棵子树都不算正文：脚本样式、表单控件、导航和页脚等。
IGNORED_TAGS = {
    "script", "style", "noscript", "template", "svg", "iframe", "head", "nav", "aside", "footer",
    "button", "select", "option", "textarea", "canvas", "video", "audio", "object", "embed", "map",
}
# 渲染正文时跳过，但取标题等信息时仍然可见：文章顶部的作者栏、面包屑。
HEADER_TAGS = {"header"}
# 行内元素：一个元素只有行内子元素时，它自己就算一段文字。自定义元素（<turbo-frame> 这类）不在其中，
# 按块级容器处理，所以含自定义元素的页面不会把整页当成一段。
INLINE_TAGS = {
    "a", "abbr", "acronym", "b", "bdi", "bdo", "big", "button", "cite", "code", "data", "del", "dfn", "em", "font",
    "i", "img", "input", "ins", "kbd", "label", "mark", "nobr", "output", "picture", "q", "rp", "rt", "ruby", "s",
    "samp", "select", "small", "span", "strike", "strong", "sub", "sup", "time", "tt", "u", "var", "wbr",
}
BLOCK_TAGS = {
    "address", "article", "blockquote", "caption", "center", "dd", "details", "div", "dl", "dt", "fieldset",
    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
    "main", "ol", "p", "pre", "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}
# 自身不带文字、靠子文本块得分参与竞争的容器。
CONTAINER_TAGS = {"article", "main", "section", "div", "blockquote", "figure", "body", "details", "td", "th"}
# 下面没有块级子元素、直接带文字的元素，算一个文本块。
TEXT_BLOCK_TAGS = {
    "p", "pre", "blockquote", "li", "dd", "dt", "figcaption", "h2", "h3", "h4", "h5", "h6", "td", "th",
    "div", "section", "article", "main", "body",
}
# class / id 的某个词命中这些规则的元素是页面框架（评论、导航、分享栏、隐藏块等），不算正文。
# 规则故意收窄：把正文误判成噪声会直接丢正文，漏判只是多几行杂项。
NOISE_TOKENS = frozenset(
    {
        "ad", "ads", "copyright", "disqus", "hidden", "like", "login", "modal", "nav", "popup", "qrcode",
        "share", "sharebar", "sharebox", "shares", "sharing", "sidebar", "signin", "toc", "toolbar",
    }
)
NOISE_TOKEN_PREFIXES = ("authorbox", "breadcrumb", "comment", "cookie", "menu", "navbar", "newsletter", "promo")
# class / id 里带这些词的小块是标题栏、作者栏、标签栏这类页内框架：只保留其中像导语的长段落。
BOILERPLATE_TOKENS = frozenset(
    {
        "action", "actions", "author", "authors", "banner", "byline", "credit", "credits", "date", "footer", "foot",
        "header", "head", "hero", "info", "meta", "reaction", "reactions", "tag", "tags", "time", "title", "toolbar",
    }
)
BOILERPLATE_MAX_CHARS = 400  # 超过这个字数的块更可能是真正的正文容器，不按头部小块处理。
LEAD_TEXT_CHARS = 80  # 头部小块里，达到这个长度的段落当作导语保留。
ARTICLE_OG_TYPES = ("article", "blog")
# 正文开头常见的署名、日期行，和结尾常见的“点赞在看”召唤：短、没有句末标点且带这些词。
LEAD_NOISE_RE = re.compile(
    r"^\W*\d{4}\s*[-/.年]\s*\d{1,2}|作者|撰文|编辑|发布于|发表于|来源[：:]|审校|译者|分钟阅读|阅读时长|阅读需要|全文约|本文约|字数"
)
TAIL_NOISE_RE = re.compile(
    r"点赞|在看|分享|收藏|关注|扫码|扫一扫|长按识别|二维码|推荐阅读|往期|延伸阅读|相关阅读|点击下方|阅读原文"
    r"|下载客户端|打开\s*APP|APP\s*内|举报|转发|加群|加微信|星标|置顶|三连|责编"
)
SENTENCE_END = "。！？.!?"


class Node:
    __slots__ = ("tag", "attrs", "pieces", "parent", "noise", "boilerplate", "dead")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None, parent: Node | None = None) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.pieces: list[Any] = []  # 子元素和文本片段按文档顺序混放
        self.parent = parent
        self.noise: bool | None = None
        self.boilerplate: bool | None = None
        self.dead: bool | None = None


def implicitly_closed(open_tag: str, new_tag: str) -> bool:
    """新标签开始时，里层没写闭标签的块级元素按浏览器规则自动结束（<p>一段<p>下一段 这类省略闭标签的写法）。"""
    if open_tag == "p":
        return new_tag in BLOCK_TAGS
    if open_tag == "li":
        return new_tag == "li"
    if open_tag in {"dt", "dd"}:
        return new_tag in {"dt", "dd"}
    if open_tag == "tr":
        return new_tag in {"tr", "thead", "tbody", "tfoot"}
    if open_tag in {"td", "th"}:
        return new_tag in {"td", "th", "tr", "thead", "tbody", "tfoot"}
    return open_tag == "option" and new_tag in {"option", "optgroup"}


class TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("[root]")
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        while len(self.stack) > 1 and implicitly_closed(self.stack[-1].tag, tag):
            self.stack.pop()
        node = Node(tag, {name: value or "" for name, value in attrs}, self.stack[-1])
        self.stack[-1].pieces.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:  # 自闭合的普通元素（<path/> 等）按叶子处理，不占栈位。
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_TAGS:
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data and self.stack[-1] is not self.root:
            self.stack[-1].pieces.append(data)


def parse_html(html: str) -> Node:
    builder = TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


def descendants(node: Node) -> Any:
    """先序遍历子元素。"""
    stack = list(reversed(node.pieces))
    while stack:
        piece = stack.pop()
        if isinstance(piece, Node):
            yield piece
            if piece.pieces:
                stack.extend(reversed(piece.pieces))


def live_elements(node: Node) -> Any:
    """先序遍历子元素，跳过脚本样式、模板这类结构性废弃的子树。"""
    stack = list(reversed(node.pieces))
    while stack:
        piece = stack.pop()
        if isinstance(piece, Node) and not is_dead(piece):
            yield piece
            if piece.pieces:
                stack.extend(reversed(piece.pieces))


def content_elements(node: Node) -> Any:
    """先序遍历子元素，连页面框架（导航、评论、隐藏块等）的子树也一起跳过。"""
    stack = list(reversed(node.pieces))
    while stack:
        piece = stack.pop()
        if isinstance(piece, Node) and not is_dead(piece) and not is_noise(piece):
            yield piece
            if piece.pieces:
                stack.extend(reversed(piece.pieces))


def is_dead(node: Node) -> bool:
    """自身或祖先是不是脚本、样式、模板这类根本不会显示的元素。"""
    if node.dead is None:
        node.dead = node.tag in IGNORED_TAGS or (node.parent is not None and is_dead(node.parent))
    return node.dead


def inside_noise(node: Node) -> bool:
    current = node.parent
    while current is not None:
        if is_noise(current):
            return True
        current = current.parent
    return False


def class_tokens(value: str) -> list[str]:
    return [token for token in re.split(r"[^a-z0-9]+", value.lower()) if token]


def is_noise(node: Node) -> bool:
    if node.noise is None:
        attrs = node.attrs
        role = attrs.get("role", "").lower()
        tokens = [token for key in ("class", "id") for token in class_tokens(attrs.get(key, ""))]
        node.noise = (
            node.tag in IGNORED_TAGS
            or "hidden" in attrs
            or attrs.get("aria-hidden", "").lower() == "true"
            or role in {"navigation", "complementary", "banner", "contentinfo"}
            or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", attrs.get("style") or "", re.I))
            or any(token in NOISE_TOKENS or token.startswith(NOISE_TOKEN_PREFIXES) for token in tokens)
        )
    return node.noise


def is_boilerplate(node: Node) -> bool:
    if node.boilerplate is None:
        tokens = [token for key in ("class", "id") for token in class_tokens(node.attrs.get(key, ""))]
        node.boilerplate = any(token in BOILERPLATE_TOKENS for token in tokens) and block_length(node) <= BOILERPLATE_MAX_CHARS
    return node.boilerplate


def image_url(node: Node, base_url: str) -> str:
    for key in ("data-src", "data-original", "data-lazy-src", "data-echo", "data-url", "data-backsrc", "src"):
        value = (node.attrs.get(key) or "").strip()
        if not value or value.startswith(("data:", "javascript:")):
            continue
        url = urllib.parse.urljoin(base_url, value)
        name = urllib.parse.urlparse(url).path.rsplit("/", 1)[-1].lower()
        if re.search(r"(?:^|[-_])(?:logo|icon|avatar|emoji|loading|blank|spacer|placeholder|qrcode)(?:$|[-_.])", name):
            return ""
        return url if url.startswith(("http://", "https://")) else ""
    return ""


def raw_text(node: Node, *, images: list[str] | None = None, base_url: str = "") -> str:
    """子树里的文字（<br> 记为 BR），顺手收集图片地址；被忽略的子树不取文字。"""
    parts: list[str] = []
    stack = list(reversed(node.pieces))
    while stack:
        piece = stack.pop()
        if isinstance(piece, str):
            parts.append(piece)
        elif piece.tag == "br":
            parts.append(BR)
        elif piece.tag == "img":
            url = image_url(piece, base_url)
            if images is not None and url and url not in images:
                images.append(url)
        elif not is_noise(piece):
            stack.extend(reversed(piece.pieces))
    return "".join(parts)


CJK_WRAP_RE = re.compile(rf"(?<=[{CJK}])\s+(?=[{CJK}])")


def tidy(text: str) -> str:
    """压掉源码里的换行和缩进：中日韩文字之间的空白直接删掉，其余空白压成一个空格，<br> 还原成换行。"""
    text = text.replace("\r", "").replace("\u00a0", " ")
    text = CJK_WRAP_RE.sub("", text)
    text = re.sub(r"\s+", " ", text)
    return "\n".join(line.strip() for line in text.split(BR)).strip()


def block_length(node: Node) -> int:
    return len(re.sub(r"\s|\x00", "", raw_text(node)))


def link_length(node: Node) -> int:
    return sum(block_length(piece) for piece in descendants(node) if piece.tag == "a")


def has_block_children(node: Node) -> bool:
    return any(isinstance(piece, Node) and piece.tag not in INLINE_TAGS and piece.tag != "br" for piece in node.pieces)


def is_container(node: Node) -> bool:
    return node.tag in CONTAINER_TAGS or "-" in node.tag


def is_text_block(node: Node) -> bool:
    return node.tag in TEXT_BLOCK_TAGS and not has_block_children(node)


def score_text_blocks(root: Node) -> tuple[dict[int, float], dict[int, float]]:
    """给文本块打分并累加到父级、祖父级容器。链接占比高的文本块（导航、相关推荐）得分很低。

    打分不看页面框架标记：被标记的子树里万一藏着正文，选容器时还有机会被认出来。
    返回 (容器得分, 文本块得分)，都以 id(节点) 为键。
    """
    container_scores: dict[int, float] = {}
    block_scores: dict[int, float] = {}
    for node in live_elements(root):
        if not is_text_block(node):
            continue
        length = block_length(node)
        if length < MIN_BLOCK_CHARS:
            continue
        density = link_length(node) / length
        score = length * (1.0 if density <= 0.25 else 0.3 if density <= 0.5 else 0.05)
        block_scores[id(node)] = score
        parent = node.parent
        if parent is not None:
            container_scores[id(parent)] = container_scores.get(id(parent), 0.0) + score
            if parent.parent is not None:
                container_scores[id(parent.parent)] = container_scores.get(id(parent.parent), 0.0) + score / 2
    return container_scores, block_scores


def depth_of(node: Node) -> int:
    depth = 0
    current = node.parent
    while current is not None:
        depth += 1
        current = current.parent
    return depth


def outside_text(parent: Node, current: Node, block_scores: dict[int, float]) -> tuple[int, int]:
    """容器里 current 之外的文字量：(像正文的兄弟文本块, 其余杂项文字)。

    标题栏、作者栏、标签栏这类小块既不算正文也不算杂项：它们不是向外收敛的理由。
    """
    content = noise = 0
    stack: list[Any] = [(piece, False) for piece in reversed(parent.pieces)]
    while stack:
        piece, inside = stack.pop()
        if inside:
            continue
        if isinstance(piece, str):
            noise += len(re.sub(r"\s|\x00", "", piece))
        elif piece is not current and not is_noise(piece) and not is_boilerplate(piece):
            if is_text_block(piece):
                if block_scores.get(id(piece), 0) > 0:
                    content += block_length(piece)
                else:
                    noise += block_length(piece)
            else:
                stack.extend((child, False) for child in reversed(piece.pieces))
    return content, noise


def choose_container(root: Node, container_scores: dict[int, float], block_scores: dict[int, float]) -> tuple[Node, bool]:
    """选正文容器。返回 (容器, 是否可靠识别出了正文)；不可靠时文字只是页面框架，调用方不该当正文用。"""

    def rank(node: Node) -> tuple[float, int]:
        # 得分相同时取更外层的：同级的段落各自成节时（公众号文章的常见结构），外层才是整篇。
        return container_scores[id(node)], -depth_of(node)

    candidates = [node for node in live_elements(root) if is_container(node) and container_scores.get(id(node), 0) > 0]
    if not candidates:
        body = next((node for node in descendants(root) if node.tag == "body"), None)
        return body or root, False
    top = max(candidates, key=rank)
    # 正文最集中的容器被页面框架规则标记时：别处有相差不多的干净内容就取干净的（隐藏的重复副本），
    # 否则说明是标记误伤，仍以正文最集中的容器为准。
    clean = [node for node in candidates if not inside_noise(node)]
    if inside_noise(top) and clean and container_scores[id(max(clean, key=rank))] >= container_scores[id(top)] * 0.5:
        best = max(clean, key=rank)
    else:
        best = top
    # 向外收一层的前提：父级里还有像正文的兄弟段落（正文被切成多节时才收），且杂项文字很少。
    # 只有署名、日期、标签的父级不收，正文容器越紧越好。
    while best.parent is not None and best.parent.tag not in {"body", "html", "[root]", "td", "th", "li", "figure"}:
        parent = best.parent
        content, noise = outside_text(parent, best, block_scores)
        if content <= 0 or noise > max(150, (block_length(best) + content) * 0.1):
            break
        best = parent
    return best, True


def page_metadata(root: Node) -> dict[str, Any]:
    meta: dict[str, str] = {}
    result: dict[str, Any] = {"meta": meta, "canonical": "", "page_title": "", "ld_json": [], "lang": ""}
    for node in descendants(root):
        tag = node.tag
        attrs = node.attrs
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").strip().lower()
            if key and key not in meta:
                meta[key] = attrs.get("content", "").strip()
        elif tag == "link" and "canonical" in (attrs.get("rel") or "").lower().split():
            result["canonical"] = (attrs.get("href") or "").strip()
        elif tag == "title" and not result["page_title"]:
            result["page_title"] = tidy(raw_text(node))
        elif tag == "script" and "ld+json" in (attrs.get("type") or "").lower():
            result["ld_json"].append(raw_text(node).replace(BR, ""))
        elif tag == "html":
            result["lang"] = (attrs.get("lang") or "").strip()
    return result


def jsonld_objects(texts: list[str]) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    for text in texts:
        text = re.sub(r"^\s*<!\[CDATA\[(.*?)\]\]>\s*$", r"\1", text.strip(), flags=re.S)
        try:
            data = json.loads(text)
        except ValueError:
            try:  # 去掉行注释和尾逗号再试一次
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", re.sub(r"^\s*//.*$", "", text, flags=re.M)))
            except ValueError:
                continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                objects.append(item)
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return objects


def primary_jsonld(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [obj for obj in objects if "headline" in obj or "datePublished" in obj or "author" in obj]


def jsonld_value(objects: list[dict[str, Any]], key: str) -> str:
    for obj in primary_jsonld(objects):
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            name = value.get("name") or value.get("url")
            if isinstance(name, str) and name.strip():
                return name.strip()
        if isinstance(value, list):
            names = [item.strip() for item in value if isinstance(item, str) and item.strip()]
            if names:
                return "、".join(names)
    return ""


def normalize_date(value: str) -> str:
    """各种发布时间写法统一成 YYYY-MM-DD；带时区的时间换成北京时间。"""
    text = value.strip()
    match = re.search(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})", text)
    if not match:
        return ""
    try:
        stamp = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        stamp = None
    if isinstance(stamp, dt.datetime) and stamp.tzinfo is not None:
        return stamp.astimezone(TIMEZONE).date().isoformat()
    year, month, day = (int(part) for part in match.groups())
    try:
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return ""


# 标题里拼接站点名用的分隔符。破折号两侧必须有空白才算：中文标题常用不空格的“——”接副标题，不能拆开。
TITLE_SPLIT_RE = re.compile(r"\s*\|\s*|\s+[–—]\s+|\s+-\s+|\s*::\s*")


def clean_title(value: str) -> str:
    """去掉网页标题里拼接的站点名（“文章标题 - 知乎”“Title | Blog”）。"""
    title = tidy(value)
    parts = [part.strip(" -–—|") for part in TITLE_SPLIT_RE.split(title)]
    if len(parts) < 2:
        return title
    longest = max(parts, key=len)
    return longest if len(longest) >= len("".join(parts)) * 0.5 else title


def squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


def same_title(first: str, second: str) -> bool:
    """两个标题一致，或一个是另一个去掉前后缀后的主体。"""
    first, second = squeeze(first), squeeze(second)
    if not first or not second:
        return False
    shorter, longer = sorted((first, second), key=len)
    return shorter == longer or (shorter in longer and len(shorter) >= len(longer) * 0.6)


def resolve_title(meta: dict[str, str], objects: list[dict[str, Any]], container: Node, page_title: str) -> str:
    """取文章标题。

    <title> 去掉站点名后与正文里的 h1 对得上，就以它为准（有的站点把 og:title 写死成整站同一个）；
    对不上时依次信结构化数据、og:title、<title>、正文 h1。
    """
    page = clean_title(page_title)
    site_name = tidy(meta.get("og:site_name", ""))
    heading = ""
    for node in content_elements(container):
        if node.tag == "h1":
            text = tidy(raw_text(node))
            if len(text) >= 4 and text != site_name:
                heading = text
                break
    if page and heading and same_title(page, heading):
        return page
    for value in (jsonld_value(objects, "headline"), meta.get("og:title"), meta.get("twitter:title")):
        if value and clean_title(value):
            return clean_title(value)
    return page or heading


def resolve_published(meta: dict[str, str], objects: list[dict[str, Any]], container: Node) -> str:
    keys = (
        "article:published_time", "og:article:published_time", "datepublished", "pubdate", "publishdate",
        "publish_date", "date", "release_date", "article:published",
    )
    for key in keys:
        normalized = normalize_date(meta.get(key, ""))
        if normalized:
            return normalized
    normalized = normalize_date(jsonld_value(objects, "datePublished"))
    if normalized:
        return normalized
    if container is not None:
        for node in content_elements(container):
            if node.tag == "time":
                normalized = normalize_date(node.attrs.get("datetime", "") or raw_text(node))
                if normalized:
                    return normalized
    return ""


def is_video_page(meta: dict[str, str]) -> bool:
    """页面自己声明是视频页（og:type=video 或带 og:video）；声明是文章的不算，哪怕文章里嵌了视频。"""
    og_type = (meta.get("og:type") or "").lower()
    if og_type.startswith(ARTICLE_OG_TYPES):
        return False
    return og_type.startswith("video") or bool(meta.get("og:video") or meta.get("og:video:url"))


def looks_like_list_item(node: Node) -> bool:
    """短容器却像首页或列表页里的一条：整块包在链接里（整卡可点的卡片），或有一排同款的兄弟块。"""
    parent = node.parent
    if parent is None or block_length(node) >= SHORT_TEXT_CHARS:
        return False
    current = parent
    while current is not None:
        if current.tag == "a":
            return True
        current = current.parent
    signature = (node.tag, node.attrs.get("class", ""))
    siblings = [
        piece
        for piece in parent.pieces
        if isinstance(piece, Node) and piece is not node and (piece.tag, piece.attrs.get("class", "")) == signature
    ]
    return len(siblings) >= 3 and sum(block_length(piece) >= 40 for piece in siblings) >= 3


def trim_boilerplate(blocks: list[str], title: str, author: str) -> list[str]:
    """去掉正文开头的标题、署名、日期行和结尾的“点赞在看”召唤；只动很短、没有句末标点且带固定字样的行。"""

    def is_boilerplate_line(text: str, pattern: re.Pattern[str]) -> bool:
        plain = squeeze(text)
        return len(plain) <= 60 and not plain.endswith(SENTENCE_END) and bool(pattern.search(plain))

    lead = {squeeze(value) for value in (title, author) if value}
    start = 0
    while start < len(blocks) and start < 3 and (
        squeeze(blocks[start]) in lead or is_boilerplate_line(blocks[start], LEAD_NOISE_RE)
    ):
        start += 1
    end = len(blocks)
    while end > start and end > len(blocks) - 3 and is_boilerplate_line(blocks[end - 1], TAIL_NOISE_RE):
        end -= 1
    return blocks[start:end]


def clip_text(text: str) -> tuple[str, bool]:
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= MAX_TEXT_CHARS:
        return text, False
    cut = text.rfind("\n\n", MAX_TEXT_CHARS // 2, MAX_TEXT_CHARS)
    return text[: cut if cut > 0 else MAX_TEXT_CHARS].rstrip(), True


LIST_LINE_RE = re.compile(r"^(?:- |\d+\. )")


def escape_hash(text: str) -> str:
    """正文里以 # 开头的普通行加上转义，免得被当成章节标题、截断笔记的「文章正文」小节。"""
    return re.sub(r"^(#{1,6})(?=\s)", r"\\\1", text)


class Renderer:
    """把正文容器按顺序转成 Markdown 块：段落、标题、列表、引用、代码块和表格各占一块。"""

    def __init__(self, base_url: str, title: str) -> None:
        self.base_url = base_url
        self.title = title
        self.images: list[str] = []
        self.blocks: list[str] = []

    def text(self, node: Node) -> str:
        return tidy(raw_text(node, images=self.images, base_url=self.base_url))

    def paragraph(self, node: Node) -> None:
        text = self.text(node)  # 先取文字，图片也在这时收进来。
        if not text:
            return
        if block_length(node) < 15 and block_length(node) == link_length(node):
            return  # 只剩一个短链接（“阅读原文”“查看详情”），不算正文。
        self.blocks.append(escape_hash(text))

    def container(self, node: Node) -> None:
        buffer: list[str] = []
        plain = 0  # 不是链接文字的字符数，用来识别只剩一个短链接的行。
        for piece in node.pieces:
            if isinstance(piece, str):
                buffer.append(piece)
                plain += len(piece.strip())
            elif piece.tag == "br":
                buffer.append(BR)
            elif piece.tag == "img":
                self.collect_image(piece)
            elif piece.tag in INLINE_TAGS and not has_block_children(piece):  # 行内元素
                if is_noise(piece):
                    continue
                text = raw_text(piece, images=self.images, base_url=self.base_url)
                if text:
                    buffer.append(text)
                    if piece.tag != "a":
                        plain += len(text.strip())
            else:
                self.loose(buffer, plain)
                buffer, plain = [], 0
                self.block(piece)
        self.loose(buffer, plain)

    def collect_image(self, node: Node) -> None:
        url = image_url(node, self.base_url)
        if url and url not in self.images:
            self.images.append(url)

    def loose(self, buffer: list[str], plain: int) -> None:
        """容器里夹在块级元素之间的散落文字；只剩一个短链接的行（“阅读原文”）丢掉。"""
        text = tidy("".join(buffer))
        if text and not (plain == 0 and len(re.sub(r"\s", "", text)) < 15):
            self.blocks.append(escape_hash(text))

    def block(self, node: Node) -> None:
        tag = node.tag
        if is_noise(node) or tag == "hr":
            return
        if tag in HEADER_TAGS or is_boilerplate(node):
            self.lead_text(node)
            return
        if tag == "pre":
            code = raw_text(node).replace(BR, "\n").strip("\n")
            if code.strip():
                classes = " ".join(
                    [node.attrs.get("class", ""), *[piece.attrs.get("class", "") for piece in node.pieces if isinstance(piece, Node)]]
                )
                language = re.search(r"(?:language|lang)-([\w+#.-]+)", classes)
                fence = "````" if "```" in code else "```"
                self.blocks.append(f"{fence}{language.group(1) if language else ''}\n{code}\n{fence}")
        elif tag in {"ul", "ol"}:
            self.list(node, ordered=tag == "ol")
        elif tag == "table":
            table = self.table(node)
            if table:
                self.blocks.append(table)
        elif tag == "blockquote":
            nested = Renderer(self.base_url, self.title)
            nested.container(node)
            if nested.blocks:
                self.blocks.append(
                    "\n".join(f"> {line}" if line else ">" for line in "\n\n".join(nested.blocks).splitlines())
                )
            self.adopt_images(nested)
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            text = self.text(node)
            if text and not (tag == "h1" and text == self.title):
                # 文章里的小标题统一落在笔记「文章正文」之下：h1/h2 → ###，h3 → ####，依次加深。
                self.blocks.append("#" * min(6, max(3, int(tag[1]) + 1)) + " " + text)
        elif has_block_children(node):
            self.container(node)
        else:
            self.paragraph(node)

    def lead_text(self, node: Node) -> None:
        """标题栏、作者栏这类小块：只留达到导语长度的段落（有些站点把导语放在标题栏里）。"""
        for piece in content_elements(node):
            if not is_text_block(piece) or block_length(piece) < LEAD_TEXT_CHARS:
                continue
            if link_length(piece) > block_length(piece) / 2:
                continue
            text = self.text(piece)
            if text and text != self.title:
                self.blocks.append(escape_hash(text))

    def list(self, node: Node, *, ordered: bool) -> None:
        lines: list[str] = []
        index = 0
        for piece in node.pieces:
            if not isinstance(piece, Node) or is_noise(piece):
                continue
            if piece.tag in {"ul", "ol"}:  # 没有包在 li 里的嵌套列表
                nested_list = Renderer(self.base_url, self.title)
                nested_list.list(piece, ordered=piece.tag == "ol")
                self.adopt_images(nested_list)
                if nested_list.blocks:
                    lines.extend(nested_list.blocks[0].splitlines())
                continue
            if piece.tag != "li":
                continue
            index += 1
            marker = f"{index}. " if ordered else "- "
            nested = Renderer(self.base_url, self.title)
            nested.container(piece)
            self.adopt_images(nested)
            if not nested.blocks:
                continue
            item_lines: list[str] = []
            for position, block in enumerate(nested.blocks):
                if position and not LIST_LINE_RE.match(block):
                    item_lines.append("")  # 同一项里的多个段落之间空一行；嵌套列表紧跟上一段。
                item_lines.extend(block.splitlines())
            lines.append(marker + item_lines[0])
            lines.extend((" " * len(marker) + line).rstrip() for line in item_lines[1:])
        if lines:
            self.blocks.append("\n".join(lines))

    def table(self, node: Node) -> str:
        rows: list[Node] = []

        def collect(parent: Node) -> None:
            for piece in parent.pieces:
                if isinstance(piece, Node) and not is_noise(piece):
                    if piece.tag == "tr":
                        rows.append(piece)
                    elif piece.tag in {"thead", "tbody", "tfoot"}:
                        collect(piece)

        collect(node)
        table_rows = [
            [self.text(cell).replace("\n", " ").replace("|", "\\|") for cell in row.pieces
             if isinstance(cell, Node) and cell.tag in {"td", "th"}]
            for row in rows
        ]
        table_rows = [row for row in table_rows if row]
        if not table_rows:
            return ""
        width = max(len(row) for row in table_rows)

        def line(row: list[str]) -> str:
            return "| " + " | ".join([*row, *[""] * (width - len(row))]) + " |"

        return "\n".join([line(table_rows[0]), "| " + " | ".join(["---"] * width) + " |", *[line(r) for r in table_rows[1:]]])

    def adopt_images(self, nested: Renderer) -> None:
        self.images.extend(url for url in nested.images if url not in self.images)


def cover_image(url: str, meta: dict[str, str], images: list[str]) -> str:
    for value in (meta.get("og:image"), meta.get("twitter:image")):
        if value and not value.startswith("data:"):
            return urllib.parse.urljoin(url, value)
    return images[0] if images else ""


def extract_article(html: str, url: str) -> dict[str, Any]:
    """从网页源码里提取正文和元信息。"""
    root = parse_html(html)
    page = page_metadata(root)
    meta = page["meta"]
    objects = jsonld_objects(page["ld_json"])
    container_scores, block_scores = score_text_blocks(root)
    container, structured = choose_container(root, container_scores, block_scores)
    title = resolve_title(meta, objects, container, page["page_title"])
    renderer = Renderer(url, title)
    renderer.container(container)
    resolved_author = (
        meta.get("article:author")
        or meta.get("author")
        or meta.get("og:article:author")
        or jsonld_value(objects, "author")
        or meta.get("twitter:creator", "").strip()
    )
    text, truncated = clip_text("\n\n".join(trim_boilerplate(renderer.blocks, title, resolved_author)))
    if not structured or looks_like_list_item(container):
        text, truncated = "", False  # 没识别出正文容器，或只是列表页里的一条：拿到的不是文章正文，不当正文用。
    description = (
        meta.get("og:description")
        or meta.get("description")
        or meta.get("twitter:description")
        or jsonld_value(objects, "description")
    )
    if not description and text:
        description = re.sub(r"\s+", " ", text[:160]).strip() + ("…" if len(text) > 160 else "")
    published = resolve_published(meta, objects, container)
    return {
        "title": title,
        "description": tidy(description or ""),
        "author": tidy(resolved_author or ""),
        "published": published,
        "thumbnail": cover_image(url, meta, renderer.images),
        "canonical": page["canonical"],
        "lang": page["lang"] or (meta.get("og:locale", "").split("_") or [""])[0],
        "text": text,
        "chars": len(re.sub(r"\s+", "", text)),
        "truncated": truncated,
        "images": renderer.images[:MAX_IMAGE_COUNT],
        "is_video_page": is_video_page(meta),
        "structured": structured,
    }


def decode_html(payload: bytes, content_type: str) -> str:
    declared = re.search(r"charset=([\w-]+)", content_type, re.I)
    sniffed = None if declared else re.search(rb"""charset=["']?([\w-]+)""", payload[:4096], re.I)
    match = declared or sniffed
    encoding = match.group(1) if match else "utf-8"
    if isinstance(encoding, bytes):
        encoding = encoding.decode("ascii", "ignore")
    try:
        encoding = codecs.lookup(encoding).name
    except LookupError:
        encoding = "utf-8"
    if encoding in {"gb2312", "gbk"}:  # 这两种编码的页面常混入只有 GB18030 才有的字符
        encoding = "gb18030"
    return payload.decode(encoding, "ignore")


def read_page(url: str, timeout: int) -> tuple[str, str, bytes]:
    """抓网页源码。返回 (最终地址, Content-Type, 内容)；失败时抛异常。"""
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.geturl() or url, (response.headers.get("Content-Type") or "").lower(), response.read(MAX_HTML_BYTES + 1)


def fetch_article(url: str, timeout: int = FETCH_TIMEOUT_SECONDS) -> tuple[dict[str, Any] | None, str | None]:
    """抓取网页并提取正文。返回 (提取结果, 错误)；链接不是网页或读不到标题和正文时结果为空。"""
    if not re.match(r"https?://", url.strip(), re.I):
        return None, "不是 http(s) 链接，无法按网页抓取。"
    try:
        # 网络抖动和对方的 5xx 多是一时的，隔一秒再试一次；4xx 是明确拒绝，不重试。
        for attempt in range(2):
            try:
                final_url, content_type, payload = read_page(url, timeout)
                break
            except urllib.error.HTTPError as exc:
                if exc.code < 500 or attempt:
                    raise
                time.sleep(1)
            except OSError:
                if attempt:
                    raise
                time.sleep(1)
    except urllib.error.HTTPError as exc:
        return None, f"网页返回 HTTP {exc.code}。"
    except Exception as exc:  # noqa: BLE001 - 网络层任何失败都只在笔记里留一句原因。
        return None, f"网页抓取失败：{type(exc).__name__}: {exc}".rstrip("。")[:200]
    if len(payload) > MAX_HTML_BYTES:
        payload = payload[:MAX_HTML_BYTES]
    if payload[:2] == b"\x1f\x8b":
        try:
            payload = gzip.decompress(payload)
        except OSError:
            pass
    if "html" not in content_type and not re.search(rb"<html[\s>]|<body[\s>]|<!doctype html", payload[:4096], re.I):
        return None, f"链接不是网页（Content-Type：{content_type or '未知'}）。"
    try:
        article = extract_article(decode_html(payload, content_type), final_url)
    except Exception as exc:  # noqa: BLE001 - 单个页面解析不了不该中断整批入箱。
        return None, f"网页正文解析失败：{type(exc).__name__}: {exc}".rstrip("。")[:200]
    if not article["title"] and not article["chars"]:
        return None, "网页里没有读到标题和正文。"
    article["final_url"] = final_url
    return article, None
