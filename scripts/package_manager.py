#!/usr/bin/env python3
"""Chocolatey package version checker and updater (Python 3.12+ stdlib only)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

NUSPEC_NS = "http://schemas.microsoft.com/packaging/2015/06/nuspec.xsd"
ODATA_NS = "http://schemas.microsoft.com/ado/2007/08/dataservices"

USER_AGENT = "chocolatey-packages-updater/1.0"
GITHUB_API_VERSION = "2022-11-28"

VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")
SHA256_RE = re.compile(r"^[0-9A-F]{64}$")
DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
APPLY_URL_RE = re.compile(r"^https://github\.com/[^'\"\s]+$")

URL64_ASSIGN_RE = re.compile(r"^(\$url64\s*=\s*)'([^']*)'", re.MULTILINE)
CHECKSUM64_ASSIGN_RE = re.compile(r"^(\$checksum64\s*=\s*)'([^']*)'", re.MULTILINE)
NUSPEC_VERSION_RE = re.compile(r"(<version>)([^<]*)(</version>)")

RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
DOWNLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MiB


def load_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("packages"), list):
        raise ValueError(f"Invalid config format in {config_path}")
    return data


def normalize_version(version: str) -> tuple[int, int, int, int]:
    """Normalize a 2-to-4-part numeric version string to a 4-int tuple."""
    if not isinstance(version, str) or not VERSION_RE.match(version):
        raise ValueError(f"Invalid version format: {version!r}")
    parts = [int(p) for p in version.split(".")]
    while len(parts) < 4:
        parts.append(0)
    return (parts[0], parts[1], parts[2], parts[3])


def extract_version_from_tag(tag_name: str, tag_prefix: str) -> str:
    """Validate tag_prefix and extract a strict numeric version using removeprefix."""
    if not isinstance(tag_name, str) or not tag_name:
        raise ValueError("Release tag_name is empty")
    if tag_prefix and not tag_name.startswith(tag_prefix):
        raise ValueError(
            f"Tag {tag_name!r} does not start with expected prefix {tag_prefix!r}"
        )
    version = tag_name.removeprefix(tag_prefix)
    if not VERSION_RE.match(version):
        raise ValueError(
            f"Extracted version {version!r} from tag {tag_name!r} is not a valid 2-4 part version"
        )
    return version


def read_nuspec_metadata(nuspec_path: Path, expected_id: str) -> str:
    """Read and validate <id> and <version> from a .nuspec file."""
    tree = ET.parse(nuspec_path)
    root = tree.getroot()

    metadata = root.find(f"{{{NUSPEC_NS}}}metadata")
    ns_prefix = f"{{{NUSPEC_NS}}}"
    if metadata is None:
        metadata = root.find("metadata")
        ns_prefix = ""
    if metadata is None:
        raise ValueError(f"Missing <metadata> element in {nuspec_path}")

    id_elem = metadata.find(f"{ns_prefix}id")
    ver_elem = metadata.find(f"{ns_prefix}version")
    if id_elem is None or not (id_elem.text and id_elem.text.strip()):
        raise ValueError(f"Missing <id> element in {nuspec_path}")
    if ver_elem is None or not (ver_elem.text and ver_elem.text.strip()):
        raise ValueError(f"Missing <version> element in {nuspec_path}")

    actual_id = id_elem.text.strip()
    if actual_id != expected_id:
        raise ValueError(
            f"Nuspec <id> {actual_id!r} does not match expected {expected_id!r}"
        )

    version = ver_elem.text.strip()
    normalize_version(version)
    return version


def read_install_script_vars(script_path: Path) -> tuple[str, str]:
    """Extract and validate top-level $url64 and $checksum64 from chocolateyinstall.ps1."""
    content = script_path.read_text(encoding="utf-8")
    url_matches = URL64_ASSIGN_RE.findall(content)
    checksum_matches = CHECKSUM64_ASSIGN_RE.findall(content)

    if len(url_matches) != 1:
        raise ValueError(
            f"Expected exactly 1 $url64 assignment in {script_path}, found {len(url_matches)}"
        )
    if len(checksum_matches) != 1:
        raise ValueError(
            f"Expected exactly 1 $checksum64 assignment in {script_path}, found {len(checksum_matches)}"
        )

    url = url_matches[0][1]
    checksum = checksum_matches[0][1]

    if not url.startswith("https://"):
        raise ValueError(f"Invalid $url64 in {script_path}: {url!r}")
    if not SHA256_RE.match(checksum):
        raise ValueError(
            f"Invalid $checksum64 in {script_path}: {checksum!r} (must match ^[0-9A-F]{{64}}$)"
        )
    return url, checksum


def http_request_with_retry(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: int = 30,
    retries: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[int, bytes]:
    """Perform an HTTP request with exponential backoff (1s, 2s, 4s) on 429/5xx/transient errors."""
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = b"" if method == "HEAD" else resp.read()
                return resp.status, body
        except urllib.error.HTTPError as exc:
            status = exc.code
            body = exc.read() if method != "HEAD" else b""
            if status in RETRYABLE_HTTP_CODES:
                last_error = exc
                if attempt < retries:
                    sleep_fn(2**attempt)
                    continue
                raise RuntimeError(
                    f"HTTP {status} from {url} after {retries + 1} attempts"
                ) from exc
            return status, body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                sleep_fn(2**attempt)
                continue
            raise RuntimeError(
                f"Network error requesting {url} after {retries + 1} attempts: {exc}"
            ) from exc

    raise RuntimeError(f"Request failed for {url}: {last_error}")


def fetch_latest_github_release(
    github_repo: str,
    *,
    token: str | None = None,
    request_fn: Callable[..., tuple[int, bytes]] = http_request_with_retry,
) -> dict[str, Any]:
    """Fetch the latest release metadata from GitHub Releases API."""
    url = f"https://api.github.com/repos/{github_repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    status, body = request_fn(url, method="GET", headers=headers, timeout=30)
    if status != 200:
        raise RuntimeError(
            f"GitHub API returned HTTP {status} for {github_repo}/releases/latest"
        )
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected GitHub API payload for {github_repo}")
    return data


def parse_odata_versions(atom_xml: bytes) -> list[str]:
    """Extract all <d:Version> strings from a NuGet v2 Atom XML feed."""
    root = ET.fromstring(atom_xml)
    versions: list[str] = []
    for elem in root.iter():
        if elem.tag == f"{{{ODATA_NS}}}Version" or elem.tag.endswith("}Version"):
            if elem.text and elem.text.strip():
                versions.append(elem.text.strip())
    return versions


def check_ccr_exists(
    package_id: str,
    version: str,
    *,
    request_fn: Callable[..., tuple[int, bytes]] = http_request_with_retry,
) -> tuple[bool, str | None]:
    """Check Chocolatey Community Repository via OData exact, FindPackagesById, and web HEAD.

    Fails closed (raises RuntimeError) on persistent 5xx/timeout/unexpected HTTP statuses.
    """
    target_tuple = normalize_version(version)
    quoted_id = urllib.parse.quote(package_id, safe="")
    quoted_ver = urllib.parse.quote(version, safe="")

    # 1. OData exact package/version lookup
    exact_url = (
        f"https://community.chocolatey.org/api/v2/"
        f"Packages(Id='{quoted_id}',Version='{quoted_ver}')"
    )
    status, _ = request_fn(exact_url, method="GET", timeout=30)
    if status == 200:
        return True, "odata_exact"
    if status != 404:
        raise RuntimeError(
            f"Unexpected HTTP {status} from CCR OData exact endpoint for {package_id} {version}"
        )

    # 2. OData FindPackagesById feed (handles normalized version equivalence like 5.3.2 vs 5.3.2.0)
    find_url = (
        f"https://community.chocolatey.org/api/v2/"
        f"FindPackagesById()?id='{quoted_id}'"
    )
    status, body = request_fn(find_url, method="GET", timeout=30)
    if status == 200:
        for existing_ver in parse_odata_versions(body):
            try:
                if normalize_version(existing_ver) == target_tuple:
                    return True, f"odata_find_by_id({existing_ver})"
            except ValueError:
                continue
    elif status != 404:
        raise RuntimeError(
            f"Unexpected HTTP {status} from CCR FindPackagesById for {package_id}"
        )

    # 3. Web page HEAD (detects packages pending moderation)
    web_url = f"https://community.chocolatey.org/packages/{quoted_id}/{quoted_ver}"
    status, _ = request_fn(web_url, method="HEAD", timeout=30)
    if status == 200:
        return True, "ccr_web_head"
    if status != 404:
        raise RuntimeError(
            f"Unexpected HTTP {status} from CCR web HEAD for {package_id} {version}"
        )

    return False, None


def stream_download_sha256(
    url: str,
    expected_size: int | None = None,
    *,
    timeout: int = 120,
    retries: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Stream-download an asset in 1 MiB chunks, verify size, and return uppercase SHA256."""
    headers = {"User-Agent": USER_AGENT}
    last_error: Exception | None = None

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            hasher = hashlib.sha256()
            total_bytes = 0
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                while True:
                    chunk = resp.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    total_bytes += len(chunk)

            if expected_size is not None and total_bytes != expected_size:
                raise ValueError(
                    f"Downloaded size mismatch for {url}: got {total_bytes} bytes, expected {expected_size}"
                )
            return hasher.hexdigest().upper()
        except urllib.error.HTTPError as exc:
            if exc.code in RETRYABLE_HTTP_CODES and attempt < retries:
                last_error = exc
                sleep_fn(2**attempt)
                continue
            raise RuntimeError(
                f"Failed to download {url}: HTTP {exc.code}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                sleep_fn(2**attempt)
                continue
            raise RuntimeError(
                f"Network error downloading {url} after {retries + 1} attempts: {exc}"
            ) from exc

    raise RuntimeError(f"Failed to download {url}: {last_error}")


def resolve_asset_sha256(
    release: dict[str, Any],
    asset_pattern: str,
    version: str,
    tag_name: str,
    *,
    download_fn: Callable[[str, int | None], str] = stream_download_sha256,
) -> tuple[str, str]:
    """Find the exact release asset and resolve its uppercase SHA256 checksum strictly."""
    expected_name = asset_pattern.format(version=version, tag=tag_name)
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError("Release payload missing 'assets' list")

    matches = [a for a in assets if isinstance(a, dict) and a.get("name") == expected_name]
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly 1 asset named {expected_name!r}, found {len(matches)}"
        )

    asset = matches[0]
    url = asset.get("browser_download_url", "")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError(f"Invalid asset download URL: {url!r}")

    digest = asset.get("digest")
    if digest is not None and digest != "":
        if not isinstance(digest, str):
            raise ValueError(f"Unsupported non-string asset digest: {digest!r}")
        match = DIGEST_RE.match(digest)
        if not match:
            raise ValueError(
                f"Unsupported or malformed asset digest {digest!r} (expected sha256:<64 hex>)"
            )
        sha256 = match.group(1).upper()
    else:
        raw_size = asset.get("size")
        expected_size = int(raw_size) if isinstance(raw_size, int) else None
        sha256 = download_fn(url, expected_size)

    if not isinstance(sha256, str) or not SHA256_RE.match(sha256):
        raise ValueError(f"Resolved SHA256 failed validation: {sha256!r}")
    if not url.startswith("https://"):
        raise ValueError(f"Resolved URL failed validation: {url!r}")

    return url, sha256


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text via a temporary file in the same directory."""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            newline="",
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def apply_package_update(
    repo_root: Path,
    config: dict[str, Any],
    package_id: str,
    version: str,
    url: str,
    sha256: str,
) -> None:
    """Validate inputs, update .nuspec and chocolateyinstall.ps1 atomically, and verify read-back."""
    configured_ids = {pkg["id"] for pkg in config["packages"]}
    if package_id not in configured_ids:
        raise ValueError(f"Unknown package id: {package_id!r}")
    if not VERSION_RE.match(version):
        raise ValueError(f"Invalid version: {version!r}")
    if not APPLY_URL_RE.match(url):
        raise ValueError(
            f"Invalid URL: {url!r} (must match ^https://github\\.com/[^'\"\\s]+$)"
        )
    sha256_upper = sha256.upper()
    if not SHA256_RE.match(sha256_upper):
        raise ValueError(f"Invalid SHA256: {sha256!r}")

    nuspec_path = repo_root / package_id / f"{package_id}.nuspec"
    install_path = repo_root / package_id / "tools" / "chocolateyinstall.ps1"
    if not nuspec_path.is_file():
        raise FileNotFoundError(f"Nuspec file not found: {nuspec_path}")
    if not install_path.is_file():
        raise FileNotFoundError(f"Install script not found: {install_path}")

    # Validate current nuspec id before modifying
    read_nuspec_metadata(nuspec_path, package_id)

    nuspec_text = nuspec_path.read_text(encoding="utf-8")
    new_nuspec_text, ver_subs = NUSPEC_VERSION_RE.subn(
        lambda m: f"{m.group(1)}{version}{m.group(3)}",
        nuspec_text,
        count=1,
    )
    if ver_subs != 1:
        raise ValueError(f"Could not find <version> tag in {nuspec_path}")

    install_text = install_path.read_text(encoding="utf-8")
    new_install_text, url_subs = URL64_ASSIGN_RE.subn(
        lambda m: f"{m.group(1)}'{url}'",
        install_text,
        count=1,
    )
    if url_subs != 1:
        raise ValueError(f"Could not find $url64 assignment in {install_path}")

    new_install_text, sha_subs = CHECKSUM64_ASSIGN_RE.subn(
        lambda m: f"{m.group(1)}'{sha256_upper}'",
        new_install_text,
        count=1,
    )
    if sha_subs != 1:
        raise ValueError(f"Could not find $checksum64 assignment in {install_path}")

    atomic_write_text(nuspec_path, new_nuspec_text)
    atomic_write_text(install_path, new_install_text)

    # Post-write read-back verification
    verified_version = read_nuspec_metadata(nuspec_path, package_id)
    if verified_version != version:
        raise RuntimeError(
            f"Post-write verification failed for {nuspec_path}: got {verified_version!r}, expected {version!r}"
        )
    verified_url, verified_sha = read_install_script_vars(install_path)
    if verified_url != url or verified_sha != sha256_upper:
        raise RuntimeError(
            f"Post-write verification failed for {install_path}: got ({verified_url!r}, {verified_sha!r})"
        )


def check_packages(
    repo_root: Path,
    config: dict[str, Any],
    *,
    package_filter: str = "all",
    force_current: bool = False,
    github_token: str | None = None,
    fetch_release_fn: Callable[..., dict[str, Any]] = fetch_latest_github_release,
    ccr_check_fn: Callable[..., tuple[bool, str | None]] = check_ccr_exists,
    resolve_sha_fn: Callable[..., tuple[str, str]] = resolve_asset_sha256,
) -> dict[str, Any]:
    """Check selected packages for updates and return a structured report."""
    packages = config["packages"]
    if package_filter != "all":
        packages = [p for p in packages if p["id"] == package_filter]
        if not packages:
            raise ValueError(f"Unknown package {package_filter!r} in config")

    targets: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for pkg in packages:
        pkg_id = pkg["id"]
        tag_prefix = pkg.get("tag_prefix", "")
        try:
            nuspec_path = repo_root / pkg_id / f"{pkg_id}.nuspec"
            install_path = repo_root / pkg_id / "tools" / "chocolateyinstall.ps1"
            nuspec_version = read_nuspec_metadata(nuspec_path, pkg_id)

            if force_current:
                url, sha256 = read_install_script_vars(install_path)
                tag = f"{tag_prefix}{nuspec_version}"
                target = {
                    "id": pkg_id,
                    "version": nuspec_version,
                    "tag": tag,
                    "url": url,
                    "sha256": sha256,
                    "publishable": False,
                }
                targets.append(target)
                results.append(
                    {
                        "id": pkg_id,
                        "status": "force_current",
                        "current_version": nuspec_version,
                        "target": target,
                    }
                )
                continue

            release = fetch_release_fn(pkg["github_repo"], token=github_token)
            if release.get("draft") is True:
                raise ValueError(f"Latest release for {pkg_id} is a draft")
            if release.get("prerelease") is True and not pkg.get("allow_prerelease", False):
                raise ValueError(f"Latest release for {pkg_id} is a prerelease")

            tag_name = release.get("tag_name", "")
            version = extract_version_from_tag(tag_name, tag_prefix)

            # Dedup Gate 1: local repo .nuspec
            if normalize_version(version) <= normalize_version(nuspec_version):
                results.append(
                    {
                        "id": pkg_id,
                        "status": "up_to_date_repo",
                        "current_version": nuspec_version,
                        "latest_version": version,
                    }
                )
                continue

            # Dedup Gate 2: Chocolatey Community Repository
            exists_on_ccr, ccr_reason = ccr_check_fn(pkg_id, version)
            if exists_on_ccr:
                print(
                    f"::warning title={pkg_id}::Version {version} already exists on CCR ({ccr_reason}); skipping.",
                    flush=True,
                )
                results.append(
                    {
                        "id": pkg_id,
                        "status": "already_on_ccr",
                        "current_version": nuspec_version,
                        "latest_version": version,
                        "ccr_reason": ccr_reason,
                    }
                )
                continue

            # Strict SHA256 resolution
            url, sha256 = resolve_sha_fn(
                release, pkg["asset_pattern"], version, tag_name
            )
            target = {
                "id": pkg_id,
                "version": version,
                "tag": tag_name,
                "url": url,
                "sha256": sha256,
                "publishable": True,
            }
            targets.append(target)
            results.append(
                {
                    "id": pkg_id,
                    "status": "update_available",
                    "current_version": nuspec_version,
                    "latest_version": version,
                    "target": target,
                }
            )
        except Exception as exc:
            err_msg = str(exc)
            print(f"::error title={pkg_id}::{err_msg}", file=sys.stderr, flush=True)
            errors.append({"id": pkg_id, "error": err_msg})
            results.append({"id": pkg_id, "status": "error", "error": err_msg})

    return {
        "has_targets": len(targets) > 0,
        "has_check_errors": len(errors) > 0,
        "targets": targets,
        "results": results,
        "errors": errors,
    }


def write_github_outputs(github_output_path: Path, report: dict[str, Any]) -> None:
    has_targets = "true" if report["has_targets"] else "false"
    has_check_errors = "true" if report["has_check_errors"] else "false"
    matrix_json = json.dumps({"include": report["targets"]}, separators=(",", ":"))
    with github_output_path.open("a", encoding="utf-8") as fh:
        fh.write(f"has_targets={has_targets}\n")
        fh.write(f"has_check_errors={has_check_errors}\n")
        fh.write(f"matrix={matrix_json}\n")


def cmd_check(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    repo_root = config_path.parent
    config = load_config(config_path)
    github_token = os.environ.get("GITHUB_TOKEN") or None

    report = check_packages(
        repo_root,
        config,
        package_filter=args.package,
        force_current=args.force_current,
        github_token=github_token,
    )

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(out_path, json.dumps(report, indent=2) + "\n")

    if args.github_output:
        write_github_outputs(Path(args.github_output), report)

    print(json.dumps(report, indent=2))

    if report["has_check_errors"] and not report["has_targets"]:
        return 1
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    repo_root = config_path.parent
    config = load_config(config_path)

    apply_package_update(
        repo_root,
        config,
        package_id=args.id,
        version=args.version,
        url=args.url,
        sha256=args.sha256,
    )
    print(f"Applied update for {args.id} -> {args.version}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage Chocolatey package version checks and updates."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser("check", help="Check packages for updates.")
    check_parser.add_argument(
        "--config", default="packages.json", help="Path to packages.json"
    )
    check_parser.add_argument(
        "--package", default="all", help="Package id or 'all' (default: all)"
    )
    check_parser.add_argument(
        "--force-current",
        action="store_true",
        help="Emit current .nuspec versions as non-publishable test targets",
    )
    check_parser.add_argument(
        "--output", default=None, help="Optional path to write full JSON report"
    )
    check_parser.add_argument(
        "--github-output",
        default=None,
        help="Optional path to append GitHub Actions step outputs",
    )
    check_parser.set_defaults(func=cmd_check)

    apply_parser = subparsers.add_parser(
        "apply", help="Apply a validated version update to a package."
    )
    apply_parser.add_argument(
        "--config", default="packages.json", help="Path to packages.json"
    )
    apply_parser.add_argument("--id", required=True, help="Package id")
    apply_parser.add_argument("--version", required=True, help="Target version")
    apply_parser.add_argument("--url", required=True, help="Asset HTTPS URL")
    apply_parser.add_argument("--sha256", required=True, help="Asset SHA256 hex")
    apply_parser.set_defaults(func=cmd_apply)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
