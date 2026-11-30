Option Explicit
' TestWorkbench desktop workbench launcher (double-click, no console window).
Dim fso, sh, here, py, server, portFile, i
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
py = fso.BuildPath(here, "..\app-src\backend\.venv\Scripts\python.exe")
server = fso.BuildPath(here, "workbench_gui_server.py")

If Not fso.FileExists(server) Then
    MsgBox "Cannot find workbench_gui_server.py next to this launcher.", 16, "TestWorkbench"
    WScript.Quit 1
End If
If Not fso.FileExists(py) Then py = "python"

portFile = sh.ExpandEnvironmentStrings("%TEMP%") & "\tw-gui.port"
' Keep an existing port file: a running server reuses it to open another window
' instead of creating a second telnet session to the ONU.

' 0 = hidden window; the server opens its own Edge/Chrome app window.
sh.Run """" & py & """ """ & server & """", 0, False

For i = 1 To 30
    If fso.FileExists(portFile) Then Exit For
    WScript.Sleep 200
Next
If Not fso.FileExists(portFile) Then
    MsgBox "Workbench service did not start." & vbCrLf & _
           "Check log: " & sh.ExpandEnvironmentStrings("%TEMP%") & "\tw-gui-server.log", _
           16, "TestWorkbench"
End If
WScript.Quit 0
