import SwiftUI

struct SettingsView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        @Bindable var model = model
        NavigationStack {
            Form {
                Section {
                    Picker("Harbor runs on", selection: Binding(get: { model.engine }, set: { model.select($0) })) {
                        ForEach(EngineKind.allCases) { Label($0.title, systemImage: $0.symbol).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    Text(model.engine.privacyLine(cloud: model.cloudSettings)).font(.footnote).foregroundStyle(.secondary)
                } header: { Text("Where Harbor runs") } footer: {
                    Text(chatSavingFooter)
                }

                Section {
                    NavigationLink { MacSettingsView() } label: {
                        row("Mac", symbol: "laptopcomputer", detail: macDetail)
                    }
                    NavigationLink { CloudSettingsView() } label: {
                        row("Cloud", symbol: "cloud", detail: model.hasCloudKey ? model.cloudSettings.provider.title : "Not set up")
                    }
                    NavigationLink { OnDeviceSettingsView() } label: {
                        row("iPhone", symbol: "iphone", detail: onDeviceDetail)
                    }
                } header: { Text("Engines") }

                ApprovalNotificationsSection()

                Section {
                    LabeledContent("Version", value: HarborLinks.versionText)
                    Link("Privacy policy", destination: HarborLinks.privacy)
                    Link("Terms of use", destination: HarborLinks.terms)
                    Link("Get help", destination: HarborLinks.support)
                    Link("Report a problem", destination: HarborLinks.reportProblem)
                    NavigationLink("Acknowledgements") { AcknowledgementsView() }
                } header: { Text("About") } footer: {
                    Text("Links open in your browser. Harbor never sends a report on its own; you choose what to write.")
                }
            }
            .navigationTitle("Settings")
            .toolbar { ToolbarItem(placement: .topBarTrailing) { Button("Done") { dismiss() } } }
        }
        .cloudConsentDialog()
    }

    private func row(_ title: String, symbol: String, detail: String) -> some View {
        HStack {
            Label(title, systemImage: symbol)
            Spacer()
            Text(detail).foregroundStyle(.secondary).lineLimit(1)
        }
    }

    /// Where chats are kept, saying only what this install can stand behind.
    private var chatSavingFooter: String {
        let mac = "Mac-mode chats are also kept by Harbor on your Mac."
        switch model.chatSaving {
        case .savedOutOfBackups:
            return "Chats are saved on this iPhone and left out of iCloud and computer backups. \(mac) Swipe a chat in Chats to delete it from this iPhone."
        case .saved:
            return "Chats are saved on this iPhone. \(mac) Swipe a chat in Chats to delete it from this iPhone."
        case .off:
            return "Harbor couldn't set up chat saving on this iPhone, so chats here are gone when Harbor closes. Mac-mode chats are kept by Harbor on your Mac."
        }
    }

    private var macDetail: String {
        switch model.macStatus {
        case .notPaired: "Not paired"
        case .checking: "Checking…"
        case .connected(let name): name
        case .backendDown: "Harbor not running"
        case .problem: "Can't connect"
        }
    }

    private var onDeviceDetail: String {
        if !OnDeviceModel.isSupportedHere { return "Unavailable here" }
        switch model.onDevice.state {
        case .preparing, .downloading, .verifying: return "Downloading…"
        default:
            // A failed download or copy leaves the model already here in use.
            guard model.onDevice.active != nil else { return "Not installed" }
            return "\(model.onDevice.activeKind?.shortName ?? "Model") ready"
        }
    }
}

// MARK: Mac

struct MacSettingsView: View {
    @Environment(AppModel.self) private var model
    @State private var link = ""
    @State private var linkError: String?
    @State private var showScanner = false
    @State private var confirmUnpair = false

    var body: some View {
        @Bindable var model = model
        Form {
            if let pairing = model.pairing {
                Section("Paired Mac") {
                    LabeledContent("Mac", value: pairing.macName)
                    LabeledContent("Connection", value: pairing.transportSummary)
                    LabeledContent("Address", value: pairing.lanIP ?? pairing.lanHost ?? pairing.host ?? pairing.ip ?? "–")
                    LabeledContent("Status") { statusView }
                    Button("Check connection") { Task { await model.refreshMac() } }
                    Button("Unpair this iPhone", role: .destructive) { confirmUnpair = true }
                }
            }
            Section {
                if QRScannerView.isAvailable {
                    Button { showScanner = true } label: { Label("Scan pairing code", systemImage: "qrcode.viewfinder") }
                }
                TextField("harbor-pair://v2?…", text: $link, axis: .vertical)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .font(.footnote.monospaced())
                Button("Pair with this link") { pair(link) }
                    .disabled(link.isEmpty)
                if let linkError {
                    Text(linkError).font(.footnote).foregroundStyle(Theme.danger)
                }
            } header: {
                Text(model.pairing == nil ? "Pair your Mac" : "Pair again")
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Open Harbor on your Mac › Settings › Phone › Pair New iPhone and scan the QR code. One scan works automatically on encrypted local Wi-Fi and switches seamlessly to end-to-end encrypted iCloud away from home.")
                    Link("Open the setup guide", destination: HarborLinks.macSetupGuide)
                }
            }
        }
        .navigationTitle("Mac")
        .confirmationDialog("Unpair this iPhone?", isPresented: $confirmUnpair, titleVisibility: .visible) {
            Button("Unpair", role: .destructive) { model.unpair() }
        } message: {
            Text("Mac mode stops working until you pair again with a new code from your Mac.")
        }
        .sheet(isPresented: $showScanner) {
            QRScannerView { code in
                showScanner = false
                pair(code)
            }
            .ignoresSafeArea()
        }
        .task { if model.pairing != nil { await model.refreshMac() } }
    }

    @ViewBuilder private var statusView: some View {
        switch model.macStatus {
        case .notPaired: Text("Not paired")
        case .checking: ProgressView()
        case .connected:
            let suffix = model.activeTransport.map { " · \($0.rawValue)" } ?? ""
            Label("Connected\(suffix)", systemImage: "checkmark.circle.fill")
                .foregroundStyle(Theme.teal)
                .font(.footnote)
        case .backendDown: Text("Harbor isn't running").foregroundStyle(.orange)
        case .problem(let message): Text(message).font(.footnote).foregroundStyle(Theme.danger)
        }
    }

    private func pair(_ text: String) {
        do {
            try model.offerPairing(from: text)
            linkError = nil
            link = ""
        } catch {
            linkError = error.localizedDescription
        }
    }
}

// MARK: Cloud

struct CloudSettingsView: View {
    @Environment(AppModel.self) private var model
    @State private var key = ""
    @State private var testResult: String?
    @State private var testing = false
    @State private var confirmRemoveKey = false

    var body: some View {
        @Bindable var model = model
        Form {
            Section {
                Picker("Provider", selection: Binding(get: { model.cloudSettings.provider }, set: { provider in
                    model.cloudSettings = CloudSettings(provider: provider,
                                                        maxTokens: model.cloudSettings.maxTokens)
                })) {
                    ForEach(CloudProvider.allCases) { Text($0.title).tag($0) }
                }
                TextField("Base URL", text: $model.cloudSettings.baseURL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                TextField("Model ID", text: $model.cloudSettings.model)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Stepper("Max reply: \(model.cloudSettings.maxTokens) tokens",
                        value: $model.cloudSettings.maxTokens, in: 256...8192, step: 256)
            } header: { Text("Provider") } footer: {
                Text("Any OpenAI-compatible chat completions API. Cloud chats go to \(model.cloudSettings.destinationName), under its terms. Harbor asks before the first one goes to a new host. Cloud mode has no access to your mail, calendar or files.")
            }
            Section {
                SecureField(model.hasCloudKey ? "Saved. Type to replace" : "API key", text: $key)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Save key") {
                    model.saveCloudKey(key)
                    key = ""
                }
                .disabled(key.isEmpty)
                if model.hasCloudKey {
                    Button("Remove key", role: .destructive) { confirmRemoveKey = true }
                }
            } header: { Text("API key") } footer: {
                Text("Stored only in this iPhone's Keychain. It never syncs to iCloud or your other devices.")
            }
            if !model.cloudConsentHosts.isEmpty {
                Section {
                    ForEach(model.cloudConsentHosts.sorted(), id: \.self) { host in
                        Button("Stop sending Cloud chats to \(host)", role: .destructive) {
                            model.withdrawCloudConsent(host)
                        }
                    }
                } header: { Text("Allowed hosts") } footer: {
                    Text("Harbor asks again before the next Cloud chat goes to a host you stop. If Cloud chats were going there, Harbor leaves Cloud mode. What a provider already received stays under its terms.")
                }
            }
            Section {
                Button {
                    testing = true
                    Task {
                        testResult = await model.testCloud()
                        testing = false
                    }
                } label: {
                    HStack { Text("Test connection"); if testing { Spacer(); ProgressView() } }
                }
                .disabled(!model.hasCloudKey || testing)
                if let testResult { Text(testResult).font(.footnote) }
            }
        }
        .navigationTitle("Cloud")
        .confirmationDialog("Remove the API key?", isPresented: $confirmRemoveKey, titleVisibility: .visible) {
            Button("Remove key", role: .destructive) { model.saveCloudKey("") }
        } message: {
            Text("The key is deleted from this iPhone's Keychain. Cloud mode stops until you add a key again.")
        }
    }
}

// MARK: iPhone

struct OnDeviceSettingsView: View {
    @Environment(AppModel.self) private var model
    @State private var pendingDelete: OnDeviceModel.Installed?

    private var recommended: OnDeviceModelKind { OnDeviceModel.recommendedKind }
    private var pinned: PinnedModel { .gemma4E2B }

    var body: some View {
        let onDevice = model.onDevice
        Form {
            Section {
                if onDevice.installed.isEmpty, !onDevice.isBusy {
                    Text("No model is on this iPhone yet.")
                }
                ForEach(onDevice.installed) { item in
                    installedRow(item, inUse: item.id == onDevice.active?.id)
                }
                // While a download runs, its own folder has no receipt yet; it isn't a leftover.
                if !onDevice.isBusy {
                    ForEach(onDevice.incomplete, id: \.self) { id in
                        incompleteRow(id)
                    }
                }
                switch onDevice.state {
                case .preparing:
                    HStack { Text("Getting ready…"); Spacer(); ProgressView() }
                    Button("Cancel", role: .destructive) { onDevice.cancelDownload() }
                case .downloading(let file, let received, let total):
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Downloading \(file)")
                        ProgressView(value: total > 0 ? Double(received) / Double(total) : 0)
                        Text("\(OnDeviceModel.format(received)) of \(OnDeviceModel.format(total)). Keep Harbor open; the screen stays on until it's done.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Button("Cancel", role: .destructive) { onDevice.cancelDownload() }
                case .verifying(let file):
                    HStack { Text("Checking \(file)"); Spacer(); ProgressView() }
                case .failed(let message):
                    Text(message).foregroundStyle(Theme.danger)
                case .notInstalled, .installed:
                    EmptyView()
                }
            } header: { Text("On this iPhone") } footer: {
                Text("The model runs entirely on the phone. Nothing you type in iPhone mode leaves the device. It has no tools, so it can't read your mail or calendar; use Mac mode for that.")
            }

            if !OnDeviceModel.isSupportedHere {
                Section {
                    Text(OnDeviceError.unsupported.localizedDescription).font(.footnote)
                }
            }

            Section {
                Button {
                    onDevice.download(pinned)
                } label: {
                    Label("Download \(pinned.kind.displayName)", systemImage: "arrow.down.circle")
                }
                .disabled(onDevice.isBusy || !pinnedFits)
            } header: {
                Text("Get a model")
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    Text(downloadFooter)
                    if pinnedFits {
                        if let page = pinned.pageURL {
                            Link("Where it comes from: \(pinned.repository)", destination: page)
                        }
                        if let license = pinned.licenseURL {
                            Link("\(pinned.kind.displayName) licence (Apache 2.0)", destination: license)
                        }
                    }
                }
            }

            Section {
                Button {
                    if let gateway = model.gateway { onDevice.download(from: gateway) }
                } label: { Label("Copy from my Mac", systemImage: "laptopcomputer.and.arrow.down") }
                .disabled(model.gateway == nil || onDevice.isBusy || !anyFits)
            } footer: {
                Text(!anyFits
                     ? "This iPhone has too little memory to run a model on the device."
                     : model.gateway == nil
                     ? "Pair your Mac first. It sends the model over Tailscale on Wi-Fi, checked file by file."
                     : "Copies the model your Mac offers (\(recommended.displayName) if it has it) over Tailscale on Wi-Fi. Every file is checked against your Mac's copy before it's used.")
            }
        }
        .navigationTitle("iPhone")
        .onAppear { if !onDevice.isBusy { onDevice.refresh() } }
        .confirmationDialog("Delete \(pendingDelete?.title ?? "this model")?",
                            isPresented: Binding(get: { pendingDelete != nil }, set: { if !$0 { pendingDelete = nil } }),
                            titleVisibility: .visible, presenting: pendingDelete) { item in
            Button("Delete", role: .destructive) { model.onDevice.delete(item.id) }
        } message: { item in
            Text("This frees \(OnDeviceModel.format(item.bytes)). To use it again you'll have to download or copy all \(OnDeviceModel.format(item.bytes)) again.")
        }
    }

    private var pinnedFits: Bool { pinned.kind.fits(physicalMemory: OnDeviceModel.physicalMemory) }
    private var anyFits: Bool {
        OnDeviceModelKind.allCases.contains { $0.fits(physicalMemory: OnDeviceModel.physicalMemory) }
    }

    private var downloadFooter: String {
        let size = OnDeviceModel.format(pinned.totalBytes)
        guard pinnedFits else {
            return "Needs an iPhone with \(pinned.kind.minimumMemoryName) of memory (iPhone 15 Pro or later); this one has less, so it can't load it."
        }
        let fit = recommended == pinned.kind
            ? "Recommended for this iPhone."
            : "Ling, copied from your Mac, is stronger on this iPhone."
        return "\(fit) About \(size) from Hugging Face over Wi-Fi: a 4-bit build of Google's \(pinned.kind.displayName), checked file by file. Only the download uses the internet; your chats never do."
    }

    @ViewBuilder private func installedRow(_ item: OnDeviceModel.Installed, inUse: Bool) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                Text(rowDetail(item)).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            if inUse {
                Image(systemName: "checkmark").foregroundStyle(Theme.teal)
            } else if item.kind != nil {
                Button("Use") { model.onDevice.use(item.id) }
                    .buttonStyle(.borderless)
                    .disabled(model.onDevice.isBusy || model.isSending)
            }
        }
        .swipeActions {
            Button("Delete", role: .destructive) { pendingDelete = item }
                .disabled(model.onDevice.isBusy || model.isSending)
        }
    }

    /// A folder a stopped download left behind. Downloading again resumes it; Delete frees its space.
    @ViewBuilder private func incompleteRow(_ id: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(id)
            Text("Download not finished. Download it again to resume, or swipe to delete.")
                .font(.caption).foregroundStyle(.secondary)
        }
        .swipeActions {
            Button("Delete", role: .destructive) { model.onDevice.delete(id) }
                .disabled(model.onDevice.isBusy || model.isSending)
        }
    }

    private func rowDetail(_ item: OnDeviceModel.Installed) -> String {
        let size = OnDeviceModel.format(item.bytes)
        guard let kind = item.kind else { return "\(size). Harbor can't run this one." }
        if !kind.fits(physicalMemory: OnDeviceModel.physicalMemory) {
            return "\(size). Needs an iPhone with \(kind.minimumMemoryName) of memory."
        }
        return size
    }
}
