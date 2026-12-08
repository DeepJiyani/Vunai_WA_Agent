"""The words of a message that the facts are searched for."""

from app.memory.retrieval import MAX_WORDS, search_words


def test_short_and_common_words_are_left_out_and_each_word_is_kept_once() -> None:
    assert search_words("Where is the school? Kavya ni SCHOOL fee, ok na") == [
        "school",
        "kavya",
        "fee",
    ]


def test_a_word_in_gujarati_or_devanagari_stays_in_one_piece() -> None:
    assert search_words("મિહિર ક્યાં રહે છે?") == ["મિહિર", "ક્યાં", "રહે"]
    assert search_words("मेरी बहन कहाँ रहती है?") == ["मेरी", "बहन", "कहाँ", "रहती"]


def test_a_long_message_is_searched_by_its_first_words_only() -> None:
    message = " ".join(f"word{number}" for number in range(40))
    assert search_words(message) == [f"word{number}" for number in range(MAX_WORDS)]


def test_a_message_without_words_gives_none() -> None:
    assert search_words("👍 ?? 12") == []
