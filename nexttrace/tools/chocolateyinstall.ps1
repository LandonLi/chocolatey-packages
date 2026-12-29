$ErrorActionPreference = 'Stop'

$toolsDir   = "$(Split-Path -parent $MyInvocation.MyCommand.Definition)"
$url64      = 'https://github.com/nxtrace/NTrace-core/releases/download/v1.7.7/nexttrace_windows_amd64.exe'
$checksum64 = '1F2C500FD9B44EBF63F4641E281AFE89D5C4CEE7C6BB0E5EA46332D6FF348411'

$fileArgs = @{
  packageName    = $env:ChocolateyPackageName
  fileFullPath   = "$toolsDir\$env:ChocolateyPackageName.exe"
  url64bit       = $url64
  checksum64     = $checksum64
  checksumType64 = 'sha256'
}

Get-ChocolateyWebFile @fileArgs
