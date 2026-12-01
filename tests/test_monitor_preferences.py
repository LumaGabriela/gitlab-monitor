"""O monitor_preferences: validação, primeira pintura, leitura e gravação do arquivo."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import monitor_gitlab
import monitor_preferences


class PreferencesFileTests(unittest.TestCase):
    """Carga, gravação e arquivo posto de lado."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.file = self.dir / "preferences.json"
        patcher = patch.object(monitor_preferences, "PREFERENCES_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_missing_file_loads_empty(self):
        self.assertEqual(monitor_preferences.load_preferences(),
                         {"version": 1, "preferences": {}})

    def test_store_then_load_round_trip(self):
        doc = {"version": 1, "preferences": {"theme": "dark", "rowRules": [{"id": "a"}]}}
        monitor_preferences.store_preferences(doc)
        self.assertEqual(monitor_preferences.load_preferences(), doc)

    def test_unknown_keys_are_dropped(self):
        stored = monitor_preferences.store_preferences(
            {"version": 1, "preferences": {"token": "x", "theme": "dark"}})
        self.assertEqual(stored["preferences"], {"theme": "dark"})

    def test_first_paint_value_outside_the_list_is_dropped(self):
        stored = monitor_preferences.store_preferences(
            {"version": 1, "preferences": {"theme": "\"><script>", "language": "fr"}})
        self.assertEqual(stored["preferences"], {})

    def test_corrupt_file_is_moved_aside_not_overwritten(self):
        self.file.write_text("{quebrado", encoding="utf-8")
        with patch.object(monitor_preferences, "log") as log:
            self.assertEqual(monitor_preferences.load_preferences()["preferences"], {})
        self.assertFalse(self.file.exists())
        aside = list(self.dir.glob("preferences.corrupt-*.json"))
        self.assertEqual(len(aside), 1)
        self.assertEqual(aside[0].read_text(encoding="utf-8"), "{quebrado")
        self.assertIn(aside[0].name, log.call_args.args[0])

    def test_non_utf8_file_is_moved_aside(self):
        self.file.write_bytes(b"\xff\xfe")
        with patch.object(monitor_preferences, "log"):
            self.assertEqual(monitor_preferences.load_preferences(),
                             {"version": 1, "preferences": {}})
        self.assertFalse(self.file.exists())
        aside = list(self.dir.glob("preferences.corrupt-*.json"))
        self.assertEqual(len(aside), 1)
        self.assertEqual(aside[0].read_bytes(), b"\xff\xfe")

    def test_deeply_nested_file_is_moved_aside(self):
        self.file.write_text("[" * 100000, encoding="utf-8")
        with patch.object(monitor_preferences, "log"):
            self.assertEqual(monitor_preferences.load_preferences(),
                             {"version": 1, "preferences": {}})
        self.assertFalse(self.file.exists())
        self.assertEqual(len(list(self.dir.glob("preferences.corrupt-*.json"))), 1)

    def test_file_with_nan_or_infinity_is_moved_aside(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            self.file.write_text(
                '{"version": 1, "preferences": {"rowRules": [%s]}}' % literal,
                encoding="utf-8")
            with patch.object(monitor_preferences, "log"):
                self.assertEqual(monitor_preferences.load_preferences()["preferences"], {})
            self.assertFalse(self.file.exists())
        self.assertEqual(len(list(self.dir.glob("preferences.corrupt-*.json"))), 3)

    def test_store_rejects_non_finite_numbers(self):
        with self.assertRaises(ValueError):
            monitor_preferences.store_preferences(
                {"version": 1, "preferences": {"rowRules": [float("nan")]}})
        self.assertFalse(self.file.exists())

    def test_future_version_is_moved_aside(self):
        self.file.write_text('{"version": 2, "preferences": {}}', encoding="utf-8")
        with patch.object(monitor_preferences, "log"):
            monitor_preferences.load_preferences()
        self.assertEqual(len(list(self.dir.glob("preferences.corrupt-*.json"))), 1)

    def test_aside_name_never_overwrites_an_earlier_one(self):
        with patch.object(monitor_preferences, "log"):
            for _ in range(2):
                self.file.write_text("{quebrado", encoding="utf-8")
                monitor_preferences.load_preferences()
        self.assertEqual(len(list(self.dir.glob("preferences.corrupt-*.json"))), 2)

    def test_store_rejects_wrong_version_and_non_object(self):
        for bad in ({"version": 2, "preferences": {}}, {"version": 1, "preferences": []}, []):
            with self.assertRaises(ValueError):
                monitor_preferences.store_preferences(bad)


class FirstPaintTests(unittest.TestCase):
    def test_first_paint_attributes_are_written_on_html(self):
        html = b'<!doctype html>\n<html lang="pt-BR">\n<head></head></html>'
        out = monitor_preferences.inject_first_paint(html, {"theme": "dark", "language": "en",
                                                "textSize": "lg", "density": "compact"})
        self.assertIn(b'<html lang="en" data-theme-choice="dark" data-language="en" '
                      b'data-text-size="lg" data-density="compact">', out)

    def test_first_paint_without_preferences_keeps_html(self):
        html = b'<html lang="pt-BR"><head></head></html>'
        self.assertEqual(monitor_preferences.inject_first_paint(html, {}), html)

    def test_first_paint_ignores_values_outside_the_list(self):
        out = monitor_preferences.inject_first_paint(b'<html lang="pt-BR"></html>', {"theme": '"><script>'})
        self.assertNotIn(b"script", out)


class PreferredTargetsTests(unittest.TestCase):
    def test_preferred_targets_cai_no_padrao_em_valor_invalido(self):
        for raw in ({"monitoredProjects": "g/p"}, {"monitoredProjects": [1]},
                    {"monitoredProjects": ["../x"]}, {"monitoredProjects": []},
                    {"monitoredProjects": ["g%2Fp", "a\nb"]},
                    {"monitoredProjects": ["g%2Fp", ""]}):
            with self.subTest(raw=raw):
                self.assertEqual(monitor_preferences.preferred_targets(raw)[0], [])
        for raw in ({"interval": "x"}, {"interval": 0}, {"interval": -3},
                    {"interval": float("inf")}, {"interval": 10**400}, {}):
            with self.subTest(raw=raw):
                self.assertEqual(monitor_preferences.preferred_targets(raw)[1], 15)

    def test_preferred_targets_le_a_lista_valida(self):
        self.assertEqual(monitor_preferences.preferred_targets(
            {"monitoredProjects": ["g%2Fp"], "interval": 7}), (["g%2Fp"], 7.0))

    def test_preferred_targets_recusa_lista_acima_do_teto(self):
        raw = {"monitoredProjects": [f"g%2Fp{n}" for n in range(monitor_gitlab.MAX_TARGETS + 1)]}
        self.assertEqual(monitor_preferences.preferred_targets(raw)[0], [])

    def test_preferred_targets_aceita_grupo_e_projeto_canonicos(self):
        raw = {"monitoredProjects": ["groups/g", "groups/a%2Fb", "g%2Fp", "12"]}
        self.assertEqual(monitor_preferences.preferred_targets(raw)[0],
                         ["groups/g", "groups/a%2Fb", "g%2Fp", "12"])


if __name__ == "__main__":
    unittest.main()
