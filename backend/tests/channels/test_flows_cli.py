"""`python -m app.onboarding.flows` — the operator's publish command.

⚠️ **THE TEST THAT MATTERS MOST IS `test_publishing_without_a_name_refuses`.**
`publish <id> --yes` used to publish EVERY draft on the account, so an operator
shipping dine-in would have taken `checkout_v3` live as a side effect — a flow
`ordering_flow_v3_published` says is deliberately not ready, on the surface a
restaurant cannot trade without. Publishing is the one irreversible command in
this repository, so an under-specified invocation has to refuse rather than
guess widely.

These drive `main` rather than `_publish`, because the argument handling IS the
safety feature: a test that called `_publish("table")` directly would pass
whatever the command line did.
"""

from __future__ import annotations

import pytest

from app.onboarding import flows


def _run(capsys, *argv: str) -> tuple[int, str]:
    code = flows.main(["flows", *argv])
    return code, capsys.readouterr().out


# ------------------------------------------------------- the refusals, no DB


def test_publishing_without_a_name_refuses(capsys):
    """⚠️ **THE OLD COMMAND, WHICH USED TO DO EVERYTHING.** It must not now do
    everything silently, and it must not do nothing silently either — the
    refusal names the flows so the next thing typed is right."""
    code, out = _run(capsys, "publish", "1", "--yes")

    assert code == 2, "an under-specified irreversible command must refuse"
    assert "WHICH flow" in out
    for label, _ in flows.FLOWS:
        assert label in out
    assert flows.EVERY in out


def test_a_typo_is_answered_without_touching_the_database(capsys):
    """⚠️ CHECKED BEFORE ANY CONNECTION. `_publish` opens a session and decrypts
    a tenant token, so validating the name inside it meant a typo came back as
    a database error from production instead of the list of names."""
    code, out = _run(capsys, "publish", "1", "tabel", "--yes")

    assert code == 2
    assert "unknown flow 'tabel'" in out
    assert "table" in out


def test_two_names_refuse(capsys):
    code, out = _run(capsys, "publish", "1", "table", "cart", "--yes")

    assert code == 2
    assert "one flow at a time" in out


def test_a_missing_restaurant_id_refuses(capsys):
    code, out = _run(capsys, "publish")

    assert code == 2
    assert "restaurant id" in out


def test_a_non_numeric_restaurant_id_refuses(capsys):
    code, out = _run(capsys, "publish", "table")

    assert code == 2
    assert "not a restaurant id" in out


def test_all_is_accepted_but_has_to_be_typed():
    """`all` still exists — the point is that it must be said out loud. Asserted
    against the validation rule rather than by invoking the command, because
    running it reaches for a database and a tenant token, and what is under test
    is the argument handling."""
    assert flows._column(flows.EVERY) is None, "`all` is not itself a flow"

    def accepted(name: str) -> bool:
        return name == flows.EVERY or flows._column(name) is not None

    assert accepted(flows.EVERY)
    assert accepted("table")
    assert not accepted("tabel")
    assert not accepted("")


# ------------------------------------------------- the table that feeds it all


def test_every_flow_column_on_the_model_is_in_the_table():
    """⚠️ **THREE SEPARATE DRIFTS PUT `FLOWS` AT THE TOP OF THAT FILE.** The
    columns were retyped in the status fetch and in the printer, and each
    addition missed one: v2 and v3 absent from the fetch, then present there and
    absent from the printer, then §191's table flow absent from both.

    `publish` takes its candidate set from the fetch, so a column missing from
    it could be provisioned, sit in DRAFT, render to nobody, and be
    unpublishable by the only command that publishes — with the id stored, so
    nothing looked wrong.

    This walks the MODEL, so adding a flow column fails here until the table
    knows about it.
    """
    from app.models.whatsapp import WhatsAppAccount

    # ⚠️ **`endswith("_flow_id")` WAS THE FIRST ATTEMPT AND IT UNDER-DETECTED.**
    # `cart_flow_v2_id` ends in `_v2_id`, so a filter anchored on `_flow_id`
    # silently excluded the two checkout flows — the exact pair this file's
    # history is about. A test that cannot see the columns it is guarding is
    # worse than no test, because it reports green.
    on_model = {
        column.name
        for column in WhatsAppAccount.__table__.columns
        if "flow" in column.name and column.name.endswith("_id")
    }
    in_table = {attr for _, attr in flows.FLOWS}

    assert on_model - in_table == set(), "flow columns the tools cannot see"
    assert in_table - on_model == set(), "table names a column the model lacks"


def test_the_names_are_unique_and_match_repairs_vocabulary():
    """An operator who read "repaired checkout_v3" should be able to type
    `publish 1 checkout_v3`. The names are shared on purpose."""
    labels = [label for label, _ in flows.FLOWS]

    assert len(labels) == len(set(labels))
    assert flows.EVERY not in labels, "`all` must not also be a flow"
    # The vocabulary `OnboardingService.repair_flows` reports in.
    assert {"cart", "customize", "tracking", "checkout_v2", "checkout_v3", "table"} <= set(
        labels
    )
