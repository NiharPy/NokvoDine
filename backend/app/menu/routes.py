"""The menu-import HTTP surface, written once and mounted twice.

TWO ROUTERS SHARE THESE HANDLERS. A restaurant's own console reaches them with
its tenant id derived from the session (`app/api/menu.py`); a NOKVO rep reaches
them with the restaurant id in the path, behind `require_superadmin`
(`app/api/admin.py`). The authorising question differs — "which restaurant is
this caller's?" versus "may this caller act across all of them?" — and
`app/core/admin.py` records at length why those two must never blur.

What the two families share is everything AFTER the restaurant id is known, and
that is what lives here: functions taking `rid` as a plain integer, with no
opinion about where it came from. The routers supply it, each in the only way
its own family allows. Copying these bodies into both would be six pairs of
handlers drifting apart, and the drift would be in authorisation code.

`tests/api/test_route_authz.py` walks the assembled app and fails the build if
a non-admin route ever accepts a `restaurant_id` parameter, which is what keeps
this arrangement honest rather than merely tidy.
"""

from __future__ import annotations

import logging

from fastapi import BackgroundTasks, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.menu import json_import
from app.schemas.menu_json import MenuJSONIn, MenuJSONResult
from pydantic import ValidationError
from app.menu.importer import ImportError_, MenuImporter
from app.models import Restaurant
from app.models.menu_import import ImportStatus, ItemDecision, MenuImportItem
from app.schemas.menu_import import (
    MAX_PDF_BYTES,
    BulkDecision,
    ImportItemOut,
    ImportItemUpdate,
    ImportOut,
    ImportRow,
    PublishOut,
)

log = logging.getLogger("nokvo.menu.routes")

#: Checked as well as the content type, because a browser will happily label
#: anything `application/pdf` and the header is the caller's claim.
_PDF_MAGIC = b"%PDF-"


async def _read_pdf(file: UploadFile) -> bytes:
    """The upload, capped and verified as a PDF.

    Read in chunks against the cap rather than trusting `content-length`, the
    same shape `app/core/storage.py:_read_capped` uses — a declared length is
    another thing the caller controls.
    """
    if file.content_type not in ("application/pdf", "application/octet-stream"):
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "Please upload a PDF. Photos and Word documents can't be read.",
        )

    buffer = b""
    while chunk := await file.read(64 * 1024):
        buffer += chunk
        if len(buffer) > MAX_PDF_BYTES:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"That menu is over {MAX_PDF_BYTES // (1024 * 1024)} MB. "
                "Try exporting it at a lower quality.",
            )

    if not buffer.startswith(_PDF_MAGIC):
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "That file isn't a PDF, whatever its name says.",
        )
    return buffer


async def _extract_later(import_id: int, restaurant_id: int, data: bytes) -> None:
    """Run the extraction on a session of its own.

    ITS OWN SESSION, deliberately. The request's session is closed the moment
    the response is sent, and a background task holding it would be using a
    connection that has gone home — the error arrives minutes later as a
    `MissingGreenlet` with no request to attach it to.

    Nothing raises out of here. The caller is FastAPI's background runner,
    where an exception reaches a log and nobody else; every failure is recorded
    on the row instead, which is the thing the console is polling.
    """
    async with SessionLocal() as db:
        importer = MenuImporter(db)
        record = await importer.get(import_id, restaurant_id)
        if record is None:
            return
        try:
            await importer.extract(record, data)
        except Exception:  # noqa: BLE001 - a crash must still leave a readable row
            log.exception("menu import %s: extraction crashed", import_id)


async def _owned(db: AsyncSession, import_id: int, rid: int):
    importer = MenuImporter(db)
    record = await importer.get(import_id, rid)
    if record is None:
        # 404, not 403, for a restaurant that is not the caller's. A distinct
        # 403 would confirm the id exists somewhere — the house rule for
        # cross-tenant resources, recorded in `app/core/admin.py`.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such import")
    return importer, record


async def _out(importer: MenuImporter, record) -> ImportOut:
    """The import and its proposals, assembled field by field.

    NOT `model_validate(record)`. `ImportOut.items` shares a name with the
    lazy `MenuImport.items` relationship, so `from_attributes` reaches for it
    during validation — and a lazy load outside an await is the `MissingGreenlet`
    README §41 records. Naming each field is duller and cannot do IO by accident.
    """
    return ImportOut(
        id=record.id,
        status=record.status.value,
        filename=record.filename,
        page_count=record.page_count,
        last_error=record.last_error,
        created_at=record.created_at,
        published_at=record.published_at,
        items=[
            ImportItemOut(
                id=item.id,
                category_title=item.category_title,
                name=item.name,
                description=item.description,
                price_paise=item.price_paise,
                veg=item.veg,
                spice=item.spice,
                page=item.page,
                source_text=item.source_text,
                decision=item.decision.value,
                sort_order=item.sort_order,
            )
            for item in await importer.items(record.id)
        ],
    )


# ------------------------------------------------------------------ handlers


async def create_import(
    db: AsyncSession,
    rid: int,
    file: UploadFile,
    background: BackgroundTasks,
    user_id: int | None,
) -> ImportOut:
    """Accept a menu PDF and start reading it.

    Returns as soon as the row exists. Extraction is slow — a model call per
    page — and holding the request open for it would mean a rep watching a
    spinner with a timeout at the end of it. The row carries the status; the
    console polls.
    """
    if await db.get(Restaurant, rid) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such restaurant")

    data = await _read_pdf(file)

    importer = MenuImporter(db)
    record = await importer.start(rid, file.filename or "menu.pdf", user_id)
    background.add_task(_extract_later, record.id, rid, data)
    return await _out(importer, record)


async def get_import(db: AsyncSession, rid: int, import_id: int) -> ImportOut:
    importer, record = await _owned(db, import_id, rid)
    return await _out(importer, record)


async def list_imports(db: AsyncSession, rid: int) -> list[ImportRow]:
    return [
        ImportRow.model_validate(row)
        for row in await MenuImporter(db).recent(rid)
    ]


async def update_item(
    db: AsyncSession, rid: int, import_id: int, item_id: int, body: ImportItemUpdate
) -> ImportOut:
    """Edit and/or judge one proposed dish."""
    importer, record = await _owned(db, import_id, rid)

    item = await db.get(MenuImportItem, item_id)
    # The parent check is what scopes this — an item id from another import,
    # even the caller's own, must not be editable through this path.
    if item is None or item.import_id != record.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such item")

    fields = body.model_dump(exclude_unset=True)
    decision = fields.pop("decision", None)
    await importer.decide(
        item,
        decision=ItemDecision(decision) if decision else None,
        **fields,
    )
    return await _out(importer, record)


async def decide_all(
    db: AsyncSession, rid: int, import_id: int, body: BulkDecision
) -> ImportOut:
    importer, record = await _owned(db, import_id, rid)
    await importer.decide_all(
        record.id, ItemDecision(body.decision), only_priced=body.only_priced
    )
    return await _out(importer, record)


async def publish_import(
    db: AsyncSession, rid: int, import_id: int
) -> PublishOut:
    """Turn the accepted proposals into real menu rows."""
    importer, record = await _owned(db, import_id, rid)
    try:
        categories, items = await importer.publish(record)
    except ImportError_ as exc:
        # 409, not 422: the request is well-formed and the refusal is about the
        # state of the import — nothing accepted yet, or a price still missing.
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return PublishOut(categories_created=categories, items_created=items)


async def discard_import(db: AsyncSession, rid: int, import_id: int) -> None:
    importer, record = await _owned(db, import_id, rid)
    if record.status is ImportStatus.published:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This import has already been published; deleting it would erase the "
            "record of where those dishes came from.",
        )
    await importer.discard(record)


# ------------------------------------------------------------ pasted JSON
#
# A different shape from the PDF path above, and deliberately so. That one
# stages proposals an extractor guessed and waits for somebody to tick them.
# This one has no extractor: the operator typed the JSON, so the review step
# would be the same list they just pasted. `app/menu/json_import.py` explains
# what replaces the safety the review was providing.


async def import_json(
    db: AsyncSession, rid: int, payload: object
) -> MenuJSONResult:
    """Validate a pasted menu and add what is new.

    ⚠️ BOTH SHAPES ARE ACCEPTED — a bare array and `{"items": [...]}`. Both are
    what people actually paste, usually depending on what generated it, and
    refusing one is a papercut with no upside. Normalised here so the schema and
    the importer only ever see one.
    """
    if isinstance(payload, list):
        payload = {"items": payload}

    try:
        parsed = MenuJSONIn.model_validate(payload)
    except ValidationError as exc:
        # ⚠️ THE FIRST ERROR, WITH ITS PATH, RATHER THAN PYDANTIC'S FULL DUMP.
        # A paste of forty dishes with one bad price produces a wall of nested
        # detail nobody reads; "item 12 (price): must be..." is something an
        # operator can act on without opening a JSON validator.
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, _first_problem(exc)
        ) from exc

    return await json_import.import_items(db, rid, parsed.items)


def _first_problem(exc: ValidationError) -> str:
    """One readable sentence out of a validation error."""
    errors = exc.errors()
    if not errors:  # pragma: no cover - pydantic always reports at least one
        return "That JSON could not be read."

    first = errors[0]
    location = [str(part) for part in first.get("loc", ())]
    # `('items', 12, 'price')` -> "item 13 (price)". One-based, because the
    # operator is looking at a list they can count.
    where = "that menu"
    if len(location) >= 2 and location[0] == "items":
        try:
            where = f"item {int(location[1]) + 1}"
        except ValueError:  # pragma: no cover
            pass
        if len(location) >= 3:
            where += f" ({location[2]})"

    message = first.get("msg", "is not valid")
    message = message.replace("Value error, ", "")
    total = len(errors)
    more = f" (and {total - 1} more problem{"" if total == 2 else "s"})" if total > 1 else ""
    return f"{where}: {message}{more}"
