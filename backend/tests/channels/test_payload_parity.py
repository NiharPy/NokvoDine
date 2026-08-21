"""The ported payload builders must render exactly what the live demo renders.

This is the test that makes the seam safe to introduce. `whatsapp_api.py` at
the repo root is the code a Meta reviewer may re-test and is frozen until App
Review clears (README §6), so the new `app/channels/payloads.py` cannot simply
replace it — the two coexist. Two copies of the same truncation rules is
exactly the kind of duplication that silently diverges, so the old module is
used here as the ORACLE rather than as a reference to read once and copy.

If someone edits either module, this test tells them which one moved.
"""

from __future__ import annotations

import pytest

from app.channels import payloads

TO = "919000000001"


def test_text_matches(legacy_api):
    api, sent = legacy_api
    api.send_text(TO, "Two chicken biryanis, extra raita")
    assert payloads.text(TO, "Two chicken biryanis, extra raita") == sent[0]


def test_text_over_limit_matches(legacy_api):
    api, sent = legacy_api
    body = "biryani " * 400
    api.send_text(TO, body)
    assert payloads.text(TO, body) == sent[0]
    # And the clip actually happened, so this is not two identical no-ops.
    assert len(sent[0]["text"]["body"]) == payloads.BODY_TEXT


def test_image_with_and_without_caption_match(legacy_api):
    api, sent = legacy_api
    url = "https://nokvodine82cdcc.blob.core.windows.net/menu-images/biryani.jpg"

    api.send_image(TO, url)
    api.send_image(TO, url, "Hyderabadi dum biryani")

    assert payloads.image(TO, url) == sent[0]
    assert payloads.image(TO, url, "Hyderabadi dum biryani") == sent[1]
    # `recipient_type` is present on image and absent on text. Asserted rather
    # than assumed, because a provider that normalises it away would be a
    # difference this suite should catch.
    assert "recipient_type" in sent[0]


def test_list_matches(legacy_api):
    api, sent = legacy_api
    sections = [
        {
            "title": "Biryani",
            "rows": [
                {
                    "id": "chicken_dum_biryani",
                    "title": "Chicken Dum Biryani, Hyderabadi style",
                    "description": "Slow-cooked in a sealed handi with saffron, "
                    "fried onions and whole spices, served with mirchi ka salan",
                },
                {"id": "veg_biryani", "title": "Veg Biryani"},
            ],
        }
    ]
    api.send_list(TO, "Our menu", "What can I get you?", "Browse dishes", sections)
    assert (
        payloads.list_(TO, "Our menu", "What can I get you?", "Browse dishes", sections)
        == sent[0]
    )

    rows = sent[0]["interactive"]["action"]["sections"][0]["rows"]
    assert len(rows[0]["title"]) == payloads.LIST_ROW_TITLE
    assert len(rows[0]["description"]) == payloads.LIST_ROW_DESC
    # A row with no description still carries the key, as an empty string.
    assert rows[1]["description"] == ""


def test_list_row_budget_spans_sections(legacy_api):
    """Ten rows TOTAL, not ten per section — and the eleventh must not appear."""
    api, sent = legacy_api
    sections = [
        {"title": f"Section {s}", "rows": [
            {"id": f"s{s}_r{r}", "title": f"Dish {s}-{r}"} for r in range(6)
        ]}
        for s in range(3)
    ]
    api.send_list(TO, "Menu", "Pick one", "Browse", sections)
    mine = payloads.list_(TO, "Menu", "Pick one", "Browse", sections)

    assert mine == sent[0]

    clean = mine["interactive"]["action"]["sections"]
    assert sum(len(s["rows"]) for s in clean) == payloads.MAX_LIST_ROWS
    # The third section is dropped entirely rather than sent empty.
    assert len(clean) == 2
    assert [len(s["rows"]) for s in clean] == [6, 4]


def test_list_with_footer_matches(legacy_api):
    api, sent = legacy_api
    sections = [{"title": "Mains", "rows": [{"id": "a", "title": "A"}]}]
    api.send_list(TO, "H", "B", "Go", sections, "Prices include GST")
    assert payloads.list_(TO, "H", "B", "Go", sections, "Prices include GST") == sent[0]


def test_buttons_matches(legacy_api):
    api, sent = legacy_api
    btns = [
        {"id": "spice_mild", "title": "Mild"},
        {"id": "spice_medium", "title": "Medium"},
        {"id": "spice_hot", "title": "Hot, extra chilli please"},
        {"id": "spice_extra", "title": "Dropped — over three"},
    ]
    api.send_buttons(TO, "How spicy?", btns)
    mine = payloads.buttons(TO, "How spicy?", btns)

    assert mine == sent[0]
    rendered = mine["interactive"]["action"]["buttons"]
    assert len(rendered) == payloads.MAX_BUTTONS
    assert len(rendered[2]["reply"]["title"]) == payloads.BUTTON_TITLE


def test_buttons_image_header_replaces_text_header(legacy_api):
    api, sent = legacy_api
    url = "https://example.invalid/paneer.jpg"
    api.send_buttons(TO, "How spicy?", [{"id": "m", "title": "Mild"}], "Paneer", None, url)
    mine = payloads.buttons(
        TO, "How spicy?", [{"id": "m", "title": "Mild"}], "Paneer", None, url
    )

    assert mine == sent[0]
    assert mine["interactive"]["header"] == {"type": "image", "image": {"link": url}}


def test_mark_read_matches(legacy_api):
    api, sent = legacy_api
    api.mark_read("wamid.HBgMOTE5MDAwMDAwMDAx")
    assert payloads.mark_read("wamid.HBgMOTE5MDAwMDAwMDAx") == sent[0]


def test_clip_collapses_whitespace(legacy_api):
    api, _ = legacy_api
    assert payloads.clip("  two   \n words  ", 40) == api._clip("  two   \n words  ", 40)
    assert payloads.clip("x" * 50, 10) == api._clip("x" * 50, 10)
    assert payloads.clip("x" * 50, 10).endswith("…")


def test_limits_match_the_frozen_module(legacy_api):
    """The constants themselves, not just their effect.

    Cheap, and it fails on the edit that would otherwise only show up as one
    oddly-shaped row in a live conversation.
    """
    api, _ = legacy_api
    for name in (
        "LIST_ROW_TITLE",
        "LIST_ROW_DESC",
        "LIST_BUTTON",
        "BUTTON_TITLE",
        "BODY_TEXT",
        "MAX_LIST_ROWS",
        "MAX_BUTTONS",
    ):
        assert getattr(payloads, name) == getattr(api, name), name


# ------------------------------------------------------------- reply bridge
#
# `from_reply` is the switch `webhook.py:dispatch` performs today. Tested
# against the same oracle so the FastAPI inbound path renders a composer reply
# identically to the stdlib one.


def test_from_reply_covers_every_kind_dispatch_handles(legacy_api):
    api, sent = legacy_api
    url = "https://example.invalid/dish.jpg"
    replies = [
        {"kind": "text", "body": "Added."},
        {"kind": "image", "image": url, "body": "Your biryani"},
        {
            "kind": "list",
            "header": "Menu",
            "body": "Pick one",
            "button": "Browse",
            "sections": [{"title": "Mains", "rows": [{"id": "a", "title": "A"}]}],
        },
        {"kind": "buttons", "body": "How spicy?", "buttons": [{"id": "m", "title": "Mild"}]},
    ]

    api.send_text(TO, "Added.")
    api.send_image(TO, url, "Your biryani")
    api.send_list(TO, "Menu", "Pick one", "Browse", replies[2]["sections"])
    api.send_buttons(TO, "How spicy?", [{"id": "m", "title": "Mild"}])

    assert [payloads.from_reply(TO, r) for r in replies] == sent


def test_from_reply_refuses_an_unknown_kind():
    """Loud, not silent. A dropped reply is silence to a diner who asked for food."""
    with pytest.raises(ValueError, match="unknown reply kind"):
        payloads.from_reply(TO, {"kind": "carousel", "body": "?"})
