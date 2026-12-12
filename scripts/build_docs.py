"""Render docs/API.md into static/docs.html. run it after editing the markdown:

    .venv/bin/python scripts/build_docs.py
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "API.md"
TARGET = ROOT / "static" / "docs.html"
SITE = "https://wrapped.devmatei.com"

PAGE = """<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>API docs | Make a Wrapped</title>
    <meta name="description" content="Docs for the Make a Wrapped API: render wrapped posters from ListenBrainz, Last.fm, Libre.fm, Sonosphere or your own stats. No API key. JavaScript and Python clients.">
    <meta name="robots" content="index, follow">
    <meta name="author" content="DevMatei">
    <link rel="canonical" href="{site}/docs">
    <meta name="theme-color" content="#15121f">
    <meta name="color-scheme" content="dark">
    <script>try{{var t=localStorage.getItem('wrapped-theme');document.documentElement.dataset.theme=/^(lavender|mint|sunset)$/.test(t)?t:'lavender'}}catch(e){{document.documentElement.dataset.theme='lavender'}}</script>
    <link rel="icon" type="image/svg+xml" href="favicon-lavender.svg">
    <link rel="stylesheet" href="/fonts.css">
    <link rel="stylesheet" href="style.css">
    <script type="module" src="js/site.js"></script>
  </head>
  <body>
    <!-- built from docs/API.md by scripts/build_docs.py, edit that instead -->
    <header class="topline">
      <a href="/">make a wrapped</a> <span aria-hidden="true">/</span> <a href="/developers">developers</a> <span aria-hidden="true">/</span> <span aria-current="page">docs</span>
    </header>
    <div class="page docs-page">
      <nav class="docs-nav" aria-label="on this page">
        <p class="docs-nav__title">on this page</p>
        <ul>
{nav}
        </ul>
        <p class="docs-nav__links">
          <a href="/developers">try it live</a>
          <a href="/api/v1/openapi.json">openapi.json</a>
          <a href="/llms.txt">llms.txt</a>
          <a href="https://github.com/DevMatei/make-a-wrapped/blob/main/docs/API.md" target="_blank" rel="noopener noreferrer">edit on github</a>
        </p>
      </nav>
      <main class="docs-body">
{body}
      </main>
    </div>
    <footer class="site-footer">
      <p>made by <a href="https://devmatei.com" target="_blank" rel="noopener noreferrer author">matei</a>, agpl on <a href="https://github.com/DevMatei/make-a-wrapped" target="_blank" rel="noopener noreferrer">github</a>, questions on <a href="https://discord.gg/ucFGpJdznF" target="_blank" rel="noopener noreferrer">discord</a>. <a href="/privacy">privacy</a>.</p>
    </footer>
  </body>
</html>
"""


def slugify(text: str) -> str:
    """github style anchors, so links in the markdown keep working"""
    text = re.sub(r"[^\w\s-]", "", text.strip().lower())
    return re.sub(r"\s", "-", text)


def render(markdown: str) -> str:
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = md.parse(markdown)
    nav = []
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            title = tokens[index + 1].content
            anchor = slugify(title)
            token.attrSet("id", anchor)
            if token.tag in ("h2", "h3"):
                nav.append((token.tag, anchor, title))
        if token.type == "inline" and token.content.startswith("**contents:**"):
            tokens[index - 1].attrSet("hidden", "")
        if token.type == "link_open":
            href = token.attrGet("href") or ""
            if href.startswith(SITE + "/"):
                token.attrSet("href", href[len(SITE):])
            elif href.startswith("http"):
                token.attrSet("target", "_blank")
                token.attrSet("rel", "noopener noreferrer")
        if token.type == "table_open":
            token.attrSet("class", "docs-table")
    body = md.renderer.render(tokens, md.options, {})
    body = re.sub(r"<thead>\s*<tr>\s*(?:<th></th>\s*)+</tr>\s*</thead>\s*", "", body)
    body = re.sub(r"<table", '<div class="docs-table-wrap"><table', body)
    body = body.replace("</table>", "</table></div>")
    nav_items = "\n".join(
        f'          <li class="docs-nav__{tag}"><a href="#{anchor}">{html.escape(title)}</a></li>'
        for tag, anchor, title in nav
    )
    return PAGE.format(site=SITE, nav=nav_items, body=body)


def main() -> int:
    page = render(SOURCE.read_text(encoding="utf-8"))
    if "--check" in sys.argv:
        if TARGET.read_text(encoding="utf-8") != page:
            print("static/docs.html is out of date, run scripts/build_docs.py")
            return 1
        return 0
    TARGET.write_text(page, encoding="utf-8")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
