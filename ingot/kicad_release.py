#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kicad_release.py - one command, complete KiCad production release.

    python kicad_release.py  path/to/project            (folder or .kicad_pro)

Creates, inside the project (or --out), a folder named after the project, its
revision, the date and the git version, for example:

    release/StickHub_RevA_2026-12-17_v1.2-3-g1a2b3c4/
      00_Documents/   Schematic.pdf, Assembly.pdf, Fabrication.pdf (modern styled)
      01_Renders/     3D renders (KiCad 9+) and photo-style 2D renders (any version)
      02_Plots/       Assembly/ Fab/ Layers/  (vector PDF + SVG plots)
      03_3D/          STEP model (+ board-only STEP)
      04_Production/  Gerbers/ (+ zip), Drill/, BOM/, Netlist/, PnP/, IPC-2581, ODB++
      05_Reports/     ERC / DRC reports (KiCad 8+)
      README.md       manifest, checks, checksums
    release/StickHub_RevA_2026-12-17_v1.2-3-g1a2b3c4.zip

Needs KiCad 7, 8 or 9 (kicad-cli). Python packages are installed automatically
on first run (reportlab, pypdf, pypdfium2, svglib, numpy, pillow). The
Interactive HTML BOM is made only if that plugin is already installed.
"""

import argparse
import csv
import datetime as _dt
import glob
import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

__version__ = "1.4.0"

# --------------------------------------------------------------------------- #
#  Dependency bootstrap                                                        #
# --------------------------------------------------------------------------- #
PY_DEPS = {  # import name -> pip name
    "reportlab": "reportlab",
    "pypdf": "pypdf",
    "pypdfium2": "pypdfium2",
    "svglib": "svglib",
    "numpy": "numpy",
    "PIL": "pillow",
}


def _pip_install(python, pkgs, quiet=True):
    base = [python, "-m", "pip", "install", "--upgrade"]
    if quiet:
        base.append("-q")
    for extra in ([], ["--user"], ["--break-system-packages"],
                  ["--user", "--break-system-packages"]):
        r = subprocess.run(base + extra + list(pkgs), capture_output=True, text=True)
        if r.returncode == 0:
            return True
    return False


def ensure_python_deps(auto=True):
    missing = []
    for mod, pkg in PY_DEPS.items():
        try:
            __import__(mod)
        except Exception:
            missing.append(pkg)
    if not missing:
        return
    if not auto:
        sys.exit("Missing Python packages: %s\nInstall: %s -m pip install %s"
                 % (", ".join(missing), sys.executable, " ".join(missing)))
    print("> Installing Python packages: " + ", ".join(missing))
    if not _pip_install(sys.executable, missing):
        sys.exit("Could not install %s automatically. Run:\n  %s -m pip install %s"
                 % (missing, sys.executable, " ".join(missing)))
    import importlib, site
    importlib.invalidate_caches()
    try:
        sys.path.append(site.getusersitepackages())
    except Exception:
        pass


# --------------------------------------------------------------------------- #
#  Console helpers                                                             #
# --------------------------------------------------------------------------- #
class Log:
    steps = []  # (name, status, detail)
    total = 0  # number of @step functions; a release runs each of them once
    index = 0  # step now running, 1-based
    on_step = None  # optional callback(index, total, name), called when a step starts

    @classmethod
    def begin(cls, name):
        cls.index += 1
        # Flushed, so that progress is also visible in CI logs and through a pipe.
        print("   [%2d/%d] %s ..." % (cls.index, cls.total, name), flush=True)
        if cls.on_step:
            cls.on_step(cls.index, cls.total, name)

    @staticmethod
    def head(msg):
        print("\n\033[1;36m== %s\033[0m" % msg if sys.stdout.isatty() else "\n== %s" % msg)

    @staticmethod
    def info(msg):
        print("   " + msg)

    @classmethod
    def ok(cls, name, detail=""):
        cls.steps.append((name, "ok", detail))
        print(("   \033[32m[ok]\033[0m " if sys.stdout.isatty() else "   [ok] ") + name
              + (" - " + detail if detail else ""))

    @classmethod
    def skip(cls, name, detail=""):
        cls.steps.append((name, "skipped", detail))
        print("   [--] %s - %s" % (name, detail))

    @classmethod
    def fail(cls, name, detail=""):
        cls.steps.append((name, "FAILED", detail))
        print(("   \033[31m[!!]\033[0m " if sys.stdout.isatty() else "   [!!] ") + name
              + " - " + detail)


def step(name):
    """Decorator: run a step, never let one failure stop the release."""
    def deco(fn):
        Log.total += 1

        def run(*a, **kw):
            Log.begin(name)
            try:
                res = fn(*a, **kw)
                if res is False:
                    return None
                Log.ok(name, res if isinstance(res, str) else "")
                return res
            except SkipStep as e:
                Log.skip(name, str(e))
            except Exception as e:  # noqa
                Log.fail(name, "%s: %s" % (type(e).__name__, e))
                if os.environ.get("KICAD_RELEASE_DEBUG"):
                    traceback.print_exc()
            return None
        return run
    return deco


class SkipStep(Exception):
    pass


# --------------------------------------------------------------------------- #
#  kicad-cli discovery                                                         #
# --------------------------------------------------------------------------- #
def find_kicad_cli(explicit=None):
    cands = []
    if explicit:
        cands.append(explicit)
    if os.environ.get("KICAD_CLI"):
        cands.append(os.environ["KICAD_CLI"])
    w = shutil.which("kicad-cli")
    if w:
        cands.append(w)
    if os.name == "nt":
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     os.path.expandvars(r"%LOCALAPPDATA%\Programs")):
            cands += sorted(glob.glob(os.path.join(root, "KiCad", "*", "bin", "kicad-cli.exe")),
                            reverse=True)
    elif sys.platform == "darwin":
        cands += ["/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"]
        cands += sorted(glob.glob("/Applications/KiCad*/KiCad.app/Contents/MacOS/kicad-cli"), reverse=True)
    else:
        cands += ["/usr/bin/kicad-cli", "/usr/local/bin/kicad-cli",
                  "/app/bin/kicad-cli"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


class KiCad:
    def __init__(self, cli):
        self.cli = cli
        out = subprocess.run([cli, "version"], capture_output=True, text=True).stdout.strip()
        m = re.search(r"(\d+)\.(\d+)", out)
        self.version_str = out.splitlines()[0] if out else "?"
        self.major = int(m.group(1)) if m else 7
        self.minor = int(m.group(2)) if m else 0
        self.env = dict(os.environ)
        # headless friendly
        self.env.setdefault("KICAD_ALLOW_ALL_DEPENDENCIES", "1")

    VALUE_FLAGS = {"-o", "--output", "-l", "--layers", "--format", "--units", "--side", "--drill-origin",
                   "--excellon-zeros-format", "--excellon-oval-format", "--excellon-units", "-u", "--map-format",
                   "--page-size-mode", "--theme", "-t", "--width", "--height", "-w", "--quality", "--background",
                   "--rotate", "--zoom", "--min-distance", "--precision", "--cl", "--common-layers", "--drill-shape-opt"}

    def _supported(self, args):
        """Drop long flags this kicad-cli version does not know (forward/backward compatibility)."""
        sub = []
        for a in args:
            if str(a).startswith("-"):
                break
            sub.append(str(a))
        if not sub:
            return args
        key = tuple(sub)
        if not hasattr(self, "_help"):
            self._help = {}
        if key not in self._help:
            try:
                r = subprocess.run([self.cli] + sub + ["--help"], capture_output=True, text=True, timeout=60)
                self._help[key] = r.stdout + r.stderr
            except Exception:
                self._help[key] = ""
        h = self._help[key]
        if "--" not in h:
            return args
        out, skip = [], False
        args = [str(a) for a in args]
        for i, a in enumerate(args):
            if skip:
                skip = False
                continue
            if a.startswith("--") and not re.search(r"(^|[\s,])%s([\s,=]|$)" % re.escape(a), h):
                skip = a in self.VALUE_FLAGS
                continue
            out.append(a)
        return out

    def run(self, *args, check=True, timeout=1800):
        args = tuple(self._supported(list(args)))
        cmd = [self.cli] + [str(a) for a in args]
        if args and args[:2] == ("pcb", "render") and sys.platform.startswith("linux") \
                and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY") and shutil.which("xvfb-run"):
            cmd = ["xvfb-run", "-a"] + cmd  # 3D renderer needs an OpenGL context
        r = subprocess.run(cmd, capture_output=True, text=True, env=self.env, timeout=timeout)
        if check and r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip().splitlines()
            raise RuntimeError("kicad-cli %s failed (%s): %s"
                               % (" ".join(args[:3]), r.returncode, " | ".join(msg[-3:])))
        return r

    def has(self, *sub):
        r = subprocess.run([self.cli] + list(sub) + ["--help"], capture_output=True, text=True)
        txt = (r.stdout + r.stderr).lower()
        return r.returncode == 0 and "unknown" not in txt.split("\n")[0]

    def help(self, *sub):
        r = subprocess.run([self.cli] + list(sub) + ["--help"], capture_output=True, text=True)
        return r.stdout + r.stderr


# --------------------------------------------------------------------------- #
#  S-expression reader for .kicad_pcb / .kicad_sch                             #
# --------------------------------------------------------------------------- #
_TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def sexp_parse(text):
    stack = [[]]
    for m in _TOK.finditer(text):
        t = m.group(0)
        if t == "(":
            stack.append([])
        elif t == ")":
            x = stack.pop()
            stack[-1].append(x)
        elif t[0] == '"':
            stack[-1].append(t[1:-1].replace('\\"', '"').replace("\\\\", "\\").replace("\\n", "\n"))
        else:
            stack[-1].append(t)
    return stack[0][0] if stack[0] else []


def sfind(node, key):
    for c in node:
        if isinstance(c, list) and c and c[0] == key:
            return c
    return None


def sfindall(node, key):
    return [c for c in node if isinstance(c, list) and c and c[0] == key]


def sval(node, key, default=None, idx=1):
    c = sfind(node, key)
    if c is None or len(c) <= idx:
        return default
    return c[idx]


def fnum(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


# --------------------------------------------------------------------------- #
#  Geometry                                                                    #
# --------------------------------------------------------------------------- #
def rot(px, py, deg):
    """KiCad RotatePoint (Y down, positive angle = counter-clockwise on screen)."""
    if not deg:
        return px, py
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return px * c + py * s, -px * s + py * c


def arc_points(p0, pm, p1, seg_deg=6):
    (x1, y1), (x2, y2), (x3, y3) = p0, pm, p1
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [p0, p1]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a0 = math.atan2(y1 - uy, x1 - ux)
    am = math.atan2(y2 - uy, x2 - ux)
    a1 = math.atan2(y3 - uy, x3 - ux)

    def norm(a):
        while a < 0:
            a += 2 * math.pi
        return a
    sweep = norm(a1 - a0)
    if norm(am - a0) > sweep:   # mid not on the ccw path -> go the other way
        sweep = sweep - 2 * math.pi
    n = max(2, int(abs(math.degrees(sweep)) / seg_deg) + 1)
    return [(ux + r * math.cos(a0 + sweep * i / n), uy + r * math.sin(a0 + sweep * i / n))
            for i in range(n + 1)]


def circle_points(c, r, n=48):
    return [(c[0] + r * math.cos(2 * math.pi * i / n), c[1] + r * math.sin(2 * math.pi * i / n))
            for i in range(n + 1)]


def shape_polylines(node, tf=None):
    """Return list of (points, closed) for a gr_/fp_ graphic item."""
    kind = node[0].split("_", 1)[1]

    def P(key, n=node):
        c = sfind(n, key)
        p = (fnum(c[1]), fnum(c[2]))
        return tf(p) if tf else p

    try:
        if kind == "line":
            return [([P("start"), P("end")], False)]
        if kind == "arc":
            if sfind(node, "mid") is not None:
                return [(arc_points(P("start"), P("mid"), P("end")), False)]
            return []
        if kind == "rect":
            a, b = sfind(node, "start"), sfind(node, "end")
            x0, y0, x1, y1 = fnum(a[1]), fnum(a[2]), fnum(b[1]), fnum(b[2])
            pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
            return [([tf(p) if tf else p for p in pts], True)]
        if kind == "circle":
            c = sfind(node, "center")
            e = sfind(node, "end")
            cx, cy = fnum(c[1]), fnum(c[2])
            r = math.hypot(fnum(e[1]) - cx, fnum(e[2]) - cy)
            pts = circle_points((cx, cy), r)
            return [([tf(p) if tf else p for p in pts], True)]
        if kind in ("poly",):
            pts = []
            ptsn = sfind(node, "pts") or []
            for it in ptsn[1:]:
                if it[0] == "xy":
                    pts.append((fnum(it[1]), fnum(it[2])))
                elif it[0] == "arc":
                    s, m, e = sfind(it, "start"), sfind(it, "mid"), sfind(it, "end")
                    pts += arc_points((fnum(s[1]), fnum(s[2])), (fnum(m[1]), fnum(m[2])),
                                      (fnum(e[1]), fnum(e[2])))
            if pts:
                pts.append(pts[0])
            return [([tf(p) if tf else p for p in pts], True)] if pts else []
    except Exception:
        return []
    return []


def chain_loops(polys, tol=0.02):
    """Join open polylines end-to-end into closed loops."""
    loops = [p for p, closed in polys if closed and len(p) > 2]
    open_ = [list(p) for p, closed in polys if not closed and len(p) > 1]

    def near(a, b):
        return abs(a[0] - b[0]) < tol and abs(a[1] - b[1]) < tol
    while open_:
        cur = open_.pop(0)
        grew = True
        while grew and not near(cur[0], cur[-1]):
            grew = False
            for i, seg in enumerate(open_):
                if near(cur[-1], seg[0]):
                    cur += seg[1:]
                elif near(cur[-1], seg[-1]):
                    cur += seg[::-1][1:]
                elif near(cur[0], seg[-1]):
                    cur = seg[:-1] + cur
                elif near(cur[0], seg[0]):
                    cur = seg[::-1][:-1] + cur
                else:
                    continue
                open_.pop(i)
                grew = True
                break
        if len(cur) > 2 and near(cur[0], cur[-1]):
            loops.append(cur)
    return loops


# --------------------------------------------------------------------------- #
#  Board model                                                                 #
# --------------------------------------------------------------------------- #
class Footprint:
    __slots__ = ("ref", "value", "fpid", "x", "y", "rot", "side", "attrs", "crtyd",
                 "pads", "props", "dnp", "smd", "tht")


class Board:
    def __init__(self, path):
        self.path = Path(path)
        self.root = sexp_parse(self.path.read_text(encoding="utf-8", errors="replace"))
        r = self.root
        gen = sfind(r, "general") or []
        self.thickness = fnum(sval(gen, "thickness", 1.6), 1.6)
        # layers
        self.layers = []  # (canonical, type, user)
        ln = sfind(r, "layers") or []
        for l in ln[1:]:
            if isinstance(l, list) and len(l) >= 3:
                self.layers.append((l[1], l[2], l[3] if len(l) > 3 else l[1]))
        self.layer_names = [l[0] for l in self.layers]
        self.copper = [l[0] for l in self.layers if l[0].endswith(".Cu")]
        # title block
        tb = sfind(r, "title_block") or []
        self.title = sval(tb, "title", "") or ""
        self.rev = sval(tb, "rev", "") or ""
        self.date = sval(tb, "date", "") or ""
        self.company = sval(tb, "company", "") or ""
        self.comments = {c[1]: c[2] for c in sfindall(tb, "comment") if len(c) > 2}
        # stackup
        setup = sfind(r, "setup") or []
        st = sfind(setup, "stackup")
        self.stackup = []
        self.finish = None
        if st:
            for l in sfindall(st, "layer"):
                d = {"name": l[1], "type": sval(l, "type", ""), "thickness": sval(l, "thickness"),
                     "material": sval(l, "material"), "color": sval(l, "color"),
                     "er": sval(l, "epsilon_r")}
                self.stackup.append(d)
            self.finish = sval(st, "copper_finish")
            if self.finish in ("None", "none", ""):
                self.finish = None
        # edges + footprints
        polys = []
        for n in r:
            if isinstance(n, list) and n and isinstance(n[0], str) and n[0].startswith("gr_") \
                    and sval(n, "layer") == "Edge.Cuts":
                polys += shape_polylines(n)
        self.footprints = []
        for fn in sfindall(r, "footprint") + sfindall(r, "module"):
            fp = self._fp(fn, polys)
            if fp:
                self.footprints.append(fp)
        self.loops = chain_loops(polys)
        pts = [p for lp in self.loops for p in lp] or [p for pl, _ in polys for p in pl]
        if pts:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            self.bbox = (min(xs), min(ys), max(xs), max(ys))
        else:
            self.bbox = (0, 0, 100, 100)
        self.width = self.bbox[2] - self.bbox[0]
        self.height = self.bbox[3] - self.bbox[1]
        widths = [fnum(sval(s, "width", 0)) for s in sfindall(r, "segment") + sfindall(r, "arc")]
        widths = [w for w in widths if w > 0]
        self.min_track = min(widths) if widths else None
        self.vias = len(sfindall(r, "via"))
        self.tracks = len(widths)
        self.zones = len(sfindall(r, "zone"))
        nets = sfindall(r, "net")
        self.net_count = len([n for n in nets if len(n) > 2 and n[2]])

    def _fp(self, fn, edge_polys):
        f = Footprint()
        f.fpid = fn[1] if len(fn) > 1 and isinstance(fn[1], str) else ""
        at = sfind(fn, "at") or ["at", 0, 0]
        f.x, f.y = fnum(at[1]), fnum(at[2])
        f.rot = fnum(at[3]) if len(at) > 3 else 0.0
        f.side = "bottom" if sval(fn, "layer", "F.Cu") == "B.Cu" else "top"
        attr = sfind(fn, "attr") or []
        f.attrs = set(a for a in attr[1:] if isinstance(a, str))
        f.ref, f.value, f.props = "", "", {}
        for t in sfindall(fn, "fp_text"):
            if len(t) > 2 and t[1] == "reference":
                f.ref = t[2]
            elif len(t) > 2 and t[1] == "value":
                f.value = t[2]
        for p in sfindall(fn, "property"):
            if len(p) > 2:
                f.props[p[1]] = p[2]
        f.ref = f.props.get("Reference", f.ref)
        f.value = f.props.get("Value", f.value)
        f.dnp = "dnp" in f.attrs
        f.smd = "smd" in f.attrs
        f.tht = "through_hole" in f.attrs

        def tf(p):
            x, y = rot(p[0], p[1], f.rot)
            return (x + f.x, y + f.y)
        crt = []
        for g in fn:
            if isinstance(g, list) and g and isinstance(g[0], str) and g[0].startswith("fp_"):
                lay = sval(g, "layer", "")
                if lay in ("F.CrtYd", "B.CrtYd", "F.Fab", "B.Fab"):
                    for pl, _ in shape_polylines(g, tf):
                        crt.append((lay, pl))
                elif lay == "Edge.Cuts":
                    edge_polys += shape_polylines(g, tf)
        cy = [pl for lay, pl in crt if "CrtYd" in lay] or [pl for lay, pl in crt]
        pts = [p for pl in cy for p in pl]
        f.crtyd = (min(p[0] for p in pts), min(p[1] for p in pts),
                   max(p[0] for p in pts), max(p[1] for p in pts)) if pts else None
        f.pads = []
        for pd in sfindall(fn, "pad"):
            net = sfind(pd, "net")
            netname = net[-1] if net and isinstance(net[-1], str) and len(net) > 1 else ""
            pat = sfind(pd, "at") or ["at", 0, 0]
            px, py = tf((fnum(pat[1]), fnum(pat[2])))
            f.pads.append({"num": pd[1] if len(pd) > 1 else "", "type": pd[2] if len(pd) > 2 else "",
                           "net": netname, "x": px, "y": py})
        return f

    def layer_exists(self, name):
        return name in self.layer_names

    def canon(self, *cands):
        for c in cands:
            if c in self.layer_names:
                return c
        return None

    def silk(self, side):
        return self.canon(*(("F.SilkS", "F.Silkscreen") if side == "top" else ("B.SilkS", "B.Silkscreen")))

    def stack_color(self, kind, default):
        for l in self.stackup:
            if kind.lower() in (l["type"] or "").lower() and l.get("color"):
                return l["color"]
        return default


# --------------------------------------------------------------------------- #
#  Project + git metadata                                                      #
# --------------------------------------------------------------------------- #
def git(cwd, *args):
    try:
        r = subprocess.run(["git"] + list(args), cwd=str(cwd), capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


class Project:
    def __init__(self, path, cfg):
        p = Path(path).resolve()
        if p.is_dir():
            pros = sorted(p.glob("*.kicad_pro"))
            if not pros:
                sys.exit("No .kicad_pro in %s" % p)
            p = pros[0]
        if p.suffix in (".kicad_pcb", ".kicad_sch"):
            p = p.with_suffix(".kicad_pro")
        self.pro = p
        self.dir = p.parent
        self.name = p.stem
        self.pcb = p.with_suffix(".kicad_pcb")
        self.sch = p.with_suffix(".kicad_sch")
        self.cfg = cfg
        self.prodata = {}
        if p.exists():
            try:
                self.prodata = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
        self.vars = dict(self.prodata.get("text_variables", {}) or {})
        # git
        self.git_root = git(self.dir, "rev-parse", "--show-toplevel")
        self.git_desc = git(self.dir, "describe", "--tags", "--always") if self.git_root else None
        # Changes elsewhere in the repository (firmware, other boards) are not part of this release.
        if self.git_desc and git(self.dir, "status", "--porcelain", "--untracked-files=no", "--", "."):
            self.git_desc += "-dirty"
        self.git_hash = git(self.dir, "rev-parse", "--short", "HEAD") if self.git_root else None
        self.git_branch = git(self.dir, "rev-parse", "--abbrev-ref", "HEAD") if self.git_root else None
        self.git_log = []
        if self.git_root:
            out = git(self.dir, "log", "-n", "12", "--date=short", "--pretty=format:%h\t%ad\t%an\t%s", "--", ".")
            if out:
                self.git_log = [l.split("\t", 3) for l in out.splitlines() if l.count("\t") >= 3]

    def expand(self, s):
        if not s:
            return s
        def rep(m):
            k = m.group(1)
            if k in self.vars:
                return self.vars[k]
            return m.group(0)
        return re.sub(r"\$\{([^}]+)\}", rep, s)


def slug(s):
    s = re.sub(r"[^\w.\-]+", "_", s.strip())
    return re.sub(r"_+", "_", s).strip("_.") or "board"


# --------------------------------------------------------------------------- #
#  Netlist / BOM                                                               #
# --------------------------------------------------------------------------- #
FIELD_ALIASES = {
    "mpn": ["mpn", "manufacturer_part_number", "mfr part", "mfr. part #", "mfr_pn", "mfrpn", "part number",
            "manufacturer part number", "pn", "partnumber"],
    "manufacturer": ["manufacturer", "mfr", "mfr.", "manufacturer_name", "vendor"],
    "lcsc": ["lcsc", "lcsc part", "lcsc part #", "jlcpcb part #", "jlc", "lcsc_part"],
    "description": ["description", "desc", "ki_description"],
}


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def parse_netlist_xml(path):
    tree = ET.parse(path)
    root = tree.getroot()
    comps = []
    for c in root.iter("comp"):
        ref = c.get("ref", "")
        if ref.startswith("#"):
            continue
        fields = {}
        for f in c.iter("field"):
            fields[f.get("name", "")] = (f.text or "").strip()
        props = {}
        for p in c.findall("property"):
            props[p.get("name", "")] = p.get("value", "")
        low = {k.lower(): v for k, v in list(fields.items()) + list(props.items()) if v}

        def pick(key):
            for a in FIELD_ALIASES[key]:
                if low.get(a):
                    return low[a]
            return ""
        lib = c.find("libsource")
        desc = pick("description") or (lib.get("description", "") if lib is not None else "")
        dnp = ("dnp" in props) or low.get("dnp", "").lower() in ("1", "yes", "true", "dnp") \
            or (c.findtext("value") or "").strip().upper() in ("DNP", "DNF", "NOPOP")
        comps.append({
            "ref": ref,
            "value": (c.findtext("value") or "").strip(),
            "footprint": (c.findtext("footprint") or "").strip(),
            "mpn": pick("mpn"), "manufacturer": pick("manufacturer"), "lcsc": pick("lcsc"),
            "description": desc,
            "dnp": bool(dnp),
            "exclude": "exclude_from_bom" in props,
            "datasheet": (c.findtext("datasheet") or "").strip(),
        })
    sheets = []
    for s in root.iter("sheet"):
        tb = s.find("title_block")
        sheets.append({"number": int(s.get("number", "0") or 0), "name": s.get("name", ""),
                       "title": (tb.findtext("title") if tb is not None else "") or ""})
    sheets.sort(key=lambda x: x["number"])
    nets = len(list(root.iter("net")))
    return comps, sheets, nets


def group_bom(comps):
    groups = {}
    for c in comps:
        if c["exclude"]:
            continue
        key = (c["value"], c["footprint"], c["mpn"], c["manufacturer"], c["lcsc"], c["dnp"])
        groups.setdefault(key, []).append(c)
    rows = []
    for key, cs in groups.items():
        refs = sorted((c["ref"] for c in cs), key=natural_key)
        rows.append({"refs": refs, "qty": len(refs), "value": key[0],
                     "footprint": key[1].split(":")[-1], "footprint_full": key[1],
                     "mpn": key[2], "manufacturer": key[3], "lcsc": key[4], "dnp": key[5],
                     "description": cs[0]["description"]})
    rows.sort(key=lambda r: (r["dnp"], natural_key(r["refs"][0])))
    return rows


# --------------------------------------------------------------------------- #
#  Excellon reader                                                             #
# --------------------------------------------------------------------------- #
def parse_excellon(path):
    tools, hits, unit = {}, [], 1.0
    plated = "NPTH" not in Path(path).name.upper()
    cur, func = None, {}
    lastfunc = None
    for line in Path(path).read_text(errors="replace").splitlines():
        line = line.strip()
        if "TF.FileFunction" in line:
            plated = "NonPlated" not in line
        m = re.match(r";\s*#@!\s*TA\.AperFunction,(.*)", line)
        if m:
            lastfunc = m.group(1)
            continue
        if line.startswith("INCH"):
            unit = 25.4
        elif line.startswith("METRIC"):
            unit = 1.0
        m = re.match(r"^T(\d+)C([\d.]+)", line)
        if m:
            tools[m.group(1)] = float(m.group(2)) * unit
            func[m.group(1)] = lastfunc or ""
            continue
        m = re.match(r"^T(\d+)$", line)
        if m:
            cur = m.group(1)
            continue
        if cur and line.startswith(("X", "Y")):
            nums = re.findall(r"([XY])(-?[\d.]+)", line)
            p = {}
            pts = []
            for ax, v in nums:
                if ax in p:
                    pts.append(p)
                    p = dict(p)
                p[ax] = float(v) * unit
            pts.append(p)
            slot = "G85" in line
            coords = [(q.get("X", 0), -q.get("Y", 0)) for q in pts]
            hits.append({"tool": cur, "x": coords[0][0], "y": coords[0][1],
                         "x2": coords[-1][0] if slot else None, "y2": coords[-1][1] if slot else None})
    return {"tools": tools, "hits": hits, "plated": plated, "func": func}


# --------------------------------------------------------------------------- #
#  Styling                                                                     #
# --------------------------------------------------------------------------- #
THEME = {
    "ink": "#0F172A", "ink2": "#334155", "muted": "#64748B", "line": "#CBD5E1",
    "panel": "#F8FAFC", "panel2": "#EEF2F7", "accent": "#4F46E5", "accent2": "#0EA5E9",
    "ok": "#16A34A", "warn": "#D97706", "bad": "#DC2626", "board": "#F1F5F9",
}
DRILL_COLORS = ["#4F46E5", "#0EA5E9", "#16A34A", "#D97706", "#DC2626", "#9333EA",
                "#0D9488", "#DB2777", "#65A30D", "#EA580C", "#2563EB", "#7C3AED"]
LAYER_COLORS = {
    "F.Cu": "#C2410C", "B.Cu": "#1D4ED8", "In": "#15803D", "F.Mask": "#7C3AED", "B.Mask": "#0F766E",
    "F.Paste": "#B45309", "B.Paste": "#0369A1", "F.SilkS": "#0F172A", "B.SilkS": "#0F172A",
    "F.Silkscreen": "#0F172A", "B.Silkscreen": "#0F172A", "Edge.Cuts": "#0F172A",
}
MASK_RGB = {"green": (22, 94, 52), "red": (153, 27, 27), "blue": (30, 58, 138), "black": (24, 24, 27),
            "white": (235, 235, 235), "yellow": (202, 160, 20), "purple": (76, 29, 149),
            "matte green": (30, 84, 50), "matte black": (30, 30, 32)}
SILK_RGB = {"white": (245, 245, 245), "black": (20, 20, 20), "yellow": (240, 210, 60)}


def hex2rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


class Fonts:
    regular = "Helvetica"
    bold = "Helvetica-Bold"
    mono = "Courier"

    @classmethod
    def setup(cls):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        windir = os.environ.get("WINDIR", r"C:\Windows")
        cands = [
            ("Inter", ["~/.local/share/fonts/Inter-Regular.ttf", "/usr/share/fonts/truetype/inter/Inter-Regular.ttf",
                       "/Library/Fonts/Inter-Regular.ttf"],
             ["~/.local/share/fonts/Inter-Bold.ttf", "/usr/share/fonts/truetype/inter/Inter-Bold.ttf",
              "/Library/Fonts/Inter-Bold.ttf"]),
            ("SegoeUI", [os.path.join(windir, "Fonts", "segoeui.ttf")],
             [os.path.join(windir, "Fonts", "segoeuib.ttf")]),
            ("DejaVuSans", ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                            "/usr/share/fonts/dejavu/DejaVuSans.ttf"],
             ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"]),
        ]
        for name, regs, bolds in cands:
            r = next((os.path.expanduser(p) for p in regs if os.path.isfile(os.path.expanduser(p))), None)
            b = next((os.path.expanduser(p) for p in bolds if os.path.isfile(os.path.expanduser(p))), None)
            if r and b:
                try:
                    pdfmetrics.registerFont(TTFont(name, r))
                    pdfmetrics.registerFont(TTFont(name + "-Bold", b))
                    cls.regular, cls.bold = name, name + "-Bold"
                    break
                except Exception:
                    pass


# --------------------------------------------------------------------------- #
#  Layer plotting (KiCad SVG -> recolourable vector drawing)                   #
# --------------------------------------------------------------------------- #
class LayerCache:
    def __init__(self, kc, board, work):
        self.kc, self.board, self.work = kc, board, Path(work)
        self.svg = {}

    def svg_path(self, layer):
        if layer in self.svg:
            return self.svg[layer]
        out = self.work / ("layer_%s.svg" % layer.replace(".", "_"))
        args = ["pcb", "export", "svg", "-o", out, "-l", layer, "--black-and-white",
                "--exclude-drawing-sheet", "--page-size-mode", "1"]
        if self.kc.major >= 9:
            args.append("--mode-single")
        args.append(self.board.path)
        self.kc.run(*args)
        if not out.exists():  # some versions write into a folder
            c = list(self.work.glob("*%s*.svg" % layer.replace(".", "_")))
            if c:
                out = c[0]
        self.svg[layer] = out
        return out

    def path_count(self, layer):
        try:
            t = Path(self.svg_path(layer)).read_text(errors="replace")
            return t.count("<path") + t.count("<circle") + t.count("<polygon") + t.count("<rect")
        except Exception:
            return 0

    def drawing(self, layer, color):
        """reportlab Group in board-mm coordinates (Y down), recoloured."""
        from svglib.svglib import svg2rlg
        src = Path(self.svg_path(layer)).read_text(errors="replace")
        src = re.sub(r"#000000", color, src, flags=re.I)
        tmp = self.work / ("c_%s_%s.svg" % (layer.replace(".", "_"), color.strip("#")))
        tmp.write_text(src)
        d = svg2rlg(str(tmp))
        if d is None or not d.contents:
            return None, None
        g = d.contents[0]
        # svglib maps (x,y)mm -> (k*x, H - k*y); remember H to undo it
        t = g.transform
        return g, (t[0], t[5])


def place_group(g, gt, s, ox, oy, mirror=False):
    """Set group transform so board mm (x,y) lands at page (ox + s*x, oy - s*y)."""
    k, H = gt
    # page = M * svg ; svglib's own: drawing = (k*x, H - k*y). We bypass it.
    sx = -s if mirror else s
    g.transform = (sx, 0, 0, -s, ox, oy)
    return g


# --------------------------------------------------------------------------- #
#  Raster "photo" render (works on every KiCad version)                        #
# --------------------------------------------------------------------------- #
def render_photo(cache, board, holes, side, out_png, px_per_mm=None, max_px=2600):
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter
    import pypdfium2 as pdfium
    from reportlab.pdfgen import canvas as rlcanvas
    from reportlab.graphics.shapes import Drawing
    from reportlab.graphics import renderPDF

    x0, y0, x1, y1 = board.bbox
    m = 2.0
    W, H = (x1 - x0) + 2 * m, (y1 - y0) + 2 * m
    if px_per_mm is None:
        px_per_mm = min(40.0, max_px / max(W, H))
    pw, ph = int(W * px_per_mm), int(H * px_per_mm)
    mirror = side == "bottom"

    def to_px(p):
        x = (p[0] - x0 + m) * px_per_mm
        y = (p[1] - y0 + m) * px_per_mm
        return ((pw - x) if mirror else x, y)

    def raster(layer):
        if not layer or not board.layer_exists(layer):
            return np.zeros((ph, pw), dtype=float)
        g, gt = cache.drawing(layer, "#000000")
        if g is None:
            return np.zeros((ph, pw), dtype=float)
        s = 72.0 / 25.4
        buf = io.BytesIO()
        c = rlcanvas.Canvas(buf, pagesize=(W * s, H * s))
        if mirror:
            place_group(g, gt, s, (x1 + m) * s, (y1 + m) * s, mirror=False)
            g.transform = (-s, 0, 0, -s, (x1 + m) * s, (y1 + m) * s)
            # x: page = (x1+m - x)*s ; y: page = (y1+m - y)*s  -> top-down image flip handled below
        else:
            g.transform = (s, 0, 0, -s, (m - x0) * s, (y1 + m) * s)
        d = Drawing(W * s, H * s)
        d.add(g)
        renderPDF.draw(d, c, 0, 0)
        c.showPage()
        c.save()
        pdf = pdfium.PdfDocument(buf.getvalue())
        img = pdf[0].render(scale=px_per_mm * 25.4 / 72.0, grayscale=True).to_pil().convert("L")
        if img.size != (pw, ph):
            img = img.resize((pw, ph))
        return 1.0 - np.asarray(img, dtype=float) / 255.0

    f = "F" if side == "top" else "B"
    # board shape (even-odd fill of outline loops)
    bm = Image.new("L", (pw, ph), 0)
    for lp in board.loops:
        tmp = Image.new("L", (pw, ph), 0)
        ImageDraw.Draw(tmp).polygon([to_px(p) for p in lp], fill=255)
        bm = Image.fromarray(np.bitwise_xor(np.asarray(bm), np.asarray(tmp)))
    board_m = np.asarray(bm, dtype=float) / 255.0
    if not board.loops:
        board_m[:] = 1.0
    cu = raster(f + ".Cu")
    mask_open = raster(f + ".Mask")
    silk = raster(board.silk(side))
    mask_col = np.array(MASK_RGB.get(str(board.stack_color("Solder Mask", "Green")).lower(), MASK_RGB["green"]), float)
    silk_col = np.array(SILK_RGB.get(str(board.stack_color("Silk Screen", "White")).lower(), SILK_RGB["white"]), float)
    fin = (board.finish or "").lower()
    pad_col = np.array((200, 200, 205) if "hasl" in fin or "tin" in fin or "silver" in fin else (214, 175, 92), float)
    fr4 = np.array((196, 170, 110), float)

    img = np.zeros((ph, pw, 3), float)
    img[:] = fr4
    mcol = mask_col[None, None, :]
    lit = np.clip(mcol * 1.35 + 18, 0, 255)
    covered = (1 - mask_open)[..., None]
    img = img * (1 - covered) + covered * (mcol * (1 - cu[..., None]) + lit * cu[..., None])
    opened = mask_open[..., None]
    img = img * (1 - opened * cu[..., None]) + pad_col * (opened * cu[..., None])
    sk = (silk * (1 - mask_open))[..., None]
    img = img * (1 - sk) + silk_col * sk
    # holes
    hole = Image.new("L", (pw, ph), 0)
    hd = ImageDraw.Draw(hole)
    for hset in holes:
        for h in hset["hits"]:
            r = hset["tools"].get(h["tool"], 0.3) / 2 * px_per_mm
            a = to_px((h["x"], h["y"]))
            if h.get("x2") is not None:
                b = to_px((h["x2"], h["y2"]))
                hd.line([a, b], fill=255, width=int(2 * r))
                for q in (a, b):
                    hd.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=255)
            else:
                hd.ellipse([a[0] - r, a[1] - r, a[0] + r, a[1] + r], fill=255)
    hm = np.asarray(hole, float)[..., None] / 255.0
    img = img * (1 - hm) + np.array((38, 38, 42), float) * hm
    # subtle lighting gradient
    grad = np.linspace(1.06, 0.94, ph)[:, None, None]
    img = np.clip(img * grad, 0, 255)
    alpha = np.clip(board_m - np.asarray(hole, float) / 255.0 * 0.0, 0, 1)
    rgba = np.dstack([img, alpha[..., None] * 255]).astype("uint8")
    out = Image.fromarray(rgba, "RGBA")
    # drop shadow
    pad = int(6 * px_per_mm / 4) + 8
    canvas_img = Image.new("RGBA", (pw + 2 * pad, ph + 2 * pad), (0, 0, 0, 0))
    sh = Image.new("L", canvas_img.size, 0)
    sh.paste(Image.fromarray((alpha * 120).astype("uint8")), (pad + pad // 3, pad + pad // 2))
    sh = sh.filter(ImageFilter.GaussianBlur(pad / 2.5))
    shadow = Image.new("RGBA", canvas_img.size, (15, 23, 42, 0))
    shadow.putalpha(sh)
    canvas_img = Image.alpha_composite(canvas_img, shadow)
    canvas_img.alpha_composite(out, (pad, pad))
    canvas_img.save(out_png)
    return out_png


# --------------------------------------------------------------------------- #
#  PDF page kit                                                                #
# --------------------------------------------------------------------------- #
class Sheet:
    """A3 landscape modern drawing frame."""

    def __init__(self, path, meta, doc_title, total_pages_hint=None, size=None):
        self.total = total_pages_hint
        from reportlab.lib.pagesizes import A3, landscape
        from reportlab.pdfgen import canvas
        from reportlab.lib.units import mm
        self.mm = mm
        self.W, self.H = size or landscape(A3)
        self.c = canvas.Canvas(str(path), pagesize=(self.W, self.H))
        self.c.setTitle("%s - %s" % (meta["title"], doc_title))
        self.c.setAuthor(meta.get("company") or "kicad_release")
        self.c.setSubject(doc_title)
        self.c.setCreator("kicad_release.py %s" % __version__)
        self.meta = meta
        self.doc_title = doc_title
        self.page = 0
        self.pages = []  # names for TOC

    # colours ------------------------------------------------------------
    def col(self, h, fill=True, alpha=None):
        from reportlab.lib.colors import HexColor
        c = HexColor(h)
        if fill:
            self.c.setFillColor(c)
            if alpha is not None:
                self.c.setFillAlpha(alpha)
        else:
            self.c.setStrokeColor(c)
            if alpha is not None:
                self.c.setStrokeAlpha(alpha)

    def text(self, x, y, s, size=9, font=None, color=None, anchor="l"):
        c = self.c
        self.col(color or THEME["ink"])
        c.setFont(font or Fonts.regular, size)
        s = "" if s is None else str(s)
        if anchor == "r":
            c.drawRightString(x, y, s)
        elif anchor == "c":
            c.drawCentredString(x, y, s)
        else:
            c.drawString(x, y, s)

    def fit_text(self, s, width, size, font=None):
        from reportlab.pdfbase.pdfmetrics import stringWidth
        font = font or Fonts.regular
        s = str(s or "")
        if stringWidth(s, font, size) <= width:
            return s
        while s and stringWidth(s + "...", font, size) > width:
            s = s[:-1]
        return s + "..."

    def wrap(self, s, width, size, font=None):
        from reportlab.pdfbase.pdfmetrics import stringWidth
        font = font or Fonts.regular
        words, lines, cur = str(s).split(), [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if stringWidth(t, font, size) <= width:
                cur = t
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return lines

    def rrect(self, x, y, w, h, r=6, fill=None, stroke=None, lw=0.6):
        c = self.c
        if fill:
            self.col(fill)
        if stroke:
            self.col(stroke, fill=False)
            c.setLineWidth(lw)
        c.roundRect(x, y, w, h, r, stroke=1 if stroke else 0, fill=1 if fill else 0)

    # frame --------------------------------------------------------------
    def begin(self, section):
        mm = self.mm
        c = self.c
        self.page += 1
        self.pages.append(section)
        c.bookmarkPage("p%d" % self.page)
        c.addOutlineEntry(section, "p%d" % self.page, level=0)
        W, H = self.W, self.H
        self.col("#FFFFFF")
        c.rect(0, 0, W, H, stroke=0, fill=1)
        # header band
        hb = 20 * mm
        self.col(THEME["ink"])
        c.rect(0, H - hb, W, hb, stroke=0, fill=1)
        self.col(THEME["accent"])
        c.rect(0, H - hb - 1.2 * mm, W * 0.32, 1.2 * mm, stroke=0, fill=1)
        self.col(THEME["accent2"])
        c.rect(W * 0.32, H - hb - 1.2 * mm, W * 0.18, 1.2 * mm, stroke=0, fill=1)
        self.text(12 * mm, H - 11 * mm, self.meta["title"], 18, Fonts.bold, "#FFFFFF")
        self.text(12 * mm, H - 16.5 * mm, "%s  \u00b7  %s" % (self.doc_title.upper(), section),
                  8.5, Fonts.regular, "#A5B4FC")
        # chips on the right
        x = W - 12 * mm
        for label, val in (("SHEET", ("%d / %d" % (self.page, self.total)) if self.total else "%d" % self.page), ("DATE", self.meta["date"]),
                           ("REV", self.meta["rev"])):
            from reportlab.pdfbase.pdfmetrics import stringWidth
            w = max(stringWidth(val, Fonts.bold, 11), stringWidth(label, Fonts.regular, 6)) + 8 * mm
            x -= w
            self.rrect(x, H - 16 * mm, w - 2 * mm, 12 * mm, r=4, fill="#1E293B")
            self.text(x + (w - 2 * mm) / 2, H - 8 * mm, label, 6, Fonts.regular, "#94A3B8", "c")
            self.text(x + (w - 2 * mm) / 2, H - 13 * mm, val, 11, Fonts.bold, "#FFFFFF", "c")
        self._footer()
        # body box
        self.body = self.body_rect()

    def _footer(self):
        mm = self.mm
        c = self.c
        W = self.W
        y0, h = 8 * mm, 13 * mm
        self.rrect(12 * mm, y0, W - 24 * mm, h, r=5, fill=THEME["panel"], stroke=THEME["line"])
        cells = [("PROJECT", self.meta["title"], 2.2), ("DOCUMENT", self.doc_title, 1.6),
                 ("REVISION", self.meta["rev"], 0.8), ("DATE", self.meta["date"], 1.0),
                 ("VERSION", self.meta.get("git") or "-", 1.6),
                 ("COMPANY", self.meta.get("company") or "-", 2.0),
                 ("BOARD", self.meta.get("board_size", "-"), 1.3)]
        tot = sum(w for _, _, w in cells)
        x = 12 * mm
        full = W - 24 * mm
        for i, (lab, val, w) in enumerate(cells):
            cw = full * w / tot
            if i:
                self.col(THEME["line"], fill=False)
                c.setLineWidth(0.5)
                c.line(x, y0 + 2 * mm, x, y0 + h - 2 * mm)
            self.text(x + 3 * mm, y0 + h - 4.5 * mm, lab, 5.8, Fonts.regular, THEME["muted"])
            self.text(x + 3 * mm, y0 + 3 * mm, self.fit_text(val, cw - 6 * mm, 9, Fonts.bold), 9, Fonts.bold)
            x += cw
        self.text(W - 12 * mm, 4 * mm, "Generated by kicad_release.py \u00b7 %s" % self.meta.get("generated", ""),
                  5.5, Fonts.regular, THEME["muted"], "r")

    def body_rect(self):
        mm = self.mm
        return (12 * mm, 26 * mm, self.W - 24 * mm, self.H - 20 * mm - 6 * mm - 26 * mm)

    def end(self):
        self.c.showPage()

    def save(self):
        self.c.save()

    # cards --------------------------------------------------------------
    def card(self, x, y_top, w, title, lines_h):
        """Draw a card; returns (inner_x, inner_top, inner_w, bottom_y)."""
        mm = self.mm
        h = lines_h + 11 * mm
        self.rrect(x, y_top - h, w, h, r=6, fill=THEME["panel"], stroke=THEME["line"])
        self.col(THEME["accent"])
        self.c.rect(x, y_top - 8.6 * mm, 1.2 * mm, 4.8 * mm, stroke=0, fill=1)
        self.text(x + 4 * mm, y_top - 7 * mm, title.upper(), 7.5, Fonts.bold, THEME["ink2"])
        return x + 4 * mm, y_top - 11 * mm, w - 8 * mm, y_top - h

    def kv_card(self, x, y_top, w, title, rows, size=8):
        mm = self.mm
        lh = size * 1.55
        ix, iy, iw, bottom = self.card(x, y_top, w, title, len(rows) * lh + 1 * mm)
        for i, (k, v) in enumerate(rows):
            yy = iy - i * lh - size * 0.7
            self.text(ix, yy, k, size, Fonts.regular, THEME["muted"])
            self.text(ix + iw, yy, self.fit_text(v, iw * 0.62, size, Fonts.bold), size, Fonts.bold,
                      THEME["ink"], "r")
        return bottom - 4 * mm

    def list_card(self, x, y_top, w, title, items, size=7.6, numbered=True):
        mm = self.mm
        lh = size * 1.38
        wrapped = []
        for i, it in enumerate(items):
            ls = self.wrap(it, w - 8 * mm - 6 * mm, size)
            wrapped.append(ls or [""])
        total = sum(len(l) for l in wrapped) * lh + len(items) * 1.2
        ix, iy, iw, bottom = self.card(x, y_top, w, title, total + 1 * mm)
        yy = iy - size * 0.75
        for i, ls in enumerate(wrapped):
            if numbered:
                self.rrect(ix - 0.3 * mm, yy - 1.0 * mm, 4.2 * mm, 3.6 * mm, r=1.6, fill=THEME["accent"])
                self.text(ix + 1.8 * mm, yy - 0.1 * mm, str(i + 1), 5.6, Fonts.bold, "#FFFFFF", "c")
            else:
                self.col(THEME["accent"])
                self.c.circle(ix + 1.2 * mm, yy + 0.8 * mm, 0.7 * mm, stroke=0, fill=1)
            for j, l in enumerate(ls):
                self.text(ix + 6 * mm, yy, l, size, Fonts.regular, THEME["ink2"])
                yy -= lh
            yy -= 1.2
        return bottom - 4 * mm

    def badge(self, x, y, s, fg="#FFFFFF", bg=None, size=7):
        from reportlab.pdfbase.pdfmetrics import stringWidth
        mm = self.mm
        w = stringWidth(s, Fonts.bold, size) + 5 * mm
        self.rrect(x, y, w, size + 3.2 * mm / 1.0 - 2, r=(size + 4) / 2, fill=bg or THEME["accent"])
        self.text(x + w / 2, y + 2.3 * mm - 1, s, size, Fonts.bold, fg, "c")
        return w


# --------------------------------------------------------------------------- #
#  The release builder                                                         #
# --------------------------------------------------------------------------- #
class Release:
    def __init__(self, args):
        self.args = args
        cfg = {}
        cfgp = Path(args.config) if args.config else None
        self.prj = Project(args.project, cfg)
        if cfgp is None:
            for cand in (self.prj.dir / "kicad_release.json", self.prj.dir / "release.json"):
                if cand.exists():
                    cfgp = cand
        if cfgp and cfgp.exists():
            cfg = json.loads(cfgp.read_text(encoding="utf-8"))
        self.cfg = cfg
        self.prj.cfg = cfg
        cli = find_kicad_cli(args.kicad_cli)
        if not cli:
            sys.exit("kicad-cli not found. Install KiCad 8, 9 or 10 (see setup scripts) or pass --kicad-cli.")
        self.kc = KiCad(cli)
        if not self.prj.pcb.exists():
            sys.exit("No board file: %s" % self.prj.pcb)
        self.board = Board(self.prj.pcb)
        b = self.board
        stb = {}
        if self.prj.sch.exists():
            try:
                tb = sfind(sexp_parse(self.prj.sch.read_text(encoding="utf-8", errors="replace")), "title_block") or []
                stb = {k: sval(tb, k, "") for k in ("title", "rev", "date", "company")}
            except Exception:
                pass
        title = cfg.get("title") or self.prj.expand(b.title) or self.prj.expand(stb.get("title")) or self.prj.name
        rev = (cfg.get("revision") or self.prj.expand(b.rev) or self.prj.expand(stb.get("rev"))
               or self.prj.vars.get("REVISION") or "A")
        b.company = b.company or stb.get("company", "")
        today = _dt.date.today().isoformat()
        self.meta = {
            "title": title,
            "rev": rev,
            "date": today,
            "company": cfg.get("company") or self.prj.expand(b.company) or "",
            "git": self.prj.git_desc or "",
            "board_size": "%.2f \u00d7 %.2f mm" % (b.width, b.height),
            "generated": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        name = args.name or "%s_Rev%s_%s%s" % (slug(title), slug(rev), today,
                                               ("_" + slug(self.prj.git_desc)) if self.prj.git_desc else "")
        base = Path(args.out).resolve() if args.out else self.prj.dir / "release"
        self.base = base
        self.out = base / name
        self.name = name
        self.short = slug(title)
        if self.out.exists():
            shutil.rmtree(self.out)
        self.d = {}
        for key, rel in [("docs", "00_Documents"), ("renders", "01_Renders"),
                         ("plot_asm", "02_Plots/Assembly"), ("plot_fab", "02_Plots/Fab"),
                         ("plot_layers", "02_Plots/Layers"), ("3d", "03_3D"),
                         ("gerbers", "04_Production/Gerbers"), ("drill", "04_Production/Drill"),
                         ("bom", "04_Production/BOM"), ("netlist", "04_Production/Netlist"),
                         ("pnp", "04_Production/PnP"), ("prod", "04_Production"),
                         ("reports", "05_Reports")]:
            p = self.out / rel
            p.mkdir(parents=True, exist_ok=True)
            self.d[key] = p
        self.work = Path(tempfile.mkdtemp(prefix="kicad_release_"))
        self.cache = LayerCache(self.kc, b, self.work)
        self.comps, self.sheets, self.bom = [], [], []
        self.holes = []
        self.renders = {}
        self.checks = {}
        self.check_errors = {}  # check name -> number of errors, None if the report is unreadable

    # ------------------------------------------------------------------ run
    def run(self):
        Fonts.setup()
        b = self.board
        print("kicad_release %s  |  %s" % (__version__, self.kc.version_str))
        print("Project : %s" % self.prj.pro)
        print("Output  : %s" % self.out)
        Log.head("Checks")
        self.erc()
        self.drc()
        Log.head("Production data")
        self.netlist()
        self.bom_files()
        self.gerbers()
        self.drill()
        self.pnp()
        self.ipc2581()
        self.odb()
        self.zip_gerbers()
        Log.head("3D")
        self.step_model()
        self.renders_3d()
        self.renders_2d()
        Log.head("Documents")
        self.layer_plots()
        self.schematic_pdf()
        self.assembly_pdf()
        self.fab_pdf()
        self.ibom()
        Log.head("Packaging")
        self.readme()
        self.package()
        shutil.rmtree(self.work, ignore_errors=True)
        self.write_summary()
        bad = [s for s in Log.steps if s[1] == "FAILED"]
        print("\nDone: %s" % self.out)
        if bad:
            print("%d step(s) failed: %s" % (len(bad), ", ".join(s[0] for s in bad)))
        failed = bool(bad and self.args.strict)
        if self.args.fail_on_errors:
            for check, n in self.check_errors.items():
                if n is None:
                    print("%s failed: no readable report" % check)
                    failed = True
                elif n:
                    print("%s failed: %d error(s), see 05_Reports" % (check, n))
                    failed = True
        return 1 if failed else 0

    # ------------------------------------------------------------------ checks
    @step("ERC report")
    def erc(self):
        if self.kc.major < 8:
            raise SkipStep("needs KiCad 8+")
        if not self.prj.sch.exists():
            raise SkipStep("no schematic")
        out = self.d["reports"] / ("%s-ERC.json" % self.short)
        self.kc.run("sch", "erc", "--format", "json", "--severity-all", "-o", out, self.prj.sch, check=False)
        self.kc.run("sch", "erc", "--severity-all", "-o", out.with_suffix(".rpt"), self.prj.sch, check=False)
        self.checks["ERC"] = self._count_violations("ERC", out)
        return self.checks["ERC"]

    @step("DRC report")
    def drc(self):
        if self.kc.major < 8:
            raise SkipStep("needs KiCad 8+")
        out = self.d["reports"] / ("%s-DRC.json" % self.short)
        par = ["--schematic-parity"] if self.prj.sch.exists() else []
        self.kc.run("pcb", "drc", "--format", "json", "--severity-all", *par, "-o", out, self.prj.pcb, check=False)
        self.kc.run("pcb", "drc", "--severity-all", *par, "-o", out.with_suffix(".rpt"), self.prj.pcb, check=False)
        self.checks["DRC"] = self._count_violations("DRC", out)
        return self.checks["DRC"]

    def _count_violations(self, check, path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            self.check_errors[check] = None
            return "see report"
        counts = {"error": 0, "warning": 0, "excluded": 0}
        def walk(v):
            if isinstance(v, dict):
                if "severity" in v and "type" in v:
                    # violations the designer excluded in KiCad are accepted, not errors
                    sev = "excluded" if v.get("excluded") else v["severity"]
                    counts[sev] = counts.get(sev, 0) + 1
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)
        walk(data)
        self.check_errors[check] = counts["error"]
        res = "%d errors, %d warnings" % (counts["error"], counts["warning"])
        return res + (", %d excluded" % counts["excluded"] if counts["excluded"] else "")

    # ------------------------------------------------------------------ data
    @step("Netlist (KiCad + XML)")
    def netlist(self):
        if not self.prj.sch.exists():
            raise SkipStep("no schematic")
        n = self.d["netlist"]
        self.kc.run("sch", "export", "netlist", "-o", n / ("%s.net" % self.short), self.prj.sch)
        xml = n / ("%s.xml" % self.short)
        self.kc.run("sch", "export", "netlist", "--format", "kicadxml", "-o", xml, self.prj.sch)
        try:
            self.kc.run("sch", "export", "netlist", "--format", "spice", "-o",
                        n / ("%s.cir" % self.short), self.prj.sch, check=False)
        except Exception:
            pass
        self.comps, self.sheets, nets = parse_netlist_xml(xml)
        return "%d parts, %d nets, %d sheets" % (len(self.comps), nets, len(self.sheets))

    def _pcb_comps(self):
        """Fallback component list from the board if no schematic."""
        out = []
        for f in self.board.footprints:
            if not f.ref or f.ref.startswith("#") or "exclude_from_bom" in f.attrs:
                continue
            out.append({"ref": f.ref, "value": f.value, "footprint": f.fpid, "mpn": f.props.get("MPN", ""),
                        "manufacturer": f.props.get("Manufacturer", ""), "lcsc": f.props.get("LCSC", ""),
                        "description": f.props.get("Description", ""), "dnp": f.dnp, "exclude": False,
                        "datasheet": ""})
        return out

    @step("BOM (grouped CSV, JLCPCB CSV, per-part CSV)")
    def bom_files(self):
        comps = self.comps or self._pcb_comps()
        # parts that exist on the PCB only
        on_pcb = {f.ref for f in self.board.footprints}
        fp_dnp = {f.ref for f in self.board.footprints if f.dnp}
        for c in comps:
            if c["ref"] in fp_dnp:
                c["dnp"] = True
        self.comps = comps
        self.bom = group_bom(comps)
        bd = self.d["bom"]
        with open(bd / ("%s-BOM.csv" % self.short), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Item", "Qty", "References", "Value", "Footprint", "Manufacturer", "MPN", "LCSC",
                        "Description", "Populate"])
            for i, r in enumerate(self.bom, 1):
                w.writerow([i, r["qty"], ", ".join(r["refs"]), r["value"], r["footprint"], r["manufacturer"],
                            r["mpn"], r["lcsc"], r["description"], "DNP" if r["dnp"] else "Yes"])
        with open(bd / ("%s-BOM-JLCPCB.csv" % self.short), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #"])
            for r in self.bom:
                if not r["dnp"]:
                    w.writerow([r["value"], ",".join(r["refs"]), r["footprint"], r["lcsc"]])
        with open(bd / ("%s-BOM-per-part.csv" % self.short), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Reference", "Value", "Footprint", "Manufacturer", "MPN", "LCSC", "DNP", "On PCB",
                        "Datasheet"])
            for c in sorted(comps, key=lambda c: natural_key(c["ref"])):
                w.writerow([c["ref"], c["value"], c["footprint"], c["manufacturer"], c["mpn"], c["lcsc"],
                            "DNP" if c["dnp"] else "", "yes" if c["ref"] in on_pcb else "NO", c["datasheet"]])
        if self.kc.major >= 8 and self.prj.sch.exists():
            self.kc.run("sch", "export", "bom", "-o", bd / ("%s-BOM-kicad.csv" % self.short), self.prj.sch,
                        check=False)
        fitted = sum(r["qty"] for r in self.bom if not r["dnp"])
        return "%d lines, %d placements, %d DNP" % (len(self.bom), fitted,
                                                     sum(r["qty"] for r in self.bom if r["dnp"]))

    def fab_layers(self):
        b = self.board
        names = list(b.copper)
        for l in ("F.Paste", "B.Paste", "F.SilkS", "F.Silkscreen", "B.SilkS", "B.Silkscreen",
                  "F.Mask", "B.Mask", "Edge.Cuts"):
            if l in b.layer_names and l not in names:
                names.append(l)
        return names

    @step("Gerbers")
    def gerbers(self):
        g = self.d["gerbers"]
        layers = self.fab_layers()
        args = ["pcb", "export", "gerbers", "-o", str(g) + os.sep, "-l", ",".join(layers),
                "--subtract-soldermask"]
        self.kc.run(*args, self.prj.pcb)
        n = len(list(g.glob("*")))
        if n == 0:
            raise RuntimeError("no gerber files produced")
        return "%d files" % n

    @step("Drill files + drill maps")
    def drill(self):
        g = self.d["gerbers"]
        self.kc.run("pcb", "export", "drill", "-o", str(g) + os.sep, "--format", "excellon",
                    "--drill-origin", "absolute", "--excellon-units", "mm", "--excellon-zeros-format",
                    "decimal", "--excellon-oval-format", "alternate", "--excellon-separate-th", "--generate-map", "--map-format", "pdf",
                    self.prj.pcb)
        for f in g.glob("*.pdf"):
            shutil.move(str(f), self.d["plot_fab"] / f.name)
        self.holes = [parse_excellon(f) for f in sorted(g.glob("*.drl"))]
        for f in g.glob("*.drl"):
            shutil.copy2(f, self.d["drill"] / f.name)
        n = sum(len(h["hits"]) for h in self.holes)
        return "%d holes, %d tools" % (n, sum(len(h["tools"]) for h in self.holes))

    @step("Pick & place (CSV, JLCPCB CPL)")
    def pnp(self):
        p = self.d["pnp"]
        allf = p / ("%s-pos-all.csv" % self.short)
        self.kc.run("pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both",
                    "-o", allf, self.prj.pcb)
        for side in ("front", "back"):
            self.kc.run("pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", side,
                        "-o", p / ("%s-pos-%s.csv" % (self.short, "top" if side == "front" else "bottom")),
                        self.prj.pcb)
        dnp = {c["ref"] for c in self.comps if c["dnp"]}
        rows = list(csv.DictReader(open(allf, encoding="utf-8")))
        with open(p / ("%s-CPL-JLCPCB.csv" % self.short), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
            for r in rows:
                if r.get("Ref") in dnp:
                    continue
                w.writerow([r.get("Ref"), r.get("PosX") + "mm", r.get("PosY") + "mm",
                            "Top" if r.get("Side", "top").lower().startswith("t") else "Bottom", r.get("Rot")])
        # test points
        tps = []
        for f in self.board.footprints:
            if re.match(r"^TP\d", f.ref or "") or "testpoint" in (f.fpid or "").lower():
                net = next((pd["net"] for pd in f.pads if pd["net"]), "")
                tps.append((f.ref, net, f.x, f.y, f.side))
        self.testpoints = sorted(tps, key=lambda t: natural_key(t[0]))
        if tps:
            with open(p / ("%s-testpoints.csv" % self.short), "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["TestPoint", "Net", "X (mm)", "Y (mm)", "Side"])
                for t in self.testpoints:
                    w.writerow([t[0], t[1], "%.3f" % t[2], "%.3f" % t[3], t[4]])
        return "%d placements%s" % (len(rows), (", %d test points" % len(tps)) if tps else "")

    @step("IPC-2581")
    def ipc2581(self):
        if self.kc.major < 8:
            raise SkipStep("needs KiCad 8+")
        self.kc.run("pcb", "export", "ipc2581", "-o", self.d["prod"] / ("%s-IPC2581.xml" % self.short),
                    self.prj.pcb)

    @step("ODB++")
    def odb(self):
        if self.kc.major < 9:
            raise SkipStep("needs KiCad 9+")
        self.kc.run("pcb", "export", "odb", "-o", self.d["prod"] / ("%s-ODB.zip" % self.short), self.prj.pcb)

    @step("Gerber + drill zip for the fab")
    def zip_gerbers(self):
        z = self.d["prod"] / ("%s-Gerbers.zip" % self.name)
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(self.d["gerbers"].iterdir()):
                zf.write(f, f.name)
        return z.name

    # ------------------------------------------------------------------ 3D
    @step("STEP model")
    def step_model(self):
        o = self.d["3d"] / ("%s.step" % self.name)
        args = ["pcb", "export", "step", "--force", "--subst-models", "-o", o]
        if self.kc.major >= 9 and self.cfg.get("step_include_copper", True):
            args += ["--include-silkscreen", "--include-soldermask", "--include-pads", "--include-tracks"]
        r = self.kc.run(*args, self.prj.pcb, check=False, timeout=3600)
        if not o.exists():
            # retry without optional extras
            self.kc.run("pcb", "export", "step", "--force", "--subst-models", "-o", o, self.prj.pcb, timeout=3600)
        self.kc.run("pcb", "export", "step", "--force", "--board-only", "-o",
                    self.d["3d"] / ("%s-board-only.step" % self.name), self.prj.pcb, check=False)
        return "%.1f MB" % (o.stat().st_size / 1e6)

    @step("3D renders (top, bottom, isometric)")
    def renders_3d(self):
        if self.kc.major < 9:
            raise SkipStep("kicad-cli pcb render needs KiCad 9+ (photo-style 2D renders are made instead)")
        r = self.d["renders"]
        views = [("top", ["--side", "top"]), ("bottom", ["--side", "bottom"]),
                 ("iso_top", ["--side", "top", "--rotate", "-45,0,45", "--perspective", "--zoom", "0.9"]),
                 ("iso_bottom", ["--side", "bottom", "--rotate", "45,0,-45", "--perspective", "--zoom", "0.9"])]
        done = 0
        for name, extra in views:
            o = r / ("%s-3D-%s.png" % (self.short, name))
            for q in ("high", "basic"):
                self.kc.run("pcb", "render", "-o", o, "--width", "2400", "--height", "1600", "--quality", q,
                            "--background", "transparent", "--floor", *extra, self.prj.pcb, check=False,
                            timeout=1800)
                if not o.exists():
                    self.kc.run("pcb", "render", "-o", o, "--width", "2400", "--height", "1600", "--quality", q,
                                *extra, self.prj.pcb, check=False, timeout=1800)
                if o.exists():
                    break
            if o.exists():
                self.renders[name] = o
                done += 1
        if not done:
            raise RuntimeError("pcb render produced nothing (needs an OpenGL capable session)")
        return "%d views" % done

    @step("Photo-style 2D renders")
    def renders_2d(self):
        r = self.d["renders"]
        made = []
        for side in ("top", "bottom"):
            o = r / ("%s-2D-%s.png" % (self.short, side))
            render_photo(self.cache, self.board, self.holes, side, o)
            self.renders.setdefault("photo_" + side, o)
            made.append(o.name)
        return ", ".join(made)

    def hero(self, side="top"):
        for k in ("iso_top" if side == "top" else "iso_bottom", side, "photo_" + side, "photo_top"):
            if k in self.renders and Path(self.renders[k]).exists():
                return self.renders[k]
        return None

    # ------------------------------------------------------------------ layer plots
    @step("Per-layer vector plots (PDF + SVG)")
    def layer_plots(self):
        d = self.d["plot_layers"]
        n = 0
        for l in self.fab_layers() + [x for x in ("F.Fab", "B.Fab", "Dwgs.User", "Cmts.User")
                                      if x in self.board.layer_names]:
            o = d / ("%s-%s.pdf" % (self.short, l.replace(".", "_")))
            args = ["pcb", "export", "pdf", "-o", o, "-l", l + ",Edge.Cuts" if l != "Edge.Cuts" else l,
                    "--include-border-title"]
            if self.kc.major >= 9:
                args.append("--mode-single")
            self.kc.run(*args, self.prj.pcb, check=False)
            if o.exists():
                n += 1
        return "%d layers" % n

    # ------------------------------------------------------------------ drawing helpers
    def draw_board(self, sh, area, layers, side="top", fill=True, edge_w=1.0, margin_mm=4.0, dims=False,
                   holes=False, dnp=False, include_parts=False):
        """Draw a board view into area=(x,y,w,h) [pt]. layers: list of (layer, colour)."""
        from reportlab.graphics.shapes import Drawing
        from reportlab.graphics import renderPDF
        b = self.board
        mm = sh.mm
        c = sh.c
        ax, ay, aw, ah = area
        x0, y0, x1, y1 = self.view_bbox(side, include_parts)
        extra = 14.0 if dims else 0.0
        bw, bh = (x1 - x0) + 2 * margin_mm + extra, (y1 - y0) + 2 * margin_mm + extra
        s = min(aw / bw, ah / bh)
        mirror = side == "bottom"
        # board centre at area centre (shift right/up for dimensions)
        cx = ax + aw / 2 + (extra * s / 2 if dims else 0)
        cy = ay + ah / 2 + (extra * s / 2 if dims else 0)
        bcx, bcy = (x0 + x1) / 2, (y0 + y1) / 2

        def P(x, y):
            dx = (x - bcx) * s
            return (cx - dx if mirror else cx + dx, cy - (y - bcy) * s)
        ox = cx + bcx * s if mirror else cx - bcx * s
        oy = cy + bcy * s
        c.saveState()
        p = c.beginPath()
        p.rect(ax, ay, aw, ah)
        c.clipPath(p, stroke=0, fill=0)
        # board fill
        if fill and b.loops:
            path = c.beginPath()
            for lp in b.loops:
                q = [P(*pt) for pt in lp]
                path.moveTo(*q[0])
                for pt in q[1:]:
                    path.lineTo(*pt)
                path.close()
            sh.col(THEME["board"])
            c.drawPath(path, stroke=0, fill=1, fillMode=0)  # even-odd
        for layer, colr in layers:
            if not layer or not b.layer_exists(layer):
                continue
            g, gt = self.cache.drawing(layer, colr)
            if g is None:
                continue
            g.transform = (-s if mirror else s, 0, 0, -s, ox, oy)
            d = Drawing(sh.W, sh.H)
            d.add(g)
            renderPDF.draw(d, c, 0, 0)
        # crisp outline on top
        if b.loops:
            sh.col(THEME["ink"], fill=False)
            c.setLineWidth(edge_w)
            c.setLineJoin(1)
            for lp in b.loops:
                q = [P(*pt) for pt in lp]
                path = c.beginPath()
                path.moveTo(*q[0])
                for pt in q[1:]:
                    path.lineTo(*pt)
                path.close()
                c.drawPath(path, stroke=1, fill=0)
        if dnp:
            for f in b.footprints:
                if f.side != side or f.ref not in self.dnp_refs or not f.crtyd:
                    continue
                a = P(f.crtyd[0], f.crtyd[1])
                bb = P(f.crtyd[2], f.crtyd[3])
                rx, ry = min(a[0], bb[0]), min(a[1], bb[1])
                rw, rh = abs(a[0] - bb[0]), abs(a[1] - bb[1])
                sh.col(THEME["bad"], alpha=0.16)
                c.rect(rx, ry, rw, rh, stroke=0, fill=1)
                sh.col(THEME["bad"], fill=False, alpha=1)
                c.setFillAlpha(1)
                c.setLineWidth(0.9)
                c.rect(rx, ry, rw, rh, stroke=1, fill=0)
                c.line(rx, ry, rx + rw, ry + rh)
                c.line(rx, ry + rh, rx + rw, ry)
        if holes:
            self._draw_holes(sh, P, s)
        c.restoreState()
        if dims:
            self._draw_dims(sh, P, s, mirror)
        return s, P

    def view_bbox(self, side, include_parts):
        b = self.board
        x0, y0, x1, y1 = b.bbox
        if include_parts:
            for f in b.footprints:
                if f.side == side and f.crtyd:
                    x0, y0 = min(x0, f.crtyd[0]), min(y0, f.crtyd[1])
                    x1, y1 = max(x1, f.crtyd[2]), max(y1, f.crtyd[3])
        return x0, y0, x1, y1

    def drill_tools(self):
        """Merged tool table: list of dicts with symbol index."""
        tools = []
        for hs in self.holes:
            for t, dia in sorted(hs["tools"].items(), key=lambda kv: kv[1]):
                hits = [h for h in hs["hits"] if h["tool"] == t]
                if not hits:
                    continue
                f = hs["func"].get(t, "")
                kind = "Via" if "Via" in f else ("Slot" if any(h["x2"] is not None for h in hits) else
                                                 ("Mech." if not hs["plated"] else "Component"))
                tools.append({"dia": dia, "plated": hs["plated"], "count": len(hits), "hits": hits,
                              "kind": kind})
        tools.sort(key=lambda t: (not t["plated"], t["dia"]))
        for i, t in enumerate(tools):
            t["sym"] = i
            t["color"] = DRILL_COLORS[i % len(DRILL_COLORS)]
        return tools

    def _symbol(self, c, x, y, r, idx):
        shape = idx % 8
        if shape == 0:
            c.circle(x, y, r, stroke=1, fill=0)
            c.line(x - r, y, x + r, y)
            c.line(x, y - r, x, y + r)
        elif shape == 1:
            c.rect(x - r, y - r, 2 * r, 2 * r, stroke=1, fill=0)
        elif shape == 2:
            p = c.beginPath(); p.moveTo(x, y + r); p.lineTo(x + r, y - r * 0.8); p.lineTo(x - r, y - r * 0.8); p.close()
            c.drawPath(p, stroke=1, fill=0)
        elif shape == 3:
            p = c.beginPath(); p.moveTo(x, y + r); p.lineTo(x + r, y); p.lineTo(x, y - r); p.lineTo(x - r, y); p.close()
            c.drawPath(p, stroke=1, fill=0)
        elif shape == 4:
            c.line(x - r, y - r, x + r, y + r)
            c.line(x - r, y + r, x + r, y - r)
        elif shape == 5:
            c.circle(x, y, r, stroke=1, fill=1)
        elif shape == 6:
            p = c.beginPath()
            for k in range(7):
                a = math.pi / 3 * k
                (p.moveTo if k == 0 else p.lineTo)(x + r * math.cos(a), y + r * math.sin(a))
            c.drawPath(p, stroke=1, fill=0)
        else:
            c.circle(x, y, r, stroke=1, fill=0)
            c.circle(x, y, r * 0.35, stroke=0, fill=1)

    def _draw_holes(self, sh, P, s):
        c = sh.c
        for t in self.drill_tools():
            sh.col(t["color"], fill=False)
            sh.col(t["color"])
            c.setLineWidth(0.55)
            r = max(t["dia"] / 2 * s, 1.6)
            for h in t["hits"]:
                x, y = P(h["x"], h["y"])
                if h["x2"] is not None:
                    x2, y2 = P(h["x2"], h["y2"])
                    c.setLineWidth(max(t["dia"] * s, 1))
                    sh.col(t["color"], fill=False, alpha=0.35)
                    c.line(x, y, x2, y2)
                    c.setStrokeAlpha(1)
                    c.setLineWidth(0.55)
                self._symbol(c, x, y, r, t["sym"])

    def _draw_dims(self, sh, P, s, mirror):
        mm = sh.mm
        c = sh.c
        x0, y0, x1, y1 = self.board.bbox
        sh.col(THEME["accent"], fill=False)
        sh.col(THEME["accent"])
        c.setLineWidth(0.6)

        def arrow(xa, ya, xb, yb, label, vertical=False):
            c.line(xa, ya, xb, yb)
            for (px, py, dx, dy) in ((xa, ya, xb - xa, yb - ya), (xb, yb, xa - xb, ya - yb)):
                L = math.hypot(dx, dy) or 1
                ux, uy = dx / L, dy / L
                a = 2.2 * mm
                p = c.beginPath()
                p.moveTo(px, py)
                p.lineTo(px + ux * a - uy * a * 0.35, py + uy * a + ux * a * 0.35)
                p.lineTo(px + ux * a + uy * a * 0.35, py + uy * a - ux * a * 0.35)
                p.close()
                c.drawPath(p, stroke=0, fill=1)
            mx, my = (xa + xb) / 2, (ya + yb) / 2
            from reportlab.pdfbase.pdfmetrics import stringWidth
            tw = stringWidth(label, Fonts.bold, 9) + 4 * mm
            c.saveState()
            c.translate(mx, my)
            if vertical:
                c.rotate(90)
            sh.rrect(-tw / 2, -2.6 * mm, tw, 5.2 * mm, r=2.6 * mm, fill="#FFFFFF", stroke=THEME["accent"])
            sh.text(0, -1.1 * mm, label, 9, Fonts.bold, THEME["accent"], "c")
            c.restoreState()
            sh.col(THEME["accent"])
        # horizontal (below board)
        a, b = P(x0, y1), P(x1, y1)
        yb = min(a[1], b[1]) - 9 * mm
        c.setDash(1, 2)
        c.line(a[0], a[1], a[0], yb - 1.5 * mm)
        c.line(b[0], b[1], b[0], yb - 1.5 * mm)
        c.setDash()
        arrow(min(a[0], b[0]), yb, max(a[0], b[0]), yb, "%.2f mm" % (x1 - x0))
        # vertical (left of board)
        a, b = P(x0, y0), P(x0, y1)
        if mirror:
            a, b = P(x1, y0), P(x1, y1)
        xl = min(a[0], b[0]) - 9 * mm
        c.setDash(1, 2)
        c.line(a[0], a[1], xl - 1.5 * mm, a[1])
        c.line(b[0], b[1], xl - 1.5 * mm, b[1])
        c.setDash()
        arrow(xl, min(a[1], b[1]), xl, max(a[1], b[1]), "%.2f mm" % (y1 - y0), vertical=True)
        # origin marker
        ox, oy = P(x0, y1)
        sh.col(THEME["ink2"], fill=False)
        c.setLineWidth(0.5)
        c.circle(ox, oy, 1.4 * mm, stroke=1, fill=0)
        c.line(ox - 2.4 * mm, oy, ox + 2.4 * mm, oy)
        c.line(ox, oy - 2.4 * mm, ox, oy + 2.4 * mm)

    def scale_label(self, s):
        ratio = s / (72 / 25.4)
        if ratio >= 1:
            return "Scale %.1f : 1" % ratio
        return "Scale 1 : %.1f" % (1 / ratio)

    def legend(self, sh, x, y_top, w, items, title="Legend"):
        mm = sh.mm
        lh = 5.2 * mm
        ix, iy, iw, bottom = sh.card(x, y_top, w, title, len(items) * lh)
        for i, (colr, label, kind) in enumerate(items):
            yy = iy - i * lh - 3.4 * mm
            if kind == "fill":
                sh.rrect(ix, yy - 0.4 * mm, 6 * mm, 3.4 * mm, r=1, fill=colr, stroke=THEME["line"])
            elif kind == "x":
                sh.col(colr, alpha=0.18)
                sh.c.rect(ix, yy - 0.4 * mm, 6 * mm, 3.4 * mm, stroke=0, fill=1)
                sh.c.setFillAlpha(1)
                sh.col(colr, fill=False)
                sh.c.setLineWidth(0.8)
                sh.c.rect(ix, yy - 0.4 * mm, 6 * mm, 3.4 * mm, stroke=1, fill=0)
                sh.c.line(ix, yy - 0.4 * mm, ix + 6 * mm, yy + 3 * mm)
            else:
                sh.col(colr, fill=False)
                sh.c.setLineWidth(1.6)
                sh.c.line(ix, yy + 1.3 * mm, ix + 6 * mm, yy + 1.3 * mm)
            sh.text(ix + 9 * mm, yy + 0.3 * mm, label, 8, Fonts.regular, THEME["ink2"])
        return bottom - 4 * mm

    # ------------------------------------------------------------------ adaptive layout
    def _measure(self, sh, fn, w):
        """Height a card callable needs, measured on a scratch canvas."""
        from reportlab.pdfgen import canvas as rlc
        real = sh.c
        sh.c = rlc.Canvas(io.BytesIO(), pagesize=(sh.W, sh.H))
        try:
            bottom = fn(0, sh.H, w)
        finally:
            sh.c = real
        return sh.H - bottom

    def layout_page(self, sh, cards, view_w_mm, view_h_mm, panel_w=None):
        """Pick side panel or bottom strip for the cards, whichever gives a bigger drawing.
        cards: callables (x, y_top, w) -> bottom_y. Returns drawing area (x, y, w, h)."""
        mm = sh.mm
        bx, by, bw, bh = sh.body
        pw = panel_w or 98 * mm
        gap = 6 * mm
        pad_w, pad_h = 12 * mm, 22 * mm
        s_right = min((bw - pw - gap - pad_w) / view_w_mm, (bh - pad_h) / view_h_mm)
        n = max(1, len(cards))
        cw = (bw - (n - 1) * 5 * mm) / n
        strip = max(self._measure(sh, f, cw) for f in cards) - 4 * mm if cards else 0
        s_bottom = min((bw - pad_w) / view_w_mm, (bh - strip - gap - pad_h) / view_h_mm) if strip < bh * 0.5 else 0
        if s_bottom > s_right * 1.08:
            for i, f in enumerate(cards):
                f(bx + i * (cw + 5 * mm), by + strip, cw)
            return (bx, by + strip + gap, bw, bh - strip - gap)
        y = by + bh
        for f in cards:
            y = f(bx + bw - pw, y, pw)
        return (bx, by, bw - pw - gap, bh)

    # ------------------------------------------------------------------ cover
    def cover(self, sh, doc_kind, toc, facts, notes=None, image=None):
        mm = sh.mm
        c = sh.c
        sh.page += 1
        sh.pages.append("Cover")
        c.bookmarkPage("p%d" % sh.page)
        c.addOutlineEntry("Cover", "p%d" % sh.page, level=0)
        W, H = sh.W, sh.H
        # background: split layout
        sh.col(THEME["ink"])
        c.rect(0, 0, W * 0.42, H, stroke=0, fill=1)
        sh.col("#FFFFFF")
        c.rect(W * 0.42, 0, W * 0.58, H, stroke=0, fill=1)
        # decorative grid on the dark side
        sh.col("#1E293B", fill=False)
        c.setLineWidth(0.4)
        for i in range(0, int(W * 0.42), int(10 * mm)):
            c.line(i, 0, i, H)
        for j in range(0, int(H), int(10 * mm)):
            c.line(0, j, W * 0.42, j)
        sh.col(THEME["accent"])
        c.rect(0, H - 4 * mm, W * 0.42, 4 * mm, stroke=0, fill=1)
        sh.col(THEME["accent2"])
        c.rect(W * 0.42 - 60 * mm, H - 4 * mm, 60 * mm, 4 * mm, stroke=0, fill=1)
        lx = 18 * mm
        sh.text(lx, H - 30 * mm, (self.meta.get("company") or "HARDWARE RELEASE").upper(), 9, Fonts.bold, "#A5B4FC")
        y = H - 52 * mm
        for line in sh.wrap(self.meta["title"], W * 0.42 - 36 * mm, 34, Fonts.bold)[:3]:
            sh.text(lx, y, line, 34, Fonts.bold, "#FFFFFF")
            y -= 38
        sh.text(lx, y - 4 * mm, doc_kind, 20, Fonts.regular, "#CBD5E1")
        y -= 22 * mm
        bx = lx
        for label, bg in (("REV " + self.meta["rev"], THEME["accent"]), (self.meta["date"], "#334155")):
            bx += sh.badge(bx, y, label, bg=bg, size=9) + 3 * mm
        if self.meta.get("git"):
            sh.badge(lx, y - 9 * mm, "git " + self.meta["git"], bg="#1E293B", size=8)
        # facts tiles
        ty = 120 * mm
        tw = (W * 0.42 - 36 * mm - 6 * mm) / 2
        for i, (k, v) in enumerate(facts[:8]):
            col, row = i % 2, i // 2
            x = lx + col * (tw + 6 * mm)
            yy = ty - row * 21 * mm
            sh.rrect(x, yy, tw, 17 * mm, r=6, fill="#1E293B")
            sh.text(x + 5 * mm, yy + 11.2 * mm, k.upper(), 6.5, Fonts.regular, "#94A3B8")
            sh.text(x + 5 * mm, yy + 4.3 * mm, sh.fit_text(v, tw - 10 * mm, 13, Fonts.bold), 13, Fonts.bold,
                    "#FFFFFF")
        # toc
        sh.text(lx, 30 * mm, "CONTENTS", 7, Fonts.bold, "#94A3B8")
        yy = 24 * mm
        cols = 2 if len(toc) > 4 else 1
        per = math.ceil(len(toc) / cols) if toc else 1
        for i, (n, name) in enumerate(toc):
            cx = lx + (i // per) * (W * 0.42 - 36 * mm) / cols
            sh.text(cx, yy - (i % per) * 5 * mm, "%02d" % n, 8, Fonts.bold, THEME["accent2"])
            sh.text(cx + 8 * mm, yy - (i % per) * 5 * mm, sh.fit_text(name, (W * 0.42 - 36 * mm) / cols - 12 * mm, 8),
                    8, Fonts.regular, "#E2E8F0")
        # right side: hero image
        rx = W * 0.42 + 14 * mm
        rw = W * 0.58 - 28 * mm
        img = image
        hist = bool(self.prj.git_log) and not notes
        if hist:
            self.revision_card(sh, rx, 66 * mm, rw)
        if img and Path(img).exists():
            from reportlab.lib.utils import ImageReader
            ir = ImageReader(str(img))
            iw, ih = ir.getSize()
            lift = 50 * mm if (notes or hist) else 0
            box_h = H - 70 * mm - lift
            sc = min(rw / iw, box_h / ih)
            dw, dh = iw * sc, ih * sc
            c.drawImage(ir, rx + (rw - dw) / 2, 40 * mm + lift + (box_h - dh) / 2, dw, dh, mask="auto")
        if notes:
            sh.list_card(rx, 88 * mm, rw, notes[0], notes[1], numbered=False)
        sh.text(W - 14 * mm, 14 * mm, "%s \u00b7 %s \u00b7 Rev %s" % (self.meta["title"], doc_kind, self.meta["rev"]),
                7.5, Fonts.regular, THEME["muted"], "r")
        sh.text(W - 14 * mm, 9 * mm, "Generated %s by kicad_release.py with %s" % (self.meta["generated"],
                                                                                 self.kc.version_str),
                6.5, Fonts.regular, THEME["muted"], "r")
        sh.end()

    def revision_card(self, sh, x, y_top, w, n=6):
        if not self.prj.git_log:
            return y_top
        rows = self.prj.git_log[:n]
        mm = sh.mm
        lh = 9.5
        ix, iy, iw, bottom = sh.card(x, y_top, w, "Revision history (git)", len(rows) * lh)
        for i, (h, d, a, s) in enumerate(rows):
            yy = iy - i * lh - 6
            sh.text(ix, yy, h, 7, Fonts.mono, THEME["accent"])
            sh.text(ix + 16 * mm, yy, d, 7, Fonts.regular, THEME["muted"])
            sh.text(ix + 34 * mm, yy, sh.fit_text(s, iw - 34 * mm, 7), 7, Fonts.regular, THEME["ink2"])
        return bottom - 4 * mm

    # ------------------------------------------------------------------ facts
    @property
    def dnp_refs(self):
        return {c["ref"] for c in self.comps if c["dnp"]}

    def part_stats(self):
        fps = [f for f in self.board.footprints if f.ref and not f.ref.startswith("#")
               and "exclude_from_bom" not in f.attrs]
        dnp = self.dnp_refs
        st = {}
        for side in ("top", "bottom"):
            fs = [f for f in fps if f.side == side and f.ref not in dnp]
            st[side] = {"smd": sum(1 for f in fs if f.smd), "tht": sum(1 for f in fs if f.tht),
                        "other": sum(1 for f in fs if not f.smd and not f.tht), "total": len(fs)}
        st["dnp"] = len([f for f in fps if f.ref in dnp])
        st["unique"] = len([r for r in self.bom if not r["dnp"]])
        return st

    def stack_desc(self):
        b = self.board
        cu = [l for l in b.stackup if l["type"] == "copper"]
        outer = cu[0]["thickness"] if cu else None
        oz = lambda t: "%.1f oz (%d \u00b5m)" % (fnum(t) / 0.035, round(fnum(t) * 1000)) if t else "1 oz (35 \u00b5m)"
        mats = sorted({l["material"] for l in b.stackup if l.get("material")}) or ["FR4"]
        return {"layers": len(b.copper), "thickness": "%.2f mm" % b.thickness, "outer_cu": oz(outer),
                "inner_cu": oz(cu[1]["thickness"]) if len(cu) > 2 else "-",
                "material": ", ".join(mats), "mask": b.stack_color("Solder Mask", "Green"),
                "silk": b.stack_color("Silk Screen", "White"), "finish": b.finish or self.cfg.get("finish") or "ENIG"}

    # ------------------------------------------------------------------ schematic
    @step("Schematic PDF (cover + index + bookmarks)")
    def schematic_pdf(self):
        if not self.prj.sch.exists():
            raise SkipStep("no schematic")
        from pypdf import PdfReader, PdfWriter, Transformation
        raw = self.work / "sch_raw.pdf"
        args = ["sch", "export", "pdf", "-o", raw]
        if not self.cfg.get("schematic_keep_background"):
            args.append("--no-background-color")
        if self.cfg.get("schematic_black_white"):
            args.append("--black-and-white")
        self.kc.run(*args, self.prj.sch)
        rd = PdfReader(str(raw))
        n = len(rd.pages)
        sheets = self.sheets or [{"number": i + 1, "name": "Sheet %d" % (i + 1), "title": ""} for i in range(n)]
        names = []
        for i in range(n):
            s = sheets[i] if i < len(sheets) else {"name": "Sheet %d" % (i + 1), "title": ""}
            nm = s["name"].strip("/").split("/")[-1] if s["name"] not in ("/", "") else "Root"
            names.append(nm if nm != "Root" else (s.get("title") or self.meta["title"]))
        cov = self.work / "sch_cover.pdf"
        sh = Sheet(cov, self.meta, "Schematic")
        st = self.part_stats()
        facts = [("Sheets", str(n)), ("Components", str(len(self.comps))),
                 ("Unique parts", str(st["unique"])), ("Nets", str(self.board.net_count)),
                 ("Layers", "%d copper" % len(self.board.copper)), ("Board", self.meta["board_size"]),
                 ("ERC", self.checks.get("ERC", "n/a")), ("KiCad", "%d.%d" % (self.kc.major, self.kc.minor))]
        toc = [(1, "Cover")] + [(i + 2, nm) for i, nm in enumerate(names)]
        self.cover(sh, "Schematic", toc, facts, image=self.hero())
        sh.save()
        wr = PdfWriter()
        cv = wr.add_page(PdfReader(str(cov)).pages[0])  # attach first (pypdf 7 requirement)
        p0 = rd.pages[0]
        tw, th = float(p0.mediabox.width), float(p0.mediabox.height)
        cw, ch = float(cv.mediabox.width), float(cv.mediabox.height)
        sc = min(tw / cw, th / ch)
        if abs(sc - 1) > 0.01:
            cv.add_transformation(Transformation().scale(sc, sc))
            cv.mediabox.upper_right = (cw * sc, ch * sc)
            cv.cropbox.upper_right = (cw * sc, ch * sc)
        wr.add_outline_item("Cover", 0)
        for i, p in enumerate(rd.pages):
            wr.add_page(p)
            wr.add_outline_item("%d  %s" % (i + 1, names[i]), i + 1)
        wr.add_metadata({"/Title": "%s - Schematic" % self.meta["title"], "/Author": self.meta.get("company", ""),
                         "/Subject": "Schematic Rev %s" % self.meta["rev"], "/Creator": "kicad_release.py"})
        wr.page_mode = "/UseOutlines"
        out = self.d["docs"] / ("%s-Schematic.pdf" % self.name)
        with open(out, "wb") as fh:
            wr.write(fh)
        # svg per sheet for wikis / reviews
        svgd = self.d["plot_layers"].parent / "Schematic"
        svgd.mkdir(exist_ok=True)
        self.kc.run("sch", "export", "svg", "-o", str(svgd) + os.sep, self.prj.sch, check=False)
        return "%d pages" % (n + 1)

    # ------------------------------------------------------------------ assembly
    @step("Assembly drawing PDF")
    def assembly_pdf(self):
        b = self.board
        out = self.d["docs"] / ("%s-Assembly.pdf" % self.name)
        sh = Sheet(out, self.meta, "Assembly Drawing")
        mm = sh.mm
        st = self.part_stats()
        sides = ["top"] + (["bottom"] if st["bottom"]["total"] or self.cfg.get("always_bottom") else [])
        toc = [(1, "Cover")]
        n = 2
        for s in sides:
            toc.append((n, "Assembly %s" % s)); n += 1
        tables = [self._bom_table()] + ([self._tp_table()] if getattr(self, "testpoints", None) else [])
        for tbl in tables:
            np_ = len(self._paginate(sh, tbl))
            toc.append((n, tbl["title"]))
            n += np_
        sh.total = n - 1
        facts = [("Placements", str(st["top"]["total"] + st["bottom"]["total"])),
                 ("Unique parts", str(st["unique"])),
                 ("Top side", "%d SMD / %d THT" % (st["top"]["smd"], st["top"]["tht"])),
                 ("Bottom side", "%d SMD / %d THT" % (st["bottom"]["smd"], st["bottom"]["tht"])),
                 ("Do not populate", str(st["dnp"])), ("Board", self.meta["board_size"]),
                 ("Thickness", "%.2f mm" % b.thickness), ("Finish", self.stack_desc()["finish"])]
        self.cover(sh, "Assembly Drawing", toc, facts, image=self.hero("top"))
        notes = self.cfg.get("assembly_notes") or [
            "Assemble per IPC-A-610 Class 2 and J-STD-001. Lead-free (RoHS) process.",
            "Parts marked DNP (red cross) must NOT be fitted.",
            "Observe pin 1, polarity and orientation marks shown on the fabrication layer.",
            "Reference designators and quantities as listed in the Bill of Materials.",
            "Clean the board after assembly; no flux residue on connectors or test points.",
            "Pick & place data: Production/PnP (mm, board origin as in KiCad).",
        ]
        fab_layer = {"top": "F.Fab", "bottom": "B.Fab"}
        for side in sides:
            sh.begin("Assembly %s%s" % (side.upper(), " (viewed from bottom, mirrored)" if side == "bottom" else ""))
            f = "F" if side == "top" else "B"
            fab = fab_layer[side] if self.cache.path_count(fab_layer[side]) > 0 else b.silk(side)
            layers = [(f + ".Paste" if b.layer_exists(f + ".Paste") else f + ".Mask", "#F3D9A4"),
                      (b.silk(side), "#B8C2D1"),
                      (f + ".CrtYd", "#E2E8F0"),
                      (fab, "#1E3A8A")]
            ss = st[side]
            dn = sorted([x.ref for x in b.footprints if x.side == side and x.ref in self.dnp_refs], key=natural_key)
            cards = [
                lambda x, y, w, ss=ss, dn=dn, side=side: sh.kv_card(x, y, w, "%s side" % side, [
                    ("SMD parts", str(ss["smd"])), ("Through-hole parts", str(ss["tht"])),
                    ("Other", str(ss["other"])), ("Total placements", str(ss["total"])),
                    ("DNP on this side", str(len(dn)))]),
                lambda x, y, w: self.legend(sh, x, y, w, [("#F1F5F9", "Board outline / area", "fill"),
                                                          ("#F3D9A4", "Pads / paste", "fill"),
                                                          ("#1E3A8A", "Component body + reference", "line"),
                                                          ("#B8C2D1", "Silkscreen", "line"),
                                                          (THEME["bad"], "Do not populate (DNP)", "x")]),
            ]
            if side == sides[0]:
                cards.append(lambda x, y, w: sh.list_card(x, y, w, "Assembly notes", notes))
            if dn:
                cards.append(lambda x, y, w, dn=dn, side=side: sh.list_card(x, y, w, "DNP on %s" % side,
                                                                            [", ".join(dn)], numbered=False))
            vb = self.view_bbox(side, True)
            area = self.layout_page(sh, cards, vb[2] - vb[0] + 8, vb[3] - vb[1] + 8)
            sh.rrect(*area, r=8, fill="#FFFFFF", stroke=THEME["line"])
            s, P = self.draw_board(sh, (area[0] + 6 * mm, area[1] + 14 * mm, area[2] - 12 * mm, area[3] - 22 * mm),
                                   layers, side=side, dnp=True, include_parts=True)
            sh.badge(area[0] + 6 * mm, area[1] + area[3] - 10 * mm,
                     "TOP VIEW" if side == "top" else "BOTTOM VIEW \u00b7 MIRRORED",
                     bg=THEME["accent"] if side == "top" else THEME["accent2"])
            sh.text(area[0] + area[2] - 6 * mm, area[1] + 6 * mm, self.scale_label(s), 8, Fonts.regular,
                    THEME["muted"], "r")
            sh.end()
        for tbl in tables:
            self._table_pages(sh, tbl)
        sh.save()
        # single page extracts for 02_Plots
        self._extract(out, {i + 2: "%s-Assembly-%s.pdf" % (self.short, s) for i, s in enumerate(sides)},
                      self.d["plot_asm"])
        return "%d pages" % sh.page

    def _extract(self, pdf, mapping, dest):
        from pypdf import PdfReader, PdfWriter
        rd = PdfReader(str(pdf))
        for pno, name in mapping.items():
            if pno - 1 < len(rd.pages):
                w = PdfWriter()
                w.add_page(rd.pages[pno - 1])
                with open(dest / name, "wb") as fh:
                    w.write(fh)

    def _bom_table(self):
        cols = ["#", "Qty", "References", "Value", "Footprint", "Manufacturer", "MPN", "Status"]
        rows = []
        for i, r in enumerate(self.bom, 1):
            rows.append([str(i), str(r["qty"]), ", ".join(r["refs"]), r["value"], r["footprint"],
                         r["manufacturer"], r["mpn"] or r["lcsc"], "DNP" if r["dnp"] else "Fit"])
        return dict(title="Bill of materials", cols=cols, rows=rows,
                    widths=[0.035, 0.04, 0.25, 0.14, 0.18, 0.12, 0.175, 0.06], status_col=7,
                    summary="%d lines \u00b7 %d placements \u00b7 %d DNP" % (
                        len(self.bom), sum(r["qty"] for r in self.bom if not r["dnp"]),
                        sum(r["qty"] for r in self.bom if r["dnp"])))

    def _tp_table(self):
        return dict(title="Test points", cols=["Test point", "Net", "X (mm)", "Y (mm)", "Side"],
                    rows=[[t[0], t[1], "%.3f" % t[2], "%.3f" % t[3], t[4]] for t in self.testpoints],
                    widths=[0.15, 0.45, 0.13, 0.13, 0.14], status_col=None, summary=None)

    @staticmethod
    def _paginate(sh, tbl):
        """Split rows into pages by real row height. Returns list of [(row, lines, h)]."""
        mm = sh.mm
        bx, by, bw, bh = sh.body_rect()
        avail = bh - (9 * mm if tbl["summary"] else 0) - 6.6 * mm - 6 * mm
        wide = len(tbl["cols"]) > 3 and tbl["cols"][2] == "References"
        pages, cur, used = [], [], 0
        for row in tbl["rows"]:
            lines = sh.wrap(row[2], bw * tbl["widths"][2] - 5 * mm, 7.6) if wide else [row[2]]
            lines = lines or [""]
            h = max(6.6 * mm, len(lines) * 9.2 + 7)
            if cur and used + h > avail:
                pages.append(cur)
                cur, used = [], 0
            cur.append((row, lines, h))
            used += h
        pages.append(cur)
        return pages

    def _table_pages(self, sh, tbl):
        mm = sh.mm
        c = sh.c
        cols, widths, status_col, title = tbl["cols"], tbl["widths"], tbl["status_col"], tbl["title"]
        pages = self._paginate(sh, tbl)
        wide = len(cols) > 3 and cols[2] == "References"
        for pi, chunk in enumerate(pages):
            sh.begin("%s%s" % (title, (" (%d/%d)" % (pi + 1, len(pages))) if len(pages) > 1 else ""))
            bx, by, bw, bh = sh.body
            top = by + bh
            if tbl["summary"]:
                sh.text(bx, top - 4 * mm, tbl["summary"], 9, Fonts.bold, THEME["ink2"])
                top -= 9 * mm
            rh = 6.6 * mm
            sh.rrect(bx, top - rh, bw, rh, r=4, fill=THEME["ink"])
            x = bx
            for col, w in zip(cols, widths):
                sh.text(x + 2.5 * mm, top - rh + 2.2 * mm, col.upper(), 7, Fonts.bold, "#FFFFFF")
                x += bw * w
            y = top - rh
            for ri, (row, lines, h) in enumerate(chunk):
                if ri % 2 == 0:
                    sh.col(THEME["panel"])
                    c.rect(bx, y - h, bw, h, stroke=0, fill=1)
                x = bx
                for ci, (val, w) in enumerate(zip(row, widths)):
                    cw = bw * w
                    if ci == 2 and wide:
                        for li, l in enumerate(lines):
                            sh.text(x + 2.5 * mm, y - 4.4 * mm - li * 9.2, l, 7.6, Fonts.regular, THEME["ink"])
                    elif status_col is not None and ci == status_col:
                        bg = THEME["bad"] if val == "DNP" else THEME["ok"]
                        sh.rrect(x + 2 * mm, y - 5.4 * mm, 11 * mm, 4.2 * mm, r=2.1 * mm, fill=bg)
                        sh.text(x + 7.5 * mm, y - 4.3 * mm, val, 6.5, Fonts.bold, "#FFFFFF", "c")
                    else:
                        fnt = Fonts.bold if (wide and ci in (1, 3)) or (not wide and ci == 0) else Fonts.regular
                        sh.text(x + 2.5 * mm, y - 4.4 * mm, sh.fit_text(val, cw - 5 * mm, 7.6, fnt), 7.6, fnt,
                                THEME["muted"] if (wide and ci == 0) else THEME["ink"])
                    x += cw
                y -= h
                sh.col(THEME["line"], fill=False)
                c.setLineWidth(0.3)
                c.line(bx, y, bx + bw, y)
            sh.end()

    # ------------------------------------------------------------------ fab
    @step("Fabrication drawing PDF")
    def fab_pdf(self):
        b = self.board
        out = self.d["docs"] / ("%s-Fabrication.pdf" % self.name)
        sh = Sheet(out, self.meta, "Fabrication Drawing", total_pages_hint=4)
        mm = sh.mm
        sd = self.stack_desc()
        tools = self.drill_tools()
        fab_layers = self.fab_layers()
        toc = [(1, "Cover"), (2, "Board outline, dimensions & drill"), (3, "Stackup & fabrication notes"),
               (4, "Layer overview")]
        facts = [("Board size", self.meta["board_size"]), ("Layers", "%d copper" % sd["layers"]),
                 ("Thickness", sd["thickness"]), ("Material", sd["material"]),
                 ("Outer copper", sd["outer_cu"]), ("Surface finish", sd["finish"]),
                 ("Solder mask", "%s" % sd["mask"]), ("Holes", str(sum(t["count"] for t in tools)))]
        self.cover(sh, "Fabrication Drawing", toc, facts, image=self.hero("top"))
        # ---- page 2: outline + drill
        sh.begin("Board outline, dimensions & drill drawing")
        user = [(l, "#94A3B8") for l in ("Dwgs.User", "Cmts.User") if b.layer_exists(l)
                and self.cache.path_count(l) > 0]

        def drill_card(x, y, w):
            lh = 6.0 * mm
            ix, iy, iw, bottom = sh.card(x, y, w, "Drill table (finished hole sizes)", (len(tools) + 2) * lh)
            hdr = [("SYM", 0), ("\u00d8 MM", 12 * mm), ("PLATING", 30 * mm), ("TYPE", 52 * mm), ("QTY", iw)]
            for hname, hx in hdr:
                sh.text(ix + hx, iy - 4 * mm, hname, 6.5, Fonts.bold, THEME["muted"], "r" if hname == "QTY" else "l")
            for i, t in enumerate(tools):
                yy = iy - (i + 1) * lh - 4 * mm
                sh.col(t["color"], fill=False)
                sh.col(t["color"])
                sh.c.setLineWidth(0.7)
                self._symbol(sh.c, ix + 3 * mm, yy + 1.2 * mm, 1.8 * mm, t["sym"])
                sh.text(ix + 12 * mm, yy, "%.2f" % t["dia"], 8, Fonts.bold)
                sh.text(ix + 30 * mm, yy, "PTH" if t["plated"] else "NPTH", 8, Fonts.regular, THEME["ink2"])
                sh.text(ix + 52 * mm, yy, t["kind"], 8, Fonts.regular, THEME["ink2"])
                sh.text(ix + iw, yy, str(t["count"]), 8, Fonts.bold, anchor="r")
            yy = iy - (len(tools) + 1) * lh - 4 * mm
            sh.text(ix, yy, "Total", 8, Fonts.bold, THEME["muted"])
            sh.text(ix + iw, yy, str(sum(t["count"] for t in tools)), 8, Fonts.bold, anchor="r")
            return bottom - 4 * mm

        board_card = lambda x, y, w: sh.kv_card(x, y, w, "Board", [
            ("Outline (W \u00d7 H)", self.meta["board_size"]), ("Finished thickness", sd["thickness"]),
            ("Copper layers", str(sd["layers"])),
            ("Min. track width", ("%.3f mm" % b.min_track) if b.min_track else "-"),
            ("Min. finished hole", ("%.2f mm" % min(t["dia"] for t in tools)) if tools else "-"),
            ("Vias", str(b.vias)), ("Nets", str(b.net_count))])
        notes_card = lambda x, y, w: sh.list_card(x, y, w, "Drawing notes", [
            "All dimensions in millimetres. Tolerances unless stated: outline \u00b10.15 mm, holes \u00b10.08 mm (PTH) / \u00b10.05 mm (NPTH).",
            "Hole sizes are finished sizes after plating.",
            "Origin marked \u2295 at lower-left of the board outline (Edge.Cuts).",
        ])
        area = self.layout_page(sh, [drill_card, board_card, notes_card], b.width + 8 + 14, b.height + 8 + 14,
                                panel_w=108 * mm)
        sh.rrect(*area, r=8, fill="#FFFFFF", stroke=THEME["line"])
        s, P = self.draw_board(sh, (area[0] + 8 * mm, area[1] + 8 * mm, area[2] - 16 * mm, area[3] - 20 * mm),
                               user, side="top", dims=True, holes=True, edge_w=1.4)
        sh.badge(area[0] + 6 * mm, area[1] + area[3] - 10 * mm, "TOP VIEW \u00b7 DIMENSIONS IN MM")
        sh.text(area[0] + area[2] - 6 * mm, area[1] + 6 * mm, self.scale_label(s), 8, Fonts.regular,
                THEME["muted"], "r")
        sh.end()
        # ---- page 3: stackup + notes
        sh.begin("Stackup & fabrication notes")
        bx, by, bw, bh = sh.body
        lw = bw * 0.48
        sb = self._stackup(sh, bx, by + bh, lw, bh)
        imgs = [self.renders.get(k) for k in ("photo_top", "photo_bottom") if self.renders.get(k)]
        if imgs and sb - by > 50 * mm:
            from reportlab.lib.utils import ImageReader
            top_y = sb - 4 * mm
            ch = top_y - by
            ix, iy, iw, _ = sh.card(bx, top_y, lw, "Board preview (top / bottom)", ch - 11 * mm)
            slot = (iw - 6 * mm) / len(imgs)
            for i, im in enumerate(imgs):
                ir = ImageReader(str(im))
                w0, h0 = ir.getSize()
                sc = min(slot / w0, (ch - 22 * mm) / h0)
                dw, dh = w0 * sc, h0 * sc
                sh.c.drawImage(ir, ix + i * (slot + 6 * mm) + (slot - dw) / 2, by + 4 * mm + (ch - 22 * mm - dh) / 2,
                               dw, dh, mask="auto")
        rx = bx + lw + 8 * mm
        rw = bw - lw - 8 * mm
        notes = self.cfg.get("fab_notes") or [
            "Fabricate to IPC-6012 Class 2; inspect to IPC-A-600 Class 2.",
            "Base material: %s, Tg \u2265 150 \u00b0C, halogen free preferred, UL 94V-0." % sd["material"],
            "Finished board thickness %s \u00b110 %%. Copper layers: %d." % (sd["thickness"], sd["layers"]),
            "Finished copper weight: outer %s%s." % (sd["outer_cu"],
                                                     (", inner %s" % sd["inner_cu"]) if sd["inner_cu"] != "-" else ""),
            "Solder mask: LPI, both sides, colour %s. Minimum mask web 0.1 mm." % sd["mask"],
            "Legend / silkscreen: non-conductive epoxy ink, colour %s. No legend on exposed copper." % sd["silk"],
            "Surface finish: %s." % sd["finish"],
            "Vias: tented unless opened in the solder mask gerber.",
            "Board outline per Edge.Cuts gerber. Remove all burrs; no V-score unless shown.",
            "100 % electrical test against the IPC-D-356 / IPC-2581 netlist where supported.",
            "Mark date code and UL logo on bottom silkscreen only if space allows; no other markings.",
            "Product must be RoHS 3 / REACH compliant.",
        ]
        y = sh.list_card(rx, by + bh, rw, "Fabrication notes", notes)
        files = sorted(p.name for p in self.d["gerbers"].iterdir())
        func = []
        for fn in files:
            low = fn.lower()
            what = ("Top copper" if "f_cu" in low or low.endswith(".gtl") else
                    "Bottom copper" if "b_cu" in low or low.endswith(".gbl") else
                    "Inner copper" if re.search(r"in\d+_cu|\.g\d+$", low) else
                    "Top solder mask" if "f_mask" in low or low.endswith(".gts") else
                    "Bottom solder mask" if "b_mask" in low or low.endswith(".gbs") else
                    "Top paste" if "f_paste" in low or low.endswith(".gtp") else
                    "Bottom paste" if "b_paste" in low or low.endswith(".gbp") else
                    "Top silkscreen" if "f_silk" in low or low.endswith(".gto") else
                    "Bottom silkscreen" if "b_silk" in low or low.endswith(".gbo") else
                    "Board outline" if "edge" in low or low.endswith(".gm1") else
                    "Plated drill" if low.endswith("-pth.drl") else
                    "Non-plated drill" if low.endswith("-npth.drl") else
                    "Job file" if low.endswith(".gbrjob") else "")
            func.append((what or "-", fn))
        if y > by + 40 * mm:
            lh = 4.6 * mm
            n = min(len(func), int((y - by - 15 * mm) / lh))
            ix, iy, iw, bottom = sh.card(rx, y, rw, "Fabrication files", n * lh)
            for i, (what, fn) in enumerate(func[:n]):
                yy = iy - i * lh - 3 * mm
                sh.text(ix, yy, what, 7.5, Fonts.bold, THEME["ink2"])
                sh.text(ix + 34 * mm, yy, sh.fit_text(fn, iw - 34 * mm, 7.5, Fonts.mono), 7.5, Fonts.mono,
                        THEME["muted"])
        sh.end()
        # ---- page 4: layer overview grid
        sh.begin("Layer overview")
        bx, by, bw, bh = sh.body
        lays = [l for l in fab_layers if l != "Edge.Cuts"]
        n = len(lays)
        cols = 4 if n > 6 else 3
        rows = math.ceil(n / cols)
        gw, gh = (bw - (cols - 1) * 5 * mm) / cols, (bh - (rows - 1) * 5 * mm) / rows
        for i, l in enumerate(lays):
            cx = bx + (i % cols) * (gw + 5 * mm)
            cy = by + bh - (i // cols + 1) * gh - (i // cols) * 5 * mm
            sh.rrect(cx, cy, gw, gh, r=6, fill="#FFFFFF", stroke=THEME["line"])
            colr = LAYER_COLORS.get(l, LAYER_COLORS["In"] if l.startswith("In") else "#334155")
            side = "bottom" if l.startswith("B.") else "top"
            self.draw_board(sh, (cx + 3 * mm, cy + 3 * mm, gw - 6 * mm, gh - 13 * mm), [(l, colr)], side=side,
                            edge_w=0.5, margin_mm=1.5)
            sh.col(colr)
            sh.c.circle(cx + 6 * mm, cy + gh - 5 * mm, 1.6 * mm, stroke=0, fill=1)
            sh.text(cx + 10 * mm, cy + gh - 6.2 * mm, l, 9, Fonts.bold)
            if side == "bottom":
                sh.text(cx + gw - 4 * mm, cy + gh - 6.2 * mm, "mirrored", 7, Fonts.regular, THEME["muted"], "r")
        sh.end()
        sh.save()
        self._extract(out, {3: "%s-Fabrication-Drawing.pdf" % self.short}, self.d["plot_fab"])
        self._extract(out, {4: "%s-Stackup.pdf" % self.short}, self.d["plot_fab"])
        return "%d pages" % sh.page

    def _stackup(self, sh, x, y_top, w, h):
        mm = sh.mm
        b = self.board
        st = b.stackup
        if not st:
            st = []
            for i, cu in enumerate(b.copper):
                if i == 0:
                    st += [{"name": "F.SilkS", "type": "Top Silk Screen"}, {"name": "F.Mask", "type": "Top Solder Mask"}]
                st.append({"name": cu, "type": "copper", "thickness": "0.035"})
                if i < len(b.copper) - 1:
                    st.append({"name": "dielectric %d" % (i + 1), "type": "core" if i % 2 == 0 else "prepreg",
                               "thickness": "%.3f" % ((b.thickness - 0.035 * len(b.copper)) / (len(b.copper) - 1)),
                               "material": "FR4"})
            st += [{"name": "B.Mask", "type": "Bottom Solder Mask"}, {"name": "B.SilkS", "type": "Bottom Silk Screen"}]
        st = [l for l in st if "paste" not in (l["type"] or "").lower()]
        lh = min(11 * mm, (h - 30 * mm) / max(len(st), 1))
        ix, iy, iw, bottom = sh.card(x, y_top, w, "Layer stackup", len(st) * lh + 16 * mm)
        sh.text(ix + 40 * mm, iy - 3 * mm, "LAYER", 6.5, Fonts.bold, THEME["muted"])
        sh.text(ix + 80 * mm, iy - 3 * mm, "TYPE", 6.5, Fonts.bold, THEME["muted"])
        sh.text(ix + 120 * mm, iy - 3 * mm, "MATERIAL", 6.5, Fonts.bold, THEME["muted"])
        sh.text(ix + iw, iy - 3 * mm, "THICKNESS", 6.5, Fonts.bold, THEME["muted"], "r")
        y = iy - 6 * mm
        mask_rgb = MASK_RGB.get(str(b.stack_color("Solder Mask", "Green")).lower(), MASK_RGB["green"])
        for l in st:
            t = (l["type"] or "").lower()
            if t == "copper":
                colr, hh = "#C8893B", lh * 0.45
            elif "mask" in t:
                colr, hh = "#%02x%02x%02x" % mask_rgb, lh * 0.35
            elif "silk" in t:
                colr, hh = "#E5E7EB", lh * 0.3
            elif "prepreg" in t:
                colr, hh = "#D9C79A", lh * 0.75
            else:
                colr, hh = "#C9B27C", lh * 0.85
            yy = y - lh / 2
            sh.rrect(ix, yy - hh / 2, 34 * mm, hh, r=1.5, fill=colr, stroke="#94A3B8", lw=0.3)
            sh.text(ix + 40 * mm, yy - 1 * mm, l["name"], 8.5, Fonts.bold)
            sh.text(ix + 80 * mm, yy - 1 * mm, l["type"] or "", 8, Fonts.regular, THEME["ink2"])
            mat = l.get("material") or ""
            if l.get("er"):
                mat += "  \u03b5r %s" % l["er"]
            sh.text(ix + 120 * mm, yy - 1 * mm, sh.fit_text(mat, iw - 150 * mm, 8), 8, Fonts.regular, THEME["ink2"])
            th = l.get("thickness")
            sh.text(ix + iw, yy - 1 * mm, ("%.3f mm" % fnum(th)) if th else "-", 8, Fonts.regular, THEME["ink2"], "r")
            y -= lh
        sh.col(THEME["line"], fill=False)
        sh.c.line(ix, y - 1 * mm, ix + iw, y - 1 * mm)
        sh.text(ix, y - 5 * mm, "Total finished thickness", 8.5, Fonts.bold, THEME["ink2"])
        sh.text(ix + iw, y - 5 * mm, "%.2f mm" % b.thickness, 9, Fonts.bold, THEME["accent"], "r")
        return bottom

    # ------------------------------------------------------------------ iBOM
    def _pcbnew_pythons(self):
        cands = [sys.executable]
        cli = Path(self.kc.cli)
        if os.name == "nt":
            cands.append(str(cli.parent / "python.exe"))
        elif sys.platform == "darwin":
            cands += glob.glob(str(cli.parent.parent / "Frameworks" / "Python.framework" / "Versions" / "*" /
                                   "bin" / "python3"))
        cands += ["/usr/bin/python3", "/usr/local/bin/python3"]
        seen = []
        for c in cands:
            if c and os.path.isfile(c) and c not in seen:
                seen.append(c)
        for c in seen:
            r = subprocess.run([c, "-c", "import pcbnew"], capture_output=True, text=True)
            if r.returncode == 0:
                return c
        return None

    @step("Interactive HTML BOM")
    def ibom(self):
        if self.args.no_ibom:
            raise SkipStep("disabled")
        py = self._pcbnew_pythons()
        if not py:
            raise SkipStep("no Python with the pcbnew module found (comes with KiCad)")
        chk = subprocess.run([py, "-c", "import InteractiveHtmlBom"], capture_output=True)
        if chk.returncode != 0:
            # Never install into the user's Python without asking.
            raise SkipStep("InteractiveHtmlBom is not installed; to add it: \"%s\" -m pip install InteractiveHtmlBom" % py)
        env = dict(os.environ)
        env.setdefault("INTERACTIVE_HTML_BOM_NO_DISPLAY", "1")
        if sys.platform.startswith("linux") and not env.get("DISPLAY") and shutil.which("xvfb-run"):
            pre = ["xvfb-run", "-a"]
        else:
            pre = []
        name = "%s-iBOM" % self.short
        cmd = pre + [py, "-m", "InteractiveHtmlBom.generate_interactive_bom", "--no-browser",
                     "--dest-dir", str(self.d["bom"]), "--name-format", name,
                     "--include-tracks", "--include-nets", "--dark-mode",
                     "--extra-fields", "MPN,Manufacturer",
                     str(self.prj.pcb)]
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=900)
        out = self.d["bom"] / (name + ".html")
        if not out.exists():
            # retry with minimal options (older plugin versions)
            cmd = pre + [py, "-m", "InteractiveHtmlBom.generate_interactive_bom", "--no-browser",
                         "--dest-dir", str(self.d["bom"]), "--name-format", name, str(self.prj.pcb)]
            r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=900)
        if not out.exists():
            raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1:] or "no output")
        return out.name

    # ------------------------------------------------------------------ readme + zip
    @step("README + checksums")
    def readme(self):
        st = self.part_stats()
        sd = self.stack_desc()
        lines = ["# %s - Rev %s" % (self.meta["title"], self.meta["rev"]), "",
                 "| | |", "|---|---|",
                 "| Release | `%s` |" % self.name,
                 "| Date | %s |" % self.meta["generated"],
                 "| Git | `%s` (%s) |" % (self.prj.git_desc or "not a git repo", self.prj.git_branch or "-"),
                 "| KiCad | %s |" % self.kc.version_str,
                 "| Board | %s, %d layers, %s, %s |" % (self.meta["board_size"], sd["layers"], sd["thickness"],
                                                      sd["finish"]),
                 "| Parts | %d placements, %d unique, %d DNP |" % (st["top"]["total"] + st["bottom"]["total"],
                                                                st["unique"], st["dnp"]),
                 "| ERC | %s |" % self.checks.get("ERC", "n/a"),
                 "| DRC | %s |" % self.checks.get("DRC", "n/a"), "",
                 "## Steps", ""]
        for n, s, d in Log.steps:
            lines.append("- %s **%s**%s" % ({"ok": "\u2705", "skipped": "\u23ed\ufe0f"}.get(s, "\u274c"), n,
                                             (" - " + d) if d else ""))
        lines += ["", "## Files", "", "| File | Size | SHA-256 |", "|---|---:|---|"]
        sums = []
        for p in sorted(self.out.rglob("*")):
            if p.is_file() and p.name not in ("README.md", "SHA256SUMS.txt"):
                h = hashlib.sha256(p.read_bytes()).hexdigest()
                rel = p.relative_to(self.out).as_posix()
                sums.append("%s  %s" % (h, rel))
                lines.append("| `%s` | %s | `%s` |" % (rel, human(p.stat().st_size), h[:12]))
        (self.out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
        (self.out / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return "%d files" % len(sums)

    @step("Release zip")
    def package(self):
        if self.args.no_zip:
            raise SkipStep("disabled")
        z = self.base / (self.name + ".zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(self.out.rglob("*")):
                if p.is_file():
                    zf.write(p, (Path(self.name) / p.relative_to(self.out)).as_posix())
        return "%s (%s)" % (z.name, human(z.stat().st_size))


    def write_summary(self):
        """release.json: what the plugin needs to publish this release."""
        st, sd = self.part_stats(), self.stack_desc()
        problems = ["%s failed" % n for n, s, _ in Log.steps if s == "FAILED"]
        problems += ["%s: %s" % (c, "no readable report" if n is None else "%d error(s)" % n)
                     for c, n in self.check_errors.items() if n is None or n]
        layers = "%d layer%s" % (sd["layers"], "" if sd["layers"] == 1 else "s")
        facts = {
            "title": self.meta["title"], "git": self.prj.git_desc or "",
            "description": self.prj.expand(self.board.comments.get("1", "")) or "",
            "chips": [layers, self.meta["board_size"], "Rev " + self.meta["rev"]],
            "table": [["Revision", self.meta["rev"]], ["Date", self.meta["date"]],
                      ["Size", self.meta["board_size"]], ["Layers", str(sd["layers"])],
                      ["Thickness", sd["thickness"]], ["Finish", sd["finish"]],
                      ["Parts", "%d placed, %d unique, %d not fitted"
                       % (st["top"]["total"] + st["bottom"]["total"], st["unique"], st["dnp"])],
                      ["ERC", self.checks.get("ERC", "not run")], ["DRC", self.checks.get("DRC", "not run")],
                      ["KiCad", self.kc.version_str]],
            "problems": problems,
            "renders": {k: Path(p).relative_to(self.out).as_posix() for k, p in self.renders.items()
                        if Path(p).exists()},
        }
        (self.out / "release.json").write_text(json.dumps(facts, indent=1, ensure_ascii=False), encoding="utf-8")


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.0f %s" % (n, u) if u == "B" else "%.1f %s" % (n, u)
        n /= 1024.0
    return "%.1f TB" % n


# --------------------------------------------------------------------------- #
def build_parser():
    ap = argparse.ArgumentParser(description="One-command KiCad production release (docs, fab, assembly, 3D).")
    ap.add_argument("project", nargs="?", default=".", help="project folder, .kicad_pro or .kicad_pcb (default: .)")
    ap.add_argument("-o", "--out", help="base output folder (default: <project>/release)")
    ap.add_argument("-n", "--name", help="override the release folder name")
    ap.add_argument("-c", "--config", help="JSON config (default: kicad_release.json next to the project)")
    ap.add_argument("--kicad-cli", help="path to kicad-cli")
    ap.add_argument("--no-ibom", action="store_true", help="skip the interactive HTML BOM")
    ap.add_argument("--no-zip", action="store_true", help="do not build the release zip")
    ap.add_argument("--no-auto-install", action="store_true", help="never pip install missing packages")
    ap.add_argument("--strict", action="store_true", help="exit with code 1 if any step failed (for CI)")
    ap.add_argument("--fail-on-errors", action="store_true",
                    help="exit with code 1 if ERC or DRC reports errors (for CI)")
    ap.add_argument("--version", action="version", version=__version__)
    return ap


def run_release(argv=None):
    """Run a release; returns (exit_code, output_folder). Used by the CLI and the KiCad plugin."""
    args = build_parser().parse_args(argv)
    ensure_python_deps(auto=not args.no_auto_install)
    Log.steps = []
    Log.index = 0
    t = time.time()
    rel = Release(args)
    rc = rel.run()
    print("Finished in %.0f s" % (time.time() - t))
    return rc, rel.out


def main():
    rc, _ = run_release()
    sys.exit(rc)


if __name__ == "__main__":
    main()
