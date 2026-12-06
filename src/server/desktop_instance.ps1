param([ValidateSet('Inspect','ReplaceWindows','BeforeLaunch')] [string]$Mode='Inspect', [int]$BackendPid=0, [string]$Executable)
$ErrorActionPreference='Stop'
$profilePath=[IO.Path]::Combine($env:LOCALAPPDATA,'FGO_MAA','webview_profile')
$browserFilter='(?i)(?:^|\s)"?--user-data-dir="?'+[regex]::Escape($profilePath)+'"?(?:\s|$)'
$browserRoots=@(Get-CimInstance Win32_Process -Filter "Name='msedge.exe' OR Name='chrome.exe'" | Where-Object { $_.CommandLine -match $browserFilter -and $_.CommandLine -notmatch '(?:^|\s)--type=' })
Add-Type @'
using System;
using System.Text;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public static class FgoWindows {
  delegate bool EnumProc(IntPtr hwnd, IntPtr data);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc callback, IntPtr data);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int max);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint pid);
  public static int Count(uint process) {
    int count=0;
    EnumWindows(delegate(IntPtr h,IntPtr data){ uint pid; GetWindowThreadProcessId(h,out pid);
      if(pid==process && IsWindowVisible(h)) { var title=new StringBuilder(512); GetWindowText(h,title,title.Capacity);
        if(title.ToString().StartsWith("FGO MAA Assistant",StringComparison.OrdinalIgnoreCase)) count++; }
      return true; },IntPtr.Zero);
    return count;
  }
}
'@
function Get-WindowCount($processes) {
    $n=0
    foreach($item in $processes){$n += [FgoWindows]::Count([uint32]$item.ProcessId)}
    return $n
}
$windowCount=Get-WindowCount $browserRoots
if ($Mode -eq 'Inspect') {
    [pscustomobject]@{windows=$windowCount;browser_pids=@($browserRoots.ProcessId);backend_pids=@((Get-Process -Name FGO-MAA -ErrorAction SilentlyContinue).Id)} | ConvertTo-Json -Compress
    exit 0
}
if (!$Executable -or !(Test-Path -LiteralPath $Executable -PathType Leaf)) {throw 'Client executable missing'}
$Executable=[IO.Path]::GetFullPath($Executable)
# Bind listeners to an owned executable before calling its local API.
$workerPids=@(Get-CimInstance Win32_Process -Filter "Name='FGO-MAA.exe'" |
    Where-Object { $_.CommandLine -match '(?:^|\s)--account-worker(?:\s|$)' } |
    Select-Object -ExpandProperty ProcessId)
$backends=@(Get-Process -Name FGO-MAA -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Executable -and $_.Id -notin $workerPids })
function Get-Port($proc) {
    $ports=@(Get-NetTCPConnection -State Listen -OwningProcess $proc.Id -ErrorAction SilentlyContinue |
       Where-Object {$_.LocalAddress -eq '127.0.0.1' -and $_.LocalPort -ge 18888 -and $_.LocalPort -lt 18898})
    if($ports.Count -eq 1){return $ports[0].LocalPort}
}
if ($Mode -eq 'BeforeLaunch') {
    if (!($backends | Where-Object {$_.Id -eq $BackendPid})) {throw 'Unrecognized launching process'}
    $launchTime=($backends | Where-Object {$_.Id -eq $BackendPid}).StartTime
    $old=@($backends | Where-Object {$_.Id -ne $BackendPid -and $_.StartTime -le $launchTime})
    foreach($proc in $old) {
        $port=Get-Port $proc
        if (!$port) {
            if (((Get-Date)-$proc.StartTime).TotalSeconds -lt 45) {exit 23}
            continue
        }
        $base="http://127.0.0.1:$port/api/"
        $tasks=Invoke-RestMethod ($base+'logs') -TimeoutSec 5
        if ($tasks.is_running -or $tasks.accounts_running -or
            (Invoke-RestMethod ($base+'capture/status') -TimeoutSec 5).listening -or
            (Invoke-RestMethod ($base+'quests/sync/status') -TimeoutSec 5).running) {
            Write-Output 'Previous client is busy; keeping its existing window.'
            exit 23
        }
    }
    foreach($proc in $old){
        if (!$proc.HasExited){$proc.Kill()}
        if (!$proc.WaitForExit(10000)){throw 'Previous client did not exit'}
    }
} else {
    $active=@($backends | Where-Object {$_.Id -eq $BackendPid})
    if ($active.Count -ne 1 -or $backends.Count -ne 1) {throw 'Expected one verified client backend'}
    $port=Get-Port $active[0]
    if(!$port -or (Invoke-RestMethod "http://127.0.0.1:$port/api/ping" -TimeoutSec 5).status -ne 'ok') {throw 'Active client is unreachable'}
    $browserPath=$browserRoots | Select-Object -First 1 -ExpandProperty ExecutablePath
}
# The private Edge profile shares one browser process across its app windows.
# Ending just this browser avoids the old pages' beforeunload /api/stop request.
foreach($item in $browserRoots){
    $proc=Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
    if($proc -and $proc.Path -eq $item.ExecutablePath){
        $proc.Kill()
        if(!$proc.WaitForExit(10000)){throw 'Private browser did not exit'}
    }
}
if($Mode -eq 'ReplaceWindows'){
    if (!$browserPath) {
        $browserPath=@("$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe","${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe","$env:ProgramFiles\Google\Chrome\Application\chrome.exe") | Where-Object {Test-Path -LiteralPath $_} | Select-Object -First 1
    }
    if(!$browserPath) {throw 'Client browser missing'}
    Start-Process -FilePath $browserPath -ArgumentList @("--app=http://127.0.0.1:$port",('--user-data-dir="'+$profilePath+'"'),'--no-first-run','--no-default-browser-check','--hide-crash-restore-bubble','--window-size=1260,820','--window-position=120,80','--proxy-bypass-list=<-loopback>;127.0.0.1;localhost')
}
Write-Output ("Closed "+$windowCount+" previous app window(s).")

