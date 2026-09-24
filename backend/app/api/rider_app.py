"""Where a rider gets the Android app.

⚠️ A REDIRECT, BECAUSE WHATSAPP CANNOT CARRY THE FILE. The Cloud API's document
type list is closed — txt, doc/docx, xls/xlsx, ppt/pptx, pdf — and
`application/vnd.android.package-archive` is not on it. The consumer WhatsApp
app will happily forward an APK; the Business API will not send one. So the
invite carries a link and this is what the link opens.

⚠️ AND A REDIRECT RATHER THAN A HARD-CODED URL IN THE TEMPLATE, which is the
part that matters later. A WhatsApp template's button URL is fixed at approval
time and changing it is another review cycle. Pointing it at this endpoint means
the bucket, the region, the object key and the CDN host can all change without
asking Meta's permission again.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import RedirectResponse

from app.core import storage
from app.core.config import settings

log = logging.getLogger("nokvo.api.rider_app")

router = APIRouter(prefix="/api/rider", tags=["rider-app"])

#: Where CI puts the build. A STABLE key overwritten on every release, so the
#: link in a rider's chat from three months ago still fetches today's app.
#: `.github/workflows/rider-apk.yml` writes it, alongside a `-<sha>` copy kept
#: for rollback.
APK_BLOB = "rider/nokvo-rider.apk"


@router.get("/app")
async def download_app() -> RedirectResponse:
    """Send the rider to the current APK.

    404 rather than a broken redirect when storage is unconfigured: a rider who
    taps a download button and lands on a 404 has learned something true, where
    one who lands on a malformed URL has learned that the app is broken.
    """
    if not (settings.spaces_bucket and settings.spaces_region):
        log.warning("rider app requested, but Spaces is not configured")
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "The rider app is not published yet."
        )

    # 302, not 301. A permanent redirect is cached by the handset forever, and
    # the whole point of this endpoint is that where the file lives can change.
    return RedirectResponse(storage.public_url(APK_BLOB), status_code=302)
