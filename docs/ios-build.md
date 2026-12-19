# CYBER CASH on iOS

The iPhone build reuses the Kivy app source and the single production API host
from `app_config.json`: `https://www.cybercash.space`. The iOS staging step
checks this value and packages only app runtime files. It does not package the
backend, database connection, `.env` files, or server credentials. The iOS
deployment target is iOS 13.0.

The generated iOS project uses the repository's 1024×1024
`assets/cybercash_icon.png` as its App Store and home-screen icon, with Kivy's
iOS toolchain generating the icon set.

## What is ready

- `Build CYBER CASH for iOS Simulator` builds the branded app for the iOS
  Simulator on GitHub's macOS runner and stores a `CyberCash.app` artifact.
  The unsigned artifact is for the simulator only.
- `Build CYBER CASH iOS IPA` is a manual workflow for a signed TestFlight/App
  Store IPA. It uses Apple distribution assets stored as GitHub Actions secrets
  and does not run until someone manually starts it.

A successful simulator build does not prove that iOS-specific features such as
camera/photo picking, push notifications, payment return handling, clipboard,
and updates work on physical iPhones. These need a device walkthrough before
release.

## Test on your own iPhone without paid membership

A standard iPhone does not permit installing an unsigned app. Apple requires
the app to be signed and provisioned, so signing cannot be bypassed. A free
Apple Account can be used for personal device testing through Xcode:

1. Use a Mac with Xcode and the iOS SDK installed. This repository's Windows
   workspace cannot run Xcode or sign an iPhone build.
2. On the Mac, install the Kivy iOS requirements from
   `ios/requirements-build.txt`, build `python3 kivy`, and install
   `ios/requirements-app.txt` into the iOS toolchain using the commands in
   `.github/workflows/ios-simulator.yml`.
3. Run `scripts/ios/stage_app.py`, then run `toolchain create CyberCash`
   with the staged source and `toolchain icon` with the staged brand icon.
   Open the generated `cybercash-ios/cybercash.xcodeproj` in Xcode.
4. In Xcode, sign in to your Apple Account, choose the app target, enable
   automatic signing, select your `Personal Team`, and connect your iPhone.
   If Xcode reports the bundle identifier is already used, choose a unique
   identifier and keep it fixed for future app updates.
5. Select the iPhone as the run destination and press Run. Trust the developer
   profile on the iPhone if iOS asks. Newer iOS versions may require enabling
   Developer Mode.

Personal Team provisioning is for limited testing: device profiles expire
after 7 days and must be renewed/reinstalled. This is not a way to distribute
the app to customers. See [Apple's device testing account guidance](https://developer.apple.com/help/account/basics/about-your-developer-account/).

## TestFlight and App Store distribution

For customer or TestFlight distribution, enroll the business in the Apple
Developer Program. Apple currently lists the annual membership as USD 99 (the
checkout may show local pricing). Organization enrollment may require verified
company details and a D-U-N-S number. See [Apple enrollment requirements](https://developer.apple.com/help/account/membership/program-enrollment/).

Register and confirm the bundle identifier `org.cybercash.cybercash` in the
Apple developer account. Then create an Apple Distribution certificate and an
App Store provisioning profile for that identifier. Add these four GitHub
Actions secrets to the repository or a protected release environment:

- `APPLE_TEAM_ID`
- `IOS_DISTRIBUTION_CERTIFICATE_P12_BASE64`
- `IOS_DISTRIBUTION_CERTIFICATE_PASSWORD`
- `IOS_APP_STORE_PROFILE_BASE64`

Never paste or commit certificates, private keys, profiles, or their passwords.
After the secrets are configured, manually run **Build CYBER CASH iOS IPA** from
GitHub Actions. The workflow validates the profile's team and bundle ID, signs
the archive, and uploads an IPA artifact. Upload it to App Store Connect for
TestFlight processing; the workflow does not automatically publish the app.

## Release follow-through

Before external release, finish a physical-device check of sign-in, transaction
flows, KYC media selection, Paystack return, push notifications, and all
navigation. Apple requires App Store metadata, privacy disclosures, support and
privacy pages, screenshots, and App Review approval. Financial features should
be reviewed against Apple's current App Review rules.
