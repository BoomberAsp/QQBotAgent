import pytest

from lib.hsr_policy import plan_query
from lib.hsr_retrieval_plan import retrieval_prompt


def test_compound_scene_plan_with_local_and_authorized_online_tools():
    plan = plan_query('终末命途是什么？为什么这次剧情最后的反派会是开拓者的形象？')
    prompt = retrieval_prompt(plan, 'nousson', {'story_search', 'search_web', 'web_fetch'})
    assert '分别处理各个子问' in prompt
    assert 'position 参数' in prompt and '未知任务名可以省略' in prompt
    assert '时间戳' in prompt
    assert '本地证据仍缺时' in prompt
    assert 'web_fetch' in prompt
    assert 'find_image_source' not in prompt


@pytest.mark.parametrize(('question', 'step'), [
    ('流萤在匹诺康尼死了多少次？', '分别核对预告、实际发生'),
    ('不死途是老大吗？', '“前任”“现任”'),
    ('来古士声称他是赞达尔的分身', '本人原话及独立旁证'),
    ('说说啊哈和阿基维利的关系', '沿别名和称号'),
])
def test_plan_granularity(question, step):
    prompt = retrieval_prompt(plan_query(question), 'nousson', {'story_search'})
    assert step in prompt
    assert 'search_web' not in prompt


@pytest.mark.parametrize('question', [
    '终末命途是什么？',
    '卡芙卡的道别语音原文',
    '卡芙卡怎么配队？',
    '他后来为什么这么做？',
    '帮我续写一个终末主线结局',
    '你好',
])
def test_simple_unresolved_and_non_story_turns_do_not_get_a_plan(question):
    assert not retrieval_prompt(plan_query(question), 'nousson', {'story_search', 'search_web'})


def test_plan_respects_persona_and_current_tool_schemas():
    plan = plan_query('为什么这次终末剧情最后的反派会是开拓者的形象？')
    assert not retrieval_prompt(plan, 'herta', {'story_search', 'find_image_source'})
    assert not retrieval_prompt(plan, 'nous', {'story_search', 'find_image_source'})
    assert not retrieval_prompt(plan, 'nousson', {'search_web', 'find_image_source'})
    prompt = retrieval_prompt(plan, 'nousson', {'story_search', 'find_image_source'})
    assert '本轮已授权的截图' in prompt
    assert 'search_web' not in prompt
    assert 'web_fetch' not in prompt
