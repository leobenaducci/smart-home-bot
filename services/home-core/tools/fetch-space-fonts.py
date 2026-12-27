#!/usr/bin/env python3
"""Re-fetch the professions' faces (static/spaces.css) from Google Fonts and vendor them.

Beside the house faces and for the same reason (fetch-fonts.sh): the pages load
nothing from the internet. Only the portal's chat uses these. All are under the
SIL Open Font License; a new one is credited in OFL.txt.

Usage: services/home-core/tools/fetch-space-fonts.py
"""
import re
import urllib.request
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "local/static/vendor/fonts"
FACES = ("Share+Tech", "Bricolage+Grotesque:wght@400..800", "Patrick+Hand", "Andika:wght@400;700",
         "JetBrains+Mono:wght@400..700", "Atkinson+Hyperlegible:wght@400;700", "Courier+Prime:wght@700",
         "Source+Serif+4:wght@400..700")
# Without a browser's name, Google serves ttf instead of woff2.
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}


def get(url: str) -> bytes:
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30).read()


css = get("https://fonts.googleapis.com/css2?" + "&".join(f"family={f}" for f in FACES) + "&display=swap").decode()
out = []
for subset, face in re.findall(r"/\* (\S+) \*/\s*(@font-face \{.*?\})", css, re.S):
    if subset not in ("latin", "latin-ext"):
        continue
    family = re.search(r"font-family: '(.+?)'", face)[1].replace(" ", "")
    weight = re.search(r"font-weight: ([\d ]+)", face)[1].replace(" ", "_")
    name = f"{family}-{weight}-{subset}.woff2"
    (DEST / name).write_bytes(get(re.search(r"url\((.+?)\)", face)[1]))
    out.append(re.sub(r"url\(.+?\)", f"url({name})", face))
if not out:
    raise SystemExit("no faces matched: did the stylesheet format change?")
(DEST / "spaces.css").write_text("\n".join(out) + "\n")
print(f"spaces.css: {len(out)} faces")
