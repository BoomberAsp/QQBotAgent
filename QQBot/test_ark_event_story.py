from copy import deepcopy
from datetime import datetime

from lib.ark_event_story import load_schedule, plan_query, render_result
from lib.story_kb import StoryKB
from lib.story_router import make_scope, plan_ark_scope, tool_search
from lib.story_sources import StorySources
from scripts.build_story_kb import Line, Scene, Unit, build_index


AT_TEST = datetime.fromisoformat("2026-12-09T19:29:42+08:00")
QUERY = "这次活动剧情讲了什么？"
LIVE_REVISION = "fa081424d105970c695762bdf5053145"


def make_kb(tmp_path, *, new_body=True):
    def unit(event_id, text, *, revision="", historical=False):
        key = "event_revision" if historical else "event"
        return Unit(
            f"{event_id} {key}", "",
            {"episode": event_id, "work": key, "event_name_zh": event_id,
             "event_coverage": "complete", "event_revision": revision},
            [Scene(title=f"{event_id}_{i}", ord=i, lines=[Line("薇莉特", line)],
                   locator=f"{event_id} / 关卡{i + 1}")
             for i, line in enumerate(text)],
        )

    units = [
        unit("BranchH118", ("诺可琳在沙滩音乐祭演出。", "灰姑娘的话题让两位姐妹生气。")),
    ]
    if new_body:
        units.extend([
            unit("BranchH198", ("薇莉特登场。", "城内调查有了转折。", "最后取得新证据。"), revision=LIVE_REVISION),
            unit("BranchH198", ("历史版本的第一幕。", "历史版本的结尾。"), revision="b" * 32, historical=True),
        ])
    path = tmp_path / "story_gd.db"
    build_index(units, {}, str(path), source_note="gamedata:test")
    return StoryKB(str(path))


def test_original_group_question_and_reworded_tool_call_keep_event(tmp_path, monkeypatch):
    kb = make_kb(tmp_path)
    monkeypatch.setattr("lib.story_kb.get_story_kb", lambda: kb)
    base = make_scope("assistant", "group:fixture")
    scope = plan_ark_scope(base, QUERY, now=AT_TEST)
    assert scope.ark_event_plan.event_id == "BranchH198"
    answer = tool_search(QUERY, 6, scope)
    assert "伪装正义的利刃" in answer
    assert "薇莉特登场" in answer and "最后取得新证据" in answer
    assert "灰姑娘" not in answer and "历史版本" not in answer
    short = tool_search("灰姑娘", 4, scope)
    assert "伪装正义的利刃" in short
    assert "未找到能支持该细节" in short


def test_named_event_and_group_topic_followup(tmp_path):
    kb = make_kb(tmp_path)
    plan = plan_query("樱境联动那次讲了什么？", now=AT_TEST)
    assert plan.event_id == "BranchH118"
    assert "诺可琳" in render_result(plan, kb)
    plan = plan_query("后来呢？", anchor="樱境联动那次剧情", now=AT_TEST)
    assert plan.event_id == "BranchH118" and plan.mode == "ending"
    assert "灰姑娘" in render_result(plan, kb)
    plan = plan_query("后来呢？", anchor=QUERY, anchor_at=AT_TEST,
                      now=datetime.fromisoformat("2026-12-11T19:29:42+08:00"))
    assert plan.event_id == "BranchH198" and plan.mode == "ending"
    assert "最后取得新证据" in render_result(plan, kb)
    assert plan_query("最近上线的活动剧情讲了什么？", anchor="樱境联动的剧情", now=AT_TEST).event_id == "BranchH198"


def test_unconfirmed_schedule_and_channel():
    assert plan_query(QUERY, now=datetime.fromisoformat("2026-12-08T19:29:42+08:00")).status == "schedule_gap"
    assert plan_query(QUERY, now=datetime.fromisoformat("2026-12-11T19:29:42+08:00")).status == "schedule_gap"
    assert plan_query("Steam 这次活动剧情讲了什么？", now=AT_TEST).status == "schedule_gap"
    assert plan_query("伪装正义的利刃上线时间？", now=AT_TEST).date == "2026-12-09"
    assert plan_query("艾乐莱思的身世是什么？", now=AT_TEST) is None


def test_concurrent_same_day_events_with_coarse_times_are_ambiguous():
    schedule = deepcopy(load_schedule())
    run = deepcopy(schedule["events"]["BranchH198"]["runs"][0])
    run["available_after"] = "2026-12-09T17:30:00+08:00"
    schedule["events"]["Other"] = {"name": "另一个活动", "runs": [run]}
    plan = plan_query(QUERY, now=AT_TEST, schedule=schedule)
    assert plan.status == "ambiguous"
    assert set(plan.candidates) == {"伪装正义的利刃", "另一个活动"}


def test_missing_text_uses_only_announcement_if_supplied(tmp_path):
    kb = make_kb(tmp_path, new_body=False)
    schedule = deepcopy(load_schedule())
    schedule["events"]["BranchH198"]["runs"][0]["synopsis"] = "公告公开的活动梗概。"
    plan = plan_query(QUERY, now=AT_TEST, schedule=schedule)
    answer = render_result(plan, StorySources([("gamedata", kb.db_path)]))
    assert "尚未覆盖该活动正文" in answer and "公告公开的活动梗概" in answer
    assert "诺可琳" not in answer


def test_archived_revision_is_explicit_and_does_not_pollute_default_search(tmp_path):
    kb = make_kb(tmp_path)
    hits, coverage = kb.event_evidence("BranchH198", "", overview=True, edition_sensitive=True)
    assert not hits and coverage == "revision_unknown"
    hits, coverage = kb.event_evidence("BranchH198", "", overview=True, revision="b" * 32)
    assert coverage == "complete"
    assert all(hit.work == "event_revision" for hit in hits)
    assert all(hit.work != "event_revision" for hit in kb.search("历史版本"))
