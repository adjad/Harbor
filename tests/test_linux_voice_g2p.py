"""Words outside the voice's word list are still said, and little words are said lightly."""
from __future__ import annotations

import pytest

from service.linux.voice import g2p

# A few lines in the word list's own form.
LIST = """the ð i
a A
to t u
and æ n d
tell t ˈ ɛ l
story s t ˈ ɔ ɹ i
owner ˈ O n ə ɹ
slack s l ˈ æ k
move m ˈ u v
plan p l ˈ æ n
walk w ˈ ɔ k
box b ˈ ɑ k s
harbor h ˈ ɑ ɹ b ə ɹ
view v j ˈ u
git ɡ ˈ ɪ t
hub h ˈ ʌ b
us ˈ ʌ s
i ˈ I
don't d ˈ O n t
broken
"""
TOKENS = set(" " + g2p._PAUSES + "ˈˌː" + g2p.VOWELS + "bdfhjklmnpstvwzðŋɡɹɾʃʒʤʧθ")


@pytest.fixture(scope="module")
def words(tmp_path_factory):
    path = tmp_path_factory.mktemp("voice") / "words.txt"
    path.write_text(LIST, encoding="utf-8")
    return g2p.load(path)


@pytest.fixture
def us(words):
    return g2p.English(words)


def test_the_list_is_read_and_a_broken_line_is_left_out(words):
    assert words["slack"] == "slˈæk" and "broken" not in words


@pytest.mark.parametrize("word, sounds", [
    ("Slack", "slˈæk"), ("Slack's", "slˈæks"), ("plans", "plˈænz"), ("boxs", "bˈɑksᵻz"),
    ("moved", "mˈuvd"), ("walked", "wˈɔkt"), ("planned", "plˈænd"), ("moving", "mˈuvɪŋ"),
    ("planning", "plˈænɪŋ"), ("walker", "wˈɔkəɹ"), ("don’t", "dˈOnt"),
    ("harborview", "hˈɑɹbəɹvjˌu"), ("GitHub", "ɡˈɪthˌʌb"), ("walk-box", "wˈɔk bˈɑks"),
    ("US", "jˌuˈɛs"), ("us", "ˈʌs"), ("PDF", "pˌidˌiˈɛf"), ("PDFs", "pˌidˌiˈɛfs"), ("tmx", "tˌiˌɛmˈɛks"),
])
def test_known_words_and_what_is_built_on_them(us, word, sounds):
    assert us.word(word) == sounds


@pytest.mark.parametrize("name", [
    "Rodrigo", "Kubernetes", "José", "Nguyen", "Siobhan", "Priyanka", "Krzysztof", "Zoë", "O'Neill", "McAllister",
    "Beyoncé", "Łukasz", "Wi-Fi", "xyzzy", "Mbeki", "strengths", "a" * 300, "Ng", "b'", "ß",
])
def test_every_name_gets_sounds_the_voice_knows(words, name):
    for british in (False, True):
        said = g2p.English(words, british=british).word(name)
        assert any(c in g2p.VOWELS for c in said), name
        assert set(said) <= TOKENS | {"ɒ"}, name


def test_names_follow_the_rules(us):
    assert us.word("Rodrigo") == "ɹɑdɹˈɪɡO"
    assert us.word("José").endswith("ˈA") or us.word("José").endswith("A")
    assert us.word("Trello") == "tɹˈɛlO"


def test_small_words_change_with_what_follows(us):
    assert us.sentence("Tell the owner a story.") == "tˈɛl ði ˈOnəɹ ɐ stˈɔɹi."
    assert us.sentence("The story and the plan") == "ðə stˈɔɹi ənd ðə plˈæn"
    assert us.sentence("to walk, to us, to.") == "tə wˈɔk, tʊ ˈʌs, tʊ."


def test_a_british_voice_drops_its_r(words):
    gb = g2p.English(words, british=True)
    assert "ɜː" in gb.word("Bertov") and "Q" in gb.word("Trello")


def test_signs_and_other_alphabets_do_not_break_it(us):
    assert us.sentence("") == "" and us.word("北京") == ""
    assert us.sentence("… \x00 🎉 ((walk))") == "… wˈɔk"
