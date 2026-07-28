# CasaFari AI (Android) — Decompilation

## What this is
The **"Casafari AI"** Android app (real-estate market intelligence / property sourcing).
It is a **Flutter** app (Dart AOT), distributed as a split-APK **XAPK** bundle.

- App title:      Casafari AI
- Package:        com.casafari.app  (developer: CASAFARI)
- Version:        1.4.0  (versionCode 1753093125), latest as of 2026-07-28
- Source:         APKPure mobile API -> data.winudf.com CDN (Google Play IP-blocked here)
- XAPK SHA-1:     d55d72d61b3d1add45a3f0f28b245b4e077cdbd7  (matched APKPure-published hash)
- base APK SHA-256: af2cfb987eab3c5ad5e804d1c2d156270f92bc67bf91d879f3316eb9e7264997
- minSdk 26 / targetSdk 35
- Framework:      Flutter (flutter_modular) + Firebase + PostHog analytics

## The important caveat about Flutter
The business logic is **AOT-compiled Dart** inside `lib/arm64-v8a/libapp.so` (10.9 MB of
native ARM64 machine code). It is NOT recoverable as readable Dart source the way a Cordova
or Java app is. HOWEVER the release build is **not symbol-obfuscated**, so the Dart snapshot
still carries the full library/class/field names and every string literal. From that we
recovered the complete file tree (215 Dart files), the full REST API surface, and all config.
Full Dart body reconstruction would need a specialised tool (Blutter / reFlutter) — not run here.

The Android `classes.dex` (4.1 MB) is only the platform embedding shim + plugins (Firebase,
geolocator, camera/barcode, notifications, share). It is R8-obfuscated (single-letter packages).
The app's own Kotlin/Java is just `com.casafari.app.MainActivity` + `R`.

## Permissions
INTERNET, ACCESS_NETWORK_STATE, ACCESS_FINE/COARSE_LOCATION, CAMERA, POST_NOTIFICATIONS,
FOREGROUND_SERVICE, WAKE_LOCK, VIBRATE, C2DM RECEIVE (FCM), AD_ID / ADSERVICES (attribution).

## Backend & config (from assets/flutter_assets/assets/config/config.json)
- prod API:       https://mobile.casafari.com
- dev API:        https://mobile-mobile.dev.application.espressoresearch.com
- PR preview env: https://pr-5655.dev.application.espressoresearch.com  (leftover in snapshot)
- environment:    prod
- reCAPTCHA (Android site key): 6LfTxN8oAAAAAESatV7zi0cV-kzFhtEhxnQzu22T
- reCAPTCHA (iOS site key):     6LcLv50qAAAAAIRzIrDLkVBvpqlNRA0BPrnzLWrK
- Analytics:      PostHog (eu.posthog.com / us.i.posthog.com)

## Firebase / Google (from res/values/strings.xml + manifest)
- project_id:            mobileapp-8f0be
- gcm/sender id:         308146327588
- google_app_id:         1:308146327588:android:5d3d821c0622ba5691c8b1
- firebase api key:      REDACTED_GOOGLE_API_KEY
- storage bucket:        mobileapp-8f0be.firebasestorage.app
- Google Sign-In client: 308146327588-22m4qb9a4i8s1mtq19pubf3d4ba60vof.apps.googleusercontent.com
- Maps geo API key:      REDACTED_GOOGLE_API_KEY
  (These are client-embedded keys, not server secrets. Firebase/Maps keys are meant to ship
   in the app; they should be locked down by API restrictions + Firebase rules server-side.)

## REST API surface (base = https://mobile.casafari.com), all under /api/v1/
Auth:      mobile/login, mobile/logout, mobile/magic-link, mobile/session/check,
           mobile/session/refresh, mobile/connect-auth-bridge, mobile/resent-confirm-email
User:      mobile/user-language, mobile/token/push-notification, mobile/enable-notifications,
           mobile/usage-limit/reset, customer, customer/
Sourcing:  mobile/properties/, mobile/listings/, mobile/locations/geo, mobile/location-typeahead,
           mobile/property-share, place-details, street-list, address-list
Alerts:    mobile/alert, mobile/alerts-list, mobile/create-alert, mobile/delete-alert
Favorites: mobile/favourites/alerts, mobile/favourites/folder, mobile/favourites/items
Valuation: mobile/valuation, mobile/valuation-smart-link,
           mobile/cadastro/info, mobile/cadastro/references-by-coordinates
Misc:      contact-us
(Full list: out/native/libapp.strings.txt, grep '/api/v1/')

## App architecture (recovered Dart tree, flutter_modular)
Feature screens (app/screens/*): sourcing(16), favorites(15), alerts(9), acm(9, = automated
comparative market analysis / valuation), customer(8, = CRM), onboarding(6), settings(5),
login(5, incl. google/apple/password + magic link), release_notes(4), qr_scanner(3), home(3).

Repositories (interface + impl per domain): acm, alerts, analytics, authentication, customer,
favorites, navigation, notification, overlay, recaptcha, sourcing, storage.
Services: http_service (Dio), firebase, local_storage, recaptcha_service, post_hog_analytics,
navigation_service, overlay_service, app_rating_service.
(Full 215-file tree: out/dart-structure/casafari_app_dart_files.txt)

## Layout
    xapk/     com.casafari.app_1.4.0_1753093125.xapk   original XAPK bundle (sha1 verified)
              extracted/  base apk + config splits + manifest.json + icon
    apk/      com.casafari.app_..._base.apk  (code/dex)   config.arm64_v8a.apk (native libs)
    out/
      jadx/            jadx output: classes.dex -> 4817 .java (R8-obfuscated glue) + resources
      apktool/         AndroidManifest.xml, res/, smali/, assets/ (incl. flutter_assets config)
      native/          config_arm64/lib/arm64-v8a/{libapp.so, libflutter.so, ...}
                       libapp.strings.txt   (28k strings from the AOT Dart snapshot)
      dart-structure/  casafari_app_dart_files.txt  (215 recovered Dart file paths)
    tools/    (uses shared tools from ~/reversing/sumup-pos-pro/tools: jadx 1.5.6, apktool 3.0.3, apkeep)

## How it was obtained (reproducible)
    curl 'https://tapi.pureapk.com/v3/get_app_his_version?hl=en&package_name=com.casafari.app' \
      -H 'User-Agent: APKPure/3.19.44 (Aegon)' -H 'Ual-Access-Businessid: projecta' \
      -H 'Ual-Access-ProjectA: {"device_info":{"os_ver":"33","abis":["arm64-v8a"]}}'
    # -> asset.url on data.winudf.com (type XAPK) -> download -> verify sha1 -> unzip splits
    # base apk: jadx --no-debug-info --show-bad-code ; apktool d
    # native:   unzip config.arm64_v8a.apk -> strings libapp.so

## Next step if full Dart decompile is wanted
Run Blutter (github.com/worawit/blutter) against libapp.so + libflutter.so — it walks the
un-obfuscated Dart snapshot and emits per-class pseudo-source + a Frida hook script. Not
installed on this box (needs a build step). Say the word and I'll set it up.
