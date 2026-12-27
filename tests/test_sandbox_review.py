"""A standalone review embeds summaries and links only to fixed local evidence."""

import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from simharbor.errors import Failure
from simharbor.sandbox_review import write_review


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.urls = []
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.urls.extend(value for key, value in attrs if key in ("href", "src"))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.specs = {}
        self.receipts = {}

    def add(self, kind, **spec):
        self.specs[kind] = {"kind": kind, **spec}
        record = self.receipts[kind] = {
            "job": {"kind": kind, "jobId": "a" * 32, "phase": "completed", "current": True},
            "report": {"phase": "completed", "launched": True, "released": True, "elapsedMs": 123456},
            "artifacts": {"screen.png": {}, "https://example.invalid": {}},
        }
        return record["report"]

    def render(self, name="app"):
        write_review(self.root, name, "b" * 32, "c" * 32, self.specs, self.receipts)
        return (self.root / "index.html").read_text(encoding="utf-8")

    def test_one_platform_is_offline_and_does_not_echo_untrusted_fields(self):
        report = self.add("ios", steps=[{"args": {"label": "private selector"}}])
        report.update(builder="<script>secret</script>", flow={"steps": 1, "assertions": 1}, path="/private/log")
        html = self.render('app</code><img src="bad">')
        links = Links(html)
        self.assertIn("app&lt;/code&gt;", html)
        self.assertNotIn("script", links.tags)
        self.assertNotIn("secret", html)
        self.assertNotIn("private", html)
        self.assertIn("default-src 'none'", html)
        self.assertCountEqual(
            links.urls, ["native-review.css", "ios/screen.png", "ios/screen.png", "ios/receipt.json"]
        )
        css = (self.root / "native-review.css").read_text()
        self.assertNotIn("url(", css)
        self.assertNotIn("@import", css)
        self.assertIn("未请求", html)
        self.assertIn("取回时为当前版本", html)
        self.assertIn("未验证跨平台一致性", html)
        self.assertIn("b" * 32, html)
        self.assertIn("c" * 32, html)

    def test_three_platforms_keep_stable_order_and_show_only_requested_facts(self):
        self.add("harmony", debug=True).update(
            builder="hvigor", debug={"backend": "ark-cdp", "frames": 5, "resumed": True, "detached": True}
        )
        self.add("android", test=True, touchrig=True).update(
            builder="gradle", tests={"tests": 6, "skipped": 2}, touchrig={"fields": ["sensitive"]}
        )
        self.add("ios", test=True, steps=[{}] * 3).update(
            builder="xcode", tests={"passedTests": 7, "skippedTests": 0}, flow={"steps": 3, "assertions": 2}
        )
        self.receipts["android"]["job"]["current"] = False
        html = self.render()
        links = Links(html)
        self.assertEqual(links.tags.count("article"), 3)
        self.assertLess(html.index("iOS"), html.index("Android"))
        self.assertLess(html.index("Android"), html.index("HarmonyOS"))
        for text in (
            "历史版本",
            "123.5 秒",
            "7 项通过",
            "4 项通过 · 2 项跳过",
            "3 步 · 2 项断言",
            "5 帧 · 已恢复并分离",
        ):
            self.assertIn(text, html)
        self.assertNotIn("sensitive", html)
        self.assertIn("harmony/debug.json", links.urls)
        self.assertIn("android/touchrig.json", links.urls)
        self.assertNotIn("ios/debug.json", links.urls)
        self.assertNotIn("harmony/touchrig.json", links.urls)

    def test_unknown_platform_or_failed_receipt_cannot_publish_a_success_page(self):
        self.add("../outside")
        with self.assertRaises(Failure):
            self.render()
        self.specs.clear()
        self.receipts.clear()
        self.add("android").update(phase="failed")
        with self.assertRaises(Failure):
            self.render()
        self.assertFalse((self.root / "index.html").exists())
