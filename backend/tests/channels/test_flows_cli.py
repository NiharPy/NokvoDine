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

from types import SimpleNamespace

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


async def test_the_inventory_never_calls_a_flow_we_send_superseded():
    """⚠️ **THE FOURTH DRIFT OF THE SAME LIST, IN THE REPORT BUILT TO BE
    BELIEVED (§223).**

    `app/diagnose.py:_flow_inventory` retyped the flow columns instead of
    reading `FLOWS`, and omitted `table_flow_id`. So a WABA listing printed the
    dine-in form we actively send as "(superseded; still tappable in old
    chats)" — and that line was read during the 2026-10-11 diagnosis of
    restaurant 15, where it said the exact opposite of the truth: the column was
    set and the object was live.

    The three earlier drifts of this list were costly because the id was
    stored, so nothing looked wrong. This one was worse: the instrument
    asserted that nothing was wrong.
    """
    import app.diagnose as diagnose

    held = {attr: f"id-{i}" for i, (_, attr) in enumerate(flows.FLOWS, 1)}
    account = SimpleNamespace(waba_id="waba-1", **held)

    class _Listing:
        async def get(self, url, **kwargs):
            # §235: the inventory checks the status code now, so a fake that
            # answers only `json()` is no longer a faithful Graph response.
            return SimpleNamespace(
                status_code=200,
                text="",
                json=lambda: {
                    "data": [
                        {"id": flow_id, "name": attr, "status": "PUBLISHED"}
                        for attr, flow_id in held.items()
                    ]
                },
            )

    # Captured through the module's own printing, which is what an operator
    # reads — asserting on `ours` directly would pass against the retyped list.
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        await diagnose._flow_inventory(_Listing(), "v23.0", "tok", account)
    printed = buffer.getvalue().splitlines()

    assert "superseded" not in buffer.getvalue(), (
        "a flow whose id we hold was reported as one we no longer send"
    )
    for _, attr in flows.FLOWS:
        assert any(f"<- {attr}" in line for line in printed), (
            f"{attr} is held on the account and the inventory did not say so"
        )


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


# ------------------------------------------------------------------ the probe
#
# §202 shipped a drill-down a diner cannot walk back up, on the strength of
# §191's assertion that Meta refuses a cycle among screens — an assertion whose
# two cited refusals are about same-screen navigation and about entry screens,
# neither of which is a cycle. `probe` is how that stops being an assertion.


def test_the_probe_asks_exactly_the_unproven_question():
    """⚠️ A PROBE THAT FAILS FOR AN UNRELATED REASON ANSWERS THE WRONG QUESTION.

    Two properties make this flow a measurement rather than a guess: it has
    exactly one root, so §119's entry-screen rule cannot be what refuses it, and
    it contains a cycle among the screens that are NOT that root, which is the
    thing nobody here has established.
    """
    definition = flows._probe_json()  # noqa: SLF001 — the shape IS the test
    model = definition["routing_model"]

    reachable = {target for targets in model.values() for target in targets}
    roots = [name for name in model if name not in reachable]
    assert roots == ["SECTIONS"], "one root, or §119 is what gets measured"

    # The cycle, named rather than implied: ITEMS -> CART -> SECTIONS_AGAIN ->
    # ITEMS. Walk it, so a future edit cannot quietly flatten the probe into a
    # chain that proves nothing.
    seen: list[str] = []
    node = "ITEMS"
    for _ in range(len(model) + 1):
        seen.append(node)
        node = model[node][0]
        if node == "ITEMS":
            break
    assert node == "ITEMS", "the probe must contain a cycle"
    assert seen == ["ITEMS", "CART", "SECTIONS_AGAIN"]


def test_every_probe_screen_is_connected_and_declared():
    """Meta refuses an orphan ("All screens should be connected") and refuses a
    screen the layout reaches but the model omits. Either would refuse the probe
    for a reason that is not the question."""
    definition = flows._probe_json()  # noqa: SLF001
    model = definition["routing_model"]
    declared = {screen["id"] for screen in definition["screens"]}

    assert declared == set(model)
    for name, targets in model.items():
        for target in targets:
            assert target in declared, f"{name} -> {target} is not a screen"

    terminal = [s["id"] for s in definition["screens"] if s.get("terminal")]
    assert terminal == ["DONE"], "one way out, and the model's only dead end"
    assert model["DONE"] == []


def test_the_probe_stores_nothing_it_could_be_mistaken_for():
    """⚠️ ITS NAME IS NOT ONE `publish` OR `repair` WILL EVER ACT ON.

    `FLOWS` is the vocabulary both of those read, and a probe appearing in it
    would make a throwaway object publishable — irreversibly, by somebody typing
    a plausible word.
    """
    assert flows.PROBE_NAME not in [label for label, _ in flows.FLOWS]
    assert "probe" not in [label for label, _ in flows.FLOWS]


# ------------------------------------------------- status, over every account


async def test_status_reports_every_account_and_not_only_the_first(
    db, restaurant, other_restaurant, make_account, monkeypatch, capsys
):
    """⚠️ **THE REPORT USED TO DIE ON THE FIRST ROW, AND THE ID BEING SET IS
    WHAT MADE THAT INVISIBLE.**

    `_status` ends each account with a note about why the tracker could not
    provision, and it called `_tracking_endpoint()` with no argument — true when
    the line was written, false since the endpoint became one per WABA. So the
    command raised `TypeError` after printing the FIRST restaurant and printed
    nothing for any other, which is the §68 shape in the tool built to make §68
    answerable: `flows status` is what somebody runs to find out why a tenant is
    not getting flows, and on a deployment with more than one tenant it answered
    for one of them and then crashed.

    Measured against production on 2026-10-11 while diagnosing why a table scan
    sent no Flow: restaurant 15 printed, then the traceback.

    ⚠️ TWO ACCOUNTS, BECAUSE ONE CANNOT CATCH IT. The first row is printed
    before the crash, so a single-account test passes against the bug.
    """
    first = await make_account(restaurant)
    second = await make_account(other_restaurant)
    # One has no tracker, so the note that crashed is actually reached; the
    # other has one, so the branch that skips it is exercised too.
    first.tracking_flow_id = None
    second.tracking_flow_id = "tracking-1"
    await db.commit()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _session():
        yield db

    monkeypatch.setattr(flows, "SessionLocal", _session)
    # ⚠️ NO GRAPH CALL. `_meta_status` asks Meta for each stored flow's status;
    # what this test is about is the loop around it.
    monkeypatch.setattr(flows, "_meta_status", lambda account: _none())

    assert await flows._status() == 0

    out = capsys.readouterr().out
    assert f"restaurant {restaurant.id}" in out
    assert f"restaurant {other_restaurant.id}" in out, (
        "the second account was never printed — the report died on the first"
    )


async def _none() -> dict[str, str]:
    """`_meta_status`'s answer when it cannot ask. Awaited, so it is a coroutine."""
    return {}


async def test_a_refused_read_is_reported_rather_than_printed_as_nothing():
    """⚠️ **`.json() or {}` READ A GRAPH ERROR AS AN EMPTY FLOW (§235).**

    `diagnose flow-published` never checked the status code, so a refused
    request printed `name None`, `status None` and "Meta lists no FLOW_JSON
    asset for this flow" — a report that reads as a broken flow and means "I
    could not read it". Measured on restaurant 17: those lines appeared minutes
    after `flows-status` had read the same flows as PUBLISHED.

    ⚠️ **AND §230's INVERSE WARNING THEN FIRED ON THE ABSENCE**, announcing that
    an endpoint-backed flow had no endpoint registered — about a flow whose
    endpoint Meta had just health-checked in order to publish it. An instrument
    that cannot tell "absent" from "unreadable" invents faults, which is worse
    than one that stays quiet.
    """
    import app.diagnose as diagnose

    class _Refused:
        status_code = 400
        text = '{"error":{"message":"Unsupported get request","code":100}}'

        def json(self):
            return {"error": {"message": "Unsupported get request"}}

    class _Http:
        async def get(self, url, **kwargs):
            return _Refused()

    import contextlib
    import io

    from app.chat import table_flow

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        await diagnose._diff_one_flow(
            _Http(), "v23.0", "tok", "table", "999", table_flow,
            "https://dine.example/api/webhooks/flows/tok", __import__("json"),
        )
    out = buffer.getvalue()

    assert "Meta refused the read" in out, "a failed read must say so"
    assert "HTTP 400" in out
    assert "Unsupported get request" in out, "Meta's own words, not a guess"
    assert "name        None" not in out, "it must not report a flow it never read"
    assert "has none registered" not in out, (
        "§230's warning must not fire on a read that failed"
    )
