# kpnc0 blog

Personal Jekyll blog hosted on GitHub Pages at <https://kpnc0.github.io/> with a light **Kinari / Sumi / Moegi** palette (`#F8F4E9` / `#1C1C1C` / `#A7C957`).

## Preview locally (without Jekyll)

Run the included Python server from the repository root:

```bash
python3 serve.py
```

Then open <http://127.0.0.1:4000/>. Edits to `_posts/`, `index.html`, `about.md`, `_layouts/`, `_includes/`, or `css/main.css` appear immediately on browser refresh.

Options:
- `python3 serve.py --port 8080` — use a custom port
- `python3 serve.py --build` — generate static files into `_site/`

## Creating a new blog post

1. **Create a Markdown file in `_posts/`** using the naming format `YYYY-MM-DD-short-slug.md`, for example:

   ```text
   _posts/2026-12-12-notes-on-systems.md
   ```

2. **Add YAML frontmatter** at the top of the file:

   ```markdown
   ---
   layout: post
   title: "Notes on Systems"
   date: 2026-12-12 20:00:00 +0530
   comments: true
   ---

   ## First section

   Write your post in standard Markdown.

   ### Subsection

   - Headings (`##` and `###`) automatically appear in the right-hand table of contents.
   ```

   Notes:
   - `comments: true` enables the comment section (it is also enabled by default for posts in `_config.yml`).
   - If you also store a raw `.md` file or images in `assets/`, you can link to them or add `source_asset: /assets/your-file.md` in frontmatter.

3. **Preview locally**:

   ```bash
   python3 serve.py
   ```

   Visit <http://127.0.0.1:4000/> to confirm the post appears on the landing page, renders cleanly, and populates the right-side Table of Contents.

4. **Publish to GitHub Pages**:

   ```bash
   git add _posts/2026-12-12-notes-on-systems.md
   git commit -m "Add post: Notes on Systems"
   git push
   ```

   GitHub Pages automatically rebuilds and publishes the site within ~1 minute at <https://kpnc0.github.io/>.

## Comments setup (one-time)

Posts use [Utterances](https://utteranc.es/) in light mode (`github-light`), backed by GitHub Issues on `kpnc0/kpnc0.github.io`. To allow visitors to post comments, install the **Utterances** GitHub App once on `kpnc0/kpnc0.github.io` at <https://github.com/apps/utterances>.
