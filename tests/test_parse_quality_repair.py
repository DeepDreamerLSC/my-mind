from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".codex/skills/parse-quality-repair/scripts/repair_parse_quality.py"

RSS_SOURCE = "RSS/Atom 摘要中文译写"
SUPPLEMENTED_SOURCE = "RSS/Atom 摘要中文译写 + 网页全文补全（2026-12-06）"
SHORT_EXCERPT = "Agent 和人一样离不开闭环。"
# 600+ 字的文章全文样本；故意带上「解析失败」字样，验证全文不参与占位/失败文本检测。
ARTICLE = "这次参加游戏创作马拉松，全程不手写代码，让代理接管了提交、合并和二分排查，解析失败的问题也靠它定位。人们逐渐丢掉了旧的解题习惯，遇到运行解析失败时，先列假设、再埋日志、最后复现验证，而不是凭空盲猜。" * 6


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def write_note(directory: Path, name: str, *, source_kind: str, quality: str = "可推送", body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        "类别: 收件箱",
        '标题: "测试笔记"',
        '来源平台: "少数派"',
        "处理状态: 已分拣",
        "解析状态: 已解析",
        f"内容质量: {quality}",
        f"内容摘录来源: {source_kind}",
        "---",
        "",
        "# 测试笔记",
        "",
        body.strip(),
        "",
    ]
    path = directory / name
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def rss_stub_body(excerpt: str = SHORT_EXCERPT) -> str:
    return f"## 中文摘要\n\n{excerpt}\n\n## 原文摘录\n\n{excerpt}\n\n## 原始链接\n\nhttps://sspai.com/post/1\n"


def supplemented_body(article: str = ARTICLE, *, subheading: str = "") -> str:
    section = f"## 补全正文\n\n- 补全时间：2026-12-06 18:20:00 +0800\n- 补全方式：网页全文抓取\n\n{article}"
    if subheading:
        section = f"## 补全正文\n\n{article[:200]}\n\n{subheading}\n\n{article[200:]}"
    return f"## 中文摘要\n\n{SHORT_EXCERPT}\n\n{section}\n\n## 原文摘录\n\n{SHORT_EXCERPT}\n\n## 原始链接\n\nhttps://sspai.com/post/1\n"


class SupplementFullTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repair = load_module(SCRIPT, "test_parse_quality_repair_supplement_module")

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.inbox = Path(temp.name)

    def _note(self, name: str, **kwargs):
        return self.repair.load_note(write_note(self.inbox, name, **kwargs))

    def test_summary_only_rss_note_is_still_flagged(self) -> None:
        note = self._note("2026-06-22 前沿情报 - 只有摘要.md", source_kind=RSS_SOURCE, body=rss_stub_body())

        self.assertTrue(self.repair.has_truncated_or_summary_only_source(note))
        self.assertTrue(self.repair.note_needs_repair(note, include_terminal=False))
        blockers = self.repair.assess_blockers(note, note.text)
        self.assertIn("来源仍是 RSS/Atom 摘要或截断摘录，需要补全文、字幕、OCR 或转写。", blockers)

    def test_supplemented_article_counts_as_full_text(self) -> None:
        note = self._note("2026-06-22 前沿情报 - 已补全文.md", source_kind=SUPPLEMENTED_SOURCE, body=supplemented_body())

        self.assertFalse(self.repair.has_truncated_or_summary_only_source(note))
        self.assertFalse(self.repair.note_needs_repair(note, include_terminal=False))
        self.assertEqual([], self.repair.assess_blockers(note, note.text))

        result = self.repair.repair_note(note)
        self.assertTrue(result.resolved)
        self.assertEqual("可推送", result.final_quality)
        self.assertEqual([], result.blockers)

    def test_supplemented_article_bumps_low_quality_back_to_pushable(self) -> None:
        """入箱时因为只有摘要被降级成需核验的笔记，补全全文后重跑修复可以回到可推送。"""
        note = self._note("2026-06-29 前沿情报 - 补全后修复.md", source_kind=SUPPLEMENTED_SOURCE, quality="需核验", body=supplemented_body())

        self.assertTrue(self.repair.note_needs_repair(note, include_terminal=False))
        result = self.repair.repair_note(note)
        self.assertTrue(result.resolved)
        self.assertEqual("可推送", result.final_quality)
        self.assertIn("内容质量: 可推送", result.changed_text)

    def test_short_supplement_does_not_count_as_full_text(self) -> None:
        note = self._note("2026-06-22 前沿情报 - 补得太短.md", source_kind=SUPPLEMENTED_SOURCE, body=supplemented_body("只有一小段补全内容，远不到全文。" * 10))

        self.assertTrue(self.repair.has_truncated_or_summary_only_source(note))
        self.assertIn("来源仍是 RSS/Atom 摘要或截断摘录，需要补全文、字幕、OCR 或转写。", self.repair.assess_blockers(note, note.text))

    def test_legacy_body_headings_still_count(self) -> None:
        for heading in ("正文", "文章正文"):
            body = f"## {heading}\n\n{ARTICLE}\n"
            self.assertTrue(self.repair.full_text_section(body), heading)

    def test_subheadings_inside_supplement_do_not_split_it(self) -> None:
        body = supplemented_body(subheading="#### 让代理接管 Git")

        self.assertGreaterEqual(len(self.repair.full_text_section(body)), 500)
        note = self._note("2026-06-22 前沿情报 - 带小节.md", source_kind=SUPPLEMENTED_SOURCE, body=body)
        self.assertEqual([], self.repair.assess_blockers(note, note.text))

    def test_article_text_does_not_trigger_placeholder_detection(self) -> None:
        note = self._note("2026-06-22 前沿情报 - 正文含失败字样.md", source_kind=SUPPLEMENTED_SOURCE, body=supplemented_body())

        blockers = self.repair.assess_blockers(note, note.text)

        self.assertEqual([], blockers)  # 「解析失败」只出现在全文里，不应被当成占位或失败文本。


if __name__ == "__main__":
    unittest.main()
