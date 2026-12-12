import unittest
from unittest.mock import patch

from qxbot import ensure_dependencies


class DependencyBootstrapTests(unittest.TestCase):
    def test_installs_requirements_when_a_dependency_is_missing(self) -> None:
        with (
            patch(
                "qxbot.importlib.util.find_spec",
                side_effect=[None, True, True, True, True, True, True, True],
            ),
            patch("qxbot.subprocess.run") as run,
        ):
            ensure_dependencies()

        command = run.call_args.args[0]
        self.assertIn("-m", command)
        self.assertIn("pip", command)
        self.assertIn("-r", command)
        self.assertTrue(command[-1].endswith("requirements.txt"))
        run.assert_called_once_with(command, check=True)

    def test_skips_install_when_all_dependencies_are_available(self) -> None:
        with (
            patch("qxbot.importlib.util.find_spec", return_value=True),
            patch("qxbot.subprocess.run") as run,
        ):
            ensure_dependencies()

        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
