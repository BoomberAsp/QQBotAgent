"""Plan identity and office questions without deciding the claims in them."""
import re


ROLE_WORDS = ('首领', '老大', '领袖', '头领', '统领', '带头人', '领头人')
IDENTITY_WORDS = ('身份', '真身', '本体', '分身', '化身', '自称', '现身', '揭露', '连接')
FORMER_ROLE = re.compile(r'前(?:任|.{0,7}(?:首领|领袖|老大))|曾(?:经|任|是)|卸任|原(?:任|首领)|上一任')
CURRENT_ROLE = re.compile(r'现任|仍是|现为|接任|继任')


def identity_query_hint(query):
    return any(word in query for word in (*ROLE_WORDS, *IDENTITY_WORDS, '声称')) or bool(
        re.search(r'是.+吗|是不是|就是|同一人|同一个人', query)
    )


def identity_question(plan, person_names, policy):
    query = plan['query']
    if (plan['intent'] not in ('story', 'analysis', 'quote') or
            plan.get('character_context') or plan.get('character_witness') or
            query.lstrip().startswith('/') or re.search(r'语音|配音|声优', query) or not identity_query_hint(query)):
        return None
    aliases = policy.get('identity_aliases', {})
    owners = {name: name for name in plan['entities'] if name in person_names}
    for name, variants in aliases.items():
        owners.update(dict.fromkeys((name, *variants), name))
    if not owners:
        return None
    mentions = re.compile('|'.join(re.escape(name) for name in sorted(owners, key=lambda name: (-len(name), name))))
    people = tuple(dict.fromkeys(owners[match[0]] for match in mentions.finditer(query)))
    roles = tuple(word for word in ROLE_WORDS if word in query)
    identity = any(word in query for word in ('身份', '真身', '本体', '分身', '化身', '自称', '声称'))
    groups = policy.get('identity_organizations', {})
    context = next((name for name in groups if name in query), None)
    if roles and (len(people) == 1 or (not people and context)):
        mode, terms, requested = 'role', ROLE_WORDS, roles
    elif 1 <= len(people) <= 2 and (identity or (len(people) == 2 and not plan['relation_entities'])):
        mode, terms = 'identity', IDENTITY_WORDS
        requested = tuple(word for word in ('分身', '化身', '本体') if word in query)
    else:
        return None

    anchors = [tuple(dict.fromkeys((name, *aliases.get(name, ())))) for name in people]
    if context and mode == 'role':
        anchors.append((context, *groups[context]))
    return {'mode': mode, 'anchors': anchors, 'terms': terms, 'requested': requested}


def identity_candidates(db, question, tokenize, native_columns):
    terms = question['terms']
    match = 'body_terms : (' + ' OR '.join('"' + ' '.join(tokenize(term)) + '"' for term in terms) + ')'
    clauses, params = [], [match]
    for names in question['anchors']:
        slots = ','.join('?' for _ in names)
        body = ' OR '.join('instr(c.text,?)>0' for _ in names)
        title = ' OR '.join('instr(s.title,?)>0' for _ in names)
        nearby = ' OR '.join('instr(nb.text,?)>0' for _ in names)
        same_path = ("AND json_extract(nb.metadata,'$.choice_paths') IS json_extract(b.metadata,'$.choice_paths')"
                     if 'b.metadata' in native_columns else '')
        clauses.append(f"""
        ({body} OR trim(b.speaker_raw,'「」『』') IN ({slots}) OR (u.work='voice' AND ({title}))
         OR EXISTS (SELECT 1 FROM block nb WHERE nb.unit_id=c.unit_id AND nb.scene_id=c.scene_id
             AND nb.ord BETWEEN b.ord-2 AND b.ord+2 AND nb.branch_id IS b.branch_id {same_path}
             AND ({nearby} OR trim(nb.speaker_raw,'「」『』') IN ({slots}))))
        """)
        params.extend(names * 5)
    rows = db.execute('''SELECT c.chunk_id,c.text,c.unit_id,c.scene_id,u.title,u.work,
        s.title AS scene_title,b.branch_id,b.condition_raw,b.ord,b.speaker_raw,b.knowledge_scope,b.kind'''
        + native_columns + ''' FROM chunk_fts JOIN chunk c ON c.id=chunk_fts.rowid
        JOIN unit u ON u.unit_id=c.unit_id JOIN scene s ON s.scene_id=c.scene_id
        JOIN block b ON b.block_id=c.block_id
        WHERE chunk_fts MATCH ? AND c.structure_status='verified'
        AND b.kind IN ('game_dialogue','game_narration','readable_text','voice_text')
        AND ''' + ' AND '.join(clauses) + ' ORDER BY bm25(chunk_fts,0,1),c.id LIMIT 80', params)
    candidates = {}
    for row in rows:
        text = row['text']
        if not any(term in text for term in terms):
            continue
        if row['work'] == 'voice' and re.search(r'普攻|战技|秘技|受击|战斗|倒下|编队', row['scene_title']):
            continue
        speaker = (row['speaker_raw'] or '').strip('「」『』')
        direct = text + (row['scene_title'] if row['work'] == 'voice' else '')
        score = 3 if row['work'] in ('main', 'continuance', 'companion') else 0
        score += sum(2 * any(name in direct for name in names) for names in question['anchors'])
        labels = []
        if question['mode'] == 'role':
            if FORMER_ROLE.search(text):
                score += 4
                labels.append('前任或曾任措辞')
            if CURRENT_ROLE.search(text):
                score += 4
                labels.append('现任或继任措辞')
        else:
            if speaker in question['anchors'][0]:
                score += 2
                labels.append('当事人发言')
            if any(term in text for term in ('揭露了真身', '真实身份', '自称')):
                score += 4
                labels.append('身份揭示措辞')
            if any(term in text for term in question['requested']):
                score += 4
                labels.append('提及所问身份关系')
        candidates[row['chunk_id']] = dict(row, identity_score=score, identity_labels=labels,
                                            candidate_rank=len(candidates))
    return candidates
