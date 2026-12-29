$ErrorActionPreference = 'Stop'

$url64      = 'https://github.com/c0re100/qBittorrent-Enhanced-Edition/releases/download/release-5.3.2.10/qbittorrent_enhanced_5.3.2.10_x64_setup.exe'
$checksum64 = '6E407EE288F9C7B5060336E8AC8BEF2124CA513A0316B9493E1E8A589B2E6CC3'

$packageArgs = @{
  packageName    = $env:ChocolateyPackageName
  fileType       = 'exe'
  url64bit       = $url64
  silentArgs     = '/S'
  softwareName   = 'qbittorrent*'
  checksum64     = $checksum64
  checksumType64 = 'sha256'
  validExitCodes = @(0)
}

Install-ChocolateyPackage @packageArgs
