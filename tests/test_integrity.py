from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_version_consistency():
    import relay

    meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    assert "version: " + relay.__version__ in meta
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [" + relay.__version__ + "]" in changelog


def test_config_has_no_model_selection():
    import json

    conf = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert set(conf) == {"enable", "day_reset_hour", "quota_guard"}


def test_metadata_name_and_views():
    meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    assert "name: astrbot_plugin_astr_relay" in meta
    assert "display_name: astr接力" in meta
    assert "target: plugin_page" in meta


def test_panel_page_exists_and_has_both_themes():
    page = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    assert "prefers-color-scheme: dark" in page
    assert "prefers-reduced-motion" in page
    assert "apiPost" not in page
