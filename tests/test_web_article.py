from __future__ import annotations

import gzip
import importlib.util
import io
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".codex/skills/inbox-capture/scripts"
ARTICLE_URL = "https://blog.example.com/posts/flow"


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def filler(label: str, size: int = 2) -> str:
    """造一段足够长、带固定开头的正文，内容本身不重要。"""
    unit = "这是一段用来凑够长度的说明文字，内容本身不重要，重要的是它足够长，能被当成正文参与打分。"
    return label + unit * size


ARTICLE_HTML = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>把流程沉淀成资产 - 我的博客</title>
<meta property="og:title" content="把流程沉淀成资产 - 我的博客">
<meta property="og:description" content="一篇讲流程沉淀的示例文章。">
<meta property="og:image" content="https://cdn.example.com/cover.jpg">
<meta property="og:type" content="article">
<meta property="article:author" content="林某">
<meta property="article:published_time" content="2026-06-01T23:30:00Z">
<link rel="canonical" href="https://blog.example.com/posts/flow">
</head>
<body>
<nav class="menu"><a href="/">首页</a><a href="/about">关于</a></nav>
<div class="layout">
  <aside class="sidebar"><p>侧栏里的一段比较长的推荐语，用来测试它不应该出现在正文里面，谢谢配合。</p></aside>
  <article class="post">
    <div class="post-header">
      <h1>把流程沉淀成资产</h1>
      <div class="meta">2026年06月01日 · 林某 · 阅读 320</div>
    </div>
    <div class="post-content">
      <p>第一段讲的是为什么重复劳动值得被记录下来，
         源码里换了行、还有缩进，提取后不应该出现多余的空格。</p>
      <h2>一、先列出来</h2>
      <p>第二段解释了怎样把每天做的事情列成清单，再逐项判断是否值得交给脚本。</p>
      <ul><li>第一步，记录一周内重复出现的任务。</li><li>第二步，挑出规则最清楚的那一件。<ul><li>规则清楚的优先自动化</li><li>需要判断的先放一放</li></ul></li></ul>
      <ol><li>先写最小的脚本。</li><li>跑一周再决定要不要保留。</li></ol>
      <blockquote><p>引用里的一句话：流程只有被写下来才可能被改进，否则每次都从零开始。</p></blockquote>
      <pre><code class="language-bash">python3 capture.py --inbox 00_收件箱
  --dry-run</code></pre>
      <figure><img src="/static/loading.gif" data-src="/images/chart.png" alt="图表"><figcaption>图 1：一周内重复任务的分布。</figcaption></figure>
      <table><thead><tr><th>任务</th><th>频率</th></tr></thead><tbody><tr><td>整理收件箱</td><td>每天</td></tr><tr><td>周报</td><td>每周</td></tr></tbody></table>
      <p>最后一段收尾：自动化之前先确认这件事值得做，否则只是把浪费提速了。</p>
      <div class="share-bar"><a href="#">分享到微博</a></div>
    </div>
    <div id="comments" class="comments"><p>评论区里有一条很长的留言，它不应该被当成文章正文的一部分。</p></div>
    <div hidden><p>隐藏块里也有一段足够长的文字，用来确认隐藏内容不会被提取出来。</p></div>
    <div class="post-tags"><a href="/tag/flow">流程</a><a href="/tag/automation">自动化</a></div>
  </article>
</div>
<footer class="site-footer"><p>页脚版权信息与备案号，还有一句比较长的备案说明文字。</p></footer>
</body></html>"""

SPLIT_HTML = f"""<html><body><div class="article"><div id="js_content">
<section><p>{filler("第一节：", 3)}</p></section>
<section><p>这一节只有一句话。</p></section>
<section><p>{filler("第三节：")}</p></section>
</div></div></body></html>"""

LEAD_HTML = f"""<html><head><title>带导语的文章</title></head><body><article>
<header>
  <h1>带导语的文章</h1>
  <p class="byline">作者 · 2026-01-01</p>
  <p class="lead">这是一段放在标题栏里的导语，长度足够长，用来验证头部小块里的长段落会被当作导语保留下来，而不是被当成署名信息一起丢掉；真正的站点里，新闻首页常把摘要放在这里，丢掉就少了一段正文。</p>
</header>
<div class="content"><p>{filler("正文第一段：")}</p><p>{filler("正文第二段：")}</p></div>
</article></body></html>"""


def wrapped_page(body: str, head: str = "") -> str:
    return f"<html><head>{head}</head><body>{body}</body></html>"


def http_error(code: int, reason: str = "Error"):
    return urllib.error.HTTPError(ARTICLE_URL, code, reason, None, io.BytesIO())


class FakeResponse(io.BytesIO):
    def __init__(self, payload: bytes, content_type: str = "text/html; charset=utf-8", url: str = ARTICLE_URL):
        super().__init__(payload)
        self.final_url = url
        self.headers = {"Content-Type": content_type}

    def geturl(self) -> str:
        return self.final_url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ExtractArticleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.wa = load_module(SCRIPTS / "web_article.py", "test_web_article_module")

    def extract(self, html: str, url: str = ARTICLE_URL):
        return self.wa.extract_article(html, url)

    def test_article_body_metadata_and_markdown_structure(self) -> None:
        article = self.extract(ARTICLE_HTML)
        text = article["text"]

        self.assertEqual("把流程沉淀成资产", article["title"])
        self.assertEqual("林某", article["author"])
        self.assertEqual("2026-06-02", article["published"])  # UTC 23:30 换算成北京时间已是次日。
        self.assertEqual("一篇讲流程沉淀的示例文章。", article["description"])
        self.assertEqual("https://cdn.example.com/cover.jpg", article["thumbnail"])
        self.assertEqual("https://blog.example.com/posts/flow", article["canonical"])
        self.assertTrue(article["structured"])
        self.assertFalse(article["is_video_page"])
        self.assertFalse(article["truncated"])
        # 懒加载图片取真实地址（data-src），占位图不算；绝对地址按页面地址补全。
        self.assertEqual(["https://blog.example.com/images/chart.png"], article["images"])

        expected = [
            "第一段讲的是为什么重复劳动值得被记录下来，源码里换了行、还有缩进，提取后不应该出现多余的空格。",
            "### 一、先列出来",
            "第二段解释了怎样把每天做的事情列成清单，再逐项判断是否值得交给脚本。",
            "- 第一步，记录一周内重复出现的任务。\n- 第二步，挑出规则最清楚的那一件。\n"
            "  - 规则清楚的优先自动化\n  - 需要判断的先放一放",
            "1. 先写最小的脚本。\n2. 跑一周再决定要不要保留。",
            "> 引用里的一句话：流程只有被写下来才可能被改进，否则每次都从零开始。",
            "```bash\npython3 capture.py --inbox 00_收件箱\n  --dry-run\n```",
            "图 1：一周内重复任务的分布。",
            "| 任务 | 频率 |\n| --- | --- |\n| 整理收件箱 | 每天 |\n| 周报 | 每周 |",
            "最后一段收尾：自动化之前先确认这件事值得做，否则只是把浪费提速了。",
        ]
        self.assertEqual(expected, text.split("\n\n"))
        for noise in ("侧栏", "评论区", "隐藏块", "分享到微博", "首页", "页脚", "阅读 320"):
            self.assertNotIn(noise, text, noise)

    def test_paragraphs_split_into_sibling_sections_are_merged(self) -> None:
        article = self.extract(SPLIT_HTML)

        self.assertEqual([filler("第一节：", 3), "这一节只有一句话。", filler("第三节：")], article["text"].split("\n\n"))

    def test_header_keeps_a_lede_but_drops_the_byline(self) -> None:
        article = self.extract(LEAD_HTML)

        self.assertEqual(
            [
                "这是一段放在标题栏里的导语，长度足够长，用来验证头部小块里的长段落会被当作导语保留下来，而不是被当成署名信息一起丢掉；"
                "真正的站点里，新闻首页常把摘要放在这里，丢掉就少了一段正文。",
                filler("正文第一段："),
                filler("正文第二段："),
            ],
            article["text"].split("\n\n"),
        )

    def test_short_lone_anchor_lines_are_dropped(self) -> None:
        html = wrapped_page(
            f'<article><div class="content"><p>{filler("开头：")}</p><p><a href="/more">阅读原文</a></p>'
            f'<p>详见 <a href="/doc">项目文档</a>，其余步骤保持不变。</p><p>{filler("结尾：")}</p></div></article>'
        )
        text = self.extract(html)["text"]

        self.assertNotIn("阅读原文", text)
        self.assertIn("详见项目文档，其余步骤保持不变。", text)

    def test_a_card_in_a_list_page_is_not_an_article(self) -> None:
        html = wrapped_page(f'<div class="feed"><a href="/p/1"><div class="card"><div class="text">{filler("", 3)}</div></div></a></div>')
        article = self.extract(html)

        self.assertEqual("", article["text"])
        self.assertEqual(0, article["chars"])

    def test_video_pages_are_reported_as_video_pages(self) -> None:
        html = wrapped_page(
            f'<div class="player"><p>{filler("视频简介：", 3)}</p></div>',
            '<meta property="og:type" content="video">',
        )

        self.assertTrue(self.extract(html)["is_video_page"])

    def test_page_without_real_text_is_not_structured(self) -> None:
        article = self.extract(wrapped_page('<nav><a href="/">登录</a><a href="/">注册</a></nav><p>请先登录。</p>'))

        self.assertFalse(article["structured"])
        self.assertEqual("", article["text"])

    def test_long_article_is_clipped_and_flagged(self) -> None:
        html = wrapped_page("<article><div>" + "".join(f"<p>{filler(f'第{index}段：')}</p>" for index in range(20)) + "</div></article>")
        with mock.patch.object(self.wa, "MAX_TEXT_CHARS", 300):
            article = self.extract(html)

        self.assertTrue(article["truncated"])
        self.assertLessEqual(len(article["text"]), 300)
        self.assertNotIn("原文超过", article["text"])  # 截断说明写在笔记的元信息里，不混进正文。

    def test_title_follows_the_page_heading_when_og_title_is_wrong(self) -> None:
        html = wrapped_page(
            f'<article><div class="content"><h1>A Recipe for Training Neural Networks</h1><p>{filler("Body: ", 3)}</p></div></article>',
            "<title>A Recipe for Training Neural Networks — Andrej Karpathy</title>"
            '<meta property="og:title" content="The recipe">',
        )

        self.assertEqual("A Recipe for Training Neural Networks", self.extract(html)["title"])

    def test_title_falls_back_to_og_title_when_the_body_heading_is_a_section(self) -> None:
        html = wrapped_page(
            f'<article><div class="content"><h1>YouTube</h1><p>{filler("Body: ", 3)}</p></div></article>',
            "<title>Extractors · yt-dlp/yt-dlp Wiki</title>" '<meta property="og:title" content="Extractors">',
        )

        self.assertEqual("Extractors", self.extract(html)["title"])

    def test_page_title_loses_the_site_suffix(self) -> None:
        html = wrapped_page(f'<div><h1>文章标题</h1><p>{filler("正文：", 3)}</p></div>', "<title>文章标题 - 知乎</title>")

        self.assertEqual("文章标题", self.extract(html)["title"])

    def test_title_splitting_only_cuts_real_separators(self) -> None:
        # 不空格的“——”是中文标题里主副标题的连接符，不能当成站点名分隔符拆开。
        for title, expected in (
            ("ChatGPT——奥特曼访谈", "ChatGPT——奥特曼访谈"),
            ("Title | Blog", "Title"),
            ("标题 :: 站点", "标题"),
            ("build_your_own_tools", "build_your_own_tools"),
        ):
            self.assertEqual(expected, self.wa.clean_title(title), title)

    def test_a_wrong_noise_flag_does_not_lose_the_article(self) -> None:
        # class 里有个被当成页面框架的词（sidebar），但正文只在这里：仍以正文为准。
        html = wrapped_page(
            f'<main><div class="wrap sidebar"><div class="inner"><p>{filler("唯一的一段正文：", 3)}</p></div></div></main>',
            "<title>被误标的正文</title>",
        )
        article = self.extract(html)

        self.assertTrue(article["structured"])
        self.assertEqual(filler("唯一的一段正文：", 3), article["text"])

    def test_custom_elements_are_treated_as_blocks(self) -> None:
        html = wrapped_page(
            f'<main><turbo-frame><div class="markdown"><p>{filler("第一段：", 2)}</p><p>{filler("第二段：", 2)}</p></div></turbo-frame></main>',
            "<title>自定义元素页面</title>",
        )

        self.assertEqual([filler("第一段：", 2), filler("第二段：", 2)], self.extract(html)["text"].split("\n\n"))

    def test_unclosed_paragraphs_and_br_separated_lines(self) -> None:
        html = wrapped_page(f"<div>{filler('第一段：')}<p>{filler('第二段：')}</div>")
        self.assertEqual([filler("第一段："), filler("第二段：")], self.extract(html)["text"].split("\n\n"))

        lines = f"{filler('行一：')}<br>{filler('行二：')}"
        self.assertEqual(lines.replace("<br>", "\n"), self.extract(wrapped_page(f"<div>{lines}</div>"))["text"])

    def test_hash_at_line_start_is_escaped(self) -> None:
        text = self.extract(wrapped_page(f"<div><p># 这不是标题而是普通的一行文字，只是碰巧以井号加空格开头，长度也足够。</p></div>"))["text"]

        self.assertTrue(text.startswith("\\# 这不是标题"))

    def test_normalize_date(self) -> None:
        for value, expected in (
            ("2026年6月1日", "2026-06-01"),
            ("2026/06/01 12:00", "2026-06-01"),
            ("2026-06-01T23:30:00+08:00", "2026-06-01"),
            ("June 1, 2026", ""),
            ("2026-13-45", ""),
        ):
            self.assertEqual(expected, self.wa.normalize_date(value), value)

    def test_decode_follows_the_declared_charset(self) -> None:
        payload = '<html><head><meta charset="gb2312"></head><body>中文内容</body></html>'.encode("gb18030")

        self.assertIn("中文内容", self.wa.decode_html(payload, "text/html"))


class FetchArticleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.wa = load_module(SCRIPTS / "web_article.py", "test_web_article_fetch_module")

    def test_follows_redirects_and_reports_the_final_url(self) -> None:
        response = FakeResponse(ARTICLE_HTML.encode("utf-8"), url=ARTICLE_URL)
        with mock.patch("urllib.request.urlopen", return_value=response) as opener:
            article, error = self.wa.fetch_article("https://blog.example.com/share/abc")

        self.assertIsNone(error)
        self.assertEqual(ARTICLE_URL, article["final_url"])
        self.assertEqual("https://blog.example.com/share/abc", opener.call_args[0][0].full_url)

    def test_client_errors_are_not_retried(self) -> None:
        error = http_error(403, "Forbidden")
        self.addCleanup(error.close)
        with mock.patch("urllib.request.urlopen", side_effect=error) as opener, mock.patch.object(self.wa.time, "sleep") as sleep:
            article, reason = self.wa.fetch_article(ARTICLE_URL)

        self.assertIsNone(article)
        self.assertEqual("网页返回 HTTP 403。", reason)
        self.assertEqual(1, opener.call_count)
        sleep.assert_not_called()

    def test_server_errors_and_network_hiccups_get_one_retry(self) -> None:
        def page() -> FakeResponse:  # 响应流只能读一次，每次重试都要新的。
            return FakeResponse(ARTICLE_HTML.encode("utf-8"))

        bad_gateway = http_error(502, "Bad Gateway")
        self.addCleanup(bad_gateway.close)
        with mock.patch("urllib.request.urlopen", side_effect=[bad_gateway, page()]) as opener:
            article, error = self.wa.fetch_article(ARTICLE_URL)
            with mock.patch("urllib.request.urlopen", side_effect=[OSError("connection reset"), page()]) as retrying:
                recovered, second_error = self.wa.fetch_article(ARTICLE_URL)
            with mock.patch("urllib.request.urlopen", side_effect=OSError("connection reset")) as failing, mock.patch.object(self.wa.time, "sleep") as sleep:
                _, third_error = self.wa.fetch_article(ARTICLE_URL)

        self.assertIsNone(error)
        self.assertTrue(article["structured"])
        self.assertEqual(2, opener.call_count)
        self.assertIsNone(second_error)
        self.assertTrue(recovered["structured"])
        self.assertEqual(2, retrying.call_count)
        self.assertEqual(2, failing.call_count)
        self.assertEqual(1, sleep.call_count)
        self.assertIn("connection reset", third_error)

    def test_non_html_and_gzip_payloads(self) -> None:
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b"%PDF-1.4", "application/pdf")):
            article, reason = self.wa.fetch_article(ARTICLE_URL)
        gzipped = gzip.compress(ARTICLE_HTML.encode("utf-8"))
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(gzipped, "text/html")):
            unpacked, error = self.wa.fetch_article(ARTICLE_URL)

        self.assertIsNone(article)
        self.assertIn("不是网页", reason)
        self.assertIsNone(error)
        self.assertEqual("把流程沉淀成资产", unpacked["title"])

    def test_non_http_links_are_rejected_before_any_request(self) -> None:
        with mock.patch("urllib.request.urlopen") as opener:
            article, reason = self.wa.fetch_article("ftp://example.com/a.html")

        self.assertIsNone(article)
        self.assertIn("不是 http(s) 链接", reason)
        opener.assert_not_called()


class CaptureArticleNoteTest(unittest.TestCase):
    """入箱脚本这一侧：网页文章怎样落成收件箱笔记。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.wa = load_module(SCRIPTS / "web_article.py", "test_web_article_capture_helper_module")
        cls.capture = load_module(SCRIPTS / "capture_link.py", "test_capture_link_article_module")

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.inbox = Path(temp.name)

    def fetch_result(self, html: str = ARTICLE_HTML):
        return {**self.wa.extract_article(html, ARTICLE_URL), "final_url": ARTICLE_URL}

    def quality(self, chars: int) -> tuple[str, str]:
        return self.capture.assess_content_quality(
            platform="blog.example.com",
            material_type="网页文章",
            parse_status="已解析",
            description="",
            platform_meta={},
            content_extract=None,
            content_extract_error="",
            image_ocr=None,
            image_ocr_error="",
            youtube_subtitle=None,
            external_transcript=None,
            article_chars=chars,
        )

    def test_article_note_is_a_web_article_with_the_body_section(self) -> None:
        with mock.patch.object(self.capture.web_article, "fetch_article", return_value=(self.fetch_result(), None)):
            info, error = self.capture.web_article_fallback(ARTICLE_URL, "Unsupported URL: https://blog.example.com/posts/flow")
        filename, note = self.capture.build_note(ARTICLE_URL, info, error)

        self.assertIsNone(error)
        self.assertEqual("article", info["material_kind"])
        self.assertEqual(f"{self.capture.now_date()} blog.example.com - 把流程沉淀成资产.md", filename)
        head, _, body = note.partition("\n---\n")
        keys = [line.split(":", 1)[0] for line in head.strip().splitlines()[1:]]
        self.assertEqual(len(keys), len(set(keys)), "frontmatter 里出现了重复的键")
        self.assertIn("资料类型: 网页文章", head)
        self.assertIn("解析状态: 已解析", head)
        self.assertLess(info["article_chars"], self.capture.WEB_ARTICLE_SHORT_CHARS)  # 样例文章偏短。
        self.assertIn("内容质量: 需核验", head)
        self.assertIn("网页正文偏短，可能只抓到导语或片段；沉淀前需要对照原文补全。", head)
        self.assertIn("内容摘录来源: 网页正文", head)
        self.assertIn("内容摘录后端: 网页正文抓取", head)
        self.assertIn(f"内容摘录字数: {info['article_chars']}", head)
        self.assertIn("作者或频道: 林某", head)
        self.assertIn("发布时间: 2026-06-02", head)
        self.assertIn("## 文章正文\n\n- 来源：网页正文抓取\n", body)
        self.assertIn("第一段讲的是为什么重复劳动值得被记录下来，源码里换了行、还有缩进，提取后不应该出现多余的空格。", body)
        self.assertIn("已改用网页正文抓取补充正文。", body)
        self.assertIn("- 正文已抓取，直接读正文后判断是否进入资料库。", body)
        self.assertNotIn("## 字幕可用性", body)
        self.assertNotIn("视频链接", note)

    def test_truncated_articles_say_so_next_to_the_body(self) -> None:
        result = self.fetch_result()
        result["truncated"] = True
        with mock.patch.object(self.capture.web_article, "fetch_article", return_value=(result, None)):
            info, _ = self.capture.web_article_fallback(ARTICLE_URL, "Unsupported URL")
        _, note = self.capture.build_note(ARTICLE_URL, info, None)

        self.assertIn(f"- 说明：原文超过 {self.capture.WEB_ARTICLE_MAX_CHARS} 字，这里只保留前面一部分，完整内容见原文链接。", note)

    def test_quality_gate_only_looks_at_the_body_length(self) -> None:
        self.assertEqual(("需继续解析", self.quality(119)[1]), self.quality(119))
        self.assertEqual(("需核验", self.quality(499)[1]), self.quality(499))
        self.assertEqual(("可推送", self.quality(500)[1]), self.quality(500))

    def test_pages_without_a_body_stay_video_links_that_need_more_parsing(self) -> None:
        html = wrapped_page(f'<div class="player"><p>{filler("视频简介：", 3)}</p></div>', '<meta property="og:type" content="video">')
        with mock.patch.object(self.capture.web_article, "fetch_article", return_value=(self.fetch_result(html), None)):
            info, error = self.capture.web_article_fallback(ARTICLE_URL, "Unsupported URL")
        _, note = self.capture.build_note(ARTICLE_URL, info, error)

        self.assertNotIn("material_kind", info)
        self.assertEqual(f"yt-dlp 解析失败：Unsupported URL\n\n网页正文抓取：视频页面未取得视频或字幕，只保留了标题和元信息。", error)
        self.assertIn("资料类型: 视频链接", note)
        self.assertIn("解析状态: 部分解析", note)
        self.assertIn("内容质量: 需继续解析", note)
        # 质量门禁写网页的原因，不套用视频那句“尚未转写”。
        self.assertIn("质量门禁: 视频页面未取得视频或字幕，只保留了标题和元信息。不应进入前台阅读推送。", note)
        self.assertNotIn("视频内容尚未转写", note)
        self.assertNotIn("## 文章正文", note)

    def test_capture_url_writes_an_article_note_without_touching_transcription(self) -> None:
        long_article = wrapped_page(
            "<article><div class=\"content\">" + "".join(f"<p>{filler(f'第{index}段：')}</p>" for index in range(20)) + "</div></article>",
            "<title>长文章</title>",
        )

        def respond(*_args, **_kwargs) -> FakeResponse:  # 响应流只能读一次，每次入箱都要新的。
            return FakeResponse(long_article.encode("utf-8"))

        with mock.patch.object(self.capture, "run_yt_dlp", return_value=(None, "Unsupported URL: https://blog.example.com/posts/flow")), mock.patch(
            "urllib.request.urlopen", side_effect=respond
        ):
            path = self.capture.capture_url(ARTICLE_URL, self.inbox / "auto", extract_content_mode="auto", image_ocr=False)
            forced = self.capture.capture_url(ARTICLE_URL, self.inbox / "always", extract_content_mode="always", image_ocr=False)
        note = path.read_text(encoding="utf-8")

        self.assertEqual(f"{self.capture.now_date()} blog.example.com - 长文章.md", path.name)
        self.assertIn("资料类型: 网页文章", note)
        self.assertIn("解析状态: 已解析", note)
        self.assertIn("内容质量: 可推送", note)
        self.assertIn("## 文章正文", note)
        self.assertIn(filler("第19段："), note)
        self.assertNotIn("视频内容摘录失败", note)  # 显式要求提取内容时，文章也不会去走转写。
        self.assertEqual(note, forced.read_text(encoding="utf-8"))

    def test_failed_article_fetch_keeps_a_failure_note_with_both_reasons(self) -> None:
        denied = http_error(403, "Forbidden")
        self.addCleanup(denied.close)
        with mock.patch.object(self.capture, "run_yt_dlp", return_value=(None, "Unsupported URL: https://blog.example.com/posts/flow")), mock.patch(
            "urllib.request.urlopen", side_effect=denied
        ):
            path = self.capture.capture_url(ARTICLE_URL, self.inbox)
        note = path.read_text(encoding="utf-8")

        self.assertIn("资料类型: 视频链接", note)
        self.assertIn("解析状态: 解析失败", note)
        self.assertIn("## 解析失败原因", note)
        self.assertIn("Unsupported URL: https://blog.example.com/posts/flow", note)
        self.assertIn("网页正文抓取失败：网页返回 HTTP 403。", note)

    def test_platforms_with_their_own_fallback_chain_never_use_the_article_fetch(self) -> None:
        url = "https://www.youtube.com/watch?v=abc"
        fallback = mock.Mock(return_value=(None, "不应该被调用"))
        with mock.patch.object(self.capture, "run_yt_dlp", return_value=(None, "需要登录")), mock.patch.object(
            self.capture, "youtube_oembed", return_value=(None, "oEmbed 失败")
        ), mock.patch.object(self.capture, "youtube_page_info", return_value=(None, "页面解析失败")), mock.patch.object(
            self.capture, "web_article_fallback", fallback
        ):
            self.capture.capture_url(url, self.inbox, dry_run=True)

        fallback.assert_not_called()

    def test_missing_article_module_keeps_the_old_failure_behaviour(self) -> None:
        info, error = self.capture.web_article_fallback(ARTICLE_URL, "Unsupported URL")
        with mock.patch.object(self.capture, "web_article", None):
            info, error = self.capture.web_article_fallback(ARTICLE_URL, "Unsupported URL")

        self.assertIsNone(info)
        self.assertEqual("Unsupported URL\n\n网页正文抓取模块缺失，未尝试抓取正文。", error)


if __name__ == "__main__":
    unittest.main()
