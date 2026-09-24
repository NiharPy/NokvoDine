# NOKVO Rider — the Android shell

The part of rider tracking that cannot be done on the web.

## Why it exists

A web page cannot report location once it is backgrounded. Every mobile browser
suspends it, so a rider who taps **Start delivery**, grants the permission and
puts the phone in their pocket stops reporting — silently. Nothing errors. The
rider sees a page thanking them for sharing; the diner watches a marker frozen
at the kitchen.

Measured in production before this existed (`diagnose riders`):

| | run #1 (delivered) | run #2 (live) |
|---|---|---|
| Pings | 4 | 9 |
| Typical gap | 127 s | 0 s — a burst, then nothing |
| Worst gap | **7.0 min** | 2.6 min |
| Trip covered | 10 min | 3 min of 60+ |

A nine-minute delivery with a seven-minute hole in the middle. The screen wake
lock added to the web page raised that ceiling; it could not remove it, because
the limitation is the platform's, not ours.

## What it is

**Mostly the page that already exists.** `/r/<token>` in a WebView, plus one
thing the web cannot have: a foreground service of type `location`. That is
Android's own exchange — show the rider a permanent notification, and in return
the process is exempt from Doze and from battery optimisation. It is how every
delivery app already on their phone works.

There is no second interface. The ticket, the address, Start delivery, Mark
delivered are all the web page, already built and already maintained.

## Deliberate choices

- **No backend change.** The service POSTs to `/api/track/run/{token}/ping`,
  which already validates coordinates, drops a fix vaguer than two kilometres,
  rate-limits, and refuses anything for a run that is not under way. A rider's
  phone is not where a privacy boundary belongs, and the server has to hold that
  line for the web page regardless.
- **No new credential.** The same token from the same link, with the same
  eight-hour expiry.
- **One link, both worlds.** An App Link on `dine.nokvo.org/r/*` opens the app
  when it is installed and the browser when it is not. Nothing regresses for a
  rider who never installs it, which is what makes this safe to pilot.
- **`ACCESS_BACKGROUND_LOCATION` is absent.** It is not needed for a foreground
  service of type `location` started while the app is in front of the rider,
  and it is the hardest permission to get past Play Store review.
- **A SQLite queue behind the service.** Without somewhere to put a fix that
  failed to send, a flyover or a basement kitchen is a hole in the diner's map —
  and the holes land exactly where the rider is hardest to guess at.
- **The page stands down when the bridge is present.** Two reporters would
  double every position and halve the battery for nothing.

## Building

No local Android SDK required. The **Rider APK** workflow builds it and uploads
an installable artifact:

```
gh workflow run "Rider APK"          # or push anything under rider-android/
gh run download <run-id>             # the APK lands in nokvo-rider-apk/
```

It is built `assembleRelease` and signed with the stable key from
`ANDROID_KEYSTORE_BASE64` (backed up in Key Vault as
`rider-signing-keystore-p12`). Without that secret the build still succeeds and
falls back to debug signing — with a warning, because such a build cannot
upgrade in place and its App Links will not verify.

Locally, if you do have the SDK: `gradle assembleDebug` from this directory.

## Installing on a rider's phone

Send the APK over WhatsApp, which is how riders already receive everything else.
They will need to allow installation from that source once. No Play account and
no store review is involved.

## Not done yet

- **Not run on a physical device.** The locked-screen claim is the whole point
  of this app and it is unproven until somebody rides with it.
- ~~`assetlinks.json` is not published.~~ Published, keyed to the release
  certificate. ⚠️ The note that used to be here — that an unverified link shows
  a chooser — was wrong: **since Android 12 it shows nothing**, the link goes
  straight to the browser, and the app was unreachable.
- ~~Debug signing only.~~ Signed with a stable key from
  `ANDROID_KEYSTORE_BASE64`, backed up in Key Vault as
  `rider-signing-keystore-p12`. A CI runner mints a fresh debug keystore per
  run, so before this no two builds shared a certificate.
- **Android only.** iOS riders keep the wake-locked web page; Apple forbids
  sideloading, so an iOS build means TestFlight or the App Store.
