"""What Harbor knows about you: the active memories, grouped for the Memory window.

Read-only over the fact store. Each fact says where it came from (a source pill:
Ask, Mail, Messages, Notes or Calendar, with the date) and how sure Harbor is.
Facts learned only from mail follow `retrieval.mail_facts_allowed`, the same rule
recall uses: a caller that hasn't opted in never sees them, in any group.
"""
from __future__ import annotations

import re
import time

from service.memory.facts import names_all_terms, terms

GROUPS = (
    ('people', 'People'),
    ('work', 'Projects & Work'),
    ('preferences', 'Preferences & Habits'),
    ('commitments', 'Commitments & Dates'),
    ('mail', 'Learned from Mail'),
    # Facts that fit none of the five: shown, never dropped. Listed only when not empty.
    ('other', 'Other'),
)
GROUP_KEYS = tuple(key for key, _ in GROUPS)

SOURCE_TITLES = {'ask': 'Ask', 'mail': 'Mail', 'messages': 'Messages', 'notes': 'Notes', 'calendar': 'Calendar'}
# Evidence source types as the stores write them, to the five the window shows.
_SOURCE_KINDS = {
    'conversation': 'ask', 'user_request': 'ask', 'chat': 'ask',
    'mail': 'mail', 'email': 'mail',
    'messages': 'messages', 'imessage': 'messages', 'sms': 'messages',
    'notes': 'notes', 'note': 'notes',
    'calendar': 'calendar', 'event': 'calendar',
}

# "may" only before a day number (below): "I may move" is no date.
_MONTHS = ('jan feb mar apr jun jul aug sep sept oct nov dec january february march april june july '
           'august september october november december').split()
_DAYS = 'monday tuesday wednesday thursday friday saturday sunday tomorrow tonight weekly monthly'.split()
_COMMITMENT_WORDS = ('deadline due birthday anniversary appointment meeting exam midterm renew renewal '
                     'expires expiry reservation booked flight interview rent').split()
_DATE_PATTERN = re.compile(r'\b\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}(?::\d{2})?\s?(?:am|pm)\b',
                           re.IGNORECASE)
_SLOTS_PEOPLE = {'name', 'residence'}
_SLOTS_WORK = {'employment', 'school'}


def source_type(row: dict) -> str:
    """Where a memory came from, as one of the five pills: its newest evidence, or
    where it was saved when no evidence is left (a statement made in Ask)."""
    latest = row.get('latest_source')
    if latest:
        kind = _SOURCE_KINDS.get(str(latest[0]).casefold())
        if kind:
            return kind
    if row.get('origin') == 'mail':
        return 'mail'
    return 'ask'


def source_label(row: dict) -> str:
    """"Mail · Dec 12": the pill's words, local time."""
    latest = row.get('latest_source')
    when = (latest[1] if latest else None) or row.get('observed_at') or row.get('created_at') or 0
    try:
        t = time.localtime(float(when))
        day = f'{time.strftime("%b", t)} {t.tm_mday}'
    except (OverflowError, ValueError, OSError):
        day = ''
    title = SOURCE_TITLES[source_type(row)]
    return f'{title} · {day}' if day else title


def confidence(row: dict) -> float:
    """How sure Harbor is, 0-1, from how the memory was saved: the user's own word
    (said, confirmed, edited or pinned) is certain; a statement captured from chat
    nearly so; mail grows with each email that supports it; offers from history
    or connections are least sure. Deterministic: no model is asked."""
    if row.get('pinned') or row.get('reviewed') or row.get('origin') == 'explicit':
        return 1.0
    origin = row.get('origin')
    if origin == 'automatic':
        return 0.9
    if origin == 'legacy':
        return 0.8
    if origin == 'mail':
        return round(min(0.9, 0.6 + 0.1 * max(0, int(row.get('evidence_count') or 1) - 1)), 2)
    return 0.5


def _dated(text: str) -> bool:
    words = set(re.findall(r'[a-z]+', text.casefold()))
    return bool(words & set(_MONTHS) or words & set(_DAYS) or words & set(_COMMITMENT_WORDS)
                or _DATE_PATTERN.search(text) or re.search(r'\bmay \d{1,2}\b', text.casefold()))


def group_of(row: dict, mail_only: bool) -> str:
    """Which card a memory sits on. Learned from Mail first (so that switch hides
    all of them), then the user's stated preferences, then anything with a date
    or a promise in it, then people, then work."""
    if mail_only:
        return 'mail'
    category, predicate = row.get('category'), row.get('predicate')
    if category in ('preference', 'routine') or predicate == 'preference':
        return 'preferences'
    if _dated(row.get('text', '')):
        return 'commitments'
    if category == 'person' or predicate in _SLOTS_PEOPLE:
        return 'people'
    if category == 'project' or predicate in _SLOTS_WORK:
        return 'work'
    return 'other'


def _mail_only(row: dict) -> bool:
    # Exactly facts.mail_only, on the row overview_rows already read: origin 'mail'
    # always; a 'historical' row unless something other than mail supports it (one
    # whose evidence is all gone, after its account left, stays mail-only).
    if row.get('origin') == 'mail':
        return True
    return row.get('origin') == 'historical' and not (set(row.get('source_types') or ()) - {'mail'})


def _matches(query: str, text: str) -> bool:
    """Instant search: every word typed, as a prefix of a word in the memory, so
    "an" finds "Ana" while it is being typed. Falls back to the store's whole-word rule."""
    words = re.findall(r'\w+', query.casefold())
    if not words:
        return True
    have = re.findall(r'\w+', text.casefold())
    return all(any(h.startswith(w) for h in have) for w in words) or (
        bool(terms(query)) and names_all_terms(query, text))


def public_fact(row: dict, group: str) -> dict:
    return {
        'id': row['id'],
        'text': row['text'],
        'category': row['category'],
        'group': group,
        'source_type': source_type(row),
        'source_label': source_label(row),
        'created_at': row['created_at'],
        'updated_at': row.get('updated_at'),
        'confidence': confidence(row),
        'pinned': bool(row['pinned']),
        # Learned only from mail: never sent to a cloud model. A fact the user also said
        # elsewhere can carry a Mail pill and still not be local-only.
        'local_only': _mail_only(row),
    }


def vault_on() -> bool:
    """HarborVault holds the memory store (encrypted at rest). Never raises."""
    try:
        from service import vault
        state = vault.read_state() if vault.applies() else None
    except Exception:  # noqa: BLE001
        return False
    return bool(state) and state.get('state') == 'active'


LOCAL_LINE = 'Stored locally on your Mac · Never sent to cloud models'


def storage() -> dict:
    """The banner: where memories live and whether any go to a cloud model now.
    Memories ride a question only where profile.may_send_to allows (Harbor's own
    model, the user's own Mac, or any model under Cloud "Everything"; never a role
    bound to an optional cloud model), so while Cloud "Everything" is on
    (profile.sent_to names its host) the banner says so instead of claiming "never";
    facts learned from mail stay on this Mac either way."""
    try:
        from service.memory import profile
        host = profile.sent_to()
    except Exception:  # noqa: BLE001
        host = ''
    line = LOCAL_LINE if not host else (
        f'Stored locally on your Mac · Sent with your questions to {host} while Cloud “Everything” is on. '
        'Facts learned from mail never go to a cloud model')
    return {'local': True, 'cloud': bool(host), 'sent_to': host, 'vault': vault_on(), 'line': line}


def overview(store, *, query: str = '', group: str | None = None, offset: int = 0, limit: int = 50,
             mail_facts: bool | None = None) -> dict:
    """Active memories by group. Paged per group: `limit` facts from `offset`, with
    each group's total and next offset; `group` narrows the answer to one group
    (for its "Show more"). `mail_facts` None reads `retrieval.mail_facts_allowed`."""
    if mail_facts is None:
        from service.memory.retrieval import mail_facts_allowed
        mail_facts = mail_facts_allowed.get()
    if group is not None and group not in GROUP_KEYS:
        raise ValueError('Unknown memory group')
    offset, limit = max(0, int(offset)), max(1, min(200, int(limit)))
    buckets: dict[str, list[dict]] = {key: [] for key in GROUP_KEYS}
    total = 0
    for row in store.overview_rows():
        if not row.get('text'):
            continue
        mail = _mail_only(row)
        if mail and not mail_facts:
            continue
        if query.strip() and not _matches(query, row['text']):
            continue
        key = group_of(row, mail)
        buckets[key].append(public_fact(row, key))
        total += 1
    groups = []
    for key, title in GROUPS:
        if group is not None and key != group:
            continue
        items = buckets[key]
        if key == 'other' and not items and group is None:
            continue
        page = items[offset:offset + limit]
        nxt = offset + limit if offset + limit < len(items) else None
        groups.append({'key': key, 'title': title, 'total': len(items), 'facts': page, 'next_offset': nxt})
    return {'groups': groups, 'total': total, 'query': query, 'offset': offset, 'limit': limit,
            'mail_facts': bool(mail_facts),
            'storage': storage()}
