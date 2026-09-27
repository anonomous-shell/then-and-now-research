import json
import re

# Relative import when used as a package (e.g. from Flask),
# flat import when this file is run directly as a script.
try:
    from .script_parser import (
        extract_text_from_pdf,
        parse_cast_heading
    )
except ImportError:
    from script_parser import (
        extract_text_from_pdf,
        parse_cast_heading
    )


# --------------------------------------------------
# SPLIT SCRIPT INTO LINES
# --------------------------------------------------

def get_script_lines(text):
    """
    Convert extracted script text into clean lines.
    """

    lines = []

    for line in text.splitlines():

        line = line.strip()

        if line:
            lines.append(line)

    return lines


# --------------------------------------------------
# SPLIT OUTRO / CTA
# --------------------------------------------------

def split_outro(text):
    """
    Separate the YouTube outro from the final cast section.

    Handles:
    1. Explicit OUTRO markers
    2. Subscribe / CTA phrases
    """

    # --------------------------------------------------
    # 1. EXPLICIT OUTRO MARKER
    # --------------------------------------------------

    outro_marker = re.search(
        r"\bOUTRO\b\s*:?",
        text,
        flags=re.IGNORECASE
    )

    if outro_marker:

        section = text[:outro_marker.start()].strip()

        outro = text[outro_marker.end():].strip()

        return section, outro


    # --------------------------------------------------
    # 2. COMMON CTA PHRASES
    # --------------------------------------------------

    outro_patterns = [
        r"\bsubscribe\b",
        r"\bsuscr[ií]bete\b",
        r"\blike\s+and\s+subscribe\b",
        r"\bfollow\s+for\s+more\b",
    ]

    earliest_position = None

    for pattern in outro_patterns:

        match = re.search(
            pattern,
            text,
            flags=re.IGNORECASE
        )

        if match:

            if (
                earliest_position is None
                or match.start() < earliest_position
            ):
                earliest_position = match.start()


    # --------------------------------------------------
    # 3. NO OUTRO FOUND
    # --------------------------------------------------

    if earliest_position is None:

        return text.strip(), ""


    # --------------------------------------------------
    # 4. SPLIT AT SENTENCE BEFORE CTA
    # --------------------------------------------------

    before_cta = text[:earliest_position]

    sentence_start = max(
        before_cta.rfind("."),
        before_cta.rfind("?"),
        before_cta.rfind("!")
    )

    if sentence_start == -1:

        sentence_start = 0

    else:

        sentence_start += 1


    section = text[:sentence_start].strip()

    outro = text[sentence_start:].strip()

    return section, outro


# --------------------------------------------------
# FIND CAST SECTIONS
# --------------------------------------------------

def extract_sections(text):
    """
    Find every cast heading and collect the text
    until the next cast heading.

    Also separates a YouTube CTA/outro from
    the final cast member's section.
    """

    lines = get_script_lines(text)

    sections = []

    current_person = None
    current_text = []

    outro = ""

    for line in lines:

        # Check whether this line is a cast heading
        person = parse_cast_heading(line)

        if person:

            # Save previous person's section
            if current_person is not None:

                section_text = " ".join(
                    current_text
                ).strip()

                current_person["section"] = section_text

                sections.append(
                    current_person
                )

            # Start new cast member
            current_person = {
                "order": len(sections) + 1,
                "actor": person["actor"],
                "character": person["character"],
                "format": person["format"],
                "section": ""
            }

            current_text = []

        else:

            # Add normal script text
            if current_person is not None:

                current_text.append(line)

    # -----------------------------------------
    # SAVE FINAL CAST MEMBER
    # -----------------------------------------

    if current_person is not None:

        section_text = " ".join(
            current_text
        ).strip()

        # Separate CTA/outro
        section_text, outro = split_outro(
            section_text
        )

        current_person["section"] = section_text

        sections.append(
            current_person
        )

    return sections, outro


# --------------------------------------------------
# FILE PICKER
# --------------------------------------------------

def select_pdf():

    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()

    pdf_path = filedialog.askopenfilename(
        title="Select YouTube Script",
        filetypes=[
            ("PDF files", "*.pdf"),
            ("All files", "*.*")
        ]
    )

    root.destroy()

    return pdf_path


# --------------------------------------------------
# MAIN
# --------------------------------------------------

if __name__ == "__main__":

    print("=" * 70)
    print("YOUTUBE SCRIPT SECTION EXTRACTOR")
    print("=" * 70)

    pdf_path = select_pdf()

    if not pdf_path:

        print("No PDF selected.")
        exit()

    print("\nSelected:")
    print(pdf_path)

    # Extract complete PDF text
    text = extract_text_from_pdf(pdf_path)

    # Extract actor sections
    sections, outro = extract_sections(text)

    print("\n")
    print("=" * 70)
    print("SCRIPT SECTIONS")
    print("=" * 70)

    for person in sections:

        print("\n")
        print(
            f"{person['order']}. "
            f"{person['actor']} "
            f"→ "
            f"{person['character']}"
        )

        print("-" * 70)

        print(person["section"][:500])

        if len(person["section"]) > 500:
            print("...")

    print("\n")
    print("=" * 70)
    print("EXTRACTED OUTRO")
    print("=" * 70)

    if outro:
        print(outro)
    else:
        print("No outro/CTA detected.")


    # Save JSON
    output = {
        "sections": sections,
        "outro": outro
    }

    with open(
        "structured_script.json",
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            output,
            file,
            indent=4,
            ensure_ascii=False
        )

    print("\n")
    print("=" * 70)
    print(
        f"TOTAL SECTIONS: {len(sections)}"
    )
    print("=" * 70)

    print("\nSaved to: structured_script.json")
