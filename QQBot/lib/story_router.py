"""Authoritative persona -> game binding shared by tools, injection and delegation."""
import contextvars
import hashlib
import json
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from .ark_event_story import EventPlan, needs_anchor as ark_needs_anchor, plan_query as ark_plan_query
from .hsr_events import event_query_mode
from .hsr_identity import identity_query_hint

from .hsr_story import HsrStoryKB, render_result
from .hsr_perspective import profile, query_plan

log=logging.getLogger(__name__)
current_story_scope=contextvars.ContextVar('current_story_scope', default=None)
_lock=threading.RLock()
_registries={}
_readers={}


def audit(message,*args):
    try:
        from loguru import logger
        logger.info(message % args)
    except ImportError:
        log.info(message,*args)


def registry():
    path=Path(os.environ.get('STORY_KB_REGISTRY') or Path(__file__).resolve().parents[1]/'config/story_kb_registry.json').resolve()
    with _lock:
        try:
            raw=path.read_bytes(); version=hashlib.sha256(raw).hexdigest()
            if path in _registries and _registries[path][0]==version:
                return _registries[path]
            data=json.loads(raw)
            if not isinstance(data,dict) or data.get('schema')!=1 or not isinstance(data.get('bindings'),dict) or not isinstance(data.get('kbs'),dict):
                raise ValueError('Invalid story registry')
            for key,kb in data['kbs'].items():
                if not isinstance(kb,dict):
                    raise ValueError('Invalid KB entry')
                if (kb.get('game'),kb.get('driver')) not in {('hsr','hsr_local'),('ark_re','ark_legacy')}:
                    raise ValueError('Unknown story driver/game')
                if kb['driver']=='hsr_local':
                    name=Path(kb.get('path',''))
                    if not kb.get('path') or name.is_absolute() or '..' in name.parts:
                        raise ValueError('Invalid HSR published path')
            for persona,binding in data['bindings'].items():
                if not isinstance(binding,dict):
                    raise ValueError('Invalid binding entry')
                if binding.get('kb_id') not in data['kbs'] or not isinstance(binding.get('auto_inject',True),bool):
                    raise ValueError('Invalid story binding')
                enabled = binding.get('character_perspective', False)
                groups = binding.get('character_perspective_groups', [])
                if (not isinstance(enabled, bool) or not isinstance(groups, list) or
                        not all(isinstance(group, str) and group for group in groups)):
                    raise ValueError('Invalid character perspective setting')
            value=(version,data)
            _registries[path]=value
            return value
        except (OSError,ValueError,TypeError,KeyError):
            log.warning('story registry invalid; retaining last valid configuration')
            return _registries.get(path, ('unavailable',{'kbs':{},'bindings':{}}))


def binding(persona):
    return registry()[1]['bindings'].get(persona)


@dataclass(frozen=True)
class StoryScope:
    persona: str
    kb_id: str
    game: str
    audience: str
    revision: str
    valid: object = None
    ark_event_plan: EventPlan | None = None


def make_scope(persona,audience='private',valid=None):
    version,data=registry()
    item=data['bindings'].get(persona)
    if not item:
        return None
    return StoryScope(persona,item['kb_id'],data['kbs'][item['kb_id']]['game'],audience,version,valid)


def active(scope):
    try:
        if scope is None or (scope.valid and not scope.valid()):
            return False
    except Exception:
        return False
    version,data=registry()
    return version==scope.revision and data['bindings'].get(scope.persona,{}).get('kb_id')==scope.kb_id


def character_perspective(scope):
    if not scope or scope.persona != 'herta' or scope.game != 'hsr' or not active(scope):
        return None
    _, data = registry()
    settings = data['bindings'][scope.persona]
    if not settings.get('character_perspective'):
        return None
    if (scope.audience not in {'private', 'diagnostic'} and not scope.audience.startswith('private:')
            and scope.audience not in settings.get('character_perspective_groups', [])):
        return None
    return profile(data['kbs'][scope.kb_id].get('build_id'))


def bound_query_plan(scope, query, *, history=()):
    return query_plan(query, character_perspective(scope), history=history)


def hsr_database_path(kb_id):
    """Resolve an administrator-registered HSR release inside the data root."""
    _,data=registry()
    config=data['kbs'][kb_id]
    if config.get('driver')!='hsr_local':
        raise ValueError('Not an HSR knowledge base')
    root=Path(os.environ.get('STORY_KB_DATA_ROOT') or os.environ.get('USER_DATA_ROOT') or Path(__file__).resolve().parents[1]/'data').resolve()
    path=(root/config['path']).resolve()
    if not path.is_relative_to(root):
        raise ValueError('HSR path escaped published data root')
    return path


def get_hsr_reader(kb_id):
    """Validated reader for trusted runtime/admin callers; no chat authorization."""
    version,data=registry()
    config=data['kbs'][kb_id]
    path=hsr_database_path(kb_id)
    manifest=path.with_name('manifest.json')
    stamp=(str(path),path.stat().st_ino,path.stat().st_size,path.stat().st_mtime_ns,
           manifest.stat().st_mtime_ns,manifest.stat().st_size,version)
    with _lock:
        reader=_readers.get(stamp)
        if reader is None:
            reader=HsrStoryKB(path,config.get('sha256',''))
            if config.get('build_id') and reader.meta['build_id']!=config['build_id']:
                raise ValueError('Unexpected HSR build')
            _readers.clear()  # only the immutable metadata is shared, never SQLite connections
            _readers[stamp]=reader
        return reader


def _hsr(scope):
    return get_hsr_reader(scope.kb_id)


def story_entity_terms(scope):
    """Names for intent routing from the same authorized corpus used for lookup."""
    if not active(scope):
        return ()
    try:
        if scope.game == 'hsr':
            from .hsr_policy import policy
            names = set(_hsr(scope).entities)
            for name, variants in policy().get('aliases', {}).items():
                names.update((name, *variants))
        else:
            from .story_kb import get_story_kb
            kb = get_story_kb()
            names = kb.entity_terms() if kb.available else ()
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        log.warning('story entity index unavailable game=%s error=%s', scope.game, type(error).__name__)
        return ()
    return names if active(scope) else ()


def plan_ark_scope(scope, query, *, anchor="", anchor_at=None, now=None):
    if not scope or scope.game != "ark_re" or not active(scope) or not query:
        return scope
    from .story_kb import get_story_kb
    kb = get_story_kb()
    catalogue = kb.event_catalogue() if hasattr(kb, "event_catalogue") else {}
    plan = ark_plan_query(query, anchor=anchor, anchor_at=anchor_at, now=now, catalogue=catalogue)
    return replace(scope, ark_event_plan=plan) if plan else scope


def tool_search(query='',limit=4,scope=None,*,position='',chapter='',version=''):
    scope=scope or current_story_scope.get()
    if not active(scope):
        return '[story_search] 当前人格未绑定剧情库，或会话范围已失效。'
    if any(not isinstance(value, str) for value in (query, position, chapter, version)):
        return '[story_search] query、position、chapter 和 version 应为字符串。'
    query=query.strip()
    if (position or chapter or version) and scope.game!='hsr':
        return '[story_search] 章节位置查询只适用于当前人格已绑定的 HSR 资料库。'
    if (chapter or version) and not position:
        return '[story_search] 带章节或版本条件时请指定 position。文本查询请用 query。'
    if not query and not position:
        return '[story_search] 请提供资料检索关键词，或按章节位置定位场景。'
    try:
        limit=max(1,min(int(limit),8))
    except (TypeError,ValueError):
        limit=4
    try:
        if scope.game=='hsr':
            reader=_hsr(scope)
            from .hsr_policy import current_query_plan
            from .hsr_scene_lookup import lookup_scene, scene_position_hint
            request_plan = current_query_plan.get()
            if position := position or scene_position_hint(query[:400]):
                scene_query = query[:400]
                historical = bool(request_plan and request_plan['time'] == 'historical')
                if request_plan and request_plan['retrieve'] and not (chapter or version):
                    scene_query += ' ' + request_plan['query']
                result = lookup_scene(reader, position, chapter=chapter, version=version,
                                      query=scene_query, limit=limit, historical=historical)
                return result if active(scope) else '[story_search] 资料作用域已变更，请重新提问。'
            perspective = character_perspective(scope)
            # Preserve the user's time constraint even when a tool call abbreviates it.
            if (request_plan and request_plan['query'] != query
                    and (event_query_mode(request_plan['query']) or identity_query_hint(request_plan['query']))):
                original_plan = reader.query_plan(request_plan['query'], perspective=perspective)
                question_type = next((key for key in ('event_question', 'identity_question')
                                      if original_plan.get(key)), None)
                if question_type:
                    tool_plan = reader.query_plan(query, explicit=True, perspective=perspective)
                    if tool_plan['intent'] in ('story', 'analysis') and not tool_plan.get(question_type):
                        query = original_plan['query']
            if request_plan and request_plan['retrieve']:
                tool_plan = reader.query_plan(query, explicit=True, perspective=perspective)
                relation = request_plan.get('relation_entities')
                if ((perspective and (request_plan.get('character_context') or request_plan.get('character_witness')))
                        or tool_plan['unresolved'] or
                        (relation and tool_plan['intent'] in ('story', 'analysis')
                         and set(tool_plan['relation_entities']) != set(relation))):
                    query = request_plan['query']
                if request_plan['intent'] == 'quote' and not any(w in query for w in ('原文','逐字','台词','引用')):
                    query += ' 原文'
                if (request_plan['time'] == 'latest' and request_plan['intent'] != 'quote'
                        and any(w in request_plan['query'] for w in ('现在','目前','最新','如今','现状','后来','结局','怎么样'))
                        and not any(w in query for w in ('当时','之前','截至'))):
                    query += ' 现在'
                elif request_plan['time'] == 'historical':
                    query = request_plan['query'] + ' ' + query
            evidence=reader.retrieve(query, limit, perspective=perspective) if perspective else reader.retrieve(query, limit)
            hits=evidence['hits']
            result=render_result(evidence,persona=scope.persona,budget=6000)
            if not result:
                result='[story_search] 该问题不属于剧情资料检索范围。'
            audit('story evidence intent=%s time=%s status=%s cards=%s perspective=%s', evidence['plan']['intent'],
                  evidence['plan']['time'], evidence['status'], [c['id'] for c in evidence['cards']],
                  evidence.get('perspective_revision'))
            audit('story tool persona=%s game=hsr audience=%s build=%s chunks=%s',scope.persona,
                     hashlib.sha256(scope.audience.encode()).hexdigest()[:12],reader.meta['build_id'],[h['chunk_id'] for h in hits])
        else:
            from .story_kb import get_story_kb, persona_char_id
            kb=get_story_kb()
            if scope.ark_event_plan:
                from .ark_event_story import render_result as render_ark_event
                result = render_ark_event(scope.ark_event_plan, kb, query=query, limit=limit)
            else:
                catalogue = kb.event_catalogue() if hasattr(kb, "event_catalogue") else {}
                plan = ark_plan_query(query, catalogue=catalogue)
                if plan:
                    from .ark_event_story import render_result as render_ark_event
                    result = render_ark_event(plan, kb, limit=limit)
                else:
                    result=kb.format_tool_result(query,limit=limit,persona_char_id=persona_char_id(scope.persona)) if kb.available else '[story_search] Ark 剧情库不可用。'
        return result if active(scope) else '[story_search] 资料作用域已变更，请重新提问。'
    except Exception as error:
        log.warning('story tool unavailable game=%s error=%s',scope.game,type(error).__name__)
        return '[story_search] '+('HSR' if scope.game=='hsr' else 'Ark')+' 资料库不可用；未切换到其他作品。'


def hsr_injection(persona,query,scope=None,budget=3200,*,history=()):
    scope=scope or make_scope(persona)
    if not active(scope) or scope.persona!=persona or scope.game!='hsr' or not binding(persona).get('auto_inject',True):
        return ''
    try:
        reader=_hsr(scope)
        perspective = character_perspective(scope)
        evidence = (reader.retrieve(query, 4, automatic=True, history=history, perspective=perspective)
                    if perspective else reader.retrieve(query, 4, automatic=True))
        hits=evidence['hits']
        # Automatic entry has no history; the message builder may resolve a
        # follow-up later. Do not inject a premature clarification instruction.
        result='' if evidence['status']=='needs_clarification' else render_result(evidence,persona=persona,budget=budget)
        audit('story injection evidence intent=%s time=%s status=%s cards=%s perspective=%s', evidence['plan']['intent'],
              evidence['plan']['time'], evidence['status'], [c['id'] for c in evidence['cards']],
              evidence.get('perspective_revision'))
        audit('story injection persona=%s game=hsr audience=%s build=%s chunks=%s',persona,
                 hashlib.sha256(scope.audience.encode()).hexdigest()[:12],reader.meta['build_id'],[h['chunk_id'] for h in hits])
        return result if active(scope) else ''
    except Exception as error:
        log.warning('HSR injection unavailable error=%s',type(error).__name__)
        return ''
