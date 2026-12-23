#!/usr/bin/env python3
"""
Ingot: write the board's README for GitHub, with a banner and the renders.

Reads a job as JSON from standard input and prints the files it wrote. It runs as
a program of its own because it needs Pillow, which is installed for the engine.

In a README that already exists, only the part between Ingot's markers changes.
"""
import json
import re
import sys
from pathlib import Path

PICTURES = "docs/ingot"
START, END = "<!-- ingot:%s:start (written by Ingot, changes here are replaced) -->", "<!-- ingot:%s:end -->"
BANNER = (1280, 480)
FONTS = [("Inter-Regular.ttf", "Inter-Bold.ttf"), ("segoeui.ttf", "segoeuib.ttf"),
         ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"), ("Arial.ttf", "Arial Bold.ttf"),
         ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf")]


# --------------------------------------------------------------------------- #
#  Pictures                                                                    #
# --------------------------------------------------------------------------- #
def font(size, bold=False):
    from PIL import ImageFont
    for pair in FONTS:
        try:
            return ImageFont.truetype(pair[bold], size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def load(path, width, height):
    """A render without its empty border, scaled to fit."""
    from PIL import Image
    im = Image.open(path).convert("RGBA")
    box = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    im = im.crop(box) if box else im
    scale = min(width / im.width, height / im.height)
    return im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)


def save(im, path):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".jpg":
        im.save(path, quality=92, optimize=True)
        return
    # 256 colours keep the repository small, since every version stores its pictures.
    im.quantize(256, method=Image.Quantize.FASTOCTREE).save(path, optimize=True)


def wrap(draw, text, fnt, width, lines):
    out, words = [], text.split()
    while words and len(out) < lines:
        n = 1
        while n < len(words) and draw.textlength(" ".join(words[:n + 1]), fnt) <= width:
            n += 1
        out.append(" ".join(words[:n]))
        words = words[n:]
    for i, line in enumerate(out):
        cut = line
        while cut and draw.textlength(cut + ("\u2026" if cut != line or (words and i == len(out) - 1) else ""), fnt) > width:
            cut = cut[:-1]
        out[i] = cut.rstrip() + ("\u2026" if cut != line or (words and i == len(out) - 1) else "")
    return out


def banner(title, description, chips, render):
    from PIL import Image, ImageDraw, ImageFilter
    w, h = BANNER
    top, bottom = (15, 23, 42), (30, 27, 75)
    im = Image.new("RGB", (1, h))
    for y in range(h):
        im.putpixel((0, y), tuple(round(a + (b - a) * y / h) for a, b in zip(top, bottom)))
    im = im.resize((w, h)).convert("RGBA")
    # Tracks and vias in the background
    lines = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(lines)
    for i in range(14):
        x, y, run = 40 + i * 97, (i * 167) % h, 60 + (i * 53) % 130
        pts = [(x, y), (x + run, y), (x + run + 46, y + 46), (x + run + 46, y + 46 + run)]
        d.line(pts, fill=(129, 140, 248, 34), width=4, joint="curve")
        for cx, cy in (pts[0], pts[-1]):
            d.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), outline=(129, 140, 248, 60), width=4)
    im.alpha_composite(lines)
    text_width = w - 128
    if render:
        text_width = 600
        board = load(render, 500, 380)
        x, y = 730 + (500 - board.width) // 2, (h - board.height) // 2
        shadow = Image.new("RGBA", (w, h))
        shadow.paste((0, 0, 0, 150), (x + 6, y + 14), board.getchannel("A"))
        im.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(14)))
        im.alpha_composite(board, (x, y))
    d = ImageDraw.Draw(im)
    size = 68
    while size > 40 and (len(wrap(d, title, font(size, True), text_width, 9)) > 2
                         or max(d.textlength(t, font(size, True)) for t in title.split() or [""]) > text_width):
        size -= 4
    blocks = [(t, font(size, True), "#FFFFFF", size * 1.18) for t in wrap(d, title, font(size, True), text_width, 2)]
    blocks.append(("", None, None, 12))
    blocks += [(t, font(26), "#CBD5E1", 36) for t in wrap(d, description, font(26), text_width, 3)]
    y = (h - sum(b[3] for b in blocks) - 74) / 2
    for text, fnt, color, step in blocks:
        if text:
            d.text((64, y), text, font=fnt, fill=color)
        y += step
    x, y, fnt = 64, y + 26, font(22, True)
    for i, chip in enumerate(chips):
        cw = d.textlength(chip, fnt) + 32
        if x + cw > 64 + text_width:
            break
        d.rounded_rectangle((x, y, x + cw, y + 42), 21, fill="#4F46E5" if i == 0 else "#1E293B")
        d.text((x + cw / 2, y + 21), chip, font=fnt, fill="#FFFFFF", anchor="mm")
        x += cw + 12
    return im.convert("RGB")


# --------------------------------------------------------------------------- #
#  Text                                                                        #
# --------------------------------------------------------------------------- #
PURPOSE = {"00_Documents": "schematic, assembly and fabrication PDFs", "01_Renders": "pictures of the board",
           "02_Plots": "every layer and drawing as PDF or SVG", "03_3D": "STEP models",
           "04_Production": "what the board manufacturer needs", "Gerbers": "Gerber and drill files",
           "Drill": "drill files", "BOM": "parts lists", "PnP": "pick and place positions",
           "Netlist": "netlists", "05_Reports": "ERC and DRC reports"}
KINDS = {".kicad_pro": "KiCad project, open this one", ".kicad_sch": "schematic", ".kicad_pcb": "board layout",
         ".kicad_sym": "symbols", ".kicad_dru": "design rules", ".step": "3D model"}


def tree(root, entries):
    """entries: {name: (text, children)} drawn with box characters."""
    lines = [(root, "")]

    def add(items, prefix):
        items = list(items.items())
        for i, (name, (text, children)) in enumerate(items):
            last = i == len(items) - 1
            lines.append((prefix + ("\u2514\u2500\u2500 " if last else "\u251c\u2500\u2500 ") + name, text))
            add(children, prefix + ("    " if last else "\u2502   "))
    add(entries, "")
    width = min(46, max(len(a) for a, _ in lines)) + 2
    return "```text\n%s\n```" % "\n".join((a.ljust(width) + b).rstrip() for a, b in lines)


def project_tree(project, tracked):
    """The files git knows, folders below the first level summed up."""
    folders, files = {}, {}
    for name in sorted(tracked, key=str.lower):
        head, slash, _ = name.partition("/")
        if slash:
            folders[head] = folders.get(head, 0) + 1
        elif not head.startswith("."):
            files[head] = (KINDS.get(Path(head).suffix, ""), {})
    out = {n + "/": ("%d file%s" % (c, "" if c == 1 else "s"), {}) for n, c in folders.items() if n[:1] != "."}
    out.update(list(files.items())[:30])
    if len(files) > 30:
        out["\u2026"] = ("%d more files" % (len(files) - 30), {})
    return out


def release_tree(out):
    entries = {}
    for top in sorted(p for p in out.iterdir() if p.is_dir() and any(f.is_file() for f in p.rglob("*"))):
        sub = {}
        if top.name == "04_Production":
            sub = {p.name + "/": (PURPOSE.get(p.name, ""), {}) for p in sorted(top.iterdir())
                   if p.is_dir() and any(p.iterdir())}
        entries[top.name + "/"] = (PURPOSE.get(top.name, ""), sub)
    return entries


def board_part(job, facts, pictures, trees):
    url = "https://github.com/%s/releases" % job["repo"]
    cells = [(n, c) for n, c in (("board-top.png", "Top"), ("board-bottom.png", "Bottom")) if n in pictures]
    lines = []
    if "board-3d.png" in pictures:
        lines += ['<p align="center"><img src="%s/board-3d.png" alt="3D view of the board" width="720"></p>'
                  % PICTURES, ""]
    if cells:
        lines += ["| " + " | ".join(c for _, c in cells) + " |", "|" + ":---:|" * len(cells),
                  "| " + " | ".join("![%s](%s/%s)" % (c, PICTURES, n) for n, c in cells) + " |", ""]
    lines += ["## Board", "", "| | |", "|---|---|"] + ["| %s | %s |" % tuple(r) for r in facts["table"]]
    lines += ["", "## Downloads", "",
              "**[%s](%s/tag/%s)** has the files to build this board: Gerbers, parts list, placement, "
              "3D model and drawings. [All releases](%s)" % (job["tag"], url, job["tag"], url), "",
              "## File structure", "", trees[0], "", "Inside the release zip:", "", trees[1], "",
              "<sub>Made with [Ingot](https://github.com/Krishnawa/FORGE/tree/main/ingot) for KiCad.</sub>"]
    return "\n".join(lines)


def put(text, name, body):
    """Replace the marked part, or return None if the text has none."""
    start, end = START % name, END % name
    pattern = re.compile(r"<!-- ingot:%s:start.*?-->.*?%s" % (name, re.escape(end)), re.S)
    if not pattern.search(text):
        return None
    return pattern.sub(lambda _m: "%s\n%s\n%s" % (start, body, end), text, count=1)


def compose(old, title, description, image, board):
    mark = lambda name, body: "%s\n%s\n%s" % (START % name, body, END % name)
    if old is None or not old.strip():
        return "\n\n".join(p for p in (mark("banner", image), "# " + title, description, mark("board", board)) if p) + "\n"
    with_banner = put(old, "banner", image)
    text, body = (with_banner, board) if with_banner else (old, image + "\n\n" + board)
    return put(text, "board", body) or text.rstrip() + "\n\n" + mark("board", body) + "\n"


def write(job):
    import subprocess
    project, out = Path(job["project"]), Path(job["out"])
    facts = json.loads((out / "release.json").read_text(encoding="utf-8"))
    folder = project / PICTURES
    renders = {k: out / v for k, v in facts["renders"].items() if (out / v).is_file()}
    pictures = []
    for name, keys, size in (("board-3d.png", ["iso_top"], (1440, 960)), ("board-top.png", ["top", "photo_top"], (1000, 800)),
                             ("board-bottom.png", ["bottom", "photo_bottom"], (1000, 800))):
        source = next((renders[k] for k in keys if k in renders), None)
        if source:
            save(load(source, *size), folder / name)
            pictures.append(name)
    hero = next((renders[k] for k in ("iso_top", "top", "photo_top") if k in renders), None)
    description = job["description"] or facts["description"]
    save(banner(facts["title"], description or "Hardware design made with KiCad", [job["tag"]] + facts["chips"], hero),
         folder / "banner.jpg")
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=str(project), stdout=subprocess.PIPE,
                             encoding="utf-8", errors="replace").stdout.split("\0")
    tracked = {t for t in tracked if t} | {"README.md"} | {"%s/%s" % (PICTURES, n) for n in pictures + ["banner.jpg"]}
    trees = (tree(job["repo"].split("/")[1] + "/", project_tree(project, tracked)), tree(out.name + "/", release_tree(out)))
    readme = next((p for p in project.iterdir() if p.name.lower() == "readme.md"), project / "README.md")
    old = readme.read_text(encoding="utf-8") if readme.exists() else None
    text = compose(old, facts["title"], description, "![%s](%s/banner.jpg)" % (facts["title"].replace("]", ""), PICTURES),
                   board_part(job, facts, pictures, trees))
    readme.write_text(text, encoding="utf-8")
    return [readme.name] + ["%s/%s" % (PICTURES, n) for n in pictures + ["banner.jpg"]]


if __name__ == "__main__":
    print(json.dumps(write(json.load(sys.stdin))))
