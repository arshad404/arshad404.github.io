#!/usr/bin/env python3
"""Static portfolio blog builder.

Scans blog/*.md, renders standalone HTML pages (blog/<slug>.html), builds the
filterable archive (blog/index.html), writes blog/posts.json, and updates the
homepage blog list in index.html between BLOG_LIST_START/END markers.
"""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
BLOG_DIR = ROOT / "blog"
INDEX_HTML = ROOT / "index.html"

BLOG_START_MARKER = "<!-- BLOG_LIST_START -->"
BLOG_END_MARKER = "<!-- BLOG_LIST_END -->"


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    """Extract optional YAML-style frontmatter block from markdown text."""
    lines = raw.splitlines()
    if len(lines) >= 3 and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                meta: dict[str, str] = {}
                for line in lines[1:i]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
                return meta, "\n".join(lines[i + 1 :]).lstrip("\n")
    return {}, raw


def git_date_for_file(path: Path) -> str | None:
    """Return the commit date (YYYY-MM-DD) for a tracked file if available."""
    try:
        out = subprocess.check_output(
            ["git", "log", "-1", "--format=%cs", "--", str(path)],
            cwd=ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or None
    except Exception:
        return None


def resolve_date(path: Path, meta: dict[str, str]) -> datetime:
    """Resolve publication datetime from frontmatter, filename prefix, git, or mtime."""
    for key in ("date", "published"):
        val = meta.get(key)
        if val:
            cleaned = val.replace("Z", "+00:00")
            try:
                dt = datetime.fromisoformat(cleaned)
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
            for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
                try:
                    return datetime.strptime(val[:10], fmt).replace(tzinfo=timezone.utc)
                except ValueError:
                    pass

    m = re.match(r"^(\d{4}-\d{2}-\d{2})[-_]", path.stem)
    if m:
        return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)

    git_d = git_date_for_file(path)
    if git_d:
        return datetime.strptime(git_d, "%Y-%m-%d").replace(tzinfo=timezone.utc)

    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def extract_title_tags_excerpt(
    path: Path, meta: dict[str, str], body: str
) -> tuple[str, list[str], str, str]:
    """Derive post title, tags, excerpt, and body without duplicate top H1/tag line."""
    lines = body.splitlines()
    title = meta.get("title", "").strip()
    consumed: set[int] = set()

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# ") and not title:
            title = stripped[2:].strip()
            consumed.add(idx)
            break
        break

    if not title:
        title = path.stem.replace("-", " ").replace("_", " ").title()

    tags: list[str] = []
    if meta.get("tags"):
        raw_tags = meta["tags"].strip("[]")
        tags = [t.strip().lstrip("#").lower() for t in re.split(r"[,\s]+", raw_tags) if t.strip()]

    # Capture a standalone `#tag1 #tag2` line near the top if present
    for idx, line in enumerate(lines[:8]):
        if idx in consumed:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if re.fullmatch(r"(#[a-zA-Z0-9_-]+\s*)+", stripped):
            found = [t.lstrip("#").lower() for t in re.findall(r"#[a-zA-Z0-9_-]+", stripped)]
            for t in found:
                if t not in tags:
                    tags.append(t)
            consumed.add(idx)
            break
        if not stripped.startswith("#"):
            break

    cleaned_lines = [l for i, l in enumerate(lines) if i not in consumed]
    cleaned_body = "\n".join(cleaned_lines).strip()

    excerpt = meta.get("summary", "").strip() or meta.get("description", "").strip()
    if not excerpt:
        for para in re.split(r"\n\s*\n", cleaned_body):
            p = para.strip()
            if not p or p.startswith(("#", "```", ">", "---", "|", "- ", "* ")):
                continue
            plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", p)
            plain = re.sub(r"[`*_]", "", plain)
            plain = re.sub(r"\s+", " ", plain).strip()
            if len(plain) > 30:
                excerpt = plain[:155].rstrip(" ,;:") + ("…" if len(plain) > 155 else "")
                break
    return title, tags or ["engineering"], excerpt, cleaned_body


def inline_md(text: str) -> str:
    """Render inline markdown formatting (code, links, images, bold, italic)."""
    code_tokens: list[str] = []

    def stash_code(m: re.Match[str]) -> str:
        code_tokens.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"@@CODE{len(code_tokens) - 1}@@"

    s = re.sub(r"`([^`]+)`", stash_code, text)
    s = html.escape(s)
    s = re.sub(
        r"!\[([^\]]*)\]\(([^)]+)\)",
        lambda m: f'<img src="{m.group(2)}" alt="{m.group(1)}" loading="lazy" />',
        s,
    )
    s = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        lambda m: f'<a href="{m.group(2)}" target="_blank" rel="noopener">{m.group(1)}</a>'
        if m.group(2).startswith(("http://", "https://"))
        else f'<a href="{m.group(2)}">{m.group(1)}</a>',
        s,
    )
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)

    for idx, tok in enumerate(code_tokens):
        s = s.replace(f"@@CODE{idx}@@", tok)
    return s


def render_markdown(md_text: str) -> str:
    """Convert Markdown document to clean semantic HTML."""
    lines = md_text.splitlines()
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_lines))}</code></pre>")
            continue

        # Horizontal rule
        if re.fullmatch(r"[-*_]{3,}", stripped):
            out.append("<hr />")
            i += 1
            continue

        # Headings
        hm = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            out.append(f"<h{lvl}>{inline_md(hm.group(2).strip())}</h{lvl}>")
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append(f"<blockquote><p>{inline_md(' '.join(q_lines))}</p></blockquote>")
            continue

        # GFM Table
        if "|" in stripped and i + 1 < n and re.fullmatch(r"\|?[\s:|-]+\|[\s:|-]*", lines[i + 1].strip()):
            headers = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            thead = "".join(f"<th>{inline_md(h)}</th>" for h in headers)
            tbody = "".join(
                "<tr>" + "".join(f"<td>{inline_md(c)}</td>" for c in r) + "</tr>" for r in rows
            )
            out.append(f"<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>")
            continue

        # Unordered list
        if re.match(r"^[-*]\s+", stripped):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*]\s+", lines[i]):
                items.append(re.sub(r"^\s*[-*]\s+", "", lines[i]).strip())
                i += 1
            out.append("<ul>" + "".join(f"<li>{inline_md(it)}</li>" for it in items) + "</ul>")
            continue

        # Ordered list
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                items.append(re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip())
                i += 1
            out.append("<ol>" + "".join(f"<li>{inline_md(it)}</li>" for it in items) + "</ol>")
            continue

        # Paragraph
        p_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith(("```", "#", ">", "|"))
                or re.match(r"^[-*]\s+", nxt)
                or re.match(r"^\d+\.\s+", nxt)
                or re.fullmatch(r"[-*_]{3,}", nxt)
            ):
                break
            p_lines.append(nxt)
            i += 1
        out.append(f"<p>{inline_md(' '.join(p_lines))}</p>")

    return "\n".join(out)


def render_post_page(post: dict[str, Any], body_html: str) -> str:
    """Render an individual blog post HTML page."""
    tags_html = "".join(
        f'<a class="article-tag" href="./?tag={html.escape(t)}">#{html.escape(t)}</a>'
        for t in post["tags"]
    )
    medium_link = ""
    if post.get("medium_url"):
        medium_link = (
            f' · <a href="{html.escape(post["medium_url"])}" target="_blank" rel="noopener">'
            f'Originally on Medium ↗</a>'
        )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(post["title"])} — Mohammad Arshad</title>
  <meta name="description" content="{html.escape(post["excerpt"])}" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600&family=Geist+Mono:wght@400;500&family=Newsreader:opsz,wght@6..72,400;6..72,500&display=swap" />
  <link rel="stylesheet" href="../style.css" />
</head>
<body>
  <header class="site-header">
    <div class="wrap header-row">
      <a class="brand" href="../">Mohammad Arshad</a>
      <nav class="site-nav" aria-label="Primary">
        <a href="../#work">Work</a>
        <a href="../#skills">Skills</a>
        <a href="./" class="active">Blogs</a>
        <a href="../#experience">Experience</a>
      </nav>
    </div>
  </header>

  <main class="wrap">
    <article>
      <div class="article-head">
        <div class="article-meta">
          <span>{html.escape(post["date_display"])}</span>
          <span>·</span>
          <span>{post["reading_minutes"]} min read</span>
          <span>·</span>
          <span>/blog/{html.escape(post["filename"])}{medium_link}</span>
        </div>
        <h1>{html.escape(post["title"])}</h1>
        <div class="article-tags">{tags_html}</div>
      </div>

      <div class="prose">
        {body_html}
      </div>
    </article>
  </main>

  <footer class="wrap site-footer">
    <a href="./">← All blog posts</a>
    <a href="../">Back to portfolio</a>
  </footer>
</body>
</html>
"""


def render_blog_index(posts: list[dict[str, Any]]) -> str:
    """Render blog/index.html with instant tag filtering and search."""
    all_tags: list[str] = []
    for p in posts:
        for t in p["tags"]:
            if t not in all_tags:
                all_tags.append(t)

    tag_buttons = ['<button class="tag-btn active" data-tag="all">All ({})</button>'.format(len(posts))]
    for t in all_tags[:14]:
        tag_buttons.append(f'<button class="tag-btn" data-tag="{html.escape(t)}">#{html.escape(t)}</button>')

    items_html = []
    for p in posts:
        tags_attr = " ".join(p["tags"])
        items_html.append(
            f'<li data-tags="{html.escape(tags_attr)}" data-title="{html.escape(p["title"].lower())}">'
            f'<span class="blog-meta">{html.escape(p["date_short"])} · #{html.escape(p["tags"][0])}</span>'
            f'<span><a href="{html.escape(p["slug"])}.html">{html.escape(p["title"])}</a> — {html.escape(p["excerpt"])}</span>'
            f"</li>"
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Blogs — Mohammad Arshad</title>
  <meta name="description" content="Technical notes on distributed systems, JVM internals, databases, and ML architectures by Mohammad Arshad." />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600&family=Geist+Mono:wght@400;500&family=Newsreader:opsz,wght@6..72,400;6..72,500&display=swap" />
  <link rel="stylesheet" href="../style.css" />
</head>
<body>
  <header class="site-header">
    <div class="wrap header-row">
      <a class="brand" href="../">Mohammad Arshad</a>
      <nav class="site-nav" aria-label="Primary">
        <a href="../#work">Work</a>
        <a href="../#skills">Skills</a>
        <a href="./" class="active">Blogs</a>
        <a href="../#experience">Experience</a>
      </nav>
    </div>
  </header>

  <main class="wrap">
    <div class="blog-page-head">
      <h1>Blogs</h1>
      <p>Engineering notes auto-published from <code>/blog/*.md</code>.</p>
      <input class="search-input" id="blog-search" type="search" placeholder="Search posts by title or topic…" aria-label="Search blog posts" />
      <div class="blog-controls" id="tag-filters">
        {"".join(tag_buttons)}
      </div>
    </div>

    <section style="padding: 28px 0 56px;">
      <ul class="more" id="blog-archive-list">
        {"".join(items_html)}
      </ul>
    </section>
  </main>

  <footer class="wrap site-footer">
    <a href="../">← Back to portfolio</a>
    <span>{len(posts)} posts indexed from /blog/</span>
  </footer>

  <script>
    (function () {{
      const buttons = document.querySelectorAll('.tag-btn');
      const items = document.querySelectorAll('#blog-archive-list li');
      const search = document.getElementById('blog-search');
      let activeTag = new URLSearchParams(location.search).get('tag') || 'all';

      function applyFilter() {{
        const q = (search.value || '').trim().toLowerCase();
        buttons.forEach(b => b.classList.toggle('active', b.dataset.tag === activeTag));
        items.forEach(li => {{
          const tags = (li.dataset.tags || '').split(' ');
          const text = li.textContent.toLowerCase();
          const matchTag = activeTag === 'all' || tags.includes(activeTag);
          const matchQ = !q || text.includes(q);
          li.style.display = (matchTag && matchQ) ? '' : 'none';
        }});
      }}

      buttons.forEach(btn => {{
        btn.addEventListener('click', () => {{
          activeTag = btn.dataset.tag;
          applyFilter();
        }});
      }});
      search.addEventListener('input', applyFilter);
      applyFilter();
    }})();
  </script>
</body>
</html>
"""


def update_home_index(posts: list[dict[str, Any]]) -> None:
    """Inject latest blog entries into index.html between BLOG_LIST markers."""
    content = INDEX_HTML.read_text(encoding="utf-8")
    if BLOG_START_MARKER not in content or BLOG_END_MARKER not in content:
        raise RuntimeError("Missing BLOG_LIST markers in index.html")

    rows = []
    for p in posts:
        rows.append(
            f'          <li>\n'
            f'            <span class="blog-meta">{html.escape(p["date_short"])} · #{html.escape(p["tags"][0])}</span>\n'
            f'            <span><a href="blog/{html.escape(p["slug"])}.html">{html.escape(p["title"])}</a> — {html.escape(p["excerpt"])}</span>\n'
            f'          </li>'
        )
    replacement = f"{BLOG_START_MARKER}\n" + "\n".join(rows) + f"\n          {BLOG_END_MARKER}"
    updated = re.sub(
        rf"{re.escape(BLOG_START_MARKER)}.*?{re.escape(BLOG_END_MARKER)}",
        replacement,
        content,
        flags=re.S,
    )
    INDEX_HTML.write_text(updated, encoding="utf-8")


def build() -> None:
    """Build all blog pages, index, JSON manifest, and homepage links."""
    BLOG_DIR.mkdir(parents=True, exist_ok=True)
    posts: list[dict[str, Any]] = []

    md_files = sorted(p for p in BLOG_DIR.glob("*.md") if p.name.lower() != "readme.md")
    for md_path in md_files:
        raw = md_path.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(raw)
        dt = resolve_date(md_path, meta)
        title, tags, excerpt, cleaned_body = extract_title_tags_excerpt(md_path, meta, body)
        words = len(re.findall(r"\w+", cleaned_body))
        reading_minutes = max(1, round(words / 220))
        slug = re.sub(r"^\d{4}-\d{2}-\d{2}[-_]", "", md_path.stem)

        post = {
            "slug": slug,
            "filename": md_path.name,
            "title": title,
            "tags": tags,
            "excerpt": excerpt,
            "date_iso": dt.strftime("%Y-%m-%d"),
            "date_short": dt.strftime("%b %Y"),
            "date_display": dt.strftime("%b %d, %Y"),
            "reading_minutes": reading_minutes,
            "medium_url": meta.get("medium_url", ""),
        }
        posts.append((dt, post, cleaned_body))

    posts.sort(key=lambda item: (item[0], item[1]["slug"]), reverse=True)
    ordered_posts = [item[1] for item in posts]

    for _, post, cleaned_body in posts:
        body_html = render_markdown(cleaned_body)
        out_html = render_post_page(post, body_html)
        (BLOG_DIR / f"{post['slug']}.html").write_text(out_html, encoding="utf-8")

    (BLOG_DIR / "index.html").write_text(render_blog_index(ordered_posts), encoding="utf-8")
    (BLOG_DIR / "posts.json").write_text(json.dumps(ordered_posts, indent=2), encoding="utf-8")
    update_home_index(ordered_posts)
    print(f"Built {len(ordered_posts)} blog posts into {BLOG_DIR}")


if __name__ == "__main__":
    build()
