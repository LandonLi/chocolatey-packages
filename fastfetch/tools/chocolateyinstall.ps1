$ErrorActionPreference = 'Stop'

$toolsDir   = "$(Split-Path -parent $MyInvocation.MyCommand.Definition)"
$url64      = 'https://github.com/fastfetch-cli/fastfetch/releases/download/2.74.0/fastfetch-windows-amd64.zip'
$checksum64 = 'C7F478D19D17E1116756008DB3EB46BCE0CA8CE2AF42A5C6BC465A1843593584'

$packageArgs = @{
  packageName    = $env:ChocolateyPackageName
  unzipLocation  = $toolsDir
  url64bit       = $url64
  softwareName   = 'fastfetch*'
  checksum64     = $checksum64
  checksumType64 = 'sha256'
}

Install-ChocolateyZipPackage @packageArgs
