"""
The forms that Ingot shows before and after a build.

A form is a dict, so that the window and the browser page show the same thing:

    heading, text   what this is about
    fields          list of {"name", "type", "label", "value"}; type is one of
                    text, check, choice (with "choices": [[value, label], ...]),
                    list (read only lines), code (to copy) or link (value is a URL).
                    "needs": name of a check that must be ticked for this field.
    buttons         list of [action, label]; the first one is the default
    cancel          False if the release can't be cancelled any more
    error           what was wrong with the last answer

The answer is {"action": ..., and the value of each text, check and choice}.
ask_window() shows a form with wxPython.
"""
import webbrowser

INPUTS = ("text", "check", "choice")


def form(heading, text, fields=(), buttons=(), cancel=True, error=""):
    return {"heading": heading, "text": text, "fields": list(fields), "buttons": [list(b) for b in buttons],
            "cancel": cancel, "error": error}


def field(kind, name, label, value="", **more):
    return dict({"type": kind, "name": name, "label": label, "value": value}, **more)


def clean_answer(q, data):
    """Only the fields and actions that the form has, with the right types."""
    actions = [b[0] for b in q["buttons"]] + (["cancel"] if q["cancel"] else [])
    if data.get("action") not in actions:
        raise ValueError("unknown action")
    out = {"action": data["action"]}
    for f in q["fields"]:
        if f["type"] in INPUTS:
            v = data.get(f["name"], f["value"])
            out[f["name"]] = v is True if f["type"] == "check" else str(v)
            if f["type"] == "choice" and out[f["name"]] not in [c[0] for c in f["choices"]]:
                raise ValueError("unknown choice")
    return out


def ask_window(parent, q, closed=None):
    """Show the form until a button is pressed, or until closed() is true (then returns None)."""
    import wx

    dlg = wx.Dialog(parent, title="Ingot", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
    box = wx.BoxSizer(wx.VERTICAL)
    inputs, dependent = {}, []
    result = {"action": None}

    def add(w, grow=0):
        box.Add(w, grow, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)
        return w

    def label(s, color=None, bold=False):
        w = wx.StaticText(dlg, label=s.replace("&", "&&"))
        if color:
            w.SetForegroundColour(color)
        if bold:
            f = w.GetFont()
            f.SetPointSize(f.GetPointSize() + 3)
            w.SetFont(f.Bold())
        w.Wrap(480)
        return add(w)

    def copy(text):
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(wx.TextDataObject(text))
            wx.TheClipboard.Close()

    label(q["heading"], bold=True)
    label(q["text"])
    for f in q["fields"]:
        kind, w = f["type"], None
        if kind not in ("check", "link"):
            label(f["label"])
        if kind == "text":
            w = add(wx.TextCtrl(dlg, value=f["value"]))
        elif kind == "check":
            w = add(wx.CheckBox(dlg, label=f["label"].replace("&", "&&")))
            w.SetValue(bool(f["value"]))
        elif kind == "choice":
            w = add(wx.Choice(dlg, choices=[c[1] for c in f["choices"]]))
            w.SetSelection([c[0] for c in f["choices"]].index(f["value"]))
        elif kind == "list":
            add(wx.ListBox(dlg, choices=f["value"], size=(480, 90)), 1)
        elif kind == "code":
            row = wx.BoxSizer(wx.HORIZONTAL)
            code = wx.TextCtrl(dlg, value=f["value"], style=wx.TE_READONLY | wx.TE_CENTRE)
            font = code.GetFont()
            font.SetPointSize(font.GetPointSize() + 6)
            code.SetFont(font.Bold())
            row.Add(code, 1, wx.EXPAND)
            button = wx.Button(dlg, label="Copy")
            button.Bind(wx.EVT_BUTTON, lambda _e, v=f["value"]: copy(v))
            row.Add(button, 0, wx.LEFT | wx.EXPAND, 8)
            add(row)
        elif kind == "link":
            button = add(wx.Button(dlg, label=f["label"].replace("&", "&&")))
            button.Bind(wx.EVT_BUTTON, lambda _e, v=f["value"]: webbrowser.open(v))
        if w:
            inputs[f["name"]] = (kind, w, f)
            if f.get("needs"):
                dependent.append((f["needs"], w))
    if q["error"]:
        label(q["error"], "#DC2626")

    def enable(_evt=None):
        for name, w in dependent:
            w.Enable(inputs[name][1].GetValue())

    enable()
    for kind, w, _f in inputs.values():
        if kind == "check":
            w.Bind(wx.EVT_CHECKBOX, enable)

    def end(action):
        result["action"] = action
        dlg.EndModal(wx.ID_OK)

    row = wx.BoxSizer(wx.HORIZONTAL)
    if q["cancel"]:
        button = wx.Button(dlg, wx.ID_CANCEL, "Cancel")
        row.Add(button)
    row.AddStretchSpacer()
    for i, (action, text) in reversed(list(enumerate(q["buttons"]))):
        button = wx.Button(dlg, label=text.replace("&", "&&"))
        button.Bind(wx.EVT_BUTTON, lambda _e, a=action: end(a))
        row.Add(button, 0, wx.LEFT, 8)
        if i == 0:
            button.SetDefault()
    box.Add(row, 0, wx.EXPAND | wx.ALL, 12)
    dlg.SetSizerAndFit(box)
    for kind, w, _f in inputs.values():
        if kind == "text":
            w.SetFocus()
            w.SelectAll()
            break
    timer = wx.Timer(dlg)
    if closed:
        dlg.Bind(wx.EVT_TIMER, lambda _e: closed() and dlg.IsModal() and end("closed"), timer)
        timer.Start(300)
    dlg.CentreOnScreen()
    dlg.ShowModal()
    timer.Stop()
    answer = {"action": result["action"]}
    for name, (kind, w, f) in inputs.items():
        answer[name] = f["choices"][w.GetSelection()][0] if kind == "choice" else w.GetValue()
    dlg.Destroy()
    if answer["action"] == "closed":
        return None
    if not answer["action"]:  # closed with Escape, Cancel or the title bar
        answer["action"] = "cancel" if q["cancel"] else q["buttons"][-1][0]
    return answer
