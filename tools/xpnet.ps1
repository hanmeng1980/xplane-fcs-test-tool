# X-Plane 12 UDP bridge: read datarefs, write datarefs, send commands
# -Read "ref1,ref2"  -Set "ref=val;ref=val"  -Cmd "cmd1;cmd2"
# -Script "cmd|ms;cmd|ms;cmd*3|ms;sleep|ms"  (ms = wait AFTER the command)
param(
  [string]$Read = '',
  [string]$Set = '',
  [string]$Cmd = '',
  [string]$Script = '',
  [int]$Repeat = 1,
  [int]$Port = 49000,
  [string]$HostAddr = '127.0.0.1'
)

$ErrorActionPreference = 'Stop'
$udp = New-Object System.Net.Sockets.UdpClient
$udp.Client.ReceiveTimeout = 400

function Send([byte[]]$b) { [void]$udp.Send($b, $b.Length, $HostAddr, $Port) }

function SendCmd([string]$name) {
  $l = New-Object System.Collections.Generic.List[byte]
  $l.AddRange([Text.Encoding]::ASCII.GetBytes('CMND')); $l.Add(0)
  $l.AddRange([Text.Encoding]::ASCII.GetBytes($name)); $l.Add(0)
  Send $l.ToArray()
}

$refs = @()
if ($Read) { $refs = $Read -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ } }

if ($refs.Count -gt 0) {
  $list = New-Object System.Collections.Generic.List[byte]
  $list.AddRange([Text.Encoding]::ASCII.GetBytes('RREF')); $list.Add(0)
  $list.AddRange([BitConverter]::GetBytes([int]0))
  $i = 0
  foreach ($r in $refs) {
    $i++
    $list.AddRange([BitConverter]::GetBytes([int]$i))
    $list.AddRange([Text.Encoding]::ASCII.GetBytes($r)); $list.Add(0)
  }
  Send $list.ToArray()
  $vals = @{}
  $deadline = (Get-Date).AddSeconds(1.5)
  $ep = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)
  while ((Get-Date) -lt $deadline) {
    try { $d = $udp.Receive([ref]$ep) } catch { continue }
    if ($d.Length -ge 13 -and [Text.Encoding]::ASCII.GetString($d,0,4) -eq 'RREF') {
      $vals[[BitConverter]::ToInt32($d,5)] = [BitConverter]::ToSingle($d,9)
    }
  }
  for ($k = 1; $k -le $refs.Count; $k++) {
    if ($vals.ContainsKey($k)) { '{0} = {1}' -f $refs[$k-1], [math]::Round($vals[$k], 4) }
    else { '{0} = NA' -f $refs[$k-1] }
  }
}

if ($Set) {
  foreach ($s in ($Set -split ';' | Where-Object { $_.Trim() })) {
    $parts = $s -split '=', 2
    $name = $parts[0].Trim()
    $val = [single]$parts[1].Trim()
    $list = New-Object System.Collections.Generic.List[byte]
    $list.AddRange([Text.Encoding]::ASCII.GetBytes('DREF')); $list.Add(0)
    $list.AddRange([BitConverter]::GetBytes($val))
    $list.AddRange([Text.Encoding]::ASCII.GetBytes($name)); $list.Add(0)
    Send $list.ToArray()
    Write-Host "SET $name = $val"
  }
}

if ($Cmd) {
  foreach ($c in ($Cmd -split ';' | Where-Object { $_.Trim() })) {
    $bytes = New-Object System.Collections.Generic.List[byte]
    $bytes.AddRange([Text.Encoding]::ASCII.GetBytes('CMND')); $bytes.Add(0)
    $bytes.AddRange([Text.Encoding]::ASCII.GetBytes($c.Trim())); $bytes.Add(0)
    $b = $bytes.ToArray()
    for ($n = 0; $n -lt $Repeat; $n++) { Send $b; Start-Sleep -Milliseconds 30 }
    Write-Host "CMD $($c.Trim()) x$Repeat"
  }
}

if ($Script) {
  foreach ($seg in ($Script -split ';' | Where-Object { $_.Trim() })) {
    $part = $seg.Trim()
    $wait = 0
    if ($part -match '\|(\d+)\s*$') { $wait = [int]$matches[1]; $part = $part -replace '\|\d+\s*$', '' }
    $count = 1
    if ($part -match '\*(\d+)\s*$') { $count = [int]$matches[1]; $part = $part -replace '\*\d+\s*$', '' }
    $part = $part.Trim()
    if ($part -eq 'sleep' -or $part -eq '') {
      Start-Sleep -Milliseconds $wait
      continue
    }
    for ($n = 0; $n -lt $count; $n++) { SendCmd $part; Start-Sleep -Milliseconds 25 }
    if ($wait -gt 0) { Start-Sleep -Milliseconds $wait }
    Write-Host ("{0} x{1} +{2}ms  [{3}]" -f $part, $count, $wait, (Get-Date -Format 'HH:mm:ss.fff'))
  }
}

$udp.Close()
