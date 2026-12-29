$ErrorActionPreference = 'Stop'

$toolsDir   = "$(Split-Path -parent $MyInvocation.MyCommand.Definition)"
$url        = 'https://github.com/fastfetch-cli/fastfetch/releases/download/2.73.1/fastfetch-windows-amd64.zip'

$packageArgs = @{
  packageName   = $env:ChocolateyPackageName
  unzipLocation = $toolsDir
  url           = $url
  softwareName  = 'fastfetch*'
  checksum      = '1FA6D2E258D128C4853AA28E1ADAA66E67AAA407EFA87B30A4D742C71F3E593C'
  checksumType  = 'sha256'
}

Install-ChocolateyZipPackage @packageArgs
