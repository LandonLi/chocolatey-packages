import hashlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

# Ensure scripts/ is importable
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_manager as pm  # noqa: E402


SAMPLE_NUSPEC_WITH_CDATA = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://schemas.microsoft.com/packaging/2015/06/nuspec.xsd">
  <metadata>
    <id>qbittorrent-enhanced</id>
    <version>5.3.2.10</version>
    <!-- keep this comment intact -->
    <description><![CDATA[
[Unofficial] qBittorrent BitTorrent client (Enhanced Edition)
]]></description>
  </metadata>
</package>
"""

SAMPLE_INSTALL_PS1 = """$ErrorActionPreference = 'Stop'

$url64      = 'https://github.com/c0re100/qBittorrent-Enhanced-Edition/releases/download/release-5.3.2.10/qbittorrent_enhanced_5.3.2.10_x64_setup.exe'
$checksum64 = '6E407EE288F9C7B5060336E8AC8BEF2124CA513A0316B9493E1E8A589B2E6CC3'

$packageArgs = @{
  packageName    = $env:ChocolateyPackageName
  url64bit       = $url64
  checksum64     = $checksum64
  checksumType64 = 'sha256'
}
"""


class TestTagPrefixAndVersionNormalization(unittest.TestCase):
    def test_extract_version_from_tag_prefixes(self) -> None:
        self.assertEqual(pm.extract_version_from_tag("2.74.0", ""), "2.74.0")
        self.assertEqual(pm.extract_version_from_tag("v1.8.0", "v"), "1.8.0")
        self.assertEqual(
            pm.extract_version_from_tag("release-5.3.2.11", "release-"), "5.3.2.11"
        )

    def test_extract_version_from_tag_uses_exact_prefix_not_lstrip(self) -> None:
        with self.assertRaises(ValueError):
            pm.extract_version_from_tag("vv1.8.0", "v")
        with self.assertRaises(ValueError):
            pm.extract_version_from_tag("1.8.0", "v")
        with self.assertRaises(ValueError):
            pm.extract_version_from_tag("v5.3.2.11", "release-")
        with self.assertRaises(ValueError):
            pm.extract_version_from_tag("release-5.3.2-beta1", "release-")

    def test_normalize_version_comparisons(self) -> None:
        self.assertLess(
            pm.normalize_version("2.73.1"), pm.normalize_version("2.74.0")
        )
        self.assertEqual(
            pm.normalize_version("5.3.2"), pm.normalize_version("5.3.2.0")
        )
        self.assertGreater(
            pm.normalize_version("5.3.2.10"), pm.normalize_version("5.3.2.9")
        )
        self.assertEqual(pm.normalize_version("1.2"), (1, 2, 0, 0))

    def test_normalize_version_invalid(self) -> None:
        for bad in ("1", "1.2.3.4.5", "v1.2.3", "1.2.3-rc1", ""):
            with self.assertRaises(ValueError):
                pm.normalize_version(bad)


class TestCCRDeduplication(unittest.TestCase):
    def test_odata_exact_match(self) -> None:
        def fake_req(url: str, **kwargs):
            self.assertIn("Packages(Id='fastfetch',Version='2.74.0')", url)
            return 200, b"<entry/>"

        exists, reason = pm.check_ccr_exists(
            "fastfetch", "2.74.0", request_fn=fake_req
        )
        self.assertTrue(exists)
        self.assertEqual(reason, "odata_exact")

    def test_odata_find_by_id_atom_xml_normalized_match(self) -> None:
        atom_xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"
              xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">
          <entry>
            <m:properties>
              <d:Version>5.3.2.0</d:Version>
            </m:properties>
          </entry>
        </feed>
        """

        def fake_req(url: str, **kwargs):
            if "Packages(Id=" in url:
                return 404, b""
            if "FindPackagesById" in url:
                return 200, atom_xml
            raise AssertionError(f"Unexpected URL: {url}")

        exists, reason = pm.check_ccr_exists(
            "qbittorrent-enhanced", "5.3.2", request_fn=fake_req
        )
        self.assertTrue(exists)
        self.assertIn("odata_find_by_id", reason or "")

    def test_pending_moderation_head_200(self) -> None:
        empty_feed = b"""<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">
        </feed>
        """

        def fake_req(url: str, method: str = "GET", **kwargs):
            if "Packages(Id=" in url:
                return 404, b""
            if "FindPackagesById" in url:
                return 200, empty_feed
            if method == "HEAD" and "/packages/nexttrace/1.8.0" in url:
                return 200, b""
            raise AssertionError(f"Unexpected call: {method} {url}")

        exists, reason = pm.check_ccr_exists(
            "nexttrace", "1.8.0", request_fn=fake_req
        )
        self.assertTrue(exists)
        self.assertEqual(reason, "ccr_web_head")

    def test_ccr_not_found_returns_false(self) -> None:
        def fake_req(url: str, method: str = "GET", **kwargs):
            return 404, b""

        exists, reason = pm.check_ccr_exists(
            "fastfetch", "2.75.0", request_fn=fake_req
        )
        self.assertFalse(exists)
        self.assertIsNone(reason)

    def test_ccr_5xx_fails_closed(self) -> None:
        http_503 = urllib.error.HTTPError(
            url="https://community.chocolatey.org/api/v2/Packages(Id='fastfetch',Version='2.75.0')",
            code=503,
            msg="Service Unavailable",
            hdrs={},
            fp=io.BytesIO(b"unavailable"),
        )
        with mock.patch("urllib.request.urlopen", side_effect=http_503):
            with self.assertRaises(RuntimeError):
                pm.check_ccr_exists(
                    "fastfetch",
                    "2.75.0",
                    request_fn=lambda url, **kw: pm.http_request_with_retry(
                        url, sleep_fn=lambda _: None, **kw
                    ),
                )


class TestSHA256Resolution(unittest.TestCase):
    def test_valid_digest_uppercased(self) -> None:
        digest_hex = "a" * 64
        release = {
            "assets": [
                {
                    "name": "fastfetch-windows-amd64.zip",
                    "browser_download_url": "https://github.com/fastfetch-cli/fastfetch/releases/download/2.74.0/fastfetch-windows-amd64.zip",
                    "digest": f"sha256:{digest_hex}",
                    "size": 1234,
                }
            ]
        }
        url, sha = pm.resolve_asset_sha256(
            release, "fastfetch-windows-amd64.zip", "2.74.0", "2.74.0"
        )
        self.assertTrue(url.startswith("https://"))
        self.assertEqual(sha, "A" * 64)

    def test_unsupported_or_malformed_digest_fails(self) -> None:
        for bad_digest in ("md5:" + "a" * 32, "sha256:nothex", "sha256:1234", "invalid"):
            release = {
                "assets": [
                    {
                        "name": "fastfetch-windows-amd64.zip",
                        "browser_download_url": "https://github.com/fastfetch-cli/fastfetch/releases/download/2.74.0/fastfetch-windows-amd64.zip",
                        "digest": bad_digest,
                    }
                ]
            }
            with self.assertRaises(ValueError):
                pm.resolve_asset_sha256(
                    release, "fastfetch-windows-amd64.zip", "2.74.0", "2.74.0"
                )

    def test_fallback_stream_download_and_size_mismatch(self) -> None:
        payload = b"hello chocolatey binary payload"
        expected_sha = hashlib.sha256(payload).hexdigest().upper()

        class FakeResp:
            def __init__(self, data: bytes) -> None:
                self._bio = io.BytesIO(data)

            def read(self, n: int = -1) -> bytes:
                return self._bio.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        release_ok = {
            "assets": [
                {
                    "name": "nexttrace_windows_amd64.exe",
                    "browser_download_url": "https://github.com/nxtrace/NTrace-core/releases/download/v1.8.0/nexttrace_windows_amd64.exe",
                    "digest": None,
                    "size": len(payload),
                }
            ]
        }
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(payload)):
            _, sha = pm.resolve_asset_sha256(
                release_ok, "nexttrace_windows_amd64.exe", "1.8.0", "v1.8.0"
            )
            self.assertEqual(sha, expected_sha)

        release_bad_size = {
            "assets": [
                {
                    "name": "nexttrace_windows_amd64.exe",
                    "browser_download_url": "https://github.com/nxtrace/NTrace-core/releases/download/v1.8.0/nexttrace_windows_amd64.exe",
                    "digest": "",
                    "size": len(payload) + 10,
                }
            ]
        }
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(payload)):
            with self.assertRaises(ValueError):
                pm.resolve_asset_sha256(
                    release_bad_size, "nexttrace_windows_amd64.exe", "1.8.0", "v1.8.0"
                )


class TestApplyAndCheckWorkflow(unittest.TestCase):
    def _create_temp_repo(self, tmpdir: str) -> tuple[Path, dict]:
        root = Path(tmpdir)
        pkg_dir = root / "qbittorrent-enhanced"
        tools_dir = pkg_dir / "tools"
        tools_dir.mkdir(parents=True)
        (pkg_dir / "qbittorrent-enhanced.nuspec").write_text(
            SAMPLE_NUSPEC_WITH_CDATA, encoding="utf-8"
        )
        (tools_dir / "chocolateyinstall.ps1").write_text(
            SAMPLE_INSTALL_PS1, encoding="utf-8"
        )
        config = {
            "schema_version": 1,
            "packages": [
                {
                    "id": "qbittorrent-enhanced",
                    "github_repo": "c0re100/qBittorrent-Enhanced-Edition",
                    "tag_prefix": "release-",
                    "asset_pattern": "qbittorrent_enhanced_{version}_x64_setup.exe",
                    "allow_prerelease": False,
                }
            ],
        }
        (root / "packages.json").write_text(json.dumps(config), encoding="utf-8")
        return root, config

    def test_apply_preserves_cdata_and_comments_and_uppercases_sha(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root, config = self._create_temp_repo(tmpdir)
            new_url = "https://github.com/c0re100/qBittorrent-Enhanced-Edition/releases/download/release-5.3.2.11/qbittorrent_enhanced_5.3.2.11_x64_setup.exe"
            new_sha_lower = "b" * 64

            pm.apply_package_update(
                root,
                config,
                package_id="qbittorrent-enhanced",
                version="5.3.2.11",
                url=new_url,
                sha256=new_sha_lower,
            )

            nuspec_text = (
                root / "qbittorrent-enhanced" / "qbittorrent-enhanced.nuspec"
            ).read_text(encoding="utf-8")
            self.assertIn("<version>5.3.2.11</version>", nuspec_text)
            self.assertIn("<!-- keep this comment intact -->", nuspec_text)
            self.assertIn("<![CDATA[", nuspec_text)

            ps1_text = (
                root / "qbittorrent-enhanced" / "tools" / "chocolateyinstall.ps1"
            ).read_text(encoding="utf-8")
            self.assertIn(f"$url64      = '{new_url}'", ps1_text)
            self.assertIn(f"$checksum64 = '{'B' * 64}'", ps1_text)

    def test_apply_rejects_invalid_inputs_without_modifying_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root, config = self._create_temp_repo(tmpdir)
            nuspec_path = root / "qbittorrent-enhanced" / "qbittorrent-enhanced.nuspec"
            ps1_path = root / "qbittorrent-enhanced" / "tools" / "chocolateyinstall.ps1"
            orig_nuspec = nuspec_path.read_text(encoding="utf-8")
            orig_ps1 = ps1_path.read_text(encoding="utf-8")

            invalid_cases = [
                ("unknown-pkg", "5.3.2.11", "https://github.com/a/b", "A" * 64),
                ("qbittorrent-enhanced", "v5.3.2.11", "https://github.com/a/b", "A" * 64),
                ("qbittorrent-enhanced", "5.3.2.11", "https://evil.example/a.exe", "A" * 64),
                ("qbittorrent-enhanced", "5.3.2.11", "https://github.com/a/b'inject", "A" * 64),
                ("qbittorrent-enhanced", "5.3.2.11", "https://github.com/a/b", "not-a-sha"),
            ]
            for pkg_id, ver, url, sha in invalid_cases:
                with self.assertRaises(ValueError):
                    pm.apply_package_update(root, config, pkg_id, ver, url, sha)

            self.assertEqual(nuspec_path.read_text(encoding="utf-8"), orig_nuspec)
            self.assertEqual(ps1_path.read_text(encoding="utf-8"), orig_ps1)

    def test_check_skips_up_to_date_repo_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root, config = self._create_temp_repo(tmpdir)
            report = pm.check_packages(
                root,
                config,
                fetch_release_fn=lambda repo, **kw: {
                    "tag_name": "release-5.3.2.10",
                    "draft": False,
                    "prerelease": False,
                    "assets": [],
                },
                ccr_check_fn=lambda *a, **kw: (_ for _ in ()).throw(
                    AssertionError("CCR should not be called when repo is up to date")
                ),
            )
            self.assertFalse(report["has_targets"])
            self.assertFalse(report["has_check_errors"])
            self.assertEqual(report["results"][0]["status"], "up_to_date_repo")

    def test_check_force_current_emits_non_publishable_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root, config = self._create_temp_repo(tmpdir)
            report = pm.check_packages(root, config, force_current=True)
            self.assertTrue(report["has_targets"])
            self.assertFalse(report["has_check_errors"])
            target = report["targets"][0]
            self.assertEqual(target["id"], "qbittorrent-enhanced")
            self.assertEqual(target["version"], "5.3.2.10")
            self.assertFalse(target["publishable"])


if __name__ == "__main__":
    unittest.main()
