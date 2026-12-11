"""How an English word is said, as the phonemes the Kokoro voice was trained on.

The voice's own word list (Misaki's, Apache-2.0) covers about 180,000 words. The speech
runtime silently skips a word that isn't in it, so "Tell Rodrigo about Kubernetes" would
be read without either name. Here such a word is said from a known word it is built on,
letter by letter when it is an abbreviation, and otherwise by spelling rules.

The rules are written for this file. No espeak-ng code or data is used: its licence (GPL)
does not fit Harbor's package. They are a fallback for names and new words, not a
dictionary: wrong stress is expected now and then, a missing word is not.

Symbols beyond the usual IPA: A, I, W, Y, O and Q are the vowels of day, eye, now, boy,
go (American) and go (British).
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

VOWELS = "AIOQWYaiuæɑɐɒɔəɚɛɜɪʊʌᵊᵻ"
_STRESS = "ˈˌ"
_PAUSES = ".,!?;:—…"

# Said differently before a vowel, or weakly inside a sentence.
_WEAK = {"a": "ɐ", "an": "ən", "and": "ənd", "of": "əv", "at": "ət", "for": "fəɹ", "from": "fɹəm",
         "can": "kən", "than": "ðən", "as": "əz"}
_WEAK_GB = _WEAK | {"for": "fə"}
_LETTERS = {"a": "ˈA", "b": "bˈi", "c": "sˈi", "d": "dˈi", "e": "ˈi", "f": "ˈɛf", "g": "ʤˈi", "h": "ˈAʧ",
            "i": "ˈI", "j": "ʤˈA", "k": "kˈA", "l": "ˈɛl", "m": "ˈɛm", "n": "ˈɛn", "o": "ˈO", "p": "pˈi",
            "q": "kjˈu", "r": "ˈɑɹ", "s": "ˈɛs", "t": "tˈi", "u": "jˈu", "v": "vˈi", "w": "dˈʌbᵊlju",
            "x": "ˈɛks", "y": "wˈI", "z": "zˈi"}

# Spelling to sound, the longest match first. "^" and "$" are the word's ends. A rule's
# pattern may look behind or ahead; only its own letters are used up.
_RULES = [(re.compile(pattern), sound) for pattern, sound in (
    # several letters, one sound
    (r"tch", "ʧ"), (r"sch(?=[aeiouwlmnr])", "ʃ"), (r"dge", "ʤ"), (r"^kn", "n"), (r"^gn", "n"), (r"^wr", "ɹ"),
    (r"^ps", "s"), (r"^mc(?=[^aeiou])", "mək"), (r"^mc", "mək"), (r"^x", "z"), (r"ough", "O"), (r"augh", "ɔ"),
    (r"eigh", "A"), (r"igh", "I"), (r"tion$", "ʃən"), (r"tions$", "ʃənz"), (r"sion$", "ʒən"), (r"cious$", "ʃəs"),
    (r"tious$", "ʃəs"), (r"ture$", "ʧəɹ"), (r"^ch(?=[lr])", "k"), (r"ch", "ʧ"), (r"sh", "ʃ"), (r"th", "θ"),
    (r"ph", "f"), (r"wh", "w"), (r"gh(?=[aeiou])", "ɡ"), (r"gh", ""), (r"ck", "k"), (r"cq", "k"), (r"qu", "kw"),
    (r"q", "k"), (r"zz", "z"), (r"dj", "ʤ"), (r"ng(?=$|[^aeiourl])", "ŋ"), (r"n(?=[kxq])", "ŋ"),
    (r"kh", "k"), (r"bh", "b"), (r"dh", "d"), (r"rh", "ɹ"), (r"zh", "ʒ"),
    # vowels with r
    (r"(?:air|ayr|aire|are)$", "ɛɹ"), (r"(?:ear|eer|ier|ere)$", "ɪɹ"), (r"(?:ire|yre)$", "Iəɹ"),
    (r"(?:ore|oor|oar)$", "ɔɹ"), (r"ure$", "jʊɹ"), (r"(?:er|or|ar|yr)$", "əɹ"), (r"(?:ers|ors|ars)$", "əɹz"),
    (r"er(?=[^aeiouyr])", "ɜɹ"), (r"[iu]r(?=$|[^aeiouyr])", "ɜɹ"), (r"ar(?=[^aeiouyr])", "ɑɹ"),
    (r"or(?=$|[^aeiouyr])", "ɔɹ"),
    # vowel pairs
    (r"eau", "O"), (r"ai|ay|ei|ey(?!$)", "A"), (r"ey$", "i"), (r"ee|ea", "i"), (r"ie$", "i"), (r"ie(?=[nlrt]$)", "iɛ"),
    (r"ie", "i"), (r"oa|oe", "O"), (r"oo", "u"), (r"ou", "W"), (r"ow$", "O"), (r"ow", "W"), (r"oi|oy", "Y"),
    (r"au|aw", "ɔ"), (r"eu|ew", "u"), (r"ui", "wi"), (r"ue$", "u"), (r"aa", "ɑ"), (r"ii", "i"), (r"uu", "u"),
    (r"i(?=[ao])", "i"), (r"u(?=[ao])", "w"),
    # a vowel lengthened by a silent e
    (r"a(?=[^aeiouywxr]e$)", "A"), (r"i(?=[^aeiouywxr]e$)", "I"), (r"o(?=[^aeiouywxr]e$)", "O"),
    (r"u(?=[^aeiouywxr]e$)", "u"), (r"a(?=[^aeiouywxr]es$)", "A"), (r"o(?=[^aeiouywxr]es$)", "O"),
    (r"(?<=[^aeiou])le$", "ᵊl"), (r"(?<=[^aeiou])les$", "ᵊlz"), (r"(?<=[aeiouy][^aeiouy])e$", ""),
    (r"(?<=[^aeiouy]{2})e$", ""), (r"(?<=[ptkf])es$", "s"), (r"(?<=[^aeiouyscxz])es$", "z"),
    # single vowels: at the end, before one consonant and a vowel, otherwise short
    (r"a$", "ə"), (r"e$", "i"), (r"i$", "i"), (r"o$", "O"), (r"u$", "u"), (r"y$", "i"), (r"^y(?=[aeiou])", "j"),
    (r"(?<=[aeiou])y(?=[aeiou])", "j"), (r"y", "ɪ"),
    (r"o(?=[^aeiouywx][aeiouy])", "O"), (r"u(?=[^aeiouywx][aeiouy])", "u"), (r"a(?=[^aeiouywx][iou])", "ɑ"),
    (r"a", "æ"), (r"e", "ɛ"), (r"i", "ɪ"), (r"o", "ɑ"), (r"u", "ʌ"),
    # consonants
    (r"c(?=[eiy])", "s"), (r"g(?=[eiy])(?!i[lr]|e[tr])", "ʤ"), (r"s$", "s"), (r"(?<=[aeiou])s(?=[aeiou])", "z"),
    (r"x", "ks"), (r"j", "ʤ"), (r"r", "ɹ"), (r"g", "ɡ"), (r"c", "k"), (r"y", "j"),
    (r"([bdfhklmnpstvwz])", r"\1"),
)]
_STARTS = [(rule, sound) for rule, sound in _RULES if rule.pattern.startswith("^")]
_REST = [(rule, sound) for rule, sound in _RULES if not rule.pattern.startswith("^")]
_TOKEN = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*|[.,!?;:—…]")
_CAMEL = re.compile(r"[A-Z]{2,}(?![a-z])|[A-Z]?[a-z]+|[A-Z]")
# Letters that keep no plain one when their accent is taken off.
_FOLDED = str.maketrans({"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ð": "th", "þ": "th", "ł": "l", "ı": "i"})


def load(path: Path) -> dict[str, str]:
    """The voice's word list: "word p h o n e m e s" on each line."""
    words: dict[str, str] = {}
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            word, _, sounds = line.rstrip("\n").partition(" ")
            if sounds:
                words.setdefault(word, sounds.replace(" ", ""))
    return words


def _plain(word: str) -> str:
    """Lower case with the accents off, so "José" is looked up as "jose"."""
    folded = unicodedata.normalize("NFD", word.lower().replace("’", "'")).translate(_FOLDED)
    return "".join(c for c in folded if not unicodedata.combining(c))


def _ended(sounds: str, ending: str) -> str:
    """`sounds` with the plural or past ending English gives it."""
    last = sounds[-1:]
    if ending == "s":
        return sounds + ("ᵻz" if last in "szʃʒʧʤ" else "s" if last in "ptkfθ" else "z")
    return sounds + ("ᵻd" if last in "tdɾ" else "t" if last in "pkfθsʃʧ" else "d")


class English:
    """Says words the way one of the voice's two word lists, American or British, does."""

    def __init__(self, words: dict[str, str], *, british: bool = False) -> None:
        self.words, self.british = words, british

    # --- sentences

    def sentence(self, text: str) -> str:
        """Phonemes for one sentence of words; numbers and signs must already be words
        (spoken.english). Punctuation the voice pauses at is kept."""
        tokens = _TOKEN.findall(text)
        out = ""
        for at, token in enumerate(tokens):
            if token in _PAUSES:
                out = out.rstrip() + token + " "
                continue
            following = next((t for t in tokens[at + 1:at + 2] if t not in _PAUSES), "")
            out += self._in_context(token, following) + " "
        return out.strip()

    def _in_context(self, token: str, following: str) -> str:
        word = token.lower()
        if word in ("the", "to") or (word in _WEAK and token != "A" and following):
            vowel = self.word(following).lstrip(_STRESS)[:1] in VOWELS if following else False
            if word == "the":
                return "ði" if vowel else "ðə"
            if word == "to":
                return "tʊ" if vowel or not following else "tə"
            return (_WEAK_GB if self.british else _WEAK)[word]
        if token == "A" and following:
            return _WEAK["a"]
        return self.word(token)

    # --- words

    def word(self, token: str) -> str:
        word = _plain(token)
        # "US" and "IT" are not "us" and "it".
        if 2 <= len(token) <= 3 and token.isupper() and token.isalpha() and word in ("us", "it", "who", "or", "am"):
            return self._spelled(word)
        return self._known(word) or self._made(token, word)

    def _known(self, word: str) -> str:
        """From the word list, or from a listed word with an ordinary ending."""
        if found := self.words.get(word):
            return found
        for ending in ("'s", "s'", "s", "ed", "d", "ing", "er", "ly", "'ll", "'d", "'ve", "'re"):
            stem = word.removesuffix(ending)
            if stem == word or len(stem) < 3:
                continue
            doubled = stem[:-1] if stem[-1] == stem[-2] else ""
            base = self.words.get(stem) or (self.words.get(stem + "e") if ending in ("ing", "ed", "er") else None) \
                or (self.words.get(doubled) if ending in ("ing", "ed", "er") else None)
            if not base:
                continue
            match ending:
                case "'s" | "s'" | "s":
                    return _ended(base, "s")
                case "ed" | "d":
                    return _ended(base, "d")
                case "ing":
                    return base + "ɪŋ"
                case "er":
                    return base + ("ə" if self.british else "əɹ")
                case "ly":
                    return base + "li"
                case "'ll":
                    return base + "əl"
                case "'d":
                    return base + "d"
                case "'ve":
                    return base + "əv"
                case _:
                    return base + "əɹ"
        return ""

    def _made(self, token: str, word: str) -> str:
        if word.endswith("'s") and len(word) > 2:
            return _ended(self.word(token[:-2]), "s")
        if not word.isascii() or not word.replace("'", "").replace("-", "").isalpha():
            # Another alphabet: this voice has no sounds for it.
            word = re.sub(r"[^a-z'-]", "", word)
            if not word:
                return ""
            token = word
        if "-" in token or "'" in token:
            return " ".join(filter(None, (self.word(part) for part in re.split(r"[-']", token) if part)))
        if token[-1:] == "s" and token[:-1].isupper() and len(token) > 2:          # PDFs
            return _ended(self.word(token[:-1]), "s")
        if token.isupper() and len(token) <= 5 or not re.search(r"[aeiouy]", word):
            return self._spelled(word)
        if token[-1] in "éèêÉÈÊ":                                                 # José, café
            return self._by_rule(word[:-1] + "ay")
        if re.match(r"Mc[A-Z]", token):
            return "mək" + self.word(token[2:]).removeprefix("k")
        parts = _CAMEL.findall(token) if token.isascii() else []
        if len(parts) > 1:                                                        # YouTube, GitHub
            first, *rest = (self.word(part) for part in parts)
            return first + "".join(rest).replace("ˌ", "").replace("ˈ", "ˌ")
        return self._joined(word) or self._by_rule(word)

    def _joined(self, word: str) -> str:
        """Two listed words run together, as new words often are: "standup", "Harborview"."""
        best = ""
        for cut in range(len(word) - 3, 2, -1):
            first, second = self.words.get(word[:cut]), self.words.get(word[cut:])
            if first and second and min(cut, len(word) - cut) >= (3 if len(word) < 9 else 4):
                best = first + second.replace("ˌ", "").replace("ˈ", "ˌ")
                break
        return best

    def _spelled(self, word: str) -> str:
        letters = _LETTERS | {"z": "zˈɛd", "o": "ˈQ", "r": "ˈɑː"} if self.british else _LETTERS
        names = [letters[c] for c in word if c in letters]
        # An abbreviation is stressed on its last letter.
        return "".join(name.replace("ˈ", "ˌ") for name in names[:-1]) + (names[-1] if names else "")

    def _by_rule(self, word: str) -> str:
        sounds: list[str] = []
        at = 0
        while at < len(word):
            for rule, sound in (_STARTS + _REST if at == 0 else _REST):
                if found := rule.match(word, at):
                    if len(found[0]) == 0:
                        continue
                    sounds.append(found.expand(sound))
                    at = found.end()
                    # A doubled consonant is said once.
                    if at < len(word) and word[at] == word[at - 1] and word[at] not in "aeiou":
                        at += 1
                    break
            else:
                at += 1
        said = self._stressed("".join(sounds))
        return self._as_british(said) if self.british else said

    @staticmethod
    def _stressed(sounds: str) -> str:
        """The stress most English names take: the syllable before a final vowel, otherwise
        the first of two and the third from the end of more."""
        beats = [at for at, sound in enumerate(sounds) if sound in VOWELS]
        strong = [at for at in beats if sounds[at] not in "əᵊ"] or beats
        if not strong:
            return sounds
        if len(beats) == 1:
            chosen = beats[0]
        elif sounds[-1] in VOWELS or len(beats) == 2:
            chosen = beats[-2]
        else:
            chosen = beats[-3]
        if sounds[chosen] in "əᵊ":
            chosen = strong[0]
        return sounds[:chosen] + "ˈ" + sounds[chosen:]

    @staticmethod
    def _as_british(sounds: str) -> str:
        sounds = sounds.replace("O", "Q").replace("æ", "a")
        sounds = re.sub(r"ɑ(?!ɹ)", "ɒ", sounds)
        sounds = re.sub(rf"([ɜɑɔ])ɹ(?![{VOWELS}ˈ])", r"\1ː", sounds)
        return re.sub(rf"(?<=[əɛɪʊ])ɹ(?![{VOWELS}ˈ])", "", sounds)
