# X-Plane 12 helper: shot / focus / click / key / hold
param(
  [Parameter(Position=0)][string]$Action = 'shot',
  [string]$Path = 'F:\screen.png',
  [int]$X = 0, [int]$Y = 0,
  [string]$Keys = '',
  [int]$SleepMs = 400
)

Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms

if (-not ([System.Management.Automation.PSTypeName]'XPW').Type) {
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class XPW {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, IntPtr e);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, IntPtr extra);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool f);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  public struct RECT { public int L, T, R, B; }
  public const uint LEFTDOWN = 0x0002, LEFTUP = 0x0004, KEYUP = 0x0002;
}
"@
}

$proc = Get-Process X-Plane -ErrorAction SilentlyContinue | Select-Object -First 1

function ForceFocus {
  if (-not $proc) { return $false }
  $h = $proc.MainWindowHandle
  [XPW]::ShowWindow($h, 3) | Out-Null
  $fg = [XPW]::GetForegroundWindow()
  $fgPid = 0
  $fgThread = [XPW]::GetWindowThreadProcessId($fg, [ref]$fgPid)
  $myThread = [XPW]::GetCurrentThreadId()
  if ($fgThread -ne $myThread) { [XPW]::AttachThreadInput($fgThread, $myThread, $true) | Out-Null }
  [XPW]::BringWindowToTop($h) | Out-Null
  [XPW]::SetForegroundWindow($h) | Out-Null
  if ($fgThread -ne $myThread) { [XPW]::AttachThreadInput($fgThread, $myThread, $false) | Out-Null }
  Start-Sleep -Milliseconds 250
  return ([XPW]::GetForegroundWindow() -eq $h)
}
switch ($Action) {
  'shot' {
    $r = New-Object XPW+RECT
    if ($proc -and $proc.MainWindowHandle -ne 0) {
      [XPW]::GetWindowRect($proc.MainWindowHandle, [ref]$r) | Out-Null
    } else {
      $r.L = 0; $r.T = 0
      $r.R = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Width
      $r.B = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Height
    }
    $w = $r.R - $r.L; $h = $r.B - $r.T
    $bmp = New-Object System.Drawing.Bitmap($w, $h)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($r.L, $r.T, 0, 0, $bmp.Size)
    $bmp.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
    Write-Host "SHOT $Path ${w}x${h} origin $($r.L),$($r.T)"
  }
  'move' {
    ForceFocus | Out-Null
    [XPW]::SetCursorPos($X, $Y) | Out-Null
    Start-Sleep -Milliseconds $SleepMs
    Write-Host "MOVE $X,$Y"
  }
  'focus' {
    if (ForceFocus) { Write-Host "FOCUSED $($proc.Id)" } else { Write-Host "NO WINDOW" }
  }
  'click' {
    ForceFocus | Out-Null
    [XPW]::SetCursorPos($X, $Y) | Out-Null
    Start-Sleep -Milliseconds 150
    [XPW]::mouse_event([XPW]::LEFTDOWN, 0, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 60
    [XPW]::mouse_event([XPW]::LEFTUP, 0, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds $SleepMs
    Write-Host "CLICK $X,$Y"
  }
  'key' {
    ForceFocus | Out-Null
    Start-Sleep -Milliseconds 200
    $map = @{
      'ENTER'=0x0D; 'ESC'=0x1B; 'SPACE'=0x20; 'TAB'=0x09; 'BACK'=0x08;
      'UP'=0x26; 'DOWN'=0x28; 'LEFT'=0x25; 'RIGHT'=0x27; 'DEL'=0x2E;
      'F1'=0x70; 'F2'=0x71; 'F3'=0x72; 'F4'=0x73; 'F5'=0x74; 'F6'=0x75;
      'F7'=0x76; 'F8'=0x77; 'F9'=0x78; 'F10'=0x79; 'F11'=0x7A; 'F12'=0x7B;
      'SHIFT'=0x10; 'CTRL'=0x11; 'ALT'=0x12
    }
    foreach ($k in ($Keys -split '[+,]')) {
      $k = $k.Trim().ToUpper(); if (-not $k) { continue }
      $vk = $map[$k]
      if (-not $vk -and $k.Length -eq 1) { $vk = [int][char]$k }
      if (-not $vk) { continue }
      [XPW]::keybd_event([byte]$vk, 0, 0, [IntPtr]::Zero)
      Start-Sleep -Milliseconds 50
      [XPW]::keybd_event([byte]$vk, 0, [XPW]::KEYUP, [IntPtr]::Zero)
      Start-Sleep -Milliseconds 120
    }
    Write-Host "KEY $Keys"
  }
  'hold' {
    ForceFocus | Out-Null
    $vk = [int][char]$Keys.Trim().ToUpper()
    [XPW]::keybd_event([byte]$vk, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds $SleepMs
    [XPW]::keybd_event([byte]$vk, 0, [XPW]::KEYUP, [IntPtr]::Zero)
    Write-Host "HOLD $Keys $SleepMs ms"
  }
}

