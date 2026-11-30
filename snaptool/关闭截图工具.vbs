Set objWMIService = GetObject("winmgmts:\\.\root\cimv2")
Set colProcesses = objWMIService.ExecQuery("Select * from Win32_Process Where Name = 'pythonw.exe'")
For Each objProcess In colProcesses
    If InStr(objProcess.CommandLine, "snaptool.pyw") > 0 Then
        objProcess.Terminate()
    End If
Next
