"""Prepare an evidence plan for complex HSR questions before the tool loop."""
import re


_QUESTION = re.compile(r'是什么|是什么意思|是谁|为什么|为何|怎么|哪些|什么关系|多少|几次|吗$|呢$|讲讲|解释|介绍')
_COUNTS_OR_ORDER = re.compile(r'多少次|几次|第[几一二三四五六七八九十\d]+次|先后顺序|先.{1,14}还是先')
_IDENTITY_OR_ROLE = re.compile(r'首领|老大|曾任|现任|分身|真身|本体|真实身份|就是同一个')
_RELATION = re.compile(r'关系|交集|如何认识|怎么认识|为什么合作')
_SCENE = re.compile(r'过场|动画|片尾|结尾|最后|这一幕|这段剧情|视频|截图|画面')
_VISUAL = re.compile(r'形象|长得|外形|画面|镜头|反派|剪影|出镜|截图|动作')
_CLAUSE_BREAK = re.compile(r'[?？;；\n]+|[，,。]\s*(?=(?:另外|以及|还想|还请|再说|为什么|为何))')


def retrieval_prompt(plan, persona, tools):
    """Return an ephemeral plan, using only schemas available this turn."""
    if (persona != 'nousson' or 'story_search' not in tools or not plan
            or not plan['retrieve'] or plan['unresolved']
            or plan['intent'] not in {'story', 'quote', 'analysis'}):
        return ''

    query = plan['query']
    clauses = [part.strip() for part in _CLAUSE_BREAK.split(query) if part.strip()]
    compound = sum(bool(_QUESTION.search(part)) for part in clauses) > 1
    visual = bool(_SCENE.search(query) and _VISUAL.search(query))
    ordered = bool(_COUNTS_OR_ORDER.search(query))
    identity = bool(_IDENTITY_OR_ROLE.search(query) or
                    len(plan['entities']) >= 2 and _RELATION.search(query))
    causal = plan['intent'] == 'analysis' or bool(re.search(r'为什么|为何', query))
    if not (compound or visual or ordered or identity or causal):
        return ''

    steps = [
        '逐项核对本轮问题。已拿到的证据直接复用，缺证时按查证点分别调用 story_search，'
        '使用具体实体、任务名、版本和短关键词。'
    ]
    if compound:
        steps.append('分别处理各个子问，例如先查设定定义，再查剧情事件和解释，每个子问都要有结论或说明缺证。')
    if ordered:
        steps.append('用任务、场景和前后顺序记录每次事件。分别核对预告、实际发生、角色事后说法及互斥选项。')
    if identity:
        steps.append('沿别名和称号查本人原话及独立旁证；涉及职务时保留“前任”“现任”和对应时点。')
    if visual:
        steps.append('先用 story_search 的 position 参数定位过场。问片尾用 ending，问开场用 opening。'
                     '已知版本、篇章名就传入 version、chapter，未知任务名可以省略，再用出处和时间戳核对画面。'
                     '字幕支持台词；外形和动作以实际画面为据。同一外形只能作为身份线索。')
    elif causal:
        steps.append('查明事件经过和角色交代的原因，把原文能证实的因果与基于线索的推断分别写清楚。')

    if 'search_web' in tools:
        web_step = '本地证据仍缺时，用 search_web 按任务名、版本或原句找官方资料、可定位的游戏实录或出处明确的转录。'
        if 'web_fetch' in tools:
            web_step += '命中后用 web_fetch 核对具体来源。'
        steps.append(web_step)
    elif 'web_fetch' in tools:
        steps.append('本地证据仍缺且已有可靠来源链接时，用 web_fetch 核对具体出处。')
    if visual and 'find_image_source' in tools:
        steps.append('本轮已授权的截图来源不明时，可用 find_image_source 定位出处，再核对原场景。')

    steps.append('证据足以回答时结束检索。引用实际取得的出处，说明尚缺哪一项证据，直接给用户结论。')
    return '【本轮剧情检索计划】\n' + '\n'.join(f'{i}. {step}' for i, step in enumerate(steps, 1))
