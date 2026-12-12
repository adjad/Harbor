"""A crash at every action of turning the Linux vault on and off (service/linux/vault.py).

Every change to the disk, every gocryptfs and fusermount3 run and every use of the password
store is one action. Each test stops just before or just after one of them, checks that a
whole copy of the data exists at that moment, then launches again, either with the vault
still mounted (the process died) or not (the computer restarted). What the disk itself loses
in a power cut can't be shown here: linux/jail/vault_live_check.py and docs/linux/vault.md.
"""
import os

import pytest

from service.linux import vault as V
from tests.test_linux_vault import MODEL, Crash, World, personal, snapshot

MODEL_PLACES = (".moe/engine/models", ".moe-vault-migrating/engine/models", ".moe-vault-returning/engine/models",
                ".local/share/harbor/engine/models")


def make(tmp_path, vault_on):
    world = World(tmp_path)
    world.home.mkdir(mode=0o700)
    # Small, but with each kind of thing: a folder, a link, a read-only folder, a model.
    (world.home / "memory").mkdir()
    (world.home / "memory" / "notes.db").write_bytes(b"invented" * 100)
    os.chmod(world.home / "memory", 0o500)
    os.symlink("memory/notes.db", world.home / "link")
    (world.home / V.MODELS).mkdir(parents=True)
    (world.home / V.MODELS / "weights.bin").write_bytes(MODEL)
    before = personal(snapshot(world.home))
    if vault_on:
        world.turn_on()
    world.vault().request(on=not vault_on)
    world.count.names.clear()
    return world, before


def whole(path, before):
    try:
        return personal(snapshot(path)) == before
    except (OSError, V.VaultError):
        return False


def check_nothing_lost(world, before):
    plain = [p for p in (world.home, world.layout.staging, world.layout.returning) if whole(p, before)]
    if world.mounted:
        plain = [p for p in plain if p != world.home]
        inside = world.home
    else:
        key = world.key()
        inside = world.layout.cipher / f"store-{V.hashlib.sha256((key or '').encode()).hexdigest()[:16]}"
    # A copy in the vault counts only while its key is saved.
    assert plain or (world.key() and whole(inside, before)), "no whole copy of the data is left"
    models = [p for p in MODEL_PLACES if (world.user / p / "weights.bin").is_file()]
    assert len(models) == 1 and (world.user / models[0] / "weights.bin").read_bytes() == MODEL


def check_settled(world, before):
    """After a launch that worked: one copy, in one place, with nothing left over."""
    assert personal(snapshot(world.home)) == before
    assert not world.layout.staging.exists() and not world.layout.returning.exists()
    record = world.record()
    if record:
        assert record["state"] == "active" and "step" not in record and "erase_pending" not in record
        assert world.vault().is_unlocked() and world.key()
        models = world.layout.engine / "models"
    else:
        assert not world.mounted and not world.layout.cipher.exists() and world.key() is None
        models = world.home / V.MODELS
    assert (models / "weights.bin").read_bytes() == MODEL


def crash_once(world, at, after):
    world.count.names.clear()
    world.count.stop_at, world.count.after = at, after
    try:
        world.launch()
        return False
    except Crash:
        return True
    finally:
        world.count.stop_at = None


def actions(tmp_path, vault_on):
    world, before = make(tmp_path, vault_on)
    world.launch()
    check_settled(world, before)
    assert bool(world.record()) is not vault_on
    return list(world.count.names)


def clean(tmp_path):
    for folder, _, _ in os.walk(tmp_path):
        os.chmod(folder, 0o700)


@pytest.mark.parametrize("restart", (False, True), ids=("process", "restart"))
@pytest.mark.parametrize("vault_on", (False, True), ids=("turn-on", "turn-off"))
def test_a_crash_at_every_action(tmp_path, vault_on, restart):
    (tmp_path / "whole").mkdir()
    names = actions(tmp_path / "whole", vault_on)
    assert len(names) > 40       # so this can't pass by doing nothing
    ended = set()
    for at in range(1, len(names) + 1):
        for after in (False, True):
            folder = tmp_path / f"{at}-{after}"
            folder.mkdir()
            world, before = make(folder, vault_on)
            where = f"{'after' if after else 'before'} action {at}, {names[at - 1]}"
            try:
                assert crash_once(world, at, after)
                check_nothing_lost(world, before)
                if restart:
                    world.reboot()
                world.launch()
                check_settled(world, before)
                # And the next ordinary quit and launch.
                assert world.vault().close()
                world.launch()
                check_settled(world, before)
            except (AssertionError, V.VaultError, OSError) as error:
                raise AssertionError(f"{where}: {error}") from error
            ended.add(bool(world.record()))
    # Early crashes go back and late ones finish: both were really reached.
    assert ended == {True, False}
    clean(tmp_path)


@pytest.mark.parametrize("vault_on", (False, True), ids=("turn-on", "turn-off"))
def test_a_crash_while_recovering_from_a_crash(tmp_path, vault_on):
    (tmp_path / "whole").mkdir()
    total = len(actions(tmp_path / "whole", vault_on))
    second = 0
    for at in range(1, total + 1, 2):
        for again in range(1 + at % 3, 200, 3):
            folder = tmp_path / f"{at}-{again}"
            folder.mkdir()
            world, before = make(folder, vault_on)
            try:
                assert crash_once(world, at, False)
                if at % 4 == 1:
                    world.reboot()
                if not crash_once(world, again, bool(again % 2)):
                    break       # recovery has no more actions than this
                second += 1
                check_nothing_lost(world, before)
                if again % 4 == 0:
                    world.reboot()
                world.launch()
                check_settled(world, before)
            except (AssertionError, V.VaultError, OSError) as error:
                raise AssertionError(f"crash at {at}, then at {again}: {error}") from error
    assert second > 100
    clean(tmp_path)


def stop_at_step(world, step):
    """A crash right after `step` is recorded."""
    real = V.Vault._record

    def record(self, record, name):
        real(self, record, name)
        if name == step:
            raise Crash(step)
    V.Vault._record = record
    try:
        with pytest.raises(Crash):
            world.launch()
    finally:
        V.Vault._record = real


ON_STEPS = ("start", "key", "cipher", "moving", "staged", "mounted", "copied")
OFF_STEPS = ("copying-out", "detached")


@pytest.mark.parametrize("vault_on,step", [(False, s) for s in ON_STEPS] + [(True, s) for s in OFF_STEPS])
def test_a_crash_at_every_recorded_state(tmp_path, vault_on, step):
    world, before = make(tmp_path, vault_on)
    stop_at_step(world, step)
    assert world.record()["step"] == step
    check_nothing_lost(world, before)
    world.launch()
    check_settled(world, before)
    # A turn-on goes back to plain; a turn-off goes back to the vault until the vault is closed.
    assert (world.record() is None) is (not vault_on or step == "detached")
    clean(tmp_path)


def test_a_missing_plain_copy_never_costs_the_encrypted_one(tmp_path):
    world, before = make(tmp_path, False)
    stop_at_step(world, "mounted")
    os.rename(world.layout.staging, world.user / "moved by the person")
    with pytest.raises(V.VaultError, match="is missing"):
        world.launch()
    assert world.layout.cipher.exists() and world.key()
    os.rename(world.user / "moved by the person", world.layout.staging)
    world.launch()
    check_settled(world, before)
    clean(tmp_path)


def test_a_checked_vault_stays_on_when_the_plain_copy_has_gone(tmp_path):
    world, before = make(tmp_path, False)
    stop_at_step(world, "copied")
    os.rename(world.layout.staging, world.user / "moved by the person")
    world.launch()
    assert world.record()["state"] == "active" and personal(snapshot(world.home)) == before
    assert world.vault().last_problem() == V.TURNED_ON_ANYWAY
    clean(tmp_path)


@pytest.mark.parametrize("swapped", (False, True))
def test_a_turn_off_whose_plain_copy_was_taken_away_goes_back_to_the_vault(tmp_path, swapped):
    world, before = make(tmp_path, True)
    stop_at_step(world, "detached")
    os.rename(world.layout.returning, world.user / "moved by the person")
    if swapped:
        world.layout.returning.mkdir()
        (world.layout.returning / "mine").write_text("mine")
    world.launch()
    assert world.record()["state"] == "active" and personal(snapshot(world.home)) == before
    assert world.vault().last_problem() == V.SWAPPED_COPY
    assert not swapped or (world.layout.returning / "mine").read_text() == "mine"
    clean(tmp_path)


def test_a_half_deleted_vault_is_never_taken_for_a_whole_one(tmp_path):
    """A rollback was deleting the vault when it was cut short, and the plain copy it had put
    back was then moved away. "Checked whole" no longer holds."""
    world, before = make(tmp_path, False)
    stop_at_step(world, "copied")
    stop_at_step(world, "undoing")
    assert not world.layout.cipher.exists() and not world.layout.doomed.exists()    # gone before "undoing"
    os.rename(world.home, world.user / "moved by the person")
    world.launch()
    assert world.record() is None and whole(world.user / "moved by the person", before)
    clean(tmp_path)


def test_a_vault_cut_short_while_being_deleted_is_never_taken_for_a_whole_one(tmp_path):
    """The same, cut short before "undoing" could be saved: the encrypted copy is deleted first
    now (a full disk), under a name that says so."""
    world, before = make(tmp_path, False)
    stop_at_step(world, "copied")
    world.reboot()
    real = V.Vault._remove_tree

    def cut_short(self, path):
        if path == self.layout.doomed:
            real(self, next(path.glob("store-*")))
            raise Crash("deleting")
        return real(self, path)
    V.Vault._remove_tree = cut_short
    try:
        with pytest.raises(Crash):
            world.vault()._roll_back()
    finally:
        V.Vault._remove_tree = real
    assert world.record()["step"] == "copied" and world.layout.doomed.exists() and not world.layout.cipher.exists()
    os.rename(world.home, world.user / "moved by the person")
    world.launch()
    assert world.record() is None and not world.layout.doomed.exists()
    assert whole(world.user / "moved by the person", before)
    clean(tmp_path)


def test_a_new_folder_with_the_old_ones_number_is_not_the_plain_copy(tmp_path):
    """Linux gives a deleted folder's number to the next one. An empty ~/.moe that got it must
    not be taken for the data, and the vault deleted."""
    world, _ = make(tmp_path, False)
    stop_at_step(world, "mounted")
    world.reboot()
    os.rename(world.layout.staging, world.user / "moved by the person")
    record = world.record()
    record["plain_copy_inode"] = os.lstat(world.home).st_ino
    world.vault()._write(record)
    with pytest.raises(V.VaultError, match="is missing"):
        world.launch()
    assert world.layout.cipher.exists() and world.key()
    clean(tmp_path)


@pytest.mark.parametrize("vault_on", (False, True), ids=("turn-on", "turn-off"))
def test_models_in_both_places_are_never_merged_or_erased(tmp_path, vault_on):
    world, before = make(tmp_path, vault_on)
    stop_at_step(world, "detached" if vault_on else "copied")
    there = world.layout.returning / V.MODELS if vault_on else world.layout.engine / "models"
    if vault_on:
        there.mkdir(parents=True)
    else:       # past "copied" it can only go forward: the plain copy is still there, so record it on
        world.vault()._write({**world.record(), "state": "active", "step": None, "erase_pending": True})
        there.mkdir(parents=True)
    (there / "new.bin").write_bytes(b"new")
    world.launch()
    assert personal(snapshot(world.home)) == before and world.vault().last_problem()
    assert (world.home / V.MODELS / "new.bin" if vault_on else there / "new.bin").read_bytes() == b"new"
    kept = world.layout.engine / "models" if vault_on else world.layout.staging / V.MODELS
    assert (kept / "weights.bin").read_bytes() == MODEL
    clean(tmp_path)


def test_files_written_where_the_vault_was_survive_a_rollback(tmp_path):
    world, before = make(tmp_path, False)
    stop_at_step(world, "staged")
    (world.home / "stray").write_text("mine")
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert error.value.code == "stray" and (world.home / "stray").read_text() == "mine"
    check_nothing_lost(world, before)
    (world.home / "stray").unlink()
    world.launch()
    check_settled(world, before)
    clean(tmp_path)


def test_a_disk_too_full_to_record_the_end_of_a_turn_off_finishes_later(tmp_path, monkeypatch):
    world, before = make(tmp_path, True)
    real = V.Vault._write

    def full(self, record):
        if record["state"] == "off":
            raise OSError(28, "No space left on device")
        real(self, record)
    monkeypatch.setattr(V.Vault, "_write", full)
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert str(error.value) == V.UNRECORDED and world.layout.cipher.exists()
    assert personal(snapshot(world.home)) == before
    monkeypatch.setattr(V.Vault, "_write", real)
    world.launch()
    check_settled(world, before)
    assert world.record() is None and world.vault().last_problem() is None
    clean(tmp_path)
