"""Exercise the distributed PowerShell payload in a temporary profile, never touch real Run entries."""
import base64
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "docs/public/GroupGuard-Link.cmd"

SETUP = r"""
$ErrorActionPreference='Stop'
$env:LOCALAPPDATA=$env:TEST_ROOT
$launcher=(Resolve-Path 'docs/public/GroupGuard-Link.cmd').Path
$s=[IO.File]::ReadAllText($launcher)
$body=$s.Substring($s.IndexOf('# GroupGuard Link for Windows'))
$hooks=@'
if($folder -ne (Join-Path $env:TEST_ROOT 'GroupGuardLink')){throw 'wrong profile'}
$startupKey=$env:TEST_ROOT
function Get-ItemProperty {return @{GroupGuardOllamaLink=$global:entry}}
function Remove-ItemProperty($LiteralPath,$Name) {if($LiteralPath -ne $env:TEST_ROOT){throw 'wrong target'};$global:entry=$null}
function New-ItemProperty {throw 'unexpected startup write'}
function Read-Host {return $global:answers.Dequeue()}
function Register-Link {throw 'unexpected registration'}
'@
$body=$body.Insert($body.IndexOf("if("+[char]36+"Mode -eq 'SelfTest')"),$hooks+[Environment]::NewLine)
$program=[scriptblock]::Create($body)
. $program -Mode SelfTest
function Run-Menu($answer){
    $global:answers=New-Object Collections.Queue
    $global:answers.Enqueue('5')
    $global:answers.Enqueue($answer)
    & $program -Launcher $launcher
    if($global:answers.Count){throw 'menu not reached'}
}
"""
CHECK = r"""
$global:entry=$startupCommand
Run-Menu 'cancel'
if(!$global:entry -or !(Test-Path -LiteralPath $key) -or (Test-Path -LiteralPath $installed)){throw 'cancel changed files'}
$global:entry='other.exe'
try {Run-Menu 'UNINSTALL';throw 'accepted collision'} catch {if($_.Exception.Message -notlike '同名*'){throw}}
if($global:entry -ne 'other.exe' -or !(Test-Path -LiteralPath $key)){throw 'unrelated entry lost'}
$global:entry=$startupCommand
[IO.File]::WriteAllText($installed,('# GroupGuard Link for Windows'+[Environment]::NewLine+'param($Mode); Start-Sleep -Seconds 45'),$utf8)
$worker=Start-Process -FilePath $ps -ArgumentList $workerArgs -WindowStyle Hidden -PassThru
try {
    $tunnel=Start-Process -FilePath $ssh -ArgumentList ((Get-LinkArguments)+' -p '+$env:TEST_PORT+' gg-ollama@127.0.0.1 groupguard') -WorkingDirectory $folder -WindowStyle Hidden -PassThru
    try {
        Start-Sleep -Milliseconds 600
        if($worker.HasExited -or $tunnel.HasExited){throw 'fixture exited early'}
        [IO.File]::WriteAllText((Join-Path $folder 'worker.pid'),[string]$PID,$utf8)
        if(@(Get-LinkProcesses).Count -ne 2){throw 'expected a dedicated worker and SSH client'}
        Run-Menu 'UNINSTALL'
        if($global:entry -or !$worker.WaitForExit(1000) -or !$tunnel.WaitForExit(1000)){throw "connection state remains"}
    } finally {if(!$tunnel.HasExited){$tunnel.Kill()}}
} finally {if(!$worker.HasExited){$worker.Kill()}}
if(@(Get-ChildItem -LiteralPath $folder -Force).Count -ne 1){throw 'unexpected leftovers'}
$global:answers.Enqueue('UNINSTALL')
& $program -Mode Uninstall
"""
LINK = r"""
try {Run-Menu 'UNINSTALL';throw 'accepted hard link'} catch {if($_.Exception.Message -notlike '发现非普通*'){throw}}
"""
EMPTY = r"""
Run-Menu 'UNINSTALL'
if(Test-Path -LiteralPath $folder){throw 'directory remains'}
$global:answers.Enqueue('UNINSTALL')
& $program -Mode Uninstall
if(Test-Path -LiteralPath $folder){throw 'directory recreated'}
"""


@unittest.skipUnless(os.name == "nt", "Windows PowerShell only")
class WindowsUninstallTests(unittest.TestCase):
    def execute(self, temp, case, port=0):
        program = base64.b64encode((SETUP + case + '\nWrite-Host OK').encode("utf-16le")).decode()
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", program],
            cwd=ROOT,
            capture_output=True,
            timeout=30,
            env=dict(os.environ, TEST_ROOT=temp, TEST_PORT=str(port)),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace").split('<S S="Error">')[1:4])

    def test_vertical_menu_and_disconnect(self):
        buttons = [line.strip().split("'")[1].strip()[0] for line in LAUNCHER.read_text("utf8").splitlines()
                   if line.strip().startswith("Write-Host '  ") and line.strip().split("'")[1].strip()[0].isdigit()]
        self.assertEqual(buttons, list("123450"))
        with tempfile.TemporaryDirectory(prefix="GG Link ") as temp, socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            folder = Path(temp) / "GroupGuardLink"
            folder.mkdir()
            for file in ("known_hosts", "id_ed25519", "id_ed25519.pub", "status.txt", "paused", "keep.txt"):
                (folder / file).write_text("test")
            (folder / "id_ed25519.pub").write_text("ssh-ed25519 " + "A" * 68 + " GroupGuard")
            self.execute(temp, CHECK, server.getsockname()[1])
            self.assertEqual((folder / "keep.txt").read_text(), "test")
            self.assertFalse((folder / "id_ed25519").exists())

    def test_incomplete_setup_and_second_uninstall(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "GroupGuardLink"
            folder.mkdir()
            (folder / "link.json").write_text("broken")
            self.execute(temp, EMPTY)
            self.assertFalse(folder.exists())

    def test_hard_link_conflict(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "GroupGuardLink"
            folder.mkdir()
            other = Path(temp) / "keep"
            other.write_text("keep")
            os.link(other, folder / "id_ed25519")
            self.execute(temp, LINK)
            self.assertEqual((folder / "id_ed25519").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
