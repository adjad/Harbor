"""manage_contacts and contact_dates on Linux (service/tools/contacts_tools.py over
service/providers/contacts/write.py), and proof that the Mac path is untouched."""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from service import gmail_source, hostplatform, paths
from service.providers.contacts import carddav, google, store, sync, write
from service.providers.contacts.base import ContactSource, ContactsError, Person
from service.tools import contacts_tools, imessage_tools
from tests.fakes import carddav_server as fake

ONLY = "Saved in Harbor only. It will not appear in your phone or other apps."


@pytest.fixture
def linux(tmp_path, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path / "moe")
    monkeypatch.setattr(sync, "_instances", {})
    monkeypatch.setattr(sync, "_sync", None)
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    monkeypatch.setattr(contacts_tools, "_osa", lambda script: pytest.fail("AppleScript ran on Linux"))
    return tmp_path


def call(action, name, value=""):
    return contacts_tools.manage_contacts(action, name, value)


def cards():
    return {p.name: p for p in asyncio.run(store.StoreSource().read())}


def test_create_makes_one_harbor_card_and_the_receipt_says_where_it_is(linux):
    result = call("create", "Sam Lee", "+1 555 010 0100")
    assert result.startswith("Created contact Sam Lee. The phone number +1 555 010 0100 was NOT saved")
    assert result.endswith(ONLY) and result.tool_name == "manage_contacts" and result.completion_code == 0
    assert list(cards()) == ["Sam Lee"] and cards()["Sam Lee"].phones == []
    assert call("create", "Dana").startswith("Created contact Dana.")


def test_create_with_no_name_is_a_refusal_before_anything_is_written(linux):
    result = call("create", "  ")
    assert result.startswith("(error: manage_contacts needs a `name`.)") and cards() == {}


def test_a_name_with_a_header_in_it_is_one_line_in_the_card(linux):
    call("create", "Sam\r\nBcc: evil@example.org")
    [name] = cards()
    assert "\n" not in name and "\r" not in name


def test_add_phone_finds_the_exact_name_before_a_longer_one(linux):
    call("create", "Sam Lee")
    call("create", "Sam Leeds")
    result = call("add_phone", "Sam Lee", "+1 555 010 0100")
    assert result == f"Added phone to Sam Lee. {ONLY}" and result.completion_code == 0
    assert cards()["Sam Lee"].phones == ["+1 555 010 0100"] and cards()["Sam Leeds"].phones == []
    assert call("add_email", "sam lee", "sam@example.org").startswith("Added email to Sam Lee.")
    assert cards()["Sam Lee"].emails == ["sam@example.org"]


def test_add_to_a_partial_name_when_exactly_one_contains_it(linux):
    call("create", "Dana Reyes")
    assert call("add_email", "reyes", "d@example.org").startswith("Added email to Dana Reyes.")


def test_no_match_asks_before_making_a_second_card(linux):
    call("create", "Dana Reyes")
    result = call("add_phone", "Nobody", "555 0100")
    assert type(result).__name__ == "_NotDoneResult"          # proof that nothing was written
    assert str(result).startswith("No contact matches 'Nobody'. Use action='create' to add one.")
    assert result.question == ("I couldn't find a contact matching “Nobody”, so nothing was added. "
                               "Should I create a new one?")
    assert list(cards()) == ["Dana Reyes"] and cards()["Dana Reyes"].phones == []


def test_several_matches_list_them_and_write_nothing(linux):
    for name in ("Sam Lee", "Sam Fox", "Sam Ito"):
        call("create", name)
    result = call("add_phone", "Sam", "555 0100")
    assert str(result).startswith("Several contacts match 'Sam' — which one?\n  - Sam Fox\n  - Sam Ito\n  - Sam Lee")
    assert type(result).__name__ == "_NotDoneResult"
    assert result.question.startswith("Several contacts match “Sam”, so nothing was added. Which one?")
    assert all(not p.phones for p in cards().values())


def test_two_people_with_one_name_are_several_and_list_their_places(linux):
    call("create", "Chris")
    call("create", "Chris")
    result = call("add_email", "Chris", "c@example.org")
    assert str(result).count("Chris (Harbor)") == 2 and not any(p.emails for p in cards().values())


def test_bad_values_and_a_missing_value_write_nothing(linux):
    call("create", "Sam Lee")
    assert call("add_phone", "Sam Lee", "").question == "What number should I add?"
    assert call("add_email", "Sam Lee", " ").question == "What email address should I add?"
    assert call("add_phone", "Sam Lee", "call me").question.startswith("That doesn't look like a phone number")
    assert call("add_email", "Sam Lee", "a b@example.org\r\nBcc: x").question.startswith("That doesn't look like an email")
    assert cards()["Sam Lee"].phones == [] and cards()["Sam Lee"].emails == []
    assert call("frobnicate", "Sam Lee").question.startswith("I can create a contact")


def test_a_person_who_exists_only_in_a_read_only_source_is_not_given_a_second_card(linux):
    folder = linux / "phone"
    folder.mkdir()
    (folder / "a.vcf").write_bytes(fake.card("a", "Ann Phone", tel="+1 555 010 0101"))
    sync.add_folder(str(folder), "Phone contacts")
    result = call("add_phone", "Ann Phone", "+1 555 010 0150")
    assert str(result) == "Ann Phone is saved in Phone contacts, which Harbor can only read, so nothing was added."
    assert "Phone contacts" in result.question and "create a new one" not in result.question
    assert cards() == {} and "0150" not in (folder / "a.vcf").read_text()


def test_a_person_in_both_a_read_only_place_and_harbor_is_edited_in_harbor(linux):
    folder = linux / "phone"
    folder.mkdir()
    (folder / "a.vcf").write_bytes(fake.card("a", "Ann Lee", tel="+1 555 010 0101"))
    sync.add_folder(str(folder), "Phone")
    store.import_vcf(fake.card("h", "Ann Lee", tel="(555) 010-0101"))
    assert call("add_email", "Ann Lee", "ann@example.org").startswith("Added email to Ann Lee.")
    assert cards()["Ann Lee"].emails == ["ann@example.org"]


def test_a_writable_remote_card_is_edited_there_and_the_receipt_does_not_claim_harbor_only(linux, monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault)
    srv = fake.FakeCardDav()
    srv.put("a", fake.card("a", "Ann Remote", tel="+1 555 010 0101"))
    real = carddav.CardDavSource
    monkeypatch.setattr(carddav, "CardDavSource", lambda url, user, title="": real(url, user, title=title,
                                                                                    transport=srv.transport()))
    sync.add_carddav("https://dav.example.org/dav/", "sam")
    result = call("add_phone", "Ann Remote", "+1 555 010 0150")
    assert result == "Added phone to Ann Remote." and "0150" in srv.cards[f"{fake.BOOK}a.vcf"][1].decode()
    assert cards() == {}


def test_a_google_account_that_cannot_edit_is_named(linux, monkeypatch):
    class Source(ContactSource):
        id, title, writable = "google:a@example.org", "Google (a@example.org)", False

        async def read(self):
            return [Person(uid="people/c1", source=self.id, name="Gina Fox", phones=["555 0100"], writable=False)]
    holder = sync.Sync(source_list=lambda: [store.StoreSource(), Source()])
    monkeypatch.setattr(sync, "_sync", holder)
    result = call("add_email", "Gina", "g@example.org")
    assert "Google (a@example.org)" in str(result) and "only read" in str(result) and cards() == {}


def test_a_failed_write_is_a_plain_string_not_a_proof_of_nothing_changed(linux, monkeypatch):
    async def boom(*a, **k):
        raise ContactsError("That contact changed. Try again.", "conflict")
    call("create", "Sam Lee")
    monkeypatch.setattr(store.StoreSource, "add_phone", boom)
    result = call("add_phone", "Sam Lee", "555 0100")
    assert result == "(could not update Sam Lee: That contact changed. Try again.)" and not hasattr(result, "question")
    monkeypatch.setattr(store.StoreSource, "create", boom)
    assert call("create", "Eve").startswith("(could not create contact: That contact changed")


def test_every_write_asks_for_the_snapshot_to_be_pushed_again(linux, monkeypatch):
    poked = []
    monkeypatch.setattr(sync, "notify_changed", lambda: poked.append(1))
    call("create", "Sam Lee")
    call("add_phone", "Sam Lee", "555 0100")
    call("add_phone", "Nobody", "555 0100")
    assert len(poked) == 2


def test_the_tool_works_from_inside_a_running_loop_too(linux):
    async def inside():
        return call("create", "Loop Person")
    assert asyncio.run(inside()).startswith("Created contact Loop Person.")


def test_birthdays_on_linux_say_what_is_missing_in_linux_words(linux, monkeypatch):
    monkeypatch.setattr(contacts_tools, "birthdays_raw", lambda: {})
    text = contacts_tools.contact_dates()
    assert "Apple" not in text and "Mac" not in text and "Contacts.app" not in text
    monkeypatch.setattr(contacts_tools, "birthdays_raw", lambda: {"01-02": ["Ann Lee"]})
    assert "Ann Lee" in contacts_tools.contact_dates(days=366)


# --- the Mac is unchanged ----------------------------------------------------------------------

def test_off_linux_the_applescript_path_runs_exactly_as_before(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    scripts = []

    def osa(script):
        scripts.append(script)
        return subprocess.CompletedProcess([], 0, stdout="OK:Sam Lee\n" if "every person" in script else "", stderr="")
    monkeypatch.setattr(contacts_tools, "_osa", osa)
    monkeypatch.setattr(write, "create", lambda *a: pytest.fail("the Linux path ran on a Mac"))
    assert call("create", "Sam Lee").startswith("Created contact Sam Lee.")
    assert "Saved in Harbor" not in call("create", "Sam Lee")
    assert call("add_phone", "Sam Lee", "555 0100") == "Added phone to Sam Lee."
    assert 'make new person with properties {first name:"Sam", last name:"Lee"}' in scripts[0]
    monkeypatch.setattr(contacts_tools, "birthdays_raw", lambda: {})
    assert "on this Mac" in contacts_tools.contact_dates()
