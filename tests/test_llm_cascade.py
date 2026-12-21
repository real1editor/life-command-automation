import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import llm_cascade


class LlmCascadeModelTests(unittest.TestCase):
    def test_default_cascade_starts_with_current_gemini_flash_lite(self):
        self.assertEqual(llm_cascade.DEFAULT_MODEL_CASCADE[0], ("google", "gemini-3.5-flash-lite"))
        models = [model for _, model in llm_cascade.DEFAULT_MODEL_CASCADE]
        self.assertFalse(any(("gemini-2" + ".5") in model for model in models), models)
        self.assertGreaterEqual(len(models), 2)

    def test_no_retired_2_5_models_in_cascade_entries(self):
        for provider, model in llm_cascade.DEFAULT_MODEL_CASCADE:
            self.assertNotIn("gemini-2" + ".5", model, provider)


if __name__ == "__main__":
    unittest.main()
