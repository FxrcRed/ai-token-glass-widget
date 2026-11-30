Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
appPath = fso.BuildPath(scriptDir, "widget_app.py")

pyw = ""
venvPyw = fso.BuildPath(scriptDir, ".venv\Scripts\pythonw.exe")
If fso.FileExists(venvPyw) Then
  pyw = venvPyw
End If

If pyw = "" Then
  pathEnv = shell.ExpandEnvironmentStrings("%PATH%")
  For Each dir In Split(pathEnv, ";")
    dir = Trim(dir)
    If Len(dir) > 0 Then
      cand = fso.BuildPath(dir, "pythonw.exe")
      If fso.FileExists(cand) Then
        pyw = cand
        Exit For
      End If
    End If
  Next
End If

If pyw = "" Then
  versions = Array("Python314", "Python313", "Python312", "Python311")
  For Each ver In versions
    fallback = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%\Programs\Python\" & ver & "\pythonw.exe")
    If fso.FileExists(fallback) Then
      pyw = fallback
      Exit For
    End If
  Next
End If

If pyw = "" Then
  pyw = "pythonw.exe"
End If

shell.Run """" & pyw & """ """ & appPath & """", 0, False
