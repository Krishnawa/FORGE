"""
The form that asks for a version before a release.

describe() gives the texts, which the window and the browser page share.
ask_window() shows the form with wxPython. See board_version.ensure_version().
"""


def describe(q):
    """(heading, explanation, can a version be saved) for a question from ensure_version()."""
    if q.get("push_failed"):
        return ("%s was not pushed to GitHub" % q["push_failed"],
                "The version is saved on this computer, so you can also build now and push it later.", False)
    skip = "You can still build without a version."
    if q["blocked"]:
        return "A version can't be saved now", q["blocked"] + " " + skip, False
    if not q["repo"]:
        text = ("This project has no version history yet. Saving a version starts one: "
                "a git repository in the project folder.")
    elif q["files"]:
        text = ("The board has changes that are not in a saved version, "
                "so the release would be marked \"dirty\".")
    else:
        text = "The board is saved in git, but it has no version number yet."
    if q["last"]:
        text += " The last version is %s." % q["last"]
    text += " If the schematic is open, save it first."
    return "Give this release a version", text, True


ADDRESS_LABEL = "GitHub repository address (create an empty repository on github.com first)"


def push_label(q):
    return "Also push to GitHub, with the version tag" + (" (%s)" % q["remote"] if q["remote"] else "")


def buttons(q):
    """(label of the main button or "", label of the skip button)."""
    if q.get("push_failed"):
        return "Try again", "Build without pushing"
    return "" if q["blocked"] else "Save version and build", "Build without a version"


def ask_window(parent, q):
    import wx

    heading, text, can_save = describe(q)
    dlg = wx.Dialog(parent, title="Ingot", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
    box = wx.BoxSizer(wx.VERTICAL)

    def add(w, grow=0):
        box.Add(w, grow, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)
        return w

    def label(s, color=None, bold=False):
        w = wx.StaticText(dlg, label=s.replace("&", "&&"))
        if color:
            w.SetForegroundColour(color)
        if bold:
            f = w.GetFont()
            f.SetPointSize(f.GetPointSize() + 3)
            w.SetFont(f.Bold())
        w.Wrap(460)
        return add(w)

    label(heading, bold=True)
    label(text)
    version = note = push = address = None
    if can_save:
        label("Version")
        version = add(wx.TextCtrl(dlg, value=q["version"]))
        label("What changed (optional)")
        note = add(wx.TextCtrl(dlg, value=q["note"]))
        if q["files"]:
            label("Files that will be saved (%d)" % len(q["files"]))
            add(wx.ListBox(dlg, choices=q["files"], size=(460, 110)), 1)
        push = add(wx.CheckBox(dlg, label=push_label(q).replace("&", "&&")))
        push.SetValue(q["push"])
        if not q["remote"]:
            label(ADDRESS_LABEL)
            address = add(wx.TextCtrl(dlg, value=q["address"]))
            address.Enable(q["push"])
            push.Bind(wx.EVT_CHECKBOX, lambda _e: address.Enable(push.GetValue()))
    elif q.get("push_failed") and q["address"]:
        label(ADDRESS_LABEL)
        address = add(wx.TextCtrl(dlg, value=q["address"]))
    if q["error"]:
        label(q["error"], "#DC2626")

    row = wx.BoxSizer(wx.HORIZONTAL)
    row.Add(wx.Button(dlg, wx.ID_CANCEL, "Cancel"))
    row.AddStretchSpacer()
    main_text, skip_text = buttons(q)
    skip = wx.Button(dlg, wx.ID_NO, skip_text)
    skip.Bind(wx.EVT_BUTTON, lambda _e: dlg.EndModal(wx.ID_NO))
    row.Add(skip, 0, wx.LEFT, 24)
    if main_text:
        save = wx.Button(dlg, wx.ID_OK, main_text)
        save.SetDefault()
        row.Add(save, 0, wx.LEFT, 8)
    if can_save:
        version.SetFocus()
        version.SelectAll()
    box.Add(row, 0, wx.EXPAND | wx.ALL, 12)
    dlg.SetSizerAndFit(box)
    dlg.CentreOnScreen()
    code = dlg.ShowModal()
    answer = {"action": {wx.ID_OK: "save", wx.ID_NO: "skip"}.get(code, "cancel"),
              "version": version.GetValue() if version else "", "note": note.GetValue() if note else "",
              "push": bool(push and push.GetValue()), "address": address.GetValue() if address else ""}
    dlg.Destroy()
    return answer
