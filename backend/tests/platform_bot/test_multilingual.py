"""Telugu, Hindi, Hinglish and Tenglish at the front door.

README §30 promises a diner is answered in their own script, and the platform
bot kept that promise for nobody: every string it said was English, and a
native-script craving reached a LIKE query against Latin menu names and came
back as "nothing within 5 km of you just yet".

Two halves, tested separately because they fail differently:

  * what the bot SAYS — `copy.py`, hand-written per register, and silently
    truncated by Meta if a button is too long;
  * what the bot SEARCHES — `query.py`, which has to romanise or give up,
    because the menus it matches against are written in Latin script.
"""

from __future__ import annotations

import pytest

from app.discovery.query import parse
from app.platform_bot import copy, handler
from app.router.normalize import detect_language

WA_ID = "919000000001"

REGISTERS = ("en", "hi", "te", "hi-en", "te-en")


# ------------------------------------------------------------ what it says


@pytest.mark.parametrize("register", REGISTERS)
def test_every_register_says_everything(register):
    """⚠️ A MISSING TRANSLATION MUST BREAK THE BUILD, NOT THE PRODUCT.
    `copy._assert_complete` runs at import for exactly that reason; this is the
    test that fails first when somebody adds a string to `en` alone."""
    assert set(copy._STRINGS[register]) == set(copy._STRINGS["en"])


@pytest.mark.parametrize("register", REGISTERS)
def test_no_button_is_silently_truncated(register):
    """⚠️ META TRUNCATES PAST 20 CHARACTERS WITH NO ERROR ANYWHERE, and Indic
    script counts combining marks — so a translation that reads short can
    measure long. A truncated button reads to a diner as a typo."""
    for key, limit in copy._LIMITS.items():
        value = copy.s(key, register)
        assert len(value) <= limit, f"{register}/{key} is {len(value)} > {limit}"


def test_an_unknown_register_falls_back_to_english_rather_than_failing():
    """`detect_language` can return `und`, `mx` and `mixed`, and a tag added
    later must not KeyError on the busiest path this number has."""
    for tag in ("und", "mx", "mixed", "klingon", None):
        assert copy.greeting(tag) == copy.greeting("en")


@pytest.mark.parametrize("register", REGISTERS)
def test_the_greeting_still_asks_a_question_in_every_register(register):
    """`test_bot.py` asserts this for English — "the greeting has to ask
    something" — and a translation that turned it into a statement would lose
    the whole point of the message."""
    assert copy.greeting(register).rstrip().endswith("?")


@pytest.mark.parametrize("register", REGISTERS)
def test_every_greeting_names_the_product(register):
    """A stranger receiving a WhatsApp message from an unknown number wants to
    know whose it is first. The name is not translated — it is a name."""
    assert "NOKVO Dine" in copy.greeting(register)


@pytest.mark.parametrize("register", REGISTERS)
def test_the_orders_link_always_says_it_expires(register):
    """⚠️ THE EXPIRY IS SAID OUT LOUD IN EVERY LANGUAGE. The difference between
    "it expired, tap again" and "the link is broken" is whether the diner was
    told beforehand, and a translation that dropped the sentence would take
    that away from exactly the diners least likely to ask."""
    body = copy.orders_body("https://dine.example/h/tok", register)
    assert copy.orders_button(register) in body


# --------------------------------------------------------- what it searches


@pytest.mark.parametrize(
    "message",
    [
        "నాకు బిర్యానీ కావాలి",
        "मुझे बिरयानी चाहिए",
        "కారంగా ఏదైనా",
    ],
)
def test_native_script_no_longer_reaches_the_database_as_a_dish_name(message):
    """⚠️ THE FAILURE THAT LOOKED LIKE AN EMPTY MARKET.

    `fold` does not transliterate, so these used to survive it intact and be
    handed to a LIKE query against Latin menu names. `_fuzzy_hit`'s
    completeness rule then required every one of those words to near-match, so
    nothing ever did — and the diner was told nothing was signed up near them.

    Dropping the tokens turns a confidently wrong search into an EMPTY craving,
    which this module's contract already covers and which
    `understand.needs_model` reads as the signal to romanise with a model.
    """
    craving = parse(message)
    for term in craving.terms:
        assert term.isascii(), f"{term!r} cannot match a Latin menu"


def test_a_mixed_message_keeps_the_half_a_menu_can_hold():
    """"biryani కావాలి" is an ordinary Tenglish message. The Latin half is a
    real search term and must survive; the Telugu half cannot match anything
    and must not."""
    craving = parse("biryani కావాలి")
    assert craving.terms == ("biryani",)


def test_the_shortcut_terms_stay_latin_while_the_titles_translate():
    """⚠️ THE SPLIT THAT KEEPS THE TELUGU LIST WORKING.

    Each row's id carries the term into `query.parse` and on to a menu match;
    the title is what the diner reads. Translating the term alongside the title
    would make the Telugu list search for Telugu words and find nothing — the
    exact bug the rest of this change removes.
    """
    english = copy.shortcuts("en")
    telugu = copy.shortcuts("te")

    assert [term for term, _ in english] == [term for term, _ in telugu]
    for term, title in telugu:
        assert term.isascii(), f"{term!r} would search for a word no menu holds"
        assert not title.isascii(), f"{title!r} was never translated"


# ------------------------------------------------------------- end to end


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("నాకు ఏదైనా కావాలి", "te"),
        ("मुझे कुछ चाहिए", "hi"),
        ("kuch acha batao yaar", "hi-en"),
        ("manchi biryani cheppu anna", "te-en"),
        ("what is good here", "en"),
    ],
)
def test_the_register_is_read_off_the_message_itself(message, expected):
    """The handler passes `detect_language`'s tag straight into `copy.s`, so
    these tags ARE the keys in `_STRINGS`. No mapping layer, and therefore no
    mapping layer to drift."""
    assert detect_language(message) == expected
    assert expected in copy._STRINGS


async def test_a_telugu_message_is_greeted_in_telugu():
    """⚠️ END TO END THROUGH THE REAL DISPATCH, WITH NO MODEL AND NO REDIS —
    which is the configuration production is in today. The model call fails
    open, the memory is absent, and the diner still gets their own script."""
    replies = await handler.replies_for(
        {"type": "text", "text": {"body": "నాకు ఏదైనా కావాలి"}}, WA_ID
    )

    body = replies[0]["interactive"]["body"]["text"]
    assert body == copy.greeting("te")
    titles = [
        button["reply"]["title"]
        for button in replies[0]["interactive"]["action"]["buttons"]
    ]
    assert titles == [
        copy.nearby_button("te"),
        copy.discover_button("te"),
        copy.orders_button("te"),
    ]


async def test_a_hinglish_craving_asks_for_a_pin_in_hinglish():
    """"biryani chahiye" parses to a real term — `chahiye` is already a
    stopword — so this is the free parser path answering in a register."""
    replies = await handler.replies_for(
        {"type": "text", "text": {"body": "biryani chahiye"}}, WA_ID
    )

    interactive = replies[0]["interactive"]
    assert interactive["type"] == "location_request_message"
    assert interactive["body"]["text"] == copy.ask_location_for("biryani", "hi-en")


@pytest.mark.parametrize(
    ("message", "register"),
    [
        ("hi", "en"),
        ("hello", "en"),
        ("good morning", "en"),
        # ⚠️ ROMANISED GREETINGS READ AS ENGLISH, AND THAT IS LEFT ALONE.
        # `detect_language`'s `_HINDI_ROMAN` set holds no greetings, so
        # "namaste" is `en`. Adding them there would fix this one message and
        # change the detected register for short messages on EVERY restaurant
        # conversation, since the router shares that function — a wide change
        # to fix a narrow thing.
        #
        # It is also not clearly wrong: Indian English speakers say namaste
        # constantly, and the register is re-detected the moment the diner says
        # what they actually want, which is the message that matters.
        ("namaste", "en"),
        ("नमस्ते", "hi"),
        ("నమస్కారం", "te"),
    ],
)
async def test_saying_hello_gets_the_three_buttons_in_the_right_register(
    message, register
):
    """⚠️ THE FIRST MESSAGE A STRANGER EVER RECEIVES, AND IT REGRESSED ONCE.

    "hi" reached the model, came back as `chat`, and was sent as a plain TEXT
    message — so the three buttons, which are the only way into the product
    from this number, were simply absent. Anything that removes them from a
    greeting is a broken front door however good the sentence is.
    """
    replies = await handler.replies_for(
        {"type": "text", "text": {"body": message}}, WA_ID
    )

    assert len(replies) == 1
    interactive = replies[0]["interactive"]
    assert interactive["type"] == "button", "a greeting must carry the buttons"
    assert interactive["body"]["text"] == copy.greeting(register)

    ids = [b["reply"]["id"] for b in interactive["action"]["buttons"]]
    assert ids == [handler.NEARBY, handler.DISCOVER, handler.ORDERS]


async def test_an_off_topic_answer_still_carries_the_buttons():
    """A `chat` has nothing to retrieve, so a reply with no next step is a dead
    end. The model's sentence replaces the body; the buttons are not its to
    spend."""
    message = handler.greeting("en", body="We only do food, I'm afraid.")

    assert message["interactive"]["body"]["text"] == "We only do food, I'm afraid."
    ids = [b["reply"]["id"] for b in message["interactive"]["action"]["buttons"]]
    assert ids == [handler.NEARBY, handler.DISCOVER, handler.ORDERS]


async def test_english_is_unchanged_by_all_of_this():
    """The regression that matters most: four new registers must not have cost
    the one that was already shipping."""
    replies = await handler.replies_for(
        {"type": "text", "text": {"body": "biryani"}}, WA_ID
    )

    assert replies[0]["interactive"]["body"]["text"] == copy.ask_location_for(
        "biryani", "en"
    )
