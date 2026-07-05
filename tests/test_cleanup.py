"""Unit tests for the deterministic cleanup stage (PLAN D11). Pure functions only."""
from sttwispr import cleanup


def test_remove_fillers_standalone_words():
    assert cleanup.remove_fillers("So, um, the thing") == "So, the thing"
    assert cleanup.remove_fillers("Um, hello there") == "hello there"
    assert cleanup.remove_fillers("uh yeah uh sure") == "yeah sure"


def test_remove_fillers_does_not_touch_substrings():
    # "gum", "huh", "summarize" contain filler substrings but are not filler words.
    assert cleanup.remove_fillers("chew the gum") == "chew the gum"
    assert cleanup.remove_fillers("summarize this") == "summarize this"


def test_title_fix_before_name_only():
    assert cleanup.apply_title_fixes("mister Smith arrived") == "Mr. Smith arrived"
    assert cleanup.apply_title_fixes("missus Jones") == "Mrs. Jones"
    # No name follows -> untouched (guards against "see a doctor").
    assert cleanup.apply_title_fixes("see a doctor today") == "see a doctor today"


def test_dictionary_word_boundary_replacements():
    repl = {"recieve": "receive", "gpt": "GPT"}
    assert cleanup.apply_dictionary("i will recieve it", repl) == "i will receive it"
    assert cleanup.apply_dictionary("use gpt now", repl) == "use GPT now"
    # Whole-word only: "gpts" is not replaced.
    assert cleanup.apply_dictionary("gpts", repl) == "gpts"


def test_dictionary_case_insensitive_match():
    assert cleanup.apply_dictionary("Recieve", {"recieve": "receive"}) == "receive"


def test_normalize_whitespace():
    assert cleanup.normalize_whitespace("  a   b\tc \n d ") == "a b c d"
    assert cleanup.normalize_whitespace("word , and .") == "word, and."


def test_clean_full_pipeline():
    out = cleanup.clean(
        "So, um,   mister Smith will recieve  it .",
        replacements={"recieve": "receive"},
    )
    assert out == "So, Mr. Smith will receive it."


def test_clean_is_pure_no_mutation():
    src = "um hello"
    _ = cleanup.clean(src)
    assert src == "um hello"
