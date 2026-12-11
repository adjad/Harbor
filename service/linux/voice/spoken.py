"""What of a Markdown reply a voice should say, and how its numbers are read out.

`plain` is the Mac app's SpokenText (app/Sources/HarborApp/VoiceCapture.swift): the
words without symbols, links, code or emoji, cut at a sentence once it runs long.

`english` then writes out what a small speech model cannot read by itself. Apple's
voices turn "$5.20" and "14:30" into words on their own; the models Harbor runs on
Linux take the words and silently skip what they do not know, so "Dentist at 2:30 PM"
would be read without its time. Everything here is plain text in, plain text out.
"""
from __future__ import annotations

import re
import unicodedata

MAX_CHARACTERS = 900
_REST = " The rest is on screen."
_LOOKED_AT = 20_000             # of a reply: far more Markdown than MAX_CHARACTERS words need

# --- Markdown to words ------------------------------------------------------------

_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")
_CODE = re.compile(r"`([^`]*)`")
_MARKS = re.compile(r"(\*\*|__|\*|~~)")
_BULLETS = ("- [ ] ", "- [x] ", "- ", "* ", "+ ", "• ")
_RULE = set("-*_=|:")


def _is_emoji(char: str) -> bool:
    code = ord(char)
    if code < 128:
        return False
    return (code in (0xFE0F, 0x200D) or 0x1F000 <= code <= 0x1FAFF or 0x2600 <= code <= 0x27BF
            or 0x2B00 <= code <= 0x2BFF or 0x231A <= code <= 0x231B or 0x23E9 <= code <= 0x23FA)


def plain(markdown: str, *, whole: bool = False) -> str:
    """The words of a Markdown reply, at most about MAX_CHARACTERS of them unless `whole`."""
    if not whole:
        markdown = markdown[:_LOOKED_AT]
    lines = []
    in_code = False
    for raw in _math(markdown).splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not line or all(c in _RULE for c in line):
            continue
        text = line.lstrip("#>").lstrip() if line[0] in "#>" else line
        for bullet in _BULLETS:
            if text.startswith(bullet):
                text = text[len(bullet):]
                break
        text = _LINK.sub(r"\1", text)
        text = _URL.sub("", text)
        text = _CODE.sub(r"\1", text)
        text = _MARKS.sub("", text)
        text = text.replace("|", ", ")
        text = "".join(c for c in text if not _is_emoji(c)).strip()
        if not text:
            continue
        # Each line is its own sentence when spoken.
        if text[-1] not in ".!?:;,":
            text += "."
        lines.append(text)
    words = re.sub(r"\s{2,}", " ", " ".join(lines))
    return words if whole else _cut(words)


def _cut(text: str) -> str:
    if len(text) <= MAX_CHARACTERS:
        return text
    head = text[:MAX_CHARACTERS]
    end = max(head.rfind(mark) for mark in ".!?")
    if end > MAX_CHARACTERS // 3:
        return head[:end + 1] + _REST
    return head + "…" + _REST


# --- Math -------------------------------------------------------------------------

_COMMANDS = {
    "Delta": "delta", "Sigma": "sigma", "Omega": "omega", "times": "times", "cdot": "times",
    "div": "divided by", "pm": "plus or minus", "le": "is at most", "leq": "is at most",
    "ge": "is at least", "geq": "is at least", "ne": "is not equal to", "neq": "is not equal to",
    "approx": "is about", "infty": "infinity", "sum": "the sum of", "prod": "the product of",
    "int": "the integral of", "to": "to", "rightarrow": "to", "circ": "degrees", "quad": "",
    "left": "", "right": "", "cdots": "and so on", "ldots": "and so on", "dots": "and so on",
}
_SPAN = re.compile(r"\$\$(.{1,1000}?)\$\$|\\\[(.{1,1000}?)\\\]|\\\((.{1,1000}?)\\\)"
                   r"|(?<![\w$])\$(?=[^\s$])([^$\n]*?[^\s$])\$(?![\w$])", re.S)
_MATH_SIGN = re.compile(r"[\\^_=+*/<>{}]|^[A-Za-z]$")


def _math(text: str) -> str:
    if "$" not in text and "\\" not in text:
        return text

    def words(match: re.Match) -> str:
        body = next(group for group in match.groups() if group is not None)
        # "$5 and $10" is two prices: a lone-dollar span needs a mark only math has.
        if match.group(4) is not None and not _MATH_SIGN.search(body):
            return match.group(0)
        said = _formula(body)
        return said if match.group(1) is None and match.group(2) is None else f"\n{said}\n"
    # Code fences keep their text: `plain` drops them whole.
    return "```".join(part if i % 2 else _SPAN.sub(words, part) for i, part in enumerate(text.split("```")))


def _formula(body: str) -> str:
    for _ in range(4):                       # nested fractions and roots, innermost first
        body = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r" \1 over \2 ", body)
        body = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r" the square root of \1 ", body)
        body = re.sub(r"\\(?:text|mathrm|mathbf|operatorname|bar|vec|tilde)\s*\{([^{}]*)\}", r" \1 ", body)
        body = re.sub(r"\\hat\s*\{([^{}]*)\}", r" \1 hat ", body)
    body = re.sub(r"\^\s*(?:\{2\}|2(?!\d))", " squared ", body)
    body = re.sub(r"\^\s*(?:\{3\}|3(?!\d))", " cubed ", body)
    body = re.sub(r"\^\s*(?:\{([^{}]*)\}|(\w))", lambda m: f" to the power {m.group(1) or m.group(2)} ", body)
    body = re.sub(r"_\s*(?:\{([^{}]*)\}|(\w))", lambda m: f" {m.group(1) or m.group(2)} ", body)
    body = re.sub(r"\\([A-Za-z]+)", lambda m: f" {_COMMANDS.get(m.group(1), m.group(1))} ", body)
    for sign, said in (("=", "equals"), ("+", "plus"), ("*", "times"), ("<", "is less than"),
                       (">", "is greater than"), ("/", "over"), ("-", "minus")):
        body = body.replace(sign, f" {said} ")
    return " ".join(re.sub(r"[{}\\&]", " ", body).split())


# --- Numbers in English -----------------------------------------------------------

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
         "sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = ((10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"))
_ORDINALS = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
             "nine": "ninth", "twelve": "twelfth"}
_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_SHORT = {m[:3].lower(): m for m in _MONTHS} | {"sept": "September"}
_CURRENCY = {"$": ("dollar", "dollars", "cent", "cents"), "€": ("euro", "euros", "cent", "cents"),
             "£": ("pound", "pounds", "penny", "pence"), "¥": ("yen", "yen", "", ""),
             "₹": ("rupee", "rupees", "paisa", "paise")}
_SCALE_SHORT = {"k": "thousand", "m": "million", "bn": "billion", "b": "billion"}
_UNITS = {
    "km/h": ("kilometer per hour", "kilometers per hour"), "mph": ("mile per hour", "miles per hour"),
    "km": ("kilometer", "kilometers"), "cm": ("centimeter", "centimeters"),
    "mm": ("millimeter", "millimeters"), "kg": ("kilogram", "kilograms"), "mg": ("milligram", "milligrams"),
    "ml": ("milliliter", "milliliters"), "lb": ("pound", "pounds"), "lbs": ("pound", "pounds"),
    "oz": ("ounce", "ounces"), "ft": ("foot", "feet"), "mi": ("mile", "miles"),
    "min": ("minute", "minutes"), "mins": ("minute", "minutes"), "hr": ("hour", "hours"),
    "hrs": ("hour", "hours"), "sec": ("second", "seconds"), "ms": ("millisecond", "milliseconds"),
    "GB": ("gigabyte", "gigabytes"), "MB": ("megabyte", "megabytes"), "KB": ("kilobyte", "kilobytes"),
    "TB": ("terabyte", "terabytes"), "GHz": ("gigahertz", "gigahertz"), "Hz": ("hertz", "hertz"),
    "kWh": ("kilowatt hour", "kilowatt hours"), "W": ("watt", "watts"), "m": ("meter", "meters"),
    "g": ("gram", "grams"), "h": ("hour", "hours"),
}
_ABBREVIATIONS = {
    "Dr.": "Doctor", "Mr.": "Mister", "Mrs.": "Missus", "Ms.": "Miz", "Prof.": "Professor", "St.": "Saint",
    "vs.": "versus", "vs": "versus", "e.g.": "for example", "i.e.": "that is", "etc.": "et cetera",
    "approx.": "approximately", "w/": "with",
}
_DAYS = {"Mon": "Monday", "Tue": "Tuesday", "Tues": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday",
         "Thur": "Thursday", "Thurs": "Thursday", "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"}
_FRACTIONS = {"½": " and a half", "¼": " and a quarter", "¾": " and three quarters"}
_SIGNS = {"°C": " degrees Celsius ", "°F": " degrees Fahrenheit ", "°": " degrees ", "&": " and ",
          "%": " percent ", "+": " plus ", "=": " equals ", "@": " at ", "×": " times ", "÷": " divided by ",
          "≤": " at most ", "≥": " at least ", "≈": " about ", "→": " to ", "#": " number ", "~": " about ",
          "<": " less than ", ">": " greater than "}


def cardinal(number: int) -> str:
    if number < 0:
        return "minus " + cardinal(-number)
    if number < 20:
        return _ONES[number]
    if number < 100:
        tens, one = divmod(number, 10)
        return _TENS[tens] + (f" {_ONES[one]}" if one else "")
    if number < 1000:
        hundreds, rest = divmod(number, 100)
        return f"{_ONES[hundreds]} hundred" + (f" {cardinal(rest)}" if rest else "")
    if number >= 10 ** 15:                   # beyond the named scales: read the digits
        return digits(str(number))
    size, name = next(scale for scale in _SCALES if number >= scale[0])
    count, rest = divmod(number, size)
    return f"{cardinal(count)} {name}" + (f" {cardinal(rest)}" if rest else "")


def ordinal(number: int) -> str:
    head, _, last = cardinal(number).rpartition(" ")
    if last in _ORDINALS:
        last = _ORDINALS[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return f"{head} {last}".strip()


def digits(text: str) -> str:
    return " ".join(_ONES[int(c)] for c in text if c in "0123456789")


def year(number: int) -> str:
    if not 1100 <= number <= 2099 or number % 1000 < 10:
        return cardinal(number)
    high, low = divmod(number, 100)
    if low == 0:
        return f"{cardinal(high)} hundred"
    return f"{cardinal(high)} {'oh ' if low < 10 else ''}{cardinal(low)}"


def decimal(text: str) -> str:
    """"1,234.50" as words; digits after the point are read one by one."""
    whole, _, part = text.replace(",", "").partition(".")
    if len(whole) > 15 or (len(whole) > 1 and whole[0] == "0" and not part):
        said = digits(whole)
    else:
        said = cardinal(int(whole or "0"))
    return f"{said} point {digits(part)}" if part else said


def _clock(hour: int, minute: int, half: str) -> str:
    half = " ".join(half.upper().replace(".", ""))
    if not half and hour in (0, 24) and minute == 0:
        return "midnight"
    said = cardinal(hour)
    if minute:
        said += f" oh {cardinal(minute)}" if minute < 10 else f" {cardinal(minute)}"
    elif not half:
        said += " o'clock" if 1 <= hour <= 12 else " hundred"
    return f"{said} {half}".strip()


def _time(match: re.Match) -> str:
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 24 or minute > 59:
        return match.group(0)
    return _clock(hour, minute, match.group(3) or "")


def _money(match: re.Match) -> str:
    sign, amount, scale = match.group(1), match.group(2).replace(",", ""), match.group(3)
    one, many, cent, cents = _CURRENCY[sign]
    if scale:
        return f"{decimal(amount)} {_SCALE_SHORT.get(scale.lower(), scale.lower())} {many}"
    whole, _, part = amount.partition(".")
    if part and (len(part) != 2 or not cent):
        return f"{decimal(amount)} {many}"
    units, small = int(whole or "0"), int(part or "0")
    said = []
    if units or not small:
        said.append(f"{cardinal(units)} {one if units == 1 else many}")
    if small:
        said.append(f"{cardinal(small)} {cent if small == 1 else cents}")
    return " and ".join(said)


def _month(word: str) -> str | None:
    key = word.rstrip(".").lower()
    return _MONTH_SHORT.get(key) or next((m for m in _MONTHS if m.lower() == key), None)


def _date(month: str, day: int, of_year: str | None) -> str:
    return f"{month} {ordinal(day)}" + (f", {year(int(of_year))}" if of_year else "")


def _iso(match: re.Match) -> str:
    month, day = int(match.group(2)), int(match.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return match.group(0)
    return _date(_MONTHS[month - 1], day, match.group(1))


def _month_day(match: re.Match) -> str:
    month, day = _month(match.group(1)), int(match.group(2))
    return _date(month, day, match.group(3)) if month and 1 <= day <= 31 else match.group(0)


def _day_month(match: re.Match) -> str:
    month, day = _month(match.group(2)), int(match.group(1))
    if not month or not 1 <= day <= 31:
        return match.group(0)
    return f"the {ordinal(day)} of {month}" + (f", {year(int(match.group(3)))}" if match.group(3) else "")


def _unit(match: re.Match) -> str:
    one, many = _UNITS[match.group(2)]
    return f"{decimal(match.group(1))} {one if match.group(1) == '1' else many}"


def _is_phone(text: str) -> bool:
    return 7 <= sum(c.isdigit() for c in text) <= 15 and bool(re.search(r"\d[ ().-]+\d{3,4}$", text))


def _phone(match: re.Match) -> str:
    text = match.group(0)
    return ", ".join(digits(group) for group in re.findall(r"\d+", text)) if _is_phone(text) else text


def _bare(match: re.Match) -> str:
    text = match.group(0)
    said = year(int(text)) if re.fullmatch(r"1[1-9]\d\d|20\d\d", text) else decimal(text)
    return f" {said} "


_MONTH_NAMES = (r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
                r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b\.?")
_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_HALF = r"([AaPp]\.[Mm]\.|[AaPp][Mm])(?![A-Za-z])"
_HELD = "\x00"                               # a hyphen inside a date or phone number
# In order: the first rule that fits a stretch of text has it.
_RULES: tuple[tuple[re.Pattern, object], ...] = (
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
     lambda m: m.group(0).replace("@", " at ").replace(".", " dot ").replace("_", " underscore ")),
    (re.compile(r"\b(?:www\.)?((?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|edu|gov|app|uk))\b(?:/\S*)?", re.I),
     lambda m: m.group(1).replace(".", " dot ")),
    (re.compile(r"\b(\d{4})-(\d\d)-(\d\d)\b"), _iso),
    (re.compile(_MONTH_NAMES + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?![:.]\d)(?:,?\s+(\d{4})\b)?"), _month_day),
    (re.compile(r"\b(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH_NAMES + r"(?:,?\s+(\d{4})\b)?"),
     _day_month),
    (re.compile(r"\b(\d{1,2}):(\d\d)(?::\d\d)?\b(?:\s*" + _HALF + r")?"), _time),
    (re.compile(r"\b(\d{1,2})\s*" + _HALF), lambda m: _clock(int(m.group(1)), 0, m.group(2))),
    (re.compile(r"([$€£¥₹])\s?(" + _NUMBER + r")(?:\s?(k|K|m|M|bn|b|B|thousand|million|billion|trillion)\b)?"),
     _money),
    (re.compile(r"(?<![\w.])\+?\(?\d[\d ().-]{5,}\d\b(?!\.\d)"), _phone),
    (re.compile(r"(?<![\w.])(" + _NUMBER + r")\s?("
                + "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True)) + r")(?![\w/])"), _unit),
    (re.compile(r"\b\d{1,4}(?:\.\d{1,4}){2,}\b"),
     lambda m: " point ".join(cardinal(int(p)) for p in m.group(0).split("."))),
    (re.compile(r"\b(\d{1,9})(?:st|nd|rd|th)\b"), lambda m: ordinal(int(m.group(1)))),
)


def _hold(match: re.Match) -> str:
    text = match.group(0)
    return text.replace("-", _HELD) if re.fullmatch(r"\d{4}-\d\d-\d\d", text) or _is_phone(text) else text


def english(text: str) -> str:
    """`text` with numbers, dates, times, money, units and signs written as English words."""
    for sign, said in _FRACTIONS.items():    # before NFKC makes "2½" into "21/2"
        text = re.sub(r"(?<!\d)" + sign, said.replace(" and ", " ").replace("a half", "half"), text)
        text = text.replace(sign, said)
    text = unicodedata.normalize("NFKC", text).translate(
        {0x2019: "'", 0x2018: "'", 0x201C: " ", 0x201D: " ", 0x2011: "-", 0: " "})
    # A range reads as "to": "2-4 PM", "$5-$10", "2:00–3:30"; a date or phone number is not one.
    text = re.sub(r"(?<![\w.])\+?\d[\d().-]*-\d{2,4}\b", _hold, text)
    text = re.sub(r"(?<=\d)\s?[–—-]\s?(?=[$€£¥₹]?\d)", " to ", text).replace(_HELD, "-")
    for short, said in _ABBREVIATIONS.items():
        text = re.sub(r"(?<![\w.])" + re.escape(short) + r"(?!\w)", said, text)
    text = re.sub(r"\b(" + "|".join(_DAYS) + r")\b\.?(?=,|\s+(?:" + _MONTH_NAMES + r"|\d|at\b))",
                  lambda m: _DAYS[m.group(1)], text)
    for pattern, said in _RULES:
        text = pattern.sub(said, text)
    text = re.sub(r"(?<![\w.])-(?=\d)", "minus ", text)
    text = re.sub(r"(?<=\d)\s?/\s?(?=\d)", " slash ", text)
    text = re.sub(r"(?<![\d.])(?:" + _NUMBER + r")(?!\d)", _bare, text)
    for sign, said in _SIGNS.items():
        text = text.replace(sign, said)
    text = text.replace("/", " or ")
    text = re.sub(r"\s*[–—]\s*", ", ", text)
    text = re.sub(r"[\[\]{}()*_^\\|\"]", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return " ".join(text.split())


def sentences(text: str, longest: int = 240) -> list[str]:
    """`text` in pieces to speak one after another, so the first can play while the next is made."""
    out: list[str] = []
    for piece in re.split(r"(?<=[.!?])\s+", text):
        piece = piece.strip()
        while len(piece) > longest:
            cut = max(piece.rfind(mark, 0, longest) for mark in (", ", "; ", ": "))
            if cut < longest // 3:
                cut = piece.rfind(" ", 0, longest)
            if cut <= 0:
                cut = longest - 1
            out.append(piece[:cut + 1].strip())
            piece = piece[cut + 1:].strip()
        if piece:
            out.append(piece)
    return out
