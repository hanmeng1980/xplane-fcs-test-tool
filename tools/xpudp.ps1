# X-Plane UDP (RREF/DREF/CMND) helper
param(
  [string]$Mode = 'test',
  [string]$Datarefs = 'sim/flightmodel/position/latitude',
  [string]$Name = '',
  [double]$Value = 0,
  [string]$Command = '',
  [int]$Port = 49000
)

$ErrorActionPreference = 'Stop'
$udp = New-Object System.Net.Sockets.UdpClient
$udp.Client.ReceiveTimeout = 500
$udp.Connect('127.0.0.1', $Port)

function Send-Cmd([byte[]]$bytes) {
  [void]$udp.Send($bytes, $bytes.Length)
}

switch ($Mode) {
  'test' {
    $refs = $Datarefs -split ','
    $packet = New-Object System.Collections.Generic.List[byte]
    $packet.AddRange([Text.Encoding]::ASCII.GetBytes('RREF'))
    $packet.Add(0)
    $freq = [BitConverter]::GetBytes([int]10)
    for ($i = 0; $i -lt $refs.Count; $i++) {
      $packet.AddRange($freq)
      $packet.AddRange([BitConverter]::GetBytes([int]($i + 1)))
      $packet.AddRange([Text.Encoding]::ASCII.GetBytes($refs[$i].Trim()))
      $packet.Add(0)
    }
    Send-Cmd $packet.ToArray()
    $deadline = (Get-Date).AddSeconds(1.2)
    $results = @{}
    while ((Get-Date) -lt $deadline) {
      try {
        $ep = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)
        $data = $udp.Receive([ref]$ep)
      } catch { break }
      if ($data.Length -ge 5 -and [Text.Encoding]::ASCII.GetString($data, 0, 4) -eq 'RREF') {
        $idx = [BitConverter]::ToInt32($data, 5)
        $val = [BitConverter]::ToSingle($data, 9)
        $results[$idx] = $val
      }
    }
    for ($i = 0; $i -lt $refs.Count; $i++) {
      $k = $i + 1
      if ($results.ContainsKey($k)) {
        '{0} = {1}' -f $refs[$i].Trim(), $results[$k]
      } else {
        '{0} = NO-RESPONSE' -f $refs[$i].Trim()
      }
    }
  }
  'set' {
    $bytes = New-Object System.Collections.Generic.List[byte]
    $bytes.AddRange([Text.Encoding]::ASCII.GetBytes('DREF'))
    $bytes.Add(0)
    $bytes.AddRange([BitConverter]::GetBytes([single]$Value))
    $bytes.AddRange([Text.Encoding]::ASCII.GetBytes($Name))
    $bytes.Add(0)
    Send-Cmd $bytes.ToArray()
    Write-Host "SET $Name = $Value"
  }
  'cmd' {
    $bytes = New-Object System.Collections.Generic.List[byte]
    $bytes.AddRange([Text.Encoding]::ASCII.GetBytes('CMND'))
    $bytes.Add(0)
    $bytes.AddRange([Text.Encoding]::ASCII.GetBytes($Command))
    $bytes.Add(0)
    Send-Cmd $bytes.ToArray()
    Write-Host "CMD $Command"
  }
}
$udp.Close()
