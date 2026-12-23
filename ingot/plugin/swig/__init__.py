"""
Ingot: legacy action plugin for KiCad 7 and 8 (SWIG / pcbnew API).
KiCad 9, 10 and later use the IPC plugin (plugin.json) instead.
"""
import os
import re
import subprocess
import sys

import pcbnew
import wx

from . import board_version, github_publish, version_form

HERE = os.path.dirname(os.path.abspath(__file__))


def current_step(log):
    """(index, total, name) of the step now running, read from the engine's log."""
    with open(log, encoding="utf-8", errors="replace") as fh:
        steps = re.findall(r"^ *\[ *(\d+)/(\d+)\] (.+) \.\.\.$", fh.read(), re.M)
    return (int(steps[-1][0]), int(steps[-1][1]), steps[-1][2]) if steps else None


class Ui:
    """What board_version and github_publish need to talk to the user."""

    def __init__(self):
        self.busy = None

    def ask(self, form, until=None):
        self.busy = None
        return version_form.ask_window(None, form, until)

    def status(self, text):
        self.busy = None
        self.busy = wx.BusyInfo(text + " ...")
        wx.Yield()

    def say(self, text):
        print(text)


class IngotPlugin(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "Ingot"
        self.category = "Fabrication"
        self.description = "Build Gerbers, drill, BOM, PnP, STEP, renders and modern PDFs in one click"
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(HERE, "icon-24.png")
        self.dark_icon_file_name = os.path.join(HERE, "icon-dark-24.png")

    def Run(self):
        board = pcbnew.GetBoard()
        pcb = board.GetFileName()
        if not pcb:
            wx.MessageBox("Save the board first.", "Ingot")
            return
        try:
            pcbnew.SaveBoard(pcb, board)
        except Exception:
            pass
        project = os.path.dirname(pcb)
        ui = Ui()
        version = board_version.ask_version(project, ui, github_publish.setup)
        ui.busy = None
        if version is None:
            return
        exe = sys.executable
        # On Windows/macOS sys.executable inside KiCad can be the KiCad binary itself.
        if not os.path.basename(exe).lower().startswith("python"):
            cand = os.path.join(os.path.dirname(exe), "python.exe" if os.name == "nt" else "python3")
            exe = cand if os.path.isfile(cand) else "python3"
        log = os.path.join(os.path.dirname(pcb), "release", "last_release.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        dlg = wx.ProgressDialog("Ingot", "Preparing the release for %s ..." % os.path.basename(pcb) + " " * 40,
                                maximum=100,
                                parent=None, style=wx.PD_APP_MODAL | wx.PD_ELAPSED_TIME)
        with open(log, "w", encoding="utf-8") as fh:
            p = subprocess.Popen([exe, os.path.join(HERE, "kicad_release.py"), pcb],
                                 stdout=fh, stderr=subprocess.STDOUT, cwd=os.path.dirname(pcb))
            while p.poll() is None:
                step = current_step(log)
                if step:
                    dlg.Update(100 * (step[0] - 1) // step[1], "Step %d of %d: %s" % step)
                else:
                    dlg.Pulse()
                wx.MilliSleep(200)
                wx.Yield()
        dlg.Destroy()
        text = open(log, encoding="utf-8", errors="replace").read()
        if version["plan"]:
            out = re.search(r"^Done: (.+)$", text, re.M)
            done, link = github_publish.publish(project, out.group(1), version, ui, exe) if out else (False, "")
            ui.busy = None
            text += "\n" + ("Published to GitHub: %s" % link if done else "Not published to GitHub.")
        tail = "\n".join(text.strip().splitlines()[-25:])
        wx.MessageBox(tail, "Ingot " + ("finished" if p.returncode == 0 else "finished with errors"))
        out = os.path.join(os.path.dirname(pcb), "release")
        try:
            if sys.platform.startswith("win"):
                os.startfile(out)  # noqa
            elif sys.platform == "darwin":
                subprocess.Popen(["open", out])
            else:
                subprocess.Popen(["xdg-open", out])
        except Exception:
            pass


IngotPlugin().register()
