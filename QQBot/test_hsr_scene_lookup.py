import json
import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from lib.hsr_scene_lookup import lookup_scene, scene_position_hint


@pytest.fixture
def catalogue(monkeypatch):
    from lib import hsr_policy

    monkeypatch.setattr(hsr_policy, 'temporal_context', lambda _: {'anchor': {}, 'anchor_fresh': False})
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
        CREATE TABLE mission_node(mission_id INTEGER, chapter_id INTEGER, title TEXT, mission_type TEXT, in_raid INT);
        CREATE TABLE mission_edge(from_mission_id INT,to_mission_id INT,relation TEXT,resolution TEXT);
        CREATE TABLE unit(unit_id TEXT,title TEXT,work TEXT,structure_status TEXT,metadata TEXT);
        CREATE TABLE block(block_id TEXT,unit_id TEXT,kind TEXT,text TEXT,ord INT,metadata TEXT);
        CREATE TABLE chunk(block_id TEXT,unit_id TEXT,structure_status TEXT);
        INSERT INTO mission_node VALUES (830,5,'开始','main',0),(210,5,'真正的片尾','main',0),
          (9999,5,'副本复本','main',1),(991,6,'其他章节','main',0);
        INSERT INTO mission_edge VALUES (210,830,'take_finished_mission','resolved');
        INSERT INTO unit VALUES ('nav','命路歧图/新版主线','wiki_gap','verified','{}'),
          ('media','官方视频/PV','wiki_gap','verified','{}'),
          ('clip','真正的片尾字幕','caption','verified','{"mission_id":210,"video_variants":[{"path":"Scene.usm"}]}');
        INSERT INTO block VALUES
          ('a','nav','wiki_navigation','真正的片尾',0,'{"url":"https://example.test/task"}'),
          ('b','media','video_pointer','4.7版本PV 新版主线',0,'{"url":"https://example.test/pv"}');
    ''')
    db.execute('INSERT INTO block VALUES (?,?,?,?,?,?)', ('cap', 'clip', 'caption_text', '过去的「我」', 0,
               json.dumps({'start_seconds': 359.375, 'end_seconds': 360})))
    db.execute("INSERT INTO chunk VALUES ('cap','clip','verified')")
    reader = SimpleNamespace(has_catalogue=True, has_block_provenance=True, signature=lambda: 'a', stamp='a',
                             meta={'build_id': 'test'}, connection=lambda: nullcontext(db),
                             chapters=[{'chapter_id': 5,'title':'新版主线'}, {'chapter_id': 6,'title':'其他篇章'}])
    yield db, reader
    db.close()


def test_ending_uses_prerequisite_and_returns_timestamped_attributed_evidence(catalogue):
    _, reader = catalogue
    result = lookup_scene(reader, 'ending', version='4.7')
    assert '真正的片尾》（任务 210）' in result and '副本复本' not in result and '开始' not in result.split('（任务 210）')[0]
    assert '359.4–360.0 秒' in result and '过去的「我」' in result and 'Scene.usm' in result
    assert 'Wiki 任务页（导航线索） https://example.test/task' in result
    assert '章节相关宣传资料' in result and 'https://example.test/pv' in result
    opening = lookup_scene(reader, 'opening', chapter='新版主线')
    assert '《开始》（任务 830）' in opening


def test_multiple_endings_are_candidates_and_unsupported_version_fails_closed(catalogue):
    db, reader = catalogue
    db.execute("INSERT INTO mission_node VALUES (66,5,'另一处片尾','main',0)")
    db.execute("INSERT INTO mission_edge VALUES (66,830,'take_finished_mission','resolved')")
    result = lookup_scene(reader, 'ending', chapter='新版主线')
    assert '以下为候选' in result and '真正的片尾' in result and '另一处片尾' in result
    assert '暂无 3.7' in lookup_scene(reader, 'ending', version='3.7')


def test_visual_subquestion_hint_preserves_compound_and_literal_queries():
    assert scene_position_hint('剧情最后 反派 开拓者形象') == 'ending'
    assert scene_position_hint('终末命途是什么？为什么这次剧情最后的反派会是开拓者的形象？') == ''
    assert scene_position_hint('愚者们的片尾 过去的我') == ''
    assert scene_position_hint('片尾反派的台词原文') == ''


def test_historical_question_without_anchor_does_not_use_latest_chapter(catalogue):
    _, reader = catalogue
    result = lookup_scene(reader, 'ending', historical=True)
    assert '历史场景查询' in result and '真正的片尾' not in result
    assert '真正的片尾' in lookup_scene(reader, 'ending', version='4.7', historical=True)
