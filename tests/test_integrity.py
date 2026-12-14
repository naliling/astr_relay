import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_version_consistency():
    import relay

    meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    assert "version: " + relay.__version__ in meta
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [" + relay.__version__ + "]" in changelog
    assert relay.__version__ == "1.1.2"


def test_config_has_four_modes_and_no_model_selection():
    conf = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert set(conf) == {
        "enable", "day_reset_hour", "quota_guard",
        "rotate_mode", "rotate_count", "rotate_tokens", "rotate_minutes", "rotate_days",
    }
    assert conf["rotate_mode"]["default"] == "count"
    assert set(conf["rotate_mode"]["options"]) == {"count", "tokens", "time", "day"}
    assert conf["rotate_count"]["default"] == 25


def test_metadata_name_and_description():
    meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    assert "name: astrbot_plugin_astr_relay" in meta
    assert "display_name: astr接力" in meta
    assert "target: plugin_page" in meta
    assert "回退对话模型的第一个" in meta


def test_readme_has_feedback_and_contributing():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "问题反馈与贡献" in readme
    assert "github.com/naliling/astr_relay/issues" in readme
    assert "回退对话模型的第一个" in readme
    assert "rotate_mode" in readme


def test_panel_page_exists_with_profiles_section_and_themes():
    page = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    assert "prefers-color-scheme: dark" in page
    assert "prefers-reduced-motion" in page
    assert "apiPost" not in page
    assert "配置文件" in page and "profiles" in page


def test_panel_has_three_second_intro_and_csv_button():
    page = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    assert "INTRO_MS = 3000" in page
    assert "animation:introBar 3s" in page
    assert "导出 CSV" in page
    assert "bridge.download(\"export\"" in page
    assert "导出 JSON" not in page
    assert "data:image/jpeg;base64," in page
    assert "__LOGO_DATA_URI__" not in page


def test_logo_png_is_real_png():
    logo = (ROOT / "logo.png").read_bytes()
    assert logo[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(logo) > 1000


def test_metadata_mentions_csv_and_intro():
    meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    assert "导出 CSV" in meta
    assert "3 秒开屏动画" in meta
