"""What a Python caller sees: documented, typed names, one version, and the release check."""

import importlib.util
import inspect
import os
import subprocess
import tempfile
import tomllib
import typing
import unittest
import unittest.mock
from pathlib import Path

import nanoodle
from nanoodle.cli.args import docs_dir

ROOT = Path(__file__).resolve().parents[1]


def public_callables():
    for name in nanoodle.__all__:
        value = getattr(nanoodle, name)
        if inspect.isclass(value):
            yield name, value
            for member, function in vars(value).items():
                function = getattr(function, "fget", None) or getattr(function, "__func__", function)
                if inspect.isfunction(function) and (member == "__init__" or not member.startswith("_")):
                    yield "%s.%s" % (name, member), function
        elif callable(value):
            yield name, value


class PublicApiTest(unittest.TestCase):
    def test_every_public_name_is_documented_and_typed(self):
        for name, value in public_callables():
            with self.subTest(name=name):
                if not name.endswith("__init__"):      # the class says it
                    self.assertTrue(value.__doc__)
                if inspect.isclass(value):
                    continue
                hints = typing.get_type_hints(value, localns=vars(nanoodle))
                missing = [p for p in inspect.signature(value).parameters if p != "self" and p != "cls"
                           and p not in hints]
                self.assertEqual(missing, [])
                self.assertIn("return", hints)

    def test_type_checkers_are_told(self):
        self.assertTrue((Path(nanoodle.__file__).parent / "py.typed").is_file())

    def test_the_specs_are_at_hand(self):
        for name in ("SPEC-format.md", "SPEC-engine.md", "SPEC-io.md"):
            self.assertTrue((docs_dir() / name).is_file(), name)
            self.assertIn(name, nanoodle.__doc__)


@unittest.skipUnless((ROOT / "pyproject.toml").is_file() and (ROOT / ".github").is_dir(), "needs the checkout")
class ReleaseCheckTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("check_release", ROOT / ".github/scripts/check_release.py")
        self.check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.check)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        for name, value in (("GIT_CONFIG_GLOBAL", os.devnull), ("GIT_CONFIG_NOSYSTEM", "1")):
            env = unittest.mock.patch.dict(os.environ, {name: value})
            env.start()
            self.addCleanup(env.stop)
        Path("src/nanoodle").mkdir(parents=True)
        self.git("init", "-q")
        self.write("1.0.0")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                                       text=True).strip()

    def write(self, version, dependency="Pillow", code=""):
        Path("pyproject.toml").write_text('[build-system]\nrequires = []\n[project]\nname = "nanoodle"\n'
                                          'version = "%s"\ndependencies = ["%s"]\n' % (version, dependency))
        Path("src/nanoodle/__init__.py").write_text('__version__ = "%s"\n%s' % (version, code))
        Path("CHANGELOG.md").write_text("# Changelog\n\n## %s\n" % version)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def test_shipped_changes_need_a_higher_version(self):
        for change in ({"code": "x = 1\n"}, {"dependency": "other"}):
            self.write("1.0.0", **change)
            self.commit()
            with self.assertRaisesRegex(ValueError, "without a new version"):
                self.check.check_release(self.base)
        self.write("0.9.0")
        self.commit()
        with self.assertRaisesRegex(ValueError, "must increase"):
            self.check.check_release(self.base)
        self.write("1.0.1", code="x = 1\n")
        self.commit()
        self.assertEqual(self.check.check_release(self.base), "Release nanoodle 1.0.1")

    def test_other_changes_do_not(self):
        Path("README.md").write_text("words")
        self.commit()
        self.assertIn("No changes", self.check.check_release(self.base))

    def test_the_versions_must_agree(self):
        Path("src/nanoodle/__init__.py").write_text('__version__ = "1.0.9"\n')
        with self.assertRaisesRegex(ValueError, "pyproject.toml says 1.0.0"):
            self.check.check_release("")

    def test_this_checkout_agrees_with_itself(self):
        os.chdir(ROOT)
        version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
        self.assertEqual(version, nanoodle.__version__)
        self.check.check_same_version(version)



class OldImportsTest(unittest.TestCase):
    def test_names_of_0_9_can_still_be_imported(self):
        from nanoodle import engine, workflow
        for module, names in ((workflow, "RunError GatedOutputError MediaRef topo_order display_name resolve_input_key"),
                              (engine, "CHAT_ENDPOINT IMG_ENDPOINT VIDEO_STATUS MODEL3D_DEADLINE_S DecideGateClosed")):
            for name in names.split():
                self.assertTrue(hasattr(module, name), name)


if __name__ == "__main__":
    unittest.main()
