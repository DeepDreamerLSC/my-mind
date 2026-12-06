"""入箱后的「文章正文」小节：读笔记的几个下游都要认得。"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def filler(label: str, size: int = 2) -> str:
    """造一段足够长、带固定开头的正文，内容本身不重要。"""
    unit = "这是一段用来凑够长度的说明文字，内容本身不重要，重要的是它足够长，能被当成正文参与打分。"
    return label + unit * size


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class DownstreamReadersTest(unittest.TestCase):
    """文章入箱后，读笔记的几个下游要认得「文章正文」。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.intake = load_module(ROOT / ".codex/skills/knowledge-intake/scripts/knowledge_intake.py", "test_intake_article_module")
        cls.push = load_module(ROOT / ".codex/skills/frontdesk-push/scripts/generate_frontdesk_push.py", "test_push_article_module")

    def test_candidate_source_text_carries_the_article_body(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "2026-12-06 blog.example.com - 文章.md"
            path.write_text(
                "---\n类别: 收件箱\n资料类型: 网页文章\n标题: 文章\n处理状态: 已分拣\n解析状态: 已解析\n内容质量: 可推送\n---\n\n"
                "# 文章\n\n## 基础信息\n\n- 来源平台：blog.example.com\n\n## 简介摘录\n\n一句话简介。\n\n"
                f"## 文章正文\n\n- 来源：网页正文抓取\n\n{filler('正文第一段：')}\n\n## 为什么保存\n\n待补充。\n",
                encoding="utf-8",
            )
            source = self.intake.source_text(self.intake.load_note(path), 6000)

        self.assertIn("## 文章正文", source)
        self.assertIn(filler("正文第一段："), source)
        self.assertNotIn("来源平台", source)

    def test_push_reading_excerpt_includes_the_article_body(self) -> None:
        body = f"## 简介摘录\n\n一句话简介。\n\n## 文章正文\n\n- 来源：网页正文抓取\n\n{filler('正文第一段：')}\n\n## 为什么保存\n\n待补充。\n"

        excerpt = self.push.reading_excerpt(body, 2000)

        self.assertIn("**文章正文**", excerpt)
        self.assertIn(filler("正文第一段："), excerpt)

    def test_triage_does_not_call_an_article_a_video_transcript(self) -> None:
        triage = self.intake.triage
        note = triage.InboxNote(path=Path("x.md"), frontmatter={"资料类型": "网页文章", "内容摘录来源": "网页正文"}, body="")

        value = triage.summarize_value(note, "", [])

        self.assertIn("网页正文已抓取", value)
        self.assertNotIn("视频转写", value)


if __name__ == "__main__":
    unittest.main()
