"""Memory review API. Historical extraction and investigations require deliberate action."""
from __future__ import annotations

from typing import Literal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from service.memory.facts import store as facts
from service.memory.store import store as sessions
from service.memory.capture import MemoryWorker
from service.memory.retrieval import retrieve, render_context
from service.memory import overview as memory_overview
from service.memory import markdown_mirror

router = APIRouter(prefix='/memory', tags=['memory'])
worker = MemoryWorker(sessions, facts)


class FactInput(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    category: Literal['fact', 'preference', 'person', 'project', 'routine'] = 'fact'
    pinned: bool = False


class ReviewInput(BaseModel):
    decision: Literal['confirm', 'reject', 'later', 'edit']
    text: str | None = Field(default=None, max_length=1000)
    supersedes_id: int | None = Field(default=None, ge=1)


class CaptureInput(BaseModel):
    enabled: bool


class EditInput(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    category: Literal['fact', 'preference', 'person', 'project', 'routine'] | None = None


class MirrorInput(BaseModel):
    enabled: bool | None = None
    folder: str | None = Field(default=None, max_length=1024)
    two_way: bool | None = None
    acknowledge_plaintext: bool = False
    remove_files: bool = False      # with enabled=False: delete the files the mirror wrote


class PinInput(BaseModel):
    pinned: bool


class PilotInput(BaseModel):
    sessions: int = Field(default=20, ge=1, le=100)


class InvestigationInput(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    model_role: Literal['agent', 'research'] = 'agent'


@router.get('/status')
def status():
    proposals = facts.all(1000, status='proposed')
    return {**worker.queue.stats(), 'worker': worker.state, 'count': facts.count(),
        'proposals': len(proposals), 'unreviewed': sum(not r['reviewed'] for r in proposals),
        'investigations_enabled': facts.setting('investigations_enabled', False),
        'capture_policy': 'Complete verbatim user statements only; sensitive or ambiguous content is skipped.',
        'retention_policy': 'Deleting a conversation removes its evidence and unreviewed unpinned extracted memories. Explicit, confirmed and pinned memories remain. Forget removes every correction version and suppresses old sources.',
        'backfill_policy': 'Manual bounded pilot only; historical candidates always require review.'}


@router.get('/facts')
def list_facts(query: str = '', status: Literal['active', 'proposed', 'deferred', 'superseded'] = 'active', limit: int = 500):
    limit = max(1, min(1000, limit))
    rows = facts.search(query, limit, status=status) if query.strip() else facts.all(limit, status=status)
    return {'facts': rows, 'count': facts.count()}


@router.get('/overview')
def overview(query: str = '', group: str | None = None, offset: int = 0, limit: int = 50):
    """What Harbor knows about you, grouped, paged and searchable. The app's own
    Memory window, on this Mac: like /search, it opts in to facts learned from mail
    (retrieval.mail_facts_allowed's rule for a local reader)."""
    try:
        return memory_overview.overview(facts, query=query[:200], group=group, offset=offset,
                                        limit=limit, mail_facts=True)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get('/storage')
def storage():
    """The Memory window's banner: where memories are kept and where they go. Cheap."""
    return memory_overview.storage()


@router.get('/facts/{fid}')
def get_fact(fid: int):
    row = facts.get(fid)
    if not row or row['status'] == 'forgotten':
        raise HTTPException(404, 'Memory is unavailable')
    return {'fact': row}


@router.post('/facts')
def add_fact(body: FactInput):
    try:
        result = {'ok': True, **facts.add(body.text, body.category, pinned=body.pinned)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    markdown_mirror.after_change(facts)
    return result


@router.patch('/facts/{fid}')
def edit_fact(fid: int, body: EditInput):
    """The user's rewrite of a memory: kept in place and pinned, so no extractor
    replaces it."""
    try:
        row = facts.edit(fid, body.text, body.category)
    except ValueError as exc:
        raise HTTPException(409 if 'already saved' in str(exc) else 422, str(exc)) from exc
    if row is None:
        raise HTTPException(404, 'Memory is unavailable')
    markdown_mirror.after_change(facts)
    return {'ok': True, 'fact': row}


@router.delete('/facts/{fid}')
def delete_fact(fid: int, expect_updated_at: float | None = None):
    # The app's Forget sends the version it showed: a memory edited or saved again since
    # (a Forget that failed and is retried later) is kept, not forgotten.
    # Forget: the words leave the search index (secure-delete) and the file, and the
    # fact, its sources and quotes are suppressed so no later sync learns it again.
    result = facts.delete_unchanged(fid, expect_updated_at)
    if result == 'changed':
        raise HTTPException(409, 'That memory changed since you chose Forget, so it was kept')
    if not result:
        return {'ok': result}
    markdown_mirror.after_change(facts)   # the words leave the Markdown folder too
    # ...and any old copy of facts.db the storage move archived and has not pruned yet
    # (an erase that cannot finish now is finished at the next start).
    # (This route is a plain `def`, so FastAPI runs it on its thread pool: the erase's wait
    # for a storage move, up to 30 s, never holds the event loop.) Only this fact's family
    # goes from an older copy: every other memory in it stays.
    from service.storage.consolidate import erase_archives, forget_facts_cleaners
    archived = erase_archives(wipe=frozenset(), clean=forget_facts_cleaners([fid]))
    # The reply keeps its shape when all went well; a failure is said, never hidden.
    return {'ok': result} if archived.ok else {'ok': result, 'archived_copies': archived.summary()}


@router.post('/facts/{fid}/pin')
def pin_fact(fid: int, body: PinInput):
    ok = facts.set_pinned(fid, body.pinned)
    markdown_mirror.after_change(facts)
    return {'ok': ok}


@router.post('/facts/{fid}/review')
def review_fact(fid: int, body: ReviewInput):
    try:
        result = {'ok': True, 'fact': facts.review(fid, body.decision, text=body.text, supersedes_id=body.supersedes_id)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    markdown_mirror.after_change(facts)
    return result


@router.get('/mirror')
def mirror_status():
    """Mirror memory to Markdown folder: the setting, the vault warning, the last sync."""
    return markdown_mirror.status(facts)


@router.put('/mirror')
def mirror_configure(body: MirrorInput):
    try:
        state = markdown_mirror.configure(facts, enabled=body.enabled, folder=body.folder,
                                          two_way=body.two_way, acknowledge_plaintext=body.acknowledge_plaintext,
                                          remove_files=body.remove_files)
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if state['enabled']:
        markdown_mirror.sync(facts)
    return {**markdown_mirror.status(facts), **({'removed': state['removed']} if state.get('removed') else {})}


@router.post('/mirror/sync')
def mirror_sync():
    result = markdown_mirror.sync(facts)
    if not result['ok'] and result['error'] == 'The Markdown mirror is off':
        raise HTTPException(409, result['error'])
    return {**result, 'status': markdown_mirror.status(facts)}


@router.get('/sources/{sid}/{idx}')
def source_context(sid: str, idx: int):
    turns = worker.queue.source_context(sid, idx, facts)
    if turns is None:
        raise HTTPException(404, 'Source was deleted or suppressed')
    return {'session_id': sid, 'turn_idx': idx, 'turns': turns}


@router.post('/capture')
def capture(body: CaptureInput):
    worker.queue.enable(body.enabled)
    return status()


@router.post('/backfill')
def backfill(body: PilotInput):
    return {'ok': True, 'queued': worker.queue.pilot(body.sessions), **status()}


@router.post('/backfill/cancel')
def cancel_backfill():
    return {'ok': True, 'cancelled': worker.queue.cancel_pilot(), **status()}


@router.post('/retry')
def retry():
    return {'ok': True, 'retried': worker.queue.retry(), **status()}


@router.get('/search')
def search(query: str, limit: int = 15):
    # The app's own Memory window, on this Mac: mail-learned facts are shown here.
    result = retrieve(query, facts=facts, sessions=sessions, limit=max(1, min(50, limit)), mail_facts=True)
    render_context(result)  # Populate a content-free selection/budget trace.
    return result


@router.get('/investigations')
def investigations():
    return {'enabled': facts.setting('investigations_enabled', False), 'investigations': worker.connections.list()}


@router.post('/investigations')
def investigate(body: InvestigationInput):
    if not facts.setting('investigations_enabled', False):
        raise HTTPException(409, 'Connection investigations are a separate rollout and are currently disabled')
    try:
        jid = worker.connections.create(body.question, body.model_role)
        return {'ok': True, 'id': jid}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post('/investigations/{jid}/cancel')
def cancel_investigation(jid: int):
    row = next((j for j in worker.connections.list() if j['id'] == jid), None)
    if not row or row['status'] not in ('queued', 'running'):
        raise HTTPException(409, 'Investigation is not pending')
    worker.connections.set_status(jid, 'cancelled')
    return {'ok': True}


# "Mirror memory to Markdown folder": the service imports this router once at start; the
# loop runs only if the user turned the mirror on. (Scripts that import the fact store
# don't import this module, so they never start a second loop.)
markdown_mirror.autostart(facts)
