#Requires -Version 5.1
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open PowerShell as Administrator.'
}
$python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
if ($python -notlike "$env:ProgramFiles\*") {
    throw 'Install 64-bit Python 3.11+ for all users under Program Files and add it to PATH.'
}
$payload = '@BUNDLE@'
$bootstrap = "import sys,json,base64; assert sys.version_info >= (3,11); bundle=json.loads(base64.b64decode(sys.stdin.buffer.read())); exec(compile(base64.b64decode(bundle['files']['windows.py']),'windows.py','exec'))"
$payload | & $python -I -B -X utf8 -c $bootstrap install
if ($LASTEXITCODE -ne 0) { throw 'easytier-panel Agent installation failed.' }
