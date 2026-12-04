# arshad404.github.io

Personal engineering portfolio and blog for **Mohammad Arshad**.

## Adding a new blog post

Simply add a new `.md` file inside the `/blog` folder and commit/push to `main` (even directly from the GitHub web editor):

```markdown
# My New Engineering Post

#distributed-systems #jvm

Write your article in standard Markdown here...
```

Optional YAML frontmatter is also supported (`published`, `tags`, `summary`), or you can prefix the filename with `YYYY-MM-DD-my-post.md`. Otherwise, GitHub Actions automatically reads the commit date, `# Heading`, `#tags`, and excerpt on every push to `main`.

To preview locally:

```bash
python3 build.py
python3 -m http.server 8000
```
