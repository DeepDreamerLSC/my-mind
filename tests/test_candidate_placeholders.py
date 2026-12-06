from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
INTAKE_SCRIPT = ROOT / ".codex/skills/knowledge-intake/scripts/knowledge_intake.py"
CONSUME_SCRIPT = ROOT / ".codex/skills/frontdesk-feedback/scripts/consume_frontdesk_feedback.py"

LONG_TEXT = "这条视频讲的是怎样把重复的工作沉淀成可以复用的流程，先列出每天在做的事情，再判断哪些值得自动化。" * 6
TEMPLATE_GUIDANCE = "- 可记录：你认同/不认同的点、与已有知识的连接、想沉淀到哪里。"
STOCK_RISK = "暂无明显风险，但仍需人工确认后再晋升长期知识。"
REWRITTEN_RISK = "未列出具体风险；晋升长期知识前仍需人工确认。"


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def write_source_note(
    directory: Path,
    *,
    transcript: str = LONG_TEXT,
    with_link: bool = True,
    reading_lines: list[str] | None = None,
) -> Path:
    """模拟入箱脚本留下的收件箱笔记：正文足够，但「为什么保存 / 初步想法 / 阅读思考」都是占位。"""
    if reading_lines is None:
        reading_lines = ["- 已读，待补充读后判断。", TEMPLATE_GUIDANCE]
    lines = [
        "---",
        "类别: 收件箱",
        "资料类型: 社媒链接",
        "来源平台: 抖音",
        '标题: "测试长视频"',
        "作者或频道: 某作者",
        "处理状态: 已分拣",
        "解析状态: 已解析",
        "内容质量: 可推送",
        "---",
        "",
        "# 测试长视频",
        "",
        "## 文案摘录",
        "",
        "暂无。",
        "",
        "## 视频内容摘录",
        "",
        transcript,
        "",
        "## 为什么保存",
        "",
        "待补充。",
        "",
        "## 初步想法",
        "",
        "待补充。",
        "",
        "## 阅读思考",
        "",
        *reading_lines,
        "",
    ]
    if with_link:
        lines.extend(["## 原始链接", "", "https://www.douyin.com/video/1", ""])
    path = directory / "2026-12-06 抖音 - 测试长视频.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


class CandidatePlaceholderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.intake = load_module(INTAKE_SCRIPT, "test_knowledge_intake_placeholder_module")
        cls.consume = load_module(CONSUME_SCRIPT, "test_consume_placeholder_module")

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def _render(self, kind: str, **kwargs) -> str:
        note = self.intake.load_note(write_source_note(self.base, **kwargs))
        result = self.intake.triage.triage_note(note)
        return self.intake.render_candidate(kind, note, result, f"测试候选-{kind}", [])

    def test_rendered_candidates_carry_no_placeholder_words(self) -> None:
        for kind in ("library", "prompt", "insight"):
            text = self._render(kind, with_link=False)
            head, sep, body = text.partition("\n---\n")
            self.assertTrue(sep)
            self.assertGreaterEqual(len("".join(body.split())), 260, kind)
            self.assertNotIn("待补充", body, kind)
            self.assertNotIn("暂无", body, kind)
            self.assertNotIn("可记录：你认同/不认同的点", body, kind)
            self.assertNotIn("待人工整理", body, kind)
            self.assertIn("（来源笔记未记录链接）", body, kind)
            self.assertIn("这条材料暂未看出对现有项目的直接影响。", body, kind)
            self.assertFalse(self.consume.body_has_placeholder_lines(body), kind)

    def test_library_candidate_fills_empty_owner_section_and_rewrites_stock_risk_line(self) -> None:
        # 来源没有任何已识别风险时，分拣会回一句固定套话，门禁会因为里面的「暂无」拒收。
        with mock.patch.object(self.intake.triage, "collect_risks", return_value=[STOCK_RISK]):
            body = self._render("library").partition("\n---\n")[2]

        self.assertIn("## 我的理解\n\n这一节由你来写。", body)
        self.assertIn(f"## 待验证事实\n\n- {REWRITTEN_RISK}", body)
        self.assertNotIn("暂无明显风险", body)
        self.assertIn(LONG_TEXT[:40], body)  # 来源正文照常保留。
        # 来源里只剩占位的章节（文案摘录 / 初步想法 / 阅读思考）连标题一起消失，不留空章节。
        self.assertNotIn("## 文案摘录", body)
        self.assertNotIn("## 初步想法", body)
        self.assertNotIn("## 阅读思考", body)

    def test_library_candidate_keeps_real_thoughts_and_drops_template_boilerplate(self) -> None:
        thought = "- 把收件箱当缓存而不是归档，这一点和现有流程一致。"
        reading_lines = ["- 已读，待补充读后判断。", thought, TEMPLATE_GUIDANCE]
        body = self._render("library", reading_lines=reading_lines).partition("\n---\n")[2]

        self.assertIn("## 我的理解\n\n" + thought, body)
        self.assertNotIn(TEMPLATE_GUIDANCE, body)
        self.assertNotIn("这一节由你来写。", body)
        self.assertNotIn("已读，待补充读后判断", body)

    def test_generated_candidate_passes_the_promotion_gate(self) -> None:
        for kind in ("library", "prompt", "insight"):
            source = write_source_note(self.base)
            note = self.intake.load_note(source)
            result = self.intake.triage.triage_note(note)
            candidate = self.base / f"候选-{kind}.md"
            candidate.write_text(self.intake.render_candidate(kind, note, result, "测试候选", []), encoding="utf-8")

            ok, problems = self.consume.promotion_gate(candidate, source)

            self.assertTrue(ok, f"{kind}: {problems}")


class ScrubberTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.intake = load_module(INTAKE_SCRIPT, "test_knowledge_intake_scrubber_module")

    def test_drops_whole_placeholder_lines_and_rewrites_the_stock_sentence(self) -> None:
        body = "\n".join(
            [
                "## 来源摘录",
                "",
                "## 文案摘录",
                "",
                "暂无。",
                "- 暂无",
                "* 待补充。",
                "待阅读后补充。",
                "- 已读，待补充读后判断。",
                "- 如果和 Codex 交流过，可把交流后的新判断补在这里。",
                TEMPLATE_GUIDANCE,
                "正文第一句。",
                "",
                "",
                "",
                "## 待验证事实",
                "",
                f"- {STOCK_RISK}",
            ]
        )

        # 「文案摘录」下面还有真实内容，占位行删掉后标题保留。
        self.assertEqual(
            "## 来源摘录\n\n## 文案摘录\n\n正文第一句。\n\n## 待验证事实\n\n" + f"- {REWRITTEN_RISK}\n",
            self.intake.scrub_placeholder_lines(body),
        )

    def test_headings_are_removed_only_when_placeholders_were_all_they_held(self) -> None:
        body = "\n".join(
            [
                "## 来源摘录",  # 自己没有直属内容，后面跟的是同级标题：保留。
                "",
                "## 摘要",
                "",
                "待补充。",  # 占位行删掉，但下面还有真实内容：标题保留。
                "摘要正文。",
                "### 关键点",  # 直属内容只有占位行：连同标题去掉。
                "- 暂无",
                "### 时间线",
                "",  # 直属内容为空、也没删过任何行：保留。
                "#### 片段",
                "00:00 开场。",
                "## 阅读思考",
                "- 已读，待补充读后判断。",
                TEMPLATE_GUIDANCE,
                "## 我的理解",
                "",
                "这一节由你来写。",
            ]
        )

        self.assertEqual(
            "## 来源摘录\n\n## 摘要\n\n摘要正文。\n\n### 时间线\n\n#### 片段\n00:00 开场。\n\n## 我的理解\n\n这一节由你来写。\n",
            self.intake.scrub_placeholder_lines(body),
        )

    def test_words_inside_real_sentences_are_kept(self) -> None:
        body = "## 摘要\n\n官方暂无回应，记者补充说会继续跟进。这部分内容待补充细节后再核对。\n- 原文链接：https://example.com/a\n"

        self.assertEqual(body, self.intake.scrub_placeholder_lines(body))


class PromotionGatePlaceholderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.consume = load_module(CONSUME_SCRIPT, "test_consume_gate_placeholder_module")

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def _gate(self, body: str) -> list[str]:
        candidate = self.base / "候选.md"
        candidate.write_text("---\n类别: 资料\n来源文件: 00_收件箱/x.md\n---\n# 候选\n\n" + body, encoding="utf-8")
        _ok, problems = self.consume.promotion_gate(candidate, None)
        return [problem for problem in problems if "占位" in problem]

    def test_placeholder_lines_are_still_rejected(self) -> None:
        for line in (
            "待补充。",
            "待补充",
            "- 暂无",
            "* 暂无。",
            "待阅读后补充。",
            "- 已读，待补充读后判断。",
            "- 原文链接：暂无",
            "内容摘录: 待补充。",
            "暂无可用摘录。",
            "- 暂无明确项目影响建议。",
        ):
            problems = self._gate("## 来源摘录\n\n" + LONG_TEXT + "\n\n## 我的理解\n\n" + line + "\n")
            self.assertEqual(["候选正文仍包含待补充或暂无占位。"], problems, line)

    def test_words_inside_real_sentences_are_not_rejected(self) -> None:
        body = (
            "## 来源摘录\n\n"
            + LONG_TEXT
            + "\n\n官方暂无回应，记者补充说会继续跟进。这部分内容待补充细节后再核对。\n"
        )

        self.assertEqual([], self._gate(body))


if __name__ == "__main__":
    unittest.main()
