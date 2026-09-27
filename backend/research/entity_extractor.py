import re


# --------------------------------------------------
# CONSTANTS
# --------------------------------------------------

MONTHS = {
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december"
}

DAYS = {
    "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday"
}

# Capitalised words that start sentences or clauses but are never
# part of a name or title.
LEADING_NOISE = {
    "he", "she", "they", "it", "his", "her", "their", "its", "this",
    "that", "these", "those", "then", "when", "after", "before", "but",
    "and", "or", "so", "in", "at", "on", "by", "for", "from", "with",
    "as", "if", "while", "once", "since", "until", "almost", "nobody",
    "somebody", "everyone", "there", "here", "what", "who", "why", "how",
    "a", "an", "only", "even", "yet", "still", "now", "today", "later",
    "during", "within", "without", "between", "into", "over", "under",
    "all", "both", "each", "every", "no", "not", "one", "two", "three",
    "i", "we", "you", "my", "our", "your", "mr", "mrs", "ms", "dr"
}

# Words allowed *inside* a capitalised span, so titles like
# "Rowan & Martin's Laugh-In" or "Sons of Anarchy" stay whole.
TITLE_CONNECTORS = {"of", "the", "&"}

# Surname particles: "Vincent Van Patten", "Penélope de la Cruz".
NAME_PARTICLES = {"de", "del", "la", "le", "van", "von", "du", "da", "di"}

SPAN_CONNECTORS = TITLE_CONNECTORS | NAME_PARTICLES

# Words that mean a capitalised span is a place, honour or
# institution rather than a person.
NON_PERSON_WORDS = {
    "new", "north", "south", "east", "west", "saint", "st", "san", "santa",
    "los", "las", "fort", "mount", "lake", "river", "city", "county",
    "state", "states", "island", "islands", "beach", "valley", "street",
    "avenue", "park", "hills", "united", "kingdom", "republic", "guinea",
    "award", "awards", "prize", "medal", "cross", "heart", "star", "globe",
    "war", "world", "first", "second", "third", "army", "navy", "air",
    "force", "marines", "corps", "university", "college", "school",
    "academy", "institute", "hospital", "center", "centre", "church",
    "studios", "studio", "pictures", "records", "network", "channel",
    "festival", "hall", "fame", "theatre", "theater", "broadway", "club",
    "foundation", "society", "association", "company", "inc", "news",
    "magazine", "times", "post", "tv", "series", "season", "episode",
    "national", "guard", "angels", "league", "team"
}

# Words directly before a span that mark it as a film / show title.
WORK_CUES = {
    "on", "of", "came", "starring", "starred", "joined", "directed",
    "hosted", "hosting", "including", "film", "movie", "series",
    "sitcom", "sequel", "prequel", "remake", "franchise", "musical",
    "play", "album", "voiced"
}

# Two-word cues ("appeared in X", "role in X").
WORK_CUE_PAIRS = {
    ("episodes", "of"), ("episode", "of"), ("cast", "of"),
    ("appeared", "in"), ("starred", "in"), ("role", "in"),
    ("roles", "in"), ("cast", "in"), ("built", "on"), ("part", "in"),
    ("parts", "in"), ("work", "on"), ("guest", "on"), ("stint", "on")
}

# Nearby words that tell us how a person relates to the actor.
RELATION_CUES = {
    "spouse": {
        "married", "marriage", "marrying", "wife", "husband", "divorce",
        "divorced", "engaged", "fiance", "fiancee", "wedding", "widow",
        "widower"
    },
    "partner": {"dating", "girlfriend", "boyfriend", "partner", "romance"},
    "family": {
        "mother", "father", "mom", "dad", "son", "daughter", "brother",
        "sister", "parents", "grandmother", "grandfather", "uncle", "aunt",
        "niece", "nephew", "cousin"
    },
    "costar": {
        "co-star", "costar", "castmate", "cast", "rival", "rivalry",
        "friend", "friends", "opposite", "alongside", "separate"
    },
    "industry": {
        "director", "producer", "creator", "showrunner", "writer",
        "network", "studio", "paid", "cast", "hired", "fired"
    }
}

# Life events that usually leave a photographic trail.
# Each entry: event type -> (regex, search terms added to queries)
LIFE_EVENTS = {
    "wedding": (
        r"\b(?:married|marries|wedding|wed)\b",
        "wedding"
    ),
    "award": (
        r"\b(?:emmy|oscar|golden globe|bafta|grammy|tony award|award|"
        r"nominated|nomination)s?\b",
        "award"
    ),
    "premiere": (
        r"\b(?:premiere|red carpet)s?\b",
        "premiere red carpet"
    ),
    "convention": (
        r"\b(?:convention|comic-con|fan expo)s?\b",
        "convention"
    ),
    "reunion": (
        r"\breunion\b",
        "reunion"
    ),
    "podcast": (
        r"\bpodcasts?\b",
        "podcast"
    ),
    "directing": (
        r"\b(?:directed|directing|director's chair)\b",
        "directing behind the scenes"
    ),
    "behind_the_scenes": (
        r"\b(?:on set|behind the scenes|the shoot|filming)\b",
        "behind the scenes"
    ),
    "health": (
        r"\b(?:cancer|diagnosed|diagnosis|chemotherapy|chemo|stroke|"
        r"surgery|illness|recovery)\b",
        ""
    ),
    "activism": (
        r"\b(?:activist|activism|advocacy|charity|campaign(?:ed|ing)?|"
        r"fought to)\b",
        "charity event"
    ),
    "death": (
        r"\b(?:died|death|passed away|funeral|memorial|killed him|"
        r"killed her)\b",
        ""
    )
}

PAGE_MARKER = re.compile(r"=+\s*PAGE\s+\d+\s*=+", flags=re.IGNORECASE)

YEAR_PATTERN = re.compile(r"\b(19[0-9]{2}|20[0-9]{2})\b")

# "aged 53", "at 65", "was 19", "age 42"
AGE_PATTERN = re.compile(
    r"\b(?:aged|age|at|was|is|turned|now)\s+(\d{1,3})\b(?!\s*(?:episodes?|"
    r"seasons?|films?|movies?|years? ago|percent|%))",
    flags=re.IGNORECASE
)


# --------------------------------------------------
# TEXT HELPERS
# --------------------------------------------------

def clean_section(section):
    """Remove page markers and collapse whitespace."""

    section = PAGE_MARKER.sub(" ", section or "")

    return re.sub(r"\s+", " ", section).strip()


def split_sentences(text):

    # Never split after a middle initial: "Edward J. Scott".
    sentences = re.split(r"(?<=[.!?])(?<!\s[A-Z]\.)\s+(?=[\"'A-Z0-9])", text)

    return [s.strip() for s in sentences if s.strip()]


def smart_title(text):
    """
    Title-case an ALL CAPS title while keeping
    small words lowercase ("THE YOUNG AND THE RESTLESS").
    """

    if not text.isupper():
        return text

    small = {"a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to"}

    words = text.lower().split()

    result = []

    for position, word in enumerate(words):

        if position > 0 and word in small:
            result.append(word)
        else:
            result.append(word[:1].upper() + word[1:])

    return " ".join(result)


def name_tokens(*names):
    """Lower-cased tokens of the given names, for exclusion checks."""

    tokens = set()

    for name in names:

        for token in re.findall(r"[\w'’-]+", name or ""):
            tokens.add(token.lower())

    return tokens


# --------------------------------------------------
# PRODUCTION (SHOW / FILM) DETECTION
# --------------------------------------------------

def extract_production(text):
    """
    Read the production title and years from the top of a script.

    Scripts start with the title, optionally followed by a year
    or year range, then INTRO / PART 1:

        RIZZOLI & ISLES (2010–2016)
        FAST TIMES AT RIDGEMONT HIGH \\n (1982)
        Rowan & Martin's Laugh-In (TV Series \\n 1967–1973)
    """

    lines = []

    for line in (text or "").splitlines():

        line = line.strip()

        if not line or PAGE_MARKER.fullmatch(line):
            continue

        lines.append(line)

        if len(lines) >= 3:
            break

    if not lines:
        return {"title": "", "years": []}

    header = lines[0]

    # Title wraps onto the next line when a parenthesis is left open.
    if header.count("(") > header.count(")") and len(lines) > 1:
        header = f"{header} {lines[1]}"

    # A bare year line straight after the title: "(1982)" or "1982".
    elif len(lines) > 1 and re.fullmatch(r"\(?\s*(19|20)\d{2}\s*\)?", lines[1]):
        header = f"{header} {lines[1]}"

    years = [int(year) for year in YEAR_PATTERN.findall(header)]

    title = re.sub(r"\([^)]*\)?", "", header)
    title = YEAR_PATTERN.sub("", title)
    title = re.sub(r"\s+", " ", title).strip(" -–—:,")

    # Headers like "INTRO" mean the script had no title line.
    if title.upper() in {"INTRO", "PART 1", "OUTRO"}:
        title = ""

    return {
        "title": smart_title(title),
        "years": sorted(set(years))
    }


# --------------------------------------------------
# CAPITALISED SPAN EXTRACTION
# --------------------------------------------------

def tokenize(sentence):
    return re.findall(r"[\w'’.&-]+|[,;:()\"“”]", sentence)


def is_initial(token):
    """A middle initial like "J." that must not end a name."""

    return bool(re.fullmatch(r"[A-Z]\.", token))


def is_capitalised(token):
    return bool(token) and (token[0].isupper() or token[0].isdigit())


def capitalised_spans(sentence):
    """
    Yield (span_text, preceding_tokens, sentence_start) for every
    run of capitalised words in a sentence.
    """

    tokens = tokenize(sentence)

    index = 0

    while index < len(tokens):

        token = tokens[index]

        # Numbers alone never start a span ("292 episodes").
        if not token[0].isupper():
            index += 1
            continue

        start = index
        span = [token if is_initial(token) else token.rstrip(".")]
        index += 1

        while index < len(tokens):

            current = tokens[index]

            if current.lower() in SPAN_CONNECTORS:

                # Only keep a connector when a capitalised word follows.
                if (
                    index + 1 < len(tokens)
                    and is_capitalised(tokens[index + 1])
                    and not span[-1].endswith(".")
                ):
                    span.append(current)
                    index += 1
                    continue

                break

            # "Beverly Hills, 90210" style numeric tail.
            if current == "," and index + 1 < len(tokens) and tokens[index + 1].isdigit():
                break

            if is_capitalised(current) and (
                not span[-1].endswith(".") or is_initial(span[-1])
            ):
                span.append(current if is_initial(current) else current.rstrip("."))
                index += 1
                continue

            break

        preceding = [t.lower() for t in tokens[max(0, start - 2):start]]

        yield " ".join(span), preceding, start == 0


def strip_leading_noise(words):

    while words and words[0].lower().strip("'’") in LEADING_NOISE:
        words = words[1:]

    # Possessive tail: "Perry's" -> "Perry"
    if words:
        words[-1] = re.sub(r"['’]s$", "", words[-1])

    return words


# --------------------------------------------------
# ENTITY CLASSIFICATION
# --------------------------------------------------

def is_work_cue(preceding):

    if not preceding:
        return False

    if preceding[-1] in WORK_CUES:
        return True

    return len(preceding) == 2 and tuple(preceding) in WORK_CUE_PAIRS


def find_relation(sentence, span):
    """Find the relation cue closest to a person mention."""

    words = re.findall(r"[\w'’-]+", sentence.lower())

    span_first = span.split()[0].lower()

    try:
        position = words.index(span_first)
    except ValueError:
        position = len(words) // 2

    best = ("associate", 999)

    for relation, cues in RELATION_CUES.items():

        for word_index, word in enumerate(words):

            if word in cues:

                distance = abs(word_index - position)

                if distance <= 8 and distance < best[1]:
                    best = (relation, distance)

    return best[0]


def classify_span(span, preceding, excluded, sentence=""):
    """
    Return ("person" | "work", cleaned_text), or None to discard.
    """

    # "an Emmy for Cactus Flower": after an award, "for" introduces a title.
    if (
        preceding
        and preceding[-1] == "for"
        and re.search(LIFE_EVENTS["award"][0], sentence, flags=re.IGNORECASE)
    ):
        preceding = preceding[:-1] + ["film"]

    words = strip_leading_noise(span.split())

    if not words:
        return None

    lowered = [w.lower() for w in words]

    # Dates: "July 2024", "March"
    if any(w in MONTHS or w in DAYS for w in lowered):
        return None

    cleaned = " ".join(words).strip(" ,.-'’")

    if not cleaned or cleaned.lower() in excluded["phrases"]:
        return None

    content_words = [w for w in lowered if w not in SPAN_CONNECTORS]

    # Mentions of the actor / character themselves ("Perry", "Brenda").
    if content_words and all(w in excluded["tokens"] for w in content_words):
        return None

    if is_work_cue(preceding):

        # "of France", "on Tuesday": a lone word after a weak cue
        # is usually a place, not a title.
        if len(words) == 1 and preceding[-1] in {"of", "on"}:
            return None

        return ("work", cleaned)

    # People: 2–4 capitalised words, no title connectors, no digits,
    # nothing that reads like a place or an honour.
    if (
        2 <= len(words) <= 5
        and not any(w in TITLE_CONNECTORS for w in lowered)
        and not any(ch.isdigit() for ch in cleaned)
        and not any(w.strip(".") in NON_PERSON_WORDS for w in lowered)
    ):
        return ("person", cleaned)

    # Longer phrases with title connectors are almost always titles.
    if len(words) >= 3 and any(w in TITLE_CONNECTORS for w in lowered):
        return ("work", cleaned)

    return None


# --------------------------------------------------
# MAIN ENTRY POINT
# --------------------------------------------------

def extract_entities(actor, character, section, show=""):
    """
    Pull the visually useful facts out of a cast section.

    Returns:
        {
            "show": str,
            "years": [int],
            "ages": [{"age": int, "sentence": str}],
            "people": [{"name", "relation", "mentions", "sentence"}],
            "works": [{"title", "mentions", "sentence"}],
            "events": [{"type", "terms", "year", "sentence"}],
            "sentences": [str]
        }
    """

    text = clean_section(section)

    sentences = split_sentences(text)

    excluded = {
        "tokens": name_tokens(actor, character, show),
        "phrases": {
            p.lower() for p in (actor, character, show) if p
        }
    }

    people = {}
    works = {}
    events = []
    ages = []

    for sentence in sentences:

        # ---------- ages ----------
        for match in AGE_PATTERN.finditer(sentence):

            age = int(match.group(1))

            if 1 <= age <= 110:
                ages.append({"age": age, "sentence": sentence})

        # ---------- people / works ----------
        for span, preceding, _ in capitalised_spans(sentence):

            result = classify_span(span, preceding, excluded, sentence)

            if not result:
                continue

            kind, value = result
            key = value.lower()

            if kind == "person":

                if key not in people:
                    people[key] = {
                        "name": value,
                        "relation": find_relation(sentence, value),
                        "mentions": 0,
                        "sentence": sentence
                    }

                people[key]["mentions"] += 1

            else:

                if key not in works:
                    works[key] = {
                        "title": value,
                        "mentions": 0,
                        "sentence": sentence
                    }

                works[key]["mentions"] += 1

        # ---------- life events ----------
        sentence_years = [int(y) for y in YEAR_PATTERN.findall(sentence)]

        for event_type, (pattern, terms) in LIFE_EVENTS.items():

            if re.search(pattern, sentence, flags=re.IGNORECASE):

                events.append({
                    "type": event_type,
                    "terms": terms,
                    "year": sentence_years[0] if sentence_years else None,
                    "sentence": sentence
                })

    # A name that was also seen as a work is a title, not a person.
    for key in list(people):
        if key in works:
            del people[key]

    return {
        "show": show,
        "years": sorted({int(y) for y in YEAR_PATTERN.findall(text)}),
        "ages": ages,
        "people": sorted(
            people.values(),
            key=lambda p: -p["mentions"]
        ),
        "works": sorted(
            works.values(),
            key=lambda w: -w["mentions"]
        ),
        "events": events,
        "sentences": sentences
    }
