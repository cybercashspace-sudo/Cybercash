# CYBER CASH on iOS

Android and iOS use the same Kivy screens, the same `app_config.json`, and the
same live backend at `https://www.cybercash.space`. The iOS workflow validates
that endpoint before staging the app. It does not package the backend, database
credentials, `.env` files, or Android's `pyjnius` dependency.

## Build validation

The `Build CYBER CASH for iOS Simulator` GitHub Actions workflow runs on the
macOS hosted runner because Apple's Xcode and iOS SDK are macOS-only. It builds
the app for the iOS Simulator and uploads a `CyberCash.app` artifact. This
artifact is for simulator validation; it cannot be installed on a physical
iPhone or submitted to the App Store.

The workflow uses the official Kivy iOS toolchain. Its requirements are listed
in `ios/requirements-build.txt` and `ios/requirements-app.txt`. It stages only
the runtime app files so secrets, server code, local database files, and tests
are left out of the mobile package.

## What is needed for iPhone/TestFlight/App Store delivery

1. An Apple Developer account. A free Apple account is enough for local Xcode
   device testing. TestFlight and App Store distribution require Apple Developer
   Program membership (currently USD 99 per year, subject to local pricing).
2. A Mac running an Xcode version compatible with the current iOS SDK, or a
   GitHub macOS runner, for signing and device testing.
3. The app's registered bundle identifier. The current Android identity is
   `org.cybercash.cybercash`; confirm that this identifier is available and
   register it for the Apple team before signing.
4. An Apple Distribution certificate and matching App Store provisioning
   profile for TestFlight/App Store distribution. For direct device testing,
   use an Apple Development certificate and a profile containing the test
   devices.
5. App Store Connect app record, privacy disclosures, support/privacy URLs,
   screenshots, and review submission. Financial-service features and payment
   flows must also be reviewed against Apple's current App Review rules.

Do not paste certificates, private keys, or passwords into chat or commit them
to the repository. If we add automated signed IPA builds, store signing assets
only as encrypted GitHub Actions secrets and use a protected environment for
release jobs.

## Platform features to finish before release

The shared app is Kivy, but a successful simulator compile does not prove every
Android service works on iOS. Android Java integrations (notifications, app
version lookup, Android intent launching, and Android permission requests) are
guarded behind platform checks and need iOS-native counterparts where the
product requires them. Push notifications need an Apple Push Notification
service setup and an iOS device-token registration path. KYC camera/library
selection, Paystack return handling, clipboard behavior, and app updates should
be verified on physical iPhones before release. None of these should introduce
a second backend URL or database.
