#!/usr/bin/env python3
"""Inline Vite build assets (JS + CSS) into the standalone double-click Moonrise HTML file."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import shutil


def build_single_file(dist_html: Path, release_html: Path, extra_copy: Path | None = None) -> dict:
    html = dist_html.read_text(encoding='utf-8')
    dist_dir = dist_html.parent

    def replace_script(match: re.Match[str]) -> str:
        tag = match.group(0)
        src_match = re.search(r'\bsrc="([^"]+)"', tag)
        if not src_match:
            return tag
        src = src_match.group(1)
        if src.startswith('data:') or src.startswith('http://') or src.startswith('https://'):
            raise SystemExit(f'Unexpected external script in Vite build: {src}')
        asset = (dist_dir / src.lstrip('/')).resolve()
        if not asset.is_file() or not asset.is_relative_to(dist_dir.resolve()):
            raise SystemExit(f'Built script asset missing or outside dist: {asset}')
        js = asset.read_text(encoding='utf-8').replace('</script', '<\\/script')
        return f'<script type="module">{js}</script>'

    html = re.sub(r'<script\b[^>]*\bsrc="[^"]+"[^>]*>\s*</script>', replace_script, html)

    def replace_css(match: re.Match[str]) -> str:
        tag = match.group(0)
        href_match = re.search(r'\bhref="([^"]+)"', tag)
        if not href_match:
            return tag
        asset = (dist_dir / href_match.group(1).lstrip('/')).resolve()
        if not asset.is_file() or not asset.is_relative_to(dist_dir.resolve()):
            raise SystemExit(f'Built CSS asset missing or outside dist: {asset}')
        css = asset.read_text(encoding='utf-8').replace('</style', '<\\/style')
        return f'<style>{css}</style>'

    html = re.sub(r'<link\b[^>]*\brel="stylesheet"[^>]*>', replace_css, html)
    html = re.sub(r'<link\b[^>]*\brel="modulepreload"[^>]*>\s*', '', html)
    # Ensure relative-safe base: all code and CSS are inline, so file:// and Pages subpaths both work.

    external_scripts = re.findall(r'<script[^>]+src=', html)
    if external_scripts:
        raise SystemExit(f'Offline HTML still has external scripts: {external_scripts[:3]}')
    if 'Moonrise' not in html or len(html) < 50_000:
        raise SystemExit('Offline HTML looks incomplete (missing Moonrise marker or too small).')
    if '<style>' not in html:
        raise SystemExit('Offline HTML is missing inlined CSS <style> block.')

    release_html.parent.mkdir(parents=True, exist_ok=True)
    release_html.write_text(html, encoding='utf-8')
    if extra_copy is not None:
        extra_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(release_html, extra_copy)

    payload = release_html.read_bytes()
    return {
        'path': str(release_html),
        'bytes': len(payload),
        'sha256': hashlib.sha256(payload).hexdigest(),
    }


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist-html', type=Path, default=root / 'web/dist/index.html')
    parser.add_argument('--release-html', type=Path, default=root / 'release/Moonrise-1.0.2-雙擊可用.html')
    parser.add_argument('--copy', type=Path, default=root / 'dist/Moonrise-1.0.2-雙擊可用.html')
    args = parser.parse_args()
    info = build_single_file(args.dist_html, args.release_html, args.copy)
    print(f"Built single-file offline HTML: {info['bytes']} bytes, SHA-256 {info['sha256']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
