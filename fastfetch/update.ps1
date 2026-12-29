Import-Module au

$releases = "https://api.github.com/repos/fastfetch-cli/fastfetch/releases/latest"
$file = "fastfetch-windows-amd64.zip"

function global:au_GetLatest {
    $headers = @{}
    if ($env:GITHUB_TOKEN) { $headers.Authorization = "token $env:GITHUB_TOKEN" }
    $latestRelease = ((Invoke-WebRequest -Uri $releases -UseBasicParsing -Headers $headers).Content | ConvertFrom-Json)
    $version = $latestRelease.name
    $asset = $latestRelease.assets | Where-Object { $_.name -eq $file } | Select-Object -First 1
    if (-not $asset) {
        throw "Could not find asset '$file' in release '$version'."
    }
    $url = $asset.browser_download_url
    return @{ Version = $version; URL32 = $url; URL64 = $url }
}

function global:au_SearchReplace {
    @{
        "tools\chocolateyinstall.ps1" = @{
            "(^[$]url\s*=\s*)('.*')"     = "`$1'$($Latest.URL64)'"
            "(\s+checksum\s+=\s+)('.*')" = "`$1'$($Latest.Checksum64.ToUpper())'"
        }
    }
}

update -ChecksumFor 64
