# Gnomonkit RAM diagnostic: where the commit charge goes. READ ONLY: it changes nothing.
# Run it once from an elevated PowerShell (Run as administrator), so it can read the virtual machines,
# protected processes and kernel pools a normal shell cannot:
#   powershell -NoProfile -ExecutionPolicy Bypass -File <this file> [-Out <report.txt>]
# `gnomonkit ramwatch diagnose` prints the exact command for this machine.
# The report goes to the screen and to -Out (default: $GNOMONKIT_HOME\ram\diagnose-<time>.txt).
param([string]$Out = "", [switch]$NoPause)
$ErrorActionPreference = 'Continue'
$GB = 1GB
function GBs($b) { if ($null -eq $b) { return 'n/a' }; '{0:N1} GB' -f ([double]$b / $GB) }

$home_ = if ($env:GNOMONKIT_HOME) { $env:GNOMONKIT_HOME } else { Join-Path $HOME '.gnomonkit' }
if (-not $Out) {
    $dir = Join-Path $home_ 'ram'
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $Out = Join-Path $dir ('diagnose-{0}.txt' -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
}
$lines = New-Object System.Collections.Generic.List[string]
function Say([string]$s = '') { $lines.Add($s); Write-Host $s }

$me = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = (New-Object Security.Principal.WindowsPrincipal $me).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Say ("Gnomonkit RAM diagnostic, {0}, elevated: {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $admin)
if (-not $admin) { Say 'NOTE: not elevated, so VMs, protected processes and pool tags may read as 0 or be missing.' }

# ---- 1. totals --------------------------------------------------------------------------------------------
Say ''; Say '== 1. Memory and commit =='
$m = Get-CimInstance Win32_PerfRawData_PerfOS_Memory -ErrorAction SilentlyContinue
$os = Get-CimInstance Win32_OperatingSystem
$total = [double]$os.TotalVisibleMemorySize * 1KB
Say ("Physical: {0} total, {1} free (zero/free list) + standby {2}, modified {3}" -f (GBs $total),
     (GBs $m.FreeAndZeroPageListBytes),
     (GBs ([double]$m.StandbyCacheCoreBytes + $m.StandbyCacheNormalPriorityBytes + $m.StandbyCacheReserveBytes)),
     (GBs $m.ModifiedPageListBytes))
Say ("Available (free + standby): {0}" -f (GBs $m.AvailableBytes))
Say ("Commit: {0} used of {1} limit ({2:N0}%)" -f (GBs $m.CommittedBytes), (GBs $m.CommitLimit),
     (100.0 * [double]$m.CommittedBytes / [math]::Max([double]1, [double]$m.CommitLimit)))
Say ("Kernel pools: paged {0} (resident {1}), nonpaged {2}" -f (GBs $m.PoolPagedBytes), (GBs $m.PoolPagedResidentBytes),
     (GBs $m.PoolNonpagedBytes))
Say ("System cache {0}, system code {1}, drivers {2}" -f (GBs $m.SystemCacheResidentBytes),
     (GBs $m.SystemCodeTotalBytes), (GBs $m.SystemDriverTotalBytes))

# ---- 2. page file ----------------------------------------------------------------------------------------
Say ''; Say '== 2. Page file =='
$cs = Get-CimInstance Win32_ComputerSystem
Say ("System managed: {0}" -f $cs.AutomaticManagedPagefile)
foreach ($u in @(Get-CimInstance Win32_PageFileUsage)) {
    Say ("{0}: allocated {1}, in use {2}, peak {3}" -f $u.Name, (GBs ([double]$u.AllocatedBaseSize * 1MB)),
         (GBs ([double]$u.CurrentUsage * 1MB)), (GBs ([double]$u.PeakUsage * 1MB)))
}
foreach ($s in @(Get-CimInstance Win32_PageFileSetting)) {
    Say ("{0}: set initial {1} MB, maximum {2} MB (0 = system sized)" -f $s.Name, $s.InitialSize, $s.MaximumSize)
}

# ---- 3. processes ----------------------------------------------------------------------------------------
Say ''; Say '== 3. Processes by private commit (top 25) =='
$procs = @(Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, Name, SessionId,
           WorkingSetSize, PrivatePageCount, HandleCount)
$privSum = ($procs | Measure-Object -Property PrivatePageCount -Sum).Sum
Say ("{0} processes, private commit total {1}" -f $procs.Count, (GBs $privSum))
Say ("Commit no process accounts for: {0}" -f (GBs ([double]$m.CommittedBytes - $privSum)))
Say ('{0,-8} {1,-30} {2,4} {3,12} {4,12} {5,9}' -f 'pid', 'name', 'sess', 'private', 'working set', 'handles')
foreach ($p in ($procs | Sort-Object PrivatePageCount -Descending | Select-Object -First 25)) {
    Say ('{0,-8} {1,-30} {2,4} {3,12} {4,12} {5,9}' -f $p.ProcessId, $p.Name, $p.SessionId, (GBs $p.PrivatePageCount),
         (GBs $p.WorkingSetSize), $p.HandleCount)
}
Say ''; Say 'Grouped by name (top 15 by private commit):'
$procs | Group-Object Name | ForEach-Object {
    [pscustomobject]@{ Name = $_.Name; Count = $_.Count
        Private = ($_.Group | Measure-Object PrivatePageCount -Sum).Sum
        WS = ($_.Group | Measure-Object WorkingSetSize -Sum).Sum
        Handles = ($_.Group | Measure-Object HandleCount -Sum).Sum }
} | Sort-Object Private -Descending | Select-Object -First 15 | ForEach-Object {
    Say ('  {0,-30} x{1,-4} private {2,10}  ws {3,10}  handles {4}' -f $_.Name, $_.Count, (GBs $_.Private), (GBs $_.WS), $_.Handles)
}
Say ''; Say 'Most handles (a handle leak grows the paged pool):'
foreach ($p in ($procs | Sort-Object HandleCount -Descending | Select-Object -First 8)) {
    Say ('  {0,-8} {1,-30} {2} handles' -f $p.ProcessId, $p.Name, $p.HandleCount)
}

# ---- 4. virtual machines, WSL, Docker ---------------------------------------------------------------------
Say ''; Say '== 4. Virtual machines, WSL and Docker =='
foreach ($v in @($procs | Where-Object { $_.Name -like 'vmmem*' -or $_.Name -like 'vmwp*' -or $_.Name -like 'vmcompute*' })) {
    Say ('  {0,-14} pid {1,-7} private {2,10}  ws {3,10}' -f $v.Name, $v.ProcessId, (GBs $v.PrivatePageCount), (GBs $v.WorkingSetSize))
}
if (Get-Command Get-VM -ErrorAction SilentlyContinue) {
    try {
        $vms = @(Get-VM -ErrorAction Stop)
        if (-not $vms) { Say '  Hyper-V: no VMs' }
        foreach ($v in $vms) {
            Say ('  VM {0} [{1}] assigned {2}, demand {3}, startup {4}, dynamic {5}, max {6}' -f $v.Name, $v.State,
                 (GBs $v.MemoryAssigned), (GBs $v.MemoryDemand), (GBs $v.MemoryStartup), $v.DynamicMemoryEnabled,
                 (GBs $v.MemoryMaximum))
        }
    } catch { Say ("  Hyper-V: Get-VM failed: {0}" -f $_.Exception.Message) }
} else { Say '  Hyper-V: the Get-VM command is not installed' }
if (Get-Command wsl.exe -ErrorAction SilentlyContinue) {
    $enc = [Console]::OutputEncoding
    try { [Console]::OutputEncoding = [Text.Encoding]::Unicode; $w = (& wsl.exe --list --verbose 2>&1) -join "`n" }
    finally { [Console]::OutputEncoding = $enc }
    Say '  WSL distributions:'; foreach ($l in ($w -split "`n")) { if ($l.Trim() -and $l -notmatch 'RemoteException') { Say ('    ' + $l.Trim()) } }
}
$wslcfg = Join-Path $env:USERPROFILE '.wslconfig'
if (Test-Path $wslcfg) {
    Say '  .wslconfig:'; foreach ($l in (Get-Content $wslcfg)) { if ($l -match '^\s*\[|memory|swap|processors|autoMemory') { Say ('    ' + $l) } }
} else { Say '  .wslconfig: none (WSL 2 may take up to half of RAM, plus swap)' }
if (Get-Command docker -ErrorAction SilentlyContinue) {
    $d = & docker info --format '{{.MemTotal}} {{.NCPU}}' 2>$null
    if ($LASTEXITCODE -eq 0 -and $d) { $t = $d.Split(' '); Say ('  Docker: engine sees {0}, {1} CPUs' -f (GBs ([double]$t[0])), $t[1]) }
    else { Say '  Docker: installed, engine not running' }
}

# ---- 5. pool tags ----------------------------------------------------------------------------------------
Say ''; Say '== 5. Kernel pool by tag (top 20) =='
$src = @'
using System; using System.Runtime.InteropServices; using System.Collections.Generic;
public static class GkPool {
  [DllImport("ntdll.dll")] static extern int NtQuerySystemInformation(int c, IntPtr b, int l, out int r);
  public static List<object[]> Tags() {
    int len = 1 << 20; IntPtr buf = IntPtr.Zero; int st = 0, ret;
    for (int i = 0; i < 8; i++) {
      buf = Marshal.AllocHGlobal(len);
      st = NtQuerySystemInformation(22, buf, len, out ret);   // SystemPoolTagInformation
      if (st != unchecked((int)0xC0000004)) break;
      Marshal.FreeHGlobal(buf); buf = IntPtr.Zero; len = Math.Max(len * 2, ret + 65536);
    }
    var o = new List<object[]>();
    if (st != 0) { if (buf != IntPtr.Zero) Marshal.FreeHGlobal(buf); throw new Exception("status 0x" + st.ToString("X8")); }
    int n = Marshal.ReadInt32(buf); int sz = IntPtr.Size == 8 ? 40 : 28; int off0 = IntPtr.Size == 8 ? 8 : 4;
    for (int k = 0; k < n; k++) {
      IntPtr e = IntPtr.Add(buf, off0 + k * sz);
      byte[] t = new byte[4]; Marshal.Copy(e, t, 0, 4);
      long paged, nonpaged;
      if (IntPtr.Size == 8) { paged = Marshal.ReadInt64(e, 16); nonpaged = Marshal.ReadInt64(e, 32); }
      else { paged = Marshal.ReadInt32(e, 12); nonpaged = Marshal.ReadInt32(e, 24); }
      o.Add(new object[] { System.Text.Encoding.ASCII.GetString(t), paged, nonpaged });
    }
    Marshal.FreeHGlobal(buf); return o;
  }
}
'@
try {
    if (-not ('GkPool' -as [type])) { Add-Type -TypeDefinition $src -ErrorAction Stop }
    $raw = [GkPool]::Tags()
    $tags = foreach ($r in $raw) { [pscustomobject]@{ Tag = [string]$r[0]; Paged = [double]$r[1]; NonPaged = [double]$r[2] } }
    Say ('  {0} tags, paged total {1}, nonpaged total {2}' -f $raw.Count, (GBs ($tags | Measure-Object Paged -Sum).Sum),
         (GBs ($tags | Measure-Object NonPaged -Sum).Sum))
    foreach ($t in ($tags | Sort-Object { $_.Paged + $_.NonPaged } -Descending | Select-Object -First 20)) {
        Say ('  {0,-6} paged {1,10}  nonpaged {2,10}' -f $t.Tag, (GBs $t.Paged), (GBs $t.NonPaged))
    }
    Say '  (look a tag up with: findstr /s /m <tag> C:\Windows\System32\drivers\*.sys)'
} catch { Say ("  pool tags unreadable: {0}" -f $_.Exception.Message) }

# ---- 6. mapped files ----------------------------------------------------------------------------------------
Say ''; Say '== 6. Notes =='
Say '  A memory-mapped data file is backed by the file, not the page file: it does not use commit.'
Say '  Commit no process accounts for = kernel pools, drivers, page-file-backed shared sections and VM memory.'

[IO.File]::WriteAllText($Out, ($lines -join "`r`n"), (New-Object Text.UTF8Encoding $false))   # no BOM
Write-Host ''; Write-Host ("Saved to {0}" -f $Out) -ForegroundColor Cyan
if (-not $NoPause -and [Environment]::UserInteractive) { Read-Host 'Press Enter to close' | Out-Null }
