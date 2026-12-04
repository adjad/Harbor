import Foundation

/// SLOT for the WhatsApp builder: reads WhatsApp's own store on this Mac (it
/// needs Full Disk Access, like MessagesReader) and posts what it finds to
/// `POST /platforms/whatsapp/sync` as
/// `{"records": [ChatMessage...], "channels": [Channel...], "diagnostics": {...}}`
/// (service/platforms/api.py, docs/platforms.md). The service keeps only the chats
/// picked in Settings › Apps and answers `{"connected": false}` until WhatsApp is
/// turned on there, so a reader may post freely.
///
/// AppDelegate.startNativeSourceReaders creates and starts it once at launch, and
/// `sync_assistant_sources_now` with "whatsapp" calls `sync()`. Until the builder
/// fills it in, it reads nothing and posts nothing.
final class WhatsAppReader {
    func start() {}

    func sync() {}
}
