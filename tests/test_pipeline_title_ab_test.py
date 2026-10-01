from datetime import datetime
import json

import pytest

from app.config import DEFAULT_SETTINGS
from app import gui
from app import pipeline_runner as pr
from app import upload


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


def prepare_titles(titles, *, template="{candidate_title}", limit=100, tags="", context=None,
                   series_title="", series_episode="", episode_label="", series_prefix="", **metadata):
    return pr._prepare_upload_ab_test_titles(
        {"titles": titles, **metadata}, template, context or {}, limit, tags,
        series_title, series_episode, episode_label, series_prefix,
    )


def test_ab_titles_apply_template_and_append_only_fitting_allowed_tags():
    assert prepare_titles(["一", "二", "三"], template="标题 {candidate_title}", limit=12,
                          tags="#标签 #日本語 #赤陽の勧めるノベル #太长的标签放不下") == [
        "标题 一 #标签", "标题 二 #标签", "标题 三 #标签",
    ]


def test_ab_titles_apply_length_limit_to_each_candidate():
    assert prepare_titles(["一甲乙丙丁", "二甲乙丙丁", "三甲乙丙丁"], limit=4) == [
        "一甲乙丙", "二甲乙丙", "三甲乙丙",
    ]


def test_ab_titles_replace_candidate_and_short_title_without_mutating_context():
    context = {"candidate_title": "旧标题", "short_title": "旧标题", "author": "作者"}
    assert prepare_titles(["一", "二", "三", "四"], template="{author} {short_title}", context=context) == [
        "作者 一", "作者 二", "作者 三",
    ]
    assert context == {"candidate_title": "旧标题", "short_title": "旧标题", "author": "作者"}


@pytest.mark.parametrize("titles", [None, "一二三", [], ["一", "二"]])
def test_ab_titles_require_three_candidates(titles):
    with pytest.raises(RuntimeError, match="A/B.*3"):
        prepare_titles(titles)


@pytest.mark.parametrize("titles", [["一", " ", "三"], ["一", None, "三"], ["一", 3, "三"]])
def test_ab_titles_reject_empty_or_malformed_candidates_before_tags_hide_them(titles):
    with pytest.raises(RuntimeError, match="A/B"):
        prepare_titles(titles, tags="#标签", series_prefix="系列｜上篇｜")


@pytest.mark.parametrize("titles, template, limit", [
    (["一", "二", "三"], "固定", 100),
    (["同甲", "同乙", "同丙"], "{candidate_title}", 1),
    (["一 #日本語", "一", "三"], "{candidate_title}", 100),
])
def test_ab_titles_reject_duplicates_after_processing(titles, template, limit):
    with pytest.raises(RuntimeError, match="A/B.*重复"):
        prepare_titles(titles, template=template, limit=limit)


def test_ab_titles_reject_empty_final_results_after_disallowed_tag_removal():
    with pytest.raises(RuntimeError, match="A/B"):
        prepare_titles(["#日本語", "二", "三"])


def test_ab_titles_keep_manual_series_prefix_for_a_template_using_short_title():
    assert prepare_titles(["旧系列｜上篇｜一", "二", "三"],
                          template="{short_title}", series_title="新系列", series_episode="2",
                          episode_label="第2话", series_prefix="新系列｜第2话") == [
        "新系列｜第2话｜一", "新系列｜第2话｜二", "新系列｜第2话｜三",
    ]


def test_ab_titles_keep_automatic_series_prefix():
    assert prepare_titles(["旧系列｜上篇｜一", "二", "三"], series_prefix="新系列｜下篇｜") == [
        "新系列｜下篇｜一", "新系列｜下篇｜二", "新系列｜下篇｜三",
    ]


def test_ab_titles_reject_automatic_series_title_that_hides_all_candidates():
    with pytest.raises(RuntimeError, match="A/B.*重复"):
        prepare_titles(["一", "二", "三"], series_prefix="系列｜上篇｜",
                       series_upload_include_ai_title=False, series_display_title="系列上篇")


def test_ab_titles_reject_internal_source_copy():
    with pytest.raises(RuntimeError, match="A/B"):
        prepare_titles(["标题：内部任务", "二", "三"])


@pytest.fixture
def upload_stage(monkeypatch, tmp_path):
    settings = dict(DEFAULT_SETTINGS)
    settings.update({"youtube_ab_test_enabled": True, "youtube_tags": "", "youtube_title_max_chars": 100})
    monkeypatch.setattr(pr.config, "_data", settings)
    profile = {"name": "测试频道", "chrome_profile": "Default", "title_template": "模板 {candidate_title}"}
    monkeypatch.setattr(pr, "_selected_upload_profiles", lambda _override: [profile])
    # This dependency check may install packages; the browser upload is external.
    monkeypatch.setattr(pr, "_ensure_upload_dependencies", lambda _log: None)
    calls = []

    def browser_upload(video, title, **kwargs):
        calls.append({"video": video, "title": title, **kwargs})
        return "abcdefghijk"

    monkeypatch.setattr(upload, "upload_to_youtube", browser_upload)
    metadata = {"titles": ["一", "二", "三"], "generated_tags": "#标签"}

    def run(**kwargs):
        return pr.stage_upload(tmp_path / "video.mp4", "原作", None, tmp_path, metadata, force=True, **kwargs)

    return run, calls, settings, metadata, profile, tmp_path


def test_upload_enabled_submits_first_three_final_titles_without_random_selection(upload_stage):
    run, calls, settings, metadata, _profile, job_dir = upload_stage
    metadata["titles"].append("四")
    settings["marketing_title_count"] = 5
    assert run() == "https://www.youtube.com/watch?v=abcdefghijk"
    assert calls[0]["title"] == "模板 一 #标签"
    assert calls[0]["ab_test_titles"] == ["模板 一 #标签", "模板 二 #标签", "模板 三 #标签"]
    assert not (job_dir / "upload_title_selection.json").exists()
    assert json.loads((job_dir / "upload_result.json").read_text(encoding="utf-8"))["title"] == "模板 一 #标签"


@pytest.mark.parametrize("titles, template", [
    (["一", "二"], "{candidate_title}"),
    (["一", "二", "三"], "固定"),
    (["一", "", "三"], "{candidate_title}"),
    (["标题：内部任务", "二", "三"], "{candidate_title}"),
])
def test_invalid_ab_titles_fail_before_browser_upload(upload_stage, titles, template):
    run, calls, _settings, metadata, profile, _job_dir = upload_stage
    metadata["titles"] = titles
    profile["title_template"] = template
    with pytest.raises(RuntimeError, match="A/B"):
        run()
    assert calls == []


def test_disabled_upload_keeps_persistent_random_single_title(upload_stage, monkeypatch):
    run, calls, settings, _metadata, _profile, job_dir = upload_stage
    settings["youtube_ab_test_enabled"] = False
    monkeypatch.setattr(pr.secrets, "choice", lambda candidates: candidates[1])
    run()
    monkeypatch.setattr(pr.secrets, "choice", lambda _candidates: pytest.fail("retry chose a new title"))
    run()
    assert [call["title"] for call in calls] == ["模板 二 #标签", "模板 二 #标签"]
    assert all(not call.get("ab_test_titles") for call in calls)
    assert (job_dir / "upload_title_selection.json").exists()


def test_scheduled_short_override_remains_exact_single_title(upload_stage):
    run, calls, _settings, _metadata, _profile, _job_dir = upload_stage
    run(upload_title_override="已发布主片标题 #原标签", upload_result_filename="short_upload_result.json")
    assert calls[0]["title"] == "已发布主片标题 #原标签"
    assert not calls[0].get("ab_test_titles")


def test_short_override_accepts_metadata_used_by_enabled_main_ab_test(upload_stage):
    run, calls, settings, metadata, _profile, job_dir = upload_stage
    settings["marketing_title_count"] = 5
    metadata["titles"].append("四")
    run()
    main_title = calls[0]["title"]
    run(upload_title_override=main_title, upload_result_filename="short_upload_result.json")
    assert calls[1]["title"] == "模板 一 #标签"
    assert not calls[1].get("ab_test_titles")
    assert json.loads((job_dir / "short_upload_result.json").read_text(encoding="utf-8"))["title"] == main_title
