# UDP RREF/DREF probe (classic fixed-400-byte layout)
param(
  [int]$Freq = 50,
  [int]$Seconds = 2,
  [string]$Refs = 'sim/flightmodel/position/psi',
  [string]$WriteRef = '',
  [double]$Value = 0
)
$ErrorActionPreference = 'Stop'
$xp = [System.Net.IPEndPoint]::new([System.Net.IPAddress]::Parse('127.0.0.1'), 49000)
$udp = [System.Net.Sockets.UdpClient]::new(0)
$udp.Client.ReceiveTimeout = 500

function Send([byte[]]$b) { [void]$udp.Send($b, $b.Length, $xp) }

function Rref([int]$freq, [int]$idx, [string]$name) {
  $ms = [System.IO.MemoryStream]::new()
  $bw = [System.IO.BinaryWriter]::new($ms)
  $bw.Write([Text.Encoding]::ASCII.GetBytes('RREF')); $bw.Write([byte]0)
  $bw.Write([int]$freq); $bw.Write([int]$idx)
  $nb = New-Object byte[] 400
  $raw = [Text.Encoding]::ASCII.GetBytes($name)
  [Array]::Copy($raw, $nb, [Math]::Min($raw.Length, 399))
  $bw.Write($nb)
  $bw.Flush()
  $b = $ms.ToArray()
  Send $b
  "RREF sent len=$($b.Length) freq=$freq idx=$idx $name"
}

$names = $Refs -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }
$i = 0
foreach ($n in $names) { $i++; Rref $Freq $i $n }

if ($WriteRef) {
  $ms = [System.IO.MemoryStream]::new()
  $bw = [System.IO.BinaryWriter]::new($ms)
  $bw.Write([Text.Encoding]::ASCII.GetBytes('DREF')); $bw.Write([byte]0)
  $bw.Write([single]$Value)
  $path = [Text.Encoding]::ASCII.GetBytes($WriteRef)
  $bw.Write($path); $bw.Write([byte]0)
  $total = 5 + 4 + $path.Length + 1
  $pad = 509 - $total
  if ($pad -gt 0) { $bw.Write((New-Object byte[] $pad)) }
  $bw.Flush()
  $b = $ms.ToArray()
  Send $b
  "DREF sent len=$($b.Length) $WriteRef=$Value"
}

$ep = [System.Net.IPEndPoint]::new([System.Net.IPAddress]::Any, 0)
$deadline = (Get-Date).AddSeconds($Seconds)
$count = 0; $bad = 0; $first = $null; $last = $null
$vals = @{}
$times = New-Object System.Collections.Generic.List[double]
while ((Get-Date) -lt $deadline) {
  try { $d = $udp.Receive([ref]$ep) } catch { continue }
  $now = [DateTime]::UtcNow
  if ($first -eq $null) { $first = $now }
  $last = $now
  $times.Add(($now - $first).TotalMilliseconds)
  if ($d.Length -ge 13 -and [Text.Encoding]::ASCII.GetString($d,0,4) -eq 'RREF') {
    $count++
    $off = 5
    while ($off + 8 -le $d.Length) {
      $idx = [BitConverter]::ToInt32($d, $off)
      $val = [BitConverter]::ToSingle($d, $off + 4)
      $vals[$idx] = $val
      $off += 8
    }
  } else { $bad++ }
}
$span = if ($first -and $last) { ($last - $first).TotalMilliseconds } else { 0 }
"packets=$count bad=$bad spanMs=$([math]::Round($span,1)) rateHz=$([math]::Round($count / [Math]::Max(0.001,$span/1000),1))"
foreach ($k in ($vals.Keys | Sort-Object)) { "  idx $k = $($vals[$k])" }
if ($times.Count -gt 2) {
  $gaps = @(); for ($j=1; $j -lt $times.Count; $j++) { $gaps += ($times[$j] - $times[$j-1]) }
  $g = $gaps | Sort-Object
  "gapMs min=$([math]::Round($g[0],2)) median=$([math]::Round($g[[int]($g.Count/2)],2)) max=$([math]::Round($g[$g.Count-1],2))"
}
$udp.Close()
