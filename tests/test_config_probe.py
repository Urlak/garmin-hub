"""Offline tests for config loading and SDK capability introspection."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from garmin_hub.config import load_settings, require_garmin_api_key
from garmin_hub.probe import _summarize_shape, list_sdk_capabilities


class TestConfigAndProbe(unittest.TestCase):
    def test_load_settings_defaults_and_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "GARMIN_API_KEY=test-key-from-file\nSYNC_INTERVAL_MINUTES=30\nDATA_DIR=custom_data\nLLM_LANGUAGE=ru\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                settings = load_settings(env_file=env_path)
                self.assertEqual(settings.garmin_api_key, "test-key-from-file")
                self.assertEqual(settings.sync_interval_minutes, 30)
                self.assertEqual(settings.data_dir, Path("custom_data"))
                self.assertEqual(settings.llm_provider, "none")
                self.assertEqual(settings.llm_language, "ru")

        with mock.patch.dict(os.environ, {"SYNC_INTERVAL_MINUTES": "15"}, clear=True):
            settings = load_settings(env_file=Path("/nonexistent/.env"))
            self.assertEqual(settings.garmin_api_key, "")
            self.assertEqual(settings.sync_interval_minutes, 15)
            self.assertEqual(settings.data_dir, Path("./data"))
            self.assertEqual(settings.llm_language, "en")
            self.assertIsNone(settings.user_gender)
            self.assertIsNone(settings.user_birth_year)
            self.assertIsNone(settings.user_height_cm)

        with mock.patch.dict(
            os.environ,
            {"USER_GENDER": "Female", "USER_BIRTH_YEAR": "1990", "USER_HEIGHT_CM": "178.5"},
            clear=True,
        ):
            settings = load_settings(env_file=Path("/nonexistent/.env"))
            self.assertEqual(settings.user_gender, "female")
            self.assertEqual(settings.user_birth_year, 1990)
            self.assertEqual(settings.user_height_cm, 178.5)

        for bad_env in (
            {"USER_GENDER": "other"},
            {"USER_BIRTH_YEAR": "1800"},
            {"USER_BIRTH_YEAR": "2999"},
            {"USER_BIRTH_YEAR": "abc"},
            {"USER_HEIGHT_CM": "300"},
            {"USER_HEIGHT_CM": "tall"},
        ):
            with mock.patch.dict(os.environ, bad_env, clear=True):
                with self.assertRaises(ValueError):
                    load_settings(env_file=Path("/nonexistent/.env"))

    def test_require_garmin_api_key_raises_when_missing(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            settings = load_settings(env_file=Path("/nonexistent/.env"))
            with self.assertRaises(ValueError) as ctx:
                require_garmin_api_key(settings)
            self.assertIn("GARMIN_API_KEY", str(ctx.exception))

    def test_env_template_loads_cleanly_with_defaults(self) -> None:
        template_path = Path(__file__).resolve().parents[1] / ".env.template"
        with mock.patch.dict(os.environ, {}, clear=True):
            settings = load_settings(env_file=template_path)
            self.assertEqual(settings.garmin_api_key, "")
            self.assertEqual(settings.garmin_api_key_expires_at, "")
            self.assertEqual(settings.mcp_api_key, "")
            self.assertEqual(settings.data_dir, Path("./data"))
            self.assertEqual(settings.sync_interval_minutes, 60)
            self.assertEqual(settings.llm_provider, "none")
            self.assertEqual(settings.llm_model, "")
            self.assertEqual(settings.llm_api_key, "")
            self.assertEqual(settings.llm_base_url, "")
            self.assertEqual(settings.llm_language, "en")
            self.assertIsNone(settings.user_gender)
            self.assertIsNone(settings.user_birth_year)
            self.assertIsNone(settings.user_height_cm)

    def test_list_sdk_capabilities_offline(self) -> None:
        caps = list_sdk_capabilities()
        self.assertIn("garmin_sdk", caps)
        self.assertIn("mcp_sdk", caps)
        self.assertTrue(caps["garmin_sdk"]["installed"], "garmin-connect-personal-api-python should be installed")
        self.assertIsNotNone(caps["garmin_sdk"]["module"])
        self.assertTrue(caps["garmin_sdk"]["classes"], "Expected exported classes in Garmin SDK")
        self.assertTrue(caps["mcp_sdk"]["installed"], "mcp should be installed")
        self.assertIsNotNone(caps["mcp_sdk"]["server_class"], "Expected MCPServer/FastMCP in mcp SDK")
        self.assertTrue(caps["mcp_sdk"]["has_streamable_http_app"], "Expected streamable_http_app support")

    def test_summarize_shape_omits_values(self) -> None:
        shape = _summarize_shape({"heart_rate": 52, "secret_note": "PRIVATE"})
        self.assertEqual(shape["type"], "dict")
        self.assertEqual(shape["keys"], ["heart_rate", "secret_note"])
        self.assertNotIn("PRIVATE", repr(shape))
        self.assertNotIn("52", repr(shape))


if __name__ == "__main__":
    unittest.main()
