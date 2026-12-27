"""The table of picture settings that the catalog leaves out (image_options.py): what the shared cases cannot show.
Twin of nanoodle-js tests/picture-settings.test.mjs."""

import json
import unittest
from pathlib import Path

import nanoodle
from nanoodle.image_options import fit_options, option_cost, row_options, suits_step

TABLE = json.loads(Path(nanoodle.__file__).with_name("page_assets").joinpath("image-settings.json").read_text("utf-8"))
MODELS = [model for models in TABLE["settings"].values() for model in models.split(" ")]


class PictureSettingsTest(unittest.TestCase):
    def test_every_row_can_be_read(self):
        self.assertEqual(len(set(MODELS)), len(MODELS), "a model is in one row only")
        for model in MODELS:
            options = row_options({"id": model})
            for name, option in options.items():
                with self.subTest(model=model, setting=name):
                    values, usual = [choice["value"] for choice in option.get("options") or ()], option["default"]
                    self.assertRegex(option["label"], r"^[A-Z][^_]*\Z")
                    if values:
                        self.assertGreater(len(set(values)), 1)
                        self.assertTrue(values[0] == "" if usual is None else usual in values)
                    elif option["type"] == "boolean":
                        self.assertIsInstance(usual, bool)
                    elif option["type"] != "text":
                        self.assertLess(option["min"], option["max"])
                        self.assertTrue(usual is None or option["min"] <= usual <= option["max"])
                    for on, wanted in (option["showWhen"] or {}).items():
                        self.assertTrue(on == "size" or (wanted and on in options))
                    for value in option.get("cost") or ():
                        self.assertIn(value, values or ["true"])

    def test_a_step_uses_the_settings_for_its_kind(self):
        drawn, searched = row_options({"id": "ideogram/v4.6"}), row_options({"id": "luma/agent/uni-1/v1"})
        settings = drawn["edit_precision"], drawn["quality"], searched["enable_web_search"]
        self.assertEqual([[suits_step(option, ntype) for option in settings] for ntype in ("image", "edit", "inpaint")],
                         [[False, True, True], [True, True, False], [True, True, False]])

    def test_a_saved_value_goes_to_another_model_in_its_own_type(self):
        whole = {"type": "integer", "min": 1, "max": 4}
        for value, option, sent in ((2.5, whole, None), ("3", whole, 3), (5, whole, None), ("", whole, None),
                                    (2.5, {**whole, "type": "number"}, 2.5), (2, {"options": [{"value": "2"}]}, "2"),
                                    ("2", {"options": [{"value": "2"}], "numeric": True}, 2), (True, {"type": "boolean"}, True)):
            with self.subTest(value=value, option=option):
                self.assertEqual(fit_options({"f": value}, {"f": option}, ""), {} if sent is None else {"f": sent})

    def test_what_a_setting_costs(self):
        def cost(model, **opts):
            found = option_cost(model, opts)
            return found["times"], found["plus"], found["more"]
        self.assertEqual(cost("flux-kontext"), (1, 0, False))
        self.assertEqual(cost("ideogram/vector", quality="high", vector_operation="generate"), (1.25, 0, True))
        self.assertEqual([cost("ideogram/v4.6", quality=quality)[2] for quality in ("low", "medium", "high")],
                         [False, False, True])
        self.assertEqual(cost("midjourney/text-to-image", hd="on"), (1, 0, False))      # only true is on


if __name__ == "__main__":
    unittest.main()
