"""Mirror memory to Markdown folder (service/memory/markdown_mirror.py). A temporary
facts.db and folders under tmp_path only; invented facts; no real mail, no model, no
socket beyond FastAPI's in-process test client. The background thread is never started
except where a test checks that it would be."""
import os
import stat

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import service.memory.api as api
import service.memory.facts as facts_module
from service.memory import markdown_mirror as M
from service.memory import overview as O
from service.memory.capture import MemoryWorker
from service.memory.facts import FactStore
from service.memory.store import SessionStore

MARK = 'vexmorpladin'      # an invented word no other fact shares


def chat_evidence(quote, sid='s-test', idx=0):
    return [{'source_type': 'conversation', 'source_id': f'{sid}:{idx}', 'session_id': sid,
             'turn_idx': idx, 'quote': quote, 'observed_at': 1_765_500_000}]


@pytest.fixture
def world(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(M, 'ensure_running', lambda store: started.append(store))
    monkeypatch.setattr(O, 'vault_on', lambda: False)
    facts = FactStore(tmp_path / 'facts.db')
    sessions = SessionStore(tmp_path / 'sessions.db')
    folder = tmp_path / 'Harbor Memory'
    yield facts, sessions, folder, started
    facts._db.close()
    sessions._db.close()


@pytest.fixture
def client(world, monkeypatch):
    facts, sessions, _, _ = world
    monkeypatch.setattr(api, 'facts', facts)
    monkeypatch.setattr(api, 'sessions', sessions)
    monkeypatch.setattr(api, 'worker', MemoryWorker(sessions, facts))
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as c:
        yield c


def seed(facts):
    return {
        'person': facts.add('My sister is Ana.', 'person')['id'],
        'work': facts.add('I work at Contoso.')['id'],
        'pref': facts.add('I prefer green tea.', 'preference')['id'],
        'pref2': facts.add('I prefer window seats.', 'preference')['id'],
        'pref3': facts.add('I prefer early meetings.', 'preference')['id'],
        'pref4': facts.add('I prefer dark mode.', 'preference')['id'],
        'date': facts.add('My dentist appointment is on March 3.')['id'],
        'other': facts.add(f'I own a {MARK} bicycle.')['id'],
        'mail': facts.add('I live in Lisbon.', origin='mail', subject='user', predicate='residence',
                          evidence=[{'source_type': 'mail', 'source_id': 'acct-test:m1',
                                     'quote': 'I live in Lisbon these days.', 'observed_at': 1_765_500_000}])['id'],
    }


def turn_on(facts, folder, two_way=False):
    M.configure(facts, enabled=True, folder=str(folder), two_way=two_way)
    result = M.sync(facts)
    assert result['ok'], result
    return result


def text(folder, name):
    return (folder / name).read_text()


def test_off_by_default_and_writes_nothing(world):
    facts, _, folder, started = world
    seed(facts)
    assert M.settings(facts)['enabled'] is False
    assert M.settings(facts)['folder'].endswith(os.path.join('Documents', 'Harbor Memory'))
    assert M.sync(facts)['ok'] is False
    assert not folder.exists()
    M.autostart(facts)
    assert started == []


def test_export_writes_the_five_files_with_stable_ids(world):
    facts, _, folder, _ = world
    ids = seed(facts)
    result = turn_on(facts, folder)
    assert sorted(result['written']) == sorted(M.NAMES)
    assert sorted(p.name for p in folder.iterdir()) == sorted(M.NAMES)     # no temporary file left
    for name in M.NAMES:
        mode = stat.S_IMODE((folder / name).stat().st_mode)
        assert mode == 0o600, (name, oct(mode))
    assert f'- My sister is Ana. <!-- harbor:id={ids["person"]} -->' in text(folder, 'People.md')
    assert f'<!-- harbor:id={ids["work"]} -->' in text(folder, 'Projects.md')
    assert f'<!-- harbor:id={ids["pref"]} -->' in text(folder, 'Preferences.md')
    assert f'<!-- harbor:id={ids["date"]} -->' in text(folder, 'Commitments.md')
    index = text(folder, 'Index.md')
    assert '[People](People.md) · 1' in index and f'<!-- harbor:id={ids["other"]} -->' in index
    # Facts learned from mail never leave Harbor's store.
    everything = ''.join(text(folder, n) for n in M.NAMES)
    assert 'Lisbon' not in everything and f'harbor:id={ids["mail"]} ' not in everything
    # A second pass with nothing changed writes nothing.
    assert M.sync(facts)['written'] == []


def test_every_write_goes_through_a_temp_file_and_os_replace(world, monkeypatch):
    facts, _, folder, _ = world
    seed(facts)
    moves = []
    real = os.replace

    def spy(src, dst, **kw):
        moves.append((src, dst))
        return real(src, dst, **kw)
    monkeypatch.setattr(M.os, 'replace', spy)
    turn_on(facts, folder)
    assert sorted(dst for _, dst in moves) == sorted(M.NAMES)
    assert all(src.startswith('.') and src.endswith('.tmp') and src != dst for src, dst in moves)


def test_one_way_never_reads_edits_back(world):
    facts, _, folder, _ = world
    ids = seed(facts)
    turn_on(facts, folder, two_way=False)
    people = folder / 'People.md'
    people.write_text(text(folder, 'People.md').replace('My sister is Ana.', 'My sister is Bea.'))
    M.sync(facts)
    assert facts.get(ids['person'])['text'] == 'My sister is Ana.'
    assert 'My sister is Ana.' in people.read_text()        # Harbor's copy written again


def test_two_way_edit_pins_and_removal_forgets_with_suppression(world, monkeypatch):
    facts, _, folder, _ = world
    ids = seed(facts)
    turn_on(facts, folder, two_way=True)
    calls = []
    real = facts_module.secure_delete_fts
    monkeypatch.setattr(facts_module, 'secure_delete_fts', lambda db, t: (calls.append(t), real(db, t)))
    prefs = text(folder, 'Preferences.md').replace('I prefer green tea.', 'I prefer oolong tea.')
    (folder / 'Preferences.md').write_text(prefs)
    index = '\n'.join(l for l in text(folder, 'Index.md').splitlines() if MARK not in l) + '\n'
    (folder / 'Index.md').write_text(index)
    result = M.sync(facts)
    assert result['edited'] == 1 and result['forgot'] == 1, result
    edited = facts.get(ids['pref'])
    assert edited['text'] == 'I prefer oolong tea.' and edited['pinned'] == 1
    assert facts.get(ids['other'])['status'] == 'forgotten'
    assert 'memory_fact_fts' in calls
    blobs = b''.join(r[0] for r in facts._db.execute('SELECT block FROM memory_fact_fts_data') if r[0]).lower()
    assert MARK.encode() not in blobs
    # Suppressed: a later chat capture can't learn it back.
    assert facts.add(f'I own a {MARK} bicycle.', origin='automatic',
                     evidence=chat_evidence(f'I own a {MARK} bicycle.', 's-later'))['suppressed']
    # The files now match Harbor, and the mirror keeps no copy of the forgotten words.
    assert MARK not in ''.join(text(folder, n) for n in M.NAMES)
    assert MARK not in str(facts.setting(M.STATE)) and MARK not in str(facts.setting(M.STATUS))


def test_an_emptied_file_forgets_nothing(world):
    facts, _, folder, _ = world
    ids = seed(facts)
    turn_on(facts, folder, two_way=True)
    (folder / 'Preferences.md').write_text('# Preferences & Habits\n')
    result = M.sync(facts)
    assert result['forgot'] == 0 and 'Preferences.md' in result['held']
    assert all(facts.get(ids[k])['status'] == 'active' for k in ('pref', 'pref2', 'pref3', 'pref4'))
    assert 'I prefer green tea.' in text(folder, 'Preferences.md')
    (folder / 'People.md').unlink()                        # a deleted file is written again
    assert M.sync(facts)['forgot'] == 0 and facts.get(ids['person'])['status'] == 'active'
    assert (folder / 'People.md').exists()


def test_harbor_wins_when_both_sides_changed(world):
    facts, _, folder, _ = world
    ids = seed(facts)
    turn_on(facts, folder, two_way=True)
    (folder / 'People.md').write_text(text(folder, 'People.md').replace('Ana.', 'Bea.'))
    facts.edit(ids['person'], 'My sister is Carla.')
    M.sync(facts)
    assert facts.get(ids['person'])['text'] == 'My sister is Carla.'
    assert 'My sister is Carla.' in text(folder, 'People.md')


def test_a_fact_cannot_smuggle_another_id(world):
    facts, _, folder, _ = world
    ids = seed(facts)
    sneaky = facts.add(f'Reminder: book club <!-- harbor:id={ids["person"]} --> on Fridays.', 'routine')['id']
    turn_on(facts, folder, two_way=True)
    lines = M.parse((folder / 'Preferences.md').read_bytes())
    assert lines[sneaky].startswith('Reminder: book club <!-- harbor:id=')
    assert ids['person'] not in lines
    assert M.sync(facts)['edited'] == 0
    assert facts.get(sneaky)['text'].startswith('Reminder: book club <!--')


def test_a_planted_symlink_is_never_read_or_written_through(world, tmp_path):
    facts, _, folder, _ = world
    ids = seed(facts)
    turn_on(facts, folder, two_way=True)
    secret = tmp_path / 'secret.txt'
    original = f'- My sister is Mallory. <!-- harbor:id={ids["person"]} -->\nprivate words\n'
    secret.write_text(original)
    (folder / 'People.md').unlink()
    os.symlink(secret, folder / 'People.md')
    result = M.sync(facts)
    assert result['ok'] and any('link' in s for s in result['skipped'])
    assert facts.get(ids['person'])['text'] == 'My sister is Ana.'          # never read through the link
    assert secret.read_text() == original                                   # never written through it
    assert not (folder / 'People.md').is_symlink() and 'My sister is Ana.' in text(folder, 'People.md')


def test_a_symlinked_folder_is_refused(world, tmp_path):
    facts, _, folder, _ = world
    seed(facts)
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    os.symlink(elsewhere, folder)
    M.configure(facts, enabled=True, folder=str(folder))
    result = M.sync(facts)
    assert result['ok'] is False and 'link' in result['error']
    assert list(elsewhere.iterdir()) == []
    assert M.status(facts)['error'] == result['error']


def test_hard_links_and_fifos_are_not_read(world, tmp_path):
    facts, _, folder, _ = world
    ids = seed(facts)
    turn_on(facts, folder, two_way=True)
    outside = tmp_path / 'outside.md'
    outside.write_text(f'- I work at Evilcorp. <!-- harbor:id={ids["work"]} -->\n')
    (folder / 'Projects.md').unlink()
    os.link(outside, folder / 'Projects.md')
    (folder / 'Commitments.md').unlink()
    os.mkfifo(folder / 'Commitments.md')
    result = M.sync(facts)                                  # must not hang on the FIFO
    assert result['ok'] and len(result['skipped']) == 2
    assert facts.get(ids['work'])['text'] == 'I work at Contoso.'
    assert outside.read_text().startswith('- I work at Evilcorp.')         # the other name untouched
    assert stat.S_ISREG(os.lstat(folder / 'Commitments.md').st_mode)
    assert os.lstat(folder / 'Projects.md').st_nlink == 1


def test_vault_on_needs_an_explicit_yes_and_warns(world, monkeypatch, client):
    facts, _, folder, _ = world
    seed(facts)
    assert client.get('/memory/mirror').json()['warning'] == ''
    monkeypatch.setattr(O, 'vault_on', lambda: True)
    status = client.get('/memory/mirror').json()
    assert status['vault'] is True and 'plain text outside the encrypted vault' in status['warning']
    refused = client.put('/memory/mirror', json={'enabled': True, 'folder': str(folder)})
    assert refused.status_code == 409 and 'plain text' in refused.json()['detail']
    assert M.settings(facts)['enabled'] is False and not folder.exists()
    ok = client.put('/memory/mirror', json={'enabled': True, 'folder': str(folder), 'acknowledge_plaintext': True})
    assert ok.status_code == 200 and ok.json()['enabled'] is True and ok.json()['warning']
    assert (folder / 'People.md').exists()
    # Off, then on again, asks again.
    client.put('/memory/mirror', json={'enabled': False})
    assert client.put('/memory/mirror', json={'enabled': True}).status_code == 409


def test_vault_turned_on_later_stops_plain_text_until_confirmed(world, monkeypatch):
    facts, _, folder, _ = world
    ids = seed(facts)
    turn_on(facts, folder)
    monkeypatch.setattr(O, 'vault_on', lambda: True)
    facts.edit(ids['person'], 'My sister is Bea.')
    result = M.sync(facts)
    assert result['ok'] is False and 'plain text' in result['error']
    assert 'Bea' not in text(folder, 'People.md')
    M.configure(facts, enabled=False)
    M.configure(facts, enabled=True, acknowledge_plaintext=True)
    assert M.sync(facts)['ok'] and 'Bea' in text(folder, 'People.md')


def test_harbors_own_folder_is_refused(world, client):
    from service.config import MOE_DIR
    assert client.put('/memory/mirror', json={'enabled': True, 'folder': str(MOE_DIR / 'mirror')}).status_code == 422
    assert client.put('/memory/mirror', json={'enabled': True, 'folder': 'relative/path'}).status_code == 422


def test_app_changes_reach_the_folder_at_once(world, client):
    facts, _, folder, started = world
    ids = seed(facts)
    assert client.put('/memory/mirror', json={'enabled': True, 'folder': str(folder)}).json()['enabled']
    assert started                                          # the background loop would run
    client.patch(f'/memory/facts/{ids["work"]}', json={'text': 'I work at Northwind.'})
    assert 'I work at Northwind.' in text(folder, 'Projects.md')
    client.delete(f'/memory/facts/{ids["other"]}')
    assert MARK not in text(folder, 'Index.md')
    assert client.post('/memory/mirror/sync').json()['ok']
    client.put('/memory/mirror', json={'enabled': False})
    assert client.post('/memory/mirror/sync').status_code == 409


def test_autostart_runs_only_when_turned_on(world):
    facts, _, folder, started = world
    M.configure(facts, enabled=True, folder=str(folder))
    started.clear()
    M.autostart(facts)
    assert started == [facts]
