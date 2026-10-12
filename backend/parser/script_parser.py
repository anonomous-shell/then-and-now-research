import pymupdf
import re
import json


# --------------------------------------------------
# TEXT CLEANING
# --------------------------------------------------

def clean_text(text):
    """Clean PDF text while preserving useful structure."""

    text = text.replace("\r\n", "\n")
    text = text.replace("\r", "\n")

    # Remove zero-width characters sometimes found in PDFs
    text = text.replace("\u200b", "")
    text = text.replace("\ufeff", "")

    # Normalize spaces
    text = re.sub(r"[ \t]+", " ", text)

    # Remove excessive blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


# --------------------------------------------------
# PDF → TEXT
# --------------------------------------------------

def extract_text_from_pdf(pdf_path):
    """
    Extract the complete text from a PDF while
    preserving the visual reading order.
    """

    document = pymupdf.open(pdf_path)

    pages = []

    for page_number, page in enumerate(
        document,
        start=1
    ):

        text = page.get_text(
            "text",
            sort=True
        )

        text = clean_text(text)

        if text:

            pages.append(
                f"\n===== PAGE {page_number} =====\n\n{text}"
            )

    document.close()

    return "\n".join(pages)


# --------------------------------------------------
# HEADING CLEANING
# --------------------------------------------------

def clean_heading_line(line):
    """Remove numbering and other heading noise."""

    line = line.strip()

    # 1. John McCook as Eric Forrester
    # 1) John McCook as Eric Forrester
    # 1 - John McCook as Eric Forrester
    line = re.sub(
        r"^\s*\d+\s*[.)-]\s*",
        "",
        line
    )

    # Número 1
    # No. 1
    line = re.sub(
        r"^\s*(?:No\.?|Número)\s*\d+\s*",
        "",
        line,
        flags=re.IGNORECASE
    )

    line = line.replace("\u200b", "")

    # Writer's notes after the heading, not part of any name:
    # "Catherine Rollins (111 words)", "[~45 sec]", "- 1:20", "(2 min read)"
    line = re.sub(
        r"\s*(?:[(\[]\s*~?\s*\d[\d,.:]*\s*(?:words?|wds?|w|secs?|seconds?|mins?|minutes?)\b[^)\]]*[)\]]"
        r"|\s[-\u2013\u2014]\s*~?\s*\d[\d,.:]*\s*(?:words?|secs?|seconds?|mins?|minutes?)\b.*"
        r"|\s[-\u2013\u2014]\s*\d{1,2}:\d{2}\s*)\s*$",
        "",
        line,
        flags=re.IGNORECASE
    )

    return line.strip()


# --------------------------------------------------
# PERSON NAME VALIDATION
# --------------------------------------------------

def looks_like_person_name(name):
    """
    Check whether a piece of text looks like
    an actor/person name.
    """

    name = name.strip(" ,.:;()[]")

    words = name.split()

    # Most names have between 2 and 5 words
    if not 2 <= len(words) <= 5:
        return False

    # Words that strongly suggest this is normal prose
    bad_words = {
        "the",
        "was",
        "were",
        "is",
        "are",
        "and",
        "with",
        "from",
        "for",
        "who",
        "she",
        "he",
        "this",
        "that",
        "they",
        "his",
        "her",
        "their"
    }

    for word in words:

        clean_word = word.strip(".'-–—")

        if not clean_word:
            return False

        # Reject obvious sentence fragments
        if clean_word.lower() in bad_words:
            return False

        # Names normally start with uppercase
        if not (
            clean_word[0].isupper()
            or clean_word.isupper()
        ):
            return False

    return True


# --------------------------------------------------
# CHARACTER VALIDATION
# --------------------------------------------------

def looks_like_character_name(character):

    character = character.strip(" ,.:;()[]")

    words = character.split()

    if not 1 <= len(words) <= 8:
        return False

    # "DOC MARTIN (2004)", "Laugh-In (TV Series 1967-1973)" are title lines.
    if re.search(r"\b(?:19|20)\d{2}\b|\bTV Series\b|\bmini-?series\b", character, re.IGNORECASE):
        return False

    return True


# --------------------------------------------------
# NAME CASING
# --------------------------------------------------

def name_case(text):
    """
    Scripts often write headings in capitals:
    "IAN McNEICE" -> "Ian McNeice", "HEATHER O'ROURKE" -> "Heather O'Rourke".
    Names that are already mixed case are left alone.
    """

    if not text or not any(ch.isupper() for ch in text):
        return text

    letters = [ch for ch in text if ch.isalpha()]

    if sum(ch.isupper() for ch in letters) < 0.7 * len(letters):
        return text

    def fix(word):

        prefix = re.match(r"^(Mc|Mac)(?=[A-Z]{2})", word)

        if prefix:
            return prefix.group(1) + fix(word[len(prefix.group(1)):])

        # Capitalise after apostrophes and hyphens too: O'Rourke, Smith-Jones.
        return re.sub(r"[A-Za-z]+", lambda m: m.group(0).capitalize(), word)

    return " ".join(fix(word) for word in text.split())


# --------------------------------------------------
# CAST HEADING DETECTOR
# --------------------------------------------------

def parse_cast_heading(raw_line):

    result = _parse_cast_heading(raw_line)

    if result:
        result["actor"] = name_case(result["actor"])
        result["character"] = name_case(result["character"])

    return result


def _parse_cast_heading(raw_line):

    line = clean_heading_line(raw_line)

    if not line:
        return None

    # Extremely long lines are probably paragraphs
    if len(line) > 160:
        return None


    # ==================================================
    # FORMAT 1
    #
    # WOODY HARRELSON — Haymitch Abernathy
    #
    # Also supports:
    #
    # Woody Harrelson - Haymitch Abernathy
    # Woody Harrelson – Haymitch Abernathy
    #
    # A plain hyphen only separates when spaced, so hyphenated names
    # stay whole: "WILFRID HYDE-WHITE — Dr. Goodfellow".
    # ==================================================

    dash_pattern = r"^(.+?)(?:\s*[–—]\s*|\s+-\s+)(.+?)$"

    match = re.match(dash_pattern, line)

    if match:

        actor = match.group(1).strip()
        character = match.group(2).strip()

        if looks_like_person_name(actor):

            if looks_like_character_name(character):

                # Convert fully-uppercase names to normal case
                if actor.isupper():
                    actor = actor.title()

                return {
                    "actor": actor,
                    "character": character,
                    "format": "dash"
                }


    # ==================================================
    # FORMAT 2
    #
    # John McCook as Eric Forrester
    #
    # John McCook as Eric Forrester,
    # age 42 in 1987, age 82 in 2026
    # ==================================================

    as_pattern = r"^(.+?)\s+\bas\b\s+(.+?)$"

    match = re.match(
        as_pattern,
        line,
        flags=re.IGNORECASE
    )

    if match:

        actor = match.group(1).strip()
        character = match.group(2).strip()

        if looks_like_person_name(actor):

            # Remove metadata after character name
            #
            # Example:
            # Eric Forrester, age 42 in 1987...
            #
            character = re.split(
                r",\s*(?:age|died|born|years?\s+old)\b",
                character,
                maxsplit=1,
                flags=re.IGNORECASE
            )[0]

            character = character.strip(" ,")

            if character and looks_like_character_name(character):

                return {
                    "actor": actor,
                    "character": character,
                    "format": "as"
                }


    # ==================================================
    # FORMAT 3
    #
    # John McCook (Eric Forrester)
    # ==================================================

    parentheses_pattern = r"^(.+?)\s*\(([^()]+)\)\s*$"

    match = re.match(
        parentheses_pattern,
        line
    )

    if match:

        actor = match.group(1).strip()
        character = match.group(2).strip()

        if (
            looks_like_person_name(actor)
            and
            looks_like_character_name(character)
        ):

            return {
                "actor": actor,
                "character": character,
                "format": "parentheses"
            }


    # ==================================================
    # FORMAT 4
    #
    # John McCook: Eric Forrester
    # ==================================================

    colon_pattern = r"^(.+?)\s*:\s*(.+?)$"

    match = re.match(
        colon_pattern,
        line
    )

    if match:

        actor = match.group(1).strip()
        character = match.group(2).strip()

        if (
            looks_like_person_name(actor)
            and
            looks_like_character_name(character)
        ):

            return {
                "actor": actor,
                "character": character,
                "format": "colon"
            }


    # Not a cast heading
    return None


# --------------------------------------------------
# PDF → CAST
# --------------------------------------------------

def extract_cast_from_pdf(pdf_path):

    document = pymupdf.open(pdf_path)

    cast = []

    # Prevent duplicates
    seen = set()

    for page_number, page in enumerate(
        document,
        start=1
    ):

        text = page.get_text(
            "text",
            sort=True
        )

        text = clean_text(text)

        lines = text.splitlines()

        for line_number, line in enumerate(
            lines,
            start=1
        ):

            result = parse_cast_heading(line)

            if not result:
                continue

            actor = result["actor"]
            character = result["character"]

            # Duplicate key
            key = (
                actor.casefold(),
                character.casefold()
            )

            if key in seen:
                continue

            seen.add(key)

            cast.append({
                "order": len(cast) + 1,
                "actor": actor,
                "character": character,
                "format": result["format"],
                "page": page_number,
                "line": line_number,
                "raw_heading": line.strip()
            })

    document.close()

    return cast


# --------------------------------------------------
# MAIN
# --------------------------------------------------

if __name__ == "__main__":

    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()

    pdf_path = filedialog.askopenfilename(
        title="Select your YouTube script",
        filetypes=[
            ("PDF files", "*.pdf"),
            ("All files", "*.*")
        ]
    )

    root.destroy()

    if not pdf_path:
        print("No PDF selected.")
        exit()

    cast = extract_cast_from_pdf(
        pdf_path
    )

    print("\n")
    print("=" * 70)
    print("EXTRACTED CAST")
    print("=" * 70)

    for person in cast:

        print(
            f"{person['order']}. "
            f"{person['actor']} "
            f"→ "
            f"{person['character']}"
        )

    print("\n")
    print("=" * 70)
    print(
        f"TOTAL CAST MEMBERS FOUND: {len(cast)}"
    )
    print("=" * 70)


    # Save structured result
    with open(
        "cast.json",
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            cast,
            file,
            indent=4,
            ensure_ascii=False
        )

    print("\nSaved to: cast.json")