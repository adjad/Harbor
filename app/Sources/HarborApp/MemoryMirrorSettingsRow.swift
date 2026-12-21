import SwiftUI
import AppKit

/// GET/PUT /memory/mirror (service/memory/markdown_mirror.py).
struct MemoryMirrorStatus: Decodable, Equatable {
    let enabled: Bool
    let folder: String
    let two_way: Bool
    let vault: Bool
    let warning: String
    let note: String
    let default_folder: String
    var last_sync: Double?
    var error: String?
    var forgot: Int?
    var edited: Int?
    var held: [String]?
    var skipped: [String]?
}

/// "Mirror memory to Markdown folder": off by default. Writes People.md, Projects.md,
/// Preferences.md, Commitments.md and Index.md to a folder the user picks (default
/// ~/Documents/Harbor Memory), optionally reading edits and deletions back. With
/// HarborVault on, turning it on first shows that the files are plain text outside the
/// encrypted vault, and needs an explicit yes.
struct MemoryMirrorSettingsRow: View {
    @State private var status: MemoryMirrorStatus?
    @State private var error = ""
    @State private var busy = false
    @State private var confirmPlaintext = false
    @State private var confirmOff = false
    private let client = MemoryModel()

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Toggle(isOn: Binding(get: { status?.enabled ?? false }, set: { on in turn(on) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Mirror memory to Markdown folder").font(.harbor(.body, on: .window, weight: .medium))
                    Text("Keeps a readable copy of what Harbor knows about you as Markdown files.")
                        .font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                }
            }
            .toggleStyle(.switch)
            .disabled(busy || status == nil)
            if let status {
                if status.vault {
                    Label(status.warning, systemImage: "exclamationmark.triangle.fill")
                        .font(.harbor(.caption, on: .window)).foregroundStyle(ChatTheme.danger)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 8) {
                    Text(abbreviated(status.folder)).font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                        .lineLimit(1).truncationMode(.middle).help(status.folder)
                    Spacer()
                    Button("Choose…") { choose() }.disabled(busy)
                    if status.enabled {
                        Button("Show in Finder") {
                            NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: status.folder)
                        }
                        Button("Sync now") { Task { await sync() } }.disabled(busy)
                    }
                }
                Toggle("Two-way: editing a line corrects the memory, deleting a line forgets it",
                       isOn: Binding(get: { status.two_way }, set: { on in Task { await put(["two_way": on]) } }))
                    .toggleStyle(.checkbox).font(.harbor(.caption, on: .window)).disabled(busy || !status.enabled)
                Text(status.note).font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if status.enabled, let line = lastSyncLine(status) {
                    Text(line).font(.harbor(.caption, on: .window))
                        .foregroundStyle((status.error ?? "").isEmpty ? Color.secondary : ChatTheme.danger)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if !error.isEmpty {
                Text(error).font(.harbor(.caption, on: .window)).foregroundStyle(ChatTheme.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(12)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 10))
        .task {
            while !Task.isCancelled {
                await load()
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
            }
        }
        .alert("Mirror memory as plain text?", isPresented: $confirmPlaintext) {
            Button("Mirror as plain text", role: .destructive) {
                Task { await put(["enabled": true, "acknowledge_plaintext": true]) }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(status?.warning ?? "")
        }
        .alert("Turn off the Markdown mirror?", isPresented: $confirmOff) {
            Button("Turn Off and Delete Files", role: .destructive) {
                Task { await put(["enabled": false, "remove_files": true]) }
            }
            Button("Turn Off, Keep Files") { Task { await put(["enabled": false]) } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("The files in \(abbreviated(status?.folder ?? "")) still hold your memories as plain text. Harbor stops updating them when the mirror is off, so memories you forget later stay in them.")
        }
    }

    private func turn(_ on: Bool) {
        if on, status?.vault == true {
            confirmPlaintext = true
            return
        }
        if !on {
            confirmOff = true
            return
        }
        Task {
            await put(["enabled": true])
            // The vault came on since the row last read: ask, as above.
            if status?.enabled != true {
                await load()
                if status?.vault == true { error = ""; confirmPlaintext = true }
            }
        }
    }

    private func choose() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "Use This Folder"
        panel.message = "Choose where Harbor mirrors your memory as Markdown files."
        panel.directoryURL = URL(fileURLWithPath: status?.folder ?? status?.default_folder ?? NSHomeDirectory())
            .deletingLastPathComponent()
        guard panel.runModal() == .OK, let url = panel.url else { return }
        Task { await put(["folder": url.path]) }
    }

    private func load() async {
        do {
            status = try JSONDecoder().decode(MemoryMirrorStatus.self, from: await client.request("/memory/mirror"))
            error = ""
        } catch { self.error = error.localizedDescription }
    }

    private func put(_ body: [String: Any]) async {
        busy = true
        defer { busy = false }
        await PendingConfigWrites.shared.begin()
        defer { Task { await PendingConfigWrites.shared.end() } }
        do {
            status = try JSONDecoder().decode(MemoryMirrorStatus.self,
                                              from: await client.request("/memory/mirror", method: "PUT", body: body))
            error = ""
        } catch { self.error = error.localizedDescription }
    }

    private func sync() async {
        busy = true
        defer { busy = false }
        do {
            _ = try await client.request("/memory/mirror/sync", method: "POST")
            await load()
        } catch { self.error = error.localizedDescription }
    }

    private func lastSyncLine(_ status: MemoryMirrorStatus) -> String? {
        if let problem = status.error, !problem.isEmpty { return problem }
        guard let when = status.last_sync else { return nil }
        var parts = ["Last synced \(Date(timeIntervalSince1970: when).formatted(date: .omitted, time: .shortened))"]
        if let edited = status.edited, edited > 0 { parts.append("\(edited) corrected from the files") }
        if let forgot = status.forgot, forgot > 0 { parts.append("\(forgot) forgotten from the files") }
        if let held = status.held, !held.isEmpty {
            parts.append("\(held.joined(separator: ", ")) lost most of its lines at once, so nothing was forgotten")
        }
        if let skipped = status.skipped, let first = skipped.first {
            parts.append(skipped.count == 1 ? first : "\(first) (and \(skipped.count - 1) more)")
        }
        return parts.joined(separator: " · ")
    }

    private func abbreviated(_ path: String) -> String {
        (path as NSString).abbreviatingWithTildeInPath
    }
}
