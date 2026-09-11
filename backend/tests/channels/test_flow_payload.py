"""What Meta will and will not accept in a Flow message.

⚠️ EVERY ASSERTION HERE IS A REFUSAL WE ACTUALLY RECEIVED, not a reading of
the documentation. Both were invisible in production for weeks because §103's
ladder caught the `SendError` and degraded to the next surface — the diner
always got *something*, so nothing looked broken, and every counter stayed
green. A fallback that works is how a broken rung stays broken.
"""

from __future__ import annotations

import pytest

from app.channels import payloads


def _params(**kwargs):
    message = payloads.flow(
        "919000000000",
        flow_id="f", flow_token="t", cta="Checkout", body="b",
        screen="CART", data={"heading": "x"},
        **kwargs,
    )
    return message["interactive"]["action"]["parameters"]


def test_a_data_exchange_flow_sends_no_action_payload():
    """⚠️ THE KEY'S PRESENCE IS THE ERROR, not its contents.

        (#131009) Parameter value is not valid
        Unexpected key "flow_action_payload" when "flow_action" is
        "data_exchange".

    It shipped as `{"screen": screen}` on the reasoning that a data_exchange
    open carries no baked DATA. True, and half-applied: the endpoint answers
    with the screen too, from its INIT reply.
    """
    params = _params(live=True)

    assert params["flow_action"] == "data_exchange"
    assert "flow_action_payload" not in params


def test_a_navigate_flow_still_carries_screen_and_data():
    """The static flow has no endpoint; the payload IS how its screen is
    personalised. Fixing the one above must not empty this."""
    params = _params()

    assert params["flow_action"] == "navigate"
    assert params["flow_action_payload"] == {
        "screen": "CART", "data": {"heading": "x"}
    }


def test_a_draft_send_is_marked_and_a_published_one_is_not():
    assert _params(live=True, draft=True)["mode"] == "draft"
    assert "mode" not in _params(live=True)


@pytest.mark.parametrize("live", [True, False])
def test_the_token_always_travels(live):
    """It is the only thing tying a submission back to the cart it came from."""
    assert _params(live=live)["flow_token"] == "t"
