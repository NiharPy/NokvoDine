"""The dine-in enablement CLI. One column, and §196 is the section about that
column having had nothing able to write it — so the tool that writes it to
production gets tests, the same argument `test_fulfilment_cli.py` makes."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.dine_in.enable import set_state, status
from app.models.table import RestaurantTable, TableSitting

pytestmark = pytest.mark.asyncio


async def _table(db, restaurant, *, code="TBLK7M2P", active=True):
    row = RestaurantTable(
        restaurant_id=restaurant.id, label="7", code=code, active=active
    )
    db.add(row)
    await db.commit()
    return row


async def test_status_changes_nothing(db, restaurant, capsys):
    # ⚠️ STATED, NOT INHERITED. Dine-in defaults ON since §227, so a test
    # about the OFF state has to say so — it used to come free from the
    # column default, which is exactly the kind of unstated premise that
    # makes a suite fail for a reason unrelated to what it asserts.
    restaurant.dine_in_enabled = False
    await db.commit()

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert restaurant.name[:36] in out
    assert "dine-in off" in out
    await db.refresh(restaurant)
    assert restaurant.dine_in_enabled is False


async def test_status_names_the_deployment_gate_before_any_row(db, restaurant, capsys):
    """⚠️ THE REPORT THAT WOULD OTHERWISE SEND SOMEBODY LOOKING IN THE WRONG
    PLACE. `ordering_table_flow_enabled` defaults false, so a listing of
    columns alone would show dine-in "on" for a tenant where no scan reaches
    the Flow at all."""
    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "ordering_table_flow_enabled is FALSE" in out
    assert "whatever the column below says" in out


async def test_status_does_not_name_the_pilot_list_as_a_dine_in_gate(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ **THE REPORT THAT COULD BE READ IN FULL AND STILL NOT EXPLAIN IT.**

    `_setting_note` used to name `ordering_pilot_restaurant_ids` as dine-in's
    second gate, and in production on 2026-10-11 that list held `[1]` while the
    only tenant was 15 — so a table scan got the chat path and the one report
    built to answer "what is blocking dine-in" printed the blocker as ordinary
    configuration. §223 removed the check from `table_flow.enabled`; naming it
    here would now describe a check that does not happen, which is the worse of
    the two failures.
    """
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "ordering_table_flow_enabled is true" in out
    assert "pilot" not in out.lower(), "a gate that is no longer read"
    assert str(restaurant.id + 1000) not in out


async def test_turning_it_on_says_it_still_will_not_work(db, restaurant, capsys):
    """The write succeeds and the feature does not. Both get said."""
    # ⚠️ STATED, NOT INHERITED. Dine-in defaults ON since §227, so a test
    # about the OFF state has to say so — it used to come free from the
    # column default, which is exactly the kind of unstated premise that
    # makes a suite fail for a reason unrelated to what it asserts.
    restaurant.dine_in_enabled = False
    await db.commit()

    assert await set_state(db, restaurant.id, "on") == 0

    await db.refresh(restaurant)
    assert restaurant.dine_in_enabled is True

    out = capsys.readouterr().out
    assert "off -> on" in out
    assert "ordering_table_flow_enabled is false" in out
    assert "falls back to the ordinary greeting" in out


async def test_turning_it_on_warns_about_a_missing_phone_and_tables(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ A TABLE QR WITH NO `whatsapp_phone` OPENS A CHAT WITH NOBODY, which
    §189 made the console refuse to render — so the tool that turns the feature
    on has to say it too, or codes get printed that cannot work."""
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )
    restaurant.whatsapp_phone = None
    await db.commit()

    assert await set_state(db, restaurant.id, "on") == 0

    out = capsys.readouterr().out
    assert "No whatsapp_phone" in out
    assert "No active tables" in out


async def test_a_ready_restaurant_is_told_it_is_ready_and_in_draft(
    db, restaurant, capsys, monkeypatch
):
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_published", False
    )
    # ⚠️ **A LIST THIS RESTAURANT IS NOT IN, WHICH USED TO BE `[]`.** Empty was
    # the only value that let this test pass while the pilot list gated
    # dine-in, so the line pinned the fixture rather than the behaviour. §223
    # stopped `table_flow.enabled` reading the list, and a value that excludes
    # this tenant is what proves it.
    restaurant.whatsapp_phone = "919000000000"
    await db.commit()
    await _table(db, restaurant)

    assert await set_state(db, restaurant.id, "on") == 0

    out = capsys.readouterr().out
    assert "now opens the Flow" in out
    # ⚠️ DRAFT IS NAMED, because §44 is the difference between "it works" and
    # "it works for four people in the company".
    assert "DRAFT" in out
    assert "role on the Meta app" in out


async def test_an_inactive_table_does_not_count_as_one_to_scan(
    db, restaurant, capsys, monkeypatch
):
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )
    restaurant.whatsapp_phone = "919000000000"
    await db.commit()
    await _table(db, restaurant, active=False)

    assert await set_state(db, restaurant.id, "on") == 0

    assert "No active tables" in capsys.readouterr().out


async def test_turning_it_off_leaves_an_open_sitting_alone(db, restaurant, capsys):
    """⚠️ §190 SETTLED THIS: turning the capability off must not strand a paid
    round, so an open sitting runs to its close. It is the next SCAN that
    stops."""
    restaurant.dine_in_enabled = True
    await db.commit()
    table = await _table(db, restaurant)
    sitting = TableSitting(restaurant_id=restaurant.id, table_id=table.id)
    db.add(sitting)
    await db.commit()

    assert await set_state(db, restaurant.id, "off") == 0

    await db.refresh(restaurant)
    assert restaurant.dine_in_enabled is False

    await db.refresh(sitting)
    assert sitting.closed_at is None, "closing sittings is the staff's action"

    out = capsys.readouterr().out
    assert "1 sitting(s) still open" in out
    assert "run to their close" in out


async def test_a_misspelt_state_is_refused_rather_than_written(
    db, restaurant, capsys
):
    """⚠️ THE WHOLE REASON THIS IS A CLI AND NOT AN UPDATE. `"0"`, `"true"` and
    `"no"` all read as plausible in a form field, and a tool that guesses
    between them guesses wrong on a production row eventually."""
    # ⚠️ STATED, NOT INHERITED. Dine-in defaults ON since §227, so a test
    # about the OFF state has to say so — it used to come free from the
    # column default, which is exactly the kind of unstated premise that
    # makes a suite fail for a reason unrelated to what it asserts.
    restaurant.dine_in_enabled = False
    await db.commit()

    for value in ("true", "1", "yes", "enabled", ""):
        assert await set_state(db, restaurant.id, value) == 1

    await db.refresh(restaurant)
    assert restaurant.dine_in_enabled is False


async def test_an_unknown_restaurant_is_refused(db, restaurant):
    assert await set_state(db, 9999, "on") == 1


async def test_setting_what_is_already_set_still_reports_the_gaps(
    db, restaurant, capsys
):
    """"Already on" is the most likely thing to be typed by somebody wondering
    why dine-in is not working, so it must not answer with only "nothing to
    do"."""
    restaurant.dine_in_enabled = True
    await db.commit()

    assert await set_state(db, restaurant.id, "on") == 0

    out = capsys.readouterr().out
    assert "Nothing to do" in out
    assert "ordering_table_flow_enabled is false" in out


async def test_status_lists_blockers_even_when_dine_in_is_off(
    db, restaurant, capsys
):
    """⚠️ **THE FIRST VERSION OF `status` GOT THIS BACKWARDS AND THIS TEST IS
    WHY IT CHANGED.** It showed blockers only when the column was already true,
    reasoning that a restaurant not doing dine-in is not "missing" a phone
    number. The command is read to find out what is blocking *before* the switch
    is thrown, so suppressing the answer until after inverts its purpose.
    """
    # ⚠️ STATED, NOT INHERITED. Dine-in defaults ON since §227, so a test
    # about the OFF state has to say so — it used to come free from the
    # column default, which is exactly the kind of unstated premise that
    # makes a suite fail for a reason unrelated to what it asserts.
    restaurant.dine_in_enabled = False
    await db.commit()

    assert restaurant.dine_in_enabled is False
    assert restaurant.whatsapp_phone is None

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "would block" in out
    assert "no whatsapp_phone" in out
    assert "no active tables" in out


async def test_status_marks_an_enabled_restaurant_louder_than_a_disabled_one(
    db, restaurant, capsys
):
    """The original worry was real — warnings against every uninterested
    restaurant would bury the row that matters — and it is answered by saying
    it differently, not by not saying it. `⚠️` means on and broken; a
    parenthetical means it would not work if turned on."""
    # ⚠️ STATED, NOT INHERITED. Dine-in defaults ON since §227, so a test
    # about the OFF state has to say so — it used to come free from the
    # column default, which is exactly the kind of unstated premise that
    # makes a suite fail for a reason unrelated to what it asserts.
    restaurant.dine_in_enabled = False
    await db.commit()

    assert await status(db) == 0
    off = capsys.readouterr().out
    assert "would block" in off
    assert "⚠️ no whatsapp_phone" not in off

    restaurant.dine_in_enabled = True
    await db.commit()

    assert await status(db) == 0
    on = capsys.readouterr().out
    assert "⚠️" in on
    assert "would block" not in on


async def test_status_states_the_phone_rather_than_implying_it(
    db, restaurant, capsys
):
    """⚠️ **READING "NO WARNING" AS "IT IS SET" REQUIRES KNOWING EVERY WARNING
    THIS COMMAND CAN EMIT.** §197 recorded concluding that `whatsapp_phone` was
    set from a line that did not appear — a correct conclusion reached
    unreliably. The state is now printed either way."""
    assert await status(db) == 0
    assert "phone MISSING" in capsys.readouterr().out

    restaurant.whatsapp_phone = "919000000000"
    await db.commit()

    assert await status(db) == 0
    out = capsys.readouterr().out
    assert "phone set" in out
    assert "phone MISSING" not in out


async def test_enabling_names_what_is_already_in_place(
    db, restaurant, capsys, monkeypatch
):
    """The same defect in `set`: three conditional warnings, and the reader
    works out what passed from which one is absent."""
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )
    restaurant.whatsapp_phone = "919000000000"
    await db.commit()

    assert await set_state(db, restaurant.id, "on") == 0

    out = capsys.readouterr().out
    assert "No active tables" in out
    assert "Already in place:" in out
    assert "ordering_table_flow_enabled" in out
    assert "whatsapp_phone" in out


async def test_a_ready_restaurant_is_not_told_what_is_already_in_place(
    db, restaurant, capsys, monkeypatch
):
    """Nothing is blocking, so the list would be noise — the positive line
    about what a scan now does says it better."""
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )
    restaurant.whatsapp_phone = "919000000000"
    await db.commit()
    await _table(db, restaurant)

    assert await set_state(db, restaurant.id, "on") == 0

    out = capsys.readouterr().out
    assert "now opens the Flow" in out
    assert "Already in place:" not in out


async def _dish(db, restaurant, *, slug, photo=None, thumb=None, available=True):
    """One available dish in one category, the shape `table_flow.dishes()` reads."""
    from app.models.menu import MenuCategory, MenuItem

    category = (
        await db.execute(
            select(MenuCategory).where(MenuCategory.restaurant_id == restaurant.id)
        )
    ).scalars().first()
    if category is None:
        category = MenuCategory(
            restaurant_id=restaurant.id, slug="mains", title="Mains"
        )
        db.add(category)
        await db.commit()
        await db.refresh(category)

    item = MenuItem(
        category_id=category.id,
        restaurant_id=restaurant.id,
        slug=slug,
        name=slug.replace("-", " ").title(),
        price_paise=32000,
        available=available,
        image_url=photo,
        image_thumb_b64=thumb,
    )
    db.add(item)
    await db.commit()
    return item


async def test_status_says_a_menu_with_no_photos_is_text_only(
    db, restaurant, capsys
):
    """⚠️ **"IT WORKS BUT THERE ARE NO PICTURES" WAS RAISED AS A BUG AND NO
    REPORT COULD ANSWER IT.** `app/menu/thumbnails.py` prints "0 built, 0 still
    without a thumbnail" both when no dish has a photograph and when every
    photographed dish already has one — opposite situations, opposite fixes.
    """
    await _dish(db, restaurant, slug="biryani")

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "0/1 photographed" in out
    assert "text-only" in out


async def test_a_missing_photo_is_not_reported_as_blocking(db, restaurant, capsys):
    """⚠️ **THE ONE LABEL THIS REPORT MUST NOT GET WRONG.** A menu of bare
    titles orders food perfectly well — `menu_data` omits the key rather than
    sending a broken image — so a missing photograph must never be filed under
    "would block"."""
    restaurant.whatsapp_phone = "919000000000"
    await db.commit()
    await _table(db, restaurant)
    await _dish(db, restaurant, slug="biryani")

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "text-only" in out
    assert "would block" not in out
    assert "⚠️" not in out


async def test_status_distinguishes_a_photo_without_a_thumbnail(
    db, restaurant, capsys
):
    """The other half of the ambiguity: a dish photographed but never
    thumbnailed is a `Repair / thumbnails` away, and that is a different
    instruction from "go and take photographs"."""
    await _dish(db, restaurant, slug="biryani", photo="https://example.test/b.jpg")

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "1/1 photographed" in out
    assert "1 photo(s) without a thumbnail" in out
    assert "Repair / thumbnails" in out
    assert "text-only" not in out


async def test_a_photographed_and_thumbnailed_menu_says_nothing(
    db, restaurant, capsys
):
    restaurant.whatsapp_phone = "919000000000"
    await db.commit()
    await _table(db, restaurant)
    await _dish(
        db, restaurant, slug="biryani",
        photo="https://example.test/b.jpg", thumb="QUJD",
    )

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "1/1 photographed" in out
    assert "text-only" not in out
    assert "thumbnail" not in out
    assert "would block" not in out


async def test_an_unavailable_dish_is_not_counted(db, restaurant, capsys):
    """⚠️ THE SAME PREDICATE `table_flow.dishes()` USES. Counting a dish the
    menu screen never shows would report a photograph gap that no diner can
    see, or hide one they can."""
    await _dish(
        db, restaurant, slug="off-menu", available=False,
        photo="https://example.test/b.jpg",
    )

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "no available dishes" in out
    assert "thumbnail" not in out


async def test_status_states_the_proportion_photographed_not_just_the_extremes(
    db, restaurant, capsys
):
    """⚠️ **THE THIRD TIME THIS FILE REPORTED BY EXCEPTION.** The first version
    flagged "none photographed" and "photographed but no thumbnail", and said
    nothing in between — so one photograph on a menu of three produced the same
    silent row as three of three, and the only way to tell them apart was to
    know which line would have appeared. §198 was the phone, §199 the
    thumbnails; this is the proportion. State it.
    """
    restaurant.whatsapp_phone = "919000000000"
    await db.commit()
    await _table(db, restaurant)
    await _dish(
        db, restaurant, slug="biryani",
        photo="https://example.test/b.jpg", thumb="QUJD",
    )
    await _dish(db, restaurant, slug="kebab")
    await _dish(db, restaurant, slug="naan")

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "1/3 photographed" in out
    # Not "text-only" — one dish does carry a picture — and not a thumbnail
    # warning either, since the photographed one has its thumbnail.
    assert "text-only" not in out
    assert "thumbnail" not in out
    # And still not a blocker: two unphotographed dishes sell food.
    assert "would block" not in out
    assert "⚠️" not in out


# ------------------------------------------- the default, since §227


async def test_a_new_restaurant_takes_table_orders_without_an_engineer(db):
    """⚠️ **§196's OWN COMPLAINT, ONE LEVEL UP.**

    §196 added `restaurants.dine_in_enabled`, found that nothing wrote it, and
    wrote: "a capability column with no mechanism to set it is a feature that
    cannot be turned on". The mechanism it built is `app.dine_in.enable set` — a
    terminal command, now behind a GitHub workflow. Onboarding does not write
    this column, the console has no field for it, and no API PATCHes it. So the
    mechanism existed and an ENGINEER was it: every restaurant onboarded arrived
    with table ordering off and stayed off until somebody remembered.

    Every restaurant gets every feature, so the default is yes. A kitchen that
    does not do table service has no tables, and `_seat_from_scan` requires an
    active table row matching the scanned code — so this grants nothing to a
    restaurant that cannot use it.
    """
    from app.models.restaurant import Restaurant

    fresh = Restaurant(name="Opened This Morning", slug="opened-this-morning")
    db.add(fresh)
    await db.commit()
    await db.refresh(fresh)

    assert fresh.dine_in_enabled is True, (
        "a newly onboarded restaurant cannot take table orders until an "
        "engineer dispatches a workflow"
    )


async def test_turning_it_off_is_still_possible(db, restaurant, capsys):
    """⚠️ DEFAULTING ON IS NOT THE SAME AS REMOVING THE SWITCH. A kitchen that
    HAS tables and wants to stop table service for a while is a real thing, and
    the console reads this column to decide whether to show the dine-in fee
    copy at all."""
    assert restaurant.dine_in_enabled is True

    assert await set_state(db, restaurant.id, "off") == 0
    await db.refresh(restaurant)

    assert restaurant.dine_in_enabled is False


# ----------------------------------------- the running tab, per kitchen (§230)


async def test_the_running_tab_is_a_per_restaurant_term(db, restaurant):
    """⚠️ **A COMMERCIAL TERM IN A DEPLOYMENT-WIDE BOOLEAN UNTIL §230.**

    `DINE_IN_RUNNING_TAB` decided what a diner is told after every round,
    whether §209's round confirmation and "Order more" button were reachable at
    all, and whether a dine-in order was born `new` or `pending_payment` — which
    is whether the kitchen can see it. Two kitchens cannot both be right about
    one switch, so the moment there were two tenants one of them was wrong about
    how it gets paid.

    Defaults true: §205's behaviour, and the value production was already set
    to, so the migration changes nobody's terms.
    """
    from app.models.restaurant import Restaurant

    assert restaurant.dine_in_running_tab is True

    other = Restaurant(name="Charges Per Round", slug="charges-per-round")
    other.dine_in_running_tab = False
    db.add(other)
    await db.commit()
    await db.refresh(other)

    assert other.dine_in_running_tab is False
    await db.refresh(restaurant)
    assert restaurant.dine_in_running_tab is True, (
        "one kitchen's terms must not move another's"
    )


async def test_status_says_how_each_kitchen_charges(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ **IT USED TO BE ONE SENTENCE IN THE HEADER, AND THAT IS NOW A LIE.**

    `_setting_note` stated the tab once at the top because it was deployment
    configuration. Per restaurant, a single sentence would be the mistake the
    pilot list made — describing a per-tenant fact as a deployment fact — so
    each row says which it is.
    """
    from app.models.restaurant import Restaurant

    # The header returns early — and says so — when the deployment switch is
    # off, which is the test default. The money line sits past that.
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )
    other = Restaurant(name="Charges Per Round", slug="charges-per-round")
    other.dine_in_running_tab = False
    db.add(other)
    await db.commit()

    assert await status(db) == 0
    out = capsys.readouterr().out

    assert "per restaurant" in out, "the header must stop claiming one answer"
    tab_row = next(l for l in out.splitlines() if restaurant.name[:20] in l)
    round_row = next(l for l in out.splitlines() if "Charges Per Round" in l)
    assert "tab" in tab_row
    assert "per round" in round_row


async def test_status_names_the_payment_switch_whatever_the_flow_switch_says(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ **ON BOTH BRANCHES OF `_setting_note`, WHICH IS WHY THIS ASSERTS
    TWICE.** `ordering_table_flow_enabled` false returns early — but a scan
    then falls back to §190's chat path, where a sitting still opens and rounds
    are still placed, so the money answer is unchanged. Dropping the paragraph
    on the early return would hide it in exactly the configuration somebody is
    most likely to be reading this report under.
    """
    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", False
    )
    monkeypatch.setattr(
        "app.dine_in.enable.settings.diner_payments_enabled", True
    )

    assert await status(db) == 0
    assert "DINER_PAYMENTS_ENABLED is true" in capsys.readouterr().out

    monkeypatch.setattr(
        "app.dine_in.enable.settings.ordering_table_flow_enabled", True
    )

    assert await status(db) == 0
    assert "DINER_PAYMENTS_ENABLED is true" in capsys.readouterr().out


async def test_status_says_a_tab_is_billed_once_rather_than_per_round(
    db, restaurant, capsys
):
    """The `tab` on a row is a word, and the word is the whole answer to "does
    dine-in send a payment link after each round". Said in full once, in the
    header, rather than left to be inferred from a three-letter column."""
    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "billed ONCE, when staff settle the table" in out
    assert "app/dine_in/settle.py" in out


async def test_a_per_round_kitchen_with_payments_off_is_flagged_on_its_row(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ **THE ONE COMBINATION THAT READS AS CONFIGURED AND SENDS NOTHING.**
    §230 made `dine_in_running_tab` a column, so a kitchen can be set to charge
    per round while `diner_payments_enabled` is false — and then every round is
    born `new`, the kitchen cooks it, and no diner is ever asked for money. The
    row said `per round` and nothing contradicted it.
    """
    monkeypatch.setattr(
        "app.dine_in.enable.settings.diner_payments_enabled", False
    )
    restaurant.dine_in_running_tab = False
    await db.commit()

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "per round" in out
    assert "NO LINK is sent" in out


async def test_a_tab_kitchen_is_not_flagged_for_the_payment_switch(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ AND THE FLAG MUST NOT FIRE ON A `tab` ROW, WHICH IS THE COMMON CASE.
    A tab ignores the switch by design — the money is collected at settle — so
    a warning there would be noise on every row of the report, and a report
    that warns about every row is one nobody reads.
    """
    monkeypatch.setattr(
        "app.dine_in.enable.settings.diner_payments_enabled", False
    )
    assert restaurant.dine_in_running_tab is True, "the default, stated"

    assert await status(db) == 0

    assert "NO LINK is sent" not in capsys.readouterr().out
