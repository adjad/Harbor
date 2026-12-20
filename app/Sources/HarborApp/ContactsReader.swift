import AppKit
import Contacts
import Foundation

// Maps phone numbers / email handles to contact NAMES and pushes the map to
// the backend, so Messages content stops being anonymous.
//
// chat.db stores only handles ("+15550100142"), never names — so before this
// existed, everything downstream saw phone numbers. The profile builder in
// particular had no way to tell who anyone was and guessed at relationships,
// which is exactly how it ended up naming the wrong person as the user's
// sister. Resolving handles to real names removes the guesswork.
//
// Lives in the Swift app for the same reason as the other readers: Contacts
// (TCC) is per-process, so the prompt reads "Harbor wants to access Contacts"
// and works once granted, unlike the separate Python backend.
final class ContactsReader {
    static let enabledKey = "harbor.contactsEnabled"
    static let preferenceChanged = Notification.Name("harbor.contactsPreferenceChanged")
    static let delivery = PrivacySyncChannel(key: "harbor.contactsRevision",
                                             endpoint: "assistant/sync/messages")
    typealias Snapshot = (contacts: [String: String], birthdays: [String: [String]])
    /// What a read also learns beyond the handle map: names that tell contacts
    /// apart or find them (nickname, organization, middle-name form), the
    /// relationships a card records, and handles that more than one card holds.
    /// Kept beside `Snapshot` so injected snapshots need not know about it.
    struct Extras {
        var aliases: [String: [String]] = [:]
        var relations: [String: [String]] = [:]
        var sharedHandles: [String: [String]] = [:]
    }
    private let store = CNContactStore()
    private let channel: PrivacySyncChannel
    private let enabled: () -> Bool
    private let authorization: () -> CNAuthorizationStatus
    private let snapshot: (() throws -> Snapshot)?
    // Whether asking macOS for Contacts would be worth it yet. Names are for
    // Messages, so Harbor asks once Messages can be read, not at launch.
    private let mayAsk: () -> Bool
    private var timer: Timer?
    private var permissionTimer: Timer?
    private var observers: [NSObjectProtocol] = []
    private var lastAuthorization: CNAuthorizationStatus?
    private var lastEnabled: Bool?

    init(channel: PrivacySyncChannel = ContactsReader.delivery,
         enabled: @escaping () -> Bool = {
             UserDefaults.standard.object(forKey: enabledKey) as? Bool ?? true
         },
         authorization: @escaping () -> CNAuthorizationStatus = {
             CNContactStore.authorizationStatus(for: .contacts)
         }, snapshot: (() throws -> Snapshot)? = nil,
         mayAsk: @escaping () -> Bool = { false }) {   // asking is the Contacts row's click
        self.channel = channel
        self.mayAsk = mayAsk
        self.enabled = enabled
        self.authorization = authorization
        self.snapshot = snapshot
        channel.refresh = { [weak self] in self?.sync() }
        for name in [Self.preferenceChanged, .CNContactStoreDidChange,
                     NSApplication.didBecomeActiveNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil,
                                                                     queue: .main) { [weak self] _ in
                self?.sync()
            })
        }
    }

    deinit {
        observers.forEach { NotificationCenter.default.removeObserver($0) }
        timer?.invalidate()
        permissionTimer?.invalidate()
    }

    static func setEnabled(_ enabled: Bool) {
        UserDefaults.standard.set(enabled, forKey: enabledKey)
        NotificationCenter.default.post(name: preferenceChanged, object: nil)
    }

    private static func canRead(_ status: CNAuthorizationStatus) -> Bool {
        status == .authorized
    }

    /// Ask only while macOS has no answer and asking is worth it now.
    static func shouldRequest(_ status: CNAuthorizationStatus, mayAsk: Bool) -> Bool {
        status == .notDetermined && mayAsk
    }

    func start() {
        channel.startMonitoring()
        sync()
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.timer = Timer.scheduledTimer(withTimeInterval: 21600, repeats: true) { [weak self] _ in
                self?.sync()
            }
            // TCC does not guarantee a store-change notification for revocation.
            // Check permission state calmly on a 30 s timer plus immediately on
            // app focus and system wake (avoiding a 0.5 Hz idle timer).
            self.permissionTimer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
                self?.checkAccess()
            }
            self.observers.append(
                NSWorkspace.shared.notificationCenter.addObserver(
                    forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
                ) { [weak self] _ in self?.checkAccess() }
            )
        }
    }

    func checkAccess() {
        if authorization() != lastAuthorization || enabled() != lastEnabled { sync() }
    }

    func sync() {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            let revision = self.channel.begin()
            self.lastAuthorization = self.authorization()
            self.lastEnabled = self.enabled()
            guard self.enabled() else {
                self.postClear(revision: revision)
                return
            }
            if self.lastAuthorization == .notDetermined {
                // Clear old persisted recipients before prompting for access.
                self.postClear(revision: revision)
                // Not yet worth a prompt: a later sync (focus, the 6 h timer, a
                // backend refresh) asks once it is.
                guard Self.shouldRequest(.notDetermined, mayAsk: self.mayAsk()) else { return }
                self.store.requestAccess(for: .contacts) { [weak self] _, _ in
                    // Recheck TCC instead of trusting a now-stale callback.
                    if let self, self.authorization() != .notDetermined { self.sync() }
                }
                return
            }
            guard Self.canRead(self.authorization()) else {
                self.postClear(revision: revision)
                return
            }
            DispatchQueue.global(qos: .utility).async { [weak self] in
                guard let self else { return }
                let full: (Snapshot, Extras)? = try? {
                    if let injected = self.snapshot { return (try injected(), Extras()) }
                    return try self.readFull()
                }()
                let result = full?.0
                let extras = full?.1 ?? Extras()
                DispatchQueue.main.async {
                    guard self.channel.revision == revision else { return }
                    guard self.enabled(), Self.canRead(self.authorization()), let result else {
                        self.postClear(revision: revision)
                        return
                    }
                    // Empty is authoritative, including contacts with birthdays
                    // but no phone/email handles. Never silently keep old names.
                    self.channel.submit(["contacts_enabled": true, "contacts_available": true,
                                         "contacts": result.contacts, "birthdays": result.birthdays,
                                         "aliases": extras.aliases, "relations": extras.relations,
                                         "shared_handles": extras.sharedHandles],
                                        revision: revision)
                }
            }
        }
    }

    private func postClear(revision: Int) {
        channel.submit(["contacts_enabled": enabled(), "contacts_available": false,
                        "contacts": [String: String](), "birthdays": [String: [String]](),
                        "aliases": [String: [String]](), "relations": [String: [String]](),
                        "shared_handles": [String: [String]]()],
                       revision: revision)
    }

    private func read() throws -> Snapshot { try readFull().0 }

    private func readFull() throws -> (Snapshot, Extras) {
        let keys: [CNKeyDescriptor] = [
            CNContactGivenNameKey as CNKeyDescriptor,
            CNContactFamilyNameKey as CNKeyDescriptor,
            CNContactNicknameKey as CNKeyDescriptor,
            CNContactMiddleNameKey as CNKeyDescriptor,
            CNContactRelationsKey as CNKeyDescriptor,
            CNContactOrganizationNameKey as CNKeyDescriptor,
            CNContactPhoneNumbersKey as CNKeyDescriptor,
            CNContactEmailAddressesKey as CNKeyDescriptor,
            CNContactBirthdayKey as CNKeyDescriptor,
            CNContactFormatter.descriptorForRequiredKeysForNameOrder,
            CNContactFormatter.descriptorForRequiredKeysForDelimiter,
        ]
        var cards: [Card] = []
        // month-day ("MM-DD") -> name, year omitted deliberately: most saved
        // birthdays in Contacts have no year (CNContact leaves it nil when the
        // user only entered month/day), and contact_dates only needs "how many
        // days until" — the exact age is neither reliably available nor asked
        // for. Two people sharing a day is fine; names are comma-joined by the
        // reader on the Python side rather than colliding here.
        var birthdays: [String: [String]] = [:]
        var aliases: [String: [String]] = [:]
        var relations: [String: [String]] = [:]
        let req = CNContactFetchRequest(keysToFetch: keys)
        try store.enumerateContacts(with: req) { c, stop in
            guard self.enabled() else { stop.pointee = true; return }
            let full = Self.personName(given: c.givenName, family: c.familyName,
                                       familyFirst: CNContactFormatter.nameOrder(for: c) == .familyNameFirst,
                                       delimiter: CNContactFormatter.delimiter(for: c))
            // Fall back to nickname, then organization — a contact saved
            // only as a company ("Sprouts") is still far more useful
            // downstream than a bare phone number.
            let name = !full.isEmpty ? full
                : (!c.nickname.isEmpty ? c.nickname : c.organizationName)
            guard !name.isEmpty else { return }
            let alternates = Self.alternateNames(name: name, given: c.givenName, middle: c.middleName,
                                                 family: c.familyName, nickname: c.nickname,
                                                 organization: c.organizationName)
            if !alternates.isEmpty { aliases[name, default: []].append(contentsOf: alternates) }
            let related = c.contactRelations.compactMap { relation -> String? in
                let who = relation.value.name.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !who.isEmpty else { return nil }
                guard let label = relation.label, !label.isEmpty else { return who }
                return CNLabeledValue<NSString>.localizedString(forLabel: label) + ": " + who
            }
            if !related.isEmpty { relations[name, default: []].append(contentsOf: related) }
            cards.append((name: name,
                          phones: c.phoneNumbers.map { $0.value.stringValue },
                          emails: c.emailAddresses.map { $0.value as String }))
            if let bday = c.birthday, let m = bday.month, let d = bday.day {
                let key = String(format: "%02d-%02d", m, d)
                birthdays[key, default: []].append(name)
            }
        }
        let resolved = Self.resolveHandles(cards)
        return ((contacts: resolved.map, birthdays: birthdays),
                Extras(aliases: aliases, relations: relations, sharedHandles: resolved.shared))
    }

    /// The name as it is written where it comes from: "Ann Lee", "山田太郎".
    static func personName(given: String, family: String, familyFirst: Bool, delimiter: String) -> String {
        (familyFirst ? [family, given] : [given, family]).filter { !$0.isEmpty }
            .joined(separator: familyFirst ? delimiter : " ")
    }

    /// Other names a card answers to, besides the display name: its nickname,
    /// its organization, and its given-middle-family form. Nothing is dropped
    /// because first and last name exist.
    static func alternateNames(name: String, given: String, middle: String, family: String,
                               nickname: String, organization: String) -> [String] {
        var out: [String] = []
        func add(_ value: String) {
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty, trimmed.lowercased() != name.lowercased(),
                  !out.contains(where: { $0.lowercased() == trimmed.lowercased() }) else { return }
            out.append(trimmed)
        }
        add(nickname)
        add(organization)
        // Either order, with the space people type: "Taro Yamada", "Yamada Taro".
        if name != [given, family].filter({ !$0.isEmpty }).joined(separator: " "), !given.isEmpty, !family.isEmpty {
            add(given + " " + family)
            add(family + " " + given)
        }
        if !middle.isEmpty { add([given, middle, family].filter { !$0.isEmpty }.joined(separator: " ")) }
        return out
    }

    /// One contact card as read: its display name and its phone/email handles.
    typealias Card = (name: String, phones: [String], emails: [String])

    /// The handle -> name map pushed to the backend.
    ///
    /// The backend groups handles by the lowercased name, so two different
    /// people saved under one name ("Chris" twice) would become one contact
    /// there, and a text to "Chris" would pick a number without asking. Those
    /// cards get a short label instead ("Chris (…0142)"), so the backend sees
    /// two contacts and asks which one. Cards that share a handle are one
    /// person saved twice and keep the plain name.
    static func handleMap(_ cards: [Card]) -> [String: String] {
        resolveHandles(cards).map
    }

    /// `handleMap`, plus the handles two or more different people hold. The map
    /// can carry one string per handle, so such a handle shows every holder's
    /// name ("Ann Lee / Bob Lee") and `shared` lists the names, so the backend
    /// keeps the handle on each contact instead of the last one read winning.
    static func resolveHandles(_ cards: [Card]) -> (map: [String: String], shared: [String: [String]]) {
        var people: [String: [(handles: Set<String>, members: [Int])]] = [:]
        for (index, card) in cards.enumerated() {
            let handles = Set((card.phones + card.emails).map { normalizedHandle($0) }.filter { !$0.isEmpty })
            guard !handles.isEmpty else { continue }
            let key = card.name.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            var groups = people[key] ?? []
            // A card sharing a number or address with another card of that
            // name is the same person saved twice: one handle can carry only
            // one name, so it could not tell them apart anyway.
            var merged: (handles: Set<String>, members: [Int]) = (handles: handles, members: [index])
            for match in groups.indices.reversed() where !groups[match].handles.isDisjoint(with: handles) {
                merged.handles.formUnion(groups[match].handles)
                merged.members.append(contentsOf: groups[match].members)
                groups.remove(at: match)
            }
            merged.members.sort()
            groups.append(merged)
            people[key] = groups
        }
        var labels: [Int: String] = [:]
        for key in people.keys.sorted() {
            guard let groups = people[key], groups.count > 1 else { continue }
            var taken = Set<String>()
            for group in groups {
                let first = cards[group.members[0]]
                let hint = distinguisher(first)
                var label = "\(first.name) (\(hint))"
                var count = 2
                while taken.contains(label.lowercased()) {
                    label = "\(first.name) (\(hint) \(count))"
                    count += 1
                }
                taken.insert(label.lowercased())
                for member in group.members { labels[member] = label }
            }
        }
        var map: [String: String] = [:]
        // normalized handle -> the distinct names holding it, in card order
        var holders: [String: [String]] = [:]
        var rawForms: [String: [String]] = [:]
        for (index, card) in cards.enumerated() {
            let name = labels[index] ?? card.name
            for raw in card.phones + card.emails {
                map[raw] = name
                let key = normalizedHandle(raw)
                guard !key.isEmpty else { continue }
                if !rawForms[key, default: []].contains(raw) { rawForms[key, default: []].append(raw) }
                if !holders[key, default: []].contains(where: { $0.lowercased() == name.lowercased() }) {
                    holders[key, default: []].append(name)
                }
            }
        }
        var shared: [String: [String]] = [:]
        for (key, names) in holders where names.count > 1 {
            let joined = names.joined(separator: " / ")
            for raw in rawForms[key] ?? [] {
                map[raw] = joined
                shared[raw] = names
            }
        }
        return (map, shared)
    }

    /// The same key the backend uses (service/region.py phone_key; change both): a
    /// phone's digits including the country code, or a lowercased email address. A
    /// number saved without a country code is in the Mac's own region; with no region,
    /// ten bare digits are read as North American.
    static func normalizedHandle(_ handle: String, region: String? = Locale.current.region?.identifier) -> String {
        let trimmed = handle.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.contains("@") { return trimmed.lowercased() }
        let digits = String(trimmed.filter { $0.isASCII && $0.isNumber })
        if trimmed.hasPrefix("+") { return digits }
        if trimmed.hasPrefix("00") { return String(digits.dropFirst(2)) }
        // Only a plain two-letter region reaches the backend ("001" does not).
        let here = region.flatMap { $0.count == 2 ? $0.uppercased() : nil }
        let code = here.flatMap { callingCodes[$0] }
        if here == nil || code == "1" { return digits.count == 10 ? "1" + digits : digits }
        guard let code, digits.count >= 8 else { return digits }
        if digits.hasPrefix("0") {
            return code + (["39", "378"].contains(code) ? digits : String(digits.dropFirst()))
        }
        let longestNational = ["55": 11, "86": 11, "49": 11, "43": 11, "62": 12][code] ?? 10
        // "1-415-555-0123" saved abroad: a US or Canadian number (1, then an area code and
        // an exchange that each start 2-9), unless a national number can be eleven digits here.
        let d = Array(digits)
        if d.count == 11, d[0] == "1", ("2"..."9").contains(d[1]), ("2"..."9").contains(d[4]), longestNational < 11 {
            return digits
        }
        if digits.hasPrefix(code), digits.count > longestNational { return digits }
        return code + digits
    }

    /// Country calling codes by region: CALLING_CODES in service/region.py.
    static let callingCodes: [String: String] = [
        "US": "1", "CA": "1", "GB": "44", "IE": "353", "AU": "61", "NZ": "64", "IN": "91", "DE": "49",
        "FR": "33", "ES": "34", "IT": "39", "NL": "31", "SE": "46", "NO": "47", "DK": "45", "CH": "41",
        "AT": "43", "BE": "32", "PT": "351", "BR": "55", "MX": "52", "JP": "81", "KR": "82", "SG": "65",
        "HK": "852", "CN": "86", "ZA": "27", "AE": "971", "IL": "972", "PL": "48", "FI": "358", "IS": "354",
        "LU": "352", "GR": "30", "CZ": "420", "HU": "36", "RO": "40", "TR": "90", "UA": "380", "AR": "54",
        "CL": "56", "CO": "57", "PH": "63", "ID": "62", "MY": "60", "TH": "66", "VN": "84", "TW": "886",
        "SA": "966", "EG": "20", "NG": "234", "PK": "92", "SM": "378", "VA": "39",
    ]

    /// What tells one same-named card from another: the last four digits of
    /// its first phone, else its first email address.
    private static func distinguisher(_ card: Card) -> String {
        for phone in card.phones {
            let digits = normalizedHandle(phone)
            if !digits.isEmpty { return "…" + String(digits.suffix(4)) }
        }
        let emails = card.emails.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        return emails.first(where: { !$0.isEmpty }) ?? ""
    }
}
