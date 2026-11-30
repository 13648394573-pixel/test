Option Explicit
' TestWorkbench - double-click entry point at the project root.
' Starts the hidden local service; the service opens its own Edge/Chrome app window.
Dim fso, sh, root, py, server, portFile, i
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)
py = root & "\app-src\backend\.venv\Scripts\python.exe"
server = root & "\tools\workbench_gui_server.py"

If Not fso.FileExists(server) Then
    MsgBox "Cannot find tools\workbench_gui_server.py", 16, "TestWorkbench"
    WScript.Quit 1
End If
If Not fso.FileExists(py) Then py = "python"

portFile = sh.ExpandEnvironmentStrings("%TEMP%") & "\tw-gui.port"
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
