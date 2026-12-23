#!/usr/bin/env python3
"""
Ingot: IPC API plugin (KiCad 9, 10 and later).

KiCad launches this file when you press the toolbar button in the PCB Editor.
It connects back to KiCad through the IPC API (kicad-python / kipy), saves the
board, then runs kicad_release.py against the open project and shows progress.
"""
import os
import queue
import subprocess
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def notify(msg):
    # KiCad 10.0.1+ shows plugin stdout/stderr in the status bar warnings.
    print("[Ingot] " + msg, flush=True)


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


def connect():
    """Find the open board and project through the IPC API."""
    from kipy import KiCad
    try:
        kicad = KiCad(timeout_ms=60000)
    except TypeError:
        kicad = KiCad()
    board = kicad.get_board()
    # Save first: kicad-cli reads the files on disk.
    try:
        if not hasattr(board, "is_document_modified") or board.is_document_modified():
            board.save()
    except Exception as e:  # older API versions
        notify("could not save the board automatically (%s); using the last saved file" % e)
    proj_dir = ""
    try:
        proj_dir = board.get_project().path
    except Exception:
        pass
    if not proj_dir:
        proj_dir = board.document.project.path
    pcb = os.path.join(proj_dir, board.name)
    cli = None
    try:
        cli = kicad.get_kicad_binary_path("kicad-cli")
    except Exception:
        pass
    version = ""
    try:
        version = kicad.get_version().full_version
    except Exception:
        pass
    return pcb, cli, version


def build_argv(pcb, cli):
    argv = [pcb]
    if cli and os.path.isfile(cli):
        argv += ["--kicad-cli", cli]
    return argv


# --------------------------------------------------------------------------- #
#  Progress window (tkinter when available, otherwise headless)                #
# --------------------------------------------------------------------------- #
class QueueWriter:
    def __init__(self, q, orig):
        self.q, self.orig = q, orig

    def write(self, s):
        if s:
            self.q.put(s)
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


def run_with_window(argv, title):
    import tkinter as tk
    from tkinter import ttk

    q = queue.Queue()
    result = {}

    def worker():
        import kicad_release
        so, se = sys.stdout, sys.stderr
        sys.stdout = QueueWriter(q, so)
        sys.stderr = QueueWriter(q, se)
        try:
            rc, out = kicad_release.run_release(argv)
            failed = [n for n, st, _ in kicad_release.Log.steps if st == "FAILED"]
            result.update(rc=rc, out=str(out), failed=failed)
        except SystemExit as e:
            result.update(rc=1, err=str(e.code))
        except Exception:
            result.update(rc=1, err=traceback.format_exc())
        finally:
            sys.stdout, sys.stderr = so, se
            q.put(None)

    root = tk.Tk()
    root.title("Ingot")
    root.geometry("760x480")
    root.configure(bg="#0F172A")
    head = tk.Frame(root, bg="#0F172A")
    head.pack(fill="x", padx=16, pady=(14, 6))
    tk.Label(head, text="Production release", fg="white", bg="#0F172A",
             font=("Segoe UI", 15, "bold")).pack(anchor="w")
    status = tk.Label(head, text=title, fg="#A5B4FC", bg="#0F172A", font=("Segoe UI", 9))
    status.pack(anchor="w")
    bar = ttk.Progressbar(root, mode="indeterminate")
    bar.pack(fill="x", padx=16, pady=6)
    bar.start(12)
    btns = tk.Frame(root, bg="#0F172A")
    btns.pack(side="bottom", fill="x", padx=16, pady=(0, 12))
    open_btn = tk.Button(btns, text="Open release folder", state="disabled",
                         command=lambda: open_folder(result.get("out", "")))
    open_btn.pack(side="left")
    tk.Button(btns, text="Close", command=root.destroy).pack(side="right")
    txt = tk.Text(root, bg="#111827", fg="#E5E7EB", insertbackground="white", relief="flat",
                  font=("Consolas" if sys.platform.startswith("win") else "Monospace", 9))
    txt.pack(fill="both", expand=True, padx=16, pady=6)
    txt.tag_config("ok", foreground="#4ADE80")
    txt.tag_config("bad", foreground="#F87171")
    txt.tag_config("head", foreground="#38BDF8")

    def pump():
        done = False
        while True:
            try:
                s = q.get_nowait()
            except queue.Empty:
                break
            if s is None:
                done = True
                break
            tag = "ok" if "[ok]" in s else "bad" if "[!!]" in s else "head" if s.strip().startswith("==") else None
            txt.insert("end", s, tag)
            txt.see("end")
        if done:
            bar.stop()
            bar.configure(mode="determinate", value=100)
            if result.get("err"):
                status.configure(text="Failed: " + result["err"].strip().splitlines()[-1], fg="#F87171")
                txt.insert("end", "\n" + result["err"], "bad")
            else:
                failed = result.get("failed") or []
                ok = not failed
                status.configure(text=("Done: " + result.get("out", "")) if ok else
                                 ("Done, %d step(s) failed: %s" % (len(failed), ", ".join(failed))),
                                 fg="#4ADE80" if ok else "#FBBF24")
                open_btn.configure(state="normal")
        else:
            root.after(150, pump)

    threading.Thread(target=worker, daemon=True).start()
    root.after(150, pump)
    root.mainloop()
    return result


def main():
    t0 = time.time()
    try:
        pcb, cli, version = connect()
    except Exception as e:
        notify("could not talk to KiCad: %s. Is the API server enabled (Preferences > Plugins)?" % e)
        return 1
    notify("building release for %s (KiCad %s)" % (os.path.basename(pcb), version))
    argv = build_argv(pcb, cli)
    try:
        import tkinter  # noqa: F401
        has_tk = True
    except Exception:
        has_tk = False
    if has_tk and os.environ.get("KICAD_RELEASE_NO_GUI") != "1":
        try:
            res = run_with_window(argv, "%s  \u00b7  KiCad %s" % (pcb, version))
            return res.get("rc", 1)
        except Exception as e:  # no display, etc.
            notify("progress window unavailable (%s), running without it" % e)
    import kicad_release
    rc, out = kicad_release.run_release(argv)
    notify("release ready in %.0f s: %s" % (time.time() - t0, out))
    open_folder(str(out))
    return rc


if __name__ == "__main__":
    sys.exit(main())
