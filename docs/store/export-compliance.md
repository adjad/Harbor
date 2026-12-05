# Export compliance answers

The full record is [docs/export-compliance.md](../export-compliance.md); the iPhone app's own
record is [ios/docs/export-compliance.md](../../ios/docs/export-compliance.md).

- **iPhone app:** `ITSAppUsesNonExemptEncryption` is `NO` in `ios/App/Info.plist`, so App Store
  Connect does not ask. The app uses only encryption provided by iOS (HTTPS through `URLSession`,
  Keychain) plus SHA-256 and HMAC-SHA256 for integrity and authentication. No documents, and no
  French declaration.
- **Mac app on the Mac App Store:** not built (see [mac-distribution.md](mac-distribution.md)). If it
  ever is, that build sets the key to `YES` and answers "standard encryption algorithms in addition
  to those in the operating system", because it bundles OpenSSL (inside its Python) and the engine's
  TLS. Then either leave France out of its territories or file the French declaration.
- **GitHub download:** App Store Connect is not involved.
