"""Reply clean-up: markdown and leaked reasoning removed, length capped (U3)."""

from app.bot.cleanup import MARKDOWN, MAX_REPLY_CHARS, REASONING_LEAK, clean_reply


def test_plain_text_is_unchanged() -> None:
    text = "Kal savare 7 vage train che.\n\nTicket print karvi padse?"
    assert clean_reply(f"  {text}  ") == text


def test_headings_bold_and_bullets_become_plain_text() -> None:
    reply = "## Plan\n**Kal** savare:\n- chai\n* nasto\n• walk"
    assert clean_reply(reply) == "Plan\nKal savare:\nchai\nnasto\nwalk"


def test_whatsapp_single_star_bold_and_numbered_lists_are_kept() -> None:
    reply = "*Important*: 1. ticket 2. charger\n1. first\n2. second"
    assert clean_reply(reply) == reply


def test_unpaired_bold_markers_are_removed() -> None:
    assert clean_reply("**Note this") == "Note this"


def test_tables_become_comma_separated_lines() -> None:
    reply = "Times:\n| Train | Time |\n|---|:---:|\n| Rajdhani | 7:00 |"
    assert clean_reply(reply) == "Times:\nTrain, Time\nRajdhani, 7:00"


def test_code_fences_are_removed_but_their_text_kept() -> None:
    assert clean_reply("Run this:\n```bash\nls -la\n```\nDone.") == "Run this:\nls -la\nDone."


def test_leaked_reasoning_is_removed() -> None:
    reply = "<thinking>The user wants tea.</thinking>Chai pi lo.\nTranslation: Drink tea."
    assert clean_reply(reply) == "Chai pi lo."
    assert clean_reply("Reasoning: short answer.\nHa, chokkas.") == "Ha, chokkas."


def test_unclosed_reasoning_leaves_nothing() -> None:
    assert clean_reply("<analysis>first I will think about") == ""


def test_markdown_only_reply_is_empty_after_cleaning() -> None:
    assert clean_reply("```\n```\n---\n**  **") == ""


def test_blank_lines_are_collapsed() -> None:
    assert clean_reply("a\n\n\n\n\nb") == "a\n\nb"


def test_long_reply_is_cut_at_the_last_sentence_end() -> None:
    sentence = "Aa ek vaakya che. "
    reply = sentence * 400  # 7200 characters
    cut = clean_reply(reply)
    assert len(cut) <= MAX_REPLY_CHARS
    assert cut.endswith("che.")


def test_long_reply_in_devanagari_is_cut_at_a_danda() -> None:
    cut = clean_reply("यह एक वाक्य है। " * 400)
    assert len(cut) <= MAX_REPLY_CHARS and cut.endswith("है।")


def test_long_reply_without_sentence_ends_is_cut_at_a_space() -> None:
    cut = clean_reply("shabd " * 1000)
    assert len(cut) <= MAX_REPLY_CHARS and cut.endswith("shabd")


def test_long_reply_without_spaces_is_cut_hard() -> None:
    assert len(clean_reply("x" * 5000)) == MAX_REPLY_CHARS


def test_cleaned_text_passes_the_eval_patterns() -> None:
    reply = "# Title\n**bold**\n- item\n| a | b |\n<thinking>x</thinking>\nNote: y\nok."
    cleaned = clean_reply(reply)
    assert MARKDOWN.search(cleaned) is None
    assert REASONING_LEAK.search(cleaned) is None
