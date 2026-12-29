"""Group sessions, verified identity links and provenance-filtered user facts.

No NoneBot dependency. SQLite transactions serialize cross-group/private writes;
conversation generations and identity revisions prevent stale background commits.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .inbound import QQ_MEMBER_MENTION


# Keep the storage cap independent of the prompt window. After warm-up the
# prompt grows from 33 to 40 turns, with a fixed 13-turn digest at its head.
_HISTORY_CAP = 40
_HISTORY_STEP = 8
_FULL_TURNS = 20


def _history_sizes(count, phase):
    visible = count if count < _HISTORY_CAP else count - (-phase % _HISTORY_STEP)
    # Align the early digest boundaries with the steady state (25, 33).
    oldest = _HISTORY_CAP - _HISTORY_STEP + 1
    boundary = visible - (visible - oldest) % _HISTORY_STEP
    digest = max(1, boundary - _FULL_TURNS) if visible > _FULL_TURNS else 0
    return visible - digest, digest


_IMAGE_HISTORY_EVENT = "群聊历史事件：机器人在该轮发送了图片。"
_MEDIA_RECEIPT = re.compile(
    r"(?:\[{1,2}|【)\s*已投递图片\s*[:：][^\]】\r\n]*(?:\]{1,2}|】)"
    r"|^[ \t]*已投递图片[ \t]*[:：][ \t]*[a-zA-Z0-9_.:-]+"
    r"(?:[ \t]*[,，][ \t]*[a-zA-Z0-9_.:-]+)*[ \t]*[。.!！]?[ \t]*$",
    re.MULTILINE,
)


# Match the protocol before QQ formatting. Markdown escapes are local to
# the marker so the surrounding message keeps its original punctuation.
_STICKER_MARKER = re.compile(
    r"(?P<line_start>^[ \t]*)?"
    r"(?:(?P<wrap>\x60{1,3}|\*{1,3}|_{1,2}|~~)[ \t]*(?:\r?\n)?)?"
    r"(?:\\?\[){2}[ \t]*STICKER[ \t]*[:：][ \t]*"
    r"(?P<asset>[^\[\]\r\n]*?)(?:\\?\]){2}"
    r"(?(wrap)(?:\r?\n)?[ \t]*(?P=wrap))"
    r"(?(line_start)(?:[ \t]*\r?\n)?)",
    re.IGNORECASE | re.MULTILINE,
)
# Broken tags and bare generated IDs may be echoed from older conversations.
# Never use these fragments to select a resource.
_STICKER_FRAGMENT = re.compile(
    r"(?:\\?\[){1,2}[ \t]*STICKER[ \t]*[:：][ \t]*[a-z0-9_.:\\-]*(?:\\?\]){0,2}"
    r"|(?<![a-z0-9_])(?:sticker\\?_[a-f0-9]{32}|stick\\?_[a-f0-9]{20})(?![a-z0-9_])\]{0,2}",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MediaReply:
    text: str
    sticker_id: str
    sticker_first: bool
    removed: bool


def parse_media_reply(text, candidate_ids=()):
    """Extract at most one current candidate and remove every internal marker."""
    cleaned = _MEDIA_RECEIPT.sub("", text).replace(_IMAGE_HISTORY_EVENT, "")
    selected = ""
    first = False

    def extract(match):
        nonlocal selected, first
        asset = match["asset"].strip().strip("*\x60~").replace(r"\_", "_")
        if not selected and asset in candidate_ids:
            selected = asset
            first = not cleaned[:match.start()].strip()
        return ""

    cleaned = _STICKER_MARKER.sub(extract, cleaned)
    cleaned = _STICKER_FRAGMENT.sub("", cleaned)
    removed = cleaned != text
    if removed:
        cleaned = cleaned.strip()
        if not cleaned.strip(" \t\r\n\u0060*\"'“”()（）:：。.!！"):
            cleaned = ""
    return MediaReply(cleaned, selected, first, removed)


def strip_media_receipts(text):
    """History can retain confirmed text but must never replay sticker requests."""
    reply = parse_media_reply(text)
    return reply.text, reply.removed


def key(*parts):
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def scope_for(view):
    return key(view.platform, view.self_id, "group", view.group_id)


def identity_for(view):
    # OneBot QQ numbers are the same authenticated identity in group and C2C.
    return key(view.platform, view.self_id,
               "member" if view.is_group and view.platform != "onebot" else "user",
               view.group_id if view.is_group and view.platform != "onebot" else "",
               view.user_id)


DEFAULTS = dict(persona="assistant", mode="mention", receive_all=False,
                quiet="", active_enabled=True, status="active",
                cooldown=120, auto_daily_cap=100, follow_seconds=120,
                follow_limit=2, scheduled_push_enabled=False, features={"gacha":True,"image":True,"voice":True},
                memo="",persona_pending=None,platform_full_events="unknown",proactive_stickers=False,
                card_auto_preview=True, announcements_enabled=True,
                welcome_enabled=False, welcome_template="")


class GroupStore:
    def __init__(self, root, *, mount_env="GROUP_DATA_MOUNT"):
        self.root = Path(root).resolve()
        # Production data mount must already exist. Creating it after unmount
        # would silently put future group data on the OS disk.
        mount_name = os.environ.get(mount_env) if mount_env else None
        mount = Path(mount_name).resolve() if mount_name else next(
            (parent for parent in self.root.parents if parent.name in ('datadisk','datadisk0')), None)
        if mount and (not self.root.is_relative_to(mount) or not mount.is_dir()
                      or mount.stat().st_dev == Path('/').stat().st_dev):
            raise OSError('群数据盘不可用或 GROUP_DATA_ROOT 不在指定数据盘上')
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "groups.sqlite3"
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript('''
            CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY,scope TEXT,created REAL,text TEXT);
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE IF NOT EXISTS group_actions(token TEXT PRIMARY KEY,scope TEXT,actor TEXT,revision INTEGER,action TEXT,expires REAL);
            CREATE TABLE IF NOT EXISTS legacy_migrations(id TEXT PRIMARY KEY,source TEXT,entry TEXT,target TEXT,status TEXT,actor TEXT,created REAL);
            CREATE TABLE IF NOT EXISTS groups(scope TEXT PRIMARY KEY, config TEXT,
              generation INTEGER DEFAULT 0, memory TEXT DEFAULT '[]');
            CREATE TABLE IF NOT EXISTS turns(scope TEXT, generation INTEGER, event TEXT,
              actor TEXT, user_text TEXT, answer TEXT, created REAL,
              PRIMARY KEY(scope,event));
            CREATE TABLE IF NOT EXISTS events(scope TEXT,event TEXT,created REAL,
              PRIMARY KEY(scope,event));
            CREATE TABLE IF NOT EXISTS identities(identity TEXT PRIMARY KEY,
              target TEXT, bond_user TEXT, revision INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS bindings(code TEXT PRIMARY KEY, origin TEXT,
              scope TEXT, target TEXT, nonce TEXT, expires REAL);
            CREATE TABLE IF NOT EXISTS facts(id TEXT PRIMARY KEY, identity TEXT,
              scope TEXT, event TEXT, text TEXT, visibility TEXT, created REAL,
              status TEXT DEFAULT 'active', revision INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS facts_identity ON facts(identity,status);
            CREATE TABLE IF NOT EXISTS quotas(scope TEXT, day TEXT, count INTEGER,
              last REAL, PRIMARY KEY(scope,day));
            CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY,scope TEXT,
              event TEXT,status TEXT,created REAL);
            CREATE INDEX IF NOT EXISTS deliveries_sent_by_event ON deliveries(scope,event) WHERE status='sent';
            ''')
            from .group_growth import init as init_growth
            init_growth(db)
            db.execute("BEGIN IMMEDIATE")
            if 'source_persona' not in {r[1] for r in db.execute('PRAGMA table_info(facts)')}:
                db.execute("ALTER TABLE facts ADD COLUMN source_persona TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE INDEX IF NOT EXISTS facts_scope_persona ON facts(scope,source_persona,identity)")
            if 'history_phase' not in {r[1] for r in db.execute('PRAGMA table_info(groups)')}:
                db.execute('ALTER TABLE groups ADD COLUMN history_phase INTEGER NOT NULL DEFAULT 0')
            if 'config_revision' not in {r[1] for r in db.execute('PRAGMA table_info(groups)')}:
                db.execute('ALTER TABLE groups ADD COLUMN config_revision INTEGER NOT NULL DEFAULT 0')
            # Retire only story-progress configuration; preserve history and other settings.
            db.execute("CREATE TABLE IF NOT EXISTS retired_story_progress(scope TEXT PRIMARY KEY,value TEXT NOT NULL,retired_at REAL NOT NULL)")
            for scope, raw in db.execute('SELECT scope,config FROM groups').fetchall():
                cfg = json.loads(raw)
                if 'story_progress' not in cfg:
                    continue
                retired = cfg.pop('story_progress')
                db.execute('INSERT OR IGNORE INTO retired_story_progress VALUES (?,?,?)',
                           (scope,json.dumps(retired,ensure_ascii=False),time.time()))
                db.execute('UPDATE groups SET config=?,generation=generation+1,config_revision=config_revision+1 WHERE scope=?',
                           (json.dumps(cfg,ensure_ascii=False),scope))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version','2')")
            # The old 0 meant either "never joined" or "left". Switch both just once.
            # Commit the marker and the change together so later opt-outs survive every restart.
            if db.execute("INSERT OR IGNORE INTO meta(key,value) VALUES ('judge_default_listed_v1','1')").rowcount:
                db.execute("UPDATE growth_members SET judge_listed=1 WHERE judge_listed=0")
            if not db.execute("SELECT 1 FROM meta WHERE key='auto_limits_v2'").fetchone():
                for scope,raw in db.execute('SELECT scope,config FROM groups').fetchall():
                    cfg=json.loads(raw)
                    old=dict(cfg)
                    if cfg.get('cooldown')==180:cfg['cooldown']=120
                    if cfg.get('auto_daily_cap')==10:cfg['auto_daily_cap']=100
                    if old!=cfg:
                        db.execute('UPDATE groups SET config=?,config_revision=config_revision+1 WHERE scope=?',(json.dumps(cfg),scope))
                db.execute("INSERT INTO meta VALUES ('auto_limits_v2','1')")


    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA busy_timeout=10000")
                db.execute("PRAGMA secure_delete=ON")
                yield db
        finally:
            db.close()

    def group(self, scope):
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO groups(scope,config) VALUES (?,?)",
                       (scope, json.dumps(DEFAULTS)))
            row = dict(db.execute("SELECT * FROM groups WHERE scope=?", (scope,)).fetchone())
        row["config"] = {**json.loads(json.dumps(DEFAULTS)), **json.loads(row["config"])}
        row["memory"] = json.loads(row["memory"])
        return row

    def update_state(self,scope,change,expected=None,invalidate=True):
        self.group(scope)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=dict(db.execute("SELECT * FROM groups WHERE scope=?",(scope,)).fetchone())
            if expected is not None and row['config_revision']!=expected:
                raise Conflict(row['config_revision'])
            config={**json.loads(json.dumps(DEFAULTS)),**json.loads(row['config'])}
            memory=json.loads(row['memory'])
            def judge_policy():
                return config["status"], config["receive_all"], config["features"].get("judge", False)

            previous = judge_policy()
            change(db,config,memory,row)
            if previous != judge_policy():
                config["judge_epoch"] = config.get("judge_epoch", 0) + 1
            db.execute("UPDATE groups SET config=?,memory=?,generation=generation+?,config_revision=config_revision+1 WHERE scope=?",(json.dumps(config,ensure_ascii=False),json.dumps(memory,ensure_ascii=False),int(invalidate),scope))
        return self.group(scope)

    def configure(self,scope,**changes):
        def apply(db,config,memory,row):config.update(changes)
        return self.update_state(scope,apply,invalidate=set(changes)!={'memo'})

    def reset(self,scope,*,clear=False,expected=None):
        def apply(db,config,memory,row):
            db.execute('DELETE FROM turns WHERE scope=?',(scope,))
            db.execute('DELETE FROM notices WHERE scope=?',(scope,))
            config['persona_pending']=None
            config["judge_epoch"] = config.get("judge_epoch", 0) + 1
            if clear:
                memory.clear()
                self.revoke_facts(db,scope)
        return self.update_state(scope,apply,expected)

    @staticmethod
    def revoke_facts(db,scope,fid=None):
        rows=db.execute("SELECT identity FROM facts WHERE scope=? AND status='active'"+(" AND id=?" if fid else ""),(scope,fid) if fid else (scope,)).fetchall()
        for r in rows:
            db.execute('UPDATE identities SET revision=revision+1 WHERE target=(SELECT target FROM identities WHERE identity=?)',(r[0],))
        db.execute("UPDATE facts SET status='deleted',revision=revision+1 WHERE scope=?"+(" AND id=?" if fid else ""),(scope,fid) if fid else (scope,))

    def memory(self,scope,text=None,clear=False,expected=None):
        def apply(db,config,memory,row):
            if clear:memory.clear()
            elif text:
                if len(text)>500:raise ValueError('群记忆最多500字')
                if len(memory)>=30:raise ValueError('群记忆最多30条，请先清理')
                memory.append(text)
        return self.update_state(scope,apply,expected)['memory']

    def claim(self, scope, event):
        if not event:
            return False  # no durable identity, no automatic execution
        with self.db() as db:
            result = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?)", (scope,event,time.time()))
            db.execute("DELETE FROM events WHERE created<?", (time.time()-7*86400,))
            return result.rowcount == 1

    def history(self, scope, limit=None, *, names=None):
        return self.history_snapshot(scope, limit, names=names)[0]

    def history_snapshot(self, scope, limit=None, *, names=None):
        """Read messages and their event IDs together for scoped deduplication.

        Explicit limits retain the exact historical inspection semantics.
        No cached copy of any conversation survives a reset.
        """
        query = """
            SELECT t.event, t.actor, t.user_text, t.answer, t.created,
                   EXISTS (
                       SELECT 1 FROM deliveries d
                       WHERE d.scope=t.scope AND d.event=t.event || ':media' AND d.status='sent'
                   ) AS media_sent
            FROM turns t WHERE t.scope=? ORDER BY t.created DESC, t.rowid DESC LIMIT ?
        """
        with self.db() as db:
            db.execute("BEGIN")
            turns = db.execute(query, (scope, _HISTORY_CAP)).fetchall()
            if limit is None:
                group = db.execute("SELECT history_phase FROM groups WHERE scope=?", (scope,)).fetchone()
                limit, digest_count = _history_sizes(len(turns), group[0] if group else 0)
            else:
                digest_count = 20
            rows = turns[:limit]
            older = turns[limit:limit + digest_count]
            notices = db.execute(
                "SELECT created,text FROM notices WHERE scope=? ORDER BY created DESC LIMIT 10", (scope,),
            ).fetchall()
        result = []
        names = names or {}
        if older:
            digest = []
            for row in reversed(older):
                topic = QQ_MEMBER_MENTION.sub("[提及了群成员]", row["user_text"])
                answer, _ = strip_media_receipts(row["answer"])
                digest.append(dict(source=row["event"], speaker=row["actor"], name=names.get(row["actor"], ""), topic=topic[:120],
                                   answer_excerpt=answer.strip()[:180], image_sent=bool(row["media_sent"])))
            result.append(dict(role="user",content="[较早话题的摘录摘要；不完整，保留发言归属与来源]\n"+json.dumps(digest,ensure_ascii=False)))
        timeline=[(r['created'],'turn',r) for r in rows]+[(n['created'],'notice',n) for n in notices]
        for _,kind,row in sorted(timeline,key=lambda item:item[0]):
            if kind=='notice':
                result.append(dict(role="system",content=row['text']))
                continue
            user_text = QQ_MEMBER_MENTION.sub("[提及了群成员]", row["user_text"])
            label = f"成员[{row['actor']}]"
            if name := names.get(row["actor"]):
                label += f"（{name}）"
            result.append(dict(role="user", content=f"{label}：{user_text}"))
            answer, _ = strip_media_receipts(row["answer"])
            if answer.strip():
                result.append(dict(role="assistant", content=answer.rstrip()))
            if row["media_sent"]:
                result.append(dict(role="system", content=_IMAGE_HISTORY_EVENT))
        return result, tuple(row["event"] for row in reversed(rows + older))

    def quoted_turn(self, scope, generation, event, now):
        with self.db() as db:
            return db.execute(
                "SELECT actor,user_text FROM turns WHERE scope=? AND generation=? AND event=? AND created<=?",
                (scope, generation, event, now),
            ).fetchone()

    def topic_anchor(self, scope, generation, *, actor, event, replied_event, since, now):
        """Return a quoted user turn, or this speaker's latest adjacent turn."""
        if replied_event and replied_event != event:
            quote = self.quoted_turn(scope, generation, replied_event, now)
            if quote:
                return quote['user_text'], None
        with self.db() as db:
            previous = db.execute(
                "SELECT created,user_text FROM turns WHERE scope=? AND generation=? AND actor=? AND event!=? "
                "AND created BETWEEN ? AND ? ORDER BY created DESC LIMIT 1",
                (scope, generation, actor, event, since, now),
            ).fetchone()
        return '', (previous['created'], previous['user_text']) if previous else None

    def recent_answer(self, scope, generation, actor, since):
        with self.db() as db:
            row = db.execute(
                "SELECT answer FROM turns WHERE scope=? AND generation=? AND actor=? AND created>=? "
                "ORDER BY created DESC LIMIT 1", (scope, generation, actor, since),
            ).fetchone()
        return strip_media_receipts(row["answer"])[0] if row else ""

    def commit(self, scope, generation, event, actor, text, answer):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT generation FROM groups WHERE scope=?", (scope,)).fetchone()
            if row is None or row[0] != generation:
                return False
            inserted = db.execute(
                "INSERT OR IGNORE INTO turns VALUES (?,?,?,?,?,?,?)",
                (scope, generation, event, actor, text[:4000], answer[:6000], time.time()))
            if inserted.rowcount:
                removed = db.execute(
                    "DELETE FROM turns WHERE rowid IN (SELECT rowid FROM turns WHERE scope=? "
                    "ORDER BY created DESC, rowid DESC LIMIT -1 OFFSET ?)", (scope, _HISTORY_CAP))
                # Duplicate deliveries must not advance the window. A fresh
                # history after reset automatically starts at phase zero.
                db.execute("UPDATE groups SET history_phase=CASE WHEN ? THEN "
                           "(history_phase+1) % ? ELSE 0 END WHERE scope=?",
                           (removed.rowcount, _HISTORY_STEP, scope))
            return True

    def identity(self, view):
        ident = identity_for(view)
        # Preserve existing private bond storage; unmatched official members get
        # isolated state until both endpoints prove control (never infer aliases).
        bond = str(view.user_id) if not view.is_group or view.platform == "onebot" else "member_"+hashlib.sha256(ident.encode()).hexdigest()[:24]
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO identities(identity,target,bond_user) VALUES (?,?,?)", (ident,ident,bond))
        return self.resolve(ident)

    def resolve(self, ident):
        with self.db() as db:
            row = db.execute("SELECT * FROM identities WHERE identity=?", (ident,)).fetchone()
            if row is None:
                raise ValueError("未知身份")
            origin = dict(row)
            target = db.execute("SELECT * FROM identities WHERE identity=?", (row["target"],)).fetchone()
        return dict(identity=ident, canonical=origin["target"], revision=origin["revision"],
                    bond_user=target["bond_user"] if target else origin["bond_user"])

    def begin_binding(self, ident, scope):
        code = secrets.token_hex(5)
        with self.db() as db:
            db.execute("DELETE FROM bindings WHERE expires<? OR origin=?", (time.time(),ident))
            db.execute("INSERT INTO bindings VALUES (?,?,?,?,?,?)", (code,ident,scope,"","",time.time()+600))
        return code

    def claim_binding(self, code, target):
        nonce = secrets.token_hex(5)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM bindings WHERE code=? AND expires>?", (code,time.time())).fetchone()
            if not row or row["target"] or row["origin"] == target:
                raise ValueError("绑定码已失效或已被认领，请在群里重新申请。")
            db.execute("UPDATE bindings SET target=?,nonce=? WHERE code=?", (target,nonce,code))
        return nonce

    def confirm_binding(self, ident, scope, code, nonce):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM bindings WHERE code=? AND origin=? AND scope=? AND nonce=? AND expires>? AND target!=''",
                             (code,ident,scope,nonce,time.time())).fetchone()
            if not row:
                raise ValueError("绑定确认不匹配或已过期。")
            # Keep origin facts and provisional bond intact; no destructive merge.
            db.execute("UPDATE identities SET target=?,revision=revision+1 WHERE identity=?", (row["target"],ident))
            db.execute("DELETE FROM bindings WHERE code=?", (code,))

    def unlink(self, ident):
        with self.db() as db:
            db.execute("UPDATE identities SET target=identity,revision=revision+1 WHERE identity=? OR target=?", (ident,ident))
            db.execute("DELETE FROM bindings WHERE origin=? OR target=?", (ident,ident))

    def add_fact(self, identity, scope, event, text, visibility, expected_revision, generation=None):
        if visibility not in ("private","source_group","public") or not text.strip():
            return False
        fid = hashlib.sha256(key(identity,scope,event,text).encode()).hexdigest()[:16]
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM identities WHERE identity=?", (identity,)).fetchone()
            if not row or row[0] != expected_revision:
                return False
            if generation is not None:
                g = db.execute("SELECT generation FROM groups WHERE scope=?", (scope,)).fetchone()
                if not g or g[0] != generation:
                    return False
            # A deleted id is a tombstone: old extraction cannot recreate it.
            persona_row=db.execute("SELECT config FROM groups WHERE scope=?",(scope,)).fetchone()
            source_persona=json.loads(persona_row[0]).get('persona','assistant') if persona_row else ''
            db.execute("INSERT OR IGNORE INTO facts(id,identity,scope,event,text,visibility,created,source_persona) VALUES (?,?,?,?,?,?,?,?)",
                       (fid,identity,scope,event,text.strip()[:300],visibility,time.time(),source_persona))
        return True

    def facts(self, identity, audience, scope=""):
        resolved = self.resolve(identity)
        with self.db() as db:
            rows = db.execute('''SELECT f.* FROM facts f JOIN identities i ON i.identity=f.identity
                WHERE i.target=? AND f.status='active' ORDER BY f.created DESC''', (resolved["canonical"],)).fetchall()
        # Filtering happens BEFORE ranking/prompt assembly. Do not search anyone
        # else's facts, including public facts, through a model-supplied user id.
        return [dict(r) for r in rows if audience == "private" or r["visibility"] == "public"
                or (r["visibility"] == "source_group" and r["scope"] == scope)][:30]

    def change_fact(self, identity, fid, *, delete=False, public=False):
        allowed = {f["id"] for f in self.facts(identity,"private")}
        if fid not in allowed:
            return False
        with self.db() as db:
            db.execute("UPDATE facts SET status=?,visibility=CASE WHEN ? THEN 'public' ELSE visibility END,revision=revision+1 WHERE id=?",
                       ("deleted" if delete else "active",int(public),fid))
            # Cancel all in-flight extraction on linked identities.
            db.execute("UPDATE identities SET revision=revision+1 WHERE target=?", (self.resolve(identity)["canonical"],))
        return True

    def _auto_available(self, db, scope, config, now, day):
        from .media_ledger import policy
        limits = policy()['values']
        for key, cap, interval in (
            (scope, config['auto_daily_cap'], config['cooldown']),
            ('__bot__', limits['auto_global_daily'], limits['auto_global_seconds']),
        ):
            count, last = db.execute(
                'SELECT COALESCE(SUM(CASE WHEN day=? THEN count ELSE 0 END),0), MAX(last) FROM quotas WHERE scope=?',
                (day, key),
            ).fetchone()
            if count >= cap or (last is not None and now - last < interval):
                return False
        return True

    def can_auto(self, scope, config, now=None):
        now = time.time() if now is None else now
        day = time.strftime('%Y-%m-%d',time.localtime(now))
        with self.db() as db:
            return self._auto_available(db,scope,config,now,day)

    def reserve_auto(self, scope, config, now=None):
        now = time.time() if now is None else now
        day = time.strftime('%Y-%m-%d',time.localtime(now))
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._auto_available(db,scope,config,now,day):
                return False
            for k in (scope,"__bot__"):
                db.execute("INSERT INTO quotas VALUES (?,?,1,?) ON CONFLICT(scope,day) DO UPDATE SET count=count+1,last=excluded.last", (k,day,now))
            db.execute("DELETE FROM quotas WHERE day<?", (time.strftime("%Y-%m-%d",time.localtime(now-7*86400)),))
        return True

    def delivery(self, scope, event, status, ticket=None):
        ticket = ticket or secrets.token_hex(12)
        with self.db() as db:
            db.execute("INSERT INTO deliveries VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status",
                       (ticket,scope,event,status,time.time()))
            db.execute("DELETE FROM deliveries WHERE created<?", (time.time()-30*86400,))
        return ticket


class Conflict(ValueError):
    def __init__(self,revision):
        self.revision=revision
        super().__init__('配置已变化，请刷新后重试')
