from datetime import datetime

from app.config import DEFAULT_SETTINGS
from app import gui


def test_default_settings_disable_youtube_title_ab_test():
    assert DEFAULT_SETTINGS["youtube_ab_test_enabled"] is False


def test_schedule_choice_carries_ab_test_enabled():
    selected = {
        "values": [datetime(2030, 1, 2, 18, 0)],
        "configuration_name": "channel configuration",
        "profile_name": "main channel",
        "channel_account": "Default",
        "job_ids": ["job-1"],
        "primary_page": "main",
        "publish_together": False,
        "short_offset": -5,
        "ab_test_enabled": True,
    }

    assert gui.make_schedule_choice(selected)[-1] is True
    selected["ab_test_enabled"] = False
    assert gui.make_schedule_choice(selected)[-1] is False


def test_enabled_ab_test_confirmation_names_title_and_three_candidates():
    assert gui.ab_test_confirmation_line(True) == "标题 A/B 测试：开启（提交 3 个候选标题）\n"
    assert gui.ab_test_confirmation_line(False) == ""
