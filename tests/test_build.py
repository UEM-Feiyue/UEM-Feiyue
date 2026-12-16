"""Build, Markdown rendering, and metadata invariants."""
from html.parser import HTMLParser
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts import build
from scripts.markdown_render import render_markdown
from scripts.site_metadata import Metadata, generate, site_origin, verify_metadata

ROOT = Path(__file__).resolve().parents[1]


class TagCollector(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.script_texts = []
        self._in_script = False
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag == "script":
            self._in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.script_texts.append(data)


class BuildTests(unittest.TestCase):
    def test_schema_has_no_redundant_title_and_auto_generates_title(self):
        schema = json.loads((ROOT / "data/schema.json").read_text(encoding="utf-8"))
        names = {field["name"] for field in schema["fields"]}
        self.assertNotIn("title", names)
        self.assertTrue({"author", "year", "college", "major", "destination", "program", "body"} <= names)
        self.assertEqual(build.display_title({"destination": "香港中文大学", "program": "MSc@CS"}), "香港中文大学 · MSc@CS")
        self.assertEqual(build.display_title({"destination": "香港中文大学"}), "香港中文大学")

    def test_render_article_includes_toc_pagefind_body_and_relative_assets(self):
        meta = {"category": "overseas", "author": "张同学", "year": "2026", "destination": "香港中文大学"}
        body = "## 第一章\n\n正文\n\n## 第二章\n\n<script>alert(1)</script>"
        page = build.render(meta, body, "articles/sample.html")
        parsed = TagCollector(page)
        self.assertTrue(any("data-pagefind-body" in attrs for _, attrs in parsed.tags))
        self.assertFalse(any("data-pagefind-ignore" in attrs for _, attrs in parsed.tags))
        self.assertTrue(any(tag == "details" and "article-toc" in attrs.get("class", "").split()
                            for tag, attrs in parsed.tags))
        self.assertTrue(any(tag == "link" and attrs.get("href") == "../assets/icons/favicon.svg"
                            for tag, attrs in parsed.tags))
        self.assertFalse(any("alert(1)" in text for text in parsed.script_texts))

    def test_schema_required_fields_limits_and_patterns_are_enforced(self):
        meta = {"category": "career", "author": "Test author", "year": "2026",
                "college": "Example college", "major": "Example major", "destination": "Example"}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "test.md"
            for field in build.load_schema()["fields"]:
                if field.get("required"):
                    values = dict(meta)
                    body = "" if field["name"] == "body" else "Article body"
                    if field["name"] != "body":
                        values.pop(field["name"], None)
                    source.write_text("---\n" + yaml.safe_dump(values) + "---\n" + body, encoding="utf-8")
                    with self.subTest(missing=field["name"]), self.assertRaises(ValueError):
                        build.parse(source)
                if field.get("maxLength"):
                    excessive = "x" * (field["maxLength"] + 1)
                    values = dict(meta)
                    body = excessive if field["name"] == "body" else "Body"
                    if field["name"] != "body":
                        values[field["name"]] = excessive
                    source.write_text("---\n" + yaml.safe_dump(values) + "---\n" + body, encoding="utf-8")
                    with self.subTest(limit=field["name"]), self.assertRaises(ValueError):
                        build.parse(source)
            for category, year in (("unknown", "2026"), ("career", "abcd"), ("career", True)):
                values = {"category": category, "year": year, "author": "Test", "destination": "Example"}
                source.write_text("---\n" + yaml.safe_dump(values) + "---\nBody", encoding="utf-8")
                with self.subTest(category=category, year=year), self.assertRaises(ValueError):
                    build.parse(source)

    def test_editorial_demo_inventory(self):
        samples = sorted((ROOT / "content/demo").glob("*.md"))
        if not samples:
            return
        self.assertEqual(len(samples), 4)
        categories = set()
        for path in samples:
            meta, body = build.parse(path)
            self.assertIs(meta.get("demo"), True)
            self.assertGreater(len(body), 600)
            categories.add(meta["category"])
            rendered = build.render(meta, body, "articles/" + path.stem + ".html")
            self.assertEqual(rendered.count('<span class="demo-badge">演示</span>'), 1)
        self.assertEqual(categories, {item["id"] for item in build.load_schema()["categories"]})

    def test_version_assets_hashes_local_css_and_js(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "assets/css").mkdir(parents=True)
            (root / "assets/css/site.css").write_text("body{}", encoding="utf-8")
            result = build.version_assets('<link rel="stylesheet" href="./assets/css/site.css">', root)
            parsed = TagCollector(result)
            links = [attrs.get("href", "") for tag, attrs in parsed.tags if tag == "link"]
            self.assertEqual(len(links), 1)
            self.assertRegex(links[0], r"^\./assets/css/site\.css\?v=[0-9a-f]{12}$")


class MarkdownRenderTests(unittest.TestCase):
    def test_markdown_blocks_and_extended_syntax(self):
        body = (
            "> 本文仅用于投稿系统测试。\n\n"
            "1. 基础阶段\n2. 强化阶段\n\n"
            "**加粗** ~~删除线~~\n\n"
            "| 阶段 | 事项 |\n| --- | --- |\n| 开始 | 整理 |\n\n"
            "- [x] 已完成\n\n"
            "```python\nprint('hi')\n```"
        )
        rendered = render_markdown(body)
        for token in ("<blockquote>", "<p>本文仅用于投稿系统测试。</p>", "<ol>", "<strong>",
                      "<table>", "<del>", "<pre>", "<code>", 'type="checkbox"'):
            self.assertIn(token, rendered)
        self.assertNotIn("&gt; 本文", rendered)

    def test_raw_html_and_unsafe_links_are_sanitized(self):
        body = (
            "> **提示** <script>alert(1)</script>\n\n"
            "[危险链接](javascript:alert%281%29)\n\n"
            "<img src=x onerror=alert(1)>\n\n"
            "[正常链接](https://example.com)"
        )
        output = render_markdown(body)
        self.assertIn("<blockquote>", output)
        self.assertNotIn("<script", output)
        self.assertNotIn("<img src=x", output)
        self.assertNotIn('href="javascript:', output)
        self.assertIn('href="https://example.com"', output)


class SiteMetadataTests(unittest.TestCase):
    def fixture(self, root):
        (root / "assets").mkdir()
        (root / "assets/logo.png").write_bytes(b"image")
        (root / "articles").mkdir()
        home = ('<html><head><title>Example · Home</title>'
                '<meta name="description" content="A &amp; B">'
                '<link rel="canonical" href="https://portable.example/">'
                '<meta property="og:image" content="./assets/logo.png">'
                '<meta property="og:image:alt" content="Example"></head></html>')
        (root / "index.html").write_text(home, encoding="utf-8")
        (root / "articles/example.html").write_text(
            home.replace("Example · Home", "Article &amp; author"), encoding="utf-8")

    def test_generate_and_verify_metadata_idempotency(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            generate(root)
            verify_metadata(root)
            article = Metadata((root / "articles/example.html").read_text(encoding="utf-8"))
            self.assertEqual(article.canonicals, ["https://portable.example/articles/example.html"])
            self.assertEqual(article.meta["og:type"], "article")
            self.assertEqual(article.meta["og:title"], "Article & author")
            self.assertEqual(article.meta["twitter:image"], "https://portable.example/assets/logo.png")
            before = (root / "index.html").read_bytes()
            generate(root)
            self.assertEqual((root / "index.html").read_bytes(), before)

    def test_verify_metadata_rejects_drift_and_invalid_origins(self):
        for target, replacement in (
            ("articles/example.html", '<html><head><title>Broken</title></head></html>'),
            ("sitemap.xml", '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'),
            ("robots.txt", "User-agent: *\nDisallow: /"),
            ("assets/logo.png", None),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.fixture(root)
                generate(root)
                if replacement is None:
                    (root / target).unlink()
                else:
                    (root / target).write_text(replacement, encoding="utf-8")
                with self.assertRaises(ValueError):
                    verify_metadata(root)
        for url in ("http://example.org/", "https://example.org/path/", "https://example.org/?q=1", "https://example.org/#main"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                site_origin(f'<link rel="canonical" href="{url}">')


if __name__ == "__main__":
    unittest.main()
