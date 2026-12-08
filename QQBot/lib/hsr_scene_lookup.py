"""Resolve chapter positions with task links and return attributable scene evidence."""
import json
import re


_ENDING = r'片尾|结尾|结局|最后|末尾|尾声'
_OPENING = r'片头|开场|开头|序幕'
_VERSION = re.compile(r'(?<![\d.])(\d{1,2}\.\d{1,2})(?:\.\d+)?(?![\d.])')
_MISSING = '[story_search] '


def scene_position_hint(query):
    """Recognize one descriptive visual subquestion sent to the keyword tool."""
    if re.search(r'[？?；;\n]', query.rstrip().rstrip('？?')) or re.search(r'原文|台词|逐字|引用', query) or not re.search(
            r'形象|外形|长得|反派|画面|镜头|过场|动画', query):
        return ''
    if re.search(_ENDING, query):
        return 'ending'
    if re.search(_OPENING, query):
        return 'opening'
    return ''


def _chapter_material(db, chapters):
    """Only use chapter-named Wiki pointers to version promotional material."""
    material = {}
    for row in db.execute("""SELECT b.text,json_extract(b.metadata,'$.url') AS url
            FROM unit u CROSS JOIN block b USING(unit_id)
            WHERE u.work='wiki_gap' AND u.title LIKE '官方视频/%'
              AND b.kind='video_pointer' AND u.structure_status='verified'"""):
        match = _VERSION.search(row['text'])
        if not match or not row['url'] or not row['url'].startswith('https://'):
            continue
        for chapter in chapters:
            if chapter['title'] in row['text']:
                material.setdefault(chapter['chapter_id'], []).append((match[1], row['text'], row['url']))
    return material


def _position_missions(db, chapter_id, position):
    rows = db.execute("""SELECT mission_id,title FROM mission_node
            WHERE chapter_id=? AND mission_type='main' AND in_raid=0 ORDER BY title,mission_id""",
                      (chapter_id,)).fetchall()
    ids = {row['mission_id'] for row in rows}
    if len(ids) <= 1:
        return rows, False
    edges = db.execute("""SELECT from_mission_id,to_mission_id FROM mission_edge
            JOIN mission_node m ON m.mission_id=from_mission_id
            WHERE m.chapter_id=? AND relation='take_finished_mission' AND resolution='resolved'""",
                       (chapter_id,))
    links = {(earlier, later) for later, earlier in edges if earlier in ids and later in ids}
    if not links:
        return [], False
    non_endpoints = {link[0 if position == 'ending' else 1] for link in links}
    endpoints = [row for row in rows if row['mission_id'] not in non_endpoints]
    previous = {later: earlier for earlier, later in links}
    following = {earlier: later for earlier, later in links}
    seen = set()
    if len(previous) == len(following) == len(ids)-1 and len(endpoints) == 1:
        step = previous if position == 'ending' else following
        node = endpoints[0]['mission_id']
        while node is not None and node not in seen:
            seen.add(node)
            node = step.get(node)
    return endpoints, seen == ids


def _scene_lines(db, chapter, mission, caption_limit):
    title, mission_id = mission['title'], mission['mission_id']
    lines = [f"《{chapter['title']}》→《{title}》（任务 {mission_id}）"]
    pages = db.execute("""SELECT DISTINCT json_extract(b.metadata,'$.url') AS url
            FROM unit u CROSS JOIN block b USING(unit_id)
            WHERE u.work='wiki_gap' AND u.title=? AND b.kind='wiki_navigation' AND b.text=?
            LIMIT 2""", ('命路歧图/'+chapter['title'], title))
    lines.extend('Wiki 任务页（导航线索） '+url for (url,) in pages if url and url.startswith('https://'))
    units = db.execute("""SELECT unit_id,title,metadata FROM unit
            WHERE work='caption' AND structure_status='verified'
              AND json_extract(metadata,'$.mission_id')=? ORDER BY unit_id LIMIT 3""", (mission_id,)).fetchall()
    if not units:
        lines.append('此任务已关联的过场字幕暂缺。')
    for unit in units:
        info = json.loads(unit['metadata'])
        videos = [v['path'] for v in info.get('video_variants', []) if v.get('path')]
        lines.append('客户端过场字幕 · ' + (' / '.join(videos) if videos else unit['title']))
        rows = db.execute("""SELECT b.text,b.metadata FROM block b
                WHERE b.unit_id=? AND b.kind='caption_text'
                  AND EXISTS (SELECT 1 FROM chunk c WHERE c.unit_id=b.unit_id
                              AND c.block_id=b.block_id AND c.structure_status='verified')
                ORDER BY b.ord LIMIT 300""",
                          (unit['unit_id'],)).fetchall()
        keep = max(12, caption_limit // max(1, len(units)))
        for i, row in enumerate(rows):
            if len(rows) > keep and (i >= keep//2 and i < len(rows)-(keep-keep//2)):
                if i == keep//2:
                    lines.append('……（略过中段字幕）')
                continue
            meta = json.loads(row['metadata'])
            start, end = meta.get('start_seconds'), meta.get('end_seconds')
            if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                lines.append(f"{start:.1f}–{end:.1f} 秒  {row['text'][:160]}")
    return lines


def lookup_scene(reader, position, *, chapter='', version='', query='', limit=4, historical=False):
    if position not in {'opening', 'ending'}:
        return _MISSING + '请用 position=opening 或 ending 指定章节位置。'
    if not reader.has_catalogue or not reader.has_block_provenance:
        return _MISSING + '当前库缺少任务关系或场景元数据。'
    if reader.signature() != reader.stamp:
        raise ValueError('HSR release changed; reload required')
    names = [r for r in reader.chapters if r['title']]
    title = chapter.strip().strip('《》「」')
    requested = [r for r in names if r['title'] == title] if title else [r for r in names if r['title'] in query]
    if title and not requested:
        return _MISSING + f'当前库找不到该章节《{title[:100]}》。'
    if len(requested) > 1:
        return _MISSING + '有多个章节符合条件。请指定其中一个章节名称。'
    found_versions = {m[1] for m in _VERSION.finditer(query)} if not version else set()
    explicit_version = _VERSION.fullmatch(version.strip().removesuffix('版本')) if version else None
    if (version and not explicit_version) or len(found_versions) > 1:
        return _MISSING + '请指定单一版本号，例如 4.7。'
    target_version = explicit_version[1] if explicit_version else next(iter(found_versions), '')
    if not target_version and not requested and (historical or re.search(r'当时|那时|截至|之初', query)):
        return _MISSING + '这次是历史场景查询。请指定章节名或版本。'
    from .hsr_policy import temporal_context
    temporal = temporal_context({'time':'latest'})
    anchor = temporal['anchor'] if temporal['anchor_fresh'] else {}
    live = [r for r in names if r['title'] in anchor.get('label', '')]

    with reader.connection() as db:
        if 'metadata' not in {column[1] for column in db.execute('PRAGMA table_info(unit)')}:
            return _MISSING + '当前库缺少场景元数据。'
        material = _chapter_material(db, names)
        if target_version:
            linked = [r for r in names if any(v == target_version for v, _, _ in material.get(r['chapter_id'], ()))]
            if target_version in _VERSION.findall(anchor.get('label', '')):
                linked.extend(live)
            ids = {r['chapter_id'] for r in linked}
            requested = [r for r in (requested or names) if r['chapter_id'] in ids]
            if not requested:
                return _MISSING + f'库中暂无 {target_version} 与所问章节的已核对关联。可直接指定章节名重查。'
        selection = '指定章节或版本'
        if not requested:
            requested = live
            selection = '已核验的正式服章节'
        if not requested and material:
            available = {r[0] for rows in material.values() for r in rows}
            latest = max(available, key=lambda v: tuple(map(int, v.split('.'))))
            requested = [r for r in names if any(v == latest for v, _, _ in material.get(r['chapter_id'], ()))]
            selection = f'库内有出处的 {latest} 版本章节候选'
        if not requested:
            return _MISSING + '暂无可确认的当前章节。请指定章节名或已有来源的版本。'

        lines = [f"【章节{'片尾' if position == 'ending' else '开场'}定位】{selection} · 库 {reader.meta['build_id']}"]
        if selection.startswith('库内'):
            lines.append('正式服最新状态仍需结合公告核对。')
        options = []
        for item in requested:
            missions, connected = _position_missions(db, item['chapter_id'], position)
            if not missions:
                lines.append(f"《{item['title']}》的前置任务关系不足以定位该位置。")
                continue
            options.extend((item, mission, connected) for mission in missions)
        if len(options) > 1 or any(not connected for _, _, connected in options):
            lines.append('以下为候选。任务关系可能不完整，请结合实际过场核对。')
        for item, mission, _ in options[:limit]:
            lines.extend(_scene_lines(db, item, mission, 56 // max(1,min(len(options),limit))))
        for item in requested[:limit]:
            for _, label, url in material.get(item['chapter_id'], [])[:3]:
                lines.append(f'章节相关宣传资料 · {label} {url}')
        lines.append('字幕时间以对应过场开始计。人物外形与动作请结合实际画面核对。')
    if reader.signature() != reader.stamp:
        raise ValueError('HSR release changed during scene lookup')
    return '\n'.join(lines)[:6000]
