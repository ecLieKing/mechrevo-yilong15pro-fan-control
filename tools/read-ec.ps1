param(
    [int[]]$Addr = @(),
    [switch]$Scan
)
$ErrorActionPreference = 'Stop'

Add-Type -Namespace UW -Name Api -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError=true, CharSet=System.Runtime.InteropServices.CharSet.Ansi)]
public static extern System.IntPtr CreateFile(string name, uint access, uint share, System.IntPtr sec, uint disp, uint flags, System.IntPtr tmpl);
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError=true)]
public static extern bool DeviceIoControl(System.IntPtr h, uint code, System.IntPtr inBuf, int inSize, ref int outBuf, int outSize, out int ret, System.IntPtr ov);
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError=true)]
public static extern bool CloseHandle(System.IntPtr h);
'@

# IOCTL_GPD_ACPI_ECREAD = 0x9C4060A8  (from GCUService AcpiCtrl)
$IOCTL_ECREAD = [uint32]2621482120
$h = [UW.Api]::CreateFile('\\.\ACPIDriver', [uint32]3221225472, [uint32]3, [IntPtr]::Zero, [uint32]3, [uint32]0, [IntPtr]::Zero)
if ($h -eq [IntPtr]::Zero -or $h -eq [IntPtr](-1)) {
    Write-Output ("OPEN_FAIL err=" + [Runtime.InteropServices.Marshal]::GetLastWin32Error())
    exit 2
}
Write-Output "OPEN_OK"

function Read-Ec([int]$a) {
    $buf = [Runtime.InteropServices.Marshal]::AllocHGlobal(4)
    [Runtime.InteropServices.Marshal]::WriteInt32($buf, $a)
    $out = 0; $ret = 0
    $ok = [UW.Api]::DeviceIoControl($h, $IOCTL_ECREAD, $buf, 4, [ref]$out, 4, [ref]$ret, [IntPtr]::Zero)
    [Runtime.InteropServices.Marshal]::FreeHGlobal($buf)
    if (-not $ok) { return $null }
    return ($out -band 0xFF)
}

$targets = @()
if ($Addr.Count -gt 0) { $targets = $Addr }
elseif ($Scan) {
    $targets = @(0x000..0x03F) + @(0x490..0x4A0) + @(0x700..0x800) + @(0xE80..0xE90) + @(0xEF0..0xFFF)
} else {
    $targets = @(1183,1873,1875,1876,1922,1923,1924,1925,1926,1927,1931,1957,1958,1963,1989,1990,1992,1994,1996,2043)
}

foreach ($a in $targets) {
    $v = Read-Ec $a
    if ($null -eq $v) { Write-Output ("0x{0:X4}  <ioctl-fail>" -f $a) }
    else { Write-Output ("0x{0:X4}  {1,3}  0x{1:X2}" -f $a, $v) }
}
[void][UW.Api]::CloseHandle($h)
