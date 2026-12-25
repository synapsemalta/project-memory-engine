# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Build the 8.2 control panel's page from its sources (src/) into a folder the panel server serves.

out/index.html  the page (styles inline; no inline script: the server's content policy allows scripts from itself only)
out/app.js      the app, its parts one after the other, so they share one scope: data (what the server hands over), sky
                (the globes), planet (a globe cut open), music, base (words, dates, icons), charts, shell (the side menu, the bar, the frame), dash
                (the dashboard), project, settings, pages (Review, Watcher, History, Updates, Help) and app (every click)
out/fonts/      DM Sans and Space Grotesk (OFL), so nothing is fetched from anywhere else
usage: build.py [out folder]   (default: out/ beside this file)
"""
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / 'out'
FONTS = [('DM Sans', w, 'dm-sans-latin-%d-normal.woff2' % w) for w in (400, 500, 600)] + [('Space Grotesk', 600, 'space-grotesk-latin-600-normal.woff2')]
PARTS = ('data.js', 'sky.js', 'planet.js', 'music.js', 'base.js', 'charts.js', 'shell.js', 'dash.js', 'project.js', 'settings.js', 'pages.js', 'app.js')


def main():
    page = (ROOT / 'src' / 'index.html').read_text(encoding='utf-8')
    style = (ROOT / 'src' / 'style.css').read_text(encoding='utf-8')
    # a rule left open swallows every rule after it (the browser reads them as nested inside it) and the page still
    # loads, so nothing says so: the build stops here instead
    plain = re.sub(r'/\*.*?\*/', '', style, flags=re.S)
    if plain.count('{') != plain.count('}'):
        raise SystemExit('the styles have %d opening and %d closing braces: a rule is left open' % (plain.count('{'), plain.count('}')))
    faces = ''.join("@font-face{font-family:'%s';font-weight:%d;font-style:normal;font-display:swap;src:url('fonts/%s') format('woff2')}\n"
                    % (family, weight, file) for family, weight, file in FONTS)
    for mark in ('/*@style*/', '<script src="app.js"></script>'):
        if page.count(mark) != 1:
            raise SystemExit('the page must hold this once: ' + mark)
    page = page.replace('/*@style*/', '\n' + faces + style)
    app = "'use strict';\n(() => {\n" + '\n'.join((ROOT / 'src' / name).read_text(encoding='utf-8').rstrip() for name in PARTS) + '\n})();\n'
    if re.search(r'\son[a-z]+\s*=\s*["\']', page + app):
        raise SystemExit('an inline event handler would be blocked by the content policy')
    if re.search(r'https?://', re.sub(r"http://www\.w3\.org/2000/svg", '', page + app)):
        raise SystemExit('the page names an address outside this computer')
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / 'fonts').mkdir(parents=True)
    (OUT / 'index.html').write_text(page, encoding='utf-8')
    (OUT / 'app.js').write_text(app, encoding='utf-8')
    for _, _, file in FONTS:
        shutil.copy2(ROOT / 'fonts' / file, OUT / 'fonts' / file)
    for family in ('dm-sans', 'space-grotesk'):   # the OFL travels with the fonts (not served)
        shutil.copy2(ROOT / 'fonts' / ('LICENSE-' + family + '.txt'), OUT / 'fonts' / ('LICENSE-' + family + '.txt'))
    print('built', OUT, len(page), 'bytes page,', len(app), 'bytes app')


if __name__ == '__main__':
    main()
