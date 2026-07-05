"""Deterministic text cleanup (PLAN D11).

Parakeet already emits punctuation and capitalization, so cleanup stays light and
fully deterministic -- no LLM, no model. Every function here is PURE (no I/O, no
globals): it takes text (and, where relevant, an explicit dictionary) and returns
text, which makes the whole stage trivially unit-testable.

Pipeline order matters:
  1. remove_fillers      -- drop standalone um/uh/erm/hmm and heal the gap
  2. apply_title_fixes   -- spoken title before a name: "mister Smith" -> "Mr. Smith"
  3. apply_dictionary    -- user word-boundary replacements from corrections.toml
  4. normalize_whitespace-- collapse spaces, fix space-before-punctuation, strip

No emoji anywhere in this file (project convention for .py).
"""
import re

# Standalone disfluencies removed as whole words (case-insensitive). Kept
# deliberately small and literal -- anything broader risks eating real words.
FILLER_WORDS = ("um", "uh", "erm", "hmm", "uhm", "mm")

# Spoken honorific -> abbreviation, applied ONLY when the next token is a
# capitalized word (a name). The guard is what keeps "see a doctor" untouched
# while fixing Parakeet's lowercase "mister Smith" quirk.
TITLE_FIXES = {
    "mister": "Mr.",
    "missus": "Mrs.",
    "misses": "Mrs.",
    "mrs": "Mrs.",
    "doctor": "Dr.",
    "professor": "Prof.",
}

_FILLER_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in FILLER_WORDS) + r")\b",
    flags=re.IGNORECASE,
)


def remove_fillers(text, fillers=None):
    """Remove standalone filler words and heal the surrounding punctuation/space.

    "So, um, the thing" -> "So, the thing"; "Um, hello" -> "hello".
    """
    if fillers is None:
        pattern = _FILLER_RE
    else:
        pattern = re.compile(
            r"\b(?:" + "|".join(re.escape(w) for w in fillers) + r")\b",
            flags=re.IGNORECASE,
        )
    out = pattern.sub("", text)
    # Heal artifacts left behind: ", ," -> ",", stray space before punctuation,
    # a leading comma, and doubled spaces. normalize_whitespace finishes the job.
    out = re.sub(r",(\s*,)+", ",", out)
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    out = re.sub(r"^[\s,]+", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


def apply_title_fixes(text, fixes=None):
    """Replace a spoken title with its abbreviation when a name follows it."""
    if fixes is None:
        fixes = TITLE_FIXES
    for spoken, abbrev in fixes.items():
        # Whole-word title (case-insensitive via a SCOPED (?i:...) group) followed by a
        # capitalized word. The capitalization lookahead [A-Z] must stay case-SENSITIVE,
        # so we do NOT set a global re.IGNORECASE flag (that would make [A-Z] match
        # lowercase too and wrongly rewrite "see a doctor today").
        pattern = re.compile(
            r"\b(?i:" + re.escape(spoken) + r")\b(\s+)(?=[A-Z])",
        )
        text = pattern.sub(abbrev + r"\1", text)
    return text


def apply_dictionary(text, replacements):
    """Apply {word: replacement} as case-insensitive whole-word substitutions."""
    if not replacements:
        return text
    for word, repl in replacements.items():
        pattern = re.compile(r"\b" + re.escape(word) + r"\b", flags=re.IGNORECASE)
        text = pattern.sub(lambda _m, r=repl: r, text)
    return text


def normalize_whitespace(text):
    """Collapse whitespace runs, drop space before punctuation, strip ends."""
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def clean(text, replacements=None, fillers=None, title_fixes=None):
    """Full deterministic cleanup pipeline (pure)."""
    text = remove_fillers(text, fillers=fillers)
    text = apply_title_fixes(text, fixes=title_fixes)
    text = apply_dictionary(text, replacements or {})
    text = normalize_whitespace(text)
    return text
