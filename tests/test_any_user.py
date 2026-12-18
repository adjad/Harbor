"""Rules that must hold for anyone, not only someone in the US with an English name: mail
providers and organisations, names, hours, calendars, dates, units, zones, and the checks that
count words. Every value here is invented."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from service import calendar_names, public_mail, user_hours
from service.person_names import is_name


def test_public_mail_providers_of_other_countries_are_public():
    for domain in ("gmail.com", "web.de", "orange.fr", "libero.it", "qq.com", "naver.com", "mail.ru",
                   "yahoo.co.jp", "hotmail.fr", "outlook.de", "live.nl", "gmx.at", "yahoo.com.br"):
        assert public_mail.is_public_mail(domain), domain
    for domain in ("example.org", "yahoo.example.org", "outlookmail.example", "live.example.co.uk"):
        assert not public_mail.is_public_mail(domain), domain


def test_an_organisation_is_never_a_country_suffix():
    assert public_mail.organisation_domain("ana@cs.example.ac.uk") == "example.ac.uk"
    assert public_mail.organisation_domain("ana@mail.example.com.au") == "example.com.au"
    assert public_mail.organisation_domain("ana@dept.example.edu") == "example.edu"
    assert public_mail.organisation_domain("ana@ac.uk") == ""
    assert public_mail.organisation_domain("ana@web.de") == ""
    assert public_mail.organisation_domain("ana@someone.github.io") == ""


def test_own_account_suffixes_do_not_trust_a_whole_country(monkeypatch):
    from service.attention import exclusions
    import inspect
    source = inspect.getsource(exclusions._own_account_suffixes)
    assert "organisation_domain" in source and "labels[-2:]" not in source


def test_names_in_any_script_are_names():
    for name in ("José", "Zoë", "Søren", "Nguyễn", "O'Brien", "Anne-Marie", "प्रिया", "李雷", "Élodie"):
        assert is_name(name), name
    for bad in ("", "x1", "<b>", "a\nb", "http://x", "9lives", " Sam"):
        assert not is_name(bad), bad


def test_delegate_accepts_an_accented_owner_name():
    from service.delegate import store
    assert store.check_settings_change({"owner_name": "José"})["owner_name"] == "José"
    assert store.check_settings_change({"owner_name": "Zoë"})["owner_name"] == "Zoë"
    with pytest.raises(ValueError):
        store.check_settings_change({"owner_name": "Sam <script>"})


def test_a_name_that_is_also_a_word_is_only_swapped_when_it_is_the_name():
    from service.proactive import guard
    names = ["Will Park", "Will"]
    assert guard.second_person("This will break if the form is late.", names) == "This will break if the form is late."
    assert guard.second_person("Will it rain tomorrow?", names) == "Will it rain tomorrow?"
    assert guard.second_person("Dana asked Will about the form.", names) == "Dana asked you about the form."
    assert guard.second_person("Will posted the notes.", names) == "You posted the notes."
    assert guard.second_person("Will's form is due.", names) == "Your form is due."
    assert not guard.names_user("Class will be canceled", names)
    assert guard.names_user("Ask Will about it", names)
    # An ordinary name is unchanged behaviour.
    assert guard.second_person("Sam told Maya.", ["Sam"]) == "You told Maya."


def test_first_names_keep_their_accents(monkeypatch):
    from service.proactive import autoadd, triage
    assert autoadd._first_name("Élodie Martin") == "Élodie"
    assert autoadd._first_name("user1234") == ""
    monkeypatch.setattr("service.memory.identity.user_name", lambda: "Élodie Martin")
    assert triage.user_names() == ["Élodie Martin", "Élodie"]


def test_reply_name_reads_an_accented_person_as_a_person():
    from service.proactive import guard
    assert guard.reply_name("José Álvarez") == "José"
    assert guard.reply_name("Dana Reyes") == "Dana"
    assert guard.reply_name("One Tap Away") == "One Tap Away"


def test_holiday_and_birthday_calendars_in_other_languages():
    for name in ("US Holidays", "Feiertage in Deutschland", "Jours fériés en France", "Días festivos",
                 "Festività in Italia", "Feestdagen", "日本の祝日", "中国节假日", "대한민국 공휴일"):
        assert calendar_names.HOLIDAYS.search(name), name
    for name in ("Birthdays", "Geburtstage", "Anniversaires", "Cumpleaños"):
        assert calendar_names.BIRTHDAYS.search(name), name
    for name in ("Work", "Family", "Holiday planning notes".replace("Holiday", "Trip"), "Birthday party"):
        assert not calendar_names.HOLIDAYS.search(name) and not calendar_names.BIRTHDAYS.search(name), name


def _hours(monkeypatch, quiet, working=None):
    monkeypatch.setattr(user_hours, "quiet_hours", lambda: quiet)
    if working is not None:
        monkeypatch.setattr(user_hours, "working_hours", lambda: working)


def test_a_day_reminder_waits_for_the_end_of_quiet_hours(monkeypatch):
    zone = ZoneInfo("Europe/Berlin")
    _hours(monkeypatch, user_hours.Hours(22 * 60, 8 * 60))
    assert user_hours.morning(date(2027, 3, 4), zone) == datetime(2027, 3, 4, 9, 0, tzinfo=zone)
    _hours(monkeypatch, user_hours.Hours(2 * 60, 11 * 60))          # a night worker asleep at 9
    assert user_hours.morning(date(2027, 3, 4), zone) == datetime(2027, 3, 4, 11, 0, tzinfo=zone)
    _hours(monkeypatch, user_hours.Hours(0, 0))                     # no quiet hours
    assert user_hours.morning(date(2027, 3, 4), zone).hour == 9


def test_study_blocks_fit_the_persons_waking_hours(monkeypatch):
    _hours(monkeypatch, user_hours.Hours(2 * 60, 11 * 60))
    assert user_hours.awake((480, 1320)) == (11 * 60, 24 * 60)
    _hours(monkeypatch, user_hours.Hours(23 * 60, 7 * 60))
    assert user_hours.awake((480, 1320)) == (7 * 60, 23 * 60)
    _hours(monkeypatch, user_hours.Hours(0, 0))
    assert user_hours.awake((480, 1320)) == (480, 1320)


def test_the_evening_check_in_follows_the_end_of_the_working_day(monkeypatch):
    from service.assistant import checkin
    _hours(monkeypatch, user_hours.DEFAULT_QUIET, user_hours.Hours(9 * 60, 18 * 60, (0, 1, 2, 3, 4)))
    assert checkin.checkin_hour() == 17
    _hours(monkeypatch, user_hours.DEFAULT_QUIET, user_hours.Hours(9 * 60, 17 * 60, (0, 1, 2, 3, 4)))
    assert checkin.checkin_hour() == 17
    _hours(monkeypatch, user_hours.DEFAULT_QUIET, user_hours.Hours(11 * 60, 19 * 60 + 30, (0, 1, 2, 3, 4)))
    assert checkin.checkin_hour() == 19
    _hours(monkeypatch, user_hours.DEFAULT_QUIET, user_hours.Hours(14 * 60, 23 * 60, (0, 1, 2, 3, 4)))
    assert checkin.checkin_hour() == 21
    _hours(monkeypatch, user_hours.DEFAULT_QUIET, user_hours.Hours(6 * 60, 14 * 60, (0, 1, 2, 3, 4)))
    assert checkin.checkin_hour() == 17


def test_a_slash_date_in_a_reminder_title_is_read_the_local_way(monkeypatch):
    from service.assistant import stale_reminders
    monkeypatch.setenv("HARBOR_REGION", "GB")
    assert stale_reminders._title_date("4/3", date(2027, 3, 1)) == date(2027, 3, 4)
    assert stale_reminders._title_date("25/12", date(2027, 12, 1)) == date(2027, 12, 25)
    monkeypatch.setenv("HARBOR_REGION", "US")
    assert stale_reminders._title_date("4/3", date(2027, 4, 1)) == date(2027, 4, 3)
    assert stale_reminders._title_date("12/25", date(2027, 12, 1)) == date(2027, 12, 25)
    assert stale_reminders._title_date("25/12", date(2027, 12, 1)) == date(2027, 12, 25)   # can only be the 25th


def test_pints_and_gallons_are_the_persons_own(monkeypatch):
    from service.tools import conversions
    monkeypatch.setenv("HARBOR_REGION", "US")
    assert conversions.convert_units(1, "gallon", "l") == "1 gallon = 3.7854 l"
    monkeypatch.setenv("HARBOR_REGION", "GB")
    assert conversions.convert_units(1, "gallon", "l") == "1 gallon (imperial) = 4.5461 l"
    assert conversions.convert_units(1, "pint", "ml") == "1 pint (imperial) = 568.2613 ml"
    assert conversions.convert_units(1, "US gallon", "l") == "1 gallon (US) = 3.7854 l"
    monkeypatch.setenv("HARBOR_REGION", "DE")
    assert conversions.convert_units(1, "gallon", "l") == "1 gallon (US) = 3.7854 l"
    assert conversions.convert_units(2, "l", "ml") == "2 l = 2,000 ml"


def test_a_decimal_comma_is_a_decimal():
    from service.tools import conversions
    assert conversions.calculate("3,5 * 2") == "7"
    assert conversions.calculate("1,200 + 1") == "1,201"
    assert conversions.calculate("max(1,2)") == "2"
    assert conversions.calculate("sum([1,2])") == "3"


def test_time_zone_abbreviations_of_other_places(monkeypatch):
    from service.tools import reference_tools as ref
    assert str(ref._resolve_zone("EST")) == "EST" and str(ref._resolve_zone("MST")) == "MST"   # as before
    assert str(ref._resolve_zone("CET")) == "Europe/Paris"
    assert ref.world_time("CET").startswith("In CET it's")
    assert str(ref._resolve_zone("JST")) == "Asia/Tokyo"
    assert str(ref._resolve_zone("AEST")) == "Australia/Sydney"
    # "IST" is India's, Ireland's and Israel's: answered only where the person is in one.
    for elsewhere in ("US", "GB", ""):
        monkeypatch.setenv("HARBOR_REGION", elsewhere)
        assert ref._resolve_zone("IST") is None and ref.world_time("IST").startswith("(error")
    monkeypatch.setenv("HARBOR_REGION", "IN")
    assert str(ref._resolve_zone("IST")) == "Asia/Kolkata" and ref.world_time("IST").startswith("In IST it's")
    monkeypatch.setenv("HARBOR_REGION", "IE")
    assert str(ref._resolve_zone("IST")) == "Europe/Dublin"
    monkeypatch.setenv("HARBOR_REGION", "IL")
    assert str(ref._resolve_zone("IST")) == "Asia/Jerusalem"


def test_distances_lead_with_the_persons_unit(monkeypatch):
    from service.tools import maps_travel
    monkeypatch.setenv("HARBOR_REGION", "US")
    assert maps_travel._km(16093.44) == "10.0 mi (16.1 km)"
    monkeypatch.setenv("HARBOR_REGION", "FR")
    assert maps_travel._km(16093.44) == "16.1 km (10.0 mi)"


def test_news_comes_from_the_persons_own_edition(monkeypatch):
    from service.tools import web_tools
    monkeypatch.setenv("HARBOR_REGION", "IN")
    assert web_tools._news_edition() == "IN"
    monkeypatch.setenv("HARBOR_REGION", "DE")        # no English edition: the US one
    assert web_tools._news_edition() == "US"
    monkeypatch.delenv("HARBOR_REGION")
    monkeypatch.setenv("LANG", "C")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_CTYPE", raising=False)
    assert web_tools._news_edition() == "US"


def test_a_line_in_another_script_still_needs_support():
    from service.research import citations, textutil
    rows = [{"quote": "The bridge opened in 1932 after eight years of work.", "title": "Bridge history"}]
    assert not citations.line_supported("这座桥梁由著名建筑师设计并获得国际大奖", rows)
    assert not citations.line_supported("Мост был разрушен во время сильного наводнения", rows)
    same = [{"quote": "这座桥梁于1932年建成通车", "title": "桥梁历史"}]
    assert citations.line_supported("这座桥梁于1932年建成", same)
    assert citations.line_supported("The bridge opened in 1932.", rows)
    assert "naïve" in textutil.terms("a naïve reading") and "桥梁" in textutil.terms("这座桥梁")


def test_school_and_government_sources_of_other_countries():
    from service.research.rank import classify_source
    assert classify_source(url="", domain="www.example.ac.in", title="")[0] == "academic"
    assert classify_source(url="", domain="example.edu.au", title="")[0] == "academic"
    assert classify_source(url="", domain="service.gov.uk", title="")[0] == "official"
    assert classify_source(url="", domain="www.example.go.jp", title="")[0] == "official"
    assert classify_source(url="", domain="example.gouv.fr", title="")[0] == "official"
    assert classify_source(url="", domain="gov.example.com", title="")[0] != "official"


def test_codes_named_in_other_languages_are_masked():
    from service.tools import imessage_tools as im
    for text in ("Ihr Bestätigungscode lautet 482913", "Tu código de verificación es 482913",
                 "Votre code de vérification est 482913", "您的验证码是482913", "482913 は認証コードです"):
        assert "482913" not in im.redact_secret_values(text), text
    assert "2027" in im.redact_secret_values("Der Kurs beginnt 2027 in Berlin")


def test_the_notes_trash_folder_has_a_name_in_every_language(monkeypatch, tmp_path):
    import plistlib
    from service.tools import notes_write
    table = tmp_path / "Localizable.loctable"
    table.write_bytes(plistlib.dumps({"de": {"Recently Deleted": "Zuletzt gelöscht"},
                                      "en": {"Recently Deleted": "Recently Deleted"}, "x": "junk",
                                      "fr": {"Recently Deleted": 'Suppr. "récentes"'}}))
    monkeypatch.setattr(notes_write, "_TRASH_NAMES_FILE", str(table))
    monkeypatch.setattr(notes_write, "_trash_names", None)
    assert notes_write.trash_names() == ("Recently Deleted", 'Suppr. "récentes"', "Zuletzt gelöscht")
    assert notes_write._trash_list() == '{"Recently Deleted", "Suppr. \\"récentes\\"", "Zuletzt gelöscht"}'
    monkeypatch.setattr(notes_write, "_TRASH_NAMES_FILE", str(tmp_path / "missing"))
    monkeypatch.setattr(notes_write, "_trash_names", None)
    assert notes_write.trash_names() == ("Recently Deleted",)


def test_desktop_and_documents_are_looked_in_only_where_they_were_before(tmp_path):
    from service.engine import manager
    home = tmp_path / "home"
    for rel in manager.USER_MODEL_DIRS:
        (home / rel).mkdir(parents=True)
    assert manager.user_model_dirs(home, listed_before=set()) == [home / ".omlx/models"]
    before = {str(home / "Desktop/OMLX_Model_Files")}
    assert manager.user_model_dirs(home, listed_before=before) == [home / "Desktop/OMLX_Model_Files",
                                                                  home / ".omlx/models"]


def test_reply_prefixes_of_other_mail_programs():
    from service.providers.mail import compose
    assert compose.reply_subject("AW: Mittagessen") == "AW: Mittagessen"
    assert compose.reply_subject("SV: Lunch") == "SV: Lunch"
    assert compose.reply_subject("Lunch") == "Re: Lunch"


def test_buttons_that_send_or_buy_in_other_languages():
    from service.browser.link import tools
    for label in ("Comprar ahora", "Jetzt kaufen", "Payer", "Acquista", "Купить", "立即购买", "購入する", "구매하기"):
        assert tools._SENDS.search(label), label
    for label in ("Weiter", "Más información", "Ouvrir le menu", "次へ"):
        assert not tools._SENDS.search(label), label
