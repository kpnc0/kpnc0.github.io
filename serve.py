#!/usr/bin/env python3
"""Local Python preview server and static builder for the kpnc0 Jekyll blog.

Renders _config.yml, _includes/, _layouts/, _posts/, pages, and static assets
without requiring Ruby or Jekyll locally.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from email.utils import format_datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import html
import mimetypes
from pathlib import Path
import re
import shutil
import sys
from typing import Any
import urllib.parse

import markdown
import yaml


ROOT = Path(__file__).resolve().parent
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)
POST_FILENAME_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-(.+)\.(md|markdown|html)$")


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split optional YAML frontmatter from document body."""
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    meta = yaml.safe_load(match.group(1)) or {}
    return meta, match.group(2)


def parse_date(value: Any, fallback: datetime) -> datetime:
    """Parse a post date from frontmatter or filename fallback."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "day"):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, str):
        cleaned = value.strip()
        for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M %z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(cleaned, fmt)
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return fallback


def render_markdown(text: str) -> str:
    """Render Markdown to HTML with GFM-friendly extensions and heading IDs."""
    return markdown.markdown(
        text,
        extensions=["extra", "toc", "sane_lists"],
    )


def strip_html_tags(text: str) -> str:
    """Remove HTML tags and collapse whitespace for excerpts."""
    plain = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(re.sub(r"\s+", " ", plain)).strip()


def resolve_expr(expr: str, ctx: dict[str, Any]) -> Any:
    """Resolve a dotted variable path such as `page.title` or a string literal."""
    expr = expr.strip()
    if (expr.startswith('"') and expr.endswith('"')) or (expr.startswith("'") and expr.endswith("'")):
        return expr[1:-1]
    parts = expr.split(".")
    cur: Any = ctx
    for part in parts:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def apply_filter(value: Any, filter_expr: str, ctx: dict[str, Any]) -> Any:
    """Apply common Jekyll Liquid filters to a value."""
    name, _, arg_raw = filter_expr.partition(":")
    name = name.strip()
    arg = arg_raw.strip()

    if name == "prepend":
        prefix = resolve_expr(arg, ctx)
        return f"{'' if prefix is None else prefix}{'' if value is None else value}"
    if name == "replace":
        m = re.match(r"""^(['"])(.*?)\1\s*,\s*(['"])(.*?)\3$""", arg)
        if m and value is not None:
            return str(value).replace(m.group(2), m.group(4))
        return value
    if name == "date":
        fmt = resolve_expr(arg, ctx)
        if isinstance(value, datetime) and isinstance(fmt, str):
            # Support GNU %-d syntax on Linux
            return value.strftime(fmt)
        return value
    if name == "date_to_xmlschema":
        if isinstance(value, datetime):
            return value.isoformat()
        return value
    if name == "date_to_rfc822":
        if isinstance(value, datetime):
            return format_datetime(value)
        return value
    if name == "strip_html":
        return strip_html_tags(str(value or ""))
    if name == "strip_newlines":
        return re.sub(r"[\r\n]+", " ", str(value or "")).strip()
    if name == "truncate":
        limit = int(arg) if arg.isdigit() else 160
        s = str(value or "")
        return s if len(s) <= limit else s[: max(0, limit - 3)] + "..."
    if name == "truncatewords":
        limit = int(arg) if arg.isdigit() else 30
        words = str(value or "").split()
        return " ".join(words) if len(words) <= limit else " ".join(words[:limit]) + "..."
    if name == "xml_escape":
        return html.escape(str(value or ""), quote=True)
    return value


def eval_condition(cond: str, ctx: dict[str, Any]) -> bool:
    """Evaluate simple Liquid boolean conditions (`a`, `a and b`, `a != false`)."""
    clauses = [c.strip() for c in re.split(r"\s+and\s+", cond.strip())]
    for clause in clauses:
        if "!=" in clause:
            left, right = [x.strip() for x in clause.split("!=", 1)]
            lval = resolve_expr(left, ctx)
            if right == "false":
                if lval is False:
                    return False
            elif right == "true":
                if lval is True:
                    return False
            elif lval == resolve_expr(right, ctx):
                return False
        elif "==" in clause:
            left, right = [x.strip() for x in clause.split("==", 1)]
            if resolve_expr(left, ctx) != resolve_expr(right, ctx):
                return False
        else:
            val = resolve_expr(clause, ctx)
            if not val:
                return False
    return True


def find_matching_end(template: str, start: int, open_kw: str, close_kw: str) -> tuple[int, int]:
    """Find matching closing tag index accounting for nested blocks."""
    depth = 1
    pos = start
    tag_re = re.compile(r"\{%\s*(\w+)\b[^%]*%\}")
    while True:
        m = tag_re.search(template, pos)
        if not m:
            raise ValueError(f"Unclosed {{% {open_kw} %}} tag")
        kw = m.group(1)
        if kw == open_kw:
            depth += 1
        elif kw == close_kw:
            depth -= 1
            if depth == 0:
                return m.start(), m.end()
        pos = m.end()


def split_top_level_else(body: str) -> tuple[str, str | None]:
    """Split an if-block body on its top-level `{% else %}` if present."""
    depth = 0
    pos = 0
    tag_re = re.compile(r"\{%\s*(\w+)\b[^%]*%\}")
    while True:
        m = tag_re.search(body, pos)
        if not m:
            return body, None
        kw = m.group(1)
        if kw == "if":
            depth += 1
        elif kw == "endif":
            depth -= 1
        elif kw == "else" and depth == 0:
            return body[: m.start()], body[m.end() :]
        pos = m.end()


def render_liquid(template: str, ctx: dict[str, Any], includes: dict[str, str]) -> str:
    """Render a minimal Liquid template subset supporting includes, loops, conditionals, and filters."""
    out: list[str] = []
    pos = 0
    token_re = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})", re.DOTALL)

    while pos < len(template):
        m = token_re.search(template, pos)
        if not m:
            out.append(template[pos:])
            break
        out.append(template[pos : m.start()])
        token = m.group(0)

        if token.startswith("{{"):
            inner = token[2:-2].strip()
            parts = [p.strip() for p in inner.split("|")]
            val = resolve_expr(parts[0], ctx)
            for filt in parts[1:]:
                val = apply_filter(val, filt, ctx)
            out.append("" if val is None else str(val))
            pos = m.end()
            continue

        tag = token[2:-2].strip()
        if tag.startswith("include "):
            inc_name = tag[len("include ") :].strip()
            inc_tmpl = includes.get(inc_name, "")
            out.append(render_liquid(inc_tmpl, ctx, includes))
            pos = m.end()
        elif tag.startswith("if "):
            cond = tag[3:].strip()
            end_start, end_end = find_matching_end(template, m.end(), "if", "endif")
            block = template[m.end() : end_start]
            if_part, else_part = split_top_level_else(block)
            chosen = if_part if eval_condition(cond, ctx) else (else_part or "")
            out.append(render_liquid(chosen, ctx, includes))
            pos = end_end
        elif tag.startswith("for "):
            for_spec = tag[4:].strip()
            end_start, end_end = find_matching_end(template, m.end(), "for", "endfor")
            block = template[m.end() : end_start]
            fm = re.match(r"^(\w+)\s+in\s+([^\s]+)(?:\s+limit:(\d+))?$", for_spec)
            if fm:
                var_name, seq_expr, limit_str = fm.groups()
                seq = resolve_expr(seq_expr, ctx) or []
                if limit_str:
                    seq = list(seq)[: int(limit_str)]
                for item in seq:
                    loop_ctx = dict(ctx)
                    loop_ctx[var_name] = item
                    out.append(render_liquid(block, loop_ctx, includes))
            pos = end_end
        else:
            pos = m.end()

    return "".join(out)


class SiteBuilder:
    """Builds the blog from source files into an in-memory map or output directory."""

    def __init__(self, root: Path = ROOT) -> None:
        self.root = root

    def _load_config(self) -> dict[str, Any]:
        cfg_path = self.root / "_config.yml"
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        cfg["baseurl"] = ""  # Serve cleanly at http://localhost:PORT/
        cfg["time"] = datetime.now(timezone.utc)
        return cfg

    def _load_dir(self, name: str) -> dict[str, str]:
        d = self.root / name
        if not d.is_dir():
            return {}
        return {p.name: p.read_text(encoding="utf-8") for p in sorted(d.iterdir()) if p.is_file()}

    def _apply_layouts(
        self,
        html_content: str,
        page_ctx: dict[str, Any],
        site_ctx: dict[str, Any],
        layouts: dict[str, str],
        includes: dict[str, str],
    ) -> str:
        rendered = html_content
        layout_name = page_ctx.get("layout")
        seen: set[str] = set()
        while layout_name and layout_name != "none" and layout_name not in seen:
            seen.add(layout_name)
            raw_layout = layouts.get(f"{layout_name}.html")
            if raw_layout is None:
                break
            l_meta, l_body = parse_frontmatter(raw_layout)
            ctx = {
                "site": site_ctx,
                "page": page_ctx,
                "content": rendered,
                "jekyll": {"version": "local-python"},
            }
            rendered = render_liquid(l_body, ctx, includes)
            layout_name = l_meta.get("layout")
        return rendered

    def _collect_posts(self) -> list[dict[str, Any]]:
        posts_dir = self.root / "_posts"
        posts: list[dict[str, Any]] = []
        if not posts_dir.is_dir():
            return posts

        for path in sorted(posts_dir.iterdir()):
            if not path.is_file():
                continue
            m = POST_FILENAME_RE.match(path.name)
            if not m:
                continue
            year, month, day, slug, ext = m.groups()
            fallback_dt = datetime(int(year), int(month), int(day), tzinfo=timezone.utc)
            meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
            dt = parse_date(meta.get("date"), fallback_dt)
            body_html = render_markdown(body) if ext in ("md", "markdown") else body
            if meta.get("excerpt"):
                excerpt = str(meta["excerpt"])
            else:
                first_block = body.strip().split("\n\n", 1)[0]
                excerpt = render_markdown(first_block) if ext in ("md", "markdown") else first_block
            url = f"/{year}/{month}/{day}/{slug}/"
            post = {
                "layout": meta.get("layout", "post"),
                "title": meta.get("title", slug.replace("-", " ").title()),
                "date": dt,
                "comments": meta.get("comments", True),
                "source_asset": meta.get("source_asset"),
                "tags": meta.get("tags", []),
                "categories": meta.get("categories", []),
                "url": url,
                "content": body_html,
                "excerpt": excerpt,
                "_raw_body": body_html,
            }
            posts.append(post)

        posts.sort(key=lambda p: p["date"], reverse=True)
        return posts

    def build_routes(self) -> dict[str, tuple[bytes, str]]:
        """Render all pages, posts, feeds, and static files into a route table."""
        config = self._load_config()
        includes = self._load_dir("_includes")
        layouts = self._load_dir("_layouts")
        posts = self._collect_posts()

        # Discover standalone pages with frontmatter (e.g. index.html, about.md, feed.xml)
        pages: list[dict[str, Any]] = []
        for path in sorted(self.root.iterdir()):
            if not path.is_file():
                continue
            if path.name.startswith((".", "_")) or path.name in ("serve.py", "Readme.md"):
                continue
            if path.suffix not in (".html", ".md", ".markdown", ".xml"):
                continue
            text = path.read_text(encoding="utf-8")
            meta, body = parse_frontmatter(text)
            if not meta and path.suffix != ".html":
                continue
            if path.name == "index.html":
                url = "/"
            elif path.name == "feed.xml":
                url = "/feed.xml"
            elif meta.get("permalink"):
                url = meta["permalink"]
            else:
                url = f"/{path.stem}/"

            page_entry = dict(meta)
            page_entry["url"] = url
            page_entry["_path"] = path
            page_entry["_body"] = body
            pages.append(page_entry)

        site_ctx = dict(config)
        site_ctx["posts"] = posts
        site_ctx["pages"] = pages

        routes: dict[str, tuple[bytes, str]] = {}

        # Render posts
        for post in posts:
            rendered = self._apply_layouts(post["_raw_body"], post, site_ctx, layouts, includes)
            routes[post["url"] + "index.html"] = (rendered.encode("utf-8"), "text/html; charset=utf-8")

        # Render pages
        for page in pages:
            path: Path = page["_path"]
            body = page["_body"]
            ctx = {
                "site": site_ctx,
                "page": page,
                "jekyll": {"version": "local-python"},
            }
            if path.suffix in (".md", ".markdown"):
                inner_html = render_markdown(body)
            else:
                inner_html = render_liquid(body, ctx, includes)

            rendered = self._apply_layouts(inner_html, page, site_ctx, layouts, includes)
            if page["url"] == "/":
                route_key = "/index.html"
                ctype = "text/html; charset=utf-8"
            elif page["url"].endswith("/"):
                route_key = page["url"] + "index.html"
                ctype = "text/html; charset=utf-8"
            else:
                route_key = page["url"]
                ctype = "application/xml; charset=utf-8" if path.suffix == ".xml" else "text/html; charset=utf-8"
            routes[route_key] = (rendered.encode("utf-8"), ctype)

        # Static assets and CSS
        for static_dir in ("css", "assets"):
            base = self.root / static_dir
            if not base.is_dir():
                continue
            for file_path in base.rglob("*"):
                if not file_path.is_file():
                    continue
                rel = "/" + file_path.relative_to(self.root).as_posix()
                ctype, _ = mimetypes.guess_type(file_path.name)
                if file_path.suffix == ".md":
                    ctype = "text/markdown; charset=utf-8"
                elif ctype is None:
                    ctype = "application/octet-stream"
                elif ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
                    ctype = f"{ctype}; charset=utf-8"
                routes[rel] = (file_path.read_bytes(), ctype)

        return routes

    def write_site(self, out_dir: Path) -> int:
        """Write rendered site files into out_dir (for verification/inspection)."""
        if out_dir.exists():
            shutil.rmtree(out_dir)
        routes = self.build_routes()
        for route, (data, _) in routes.items():
            target = out_dir / route.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return len(routes)


class BlogRequestHandler(SimpleHTTPRequestHandler):
    """Serves dynamically re-rendered routes so edits appear on refresh."""

    def __init__(self, *args: Any, builder: SiteBuilder, **kwargs: Any) -> None:
        self.builder = builder
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        req_path = urllib.parse.unquote(parsed.path)
        routes = self.builder.build_routes()

        candidates = [req_path]
        if req_path.endswith("/"):
            candidates.append(req_path + "index.html")
        else:
            candidates.append(req_path + "/index.html")

        for key in candidates:
            if key in routes:
                payload, ctype = routes[key]
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)
                return

        self.send_error(404, f"Not found: {req_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Local preview server for kpnc0 blog")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=4000, help="Port to bind (default: 4000)")
    parser.add_argument("--build", action="store_true", help="Build static output into _site/ and exit")
    args = parser.parse_args()

    builder = SiteBuilder(ROOT)
    if args.build:
        count = builder.write_site(ROOT / "_site")
        print(f"Built {count} files into {ROOT / '_site'}")
        return 0

    handler = partial(BlogRequestHandler, builder=builder)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"Serving kpnc0 blog at http://{args.host}:{args.port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
