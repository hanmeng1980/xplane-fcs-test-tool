# X-Plane Web API helper (REST v3)
# -Get  "name1,name2"        read dataref values (resolves ids, caches)
# -Set  "name=value;name=value"  write datarefs
# -Cmd  "cmd1;cmd2"          activate commands (duration 0)
# -CmdHold "cmd=seconds"     activate command for a duration
# -List "pattern"            list dataref names matching substring
param(
  [string]$Get = '',
  [string]$Set = '',
  [string]$Cmd = '',
  [string]$CmdHold = '',
  [string]$List = ''
)
$ErrorActionPreference = 'Stop'
$base = 'http://localhost:8086/api/v3'
$cachePath = Join-Path $PSScriptRoot 'refids.json'
$cache = @{}
if (Test-Path $cachePath) {
  try {
    $j = Get-Content $cachePath -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($p in $j.PSObject.Properties) { $cache[$p.Name] = [long]$p.Value }
  } catch { }
}

function Resolve-Ids([string[]]$names) {
  $missing = @($names | Where-Object { -not $cache.ContainsKey($_) })
  if ($missing.Count -gt 0) {
    $q = ($missing | ForEach-Object { 'filter[name]=' + [uri]::EscapeDataString($_) }) -join '&'
    try {
      $r = Invoke-RestMethod -Uri "$base/datarefs?$q&limit=100" -TimeoutSec 15
      foreach ($d in $r.data) { $cache[$d.name] = [long]$d.id }
      $cache | ConvertTo-Json | Set-Content $cachePath -Encoding UTF8
    } catch {
      Write-Host "RESOLVE-FAIL $($_.Exception.Message)"
    }
  }
  foreach ($n in $names) {
    if (-not $cache.ContainsKey($n)) { Write-Host "MISSING $n" }
  }
}

function Get-Value([string]$name) {
  $id = $cache[$name]
  if (-not $id) { return $null }
  $r = Invoke-RestMethod -Uri "$base/datarefs/$id/value" -TimeoutSec 10
  return $r.data
}

function Set-Value([string]$name, [double]$v) {
  $id = $cache[$name]
  if (-not $id) { Write-Host "MISSING $name"; return }
  $body = '{"data":' + $v.ToString([System.Globalization.CultureInfo]::InvariantCulture) + '}'
  Invoke-RestMethod -Uri "$base/datarefs/$id/value" -Method Patch -ContentType 'application/json' -Body $body -TimeoutSec 10 | Out-Null
}

if ($List) {
  $r = Invoke-RestMethod -Uri "$base/datarefs?start=0&limit=20000&fields=name" -TimeoutSec 30
  $r.data | Where-Object { $_.name -like "*$List*" } | ForEach-Object { $_.name } | Sort-Object -Unique
}

if ($Get) {
  $names = $Get -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }
  Resolve-Ids $names
  foreach ($n in $names) {
    $v = Get-Value $n
    if ($null -eq $v) { '{0} = NA' -f $n }
    elseif ($v -is [Array]) { '{0} = [{1}]' -f $n, (($v | Select-Object -First 8) -join ',') }
    else { '{0} = {1}' -f $n, $v }
  }
}

if ($Set) {
  $pairs = $Set -split ';' | Where-Object { $_.Trim() }
  Resolve-Ids @($pairs | ForEach-Object { ($_ -split '=', 2)[0].Trim() })
  foreach ($p in $pairs) {
    $kv = $p -split '=', 2
    Set-Value $kv[0].Trim() ([double]$kv[1].Trim())
    Write-Host "SET $($kv[0].Trim()) = $($kv[1].Trim())"
  }
}

if ($Cmd -or $CmdHold) {
  $items = @()
  if ($Cmd) { $items += ($Cmd -split ';' | Where-Object { $_.Trim() } | ForEach-Object { @{ n = $_.Trim(); d = 0.0 } }) }
  if ($CmdHold) { $items += ($CmdHold -split ';' | Where-Object { $_.Trim() } | ForEach-Object { $kv = $_ -split '=', 2; @{ n = $kv[0].Trim(); d = [double]$kv[1].Trim() } }) }
  $names = $items | ForEach-Object { $_.n }
  $q = ($names | ForEach-Object { 'filter[name]=' + [uri]::EscapeDataString($_) }) -join '&'
  $r = Invoke-RestMethod -Uri "$base/commands?$q&limit=100" -TimeoutSec 15
  $map = @{}; foreach ($c in $r.data) { $map[$c.name] = [long]$c.id }
  foreach ($it in $items) {
    $cid = $map[$it.n]
    if (-not $cid) { Write-Host "MISSING CMD $($it.n)"; continue }
    $body = '{"duration":' + $it.d.ToString([System.Globalization.CultureInfo]::InvariantCulture) + '}'
    Invoke-RestMethod -Uri "$base/command/$cid/activate" -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 10 | Out-Null
    Write-Host ("CMD {0} dur={1}" -f $it.n, $it.d)
  }
}
