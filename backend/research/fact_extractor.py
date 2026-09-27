"""
Rule-based script understanding: cast section -> visual facts.

A fact is one thing in the script that a picture could show:

    {
        "category": "relationship",
        "subject": "Michael Higgs",
        "slots": {"partner": "Michael Higgs", "relation_word": "husband"},
        "evidence": "<the sentence it came from>"
    }

Sentences that are pure storytelling produce no fact at all, and one
sentence can produce several ("He married X and later appeared in Y").
The AI analyzer (llm_analyzer.py) returns facts in the same shape.
"""

import re

from .entity_extractor import (
    YEAR_PATTERN,
    capitalised_spans,
    clean_section,
    extract_entities,
    name_tokens,
    split_sentences,
    strip_leading_noise
)
from .visual_intent import actor_died, playable_character


# --------------------------------------------------
# LEXICONS
# --------------------------------------------------

RELATION_NOUNS = (
    r"wife|husband|partner|girlfriend|boyfriend|fianc[ée]e?|mother|father|mum|mom|dad|"
    r"son|daughter|brother|sister|parents|grandmother|grandfather|uncle|aunt|ex-wife|"
    r"ex-husband|stepfather|stepmother"
)

PARTNER_WORD = re.compile(
    r"\b(husband|wife|partner|fianc[ée]e?|girlfriend|boyfriend)\b", re.IGNORECASE
)

# "his partner Cindy", "her husband, the actor Michael Higgs" - catches
# single first names the capitalised-span extractor skips.
NAMED_PARTNER = re.compile(
    r"\b(?:his|her|their)\s+(husband|wife|partner|fianc[ée]e?|girlfriend|boyfriend)\s*,?\s*"
    r"(?:the\s+(?:[a-z]+\s+){0,2})?([A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+){0,2})"
)

# Other roles: "has played Winston Churchill on stage", "playing Hamlet".
PLAYED_ROLE = re.compile(
    r"\bplay(?:ed|ing|s)\s+(?:the\s+role\s+of\s+)?([A-Z][\w'’.-]+(?:\s+[A-Z][\w'’.-]+){0,3})"
)

FAMILY_WORD = re.compile(
    r"\b(sons?|daughters?|children|kids|twins|baby|babies|grandchild(?:ren)?|"
    r"grandsons?|granddaughters?|stepchildren|stepsons?|stepdaughters?|"
    r"mother|father|mum|mom|dad|parents|brothers?|sisters?)\b",
    re.IGNORECASE
)

CHILD_WORD = re.compile(
    r"\b(sons?|daughters?|children|kids|twins|grandchild(?:ren)?|grandsons?|"
    r"granddaughters?|stepchildren|stepsons?|stepdaughters?)\b",
    re.IGNORECASE
)

# (pattern, change term, is a visible change -> "before after" searches)
TRANSFORMATIONS = [
    (r"\bweight[- ]loss\b|\blost (?:\d+|a lot of|so much|nearly \d+) ?(?:pounds|lbs|kg|kilos|stone|weight)\b"
     r"|\bshed (?:\d+ )?(?:pounds|lbs|kg|stone)\b|\bslimmed down\b", "weight loss", True),
    (r"\bweight gain\b|\bgained (?:\d+ )?(?:pounds|lbs|kg|weight)\b", "weight gain", True),
    (r"\bunrecogni[sz]able\b|\btransformation\b", "transformation", False),
    (r"\bsobriety\b|\bsober\b|\brehab\b|\baddiction\b", "sobriety", False)
]

HEALTH = re.compile(
    r"\b((?:breast|throat|oral|tongue|lung|skin|prostate|pancreatic|ovarian|colon|bowel|"
    r"bone|brain|blood)\s+cancer|cancer|tumou?r|stroke|heart attack|parkinson'?s|dementia|"
    r"alzheimer'?s|leuka?emia|lymphoma|multiple sclerosis|lupus|diabetes|bell'?s palsy|"
    r"alopecia|depression|anxiety|bipolar disorder|long covid)\b",
    re.IGNORECASE
)

# The script's actual incident is searched, never the word "controversy".
CONTROVERSIES = [
    (r"\bsexual(?:ly)? assault(?:ed)?\b", "sexual assault"),
    (r"\bassault(?:ed)?\b", "assault"),
    (r"\bdui\b|\bdrunk[- ]driving\b|\bdrink[- ]driving\b", "DUI arrest"),
    (r"\barrest(?:ed)?\b", "arrest"),
    (r"\bjail(?:ed)?\b", "jail"),
    (r"\bprison\b", "prison"),
    (r"\bconvict(?:ed|ion)\b", "conviction"),
    (r"\blawsuit\b|\bsued\b|\bsuing\b", "lawsuit"),
    (r"\bharass(?:ed|ment)\b", "harassment"),
    (r"\ballegations?\b|\baccused\b", "allegations"),
    (r"\baffair\b", "affair"),
    (r"\bfired\b|\bsacked\b|\baxed\b", "fired"),
    (r"\bbankrupt(?:cy)?\b", "bankruptcy"),
    (r"\bcustody battle\b", "custody battle"),
    (r"\bfeud(?:ed|ing)?\b", "feud")
]

AWARDS = re.compile(
    r"\b(Academy Award|Oscar|Emmy|Golden Globe|BAFTA|Tony Award|Tony|Grammy|SAG Award|"
    r"Screen Actors Guild Award|Olivier Award|Critics' Choice Award|Daytime Emmy|"
    r"OBE|MBE|CBE|knighted|knighthood|damehood|Walk of Fame)s?\b"
)

EVENTS = [
    (r"\bdivorc(?:e|ed|ing)\b", "divorce"),
    (r"\breunion\b", "reunion"),
    (r"\bcomic-con\b|\bfan convention\b|\bconventions?\b", "convention"),
    (r"\bcharity\b|\bactivis[mt]\b|\bambassador\b|\bfundrais", "charity"),
    (r"\bwedding\b|\bgot married\b|\bmarried in\b", "wedding"),
    (r"\bretire[ds]?\b|\bretirement\b", "retirement")
]

CAREER_TOPIC = re.compile(
    r"\b(documentar(?:y|ies)|podcasts?|directorial debut|directing|director|producing|"
    r"producer|production company|memoirs?|novels?|books?|albums?|singing|singer|music career|"
    r"band|stand-up|comedy tour|theatre|theater|west end|broadway|stage work|voice acting|"
    r"voice-over|teaching|acting school|acting coach|restaurants?|fashion line|clothing line|"
    r"skincare line|paintings?|photography|politics|presenting|presenter|radio show|"
    r"cooking show|reality tv|audiobooks?)\b",
    re.IGNORECASE
)

TOPIC_CANONICAL = {
    "director": "directing", "directorial debut": "directing",
    "producer": "producing", "presenter": "presenting", "singer": "singing",
    "theater": "theatre", "voice-over": "voice acting"
}

DETAIL = re.compile(
    r"\b(allerg(?:y|ies|ic)|motorcycles?|surfing|farm(?:ing|er)?|ranch|cooking|golf|boxing|"
    r"horse riding|horses|tattoos?|yoga|marathons?|triathlons?|sailing|beekeeping|gardening|"
    r"knitting|fishing|poker|chess|skateboarding|martial arts|karate|ballet|piano|guitar|"
    r"drums|rescue (?:dogs?|cats?)|(?:his|her|their) (?:dogs?|cats?|pets?))\b",
    re.IGNORECASE
)

INTERVIEW = re.compile(
    r"\b(interview|podcast appearance|told|speaking to|spoke to|in conversation with|"
    r"appeared on|revealed on|said on)\b",
    re.IGNORECASE
)

SCENE = re.compile(
    r"\b(scenes?|episodes?|storyline|finale|cliffhanger|season \d+|series \d+|on screen|"
    r"onscreen|on camera)\b",
    re.IGNORECASE
)

LOCATION_CUES = re.compile(
    r"\b(lives?|living|moved|relocated|settled|based|home|village|town|farm|filmed|filming|"
    r"shot|set in|arrived|grew up|born in|raised in)\b",
    re.IGNORECASE
)

# Words that mark narrative rather than a nameable subject.
STOP = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "at", "by",
    "his", "her", "their", "its", "he", "she", "they", "it", "was", "is", "were", "be",
    "been", "had", "has", "have", "that", "this", "which", "who", "own", "own", "new",
    "first", "later", "then", "now", "still", "also", "more", "most", "very",
    # verbs that often sit right before a topic word ("runs book club")
    "runs", "writes", "wrote", "makes", "made", "released", "published", "launched",
    "started", "founded", "took", "became", "hosts", "hosted", "sells", "opened"
}

KNOWN_OUTLETS = {
    "vogue", "variety", "people", "gq", "esquire", "glamour", "elle", "cosmopolitan",
    "deadline", "rolling stone", "the guardian", "the times", "radio times", "today"
}

MAX_TOPIC_WORDS = 3


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def actor_gender(text):
    """'female' / 'male' from pronoun counts, or None. Only picks husband vs wife."""

    lowered = f" {text.lower()} "

    female = len(re.findall(r"\b(?:she|her|hers|herself)\b", lowered))
    male = len(re.findall(r"\b(?:he|his|him|himself)\b", lowered))

    if female > male * 1.5:
        return "female"

    if male > female * 1.5:
        return "male"

    return None


def about_someone_else(sentence, position):
    """
    True when the phrase at `position` describes a relative rather
    than the actor ("His wife Kate died of breast cancer", "His father,
    Charles Harrelson, ... spent the rest of his life in prison").
    """

    before = sentence[:position]

    if re.search(rf"\b(?:{RELATION_NOUNS})\b", " ".join(before.split()[-7:]), re.IGNORECASE):
        return True

    # The sentence is about a relative until "he"/"she" takes over.
    opening = re.match(rf"\W*(?:his|her|their)\s+(?:{RELATION_NOUNS})\b", before, re.IGNORECASE)

    return bool(opening) and not re.search(r"\b(?:he|she)\b", before[opening.end():], re.IGNORECASE)


def first_year(sentence, match=None, window=60):
    """
    The year a phrase refers to. With a match, only a year close to
    it counts, so "married in 2003 ... production company" does not
    date the production company.
    """

    if match is not None:
        start = max(0, match.start() - window)
        sentence = sentence[start:match.end() + window]

    years = YEAR_PATTERN.findall(sentence)

    return int(years[0]) if years else None


def modifier_phrase(sentence, match):
    """
    Keep up to two descriptive words before a keyword:
    "making music documentaries" -> "music documentaries".
    """

    words = sentence[:match.start()].split()[-2:]

    kept = []

    for word in reversed(words):

        clean = word.strip(",.;:'\"()").lower()

        if (
            not clean.isalpha()
            or clean in STOP
            or len(clean) < 3
            or clean.endswith(("ing", "ed", "ly"))
        ):
            break

        kept.insert(0, clean)

    return " ".join(kept + [match.group(0).lower()])


def tidy(text):
    return re.sub(r"\s+", " ", text or "").strip(" ,.;:'\"")


def fact(category, subject, evidence, **slots):

    return {
        "category": category,
        "subject": tidy(subject),
        "slots": {key: value for key, value in slots.items() if value not in (None, "")},
        "evidence": evidence
    }


# --------------------------------------------------
# PER-SENTENCE MATCHERS
# --------------------------------------------------

def transformation_facts(sentence):

    facts = []

    for pattern, change, visual in TRANSFORMATIONS:

        match = re.search(pattern, sentence, flags=re.IGNORECASE)

        if match and not about_someone_else(sentence, match.start()):

            facts.append(fact(
                "transformation", change, sentence,
                change=change,
                visual_change=change if visual else "",
                event_year=first_year(sentence, match)
            ))

    for match in HEALTH.finditer(sentence):

        if about_someone_else(sentence, match.start()):
            continue

        condition = match.group(1).lower()

        # "a tumour at the base of his tongue" is searched as cancer.
        if condition.startswith("tumo"):
            condition = "cancer"

        facts.append(fact(
            "transformation", condition, sentence,
            change=condition,
            event_year=first_year(sentence, match)
        ))

        break

    return facts


def controversy_facts(sentence):

    for pattern, term in CONTROVERSIES:

        match = re.search(pattern, sentence, flags=re.IGNORECASE)

        if match and not about_someone_else(sentence, match.start()):

            return [fact(
                "controversy", term, sentence,
                event=term,
                event_year=first_year(sentence, match)
            )]

    return []


def event_facts(sentence, partners, show):

    facts = []

    for match in AWARDS.finditer(sentence):

        award = match.group(1)

        if award.lower() in {"knighted", "knighthood"}:
            award = "knighthood"

        nominated = re.search(r"\bnominat", sentence, flags=re.IGNORECASE)

        event = f"{award} nomination" if nominated and award[0].isupper() else award

        facts.append(fact("event", event, sentence, event=event, event_year=first_year(sentence, match)))

        break

    for pattern, term in EVENTS:

        match = re.search(pattern, sentence, flags=re.IGNORECASE)

        if not match or about_someone_else(sentence, match.start()):
            continue

        # A wedding to a named partner is covered by the relationship research.
        if term == "wedding" and any(p.lower() in sentence.lower() for p in partners):
            continue

        if term == "reunion":
            facts.append(fact("event", f"{show} reunion" if show else "reunion", sentence,
                              event="reunion", show=show, event_year=first_year(sentence, match)))
            continue

        partner = next((p for p in partners if p.lower() in sentence.lower()), "")

        event = f"{partner} {term}" if term == "divorce" and partner else term

        facts.append(fact("event", event, sentence, event=event, event_year=first_year(sentence, match)))

    return facts


def career_topic_facts(sentence):

    facts = []

    for match in CAREER_TOPIC.finditer(sentence):

        topic = modifier_phrase(sentence, match)

        topic = TOPIC_CANONICAL.get(topic, topic)

        if len(topic.split()) > MAX_TOPIC_WORDS:
            continue

        facts.append(fact("career", topic, sentence, topic=topic, event_year=first_year(sentence, match)))

    return facts


def detail_facts(sentence):

    facts = []

    for match in DETAIL.finditer(sentence):

        word = match.group(0).lower()

        if word.startswith("allerg"):

            # "allergic to cats" -> "cat allergy"
            target = re.search(r"allergic to (\w+)", sentence, flags=re.IGNORECASE)

            if target:
                detail = f"{target.group(1).lower().rstrip('s')} allergy"
            else:
                detail = modifier_phrase(sentence, match).replace("allergies", "allergy")

        else:
            detail = re.sub(r"^(?:his|her|their) ", "", word)

        facts.append(fact("detail", detail, sentence, detail=detail, event_year=first_year(sentence, match)))

    return facts


def interview_facts(sentence, excluded_tokens):

    match = INTERVIEW.search(sentence)

    if not match:
        return []

    outlet = ""

    # "told The Guardian", "appeared on The Graham Norton Show"
    for span, preceding, _ in capitalised_spans(sentence[match.start():]):

        words = strip_leading_noise(span.split())

        if not words:
            continue

        candidate = " ".join(words)

        if all(w.lower() in excluded_tokens for w in words):
            continue

        # A lone first name ("told Chris") is a person, not an outlet.
        if len(words) >= 2 or candidate.lower() in KNOWN_OUTLETS:
            outlet = candidate

        break

    if not outlet and "interview" not in match.group(0).lower():
        return []

    return [fact(
        "interview", outlet or "interview", sentence,
        outlet=outlet,
        event_year=first_year(sentence, match)
    )]


def scene_facts(sentence, role, show):

    match = SCENE.search(sentence)

    if not match:
        return []

    lowered = sentence.lower()

    mentions_role = (
        (role and role.split()[0].lower() in lowered)
        or (show and show.lower() in lowered)
        or re.search(r"\b(?:the character|the role|the show|the series|the film)\b", lowered)
    )

    if not mentions_role:
        return []

    detail = ""

    # "the dinner scene", "the wedding episode"
    named = re.search(r"\bthe ([a-z]+(?: [a-z]+)?) (?:scene|episode)\b", lowered)

    if named:
        words = [w for w in named.group(1).split() if w not in STOP]
        detail = " ".join(words)

    return [fact("scene", detail or "scene", sentence, scene_detail=detail, show=show)]


def location_facts(sentence, excluded):

    if not LOCATION_CUES.search(sentence):
        return []

    facts = []

    for span, preceding, _ in capitalised_spans(sentence):

        if not preceding or preceding[-1] not in {"in", "to", "at", "near", "from"}:
            continue

        # The cue must lead into this place: "moved to Ireland", "filmed in Port Isaac".
        head = sentence[:sentence.find(span)].split()[-5:]

        if not LOCATION_CUES.search(" ".join(head)):
            continue

        words = strip_leading_noise(span.split())

        if not 1 <= len(words) <= 3:
            continue

        location = " ".join(words)

        if location.lower() in excluded["phrases"] or YEAR_PATTERN.search(location):
            continue

        if all(w.lower() in excluded["tokens"] for w in words):
            continue

        facts.append(fact("location", location, sentence, location=location))

    return facts


def family_fact(sentence, role):
    """
    The actor's own children, unnamed ("raised 3 daughters"). Parents
    and siblings only become research when the script names them.
    """

    matches = [
        m for m in CHILD_WORD.finditer(sentence)
        # "the baker's son" describes the character, not the actor.
        if not re.search(r"['’]s\s*$", sentence[:m.start()])
    ]

    if not matches:
        return []

    if role and role.split()[0].lower() in sentence.lower():
        return []

    words = {m.group(1).lower() for m in matches}

    if words & {"son", "sons"} and words & {"daughter", "daughters"}:
        relation = "children"
    elif words & {"children", "kids", "twins"}:
        relation = "children"
    else:
        relation = matches[0].group(1).lower()

    return [fact("family", relation, sentence, family_relation=relation)]


# --------------------------------------------------
# MAIN ENTRY POINT
# --------------------------------------------------

def extract_facts(actor, character, section, show=""):
    """
    Returns {
        "facts": [...],
        "deceased": bool, "final_year": int | None,
        "no_visual": [sentences with no visual subject],
        "entities": {...}
    }
    """

    role = playable_character(character)

    entities = extract_entities(actor, character, section, show)

    sentences = entities["sentences"]

    excluded = {
        "tokens": name_tokens(actor, character, show),
        "phrases": {p.lower() for p in (actor, character, show, role) if p}
    }

    gender = actor_gender(clean_section(section))

    facts = []
    used = set()

    # ---------- people: partners, family, co-stars ----------
    partners = []

    for person in entities["people"]:

        relation = person["relation"]
        sentence = person["sentence"]

        # "at Emily Blunt's wedding": the owner of the wedding is not the spouse.
        if re.search(rf"{re.escape(person['name'])}['’]s\b", sentence):
            relation = "associate"

        if relation in {"spouse", "partner"}:

            word_match = PARTNER_WORD.search(sentence)

            if word_match:
                word = word_match.group(1).lower()
            elif relation == "spouse" and gender:
                word = "husband" if gender == "female" else "wife"
            else:
                word = "partner" if relation == "partner" else ""

            wedding = re.search(r"\bmarri|\bwed", sentence, flags=re.IGNORECASE)

            partners.append(person["name"])

            facts.append(fact(
                "relationship", person["name"], sentence,
                partner=person["name"],
                relation_word=word,
                event_year=first_year(sentence, wedding) if wedding else None
            ))

        elif relation == "family":

            word = FAMILY_WORD.search(sentence)

            facts.append(fact(
                "family", person["name"], sentence,
                family_member=person["name"],
                family_relation=word.group(1).lower() if word else ""
            ))

        elif relation == "costar":

            facts.append(fact("career", person["name"], sentence, costar=person["name"], show=show))

        elif person["mentions"] >= 2:

            facts.append(fact("detail", person["name"], sentence, detail=person["name"]))

        else:
            continue

        used.add(sentence)

    # ---------- other productions ----------
    for work in entities["works"][:4]:

        role_match = re.search(
            rf"{re.escape(work['title'])}[^.]*?\bas ([A-Z][\w'-]+(?: [A-Z][\w'-]+)?)",
            work["sentence"]
        )

        facts.append(fact(
            "career", work["title"], work["sentence"],
            project=work["title"],
            role=role_match.group(1) if role_match else ""
        ))

        used.add(work["sentence"])

    # ---------- sentence-level topics ----------
    family_seen = False

    for sentence in sentences:

        found = []

        for match in NAMED_PARTNER.finditer(sentence):

            name = match.group(2)

            if any(name in p or p in name for p in partners):
                continue

            partners.append(name)

            found.append(fact(
                "relationship", name, sentence,
                partner=name, relation_word=match.group(1).lower()
            ))

        for match in PLAYED_ROLE.finditer(sentence):

            role_name = match.group(1)

            if role_name.lower() in excluded["phrases"] or all(
                w.lower() in excluded["tokens"] for w in role_name.split()
            ):
                continue

            found.append(fact("career", role_name, sentence, project=role_name))

        found += (
            transformation_facts(sentence)
            + controversy_facts(sentence)
            + event_facts(sentence, partners, show)
            + career_topic_facts(sentence)
            + detail_facts(sentence)
            + interview_facts(sentence, excluded["tokens"])
            + scene_facts(sentence, role, show)
            + location_facts(sentence, excluded)
        )

        # One generic "family" research per actor is plenty.
        if not family_seen:

            family = family_fact(sentence, role)

            if family:
                family_seen = True
                found += family

        if found:
            facts.extend(found)
            used.add(sentence)

    death = actor_died(actor, entities)

    return {
        "facts": facts,
        "deceased": bool(death),
        "final_year": death["year"] if death else None,
        "no_visual": [s for s in sentences if s not in used],
        "entities": {k: v for k, v in entities.items() if k != "sentences"}
    }
