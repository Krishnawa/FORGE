"""
Progress display for Ingot.

show() runs a job in a background thread and shows how far it is, using the
first of these that works on this computer:

1. a window (wxPython, which normally comes with KiCad)
2. a page in the web browser (standard library only, served on 127.0.0.1)
"""
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import forge_anim
import version_form

HERE = os.path.dirname(os.path.abspath(__file__))


def open_folder(path):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def clock(seconds):
    return "%d:%02d" % divmod(int(seconds), 60)


class Progress:
    """State of one release. The job writes it, the display polls it."""

    def __init__(self):
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.t1 = None
        self.title = ""
        self.step = "Starting"
        self.index = 0      # step now running, 1-based; 0 while preparing
        self.total = 0
        self.log = []
        self.state = "running"  # running, ok, warn, failed
        self.message = ""
        self.out = ""
        self.rc = 1
        self.can_ask = True
        self.question = None
        self.link = ""  # address of the published release
        self.built = False
        self._reply = None
        self._answered = threading.Event()

    # -- called by the job
    def ask(self, question, until=None):
        """Show a form and wait for the answer. Returns None once until() is true.

        Without a display, everything that can be skipped is skipped.
        """
        with self.lock:
            if not self.can_ask:
                return self._no_answer(question)
            self.step = question["heading"]
            self.question = question
            self._answered.clear()
        asked = time.time()
        while not self._answered.wait(0.3):
            if until and until():
                self.answer(None)
        with self.lock:
            self.t0 += time.time() - asked  # the time spent on the form is not build time
            self.step = "Working"
            return self._reply

    @staticmethod
    def _no_answer(question):
        actions = [b[0] for b in question["buttons"]]
        return dict(version_form.clean_answer(question, {"action": "skip" if "skip" in actions else actions[0]}))

    def status(self, text):
        self.prepare(text)

    def say(self, text):
        print(text, flush=True)

    def prepare(self, text):
        with self.lock:
            self.step = text

    def on_step(self, index, total, name):
        with self.lock:
            self.index, self.total, self.step = index, total, name

    def write(self, s):
        with self.lock:
            self.log.append(s)

    def finish(self, state, message, out="", rc=1):
        with self.lock:
            self.state, self.message, self.out, self.rc = state, message, out, rc
            self.t1 = time.time()

    # -- called by the display
    def answer(self, reply):
        with self.lock:
            if self.question is not None:
                self.question, self._reply = None, reply
                self._answered.set()

    def no_display(self):
        with self.lock:
            self.can_ask = False
            question = self.question
        if question:
            self.answer(self._no_answer(question))

    def snapshot(self, log_from=0):
        with self.lock:
            done = self.state != "running"
            head, percent = self.step, 0
            if self.built:
                percent = 100
            elif self.index:
                head = "Step %d of %d: %s" % (self.index, self.total, self.step)
                percent = 100 * (self.index - 1) // self.total
            if done:
                head = self.message
                if self.state != "failed":  # a failed release stays where it stopped
                    percent = 100
            return {"title": self.title, "head": head, "percent": percent, "state": self.state,
                    "done": done, "elapsed": clock((self.t1 or time.time()) - self.t0),
                    "out": self.out, "link": self.link, "log": "".join(self.log[log_from:]), "log_next": len(self.log)}


class Tee:
    """Copies what the job prints into the progress log."""

    def __init__(self, progress, orig):
        self.progress, self.orig = progress, orig

    def write(self, s):
        if s:
            self.progress.write(s)
        try:
            self.orig.write(s)
        except Exception:
            pass

    def flush(self):
        try:
            self.orig.flush()
        except Exception:
            pass

    def isatty(self):
        return False


def start(job, progress):
    """Run job(progress) in the background. Whatever happens, progress ends up finished."""
    def work():
        so, se = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = Tee(progress, so), Tee(progress, se)
        try:
            job(progress)
        except SystemExit as e:
            print(e.code)
            progress.finish("failed", "Release failed: %s" % e.code)
        except Exception as e:
            traceback.print_exc()
            progress.finish("failed", "Release failed: %s" % (e or type(e).__name__))
        finally:
            sys.stdout, sys.stderr = so, se
            if progress.state == "running":
                progress.finish("failed", "Release stopped before it finished")

    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


# --------------------------------------------------------------------------- #
#  Window                                                                      #
# --------------------------------------------------------------------------- #
COLORS = {"running": "#A5B4FC", "ok": "#4ADE80", "warn": "#FBBF24", "failed": "#F87171"}


def window_available():
    try:
        import wx
        return bool(wx.App.IsDisplayAvailable())
    except Exception:
        return False


def forge_panel(parent):
    """The hammer and anvil. Call play() to start it and stop(state) to end it."""
    import wx

    frames = forge_anim.working()

    class Forge(wx.Panel):
        def __init__(self):
            wx.Panel.__init__(self, parent, size=parent.FromDIP(wx.Size(forge_anim.WIDTH, forge_anim.HEIGHT)))
            self.SetMinSize(self.GetSize())
            self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
            self.shapes = forge_anim.still("running")
            self.t0 = time.time()
            self.timer = wx.Timer(self)
            self.Bind(wx.EVT_TIMER, self.advance, self.timer)
            self.Bind(wx.EVT_PAINT, self.paint)

        def play(self):
            if not self.timer.IsRunning():
                self.t0 = time.time()
                self.timer.Start(1000 // forge_anim.FPS)

        def stop(self, state):
            self.timer.Stop()
            self.shapes = forge_anim.still(state)
            self.Refresh()

        def advance(self, _evt):
            # From the clock, so that a busy computer drops frames instead of slowing the hammer.
            self.shapes = frames[int((time.time() - self.t0) * forge_anim.FPS) % len(frames)]
            self.Refresh()

        def paint(self, _evt):
            dc = wx.AutoBufferedPaintDC(self)
            dc.SetBackground(wx.Brush(parent.GetBackgroundColour()))
            dc.Clear()
            gc = wx.GraphicsContext.Create(dc)
            if not gc:
                return
            scale = self.GetClientSize().width / forge_anim.WIDTH
            gc.Scale(scale, scale)
            gc.SetPen(wx.TRANSPARENT_PEN)
            for color, alpha, points in self.shapes:
                c = wx.Colour(color)
                gc.SetBrush(wx.Brush(wx.Colour(c.Red(), c.Green(), c.Blue(), int(255 * alpha))))
                path = gc.CreatePath()
                path.MoveToPoint(*points[0])
                for point in points[1:]:
                    path.AddLineToPoint(*point)
                path.CloseSubpath()
                gc.FillPath(path)

    return Forge()


def run_window(progress):
    import wx

    app = wx.App(False)
    frame = wx.Frame(None, title="Ingot", size=(760, 500))
    panel = wx.Panel(frame)
    panel.SetBackgroundColour("#0F172A")
    try:
        frame.SetIcon(wx.Icon(os.path.join(HERE, "icon-48.png")))
    except Exception:
        pass

    def label(text, color, grow=0, bold=False):
        w = wx.StaticText(panel, label=text, style=wx.ST_ELLIPSIZE_END | wx.ST_NO_AUTORESIZE)
        w.SetForegroundColour(color)
        f = w.GetFont()
        f.SetPointSize(f.GetPointSize() + grow)
        if bold:
            f.SetWeight(wx.FONTWEIGHT_BOLD)
        w.SetFont(f)
        return w

    head = label("Starting", "#FFFFFF", 4, True)
    title = label(" ", "#A5B4FC")
    gauge = wx.Gauge(panel, range=100)
    elapsed = label("Elapsed 0:00", "#CBD5E1")
    log = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2 | wx.BORDER_NONE)
    log.SetBackgroundColour("#111827")
    log.SetForegroundColour("#E5E7EB")
    log.SetFont(wx.Font(wx.FontInfo(9).Family(wx.FONTFAMILY_TELETYPE)))
    open_btn = wx.Button(panel, label="Open release folder")
    open_btn.Disable()
    close_btn = wx.Button(panel, label="Cancel")
    link_btn = wx.Button(panel, label="View on GitHub")
    link_btn.Hide()

    buttons = wx.BoxSizer(wx.HORIZONTAL)
    buttons.Add(open_btn)
    buttons.Add(link_btn, 0, wx.LEFT, 8)
    buttons.AddStretchSpacer()
    buttons.Add(close_btn)
    forge = forge_panel(panel)
    texts = wx.BoxSizer(wx.VERTICAL)
    texts.AddStretchSpacer()
    texts.Add(head, 0, wx.EXPAND)
    texts.Add(title, 0, wx.EXPAND | wx.TOP, 10)
    texts.AddStretchSpacer()
    top = wx.BoxSizer(wx.HORIZONTAL)
    top.Add(texts, 1, wx.EXPAND | wx.RIGHT, 12)
    top.Add(forge)
    box = wx.BoxSizer(wx.VERTICAL)
    for w, prop in ((top, 0), (gauge, 0), (elapsed, 0), (log, 1), (buttons, 0)):
        box.Add(w, prop, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)
    box.AddSpacer(12)
    panel.SetSizer(box)

    timer = wx.Timer(frame)
    seen = {"log": 0, "done": False, "form": False}

    def refresh(_evt=None):
        s = progress.snapshot(seen["log"])
        seen["log"] = s["log_next"]
        if s["log"]:
            log.AppendText(s["log"])
        for w, text in ((head, s["head"]), (title, s["title"] or " "), (elapsed, "Elapsed " + s["elapsed"])):
            if w.GetLabelText() != text:
                w.SetLabelText(text)
        if gauge.GetValue() != s["percent"]:
            gauge.SetValue(s["percent"])
        if s["done"] and not seen["done"]:
            seen["done"] = True
            timer.Stop()
            forge.stop(s["state"])
            head.SetForegroundColour(COLORS[s["state"]])
            head.SetToolTip(s["head"])
            head.Refresh()
            close_btn.SetLabel("Close")
            open_btn.Enable(bool(s["out"]))
            link_btn.Show(bool(s["link"]))
            panel.Layout()
            frame.RequestUserAttention()
        if progress.question and not seen["form"]:
            seen["form"] = True
            forge.stop("running")
            question = progress.question
            reply = version_form.ask_window(frame, question, lambda: progress.question is not question)
            seen["form"] = False
            if reply is None:
                forge.play()
            elif reply["action"] == "cancel":
                frame.Close(True)
            else:
                progress.answer(reply)
                forge.play()

    def on_close(evt):
        if not seen["done"] and evt.CanVeto():
            ask = wx.MessageDialog(frame, "The release is still being built. Stop it?", "Ingot",
                                   wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION)
            answer = ask.ShowModal()
            ask.Destroy()
            if answer != wx.ID_YES and not seen["done"]:
                evt.Veto()
                return
        timer.Stop()
        forge.timer.Stop()
        frame.Destroy()

    frame.Bind(wx.EVT_TIMER, refresh, timer)
    frame.Bind(wx.EVT_CLOSE, on_close)
    close_btn.Bind(wx.EVT_BUTTON, lambda _e: frame.Close())
    open_btn.Bind(wx.EVT_BUTTON, lambda _e: open_folder(progress.out))
    link_btn.Bind(wx.EVT_BUTTON, lambda _e: webbrowser.open(progress.link))
    forge.play()
    refresh()
    timer.Start(200)
    frame.CentreOnScreen()
    frame.Show()
    frame.Raise()
    app.MainLoop()


# --------------------------------------------------------------------------- #
#  Browser page                                                                #
# --------------------------------------------------------------------------- #
PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Ingot</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{background:#0F172A;color:#E5E7EB;font:15px system-ui,sans-serif;margin:0 auto;max-width:860px;padding:28px 20px}
h1{font-size:22px;margin:0 0 6px;color:#fff;overflow-wrap:anywhere}
p{margin:6px 0;color:#CBD5E1;overflow-wrap:anywhere}
progress{width:100%;height:14px;margin:12px 0 4px;accent-color:#818CF8}
pre{background:#111827;padding:14px;height:52vh;overflow:auto;white-space:pre-wrap;font-size:13px}
label{display:block;margin:14px 0 4px}
input[type=checkbox]{width:auto;margin:0 8px 0 0}
input:not([type=checkbox]){width:100%;box-sizing:border-box;font:inherit;padding:8px;background:#111827;color:#fff;border:1px solid #64748B}
button{font:inherit;padding:8px 14px;margin:18px 8px 0 0;cursor:pointer}
.list{height:auto;max-height:22vh}#explain{white-space:pre-line}
select{width:100%;font:inherit;padding:8px;background:#111827;color:#fff;border:1px solid #64748B}
.code{font:bold 28px ui-monospace,monospace;color:#fff;letter-spacing:2px;margin-right:12px;user-select:all}
a{color:#A5B4FC}
header{display:flex;gap:16px;align-items:center;justify-content:space-between}
header div{min-width:0}canvas{flex:none;width:132px;height:98px}
.ok{color:#4ADE80}.warn{color:#FBBF24}.failed{color:#F87171}
</style></head><body>
<header><div><h1 id="head" role="status">Starting</h1><p id="title"></p></div>
<canvas id="forge" width="264" height="196" aria-hidden="true"></canvas></header>
<progress id="bar" max="100" value="0" aria-label="Release progress"></progress>
<form id="form" hidden></form>
<p>Elapsed <span id="elapsed">0:00</span></p><p id="out"></p><pre id="log"></pre>
<script>
const $ = id => document.getElementById(id);
let next = 0, misses = 0;
const FORGE = /*FORGE*/null;
let still = "";  // "", or the name of the picture to hold
function draw(shapes) {
  const c = $("forge").getContext("2d");
  c.setTransform(2, 0, 0, 2, 0, 0); c.clearRect(0, 0, 132, 98);
  for (const [color, alpha, points] of shapes) {
    c.globalAlpha = alpha; c.fillStyle = color; c.beginPath();
    points.forEach(p => c.lineTo(p[0], p[1])); c.closePath(); c.fill();
  }
}
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
function animate(now) {
  if (still || calm) draw(FORGE[still || "running"]);
  else draw(FORGE.working[Math.floor(now / 1000 * FORGE.fps) % FORGE.working.length]);
  if (!FORGE[still] || still === "running") requestAnimationFrame(animate);
}
requestAnimationFrame(animate);
function end(text, cls) { still = cls; $("head").textContent = text; $("head").className = cls; document.title = "Ingot: " + text; }
let asked = null;  // the question on the page, as text
function el(tag, props, parent) { const e = Object.assign(document.createElement(tag), props); parent.append(e); return e; }
function ask(q) {
  const form = $("form"), text = q && JSON.stringify(q);
  form.hidden = !q; still = q ? "running" : "";
  if (!q) { asked = null; return; }
  $("head").textContent = q.heading; document.title = "Ingot: " + q.heading;
  if (asked === text) return;
  asked = text;
  form.replaceChildren();
  el("p", {id: "explain", textContent: q.text}, form);
  const inputs = {};
  q.fields.forEach((f, i) => {
    const id = "f" + i;
    if (f.type === "link") { el("a", {href: f.value, target: "_blank", rel: "noopener", textContent: f.label}, el("p", {}, form)); return; }
    if (f.type === "check") {
      const box = el("label", {}, form);
      inputs[f.name] = el("input", {type: "checkbox", id: f.name, checked: f.value}, box);
      box.append(f.label);
      return;
    }
    el("label", {htmlFor: f.name || id, textContent: f.label}, form);
    if (f.type === "text") inputs[f.name] = el("input", {id: f.name, value: f.value, autocomplete: "off"}, form);
    if (f.type === "list") el("pre", {className: "list", textContent: f.value.join("\\n")}, form);
    if (f.type === "choice") {
      inputs[f.name] = el("select", {id: f.name}, form);
      f.choices.forEach(c => el("option", {value: c[0], textContent: c[1]}, inputs[f.name]));
      inputs[f.name].value = f.value;
    }
    if (f.type === "code") {
      const row = el("p", {}, form);
      el("span", {className: "code", textContent: f.value}, row);
      el("button", {type: "button", textContent: "Copy", onclick: () => navigator.clipboard.writeText(f.value)}, row);
    }
  });
  const enable = () => q.fields.forEach(f => { if (f.needs) inputs[f.name].disabled = !inputs[f.needs].checked; });
  enable(); form.onchange = enable;
  if (q.error) { el("p", {id: "error", className: "failed", textContent: q.error}, form).setAttribute("role", "alert"); }
  q.buttons.concat(q.cancel ? [["cancel", "Cancel"]] : []).forEach(b => el("button", {value: b[0], textContent: b[1]}, form));
  form.onsubmit = async e => {
    e.preventDefault();
    const reply = {action: e.submitter ? e.submitter.value : q.buttons[0][0]};
    for (const [name, i] of Object.entries(inputs)) reply[name] = i.type === "checkbox" ? i.checked : i.value;
    form.hidden = true;
    try { await fetch("answer", {method: "POST", body: JSON.stringify(reply)}); } catch (err) { /* poll() reports it */ }
    asked = null;
  };
  const first = form.querySelector("input:not([type=checkbox])");
  if (first) first.select();
}
async function poll() {
  try {
    const s = await (await fetch("state?from=" + next)).json();
    misses = 0; next = s.log_next;
    $("title").textContent = s.title; $("bar").value = s.percent; $("elapsed").textContent = s.elapsed;
    if (s.log) { $("log").textContent += s.log; $("log").scrollTop = $("log").scrollHeight; }
    if (s.done) { end(s.head, s.state); if (s.out) $("out").textContent = "Release folder: " + s.out;
      if (s.link) el("a", {href: s.link, textContent: "View the release on GitHub"}, el("p", {}, $("out")));
      return; }
    $("head").textContent = s.head; document.title = s.percent + "% Ingot";
    ask(s.question);
  } catch (e) {
    if (++misses > 5) { end("Ingot stopped before the release finished", "failed"); return; }
  }
  setTimeout(poll, 500);
}
poll();
</script></body></html>
""".replace("/*FORGE*/null", json.dumps(dict(
    {state: forge_anim.still(state) for state in COLORS}, working=forge_anim.working(), fps=forge_anim.FPS),
    separators=(",", ":")))


def run_browser(progress, worker, open_url=webbrowser.open):
    """Show the page until the job ends. Returns False if no browser could be opened."""
    final_seen = threading.Event()
    # The page can commit and tag, so its address holds a secret that other programs and pages don't know.
    base = "/%s/" % secrets.token_urlsafe(24)
    last_poll = [time.time()]

    class Handler(BaseHTTPRequestHandler):
        def allowed(self):
            # Only answer to our own address, so that other web pages can't read the log.
            return (self.headers.get("Host") == "127.0.0.1:%d" % self.server.server_port
                    and self.path.startswith(base))

        def do_POST(self):
            code = 403
            if self.allowed():
                code = 400
                try:
                    data = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 100000)))
                    question = progress.question
                    if self.path == base + "answer" and question:
                        progress.answer(version_form.clean_answer(question, data))
                        code = 204
                except (AttributeError, KeyError, TypeError, ValueError):
                    pass
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            path, _, query = self.path.partition("?")
            final = False
            if not self.allowed():
                code, kind, body = 403, "text/plain", b""
            elif path == base:
                code, kind, body = 200, "text/html; charset=utf-8", PAGE.encode("utf-8")
            elif path == base + "state":
                last_poll[0] = time.time()
                n = query.rpartition("=")[2]
                snap = progress.snapshot(int(n) if n.isdigit() else 0)
                final = snap["done"]
                snap["question"] = progress.question
                code, kind, body = 200, "application/json", json.dumps(snap).encode("utf-8")
            else:
                code, kind, body = 404, "text/plain", b""
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            if final:
                final_seen.set()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        if not open_url("http://127.0.0.1:%d%s" % (server.server_port, base)):
            return False
        while worker.is_alive():
            worker.join(1)
            # Browsers slow down hidden tabs to one poll a minute, so allow for that.
            if progress.question and time.time() - last_poll[0] > 180:
                print("[Ingot] the page was closed", flush=True)
                q = progress.question
                progress.answer(version_form.clean_answer(
                    q, {"action": "cancel" if q["cancel"] else q["buttons"][-1][0]}))
        final_seen.wait(10)  # let the page show the result before the server goes away
        return True
    finally:
        server.shutdown()
        server.server_close()


# --------------------------------------------------------------------------- #
def show(job):
    """Run job(progress) with the best display available. Returns (progress, "window", "browser" or "")."""
    progress = Progress()
    worker = start(job, progress)
    if os.environ.get("KICAD_RELEASE_NO_GUI") != "1":
        if window_available():
            try:
                run_window(progress)
                return progress, "window"
            except Exception as e:
                print("[Ingot] progress window unavailable (%s), using the browser" % e, flush=True)
        try:
            if run_browser(progress, worker):
                return progress, "browser"
        except Exception as e:
            print("[Ingot] progress page unavailable (%s)" % e, flush=True)
    progress.no_display()
    worker.join()
    return progress, ""
