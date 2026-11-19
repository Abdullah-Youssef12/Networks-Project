$ErrorActionPreference = 'Stop'
$networkDetails = netsh wlan show interfaces
$profileLine = $networkDetails | Where-Object { $_ -match '^\s*Profile\s*:' } | Select-Object -First 1
if (-not $profileLine) { throw 'Connect this PC to the iPhone hotspot first.' }
$profileName = ($profileLine -split ':', 2)[1].TrimStart()
do {
    $profileDetails = netsh wlan show profile "name=$profileName" interface=Wi-Fi
    $ssidLine = $profileDetails | Where-Object { $_ -match 'SSID name\s*:\s*"' } | Select-Object -First 1
    if ($ssidLine -or -not $profileName.EndsWith(' ')) { break }
    $profileName = $profileName.Substring(0, $profileName.Length - 1)
} while ($profileName)
if (-not $ssidLine) { throw 'Could not read the exact SSID from the active Wi-Fi profile.' }
$networkName = [regex]::Match($ssidLine, '"(.*)"').Groups[1].Value
$gatewayIP = (Get-NetIPAddress -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4 |
    Where-Object { $_.AddressState -eq 'Preferred' } | Select-Object -First 1).IPAddress
if (-not $gatewayIP) { throw 'No IPv4 address on the Wi-Fi adapter.' }
function ConvertTo-CString([string]$value) {
    '"' + (([Text.Encoding]::UTF8.GetBytes($value) | ForEach-Object { '\x{0:x2}' -f $_ }) -join '') + '"'
}
$secret = Read-Host "Enter the iPhone hotspot password for [$networkName]" -AsSecureString
if ($secret.Length -lt 8 -or $secret.Length -gt 63) { throw 'Expected an 8–63 character hotspot passphrase.' }
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try {
    $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    $header = @(
        '#pragma once'
        ('#define WIFI_SSID ' + (ConvertTo-CString $networkName))
        ('#define WIFI_PASSWORD ' + (ConvertTo-CString $password))
        ('#define GATEWAY_IP "' + $gatewayIP + '"')
        '#define GATEWAY_PORT 9000'
    )
    $path = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\firmware\inspection\secrets.h'))
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path)) | Out-Null
    [IO.File]::WriteAllLines($path, $header, [Text.UTF8Encoding]::new($false))
    Write-Output "Saved ignored inspection settings for gateway $gatewayIP port 9000."
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    Remove-Variable password,header -ErrorAction SilentlyContinue
    $secret.Dispose()
}