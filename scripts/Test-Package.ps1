[CmdletBinding()]
param(
  [string]$ConfigPath = 'packages.json',
  [Parameter(Mandatory = $true)]
  [string]$PackageId,
  [Parameter(Mandatory = $true)]
  [string]$Version,
  [Parameter(Mandatory = $true)]
  [string]$ArtifactDir
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $ConfigPath)) {
  throw "Config file not found: $ConfigPath"
}

$config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
$pkg = $config.packages | Where-Object { $_.id -eq $PackageId } | Select-Object -First 1
if ($null -eq $pkg) {
  throw "Package '$PackageId' not found in $ConfigPath"
}
$smoke = $pkg.smoke_test
if ($null -eq $smoke) {
  throw "Package '$PackageId' is missing smoke_test configuration"
}

New-Item -ItemType Directory -Path $ArtifactDir -Force | Out-Null
$resolvedArtifactDir = (Resolve-Path -LiteralPath $ArtifactDir).Path

$nuspecPath = Join-Path $PackageId "$PackageId.nuspec"
if (-not (Test-Path -LiteralPath $nuspecPath)) {
  throw "Nuspec file not found: $nuspecPath"
}

Write-Host "==> Packing $nuspecPath into $resolvedArtifactDir"
& choco pack $nuspecPath --outputdirectory $resolvedArtifactDir
if ($LASTEXITCODE -ne 0) {
  throw "choco pack failed with exit code $LASTEXITCODE"
}

$nupkgPath = Join-Path $resolvedArtifactDir "$PackageId.$Version.nupkg"
if (-not (Test-Path -LiteralPath $nupkgPath)) {
  throw "Expected .nupkg was not created: $nupkgPath"
}
Write-Host "Created package: $nupkgPath"

Write-Host "==> Installing $PackageId v$Version from local source $resolvedArtifactDir"
& choco install $PackageId --version $Version --source $resolvedArtifactDir -y --no-progress
if ($LASTEXITCODE -ne 0) {
  throw "choco install failed with exit code $LASTEXITCODE"
}

Write-Host "==> Running smoke test (type: $($smoke.type))"
$shimPath = $null
$binPath = $null

switch ($smoke.type) {
  'cli' {
    $shimPath = Join-Path $env:ChocolateyInstall "bin\$($smoke.shim_name)"
    if (-not (Test-Path -LiteralPath $shimPath)) {
      throw "Expected CLI shim not found: $shimPath"
    }
    $cliArgs = @($smoke.args)
    $output = (& $shimPath @cliArgs 2>&1 | Out-String)
    $exitCode = $LASTEXITCODE
    Write-Host $output
    if ($exitCode -ne 0) {
      throw "CLI smoke test '$shimPath $($cliArgs -join ' ')' exited with code $exitCode"
    }
    if ($smoke.expect_version_in_output -eq $true) {
      if ($output -notmatch [regex]::Escape($Version)) {
        throw "Expected version '$Version' in CLI output, got:`n$output"
      }
    }
  }
  'installer' {
    $binPath = $smoke.binary_path
    if (-not (Test-Path -LiteralPath $binPath)) {
      throw "Expected installed binary not found: $binPath"
    }
    $fileItem = Get-Item -LiteralPath $binPath
    if ($fileItem.Length -le 1MB) {
      throw "Installed binary '$binPath' size ($($fileItem.Length) bytes) is not > 1MB"
    }
    $productVersion = $fileItem.VersionInfo.ProductVersion
    if ([string]::IsNullOrWhiteSpace($productVersion)) {
      throw "Installed binary '$binPath' has empty VersionInfo.ProductVersion"
    }
    Write-Host "Verified binary: $binPath (size=$($fileItem.Length), ProductVersion=$productVersion)"

    $regPaths = @(
      'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
      'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    $regMatches = Get-ItemProperty -Path $regPaths -ErrorAction SilentlyContinue |
      Where-Object { $_.DisplayName -like $smoke.registry_display_name }
    if (-not $regMatches) {
      throw "No uninstall registry entry matching '$($smoke.registry_display_name)' found in HKLM"
    }
    Write-Host "Verified uninstall registry entry: $($regMatches[0].DisplayName)"
  }
  default {
    throw "Unsupported smoke_test type: $($smoke.type)"
  }
}

Write-Host "==> Uninstalling $PackageId"
& choco uninstall $PackageId -y --no-progress
if ($LASTEXITCODE -ne 0) {
  throw "choco uninstall failed with exit code $LASTEXITCODE"
}

Write-Host "==> Verifying clean uninstall"
switch ($smoke.type) {
  'cli' {
    if (Test-Path -LiteralPath $shimPath) {
      throw "CLI shim still exists after uninstall: $shimPath"
    }
  }
  'installer' {
    $removed = $false
    for ($i = 0; $i -lt 30; $i++) {
      if (-not (Test-Path -LiteralPath $binPath)) {
        $removed = $true
        break
      }
      Start-Sleep -Seconds 1
    }
    if (-not $removed) {
      throw "Installed binary still exists 30s after uninstall: $binPath"
    }
  }
}

Write-Host "==> Verification passed for $PackageId v$Version"
