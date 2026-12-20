"""Automatic pruning of hidden updater/install backup and staged Harbor bundles.

Runs purely against disposable tmp_path directories: never touches /Applications or ~/.moe.
Covers both scripts/resign_local_install.py (prune_app_bundles, swap_bundle, resign, CLI)
and the Swift launch-time pruner contract in app/Sources/HarborApp/UpdaterBundlePruner.swift.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import resign_local_install as rli  # noqa: E402

from tests.test_resign_local_install import FakeTools, make_bundle


def _make_fake_app(parent: Path, name: str, *, mtime: float | None = None, version: str = "1") -> Path:
    bundle = parent / name
    (bundle / "Contents" / "MacOS").mkdir(parents=True)
    (bundle / "Contents" / "MacOS" / "Harbor").write_bytes(b"\xcf\xfa\xed\xfe app")
    with (bundle / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleIdentifier": rli.BUNDLE_ID, "CFBundleVersion": version}, handle)
    if mtime is not None:
        os.utime(bundle, (mtime, mtime))
    return bundle


def test_prunes_backups_keeping_only_newest_one_when_five_exist(tmp_path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    active = _make_fake_app(apps, "Harbor.app", mtime=1_700_000_000.0)
    backups = [
        _make_fake_app(apps, f".Harbor-backup-000{i}.app", mtime=1_700_000_000.0 + i * 60.0)
        for i in range(5)
    ]

    report = rli.prune_app_bundles(apps, now=1_700_010_000.0, env={})

    assert active.is_dir(), "active Harbor.app must never be removed"
    assert report.kept_backups == [backups[4]]
    assert set(report.removed_backups) == set(backups[:4])
    assert report.errors == []
    assert backups[4].is_dir(), "newest backup must be retained"
    for older in backups[:4]:
        assert not older.exists(), f"older backup {older.name} should have been pruned"


def test_keep_backups_configurable_via_env_and_invalid_env_falls_back_safely(tmp_path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    backups = [
        _make_fake_app(apps, f".Harbor-backup-b{i}.app", mtime=1_700_000_000.0 + i * 100.0)
        for i in range(5)
    ]

    # Env var keeps 2 newest.
    report = rli.prune_app_bundles(apps, now=1_700_010_000.0, env={rli.BACKUP_KEEP_ENV: "2"})
    assert report.kept_backups == [backups[4], backups[3]]
    assert set(report.removed_backups) == set(backups[:3])
    assert backups[4].is_dir() and backups[3].is_dir()
    assert all(not p.exists() for p in backups[:3])

    # Invalid env var warns and falls back to default 1 (never wipes all backups or crashes).
    warnings: list[str] = []
    report_bad = rli.prune_app_bundles(
        apps, now=1_700_010_000.0, env={rli.BACKUP_KEEP_ENV: "not-a-number"}, log_warning=warnings.append
    )
    assert any(rli.BACKUP_KEEP_ENV in w for w in warnings)
    assert report_bad.kept_backups == [backups[4]]
    assert report_bad.removed_backups == [backups[3]]
    assert backups[4].is_dir() and not backups[3].exists()

    # Negative env var also warns and defaults to 1.
    warnings.clear()
    assert rli.resolve_keep_backups(env={rli.BACKUP_KEEP_ENV: "-5"}, log_warning=warnings.append) == 1
    assert any(rli.BACKUP_KEEP_ENV in w for w in warnings)

    # Explicit 0 removes remaining backup.
    report_zero = rli.prune_app_bundles(apps, now=1_700_010_000.0, env={rli.BACKUP_KEEP_ENV: "0"})
    assert report_zero.kept_backups == []
    assert report_zero.removed_backups == [backups[4]]
    assert not backups[4].exists()


def test_cleans_stale_staged_bundles_and_preserves_active_and_recent(tmp_path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    now = 1_700_010_000.0
    stale_a = _make_fake_app(apps, ".Harbor-staged-aaa111.app", mtime=now - 7200.0)
    stale_b = _make_fake_app(apps, ".Harbor-staged-bbb222.app", mtime=now - 3601.0)
    recent = _make_fake_app(apps, ".Harbor-staged-recent.app", mtime=now - 120.0)
    # Even if the active staging bundle has an old mtime (e.g. ditto preserved source mtime),
    # exclude=(active_stage,) must guarantee it is never touched.
    active_stage = _make_fake_app(apps, ".Harbor-staged-active.app", mtime=now - 99999.0)

    report = rli.prune_app_bundles(apps, exclude=(active_stage,), now=now, env={})

    assert set(report.removed_staged) == {stale_a, stale_b}
    assert report.skipped_staged == [recent]
    assert not stale_a.exists() and not stale_b.exists()
    assert recent.is_dir(), "recent staged bundle below threshold must be preserved"
    assert active_stage.is_dir(), "explicitly excluded active staging path must never be removed"

    # With stale threshold set to 0 via env, non-excluded recent staged bundle is cleaned while excluded stays.
    report2 = rli.prune_app_bundles(
        apps,
        exclude=(active_stage,),
        now=now,
        env={rli.STALE_STAGED_AGE_ENV: "0"},
    )
    assert report2.removed_staged == [recent]
    assert not recent.exists()
    assert active_stage.is_dir()


def test_never_touches_harbor_unrelated_apps_regular_files_or_symlinks(tmp_path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    precious = tmp_path / "precious-outside"
    precious.mkdir()
    secret = precious / "keep.txt"
    secret.write_text("do not delete")

    now = 1_700_010_000.0
    old_mtime = now - 86400.0

    # Protected bundles & non-matching names.
    harbor = _make_fake_app(apps, "Harbor.app", mtime=old_mtime)
    unrelated = [
        _make_fake_app(apps, "Safari.app", mtime=old_mtime),
        _make_fake_app(apps, "oMLX.app", mtime=old_mtime),
        _make_fake_app(apps, "Harbor.app.new", mtime=old_mtime),
        _make_fake_app(apps, ".Other-backup-123.app", mtime=old_mtime),
        _make_fake_app(apps, "Harbor-backup-123.app", mtime=old_mtime),
        _make_fake_app(apps, ".Harbor-backup-.app", mtime=old_mtime),
        _make_fake_app(apps, ".Harbor-staged-.app", mtime=old_mtime),
        _make_fake_app(apps, ".Harbor-backup-123.app.bak", mtime=old_mtime),
        _make_fake_app(apps, ".Harbor-backup-1..2.app", mtime=old_mtime),
    ]
    # Regular files matching the name must not be deleted (only real bundle directories).
    reg_backup = apps / ".Harbor-backup-file.app"
    reg_backup.write_text("not a bundle")
    reg_staged = apps / ".Harbor-staged-file.app"
    reg_staged.write_text("not a bundle")

    # Symlinks named like backups/staged pointing outside must NEVER be followed or deleted.
    sym_backup = apps / ".Harbor-backup-symlink.app"
    sym_backup.symlink_to(precious)
    sym_staged = apps / ".Harbor-staged-symlink.app"
    sym_staged.symlink_to(precious)

    # A real old backup that contains an internal symlink pointing outside: removing the backup
    # must unlink only the internal symlink and leave `precious` intact.
    real_old = _make_fake_app(apps, ".Harbor-backup-real-old.app", mtime=old_mtime)
    (real_old / "Contents" / "escape-link").symlink_to(precious)

    # Strict name predicate unit assertions.
    assert not rli.is_backup_bundle_name("../.Harbor-backup-x.app")
    assert not rli.is_backup_bundle_name(".Harbor-backup-a/b.app")
    assert not rli.is_backup_bundle_name(".Harbor-backup-a..b.app")
    assert not rli.is_staged_bundle_name(".Harbor-staged-a/b.app")
    assert rli.is_backup_bundle_name(".Harbor-backup-4545581455af768739d3dec7fabb1b06.app")
    assert rli.is_staged_bundle_name(".Harbor-staged-0.2.3-186_abcd.app")

    report = rli.prune_app_bundles(apps, keep_backups=0, stale_age_seconds=0, now=now)

    assert report.removed_backups == [real_old]
    assert not real_old.exists()
    assert harbor.is_dir()
    for item in unrelated:
        assert item.is_dir(), f"unrelated bundle {item.name} must stay untouched"
    assert reg_backup.is_file() and reg_staged.is_file()
    assert sym_backup.is_symlink() and sym_staged.is_symlink()
    assert secret.read_text() == "do not delete", "symlink targets must never be modified"

    # A symlinked Applications directory itself must be refused without touching its target.
    real_target = tmp_path / "real-apps"
    real_target.mkdir()
    target_old = _make_fake_app(real_target, ".Harbor-backup-in-target.app", mtime=old_mtime)
    symlinked_apps = tmp_path / "AppsLink"
    symlinked_apps.symlink_to(real_target)
    warnings: list[str] = []
    sym_report = rli.prune_app_bundles(symlinked_apps, keep_backups=0, now=now, log_warning=warnings.append)
    assert sym_report.removed_backups == []
    assert target_old.is_dir(), "symlinked apps_dir must never be traversed"
    assert any("symlink" in w.lower() for w in warnings)


def test_permission_errors_logged_gracefully_and_do_not_abort_remaining_pruning(tmp_path, monkeypatch):
    apps = tmp_path / "Applications"
    apps.mkdir()
    now = 1_700_010_000.0
    oldest = _make_fake_app(apps, ".Harbor-backup-01.app", mtime=now - 5000.0)
    middle = _make_fake_app(apps, ".Harbor-backup-02.app", mtime=now - 4000.0)
    newest = _make_fake_app(apps, ".Harbor-backup-03.app", mtime=now - 3000.0)
    stale = _make_fake_app(apps, ".Harbor-staged-old.app", mtime=now - 7200.0)

    real_rmtree = shutil.rmtree

    def flaky_rmtree(path, *args, **kwargs):
        if Path(path) == middle:
            raise PermissionError(13, "Permission denied", str(path))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(rli.shutil, "rmtree", flaky_rmtree)
    warnings: list[str] = []
    report = rli.prune_app_bundles(apps, keep_backups=1, now=now, log_warning=warnings.append)

    assert report.kept_backups == [newest]
    assert report.removed_backups == [oldest], "pruning must continue past permission errors"
    assert report.removed_staged == [stale]
    assert len(report.errors) == 1 and report.errors[0][0] == middle
    assert any(middle.name in w for w in warnings)
    assert newest.is_dir() and middle.is_dir() and not oldest.exists() and not stale.exists()

    # Unreadable apps_dir also logs gracefully and never raises.
    if os.geteuid() != 0:
        locked = tmp_path / "LockedApps"
        locked.mkdir()
        locked.chmod(0o000)
        try:
            lock_warnings: list[str] = []
            locked_report = rli.prune_app_bundles(locked, now=now, log_warning=lock_warnings.append)
            assert len(locked_report.errors) == 1
            assert any("LockedApps" in w for w in lock_warnings)
        finally:
            locked.chmod(0o755)


def test_swap_bundle_replaces_installed_prunes_old_backups_and_rolls_back_on_error(tmp_path, monkeypatch):
    apps = tmp_path / "Applications"
    apps.mkdir()
    now = 1_700_010_000.0

    installed = _make_fake_app(apps, "Harbor.app", mtime=now - 2000.0, version="100")
    # Include an older backup with a future mtime (clock skew) to prove the freshly created
    # swap backup is still the one retained when keep_backups=1.
    skewed_old = _make_fake_app(apps, ".Harbor-backup-skewed.app", mtime=now + 9999.0, version="99")
    older_backups = [
        _make_fake_app(apps, f".Harbor-backup-old{i}.app", mtime=now - 5000.0 - i * 100.0, version=str(90 + i))
        for i in range(3)
    ]
    stale_staged = _make_fake_app(apps, ".Harbor-staged-abandoned.app", mtime=now - 7200.0)
    staged = _make_fake_app(apps, ".Harbor-staged-next.app", mtime=now - 10.0, version="101")

    backup, report = rli.swap_bundle(staged, installed, now=now, env={})

    assert backup is not None and backup.is_dir()
    assert rli.is_backup_bundle_name(backup.name)
    assert installed.is_dir() and not staged.exists()
    assert rli.bundle_meta(installed)[0] == "101"
    assert rli.bundle_meta(backup)[0] == "100"
    assert report.kept_backups == [backup]
    assert set(report.removed_backups) == {skewed_old, *older_backups}
    assert report.removed_staged == [stale_staged]
    assert not skewed_old.exists() and not stale_staged.exists()
    assert all(not p.exists() for p in older_backups)

    # Rollback test: if the second rename (staged -> installed) fails, original Harbor.app returns.
    staged2 = _make_fake_app(apps, ".Harbor-staged-broken.app", mtime=now, version="102")
    real_rename = os.rename
    calls = {"n": 0}

    def failing_second_rename(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(28, "No space left on device")
        return real_rename(src, dst)

    monkeypatch.setattr(rli.os, "rename", failing_second_rename)
    with pytest.raises(rli.ResignError, match="Could not swap"):
        rli.swap_bundle(staged2, installed, now=now)
    assert installed.is_dir() and rli.bundle_meta(installed)[0] == "101", "rollback must restore installed app"
    assert staged2.is_dir()


def test_resign_and_cli_swap_and_prune_only_integration(tmp_path, monkeypatch, capsys):
    apps = tmp_path / "Applications"
    apps.mkdir()
    now = 1_700_010_000.0

    installed = make_bundle(apps, "Harbor.app")
    artifact = make_bundle(tmp_path / "dist", "Harbor.app")
    old_backups = [
        _make_fake_app(apps, f".Harbor-backup-prev{i}.app", mtime=now - 5000.0 + i * 60.0)
        for i in range(4)
    ]
    stale_staged = _make_fake_app(apps, ".Harbor-staged-dead.app", mtime=now - 7200.0)
    active_output = apps / ".Harbor-staged-current.app"

    # A failed --require run must NOT prune anything.
    with pytest.raises(rli.NotResigned):
        rli.resign(
            artifact,
            active_output,
            log=None,
            installed=installed,
            require=True,
            runner=FakeTools(listing="  0 valid identities found\n"),
            now=now,
        )
    assert all(p.is_dir() for p in old_backups) and stale_staged.is_dir()

    # A successful resign prunes old backups to 1 and removes stale staged bundles while keeping active_output.
    record = rli.resign(
        artifact,
        active_output,
        log=None,
        installed=installed,
        require=True,
        runner=FakeTools(),
        now=now,
    )
    assert record.resigned and active_output.is_dir()
    assert old_backups[-1].is_dir()
    assert all(not p.exists() for p in old_backups[:-1])
    assert not stale_staged.exists()

    # CLI --swap atomically replaces installed, keeps only 1 backup (the swapped-out bundle), exits 0.
    monkeypatch.setattr(rli, "run", FakeTools())
    # Add two more old backups and a stale staged dir first.
    extra1 = _make_fake_app(apps, ".Harbor-backup-extra1.app", mtime=now - 9000.0)
    extra2 = _make_fake_app(apps, ".Harbor-backup-extra2.app", mtime=now - 8000.0)
    stale2 = _make_fake_app(apps, ".Harbor-staged-dead2.app", mtime=now - 9000.0)
    rc = rli.main([
        str(artifact),
        "--output", str(apps / "Harbor.app.new"),
        "--installed", str(installed),
        "--log", str(tmp_path / "installs.jsonl"),
        "--require",
        "--swap",
    ])
    assert rc == 0
    out_text = capsys.readouterr().out
    assert "installed " in out_text and "prune     " in out_text
    assert installed.is_dir() and not (apps / "Harbor.app.new").exists()
    remaining_backups = [p for p in apps.iterdir() if rli.is_backup_bundle_name(p.name)]
    assert len(remaining_backups) == 1
    assert not extra1.exists() and not extra2.exists() and not stale2.exists()

    # CLI --prune-only cleans up excess backups without requiring artifact or --output.
    for i in range(3):
        _make_fake_app(apps, f".Harbor-backup-cli{i}.app", mtime=now - 5000.0 - i * 100.0)
    rc_prune = rli.main(["--prune-only", "--installed", str(installed)])
    assert rc_prune == 0
    remaining_after = [p for p in apps.iterdir() if rli.is_backup_bundle_name(p.name)]
    assert len(remaining_after) == 1


def test_swift_updater_bundle_pruner_wired_into_app_delegate():
    pruner_path = ROOT / "app" / "Sources" / "HarborApp" / "UpdaterBundlePruner.swift"
    delegate_path = ROOT / "app" / "Sources" / "HarborApp" / "AppDelegate.swift"
    pruner = pruner_path.read_text(encoding="utf-8")
    delegate = delegate_path.read_text(encoding="utf-8")

    assert "lstat(" in pruner and "S_IFDIR" in pruner and "S_IFLNK" in pruner
    assert "shouldPruneOnLaunch(" in pruner
    assert 'HARBOR_KEEP_APP_BACKUPS' in pruner
    assert "UpdaterBundlePruner.pruneInBackgroundIfInstalled()" in delegate
    # Runs outside HARBOR_NOTCH_QA at the end of launch().
    launch_body = delegate.split("    private func launch() {", 1)[1].split("\n    }\n", 1)[0]
    assert "UpdaterBundlePruner.pruneInBackgroundIfInstalled()" in launch_body
    assert "#if !HARBOR_NOTCH_QA" in launch_body[launch_body.rfind("finishPendingReset()"):]
