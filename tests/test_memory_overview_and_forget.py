"""What Harbor knows about you (GET /memory/overview), editing (PATCH /memory/facts/{id})
and Forget (DELETE). A temporary facts.db only: invented facts, no real mail, no model,
no socket beyond FastAPI's in-process test client."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import service.memory.api as api
import service.memory.facts as facts_module
from service.memory import overview as O
from service.memory.capture import MemoryWorker
from service.memory.facts import FactStore, key
from service.memory.store import SessionStore

MARK = 'qwyxzorbel'          # an invented word no other fact shares


def mail_evidence(n=1, quote='I work at Fabrikam now.', when=1_765_500_000):
    return [{'source_type': 'mail', 'source_id': f'acct-test:msg-{i}', 'quote': quote,
             'observed_at': when + i, 'label': 'From your mail: test'} for i in range(n)]


def chat_evidence(quote, sid='s-test', idx=0, when=1_765_500_000):
    return [{'source_type': 'conversation', 'source_id': f'{sid}:{idx}', 'session_id': sid,
             'turn_idx': idx, 'quote': quote, 'observed_at': when}]


@pytest.fixture
def world(tmp_path, monkeypatch):
    facts = FactStore(tmp_path / 'facts.db')
    sessions = SessionStore(tmp_path / 'sessions.db')
    monkeypatch.setattr(api, 'facts', facts)
    monkeypatch.setattr(api, 'sessions', sessions)
    monkeypatch.setattr(api, 'worker', MemoryWorker(sessions, facts))
    monkeypatch.setattr(O, 'vault_on', lambda: False)
    from service.memory import profile
    monkeypatch.setattr(profile, 'sent_to', lambda: '')
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield facts, client, tmp_path / 'facts.db'
    facts._db.close()
    sessions._db.close()


def seed(facts):
    ids = {
        'person': facts.add('My sister is Ana.', 'person')['id'],
        'work': facts.add('I work at Contoso.')['id'],
        'pref': facts.add('I prefer green tea.', 'preference')['id'],
        'date': facts.add('My dentist appointment is on March 3.')['id'],
        'other': facts.add('I own a red bicycle.')['id'],
        'mail': facts.add('I live in Lisbon.', origin='mail', subject='user', predicate='residence',
                          evidence=mail_evidence(2, 'I live in Lisbon these days.'))['id'],
    }
    return ids


def by_group(payload):
    return {g['key']: [f['id'] for f in g['facts']] for g in payload['groups']}


def test_overview_groups_every_active_fact_with_its_source(world):
    facts, client, _ = world
    ids = seed(facts)
    body = client.get('/memory/overview').json()
    groups = by_group(body)
    assert [g['title'] for g in body['groups']] == [
        'People', 'Projects & Work', 'Preferences & Habits', 'Commitments & Dates', 'Learned from Mail', 'Other']
    assert groups['people'] == [ids['person']]
    assert groups['work'] == [ids['work']]
    assert groups['preferences'] == [ids['pref']]
    assert groups['commitments'] == [ids['date']]
    assert groups['mail'] == [ids['mail']]
    assert groups['other'] == [ids['other']]
    assert body['total'] == 6
    fact = next(f for g in body['groups'] for f in g['facts'] if f['id'] == ids['mail'])
    assert set(fact) >= {'id', 'text', 'category', 'source_type', 'source_label', 'created_at', 'confidence', 'pinned'}
    assert fact['source_type'] == 'mail' and fact['source_label'].startswith('Mail · ')
    assert 0 < fact['confidence'] < 1 and fact['pinned'] is False
    said = next(f for g in body['groups'] for f in g['facts'] if f['id'] == ids['pref'])
    assert said['source_type'] == 'ask' and said['source_label'].startswith('Ask · ') and said['confidence'] == 1.0


def test_learned_from_mail_follows_mail_facts_allowed(world):
    facts, _, _ = world
    ids = seed(facts)
    # A caller that has not opted in (the ContextVar's default) never sees a mail fact, in any group.
    hidden = O.overview(facts)
    assert hidden['mail_facts'] is False
    assert ids['mail'] not in [i for g in hidden['groups'] for i in (f['id'] for f in g['facts'])]
    assert next(g for g in hidden['groups'] if g['key'] == 'mail')['total'] == 0
    from service.memory.retrieval import mail_facts_allowed
    token = mail_facts_allowed.set(True)
    try:
        shown = O.overview(facts)
    finally:
        mail_facts_allowed.reset(token)
    assert by_group(shown)['mail'] == [ids['mail']]
    assert by_group(O.overview(facts, mail_facts=False))['mail'] == []


def test_a_historical_mail_fact_with_no_evidence_left_stays_hidden(world):
    facts, _, _ = world
    fid = facts.add('I work at Fabrikam.', origin='historical', evidence=mail_evidence(1))['id']
    facts.review(fid, 'confirm')
    # Its mail account leaves: the confirmed row stays, its evidence goes.
    facts.forget_source('mail', prefix='acct-test:')
    row = facts.get(fid)
    assert row['status'] == 'active' and row['evidence'] == [] and facts.mail_only(fid)
    assert all(f['id'] != fid for g in O.overview(facts, mail_facts=False)['groups'] for f in g['facts'])
    assert by_group(O.overview(facts, mail_facts=True))['mail'] == [fid]


def test_overview_pages_within_a_group(world):
    facts, client, _ = world
    made = [facts.add(f'I prefer tea number {i}.', 'preference')['id'] for i in range(7)]
    first = client.get('/memory/overview', params={'limit': 3}).json()
    prefs = next(g for g in first['groups'] if g['key'] == 'preferences')
    assert prefs['total'] == 7 and len(prefs['facts']) == 3 and prefs['next_offset'] == 3
    seen = [f['id'] for f in prefs['facts']]
    offset = prefs['next_offset']
    while offset is not None:
        page = client.get('/memory/overview', params={'group': 'preferences', 'offset': offset, 'limit': 3}).json()
        assert [g['key'] for g in page['groups']] == ['preferences']
        seen += [f['id'] for f in page['groups'][0]['facts']]
        offset = page['groups'][0]['next_offset']
    assert sorted(seen) == sorted(made)
    assert client.get('/memory/overview', params={'group': 'nonsense'}).status_code == 422


def test_overview_search_is_instant_by_word_prefix(world):
    facts, client, _ = world
    ids = seed(facts)

    def found(q):
        return sorted(f['id'] for g in client.get('/memory/overview', params={'query': q}).json()['groups']
                      for f in g['facts'])
    assert found('an') == [ids['person']]           # "Ana" while it's being typed
    assert found('contoso') == [ids['work']]
    assert found('green te') == [ids['pref']]
    assert found('zzz-nothing') == []


def test_edit_keeps_the_id_pins_it_and_blocks_the_old_wording(world):
    facts, client, path = world
    fid = facts.add(f'My locker code word is {MARK}.')['id']
    reply = client.patch(f'/memory/facts/{fid}', json={'text': 'My locker code word is plumtree.'})
    assert reply.status_code == 200
    row = reply.json()['fact']
    assert row['id'] == fid and row['pinned'] == 1 and row['reviewed'] == 1
    assert row['text'] == 'My locker code word is plumtree.'
    # The old wording can't come back from a background extractor...
    again = facts.add(f'My locker code word is {MARK}.', origin='automatic',
                      evidence=chat_evidence(f'My locker code word is {MARK}.', 's-other'))
    assert again['suppressed']
    # ...and its words have left the search index.
    blobs = b''.join(r[0] for r in facts._db.execute('SELECT block FROM memory_fact_fts_data') if r[0])
    assert MARK.encode() not in blobs.lower()
    assert facts.search(MARK) == []
    assert [r['id'] for r in facts.search('plumtree')] == [fid]
    assert client.patch('/memory/facts/9999', json={'text': 'x'}).status_code == 404
    assert client.patch(f'/memory/facts/{fid}', json={'text': ''}).status_code == 422
    other = facts.add('I prefer oolong.', 'preference')['id']
    assert client.patch(f'/memory/facts/{other}', json={'text': 'My locker code word is plumtree.'}).status_code == 409


def test_edit_is_a_correction_not_a_forget(world, monkeypatch):
    facts, client, _ = world
    quote = 'I work at Fabrikam. My manager is Dana.'
    fid = facts.add('I work at Fabrikam.', origin='automatic', evidence=chat_evidence(quote),
                    explanation='May replace: I work at Fabrikam.')['id']
    assert facts.get(fid)['predicate'] == 'employment'
    calls = []
    real = facts_module.secure_delete_fts
    monkeypatch.setattr(facts_module, 'secure_delete_fts', lambda db, t: (calls.append(t), real(db, t)))
    client.patch(f'/memory/facts/{fid}', json={'text': 'Employer: Fabrikam Labs.'})
    assert calls == ['memory_fact_fts']                     # edit's own call, not only the store's
    row = facts.get(fid)
    assert (row['subject'], row['predicate']) == ('user', 'employment')     # the slot stays
    assert row['explanation'] == '' and row['object'] == ''                 # no copy of the old wording
    # The old wording is blocked for extractors...
    assert facts.add('I work at Fabrikam.', origin='automatic',
                     evidence=chat_evidence('I work at Fabrikam.', 's-two', 1))['suppressed']
    # ...but its source is not: another fact from the same chat turn is still learned.
    person = facts.add('My manager is Dana.', 'person', origin='automatic', evidence=chat_evidence(quote))
    assert person['id'] and not person.get('suppressed')
    # The user's own save of the old words is still allowed.
    assert facts.add('I work at Fabrikam.')['id']


def test_edit_keeps_mail_memorys_marker(world):
    facts, client, _ = world
    fid = facts.add('I work at Fabrikam.', origin='mail', subject='user', predicate='employment',
                    evidence=mail_evidence(1), explanation='Learned from your mail. May replace: I work at Contoso.')['id']
    client.patch(f'/memory/facts/{fid}', json={'text': 'I work at Fabrikam Labs.'})
    assert facts.get(fid)['explanation'] == 'Learned from your mail.'


def test_local_only_follows_mail_only_not_the_pill(world):
    facts, client, _ = world
    said = facts.add('I work at Contoso.')['id']
    # The same words later seen in an email: a Mail pill, but said in Ask too, so not local-only.
    facts.add('I work at Contoso.', origin='mail', evidence=mail_evidence(1, 'I work at Contoso.'))
    mail = facts.add('I live in Lisbon.', origin='mail', subject='user', predicate='residence',
                     evidence=[{**mail_evidence(1, 'I live in Lisbon.')[0], 'source_id': 'acct-test:l'}])['id']
    rows = {f['id']: f for g in client.get('/memory/overview').json()['groups'] for f in g['facts']}
    assert rows[said]['source_type'] == 'mail' and rows[said]['local_only'] is False
    assert rows[mail]['local_only'] is True and facts.mail_only(mail)


def test_forget_keeps_a_memory_changed_since_it_was_shown(world):
    facts, client, _ = world
    fid = facts.add('I prefer green tea.', 'preference')['id']
    shown = facts.get(fid)['updated_at']
    client.patch(f'/memory/facts/{fid}', json={'text': 'I prefer oolong tea.'})
    late = client.delete(f'/memory/facts/{fid}', params={'expect_updated_at': shown})
    assert late.status_code == 409 and facts.get(fid)['status'] == 'active'
    now = facts.get(fid)['updated_at']
    assert client.delete(f'/memory/facts/{fid}', params={'expect_updated_at': now}).json() == {'ok': True}
    assert facts.get(fid)['status'] == 'forgotten'


def test_forget_keeps_a_memory_replaced_since_and_its_replacement(world):
    facts, client, _ = world
    old = facts.add('I work at Acme.')['id']
    shown = facts.get(old)['updated_at']
    # The user corrects it in Ask before the Forget lands: a new memory supersedes it.
    new = facts.add('I work at Beta.', origin='automatic', evidence=chat_evidence('I work at Beta.'))['id']
    facts.review(new, 'confirm', supersedes_id=old)
    assert facts.get(old)['status'] == 'superseded'
    late = client.delete(f'/memory/facts/{old}', params={'expect_updated_at': shown})
    assert late.status_code == 409
    assert facts.get(new)['status'] == 'active' and facts.get(new)['text'] == 'I work at Beta.'
    # Mail memory retiring the slot in favour of a newer fact does the same.
    a = facts.add('I live in Porto.', origin='mail', subject='user', predicate='residence',
                  evidence=[{**mail_evidence(1, 'I live in Porto.')[0], 'source_id': 'acct-test:p'}])['id']
    a_version = facts.get(a)['updated_at']
    b = facts.add('I live in Braga.', origin='mail', subject='user', predicate='residence',
                  evidence=[{**mail_evidence(1, 'I live in Braga.')[0], 'source_id': 'acct-test:b'}])['id']
    facts.retire_slot('user', 'residence', keep_id=b)
    assert client.delete(f'/memory/facts/{a}', params={'expect_updated_at': a_version}).status_code == 409
    assert facts.get(b)['status'] == 'active'
    # Already forgotten: a quiet no-op, not an error.
    gone = facts.add('I prefer chai.', 'preference')['id']
    v = facts.get(gone)['updated_at']
    facts.delete(gone)
    assert client.delete(f'/memory/facts/{gone}', params={'expect_updated_at': v}).json() == {'ok': False}
    # Forget on a correction in the Corrections list (no version) still forgets the family.
    assert client.delete(f'/memory/facts/{old}').json() == {'ok': True}
    assert facts.get(new)['status'] == 'forgotten'


def test_a_version_that_is_not_a_number_never_matches(world):
    facts, client, _ = world
    fid = facts.add('I prefer green tea.', 'preference')['id']
    assert client.delete(f'/memory/facts/{fid}', params={'expect_updated_at': 'nan'}).status_code == 409
    assert facts.get(fid)['status'] == 'active'


def test_may_and_bill_are_not_dates(world):
    facts, _, _ = world
    bill = facts.add('My manager is Bill.', 'person')['id']
    maybe = facts.add('I may move to Berlin.', 'project')['id']
    due = facts.add('My passport renewal is May 4.')['id']
    groups = by_group(O.overview(facts))
    assert bill in groups['people'] and maybe in groups['work'] and due in groups['commitments']


def test_storage_route_is_the_banner(world):
    _, client, _ = world
    assert client.get('/memory/storage').json()['line'] == 'Stored locally on your Mac · Never sent to cloud models'


def test_background_extractors_never_overwrite_a_pinned_fact(world):
    facts, client, _ = world
    fid = facts.add('I work at Fabrikam.', origin='mail', subject='user', predicate='employment',
                    evidence=mail_evidence(1))['id']
    client.patch(f'/memory/facts/{fid}', json={'text': 'I work at Fabrikam Labs.'})
    # Mail memory learns a new employer and retires the slot's older unreviewed values
    # (service/mail_memory/profile_facts.py does exactly this pair of calls).
    new = facts.add('I work at Northwind.', origin='mail', subject='user', predicate='employment',
                    evidence=[{**mail_evidence(1, 'I work at Northwind.')[0], 'source_id': 'acct-test:msg-new'}])
    facts.retire_slot('user', 'employment', keep_id=new['id'])
    kept = facts.get(fid)
    assert kept['status'] == 'active' and kept['text'] == 'I work at Fabrikam Labs.' and kept['pinned'] == 1
    # A pinned fact that was never reviewed is protected too.
    other = facts.add('I work at Tailspin.', origin='mail', subject='user', predicate='employment',
                      evidence=[{**mail_evidence(1, 'I work at Tailspin.')[0], 'source_id': 'acct-test:msg-t'}])['id']
    facts.set_pinned(other, True)
    facts.retire_slot('user', 'employment', keep_id=new['id'])
    assert facts.get(other)['status'] == 'active'
    # Chat capture of the same words adds evidence, never new text.
    facts.add('I work at Fabrikam Labs.', origin='automatic', evidence=chat_evidence('I work at Fabrikam Labs.'))
    assert facts.get(fid)['text'] == 'I work at Fabrikam Labs.'
    # An edited mail fact stays mail-learned: still local only.
    assert facts.mail_only(fid)


def test_forget_secure_deletes_the_words_and_suppresses_relearning(world, monkeypatch):
    facts, client, path = world
    calls = []
    real = facts_module.secure_delete_fts
    monkeypatch.setattr(facts_module, 'secure_delete_fts', lambda db, table: (calls.append(table), real(db, table)))
    fid = facts.add(f'My project is {MARK}.', origin='automatic',
                    evidence=chat_evidence(f'My project is {MARK}, due Friday.'))['id']
    kept = facts.add('I prefer oolong tea.', 'preference')['id']
    blobs = lambda: b''.join(r[0] for r in facts._db.execute('SELECT block FROM memory_fact_fts_data') if r[0]).lower()
    assert MARK.encode() in blobs()
    assert client.delete(f'/memory/facts/{fid}').json() == {'ok': True}
    assert 'memory_fact_fts' in calls
    # Gone from the index's shadow segments, from search and from the overview...
    assert MARK.encode() not in blobs()
    assert facts.search(MARK) == []
    ids = [f['id'] for g in client.get('/memory/overview').json()['groups'] for f in g['facts']]
    assert ids == [kept]
    assert client.get(f'/memory/facts/{fid}').status_code == 404
    # ...and suppressed: no later sync, from chat or mail, learns it again.
    assert facts._db.execute("SELECT 1 FROM memory_suppression WHERE kind='fact' AND value=?",
                             (key(f'My project is {MARK}.'),)).fetchone()
    assert facts.add(f'My project is {MARK}.', origin='automatic',
                     evidence=chat_evidence(f'My project is {MARK}.', 's-later', 3))['suppressed']
    assert facts.add(f'My project is {MARK}.', 'project', origin='mail',
                     evidence=[{**mail_evidence(1, f'Re: my project is {MARK}.')[0], 'source_id': 'acct-test:new'}])['suppressed']
    # A second forget is a no-op, not an error.
    assert client.delete(f'/memory/facts/{fid}').json() == {'ok': False}
    facts._db.close()
    left = b''.join(p.read_bytes() for p in sorted(path.parent.glob(path.name + '*'))).lower()
    assert MARK.encode() not in left and b'oolong' in left


def test_banner_says_local_and_names_the_vault_and_cloud(world, monkeypatch):
    facts, client, _ = world
    storage = client.get('/memory/overview').json()['storage']
    assert storage['line'] == 'Stored locally on your Mac · Never sent to cloud models'
    assert storage == {**storage, 'local': True, 'cloud': False, 'vault': False}
    monkeypatch.setattr(O, 'vault_on', lambda: True)
    assert client.get('/memory/overview').json()['storage']['vault'] is True
    from service.memory import profile
    monkeypatch.setattr(profile, 'sent_to', lambda: 'cloud.example')
    cloud = client.get('/memory/overview').json()['storage']
    assert cloud['cloud'] is True and 'cloud.example' in cloud['line'] and 'Never sent' not in cloud['line']


def test_vault_on_reads_the_apps_record(monkeypatch):
    from service import vault
    monkeypatch.setattr(vault, 'applies', lambda: True)
    monkeypatch.setattr(vault, 'read_state', lambda: {'state': 'active'})
    assert O.vault_on() is True
    monkeypatch.setattr(vault, 'read_state', lambda: None)
    assert O.vault_on() is False
    monkeypatch.setattr(vault, 'read_state', lambda: (_ for _ in ()).throw(OSError('x')))
    assert O.vault_on() is False


def _memory_for(main, endpoint, query):
    # The plain-chat path's own expression (service/main.py), with the block stubbed.
    return (main.memory_block(query=query, mail_facts=main._mail_facts_ride(endpoint))
            if main._memory_rides(endpoint) else '')


def _memory_rule(monkeypatch, *, everything_host=''):
    import service.main as main
    from service.memory import profile
    monkeypatch.setattr(profile, '_everything_host', lambda: everything_host)
    monkeypatch.setattr(main, 'memory_block', lambda query='', *, mail_facts=False:
                        f'[memories for {query!r}, mail={mail_facts}]')
    return main


def test_an_optional_cloud_role_gets_no_remembered_facts(monkeypatch):
    main = _memory_rule(monkeypatch)
    cloud_role = SimpleNamespace(name='cloud', managed=False)
    assert _memory_for(main, cloud_role, 'who is my sister') == ''
    assert _memory_for(main, None, 'who is my sister') == ''           # unknown sends none


def test_harbors_own_model_keeps_remembered_facts(monkeypatch):
    main = _memory_rule(monkeypatch)
    own = SimpleNamespace(name='local', managed=True)
    assert _memory_for(main, own, 'who is my sister') == "[memories for 'who is my sister', mail=True]"


def test_cloud_everything_keeps_remembered_facts_but_not_mail_ones(monkeypatch):
    main = _memory_rule(monkeypatch, everything_host='cloud.example.test')
    cloud_role = SimpleNamespace(name='cloud', managed=False)
    assert _memory_for(main, cloud_role, 'q') == "[memories for 'q', mail=False]"


def test_the_tool_path_gates_remembered_facts_like_the_profile():
    import inspect
    import service.agent.loop as loop
    src = inspect.getsource(loop)
    start = src.index('memory_hint = (prompt_blocks.memory_block(')
    assert '_profile_rides' in src[start:start + 300]
    import service.main as main
    plain = inspect.getsource(main)
    assert ('memory_block(query=prompt, mail_facts=_mail_facts_ride(target.endpoint))\n'
            '                               if _memory_rides(target.endpoint) else "")') in plain


def test_quitting_sends_waiting_forgets_and_launch_resumes_them():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / 'app' / 'Sources' / 'HarborApp'
    delegate = (root / 'AppDelegate.swift').read_text()
    shutdown = delegate[delegate.index('private func beginShutdown()'):]
    shutdown = shutdown[:shutdown.index('private func prepareForUpdaterRelaunch()')]
    assert 0 < shutdown.index('MemoryForgetQueue.shared.sendAllNow(') < shutdown.index(
        'PendingConfigWrites.shared.waitUntilIdle()') < shutdown.index('backend.stopAndWait()')
    relaunch = delegate[delegate.index('private func prepareForUpdaterRelaunch()'):]
    assert relaunch.index('MemoryForgetQueue.shared.sendAllNow(') < relaunch.index('PendingConfigWrites.shared.waitUntilIdle(')
    launch = delegate[delegate.index('    private func launch() {'):]
    assert '_ = MemoryForgetQueue.shared' in launch[:launch.index('\n    }\n')]
    queue = (root / 'MemoryView.swift').read_text()
    send_all = queue[queue.index('func sendAllNow('):]
    send_all = send_all[:send_all.index('\n    }\n')]
    assert 'Task.sleep(for: .seconds(timeoutSeconds))' in send_all and 'group.cancelAll()' in send_all
    assert 'save()' in send_all                                    # still saved if the bound cuts it short


@pytest.fixture
def tools_on(world, monkeypatch):
    import service.tools  # noqa: F401  (registers the real tools)
    from service.tools import memory_tools
    facts = world[0]
    monkeypatch.setattr(memory_tools, 'store', facts)
    monkeypatch.setattr(memory_tools, '_withdraw_held', lambda query: 0)
    return memory_tools, facts


def _as_model(allowed, call):
    import asyncio
    import contextvars
    from service.memory.retrieval import memory_allowed

    def run():
        memory_allowed.set(allowed)
        return asyncio.run(call())
    return contextvars.copy_context().run(run)


def test_memory_tools_show_nothing_stored_to_an_optional_cloud_model(tools_on):
    memory_tools, facts = tools_on
    seed(facts)
    for call in (lambda: memory_tools.recall('sister'), lambda: memory_tools.recall(''),
                 lambda: memory_tools.search_conversations('sister'),
                 lambda: memory_tools.search_conversations(session_id='s-test', turn_idx=0)):
        said = _as_model(False, call)
        assert said == memory_tools.MEMORY_NOT_FOR_MODEL
        assert 'Ana' not in said and 'Contoso' not in said
    # forget still forgets what the user named, but never reads other memories back
    facts.add('My sister Ana plays chess.', 'person')
    said = _as_model(False, lambda: memory_tools.forget('sister'))
    assert said.startswith('Nothing was forgotten: 2 memories') and 'Ana' not in said
    assert '2 saved memories; their words are not shown' in said


def test_memory_tools_keep_working_for_harbors_own_model(tools_on):
    memory_tools, facts = tools_on
    seed(facts)
    assert 'My sister is Ana.' in _as_model(True, lambda: memory_tools.recall('sister'))
    facts.add('My sister Ana plays chess.', 'person')
    assert 'My sister Ana plays chess.' in _as_model(True, lambda: memory_tools.forget('sister'))


def test_every_turn_sets_the_memory_tools_rule_from_the_profile_rule():
    import inspect
    import service.agent.loop as loop
    src = inspect.getsource(loop)
    assert 'memory_allowed.set(_profile_rides)' in src
    assert src.index('_profile_rides = may_send_to(') < src.index('memory_allowed.set(_profile_rides)')


def test_a_forget_sent_again_after_it_went_through_settles_as_done(world):
    facts, client, _ = world
    ids = seed(facts)
    version = facts.get(ids['pref'])['updated_at']
    first = client.delete(f"/memory/facts/{ids['pref']}", params={'expect_updated_at': version})
    again = client.delete(f"/memory/facts/{ids['pref']}", params={'expect_updated_at': version})
    assert first.status_code == 200 and again.status_code == 200          # not 409: no "kept" message
    from pathlib import Path
    queue = (Path(__file__).resolve().parents[1] / 'app' / 'Sources' / 'HarborApp' / 'MemoryView.swift').read_text()
    send = queue[queue.index('private func send(_ id: Int, version: Double?)'):]
    assert send.index('if code == 404 { return .done }') < send.index('if (400..<500).contains(code) { return .refused }')
