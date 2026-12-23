#!/usr/bin/env python3
"""
Ingot: IPC API plugin (KiCad 9, 10 and later).

KiCad launches this file when you press the toolbar button in the PCB Editor.
It connects back to KiCad through the IPC API (kicad-python / kipy), saves the
board, offers to save a version if it has changes, runs kicad_release.py against the
open project, shows progress, and publishes the result to GitHub if asked to.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import progress_ui  # noqa: E402


def notify(msg):
    # KiCad 10.0.1+ shows plugin stdout/stderr in the status bar warnings.
    print("[Ingot] " + msg, flush=True)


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


def release(progress):
    """The whole job, run in the background while progress_ui shows how far it is."""
    progress.prepare("Saving the board")
    try:
        pcb, cli, version = connect()
    except Exception as e:
        # The window shortens a long headline, so the details go in the log.
        notify("%s\nCheck that the KiCad API is enabled in Preferences > Plugins, then restart KiCad." % e)
        progress.finish("failed", "Could not talk to KiCad")
        return
    progress.title = "%s  \u00b7  KiCad %s" % (pcb, version)
    import board_version
    import github_publish
    project = os.path.dirname(pcb)
    version = board_version.ask_version(project, progress, github_publish.setup)
    if version is None:
        progress.finish("warn", "Release cancelled")
        return
    # The engine may have to install Python packages before its first step.
    progress.prepare("Preparing the release")
    import kicad_release
    kicad_release.Log.on_step = progress.on_step
    rc, out = kicad_release.run_release(build_argv(pcb, cli))
    failed = [name for name, status, _ in kicad_release.Log.steps if status == "FAILED"]
    published = ""
    if version["plan"]:
        progress.built = True
        done, progress.link = github_publish.publish(project, str(out), version, progress)
        published = " and published to GitHub" if done else ", not published to GitHub"
    if failed:
        progress.finish("warn", "Finished, but %d step(s) failed: %s" % (len(failed), ", ".join(failed)),
                        str(out), rc)
    else:
        progress.finish("warn" if version["plan"] and not done else "ok", "Release finished" + published, str(out), rc)


def main():
    progress, display = progress_ui.show(release)
    if progress.state == "running":
        notify("cancelled")
    else:
        notify("%s %s" % (progress.message, progress.out))
    # The window has its own button for this.
    if progress.out and display != "window":
        progress_ui.open_folder(progress.out)
    return progress.rc


if __name__ == "__main__":
    sys.exit(main())
