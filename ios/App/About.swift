import SwiftUI

/// Harbor's public pages. They open in the browser; the app never sends anything to them itself.
enum HarborLinks {
    static let privacy = URL(string: "https://github.com/adjad/Harbor/blob/main/PRIVACY.md")!
    static let terms = URL(string: "https://github.com/adjad/Harbor/blob/main/TERMS.md")!
    static let support = URL(string: "https://github.com/adjad/Harbor/blob/main/SUPPORT.md")!
    static let reportProblem = URL(string: "https://github.com/adjad/Harbor/issues/new/choose")!
    static let thirdPartyNotices = URL(string: "https://github.com/adjad/Harbor/blob/main/THIRD_PARTY_NOTICES.md")!
    static let source = URL(string: "https://github.com/adjad/Harbor")!
    static let macSetupGuide = URL(string: "https://github.com/adjad/Harbor/blob/main/ios/README.md#set-up-the-mac-side")!

    /// "0.2.1 (3)": the version and build, as App Store Connect shows them.
    static var versionText: String {
        let info = Bundle.main.infoDictionary ?? [:]
        let version = info["CFBundleShortVersionString"] as? String ?? "–"
        guard let build = info["CFBundleVersion"] as? String, !build.isEmpty else { return version }
        return "\(version) (\(build))"
    }
}

/// One open-source project linked into the app, from `Acknowledgements.json`, which
/// `scripts/generate_acknowledgements.py` builds from the resolved packages' own licence files.
struct Acknowledgement: Decodable, Identifiable, Hashable, Sendable {
    var name: String
    var version: String
    var url: String
    var license: String
    var text: String

    var id: String { name }

    private struct File: Decodable { var packages: [Acknowledgement] }

    static let bundled: [Acknowledgement] = {
        guard let url = Bundle.main.url(forResource: "Acknowledgements", withExtension: "json"),
              let data = try? Data(contentsOf: url),
              let file = try? JSONDecoder().decode(File.self, from: data) else { return [] }
        return file.packages
    }()
}

struct AcknowledgementsView: View {
    private let items = Acknowledgement.bundled

    var body: some View {
        List {
            Section {
                if items.isEmpty {
                    Text("This build is missing its list of open-source projects. The full list is on GitHub.")
                }
                ForEach(items) { item in
                    NavigationLink { AcknowledgementDetail(item: item) } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.name)
                            Text([item.version, item.license].filter { !$0.isEmpty }.joined(separator: " · "))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
            } footer: {
                Text("Harbor for iPhone is built with these open-source projects. Tap one to read its licence.")
            }
            Section {
                if let license = PinnedModel.gemma4E2B.licenseURL {
                    Link("Gemma 4 licence (Apache 2.0)", destination: license)
                }
            } header: { Text("Models") } footer: {
                Text("Models aren't part of the app. Gemma 4 E2B is downloaded separately and comes under its own licence, Apache 2.0.")
            }
            Section {
                Link("Harbor's source code", destination: HarborLinks.source)
                Link("All third-party notices", destination: HarborLinks.thirdPartyNotices)
            }
        }
        .navigationTitle("Acknowledgements")
    }
}

private struct AcknowledgementDetail: View {
    let item: Acknowledgement

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let url = URL(string: item.url) {
                    Link(item.url, destination: url).font(.footnote)
                }
                Text(item.text)
                    .font(.caption.monospaced())
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding()
        }
        .navigationTitle(item.name)
        .navigationBarTitleDisplayMode(.inline)
    }
}
