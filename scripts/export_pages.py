"""Render the static portfolio for GitHub Pages."""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape


ROOT = Path(__file__).resolve().parents[1]


def static_url(endpoint, *, filename):
    if endpoint != 'static':
        raise ValueError(f'Unsupported endpoint on GitHub Pages: {endpoint}')
    return f'./static/{filename}'


if __name__ == '__main__':
    environment = Environment(
        loader=FileSystemLoader(ROOT / 'templates'),
        autoescape=select_autoescape(),
        keep_trailing_newline=True,
    )
    page = environment.get_template('index.html').render(static_site=True, url_for=static_url)
    (ROOT / 'index.html').write_text(
        '\n'.join(line.rstrip() for line in page.splitlines()) + '\n',
        encoding='utf-8',
    )
