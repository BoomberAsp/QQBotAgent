"""Recognize event questions and describe what their retrieved wording supports."""
import re


EVENT_TERMS = (
    (r'死亡|死去|死了|死过|身亡|殒命|陨落|死(?=几次|多少次)', ('死亡', '死去', '身亡', '陨落', '死了')),
    (r'复活|复生|死而复生|重生', ('复活', '复生', '重生')),
    (r'离开|出走|退出', ('离开', '出走', '退出', '离去')),
    (r'出发|启程', ('出发', '启程')),
    (r'加入|入伙', ('加入', '入伙')),
    (r'成为', ('成为', '变成')),
    (r'背叛|背弃|叛变', ('背叛', '背弃', '叛变')),
    (r'击败|战胜|打败|击倒', ('击败', '战胜', '打败', '击倒')),
    (r'寻找|找寻|找到|查找|追查|追寻', ('寻找', '找寻', '找到', '查找', '追查', '追寻')),
)
ORDINAL = re.compile(r'第[一二两三四五六七八九十百零〇\d]+(?:次|回|遍|场)')
COUNT = re.compile(r'[一二两三四五六七八九十百零〇\d]+(?:次|回|遍|场)')
FORECAST = re.compile(r'剧本|预言|预告|预示|注定|会.{0,18}(?:经历|经受|迎来)|接下来的')
REVIEW = re.compile(r'已经|那时|后来|事实上|之后|回忆|回想|曾.{0,12}(?:决定|经历|发生)')
CAUSE = re.compile(r'因为|所以|为了|因此|于是|原因|导致|只好|不得不|才(?:会|能)')


def event_query_mode(query):
    if re.search(r'几次|多少次|几回|多少回|几遍|多少遍|几场|多少场', query):
        return 'count'
    if re.search(r'为什么|为何|什么原因|怎么会|缘何', query):
        return 'cause'
    return None


def event_question(plan, person_names):
    if (plan['intent'] not in ('story', 'analysis') or plan.get('relation_entities')
            or plan.get('character_context') or plan.get('character_witness')):
        return None
    people = [name for name in plan['entities'] if name in person_names]
    if len(people) != 1:
        return None
    query = plan['query']
    mode = event_query_mode(query)
    if not mode:
        return None
    event = query.replace(people[0], ' ')
    families = sorted((match.start(), pattern, terms) for pattern, terms in EVENT_TERMS
                      if (match := re.search(pattern, event)))
    if not families:
        return None
    _, pattern, terms = families[0]
    qualifier = families[1][2] if mode == 'cause' and len(families) > 1 else ()
    return {'mode': mode, 'subject': people[0], 'terms': terms,
            'qualifier': qualifier,
            'context': [entity for entity in plan['entities'] if entity != people[0] and not re.search(pattern, entity)]}


def event_cues(text, terms):
    event_positions = [match.start() for term in terms for match in re.finditer(re.escape(term), text)]
    counts = [match[0] for match in COUNT.finditer(text)
              if any(abs(match.start() - position) <= 10 for position in event_positions)]
    return counts, bool(FORECAST.search(text)), bool(REVIEW.search(text)), bool(CAUSE.search(text))
