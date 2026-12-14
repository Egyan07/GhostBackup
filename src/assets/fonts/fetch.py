"""Download the self-hosted latin woff2 subsets and write font-face.css.

Run once from this folder: python fetch.py
"""
import re
import pathlib
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
FAMILIES = [
    ("Archivo", "wght@400..700", "archivo"),
    ("IBM+Plex+Mono", "wght@400;500", "ibm-plex-mono"),
]
root = pathlib.Path(__file__).parent

faces = []
for family, axis, slug in FAMILIES:
    url = f"https://fonts.googleapis.com/css2?family={family}:{axis}&display=swap"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    css = urllib.request.urlopen(req).read().decode("utf-8")
    for block in re.split(r"@font-face\s*", css):
        if not block.strip().startswith("{"):
            continue
        if "U+0000-00FF" not in block:  # latin subset only
            continue
        url_match = re.search(r"url\((https://[^)]+\.woff2)\)", block)
        weight = re.search(r"font-weight:\s*([^;]+);", block)
        if not url_match or not weight:
            continue
        weight = weight.group(1).strip()
        name = f"{slug}-{weight.replace(' ', '-')}-latin.woff2"
        target = root / name
        if not target.exists():
            target.write_bytes(urllib.request.urlopen(url_match.group(1)).read())
        faces.append(("Archivo" if slug == "archivo" else "IBM Plex Mono", weight, name))

out = []
for family, weight, name in faces:
    out.append(
        "@font-face {\n"
        f"  font-family: '{family}';\n"
        "  font-style: normal;\n"
        f"  font-weight: {weight};\n"
        "  font-display: swap;\n"
        f"  src: url('./{name}') format('woff2');\n"
        "}\n"
    )
(root / "font-face.css").write_text("\n".join(out), encoding="utf-8")
print("\n".join(f"{f} {w} {n}" for f, w, n in faces))
