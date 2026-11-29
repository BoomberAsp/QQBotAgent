"""Admin resource registry operations; SQL executes read-only against approved sources."""
import io
import json
import os
import re
import sqlite3
import uuid
from pathlib import Path
from PIL import Image
from . import config


def registry_path():
    from agent.group_resources import registry_path as bot_registry_path
    return bot_registry_path()

from agent.group_resources import edit_registry


def state():
    p=registry_path()
    return json.loads(p.read_text()) if p.exists() else dict(personas={},knowledge_bases={},media=[])


def safe_file(name):
    root=registry_path().parent
    p=(root/name).resolve()
    if not p.is_relative_to(root) or not p.is_file():raise ValueError('资源文件不存在或路径越界')
    return p


def valid_id(value):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',value):raise ValueError('ID仅支持字母、数字、下划线和短横线')
    return value


def publish_kb(kid,personas,docs):
    valid_id(kid)
    if not personas or not isinstance(docs,list) or len(docs)>20000:raise ValueError('需填写人格并提供文档数组（最多20000条）')
    for persona in personas:valid_id(persona)
    ids=set()
    for d in docs:
        if not isinstance(d,dict) or not isinstance(d.get('text'),str) or len(d['text'])>20000:raise ValueError('每条文档需有text，最多20000字')
        if not d.get('id') or d['id'] in ids:raise ValueError('文档ID不能为空或重复')
        ids.add(d['id'])
        if type(d.get('chapter')) is not int or d['chapter']<0:raise ValueError('chapter必须为非负整数')
        if d.get('visibility') not in ('public','scoped'):raise ValueError('visibility必须为public或scoped')
        if d['visibility']=='scoped' and not isinstance(d.get('scopes'),list):raise ValueError('scoped文档需提供scopes数组')
    with edit_registry() as (data,root):
        folder=root/'knowledge';folder.mkdir(exist_ok=True)
        rel='knowledge/'+kid+'-'+uuid.uuid4().hex+'.json'
        (root/rel).write_text(json.dumps(docs,ensure_ascii=False))
        data.setdefault('knowledge_bases',{})[kid]={'path':rel}
        for bindings in data.setdefault('personas',{}).values():
            while kid in bindings:bindings.remove(kid)
        for persona in personas:data['personas'].setdefault(persona,[]).append(kid)
    return {'ok':True}


def query(kid,sql):
    if len(sql)>10000:raise ValueError('SQL过长')
    kb=state().get('knowledge_bases',{}).get(kid)
    if not kb:raise ValueError('知识库不存在')
    p=safe_file(kb['path'])
    if p.suffix=='.json':
        conn=sqlite3.connect(':memory:')
        conn.execute('CREATE TABLE documents(id TEXT,title TEXT,text TEXT,source TEXT,chapter INTEGER,visibility TEXT,scopes TEXT)')
        docs=json.loads(p.read_text())
        conn.executemany('INSERT INTO documents VALUES (?,?,?,?,?,?,?)',[(d.get('id'),d.get('title'),d.get('text'),d.get('source'),d.get('chapter'),d.get('visibility'),json.dumps(d.get('scopes',[]))) for d in docs]);conn.commit()
    else:
        conn=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)
    from .readonly_sql import execute
    return execute(conn,sql)


def upload(persona,description,raw,mood=""):
    moods=[m.strip() for m in mood.split(",") if m.strip()]
    if any(m not in ("happy","sad","angry","greeting","thanks","surprised","tsundere","comfort") for m in moods):raise ValueError("不支持的情绪标签")
    valid_id(persona)
    if len(raw)>8*1024*1024:raise ValueError('图片超过8 MiB')
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in ('PNG','JPEG','WEBP','GIF') or im.width*im.height>20000000:raise ValueError('图片格式或尺寸超限')
            if getattr(im,'n_frames',1)>1:raise ValueError('当前上传仅支持静态表情包，请先转换动图')
            im.load();im.thumbnail((1536,1536));out=io.BytesIO();im.convert('RGBA').save(out,format='PNG')
    except (OSError,Image.DecompressionBombError) as e:raise ValueError('图片无法解码') from e
    sid='sticker_'+uuid.uuid4().hex
    with edit_registry() as (data,root):
        (root/'uploads').mkdir(exist_ok=True)
        rel='uploads/'+sid+'.png';(root/rel).write_bytes(out.getvalue())
        data.setdefault('media',[]).append(dict(id=sid,path=rel,personas=[persona],description=description[:300],visibility='public',review_status='approved',origin='webui',rights_status='approved',sha256=__import__('hashlib').sha256(out.getvalue()).hexdigest(),mood=moods,pack_id=persona+"_webui",version=sid,source_id=sid))
    return {'ok':True,'id':sid}


def _sticker_for_persona(data, persona, sid):
    for item in data.get("media", []):
        if item.get("id") == sid and persona in item.get("personas", []):
            return item
    raise ValueError("该人格下未找到表情包")


def update_sticker_description(persona, sid, description):
    from agent.sticker_intake import validate_description

    description = validate_description(description)
    with edit_registry() as (data, _):
        _sticker_for_persona(data, persona, sid)["description"] = description
    return {"ok": True, "description": description}


def delete_sticker(persona,sid):
    with edit_registry() as (data,root):
        item = _sticker_for_persona(data, persona, sid)
        item['personas'].remove(persona)
        if not item['personas']:data['media'].remove(item)
    # Unpublish immediately. Keep the blob for in-flight operations and manual GC.
    return {'ok':True}


def review_queue():
    from agent.media_ledger import root
    data=state(); approved=data.get('approved_hashes',{});policy=data.get('review_policy','v1')
    return [p.stem for p in (root()/'images').glob('*.png') if approved.get(p.stem)!=policy][:200]

def review_image(digest):
    if not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('审核编号无效')
    from agent.media_ledger import root
    p=root()/'images'/(digest+'.png')
    if not p.is_file():raise ValueError('图片不存在')
    return p

def approve_image(digest):
    import hashlib
    p=review_image(digest)
    if hashlib.sha256(p.read_bytes()).hexdigest()!=digest:raise ValueError('图片哈希变化')
    with edit_registry() as (data,root):
        data.setdefault('approved_hashes',{})[digest]=data.get('review_policy','v1')
    return {'ok':True}


def media_policy(payload):
    from lib.media_download import valid_domain

    if not isinstance(payload, dict):
        raise ValueError("媒体策略格式无效")
    if "image_hosts" in payload or "page_hosts" in payload:
        raise ValueError("已改用域名黑名单，请刷新面板后再保存")
    patch = {}
    for key in ("blocked_image_hosts", "blocked_page_hosts"):
        if key not in payload:
            continue
        domains = payload[key]
        if not isinstance(domains, list) or len(domains) > 100:
            raise ValueError("域名列表最多 100 项")
        if not all(valid_domain(host) for host in domains):
            raise ValueError("请填写小写域名，不含协议、路径或通配符")
        patch[key] = list(dict.fromkeys(domains))
    if "proactive_quiet" in payload:
        quiet = payload["proactive_quiet"]
        if not isinstance(quiet, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d", quiet):
            raise ValueError("安静时段格式错误")
        patch["proactive_quiet"] = quiet
    if "proactive_private_stickers" in payload:
        enabled = payload["proactive_private_stickers"]
        if type(enabled) is not bool:
            raise ValueError("主动贴图开关必须为布尔值")
        patch["proactive_private_stickers"] = enabled
    with edit_registry() as (data, _):
        data.update(patch)
    return {"ok": True}


def delivery_records():
    from agent.media_ledger import db
    with db() as c:
        c.row_factory=__import__('sqlite3').Row
        return [dict(row) for row in c.execute('SELECT id,scope,persona,event,asset,status,created FROM tickets ORDER BY created DESC LIMIT 100')]
