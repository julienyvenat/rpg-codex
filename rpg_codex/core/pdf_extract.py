"""Disposable resource-limited PDF parser. Input and output are pipes, no URLs."""
import io
import json
import resource
import sys


def main():
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(sys.stdin.buffer.read(8 * 1024 * 1024 + 1)), strict=True)
    if reader.is_encrypted or not 0 < len(reader.pages) <= 200: raise ValueError()
    rows, count = [], 0
    for i, page in enumerate(reader.pages):
        text = (page.extract_text() or '').strip()
        count += len(text)
        if count > 250000: raise ValueError()
        if text: rows.append({'name': 'Page ' + str(i + 1), 'body': text})
    if not rows: raise ValueError()
    print(json.dumps(rows))


if __name__ == '__main__':
    try: main()
    except Exception: sys.exit(1)
