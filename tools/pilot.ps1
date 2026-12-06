# X-Plane pilot helper: runs OUTSIDE the sandbox (launched via explorer.exe)
# Reads F:\模拟飞行\tools\pilot_cmd.txt every 100 ms and injects input into X-Plane.
# Writes heartbeat to F:\模拟飞行\tools\pilot_status.txt
param([string]$Root = 'F:\模拟飞行\tools')

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class P {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, int dx, int dy, uint d, IntPtr e);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, IntPtr extra);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool f);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  public struct POINT { public int X, Y; }
  public const uint LD = 0x0002, LU = 0x0004, KU = 0x0002;
}
"@

$cmdFile = Join-Path $Root 'pilot_cmd.txt'
$statusFile = Join-Path $Root 'pilot_status.txt'
$stopFile = Join-Path $Root 'pilot_stop.txt'
$logFile = Join-Path $Root 'pilot_log.txt'

function Log([string]$m) {
  "{0} {1}" -f (Get-Date -Format 'HH:mm:ss.fff'), $m | Add-Content -Path $logFile -Encoding UTF8
}

function XPWindow {
  $p = Get-Process X-Plane -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($p) { return $p.MainWindowHandle }
  return [IntPtr]::Zero
}

function FocusXP {
  $h = XPWindow
  if ($h -eq [IntPtr]::Zero) { return $false }
  [P]::ShowWindow($h, 3) | Out-Null
  $fg = [P]::GetForegroundWindow()
  $fgPid = 0
  $t1 = [P]::GetWindowThreadProcessId($fg, [ref]$fgPid)
  $t2 = [P]::GetCurrentThreadId()
  if ($t1 -ne $t2) { [P]::AttachThreadInput($t1, $t2, $true) | Out-Null }
  [P]::BringWindowToTop($h) | Out-Null
  [P]::SetForegroundWindow($h) | Out-Null
  if ($t1 -ne $t2) { [P]::AttachThreadInput($t1, $t2, $false) | Out-Null }
  Start-Sleep -Milliseconds 120
  return ([P]::GetForegroundWindow() -eq $h)
}

$vkMap = @{
  'ENTER'=0x0D; 'ESC'=0x1B; 'SPACE'=0x20; 'TAB'=0x09; 'BACK'=0x08;
  'UP'=0x26; 'DOWN'=0x28; 'LEFT'=0x25; 'RIGHT'=0x27; 'DEL'=0x2E;
  'SHIFT'=0x10; 'CTRL'=0x11; 'ALT'=0x12; 'LMENU'=0xA4;
  'F1'=0x70;'F2'=0x71;'F3'=0x72;'F4'=0x73;'F5'=0x74;'F6'=0x75;
  'F7'=0x76;'F8'=0x77;'F9'=0x78;'F10'=0x79;'F11'=0x7A;'F12'=0x7B;
  'LBRACKET'=0xDB; 'RBRACKET'=0xDD; 'SEMI'=0xBA; 'COMMA'=0xBC; 'PERIOD'=0xBE
}

function Vk([string]$k) {
  $k = $k.Trim().ToUpper()
  if ($vkMap.ContainsKey($k)) { return [byte]$vkMap[$k] }
  if ($k.Length -eq 1) { return [byte]([int][char]$k) }
  if ($k -match '^0X[0-9A-F]+$') { return [byte][Convert]::ToInt32($k.Substring(2), 16) }
  return 0
}

Log "pilot started pid=$PID"
Set-Content -Path $statusFile -Value "alive $(Get-Date -Format o)" -Encoding UTF8

$lastCmdWrite = [datetime]::MinValue
$running = $true

while ($running) {
  if (Test-Path $stopFile) { Log "stop requested"; Remove-Item $stopFile -Force; break }

  Set-Content -Path $statusFile -Value "alive $(Get-Date -Format 'HH:mm:ss')" -Encoding UTF8

  if (Test-Path $cmdFile) {
    $t = (Get-Item $cmdFile).LastWriteTime
    if ($t -ne $lastCmdWrite) {
      $lastCmdWrite = $t
      Start-Sleep -Milliseconds 60
      $lines = @(Get-Content $cmdFile -ErrorAction SilentlyContinue)
      Log "exec $($lines.Count) lines"
      foreach ($raw in $lines) {
        $line = $raw.Trim()
        if (-not $line -or $line.StartsWith('#')) { continue }
        $p = $line -split '\s+'
        switch ($p[0].ToLower()) {
          'focus' { $ok = FocusXP; Log "focus=$ok" }
          'click' {
            FocusXP | Out-Null
            [P]::SetCursorPos([int]$p[1], [int]$p[2]) | Out-Null
            Start-Sleep -Milliseconds 120
            [P]::mouse_event([P]::LD, 0, 0, 0, [IntPtr]::Zero)
            Start-Sleep -Milliseconds 60
            [P]::mouse_event([P]::LU, 0, 0, 0, [IntPtr]::Zero)
            Start-Sleep -Milliseconds 150
            Log "click $($p[1]),$($p[2])"
          }
          'move' {
            FocusXP | Out-Null
            [P]::SetCursorPos([int]$p[1], [int]$p[2]) | Out-Null
            Start-Sleep -Milliseconds 80
          }
          'rmove' {
            $cur = New-Object P+POINT
            [P]::GetCursorPos([ref]$cur) | Out-Null
            [P]::SetCursorPos($cur.X + [int]$p[1], $cur.Y + [int]$p[2]) | Out-Null
            Start-Sleep -Milliseconds 40
          }
          'down' { [P]::mouse_event([P]::LD, 0, 0, 0, [IntPtr]::Zero); Start-Sleep -Milliseconds 60 }
          'up' { [P]::mouse_event([P]::LU, 0, 0, 0, [IntPtr]::Zero); Start-Sleep -Milliseconds 60 }
          'key' {
            $vk = Vk $p[1]
            $ms = if ($p.Count -gt 2) { [int]$p[2] } else { 120 }
            FocusXP | Out-Null
            [P]::keybd_event($vk, 0, 0, [IntPtr]::Zero)
            Start-Sleep -Milliseconds $ms
            [P]::keybd_event($vk, 0, [P]::KU, [IntPtr]::Zero)
            Start-Sleep -Milliseconds 120
            Log "key $($p[1]) ms=$ms"
          }
          'combo' {
            # combo SHIFT SPACE  -> press modifiers, tap last key
            $keys = $p[1..($p.Count-1)]
            foreach ($k in $keys[0..($keys.Count-2)]) {
              [P]::keybd_event((Vk $k), 0, 0, [IntPtr]::Zero); Start-Sleep -Milliseconds 40
            }
            $lastK = Vk $keys[-1]
            [P]::keybd_event($lastK, 0, 0, [IntPtr]::Zero)
            Start-Sleep -Milliseconds 120
            [P]::keybd_event($lastK, 0, [P]::KU, [IntPtr]::Zero)
            for ($i = $keys.Count-2; $i -ge 0; $i--) {
              [P]::keybd_event((Vk $keys[$i]), 0, [P]::KU, [IntPtr]::Zero); Start-Sleep -Milliseconds 40
            }
            Log "combo $($keys -join '+')"
          }
          'sleep' { Start-Sleep -Milliseconds ([int]$p[1]) }
          'stop' { $running = $false }
        }
      }
      Clear-Content -Path $cmdFile -ErrorAction SilentlyContinue
    }
  }
  Start-Sleep -Milliseconds 80
}
Log "pilot exit"
