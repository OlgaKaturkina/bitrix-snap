Option Explicit
Dim fso, shell, appDir, pythonw, appScript, cmd

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

appDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = appDir & "\.venv\Scripts\pythonw.exe"
appScript = appDir & "\app.py"

If Not fso.FileExists(pythonw) Then
    MsgBox "Virtual environment (.venv) not found." & vbCrLf & "Please run install.bat first.", vbExclamation, "BitrixSnap"
    WScript.Quit 1
End If

shell.CurrentDirectory = appDir
cmd = """" & pythonw & """ """ & appScript & """"
shell.Run cmd, 0, False
