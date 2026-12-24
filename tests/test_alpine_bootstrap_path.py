"""Regression for Alpine administrative tool paths in every script variant."""
from pathlib import Path

from test_community_scripts import emit

ROOT = Path(__file__).parents[1]
PATH_LINE = 'export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"'


def test_installer_sets_complete_path_before_core_bootstrap(tmp_path: Path) -> None:
    personal = (ROOT / "install/hammerhead-karoo-mcp-install.sh").read_text()
    rendered = (emit(tmp_path) / "install/hammerhead-karoo-mcp-install.sh").read_text()
    for script in (personal, rendered):
        assert script.index(PATH_LINE) < script.index('source /dev/stdin <<<"$FUNCTIONS_FILE_PATH"')
        assert script.index(PATH_LINE) < script.index("setting_up_container")
        assert script.index(PATH_LINE) < script.index("update_os")


def test_updater_sets_complete_path_before_core_bootstrap(tmp_path: Path) -> None:
    personal = (ROOT / "ct/hammerhead-karoo-mcp.sh").read_text()
    rendered = (emit(tmp_path) / "ct/hammerhead-karoo-mcp.sh").read_text()
    for script in (personal, rendered):
        assert script.index(PATH_LINE) < script.index('source "$_cs_boot"')
        assert script.index(PATH_LINE) < script.index("update_alpine()")
