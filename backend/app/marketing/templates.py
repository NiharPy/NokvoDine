"""The marketing templates a restaurant may send, as a closed catalogue.

⚠️ **META REVIEWS MARKETING TEMPLATES BY HAND.** `app/onboarding/meta.py`
records why the login template can be created in code: *"authentication
templates built from the fixed shape below carry no free text to review and
come back APPROVED without a human in the loop."* Marketing is the opposite —
every one goes to a reviewer, and a rejection is a campaign that cannot be sent
until somebody writes different words and waits again.

With 300 restaurants, "the owner writes anything and we submit it" is not a
product. It is a queue with a multi-day latency in front of the one feature
that is supposed to be immediate.

So the shapes are OURS, there are three of them, and they are approved once per
WABA. What the owner writes goes into a **variable**, which needs no
re-approval — that is the whole trade, and it is the same trade every
production messaging product makes.

⚠️ **EVERY SHAPE HAS THE SAME VARIABLE LAYOUT ON PURPOSE.** `{{1}}` is the
diner's name, `{{2}}` the restaurant's, `{{3}}` the one line the owner writes.
Uniformity means the composer is a single text box whatever shape is picked,
and it means `marketing_template()` has one substitution order to get right
rather than three.

⚠️ **AND THE BODY IS NEVER ONLY VARIABLES.** Meta rejects a template whose
content is placeholders with nothing around it. The fixed sentences below are
not filler; they are what makes each of these approvable.
"""

from __future__ import annotations

from dataclasses import dataclass

#: On every shape, and required rather than conventional.
#:
#: ⚠️ THIS SENTENCE IS WHAT MAKES THE OPT-OUT DISCOVERABLE. A diner who cannot
#: see how to stop has to block the number, and a blocked number damages the
#: WABA's quality rating — which degrades messaging for the whole product, not
#: just for campaigns. `navigation.looks_like_opt_out` is the other half.
FOOTER = "Reply STOP to stop these messages."

#: The longest an owner's own line may be.
#:
#: Meta's body limit is 1024 characters across the rendered message. Two names
#: and the fixed text take well under 200, so this leaves generous headroom
#: while staying short enough that the message reads as a message rather than
#: as a leaflet.
MAX_MESSAGE = 600


@dataclass(frozen=True, slots=True)
class Shape:
    """One approvable template, and how it is described to an owner."""

    key: str
    #: What the console calls it.
    label: str
    #: When an owner should reach for this one.
    hint: str
    #: The name the template carries ON META. The same on every WABA, because a
    #: template is WABA-scoped — two restaurants holding `nokvo_offer` are
    #: holding two different objects that happen to share a name.
    template_name: str
    #: The body as Meta stores it, with `{{1}}`, `{{2}}`, `{{3}}`.
    body: str
    #: What the owner's line is called on the composer, and an example of it.
    prompt: str
    example: str

    def render(self, *, diner_name: str, restaurant_name: str, message: str) -> str:
        """The body as the diner will see it. For previews and for tests.

        ⚠️ NOT WHAT IS SENT. A template message sends the NAME and the
        parameters; Meta renders it. This exists so the console can show an
        owner what they are buying, and so a test can assert the substitution
        order without a round trip.
        """
        return (
            self.body.replace("{{1}}", diner_name)
            .replace("{{2}}", restaurant_name)
            .replace("{{3}}", message)
        )


SHAPES: tuple[Shape, ...] = (
    Shape(
        key="offer",
        label="An offer",
        hint="A discount, a combo, a weekend special — anything with a reason to order now.",
        template_name="nokvo_offer",
        body=(
            "Hi {{1}}, {{2}} has an offer for you: {{3}}\n\n"
            "Just reply to this chat and we'll take your order."
        ),
        prompt="What's the offer?",
        example="20% off all biryanis this weekend",
    ),
    Shape(
        key="we_miss_you",
        label="We miss you",
        hint="For diners who have not ordered in a while.",
        template_name="nokvo_we_miss_you",
        body=(
            "Hi {{1}}, it's been a while! {{2}} is still here whenever you're "
            "hungry. {{3}}\n\n"
            "Reply to this chat to order."
        ),
        prompt="Anything to tempt them back?",
        example="Your usual is on the menu, and the kitchen is open till 11.",
    ),
    Shape(
        key="new_dish",
        label="Something new",
        hint="A new dish, a new menu section, a change worth announcing.",
        template_name="nokvo_new_dish",
        body=(
            "Hi {{1}}, {{2}} has something new on the menu: {{3}}\n\n"
            "Reply to this chat to take a look."
        ),
        prompt="What's new?",
        example="Andhra-style chilli chicken, from tonight",
    ),
)

BY_KEY: dict[str, Shape] = {shape.key: shape for shape in SHAPES}
BY_TEMPLATE_NAME: dict[str, Shape] = {s.template_name: s for s in SHAPES}


def creation_payload(shape: Shape, language: str = "en") -> dict:
    """What Meta's `POST /{waba}/message_templates` wants.

    ⚠️ `example` IS MANDATORY FOR A TEMPLATE WITH VARIABLES and a submission
    without it is rejected rather than queued. It is also what the reviewer
    actually reads — a placeholder-shaped example ("xxx") invites a rejection
    that costs days, so these are real sentences.

    ⚠️ CATEGORY `MARKETING`, STATED RATHER THAN LEFT TO META. A template
    submitted without one is categorised by the reviewer, and
    `app/models/message_usage.py` is emphatic that the category which gets
    BILLED is the one it was APPROVED under. Being explicit means the price we
    quote and the price Meta charges were decided by the same word.
    """
    return {
        "name": shape.template_name,
        "language": language,
        "category": "MARKETING",
        "components": [
            {
                "type": "BODY",
                "text": shape.body,
                "example": {
                    "body_text": [["Nihar", "Nihar's Biriyani", shape.example]]
                },
            },
            {"type": "FOOTER", "text": FOOTER},
        ],
    }
