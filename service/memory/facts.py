"""Durable, evidence-backed memory with explicit revision and forgetting semantics."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
from pathlib import Path

from service.config import MOE_DIR
from service.paths import MEMORY_DB, private_sqlite_file
from service.storage.consolidate import BUSY_TIMEOUT_S as _BUSY_TIMEOUT_S, resolve as _resolve_db

log = logging.getLogger(__name__)

DB_PATH = MEMORY_DB            # was ~/.moe/facts.db (service/storage/consolidate.py)
# memory_settings row: this file has been rebuilt once with secure_delete on.
OLD_TEXT_CLEARED = 'old_text_cleared'
CATEGORIES = ('fact', 'preference', 'person', 'project', 'routine')
_CONTEXT_CHARS = 2400
_STOP = set('a an the i me my we our you your is are am was were be been do does did have has had to of for in on at with and or but it this that what which who how when where can could would should please remember recall know about tell said say'.split())


def _norm(text: str) -> str:
    return ' '.join(re.findall(r'\w+', text.casefold()))


def _key(text: str) -> str:
    return hashlib.sha256(_norm(text).encode()).hexdigest()


_PREF_FILLER = frozenset('prefer now actually rather than over instead really much usually always'.split())
_PREF_NEGATION = frozenset("not no never dont don doesnt longer anymore hate dislike stopped".split())


def preference_conflicts(new_text: str, old_text: str) -> bool:
    """Whether two preference statements are the same preference, or opposite
    ones, so that only the newer should stand. "I prefer tea in the morning" and
    "I prefer dark mode" are separate preferences and both stay."""
    def content(t):
        return {w for w in _norm(t).split() if w not in _STOP and w not in _PREF_FILLER
                and w not in _PREF_NEGATION}
    a, b = content(new_text), content(old_text)
    if not a or not b:
        return False
    overlap = a & b
    if a == b:
        return True
    neg_a = bool(set(_norm(new_text).split()) & _PREF_NEGATION)
    neg_b = bool(set(_norm(old_text).split()) & _PREF_NEGATION)
    if overlap and neg_a != neg_b:
        return True
    return len(overlap) / len(a | b) >= 0.6


class SuppressionView:
    """FactStore's suppression rules over one read of memory_suppression."""

    def __init__(self, rows):
        self.sources, self.quotes, self.fragments = set(), set(), {}
        for kind, value in rows:
            if kind == 'source':
                self.sources.add(value)
            elif kind == 'quote':
                self.quotes.add(value)
            elif kind.startswith('fragment:'):
                try:
                    self.fragments.setdefault(int(kind.split(':')[1]), set()).add(value)
                except ValueError:
                    continue

    def source(self, source_type, source_id):
        return f'{source_type}:{source_id}' in self.sources

    def text(self, text):
        # Old suppression hashes remain effective after the migration.
        if self.quotes and any(_key(q) in self.quotes for q in [text, *re.split(r'[.!?\n]+', text)] if q.strip()):
            return True
        if not self.fragments:
            return False
        words = _norm(text).split()
        for n, hashes in self.fragments.items():
            for i in range(len(words) - n + 1):
                if hashlib.sha256(' '.join(words[i:i+n]).encode()).hexdigest() in hashes:
                    return True
        return False


# Public name retained for existing callers and migrated evidence fixtures.
key = _key


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def terms(text: str) -> list[str]:
    return list(dict.fromkeys(t for t in _norm(text).split() if len(t) > 1 and t not in _STOP))[:20]


def names_all_terms(query: str, text: str) -> bool:
    """What `forget` counts as a match: every meaningful word of the query, as a whole word."""
    tokens, words = terms(query), _norm(text).split()
    return bool(tokens) and all(t in words for t in tokens)


def fts_query(text: str) -> str:
    return ' OR '.join('"' + t + '"' for t in terms(text))


def _clean(text: str) -> str:
    return text.strip().strip('\"\'').strip()


def claim_slot(text: str) -> tuple[str, str]:
    """Only literal grammatical subjects; names are never merged into people.
    (`_norm` drops punctuation, so "I'm" reads "i m".) The wider phrasings need a
    place or an organisation after them, so "I joined a book club", "I study
    piano" and "I moved to the night shift" claim nothing."""
    value = _norm(text)
    for pattern, predicate in ((r'i (?:now )?live\b', 'residence'),
                               (r'i (?:now )?work\b(?! ?out\b)', 'employment'),   # "I work out daily" is no job
                               (r'my name is\b', 'name'),
                               (r'i (?:now )?prefer\b', 'preference'),
                               (r'my (?:employer|company) is\b', 'employment'),
                               (r'my school is\b', 'school'),
                               (r'i (?:now )?study at\b', 'school'),
                               (r'i m an? (?:\w+ )?student at\b', 'school')):
        if re.match(pattern, value):
            return 'user', predicate
    # Phrasings that need a capitalised name right after them, read from the text
    # itself (case matters only for that name).
    raw = re.sub(r"\s+", " ", text.strip().replace("\u2019", "'"))
    for pattern, predicate in ((r"[Ii](?:'m| am) an? (?:[\w-]+ ){0,2}(?:engineer|developer|designer|manager|"
                                r"director|analyst|scientist|researcher|consultant|teacher|professor|intern|"
                                r"associate|specialist|architect|writer|editor|accountant) (?:at|for) [A-Z]",
                                'employment'),
                               (r"[Ii] (?:just )?started (?:working )?at [A-Z]", 'employment'),
                               (r"[Ii] (?:just )?(?:moved|relocated) to (?:the )?[A-Z]", 'residence'),
                               (r"[Ii](?:'m| am) (?:now )?(?:living|based) in [A-Z]", 'residence'),
                               (r"[Mm]y home is in [A-Z]", 'residence')):
        if re.match(pattern, raw):
            return 'user', predicate
    return '', ''


def secure_delete_fts(db, table):
    """Make a search index remove a deleted row's words from its segments.

    Without this FTS5 only records that the row is gone, and the words stay in
    the file until some later merge. The setting is kept in the index's own
    config. SQLite before 3.42 does not know it: the index then works as it did.
    """
    try:
        db.execute(f"INSERT INTO {table}({table},rank) VALUES('secure-delete',1)")
    except sqlite3.OperationalError as exc:
        if 'no such module' in str(exc):
            raise


class FactStore:
    def __init__(self, path: Path = DB_PATH):
        self.path = _resolve_db("facts", path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        private_sqlite_file(self.path)
        # harbor_memory.db is shared with mail memory: wait out its writes (BUSY_TIMEOUT_S).
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=_BUSY_TIMEOUT_S)
        self._db.row_factory = sqlite3.Row
        # A forgotten memory's words are overwritten in the file, not only
        # unlinked from the row. Per connection; this store does the deletes.
        self._db.execute('PRAGMA secure_delete=ON')
        self._db.execute('PRAGMA cache_size=-1000')
        self._lock = threading.RLock()
        self._fts = True
        # DDL and data migration share one rollback boundary. Legacy provenance
        # stays unknown: migration does not claim that old rows were user quotes.
        with self._write():
            statements = [
                '''CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, text TEXT NOT NULL,
                   category TEXT NOT NULL DEFAULT 'fact', session_id TEXT, created_at REAL NOT NULL,
                   updated_at REAL NOT NULL, last_used REAL, use_count INTEGER NOT NULL DEFAULT 0,
                   pinned INTEGER NOT NULL DEFAULT 0)''',
                '''CREATE TABLE IF NOT EXISTS memory_evidence(id INTEGER PRIMARY KEY, fact_id INTEGER NOT NULL,
                   source_type TEXT NOT NULL, source_id TEXT NOT NULL, session_id TEXT, turn_idx INTEGER,
                   quote TEXT NOT NULL, observed_at REAL NOT NULL, label TEXT NOT NULL DEFAULT '',
                   UNIQUE(fact_id,source_type,source_id,quote))''',
                'CREATE INDEX IF NOT EXISTS evidence_fact ON memory_evidence(fact_id)',
                'CREATE TABLE IF NOT EXISTS memory_suppression(kind TEXT,value TEXT,PRIMARY KEY(kind,value))',
                'CREATE TABLE IF NOT EXISTS memory_settings(name TEXT PRIMARY KEY,value TEXT NOT NULL)',
                '''CREATE TABLE IF NOT EXISTS memory_revisions(old_id INTEGER NOT NULL,new_id INTEGER NOT NULL,
                   created_at REAL NOT NULL,PRIMARY KEY(old_id,new_id))''',
                'CREATE TABLE IF NOT EXISTS memory_schema(version INTEGER NOT NULL)',
            ]
            for statement in statements:
                self._db.execute(statement)
            version = self._db.execute('SELECT MAX(version) FROM memory_schema').fetchone()[0]
            if version is not None and version > 2:
                raise ValueError('Memory schema is newer than this service')
            columns = {r['name'] for r in self._db.execute('PRAGMA table_info(facts)')}
            for name, spec in {
                'status': "TEXT NOT NULL DEFAULT 'active'", 'origin': "TEXT NOT NULL DEFAULT 'legacy'",
                'fact_key': "TEXT NOT NULL DEFAULT ''", 'observed_at': 'REAL NOT NULL DEFAULT 0',
                'explanation': "TEXT NOT NULL DEFAULT ''", 'subject': "TEXT NOT NULL DEFAULT ''",
                'predicate': "TEXT NOT NULL DEFAULT ''", 'object': "TEXT NOT NULL DEFAULT ''",
                'reviewed': 'INTEGER NOT NULL DEFAULT 0',
            }.items():
                if name not in columns:
                    self._db.execute(f'ALTER TABLE facts ADD COLUMN {name} {spec}')
            evidence_columns = {r['name'] for r in self._db.execute('PRAGMA table_info(memory_evidence)')}
            for name in ('source_fingerprint', 'extractor_version'):
                if name not in evidence_columns:
                    self._db.execute(f"ALTER TABLE memory_evidence ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            for r in self._db.execute("SELECT id,text,updated_at FROM facts WHERE fact_key='' AND status!='forgotten'").fetchall():
                self._db.execute('UPDATE facts SET fact_key=?,observed_at=? WHERE id=?',
                                 (_key(r['text']), r['updated_at'], r['id']))
            # Separate table name allows upgrading previous FTS layouts safely.
            try:
                self._db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fact_fts USING fts5(text,category,tokenize='porter unicode61')")
                self._db.execute('''CREATE TRIGGER IF NOT EXISTS memory_fact_ai AFTER INSERT ON facts BEGIN
                    INSERT INTO memory_fact_fts(rowid,text,category) VALUES(new.id,new.text,new.category); END''')
                self._db.execute('''CREATE TRIGGER IF NOT EXISTS memory_fact_au AFTER UPDATE ON facts BEGIN
                    DELETE FROM memory_fact_fts WHERE rowid=old.id;
                    INSERT INTO memory_fact_fts(rowid,text,category) VALUES(new.id,new.text,new.category); END''')
                self._db.execute('''CREATE TRIGGER IF NOT EXISTS memory_fact_ad AFTER DELETE ON facts BEGIN
                    DELETE FROM memory_fact_fts WHERE rowid=old.id; END''')
                self._db.execute('''INSERT INTO memory_fact_fts(rowid,text,category)
                    SELECT id,text,category FROM facts WHERE id NOT IN (SELECT rowid FROM memory_fact_fts)''')
                secure_delete_fts(self._db, 'memory_fact_fts')
            except sqlite3.OperationalError as exc:
                if 'no such module' not in str(exc):
                    raise
                self._fts = False
            self._db.execute('DELETE FROM memory_schema')
            self._db.execute('INSERT INTO memory_schema VALUES(2)')
        self._clear_old_text()

    def _clear_old_text(self):
        """Once per database, rebuild the search index and the file.

        secure_delete only covers what this store removes from now on. What an
        earlier build forgot still sits in free pages, in the unused space of
        live pages and in old index segments, and so does every stale copy it
        left of text that is forgotten later. Someone else holding the file just
        puts this off to the next start, without delaying this one much."""
        if self.setting(OLD_TEXT_CLEARED):
            return
        with self._lock:
            try:
                self._db.execute('PRAGMA busy_timeout=250')
                if self._fts:
                    with self._write():
                        self._db.execute("INSERT INTO memory_fact_fts(memory_fact_fts) VALUES('rebuild')")
                self._db.execute('VACUUM')
            except sqlite3.Error as exc:
                log.warning('fact store: old text not cleared yet: %s', exc)
                return
            finally:
                self._db.execute(f'PRAGMA busy_timeout={int(_BUSY_TIMEOUT_S * 1000)}')   # connect's
        self.set_setting(OLD_TEXT_CLEARED, True)

    @contextmanager
    def _write(self):
        with self._lock:
            self._db.execute('SAVEPOINT memory_write')
            try:
                yield
                self._db.execute('RELEASE SAVEPOINT memory_write')
            except BaseException:
                self._db.execute('ROLLBACK TO SAVEPOINT memory_write')
                self._db.execute('RELEASE SAVEPOINT memory_write')
                raise

    def setting(self, name, default=None):
        with self._lock:
            row = self._db.execute('SELECT value FROM memory_settings WHERE name=?', (name,)).fetchone()
        return json.loads(row['value']) if row else default

    def set_setting(self, name, value):
        with self._write():
            self._db.execute('INSERT OR REPLACE INTO memory_settings VALUES(?,?)', (name, json.dumps(value)))

    def _blocked(self, kind, value):
        return self._db.execute('SELECT 1 FROM memory_suppression WHERE kind=? AND value=?', (kind, value)).fetchone() is not None

    def suppressed_source(self, source_type, source_id):
        with self._lock:
            return self._blocked('source', f'{source_type}:{source_id}')

    def suppressed_text(self, text):
        return self.suppression_view().text(text)

    def suppression_view(self):
        """Every suppression key read in one query, for a caller that checks many rows (a
        recall search): it used to cost 2-4 queries a row plus a re-read of every
        fragment hash per row. A snapshot: a forget during the search applies next time."""
        with self._lock:
            rows = self._db.execute('SELECT kind,value FROM memory_suppression').fetchall()
        return SuppressionView(rows)

    def add(self, text, category='fact', session_id=None, pinned=False, *, origin='explicit',
            status='active', evidence=None, explanation='', subject='', predicate='', object=''):
        text = _clean(text)
        if not text or len(text) > 1000 or category not in CATEGORIES:
            raise ValueError('A memory needs 1-1000 characters and a valid category')
        # 'mail': mail memory's profile facts (service/mail_memory/profile_facts.py), used
        # without review by the user's choice (2026-10-28), so they keep the status given.
        if origin not in ('explicit', 'automatic', 'historical', 'connection', 'mail') or status not in ('active', 'proposed'):
            raise ValueError('Invalid memory origin or status')
        evidence = evidence or []
        if origin != 'explicit' and not evidence:
            raise ValueError('Extracted memory requires evidence')
        now = time.time()
        observed = max((float(e.get('observed_at', now)) for e in evidence), default=now)
        if not math.isfinite(observed):
            raise ValueError('Invalid observation time')
        for e in evidence:
            if not e.get('source_type') or not e.get('source_id') or not e.get('quote'):
                raise ValueError('Incomplete memory evidence')
        subject, predicate = (subject, predicate) if subject else claim_slot(text)
        key = _key(text)
        with self._write():
            if any(e.get('session_id') and self._blocked('session', e['session_id']) for e in evidence):
                return {'id': None, 'suppressed': True, 'updated': False}
            if origin != 'explicit' and (self._blocked('fact', key) or self.suppressed_text(text) or
                    any(self.suppressed_source(e['source_type'], e['source_id']) or self.suppressed_text(e['quote']) for e in evidence)):
                return {'id': None, 'suppressed': True, 'updated': False}
            if origin == 'explicit':
                # A new explicit save is permitted, but never unblocks old sources.
                self._db.execute("DELETE FROM memory_suppression WHERE kind='fact' AND value=?", (key,))
            if origin in ('connection', 'historical'):
                status = 'proposed'
            if origin == 'automatic' and subject and predicate and self._slot_conflict(
                    subject, predicate, key, text):
                status = 'proposed'
                explanation = explanation or 'May update an existing memory. Review which statement is current.'
            prior = self._db.execute("SELECT * FROM facts WHERE fact_key=? AND status IN ('active','proposed','deferred') ORDER BY id LIMIT 1", (key,)).fetchone()
            updated = prior is not None
            if prior:
                fid = prior['id']
                if origin == 'explicit':
                    self._db.execute("UPDATE facts SET status='active',origin='explicit',reviewed=1,updated_at=?,observed_at=?,pinned=MAX(pinned,?) WHERE id=?", (now, observed, int(pinned), fid))
            else:
                fid = self._db.execute('''INSERT INTO facts(text,category,session_id,created_at,updated_at,
                    pinned,status,origin,fact_key,observed_at,explanation,subject,predicate,object,reviewed)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (text, category, session_id, now, now, int(pinned), status, origin, key, observed,
                     explanation, subject, predicate, object, int(origin == 'explicit'))).lastrowid
            for e in evidence:
                self._db.execute('''INSERT OR IGNORE INTO memory_evidence(fact_id,source_type,source_id,
                    session_id,turn_idx,quote,observed_at,label,source_fingerprint,extractor_version)
                    VALUES(?,?,?,?,?,?,?,?,?,?)''',
                    (fid, e['source_type'], e['source_id'], e.get('session_id'), e.get('turn_idx'),
                     e['quote'][:6000], float(e.get('observed_at', now)), e.get('label', '')[:300],
                     e.get('source_fingerprint', ''), e.get('extractor_version', '')))
            return {'id': fid, 'text': text, 'updated': updated, 'status': self.get(fid)['status']}

    def get(self, fid):
        with self._lock:
            row = self._db.execute('SELECT * FROM facts WHERE id=?', (fid,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result['evidence'] = [dict(r) for r in self._db.execute('SELECT * FROM memory_evidence WHERE fact_id=? ORDER BY observed_at,id', (fid,))]
            result['supersedes'] = [r[0] for r in self._db.execute('SELECT old_id FROM memory_revisions WHERE new_id=?', (fid,))]
            result['superseded_by'] = [r[0] for r in self._db.execute('SELECT new_id FROM memory_revisions WHERE old_id=?', (fid,))]
            return result

    def all(self, limit=500, *, status='active'):
        with self._lock:
            return [dict(r) for r in self._db.execute('SELECT * FROM facts WHERE status=? ORDER BY pinned DESC,updated_at DESC,id DESC LIMIT ?', (status, max(1, min(1000, limit))))]

    def search(self, query, limit=30, *, status='active'):
        tokens = terms(query)
        if not tokens:
            return []
        with self._lock:
            if self._fts:
                return [dict(r) for r in self._db.execute('''SELECT f.* FROM memory_fact_fts
                    JOIN facts f ON f.id=memory_fact_fts.rowid WHERE memory_fact_fts MATCH ? AND f.status=?
                    ORDER BY bm25(memory_fact_fts),f.pinned DESC,f.observed_at DESC,f.id DESC LIMIT ?''',
                    (fts_query(query), status, max(1, min(1000, limit))))]
            rows = [dict(r) for r in self._db.execute('SELECT * FROM facts WHERE status=?', (status,))]
        ranked = [(sum(t in _norm(r['text']).split() for t in tokens), r) for r in rows]
        return [r for score, r in sorted(ranked, key=lambda item: (item[0], item[1]['pinned'], item[1]['observed_at']), reverse=True) if score][:limit]

    def touch(self, ids):
        with self._write():
            self._db.executemany("UPDATE facts SET last_used=?,use_count=use_count+1 WHERE id=? AND status='active'", [(time.time(), i) for i in ids])

    def _suppress(self, row):
        self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('fact', row['fact_key']))
        quotes = [row['text']]
        for e in self._db.execute('SELECT * FROM memory_evidence WHERE fact_id=?', (row['id'],)).fetchall():
            self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('source', f"{e['source_type']}:{e['source_id']}"))
            quotes.append(e['quote'])
        for quote in quotes:
            count = len(_norm(quote).split())
            if count:
                self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', (f'fragment:{count}', _key(quote)))
                self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('quote', _key(quote)))

    def delete(self, fid):
        with self._write():
            row = self.get(fid)
            if not row or row['status'] == 'forgotten':
                return False
            if self._fts:
                # Set when the store opens too; again here so that no forget can run on an
                # index whose secure-delete was lost (a rebuilt or restored file).
                secure_delete_fts(self._db, 'memory_fact_fts')
            # Forget the entire correction family, including historical wording.
            pending, visited = [fid], set()
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                r = self.get(current)
                if not r:
                    continue
                pending += r['supersedes'] + r['superseded_by']
                self._suppress(r)
                self._db.execute('DELETE FROM memory_evidence WHERE fact_id=?', (current,))
                self._db.execute("UPDATE facts SET text='',explanation='',subject='',predicate='',object='',status='forgotten',pinned=0 WHERE id=?", (current,))
            return True

    def delete_unchanged(self, fid, updated_at=None):
        """delete(fid), only if the memory is still the active version the caller showed
        (`updated_at`, when given): "changed" when it was edited, saved again or replaced
        since; False when it is already gone."""
        with self._write():
            row = self._db.execute('SELECT status,updated_at FROM facts WHERE id=?', (fid,)).fetchone()
            if not row or row['status'] == 'forgotten':
                return False
            # With a version (the Memory window's Forget of an active memory): a memory
            # replaced since (superseded, or back under review) is kept, since forgetting
            # it now would take its whole correction family, the newer words included; so
            # is one edited or saved again. A version that isn't a number never matches.
            # Without one (Forget on a correction or a proposal in the lists) it goes.
            if updated_at is not None and (row['status'] != 'active'
                                           or not abs(float(row['updated_at']) - float(updated_at)) <= 1e-3):
                return 'changed'
            return self.delete(fid)

    def delete_only_match(self, query):
        """`forget`'s rule: delete when exactly ONE memory has every word of the query (with its
        correction history); when none or several do, delete nothing. Returns the matches."""
        if not terms(query):
            return []
        with self._write():
            targets = [r for r in self.search(query, 1000) if names_all_terms(query, r['text'])]
            if len(targets) == 1:
                self.delete(targets[0]['id'])
            return targets

    def delete_picked(self, fid, listed):
        """Delete memory `fid`, the one the person picked from `listed` (the ids forget listed last
        turn), only if every listed memory is still active. Returns "forgot"; "already" when `fid` was
        forgotten and the others are untouched (a retried turn that had forgotten it); otherwise
        "changed" (a correction, anything else), deleting nothing."""
        with self._write():
            if fid not in listed:
                return "changed"
            status = {i: (r := self.get(i)) and r['status'] for i in listed}
            others = all(status[i] == 'active' for i in listed if i != fid)
            if others and status[fid] == 'active':
                return "forgot" if self.delete(fid) else "changed"
            return "already" if others and status[fid] == 'forgotten' else "changed"

    def delete_matching(self, query):
        tokens = terms(query)
        if not tokens:
            return 0
        targets = [r for r in self.search(query, 1000) if names_all_terms(query, r['text'])]
        with self._write():
            return sum(self.delete(r['id']) for r in targets)

    def edit(self, fid, text, category=None):
        """The user's own rewrite of an active memory, in place: the id stays, so the
        Memory window (and anything else holding the id) keeps pointing at it. The fact becomes
        the user's (pinned, reviewed), so no background extractor replaces it; its
        origin stays, so a fact learned from mail stays local. The old wording is blocked
        for extractors (its fact key and whole-sentence key, not fragments: the new
        wording may contain the old), and the search index forgets it (secure-delete).
        Its sources are not blocked: an edit is a correction, not a forget. The old
        explanation and object go, since they may repeat the old wording; the evidence
        rows stay, as the record of where it came from, and Forget is what removes them.
        A rewording that no longer names a slot ("Employer: X" for "I work at X") keeps
        the slot it had."""
        text = _clean(text or '')
        if not text or len(text) > 1000:
            raise ValueError('A memory needs 1-1000 characters')
        if category is not None and category not in CATEGORIES:
            raise ValueError('Invalid memory category')
        with self._write():
            row = self.get(fid)
            if not row or row['status'] != 'active':
                return None
            category = category or row['category']
            key = _key(text)
            if key != row['fact_key']:
                other = self._db.execute(
                    "SELECT id FROM facts WHERE fact_key=? AND id!=? AND status IN ('active','proposed','deferred')",
                    (key, fid)).fetchone()
                if other:
                    raise ValueError('That memory is already saved')
                self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('fact', row['fact_key']))
                # The old wording only (its fact key): a correction, not a forget. No quote
                # key, which would block every sentence of its email or chat turn too; its
                # sources stay open, so a person or other fact from them is still learned.
                # Typing the old words again later is the user's own save, as with add().
                self._db.execute("DELETE FROM memory_suppression WHERE kind='fact' AND value=?", (key,))
            if self._fts:
                secure_delete_fts(self._db, 'memory_fact_fts')
            subject, predicate = claim_slot(text)
            if not subject:
                subject, predicate = row['subject'], row['predicate']
            # Mail memory reads its own marker in the explanation (profile_facts.learned_from_mail).
            mail_marker = 'Learned from your mail'
            explanation = mail_marker + '.' if row['explanation'].startswith(mail_marker) else ''
            self._db.execute('''UPDATE facts SET text=?,category=?,fact_key=?,subject=?,predicate=?,
                object='',explanation=?,pinned=1,reviewed=1,updated_at=? WHERE id=?''',
                (text, category, key, subject, predicate, explanation, time.time(), fid))
            return self.get(fid)

    def overview_rows(self):
        """Every active memory with what the Memory overview shows of its sources:
        the newest evidence's type and time, the evidence count, and every source type
        behind it. One read; no quote leaves this method."""
        with self._lock:
            rows = [dict(r) for r in self._db.execute(
                "SELECT * FROM facts WHERE status='active' ORDER BY pinned DESC,updated_at DESC,id DESC")]
            evidence = {}
            for e in self._db.execute(
                    '''SELECT e.fact_id,e.source_type,e.observed_at FROM memory_evidence e
                       JOIN facts f ON f.id=e.fact_id WHERE f.status='active' ORDER BY e.observed_at,e.id'''):
                evidence.setdefault(e['fact_id'], []).append((e['source_type'], e['observed_at']))
        for row in rows:
            items = evidence.get(row['id'], [])
            row['evidence_count'] = len(items)
            row['source_types'] = sorted({kind for kind, _ in items})
            row['latest_source'] = items[-1] if items else None
        return rows

    def set_pinned(self, fid, pinned):
        with self._write():
            return bool(self._db.execute("UPDATE facts SET pinned=? WHERE id=? AND status='active'", (int(pinned), fid)).rowcount)

    def _supersede(self, old, new_id):
        if old['id'] == new_id:
            raise ValueError('A memory cannot replace itself')
        self._suppress(old)
        self._db.execute("UPDATE facts SET status='superseded',pinned=0 WHERE id=?", (old['id'],))
        self._db.execute('INSERT OR IGNORE INTO memory_revisions VALUES(?,?,?)', (old['id'], new_id, time.time()))

    def review(self, fid, decision, text=None, *, supersedes_id=None):
        with self._write():
            row = self.get(fid)
            if not row or row['status'] not in ('active', 'proposed', 'deferred'):
                raise ValueError('Memory is unavailable for review')
            if decision == 'reject':
                self.delete(fid)
                return {'id': fid, 'status': 'forgotten'}
            if decision == 'later' and row['status'] in ('proposed', 'deferred'):
                self._db.execute("UPDATE facts SET status='deferred',reviewed=1 WHERE id=?", (fid,))
                return self.get(fid)
            if decision == 'edit':
                replacement = _clean(text or '')
                if not replacement or len(replacement) > 1000:
                    raise ValueError('A correction needs 1-1000 characters')
                other = None
                if supersedes_id is not None and supersedes_id != fid:
                    other = self.get(supersedes_id)
                    if not other or other['status'] != 'active':
                        raise ValueError('Choose an active memory to replace')
                if _key(replacement) == row['fact_key']:
                    return self.review(fid, 'confirm', supersedes_id=supersedes_id) if other else self.get(fid)
                # Hide the old version before add() so a duplicate cannot bind
                # the replacement to the record being superseded.
                self._db.execute("UPDATE facts SET status='superseded' WHERE id=?", (fid,))
                result = self.add(replacement, row['category'], pinned=bool(row['pinned'] or (other and other['pinned'])))
                self._supersede(row, result['id'])
                if other and other['id'] != result['id']:
                    self._supersede(other, result['id'])
                return self.get(result['id'])
            if decision == 'confirm':
                pinned = row['pinned']
                if supersedes_id is not None:
                    old = self.get(supersedes_id)
                    if not old or old['status'] != 'active' or supersedes_id == fid:
                        raise ValueError('Choose an active memory to replace')
                    pinned = max(pinned, old['pinned'])
                    self._supersede(old, fid)
                self._db.execute("UPDATE facts SET status='active',reviewed=1,pinned=?,updated_at=? WHERE id=?", (pinned, time.time(), fid))
                return self.get(fid)
            raise ValueError('Invalid review decision')

    def _slot_conflict(self, subject, predicate, key, text):
        """An active fact in the same slot that this one would update. Most slots
        hold one value (home, employer). 'preference' holds many: a new
        preference only conflicts with one it repeats or contradicts."""
        rows = self._db.execute(
            "SELECT text FROM facts WHERE status='active' AND subject=? AND predicate=? AND fact_key!=?",
            (subject, predicate, key)).fetchall()
        if predicate == 'preference':
            return any(preference_conflicts(text, r['text']) for r in rows)
        return bool(rows)

    def slot_facts(self, subject, predicate):
        """Live facts (active, proposed or deferred) that fill one slot, e.g. the user's
        employment, including older rows saved before their phrasing had a slot."""
        with self._lock:
            rows = [dict(r) for r in self._db.execute(
                "SELECT * FROM facts WHERE status IN ('active','proposed','deferred') AND "
                "((subject=? AND predicate=?) OR subject='')", (subject, predicate))]
        return [r for r in rows if (r['subject'], r['predicate']) == (subject, predicate)
                or (not r['subject'] and claim_slot(r['text']) == (subject, predicate))]

    def retire_slot(self, subject, predicate, *, keep_id):
        """Supersede mail-learned facts for a slot that the user never reviewed, in
        favour of `keep_id`: a newer email naming a new employer replaces the old
        one. Facts the user stated or confirmed are never touched here."""
        with self._write():
            rows = self._db.execute(
                "SELECT * FROM facts WHERE subject=? AND predicate=? AND status IN ('active','proposed') "
                "AND reviewed=0 AND pinned=0 AND origin IN ('mail','historical','connection') AND id!=?",
                (subject, predicate, keep_id)).fetchall()
            for row in rows:
                # Only this wording is blocked, not its emails: the same email may also
                # support another fact (a person, a service) that must stay possible.
                self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('fact', row['fact_key']))
                self._db.execute("UPDATE facts SET status='superseded',pinned=0 WHERE id=?", (row['id'],))
                self._db.execute('INSERT OR IGNORE INTO memory_revisions VALUES(?,?,?)', (row['id'], keep_id, time.time()))
            return len(rows)

    def forget_source(self, source_type, *, prefix='', forget_reviewed=None):
        """Forget what rests only on `source_type` evidence (with a source id starting
        `prefix`, e.g. one mail account), one row at a time.

        Unlike `delete`, this never follows a correction chain: a mail fact the user
        corrected ("no, I work at Beta") is forgotten, but the user's correction, and
        any other row in the family, stays exactly as it is. Facts that are the user's
        own word (explicit, captured from chat, saved by an older build) keep their
        row and lose only that evidence; so do facts the user confirmed, unless
        `forget_reviewed(row)` says it may go (the user's own "forget everything from
        mail" passes one that accepts only rows that were learned from mail).
        Every removed source and quote is suppressed, so the same emails can't
        bring it back."""
        forgotten = removed = 0

        def matches(e):
            return e['source_type'] == source_type and e['source_id'].startswith(prefix)
        with self._write():
            ids = [r[0] for r in self._db.execute(
                'SELECT DISTINCT fact_id FROM memory_evidence WHERE source_type=? AND substr(source_id,1,?)=?',
                (source_type, len(prefix), prefix))]
            for fid in ids:
                row = self.get(fid)
                if not row or row['status'] == 'forgotten':
                    continue
                mine = [e for e in row['evidence'] if matches(e)]
                others = [e for e in row['evidence'] if not matches(e)]
                users = row['origin'] in ('explicit', 'automatic', 'legacy') or (
                    row['reviewed'] and not (forget_reviewed and forget_reviewed(row)))
                for e in mine:
                    self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)',
                                     ('source', f"{e['source_type']}:{e['source_id']}"))
                    if _norm(e['quote']):
                        self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)',
                                         ('quote', _key(e['quote'])))
                    removed += self._db.execute('DELETE FROM memory_evidence WHERE id=?', (e['id'],)).rowcount
                if users or others:
                    continue
                # This row only: its wording is blocked, the rest of its family is untouched.
                self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('fact', row['fact_key']))
                self._db.execute("UPDATE facts SET text='',explanation='',subject='',predicate='',object='',"
                                 "status='forgotten',pinned=0 WHERE id=?", (fid,))
                forgotten += 1
        return {'forgotten': forgotten, 'evidence_removed': removed}

    def source_counts(self, source_type):
        """Facts resting on `source_type` evidence, by status. Counts only."""
        with self._lock:
            return {r['status']: r['n'] for r in self._db.execute(
                '''SELECT f.status, COUNT(DISTINCT f.id) n FROM facts f JOIN memory_evidence e ON e.fact_id=f.id
                   WHERE e.source_type=? GROUP BY f.status''', (source_type,))}

    def mail_only(self, fid):
        """True for a fact learned from mail: it stays local (profile.mail_facts_may_go),
        never a cloud model. An origin-'mail' row is local whatever its evidence (a
        confirmed one keeps its row after its account leaves, with no evidence left);
        a 'historical' row is local unless something other than mail supports it."""
        with self._lock:
            row = self._db.execute('SELECT origin FROM facts WHERE id=?', (fid,)).fetchone()
            if not row or row['origin'] not in ('mail', 'historical'):
                return False
            if row['origin'] == 'mail':
                return True
            kinds = {r[0] for r in self._db.execute('SELECT DISTINCT source_type FROM memory_evidence WHERE fact_id=?', (fid,))}
        return not (kinds - {'mail'})

    def bind_source(self, request_id, session_id, turn_idx):
        """Attach synchronous saves to their eventual persisted user turn."""
        with self._write():
            source_id = f'{session_id}:{turn_idx}'
            if self.suppressed_source('user_request', request_id):
                self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('source', 'conversation:' + source_id))
            self._db.execute("UPDATE OR IGNORE memory_evidence SET source_type='conversation',source_id=?,session_id=?,turn_idx=? WHERE source_type='user_request' AND source_id=?", (source_id, session_id, turn_idx, request_id))

    def remove_session(self, sid):
        with self._write():
            self._db.execute('INSERT OR IGNORE INTO memory_suppression VALUES(?,?)', ('session', sid))
            ids = [r[0] for r in self._db.execute('SELECT DISTINCT fact_id FROM memory_evidence WHERE session_id=?', (sid,))]
            self._db.execute('DELETE FROM memory_evidence WHERE session_id=?', (sid,))
            for fid in ids:
                row = self.get(fid)
                if not row['evidence'] and row['origin'] != 'explicit' and not row['pinned'] and not (row['status'] == 'active' and row['reviewed']):
                    # Session deletion is source retention, not a request to
                    # forget explicit corrections elsewhere in the family.
                    self._suppress(row)
                    self._db.execute("UPDATE facts SET text='',explanation='',subject='',predicate='',object='',status='forgotten',pinned=0 WHERE id=?", (fid,))

    def count(self):
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM facts WHERE status='active'").fetchone()[0]


store = FactStore()


def memory_context_block(max_chars=_CONTEXT_CHARS, query='', *, mail_facts=False):
    if not query.strip():
        return ''
    from service.memory.retrieval import retrieve, render_context
    return render_context(retrieve(query, facts=store, include_passages=bool(query.strip()),
                                   mail_facts=mail_facts), max_chars=max_chars)
