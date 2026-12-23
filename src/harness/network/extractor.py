"""Extract bounded plain text, never execute page scripts."""
from html.parser import HTMLParser
import re


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'noscript', 'svg', 'template'}:
            self.hidden += 1
        elif not self.hidden and tag in {'p', 'h1', 'h2', 'h3', 'li', 'br', 'div', 'tr', 'pre'}:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if self.hidden and tag in {'script', 'style', 'noscript', 'svg', 'template'}:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def extract_text(body: bytes, content_type: str, max_chars: int) -> tuple[str, bool]:
    text = body.decode('utf-8', errors='replace')
    if 'html' in content_type.lower():
        parser = _TextParser()
        parser.feed(text)
        text = '\n'.join(line.strip() for line in ''.join(parser.parts).splitlines() if line.strip())
    elif not (content_type.lower().startswith('text/') or 'json' in content_type.lower() or 'markdown' in content_type.lower()):
        raise ValueError('Response is not text; use the download tool for files.')
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    return text[:max_chars], len(text) > max_chars
