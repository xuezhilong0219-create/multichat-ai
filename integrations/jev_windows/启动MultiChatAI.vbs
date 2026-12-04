Option Explicit
' Double-click launcher: explicitly runs the venv pythonw with main.py.
' This avoids Windows resolving the generic pythonw.exe app entry to IDLE.
Dim fso, sh, here, py
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
py = fso.BuildPath(here, ".venv\Scripts\pythonw.exe")
If Not fso.FileExists(py) Then
  MsgBox "Virtual environment not found. Create it first: python -m venv .venv", 16, "MultiChat AI"
  WScript.Quit 1
End If
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = here
sh.Run Chr(34) & py & Chr(34) & " -B main.py", 0, False
