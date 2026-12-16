#!/usr/bin/env python3
"""Generate static article pages and a search index from Markdown content."""
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "content"
OUTPUT = ROOT / "articles"
INDEX = ROOT / "data" / "articles.json"
SOURCE_FILES = ("index.html", "submit.html", "community.html")
SOURCE_DIRS = ("content", "data")


def load_schema():
    return json.loads((ROOT / "data" / "schema.json").read_text(encoding="utf-8"))


def display_year(value, schema=None):
    schema = schema or load_schema()
    year_suffix = next(field.get("suffix", "") for field in schema["fields"] if field["name"] == "year")
    value = str(value).strip()
    return value + (" " + year_suffix if re.fullmatch(r"[0-9]{4}", value) else "")


def parse(path, schema=None):
    import yaml
    schema = schema or load_schema()
    categories = {item["id"]: item["label"] for item in schema["categories"]}
    source = path.read_text(encoding="utf-8")
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", source, re.S)
    if not match:
        raise ValueError(f"{path}: missing YAML frontmatter")
    meta = yaml.safe_load(match.group(1))
    if not isinstance(meta, dict):
        raise ValueError(f"{path}: invalid metadata")
    body = match.group(2).strip()
    if meta.get("category") not in categories:
        raise ValueError(f"{path}: unknown category {meta.get('category')}")
    values = dict(meta, body=body)
    for field in schema["fields"]:
        name = field["name"]
        value = values.get(name, "")
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise ValueError(f"{path}: invalid {name}")
        value = str(value).strip()
        if field.get("required") and not value:
            raise ValueError(f"{path}: missing {name}")
        if field.get("maxLength") and len(value) > field["maxLength"]:
            raise ValueError(f"{path}: {name} exceeds maximum length")
        if value and field.get("pattern") and not re.fullmatch(field["pattern"], value):
            raise ValueError(f"{path}: invalid {name}")
    meta["year"] = str(meta["year"]).strip()
    if path.stem == "README":
        raise ValueError("README cannot be an article")
    return meta, body


def display_title(meta):
    """One title convention shared by archive cards and article pages."""
    title = str(meta.get("destination") or "").strip()
    program = str(meta.get("program") or "").strip()
    return title + (" · " + program if program else "")


def shared_chrome(source, page, prefix="./", category=None, schema=None):
    """Reuse the homepage's navigation/header/footer without a separate UI framework."""
    schema = schema or load_schema()
    home = (ROOT / "index.html").read_text(encoding="utf-8")
    icon_pattern = r'<link rel="(?:icon|apple-touch-icon|manifest)"[^>]*>'
    icons = '\n'.join(re.findall(icon_pattern, home))
    source = re.sub(icon_pattern + r'\s*', '', source)
    source = source.replace('</head>', icons + '\n</head>', 1)
    sidebar = re.search(r'<aside class="sidebar".*?</aside>', home, re.S)[0]
    links = [f'<a href="{prefix}" data-view="home">首页</a>',
             f'<a href="{prefix}?view=all" data-category="all">全部经历</a>']
    for item in schema["categories"]:
        selected = ' aria-current="page"' if category == item["id"] else ''
        links.append(f'<a href="{prefix}?category={quote(item["id"])}" data-category="{html.escape(item["id"], quote=True)}" data-category-label="{html.escape(item["label"], quote=True)}" data-category-description="{html.escape(item["description"], quote=True)}"{selected}>{html.escape(item["label"])}</a>')
    links.append(f'<a href="{prefix}submit.html" class="nav-contribute"' + (' aria-current="page"' if page == "submit" else '') + '>投稿分享 <span class="link-arrow" aria-hidden="true"></span></a>')
    links.append(f'<a href="{prefix}community.html" class="nav-community"' + (' aria-current="page"' if page == "community" else '') + '>共建与联系 <span class="link-arrow" aria-hidden="true"></span></a>')
    sidebar = re.sub(r'(<nav class="nav"[^>]*>).*?(</nav>)', lambda m: m[1] + ''.join(links) + m[2], sidebar, flags=re.S)
    header = re.search(r'<header class="topbar"[^>]*>.*?</header>', home, re.S)[0]
    footer = re.search(r'<footer class="site-footer".*?</footer>', home, re.S)[0]
    footer_links = f'<a href="{prefix}?view=all">全部经历</a>' + ''.join(
        f'<a href="{prefix}?category={quote(item["id"])}">{html.escape(item["label"])}</a>' for item in schema["categories"])
    footer_links += f'<a href="{prefix}submit.html">投稿分享</a><a href="{prefix}community.html">共建与联系</a>'
    footer = re.sub(r'(<nav class="footer-links"[^>]*>).*?(</nav>)', lambda m: m[1] + footer_links + m[2], footer, flags=re.S)
    footer = footer.replace('class="footer-copyright" href="./community.html"', f'class="footer-copyright" href="{prefix}community.html"')
    for pattern, fragment in ((r'<aside class="sidebar".*?</aside>', sidebar),
                              (r'<header class="topbar"[^>]*>.*?</header>', header),
                              (r'<footer class="site-footer".*?</footer>', footer)):
        source = re.sub(pattern, lambda _: fragment, source, count=1, flags=re.S)
    source = re.sub(r'((?:src|href)=")(?:(?:\./)?assets/)', lambda m: m[1] + prefix + 'assets/', source)
    if prefix != "./":
        source = source.replace('href="./"', f'href="{prefix}"')
    if page != "index":
        source = source.replace('class="page is-home"', 'class="page"')
    return source


def render(meta, body, url, schema=None):
    from scripts.markdown_render import render_markdown
    schema = schema or load_schema()
    categories = {item["id"]: item["label"] for item in schema["categories"]}
    clean = render_markdown(body)
    byline = " · ".join(html.escape(display_year(meta[k], schema) if k == "year" else str(meta[k])) for k in ("author", "year", "college", "major") if meta.get(k))
    headings = re.findall(r'<h([23]) id="([^"]+)">(.+?)</h[23]>', clean)
    toc = '<details class="article-toc"><summary>本页目录</summary><div class="article-toc-panel"><div class="article-toc-clip"><ul>' + ''.join(f'<li class="toc-depth-{level}"><a href="#{html.escape(anchor, quote=True)}">{text}</a></li>' for level, anchor, text in headings) + '</ul></div></div></details>' if len(headings) >= 2 else ''
    demo = '<span class="demo-badge">演示</span>' if meta.get('demo') is True else ''
    contact = f'<aside class="article-contact"><strong>联系作者</strong><p>{html.escape(str(meta["contact"]))}</p></aside>' if meta.get("contact") else ""
    source = shared_chrome((ROOT / "index.html").read_text(encoding="utf-8"), "article", "../", meta["category"], schema)
    source = source.replace("<body data-pagefind-ignore>", "<body>", 1)
    title = html.escape(display_title(meta))
    source = re.sub(r'<title>.*?</title>', lambda _: f'<title>{title} · UEM Feiyue</title>', source, count=1, flags=re.S)
    description = html.escape(str(meta.get("excerpt") or display_title(meta)), quote=True)
    source = re.sub(r'<meta name="description"[^>]*>', lambda _: f'<meta name="description" content="{description}">', source, count=1)
    content = f'<article class="article-page"><a class="article-back" href="../?category={quote(str(meta["category"]))}"><span class="link-arrow link-arrow-left" aria-hidden="true"></span> 返回{html.escape(categories[meta["category"]])}</a><h1 data-pagefind-meta="title">{title}</h1>{demo}<p class="article-byline" data-pagefind-meta="byline">{byline}</p>{toc}<div class="article-body" data-pagefind-body>{clean}</div>{contact}</article>'
    return re.sub(r'(<main[^>]*>).*?(</main>)', lambda m: m[1] + content + m[2], source, count=1, flags=re.S)


def render_home(entries, schema=None):
    source = shared_chrome((ROOT / "index.html").read_text(encoding="utf-8"), "index", schema=schema)
    cards = []
    for entry in entries:
        badge = '<span class="demo-badge">演示</span>' if entry["demo"] else ''
        esc = lambda value: html.escape(str(value), quote=True)
        label = ' · '.join(filter(None, (entry["year"] + ' 届', entry["college"], entry["major"])))
        cards.append(f'<article class="article-item" data-category="{esc(entry["category"])}" data-year="{esc(entry["year"])}" data-demo="{str(entry["demo"]).lower()}">{badge}<h3><a href="./{esc(entry["url"])}">{esc(entry["author"])} — {esc(entry["title"])}</a></h3><p class="article-meta">{esc(label)}</p><a class="article-more" href="./{esc(entry["url"])}">阅读全文<span class="link-arrow"></span></a></article>')
    source = re.sub(r'(<div id="articles"[^>]*>).*?(</div>)', lambda m: m[1] + ''.join(cards) + m[2], source, count=1, flags=re.S)
    years = ''.join(f'<option value="{html.escape(year, quote=True)}">{html.escape(year)}</option>' for year in sorted({entry["year"] for entry in entries}, reverse=True))
    source = re.sub(r'(<select\b[^>]*\bid="year-filter"[^>]*>).*?(</select>)', lambda m: m[1] + '<option value="all">全部届次</option>' + years + m[2], source, count=1, flags=re.S)
    count = f'{len(entries)} 篇经历' + (' · 含演示内容' if any(entry["demo"] for entry in entries) else '')
    return re.sub(r'(<p id="results-count"[^>]*>).*?(</p>)', lambda m: m[1] + count + m[2], source, count=1, flags=re.S)



def main():
    schema = load_schema()
    paths = sorted(CONTENT.rglob("*.md"))
    entries = []
    pages = {}
    for path in paths:
        if path.name == "README.md":
            continue
        meta, body = parse(path, schema)
        slug = path.stem
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
            raise ValueError(f"{path}: filename must be lowercase ascii slug")
        filename = slug + ".html"
        if filename in pages:
            raise ValueError(f"duplicate article slug: {slug}")
        url = "articles/" + filename
        pages[filename] = render(meta, body, url, schema)
        entries.append({
            "demo": meta.get("demo") is True,
            "title": display_title(meta),
            "category": meta["category"],
            "author": str(meta["author"]),
            "year": str(meta["year"]),
            "college": str(meta.get("college", "")),
            "major": str(meta.get("major", "")),
            "program": str(meta.get("program", "")),
            "destination": str(meta.get("destination", "")),
            "excerpt": str(meta.get("excerpt") or re.sub(r"\s+", " ", re.sub(r"[#*_`]", "", body))[:150]),
            "tags": meta.get("tags", []),
            "url": url,
        })
    OUTPUT.mkdir(exist_ok=True)
    for old in OUTPUT.glob("*.html"):
        if old.name not in pages:
            old.unlink()
    for name, page in pages.items():
        (OUTPUT / name).write_text(page, encoding="utf-8")
    INDEX.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ROOT / "index.html").write_text(render_home(entries, schema), encoding="utf-8")
    submission = (ROOT / "submit.html").read_text(encoding="utf-8")
    (ROOT / "submit.html").write_text(shared_chrome(submission, "submit", schema=schema), encoding="utf-8")
    community = (ROOT / "community.html").read_text(encoding="utf-8")
    (ROOT / "community.html").write_text(shared_chrome(community, "community", schema=schema), encoding="utf-8")
    print(f"Generated {len(entries)} articles")


def version_assets(source: str, root: Path) -> str:
    """Content-address local CSS/JavaScript URLs without changing published routes."""
    def replace(match):
        digest = hashlib.sha256((root / match[3]).read_bytes()).hexdigest()[:12]
        return f'{match[1]}="{match[2]}?v={digest}"'

    return re.sub(r'(href|src)="((?:\.\./|\./|/)?(assets/(?:css|js)/[^"?#]+))(?:\?[^"\s]*)?"',
                  replace, source)


def build(root, destination, options):
    """Build sanitized Markdown articles, metadata, and Pagefind index into destination."""
    candidate = destination.parent / "source"
    candidate.mkdir()
    for name in ("assets", "content", "data", "scripts"):
        shutil.copytree(root / name, candidate / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in SOURCE_FILES:
        shutil.copy2(root / name, candidate / name)
    result = subprocess.run([sys.executable, "-m", "scripts.build"],
                            cwd=candidate, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        sys.stderr.write(result.stdout + result.stderr)
        raise subprocess.CalledProcessError(result.returncode, "build.py")
    destination.mkdir()
    for name in SOURCE_FILES:
        shutil.copy2(candidate / name, destination / name)
    for name in ("assets", "articles"):
        shutil.move(str(candidate / name), str(destination / name))
    public_data = destination / "data"
    public_data.mkdir()
    for name in ("schema.json", "articles.json", "demo-submission.md"):
        shutil.copy2(candidate / "data" / name, public_data / name)
    shutil.copy2(root / "PUBLISHED_README.md", destination / "README.md")
    from scripts.site_metadata import generate, verify_metadata
    generate(destination)
    verify_metadata(destination)
    search = subprocess.run(
        [sys.executable, "-m", "pagefind", "--site", str(destination), "--force-language", "zh"],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
    )
    if search.returncode:
        sys.stderr.write(search.stdout + search.stderr)
        raise subprocess.CalledProcessError(search.returncode, "pagefind")
    if not (destination / "pagefind" / "pagefind.js").is_file():
        raise ValueError("Pagefind did not generate a usable index")
    return ([result.stdout.strip()], [])


if __name__ == "__main__":
    main()
