"""End-to-end browser regression across Chromium and WebKit (mobile navigation)."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Event, Thread
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/UEM-Feiyue.github.io"
sys.path.insert(0, str(ROOT))
from preview import PreviewHandler


class Handler(SimpleHTTPRequestHandler):
    script_gate = Event()
    script_gate.set()

    def translate_path(self, path):
        if path.startswith(PREFIX + "/"):
            path = path[len(PREFIX):]
        return super().translate_path(path)

    def do_GET(self):
        if urlsplit(self.path).path.endswith("/assets/js/site.js"):
            self.script_gate.wait(timeout=10)
        super().do_GET()

    def log_request(self, *args):
        pass


def check_routes_and_metadata(browser, base, articles):
    context = browser.new_context()
    page = context.new_page()
    origin = None
    for route in ("/", "/submit.html", "/community.html", *("/" + item["url"] for item in articles)):
        page.goto(base + route, wait_until="domcontentloaded")
        icon_links = page.locator('link[rel="icon"], link[rel="apple-touch-icon"], link[rel="manifest"]')
        assert icon_links.count() == 5
        for href in icon_links.evaluate_all("(links) => links.map(link => link.href)"):
            response = context.request.get(href)
            assert response.ok, href
            if href.endswith(".webmanifest"):
                manifest = response.json()
                assert urljoin(href, manifest["start_url"]) == base + "/"
                for icon in manifest["icons"]:
                    assert context.request.get(urljoin(href, icon["src"])).ok
        canonical = page.locator('link[rel="canonical"]')
        assert canonical.count() == 1
        if route == "/":
            origin = canonical.get_attribute("href").rstrip("/")
        assert canonical.get_attribute("href") == origin + route
        assert page.locator('meta[property="og:url"]').get_attribute("content") == origin + route
        assert page.locator('meta[property="og:type"]').get_attribute("content") == (
            "article" if route.startswith("/articles/") else "website"
        )
    context.close()


def check_reading_filtering_and_search(browser, base, articles):
    for width, theme in ((1440, "light"), (390, "dark")):
        context = browser.new_context(viewport={"width": width, "height": 900}, reduced_motion="reduce")
        context.add_init_script(f"localStorage.setItem('uem-theme', '{theme}')")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + PREFIX + "/", wait_until="networkidle")
        assert page.locator("h1:visible").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")

        # Theme toggle cycle on sidebar (open menu first on mobile)
        if width <= 900:
            assert page.locator("#sidebar").evaluate("el => el.inert")
            page.locator("#menu-toggle").click()
            assert page.locator("#menu-toggle").get_attribute("aria-expanded") == "true"
            assert not page.locator("#sidebar").evaluate("el => el.inert")
        original_theme = page.evaluate("document.documentElement.dataset.theme")
        modes = ["system", "light", "dark"]
        start = modes.index(original_theme or "system")
        for step in range(1, 4):
            page.locator("#theme-toggle").click()
            current = modes[(start + step) % 3]
            assert (page.evaluate("document.documentElement.dataset.theme") or "system") == current
        if width <= 900:
            page.keyboard.press("Escape")
            assert page.locator("#menu-toggle").get_attribute("aria-expanded") == "false"

        # Browse all -> category filter -> year popover filter
        page.evaluate("window.__sameDocument = true")
        page.locator("#home-intro a").filter(has_text="浏览").first.click()
        assert page.evaluate("window.__sameDocument")
        assert "view=all" in page.url
        assert page.locator(".article-item:visible").count() == len(articles)

        if width <= 900:
            page.locator("#menu-toggle").click()
        page.locator("#category-nav [data-category='kaoyan']").click()
        page.wait_for_url("**/?category=kaoyan")
        assert page.locator(".article-item:visible").count() == sum(a["category"] == "kaoyan" for a in articles)

        if width <= 900:
            page.locator("#menu-toggle").click()
        page.locator("#category-nav [data-category='all']").click()
        page.wait_for_url("**/?view=all")

        page.locator("#year-trigger").click()
        assert page.locator("#year-options").evaluate("el => el.matches(':popover-open')")
        page.locator("#year-options [data-value='2026']").click()
        assert page.locator("#year-filter").input_value() == "2026"
        assert page.locator(".article-item:visible").evaluate_all(
            "items => items.every(item => item.dataset.year === '2026')"
        )
        page.locator("#year-trigger").click()
        page.locator("#year-options [data-value='all']").click()

        # Pagefind full-text search -> article reading -> TOC -> back
        page.locator(".search-open").click()
        assert page.locator("#search-dialog").evaluate("el => el.open")
        page.locator("#search").fill("no-matching-story-987654321")
        page.wait_for_function("document.querySelector('#search-results').textContent.includes('没有找到匹配内容')")
        page.locator("#search").fill("推荐信")
        page.locator("#search-results li a").first.wait_for(state="visible")
        page.locator("#search-results li a").first.click()
        page.wait_for_selector(".article-body")
        assert page.locator("#category-nav [aria-current='page']").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")
        if page.locator(".article-toc").count():
            toc = page.locator(".article-toc")
            toc.locator("summary").click()
            assert toc.get_attribute("open") is not None
            toc.locator("a").last.click()
            page.wait_for_function(
                "[...document.querySelectorAll('.article-toc a')].at(-1)?.classList.contains('is-active')"
            )
            page.go_back()
        page.go_back(wait_until="networkidle")
        assert not page.locator("#search-dialog").evaluate("el => el.open")
        assert not errors, errors
        context.close()
        print(f"Chromium reading/search passed: {width}px, {theme}")


def check_no_js_fallback(browser, base, articles):
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    for route in ("/", "/" + articles[0]["url"]):
        page.goto(base + PREFIX + route)
        assert page.locator("#category-nav [data-category]").count() == 5
        assert page.locator("h1").count() >= 1
        if route == "/":
            assert page.locator(".article-item:visible").count() == len(articles)
    context.close()


def check_navigation_and_early_category(browser, base, articles):
    context = browser.new_context(reduced_motion="no-preference")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    Handler.script_gate.clear()
    try:
        page.goto(base + "/?category=kaoyan", wait_until="commit")
        page.wait_for_selector("#archive-intro")
        assert page.evaluate("""() => ({
            active: document.querySelector('#category-nav [aria-current="page"]')?.dataset.category,
            homeHidden: document.querySelector('#home-intro').hidden,
            archiveHidden: document.querySelector('#archive-intro').hidden,
            heading: document.querySelector('#stories-heading').textContent
        })""") == {"active": "kaoyan", "homeHidden": True, "archiveHidden": False, "heading": "考研经历"}
        Handler.script_gate.set()
        page.wait_for_load_state("networkidle")

        # Archive -> article -> archive link with early category before versioned site.js
        page.locator(".article-item:visible h3 a").first.click()
        page.wait_for_selector(".article-body")
        Handler.script_gate.clear()
        page.locator(".article-back").click(no_wait_after=True)
        page.wait_for_url("**/?category=kaoyan", wait_until="commit")
        page.wait_for_selector("#archive-intro")
        assert page.locator('#category-nav [aria-current="page"]').get_attribute("data-category") == "kaoyan"
        assert page.locator("#home-intro").is_hidden()
    finally:
        Handler.script_gate.set()
    page.wait_for_load_state("networkidle")

    # Category Back/Forward preserves URL, active category, and visible results
    career_count = sum(a["category"] == "career" for a in articles)
    page.goto(base + "/?view=all", wait_until="networkidle")
    page.evaluate("window.__sameDocument = true")
    page.locator('#category-nav [data-category="career"]').click()
    page.wait_for_function("document.querySelector('#category-nav [aria-current=page]')?.dataset.category === 'career'")
    assert page.evaluate("window.__sameDocument")
    assert page.url.endswith("?category=career")
    assert page.locator(".article-item:visible").count() == career_count

    page.locator('#category-nav [data-category="all"]').click()
    page.wait_for_function("document.querySelector('#category-nav [aria-current=page]')?.dataset.category === 'all'")
    assert page.url.endswith("?view=all")
    assert page.locator(".article-item:visible").count() == len(articles)

    page.go_back()
    page.wait_for_function("document.querySelector('#category-nav [aria-current=page]')?.dataset.category === 'career'")
    assert page.url.endswith("?category=career")
    assert page.locator(".article-item:visible").count() == career_count

    page.go_forward()
    page.wait_for_function("document.querySelector('#category-nav [aria-current=page]')?.dataset.category === 'all'")
    assert page.url.endswith("?view=all")
    assert page.locator(".article-item:visible").count() == len(articles)
    assert not errors, errors
    context.close()
    print("Chromium early category, archive-article-archive, and Back/Forward passed")


def check_submission_and_preview_parity(browser, base):
    # Compare published demo article against live submission preview
    demo_source = (ROOT / "content/demo/demo-postgraduate.md").read_text(encoding="utf-8")
    demo_body = demo_source.split("---", 2)[2].strip()
    context = browser.new_context(reduced_motion="reduce")
    page = context.new_page()
    page.goto(base + PREFIX + "/articles/demo-postgraduate.html", wait_until="networkidle")
    expected = {
        "title": page.locator(".article-page > h1").inner_text(),
        "byline": page.locator(".article-page > .article-byline").inner_text(),
        "headings": page.locator(".article-body h1, .article-body h2, .article-body h3").all_inner_texts(),
        "toc": page.locator(".article-toc a").all_inner_texts(),
    }

    page.route("**/assets/js/submission-config.js*", lambda route: route.fulfill(
        content_type="application/javascript",
        body="window.UEM_SUBMISSION_CONFIG={enabled:false};",
    ))
    page.goto(base + PREFIX + "/submit.html", wait_until="networkidle")
    page.wait_for_selector("#body")

    # Field validation & demo sample loading
    page.locator("#year").fill("abcd")
    assert not page.locator("#year").evaluate("el => el.checkValidity()")
    page.locator(".demo-actions button").filter(has_text="载入示例").click()
    page.wait_for_function("document.querySelector('#body').value.startsWith('## ')")
    assert page.locator("#body").is_visible()

    # Parity with published article + blockquote & XSS neutralization
    page.locator("#category").select_option("kaoyan")
    page.locator("#author").fill("林同学")
    page.locator("#year").fill("2026")
    page.locator("#college").fill("某学院")
    page.locator("#major").fill("某专业")
    page.locator("#destination").fill("某理工类高校")
    page.locator("#program").fill("安全工程相关专业")
    page.locator("#body").fill(demo_body)
    page.locator("#preview-button").click()
    assert page.locator("#preview").is_visible()
    assert page.locator("#preview-text > h1").inner_text() == expected["title"]
    assert page.locator("#preview-text > .article-byline").inner_text() == expected["byline"]
    assert page.locator("#preview-text .article-body h1, #preview-text .article-body h2, #preview-text .article-body h3").all_inner_texts() == expected["headings"]
    assert page.locator("#preview-text .article-toc a").all_inner_texts() == expected["toc"]

    page.locator("#body").fill("> 引用测试\n\n<script>window.__unsafe = true</script>")
    page.locator("#preview-button").click()
    assert page.locator("#preview-text .article-body blockquote").inner_text() == "引用测试"
    assert not page.evaluate("Boolean(window.__unsafe)")
    assert page.locator("#submit-button").is_disabled()

    # Draft persistence excludes contact field
    page.locator("#contact").fill("do-not-save@example.invalid")
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#body")
    assert page.locator("#author").input_value() == "林同学"
    assert page.locator("#contact").input_value() == ""
    context.close()

    # Mocked public submission flow
    context = browser.new_context()
    page = context.new_page()
    submissions = []
    endpoint = "https://worker.example/submit"
    page.route("**/assets/js/submission-config.js*", lambda route: route.fulfill(
        content_type="application/javascript",
        body=f"window.UEM_SUBMISSION_CONFIG={{enabled:true,apiEndpoint:'{endpoint}',turnstileSiteKey:'test-site-key'}};",
    ))
    page.route("https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit", lambda route: route.fulfill(
        content_type="application/javascript",
        body="window.turnstile={render:(_,o)=>{setTimeout(()=>o.callback(),0);return 'w';},getResponse:()=>'test-token',reset:()=>{}};",
    ))
    def accept(route):
        submissions.append(route.request.post_data_json)
        route.fulfill(
            status=201, content_type="application/json",
            headers={"Access-Control-Allow-Origin": base},
            body=json.dumps({"ok": True, "issueUrl": "https://github.com/UEM-Feiyue/UEM-Feiyue/issues/57"}),
        )
    page.route(endpoint, accept)
    page.goto(base + "/submit.html", wait_until="networkidle")
    page.wait_for_selector("#body")
    page.locator("#category").select_option("career")
    page.locator("#author").fill("测试同学")
    page.locator("#year").fill("2026")
    page.locator("#college").fill("某学院")
    page.locator("#major").fill("某专业")
    page.locator("#destination").fill("某公司")
    page.locator("#body").fill("## 完整经历\n\n测试内容")
    page.wait_for_function("!document.querySelector('#submit-button').disabled", timeout=10000)
    page.locator("#submit-button").click()
    page.get_by_text("查看投稿记录").wait_for()
    assert page.locator("#submission-status").get_attribute("data-state") == "success"
    assert len(submissions) == 1 and submissions[0]["turnstileToken"] == "test-token"
    assert page.locator("#author").input_value() == ""
    context.close()

    # Local preview server disables Turnstile on localhost
    preview_server = ThreadingHTTPServer(("127.0.0.1", 0), partial(PreviewHandler, directory=str(ROOT / "_site")))
    preview_worker = Thread(target=preview_server.serve_forever, daemon=True)
    preview_worker.start()
    try:
        context = browser.new_context()
        page = context.new_page()
        cf_requests = []
        page.on("request", lambda req: cf_requests.append(req.url) if "challenges.cloudflare.com" in req.url else None)
        page.goto(f"http://127.0.0.1:{preview_server.server_port}/submit.html", wait_until="networkidle")
        page.locator("#body").wait_for()
        assert page.locator("#submit-button").is_disabled()
        assert cf_requests == []
        context.close()
    finally:
        preview_server.shutdown()
        preview_worker.join()
        preview_server.server_close()
    print("Chromium submission and preview parity passed")


def check_webkit_mobile_navigation(playwright, base):
    browser = playwright.webkit.launch()
    try:
        for width, theme in ((320, "light"), (390, "dark")):
            context = browser.new_context(
                viewport={"width": width, "height": 780},
                device_scale_factor=3, is_mobile=True, has_touch=True,
                reduced_motion="no-preference",
            )
            context.add_init_script(f"localStorage.setItem('uem-theme', '{theme}')")
            page = context.new_page()
            page.route("**/assets/js/submission-config.js*", lambda route: route.fulfill(
                content_type="application/javascript",
                body="window.UEM_SUBMISSION_CONFIG={enabled:false};",
            ))
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + PREFIX + "/", wait_until="networkidle")
            assert page.locator(".topbar").is_visible()
            assert page.locator(".mobile-brand-logo").is_visible()
            assert page.locator(".menu-button").is_visible()

            page.evaluate("window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'})")
            page.wait_for_function("scrollY > 100")
            page.locator(".mobile-brand").click()
            page.wait_for_function("scrollY <= 2")

            page.locator("#menu-toggle").click()
            assert page.locator("#sidebar").is_visible()
            assert page.locator("#menu-toggle").get_attribute("aria-expanded") == "true"

            page.evaluate("""() => {
                document.addEventListener('click', event => {
                    if (!event.target.closest('#category-nav a.nav-contribute')) return;
                    const menu = document.querySelector('#sidebar');
                    const shell = document.querySelector('.shell');
                    sessionStorage.setItem('outgoing-menu-state', JSON.stringify({
                        reset: shell.classList.contains('nav-reset'),
                        open: shell.classList.contains('menu-open'),
                        inert: menu.inert,
                        expanded: document.querySelector('#menu-toggle').getAttribute('aria-expanded'),
                        transition: getComputedStyle(menu).transitionDuration
                    }));
                });
            }""")
            page.locator("#category-nav a.nav-contribute").click()
            page.wait_for_url("**/submit.html")
            outgoing = page.evaluate("() => JSON.parse(sessionStorage.getItem('outgoing-menu-state'))")
            assert outgoing == {"reset": True, "open": False, "inert": True, "expanded": "false", "transition": "0s"}, outgoing
            assert page.locator("#menu-toggle").get_attribute("aria-expanded") == "false"
            assert page.locator("#sidebar").evaluate("el => el.inert")
            page.go_back(wait_until="networkidle")
            assert page.locator("#menu-toggle").get_attribute("aria-expanded") == "false"
            assert not errors, errors
            context.close()
            print(f"WebKit mobile navigation passed: {width}px, {theme}")
    finally:
        browser.close()


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(ROOT / "_site")))
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}"
    articles = json.loads((ROOT / "_site/data/articles.json").read_text(encoding="utf-8"))
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                check_routes_and_metadata(browser, base, articles)
                check_reading_filtering_and_search(browser, base, articles)
                check_navigation_and_early_category(browser, base, articles)
                check_no_js_fallback(browser, base, articles)
                check_submission_and_preview_parity(browser, base)
            finally:
                browser.close()
            check_webkit_mobile_navigation(playwright, base)
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


if __name__ == "__main__":
    main()
