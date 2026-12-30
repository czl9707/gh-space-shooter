"""The renderer must load where only Pillow is installed, such as in the browser."""

import subprocess
import sys

import pytest


def _run(code: str) -> None:
    subprocess.run([sys.executable, "-c", code], check=True)


def test_renderer_loads_without_network_or_cli_libraries():
    _run(
        "import sys\n"
        "for name in ('httpx', 'dotenv', 'typer', 'rich'):\n"
        "    sys.modules[name] = None\n"  # Makes any import of it fail.
        "import gh_space_shooter.animation_pipeline\n"
        "import gh_space_shooter.game\n"
        "import gh_space_shooter.output\n"
    )


def test_api_client_is_still_exported_from_the_package():
    _run(
        "from gh_space_shooter import GitHubAPIError, GitHubClient\n"
        "from gh_space_shooter import github_client\n"
        "assert GitHubClient is github_client.GitHubClient\n"
        "assert GitHubAPIError is github_client.GitHubAPIError\n"
    )


def test_unknown_package_attribute_raises():
    import gh_space_shooter

    with pytest.raises(AttributeError):
        gh_space_shooter.nope
