' Abre o app sem deixar a janela preta do prompt na tela.
' Se o Python nao estiver instalado, mostra um aviso em vez de
' fechar em silencio.
Option Explicit
Dim fso, sh, pasta, cmd, r
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")
pasta = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = pasta

r = sh.Run("cmd /c py -3 -c ""import sys""", 0, True)
If r = 0 Then
    sh.Run "cmd /c py -3 """ & pasta & "\wifidoc.py""", 0, False
Else
    r = sh.Run("cmd /c python -c ""import sys""", 0, True)
    If r = 0 Then
        sh.Run "cmd /c python """ & pasta & "\wifidoc.py""", 0, False
    Else
        MsgBox "O Python nao foi encontrado." & vbCrLf & vbCrLf & _
               "Instale em python.org/downloads e marque " & _
               """Add python.exe to PATH"" na primeira tela do " & _
               "instalador. Depois abra este atalho de novo.", _
               vbExclamation, "Diagnostico Wi-Fi"
    End If
End If
