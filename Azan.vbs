' Azan launcher: double-click to start the app window with no console window.
' If the app is already running, it brings that window to the front instead of
' starting a second copy, so only one Azan shows in the taskbar.

Option Explicit

Dim shell, fso, wmi, procs, proc, appDir, script, pythonw, cmdLine

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

appDir = fso.GetParentFolderName(WScript.ScriptFullName)
script = appDir & "\azan.py"

' Already running? Bring it to the front and stop.
Set wmi = GetObject("winmgmts:\\.\root\cimv2")
Set procs = wmi.ExecQuery("SELECT CommandLine FROM Win32_Process " & _
    "WHERE Name = 'pythonw.exe' OR Name = 'python.exe'")
For Each proc In procs
    cmdLine = LCase(proc.CommandLine & "")
    ' Matches "azan.py" started any way (full or relative path, python or pythonw),
    ' but not one-off runs like --test / --list.
    If InStr(cmdLine, "azan.py") > 0 And InStr(cmdLine, "--") = 0 Then
        shell.AppActivate "Azan"
        WScript.Quit 0
    End If
Next

' Prefer the project's virtual env; fall back to pythonw on PATH.
pythonw = appDir & "\env\Scripts\pythonw.exe"
If Not fso.FileExists(pythonw) Then pythonw = "pythonw.exe"

shell.CurrentDirectory = appDir
' pythonw has no console window; 1 = show the app window normally,
' False = don't wait for it to exit
shell.Run """" & pythonw & """ """ & script & """", 1, False
