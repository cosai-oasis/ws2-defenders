param([Parameter(Mandatory=$true)][string]$Shortcut,
      [Parameter(Mandatory=$true)][string]$ExpectedTarget,
      [Parameter(Mandatory=$true)][string]$Report)
$ErrorActionPreference = 'Stop'
# Only invoke in the workflow's disposable installation context.
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
if ([IO.Path]::GetFullPath($link.TargetPath) -ne [IO.Path]::GetFullPath($ExpectedTarget)) { throw 'Shortcut target differs' }
if ($link.IconLocation -and $link.IconLocation -ne ',0' -and $link.IconLocation -ne ($ExpectedTarget + ',0')) { throw 'Shortcut icon override differs' }
Add-Type -AssemblyName System.Drawing
$actualIcon = [Drawing.Icon]::ExtractAssociatedIcon($ExpectedTarget)
$canonical = Join-Path $PSScriptRoot '../team-station/assets/arcade.ico'
$expectedIcon = [Drawing.Icon]::new($canonical, $actualIcon.Width, $actualIcon.Height)
$actual = $actualIcon.ToBitmap()
$expected = $expectedIcon.ToBitmap()
try {
  for ($y=0; $y -lt $actual.Height; $y++) {
    for ($x=0; $x -lt $actual.Width; $x++) {
      if ($actual.GetPixel($x,$y).ToArgb() -ne $expected.GetPixel($x,$y).ToArgb()) { throw 'Shortcut target icon pixels differ' }
    }
  }
  @{target=$ExpectedTarget; shortcut=$Shortcut; width=$actual.Width; height=$actual.Height;
    shell_icon_pixels_equal=$true; canonical_sha256=(Get-FileHash -LiteralPath $canonical -Algorithm SHA256).Hash.ToLowerInvariant()} |
    ConvertTo-Json | Set-Content -LiteralPath $Report -Encoding utf8
} finally { $actual.Dispose(); $expected.Dispose(); $actualIcon.Dispose(); $expectedIcon.Dispose() }
