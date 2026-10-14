from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_profile_context_menu_uses_tk_menu_label_option():
    source = (ROOT / "app" / "gui.py").read_text(encoding="utf-8")

    assert 'profile_menu.add_command(label="导出完整个人配置…"' in source
    assert 'profile_menu.add_command(label="导入个人配置…"' in source
