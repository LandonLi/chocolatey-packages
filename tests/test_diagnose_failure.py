import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import diagnose_failure as df  # noqa: E402


class TestSecretRedaction(unittest.TestCase):
    def test_redacts_google_aq_and_aiza_keys(self) -> None:
        aq_key = "AQ." + "A" * 50
        aiza_key = "AIza" + "B" * 35
        sample = f"key1={aq_key} and raw {aq_key} and {aiza_key}"
        redacted = df.redact_secrets(sample)
        self.assertNotIn(aq_key, redacted)
        self.assertNotIn(aiza_key, redacted)
        self.assertIn("[REDACTED_API_KEY]", redacted)

    def test_does_not_redact_short_aq_tokens(self) -> None:
        text = "Version AQ.1.0 completed normally."
        self.assertEqual(df.redact_secrets(text), text)


if __name__ == "__main__":
    unittest.main()
