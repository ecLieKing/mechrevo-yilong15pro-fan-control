$ErrorActionPreference = 'Stop'
$out = Join-Path $PSScriptRoot 'tables'
New-Item -ItemType Directory -Force -Path $out | Out-Null

Add-Type -Namespace Fw -Name Api -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError=true)]
public static extern uint GetSystemFirmwareTable(uint provider, uint tableId, byte[] buffer, uint size);
'@

$ACPI = [uint32]0x41435049  # 'ACPI'

function Get-FwTable([uint32]$sig) {
    $size = [Fw.Api]::GetSystemFirmwareTable($ACPI, $sig, $null, 0)
    if ($size -eq 0) { return $null }
    $buf = New-Object byte[] $size
    $n = [Fw.Api]::GetSystemFirmwareTable($ACPI, $sig, $buf, $size)
    if ($n -eq 0) { return $null }
    if ($n -lt $size) { $buf = $buf[0..($n-1)] }
    return $buf
}

# enumerate: pass 0 as tableId -> list of DWORDs, signature/address pairs
$enumSize = [Fw.Api]::GetSystemFirmwareTable($ACPI, 0, $null, 0)
$enum = New-Object byte[] $enumSize
[void][Fw.Api]::GetSystemFirmwareTable($ACPI, 0, $enum, $enumSize)

$sigs = New-Object System.Collections.Generic.List[uint32]
for ($i = 0; $i -lt $enumSize; $i += 4) {
    $d = [BitConverter]::ToUInt32($enum, $i)
    $b = [BitConverter]::GetBytes($d)
    $s = [Text.Encoding]::ASCII.GetString($b)
    if ($s -match '^[A-Z0-9]{4}$') { $sigs.Add($d) }
}
$unique = $sigs | Sort-Object -Unique
Write-Output ("Found ACPI tables: " + (($unique | ForEach-Object { [Text.Encoding]::ASCII.GetString([BitConverter]::GetBytes($_)) }) -join ', '))

$idx = @{}
foreach ($s in $unique) {
    $name = [Text.Encoding]::ASCII.GetString([BitConverter]::GetBytes($s))
    $data = Get-FwTable $s
    if ($data) {
        $idx[$name] = $data.Length
        [IO.File]::WriteAllBytes((Join-Path $out "$name.bin"), $data)
        Write-Output ("  $name : $($data.Length) bytes")
    } else {
        Write-Output ("  $name : <empty>")
    }
}
$idx | ConvertTo-Json | Set-Content (Join-Path $out 'index.json')
