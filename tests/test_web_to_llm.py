import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from web_to_llm import estimate_tokens, html_to_markdown, split_chunks  # noqa: E402

SAMPLE = (Path(__file__).parent / "sample.html").read_text(encoding="utf-8")


class WebToLlmTests(unittest.TestCase):
    def setUp(self):
        self.result = html_to_markdown(SAMPLE, base_url="https://example.com/articles/page.html")
        self.md = self.result["markdown"]

    def test_noise_removed(self):
        self.assertNotIn("should not appear", self.md)
        self.assertNotIn(".x{color:red}", self.md)
        self.assertNotIn("站点导航栏", self.md)
        self.assertNotIn("侧边栏广告", self.md)
        self.assertNotIn("版权所有", self.md)

    def test_structure_preserved(self):
        self.assertIn("# 示例文章", self.md)
        self.assertIn("## 步骤", self.md)
        self.assertIn("**第一段**", self.md)
        self.assertIn("`inline_code()`", self.md)
        self.assertIn("- 第一步：打开页面", self.md)
        self.assertIn("1. 有序一", self.md)
        self.assertIn("> 引用一句话。", self.md)
        self.assertIn("```\ndef hello():\n    return \"in order to stay raw\"\n```", self.md)

    def test_relative_links_and_images_resolved(self):
        self.assertIn("[相对链接](https://example.com/docs/guide)", self.md)
        self.assertIn("![示例图](https://example.com/a.png)", self.md)
        self.assertIn("https://example.com/docs/guide", self.result["links"])

    def test_table_rendered(self):
        self.assertIn("| 名称 | 说明 |", self.md)
        self.assertIn("| --- | --- |", self.md)
        self.assertIn("| web_to_llm | 网页转 Markdown |", self.md)

    def test_title_and_metadata(self):
        self.assertEqual(self.result["title"], "示例文章：把网页转成 Markdown")
        self.assertIn("示例文章", self.result["headings"])
        self.assertGreater(self.result["tokens_est"], 20)

    def test_title_used_when_no_h1(self):
        res = html_to_markdown("<html><head><title>只有标题</title></head><body><p>正文</p></body></html>")
        self.assertTrue(res["markdown"].startswith("# 只有标题"))

    def test_chunking(self):
        chunks = split_chunks(self.md, max_chars=200)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 200 for c in chunks))
        self.assertEqual(split_chunks("short text", 3000), ["short text"])

    def test_estimate_tokens(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("中文四个字"), 5)
        self.assertGreater(estimate_tokens("hello world"), 1)

    def test_cli_file_json(self):
        p = subprocess.run(
            [sys.executable, str(ROOT / "web_to_llm.py"), "--file", "tests/sample.html", "--json"],
            capture_output=True, text=True, cwd=str(ROOT), env=dict(os.environ),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertIn("markdown", data)
        self.assertIn("# 示例文章", data["markdown"])


if __name__ == "__main__":
    unittest.main()