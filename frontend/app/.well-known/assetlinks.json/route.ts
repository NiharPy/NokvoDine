import { NextResponse } from "next/server";

/**
 * Digital Asset Links — what makes the rider's WhatsApp link open the app.
 *
 * ⚠️ WITHOUT THIS FILE THE ANDROID APP IS UNREACHABLE, and the failure is
 * silent. Since Android 12 an unverified app link gets **no disambiguation
 * dialog**: the link simply opens in the browser and the app is never offered.
 * A rider would install the APK, tap the link they always tap, land in Chrome,
 * and reasonably conclude the app does nothing. (Pre-Android-12 behaviour was a
 * chooser, which is why this is easy to get wrong from memory — it was, here,
 * three times.)
 *
 * ⚠️ THE FINGERPRINT IS OF THE RELEASE SIGNING CERTIFICATE, and it must match
 * the key CI signs with — `ANDROID_KEYSTORE_BASE64`, backed up in Key Vault as
 * `rider-signing-keystore-p12`. Sign with a different key and verification
 * fails exactly as if this file were absent. That is precisely what a debug
 * keystore did: a CI runner mints a fresh one per run, so no fingerprint could
 * ever be pinned.
 *
 * ⚠️ A ROUTE HANDLER RATHER THAN `public/.well-known/`. Android fetches this
 * over HTTPS and requires `application/json`; a static file under a dot-prefixed
 * directory depends on the server agreeing to serve dotted paths, and that is
 * not a thing to discover in production from a rider who cannot open a link.
 */

const STATEMENTS = [
  {
    relation: ["delegate_permission/common.handle_all_urls"],
    target: {
      namespace: "android_app",
      package_name: "org.nokvo.dine.rider",
      sha256_cert_fingerprints: ["27:41:20:68:E1:1B:74:3C:49:46:B6:97:A4:47:84:E0:10:39:2D:4E:A3:CF:09:A2:2A:06:72:17:FC:7F:9E:E8"],
    },
  },
];

export function GET() {
  return NextResponse.json(STATEMENTS, {
    headers: {
      "Content-Type": "application/json",
      // Android re-verifies on install and occasionally after. Cached, but not
      // so long that rotating a signing key takes a day to take effect.
      "Cache-Control": "public, max-age=3600",
    },
  });
}
