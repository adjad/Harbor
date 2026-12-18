"""The names macOS, Google and Outlook give the holiday and birthday calendars they add, in
the languages they most often appear in. Their entries mark a day; nobody is busy for them.
Birthdays are matched in the plural only: a "Birthday party" calendar is the person's own."""
from __future__ import annotations

import re

_HOLIDAYS = (r"holidays?|feiertage|jours? f[eé]ri[eé]s|festivos|d[ií]as festivos|feriados|festivit[aà]|feestdagen|"
             r"helgdagar|helligdag(?:e|er)|pyh[aä]p[aä]iv[aä]t|[sś]wi[eę]ta|sv[aá]tky|[uü]nnepnapok|"
             r"resmi tatiller|праздники|свята")
_BIRTHDAYS = r"birthdays|geburtstage|anniversaires|cumplea[nñ]os|compleanni|verjaardagen|anivers[aá]rios"
# Chinese, Japanese and Korean write no spaces, so these are found inside the name.
_UNSPACED = r"祝日|休日|节假日|節假日|假期|공휴일|휴일"

HOLIDAYS = re.compile(rf"\b(?:{_HOLIDAYS})\b|{_UNSPACED}", re.I)
BIRTHDAYS = re.compile(rf"\b(?:{_BIRTHDAYS})\b", re.I)
