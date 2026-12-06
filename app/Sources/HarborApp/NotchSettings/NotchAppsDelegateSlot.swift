import SwiftUI

/// "People can ask Harbor", in Settings › Apps under the platform cards (service/delegate).
/// People on Slack or Discord can ask the bot when the owner is free; Harbor only ever says
/// free or busy, never what an event is. Everything starts off. The owner turns it on,
/// says who may ask (or answers Once / Always / Never when someone new asks), chooses the
/// questions, and approves each meeting here. Built from the settings kit only: the panel
/// is non-activating, so questions are asked in place, never in a sheet or alert.
struct NotchAppsDelegateSlot: View {
    @ObservedObject var apps: PlatformsModel
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    @StateObject private var model: DelegateModel

    @State private var typedName = ""
    @State private var addPlatform = "slack"
    @State private var addWorkspace = ""
    @State private var addUser = ""
    @State private var addLabel = ""
    @State private var adding = false
    /// The person whose Remove, or the list whose Clear all, is being asked about.
    @State private var removing: String?
    @State private var clearingLog = false
    @State private var clearingNotes = false
    @State private var startingOver = false

    static let shownLog = 20

    @MainActor
    init(apps: PlatformsModel, refreshes: Bool) {
        self.apps = apps
        self.refreshes = refreshes
        _model = StateObject(wrappedValue: refreshes ? DelegateModel.shared : DelegateModel.sample(known: true))
    }

    private var state: DelegateState { model.state }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.groupTitle("People can ask Harbor")
            if !model.loaded || model.problem != nil {
                NotchSettingsChrome.card {
                    NotchSettingsRow("People can ask Harbor", help: "Harbor is reading this setting.", detailLines: nil) {
                        Text(model.problem ?? (refreshes ? "Checking…" : "Not checked yet"))
                    } control: {
                        if model.problem != nil {
                            NotchSettingsChrome.pill("Check") { Task { await model.refresh() } }
                        } else if refreshes {
                            NotchSettingsChrome.spinner
                        }
                    }
                }
            } else {
                if !state.stateProblem.isEmpty { damagedCard }
                mainCard
                if state.enabled && (!state.asks.isEmpty || !state.requests.isEmpty) { waitingCard }
                if state.enabled {
                    questionsCard
                    peopleCard
                    if !state.notes.isEmpty { notesCard }
                    logCard
                }
            }
        }
        .task {
            guard refreshes else { return }
            await model.refresh()
            typedName = model.state.ownerName
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 15_000_000_000)
                guard !Task.isCancelled else { return }
                await model.refresh()
            }
        }
    }

    // MARK: Damaged list

    /// The service couldn't read its saved list: the bot answers nobody until the owner starts
    /// over. The damaged file is kept aside, never deleted.
    private var damagedCard: some View {
        NotchSettingsChrome.card {
            if startingOver {
                NotchSettingsChrome.confirm("Start over?", message: "Harbor keeps the damaged file aside and starts "
                    + "an empty list. You'll need to allow people again.", confirmTitle: "Start over", destructive: true,
                    confirm: { startingOver = false; Task { await model.startOver() } },
                    cancel: { startingOver = false })
            } else {
                NotchSettingsRow("Harbor can't read who may ask", help: "Until you start over, the bot answers "
                                 + "nobody and Harbor writes nothing over the damaged list.", detailLines: nil) {
                    Text(state.stateProblem + " The bot answers nobody until you start over.")
                } control: {
                    NotchSettingsChrome.dangerPill("Start over…") { startingOver = true }
                }
            }
        }
    }

    // MARK: On, name, apps

    private var mainCard: some View {
        NotchSettingsChrome.card {
            NotchSettingsRow("Answer questions about your free time",
                             help: "People you allow on Slack or Discord can ask the bot when you're free. "
                                + "Harbor answers from this Mac and shares only free or busy times.",
                             detailLines: nil) {
                Text(state.enabled ? state.sharingText
                     : "Off. The bot says nothing until you turn this on.")
            } control: {
                Toggle("Answer questions about your free time", isOn: Binding(
                    get: { state.enabled },
                    set: { on in Task { await model.setSettings(on ? ["enabled": true, "owner_name": typedName]
                                                                   : ["enabled": false]) } }))
                    .toggleStyle(NotchSwitch())
                    .disabled(model.busy)
            }
            if let note = model.note { NotchSettingsChrome.note(note, tone: .bad) }
            NotchSettingsChrome.hairline
            NotchSettingsRow("Your first name", help: "The name the bot uses for you, as in “Sam is free now”.",
                             detailLines: nil) {
                Text(state.ownerName.isEmpty ? "Needed before you turn this on." : "The bot calls you \(state.ownerName).")
            } control: {
                HStack(spacing: 6) {
                    NotchSettingsChrome.field("First name", text: $typedName, label: "Your first name", width: 120)
                    NotchSettingsChrome.pill("Save", primary: true) {
                        Task { await model.setSettings(["owner_name": typedName]) }
                    }
                    .disabled(typedName.trimmingCharacters(in: .whitespaces) == state.ownerName || model.busy)
                }
            }
            if state.enabled {
                ForEach(state.platforms) { platform in
                    NotchSettingsChrome.hairline
                    platformRow(platform)
                }
                NotchSettingsChrome.hairline
                NotchSettingsRow("Away today", help: "The bot says you're away today, and offers no free time "
                                 + "today. It turns itself off at midnight.") {
                    Text(state.awayToday ? "The bot says you're away today." : "Off")
                } control: {
                    Toggle("Away today", isOn: Binding(get: { state.awayToday }, set: { on in
                        Task { await model.setSettings(["away_today": on]) } }))
                        .toggleStyle(NotchSwitch())
                }
                NotchSettingsChrome.hairline
                NotchSettingsRow("How far ahead", help: "The bot only talks about free time this many days ahead, "
                                 + "and never about the past.") {
                    Text("Free time up to \(state.horizonDays) days ahead")
                } control: {
                    NotchSettingsChrome.stepper("\(state.horizonDays) days", label: "Days ahead",
                                                decrease: stepDays(-1), increase: stepDays(1))
                }
                NotchSettingsChrome.hairline
                NotchSettingsRow("Understand other wording", help: "Off unless you turn it on. When a question "
                                 + "from someone you allowed doesn't match the usual wording, the model on this Mac "
                                 + "may sort it into one of the questions below. It sees only the question, never "
                                 + "your calendar, never a cloud model, and stops as soon as you use Ask.",
                                 detailLines: nil) {
                    Text(state.modelFallback ? "On this Mac only. Sees only the question; gives way to Ask."
                         : "Off. Only the usual wording is understood.")
                } control: {
                    Toggle("Understand other wording", isOn: Binding(get: { state.modelFallback }, set: { on in
                        Task { await model.setSettings(["model_fallback": on]) } }))
                        .toggleStyle(NotchSwitch())
                }
            }
        }
    }

    /// One day more or fewer, or nil at the end of the range (1 to 28 days).
    private func stepDays(_ delta: Int) -> (() -> Void)? {
        let next = state.horizonDays + delta
        guard (1...28).contains(next) else { return nil }
        return { Task { await model.setSettings(["horizon_days": next]) } }
    }

    private func platformRow(_ platform: DelegatePlatform) -> some View {
        let info = apps.platforms.first(where: { $0.id == platform.id })
        let connected = info?.connected ?? false
        return VStack(spacing: 0) {
            NotchSettingsRow("Answer on \(platform.label)", help: "Lets the \(platform.label) bot answer the people "
                             + "you allow.", detailLines: nil) {
                Text(connected ? (platform.enabled ? "Answering people you allow." : "Off")
                     : "Connect \(platform.label) above first.")
            } control: {
                Toggle("Answer on \(platform.label)", isOn: Binding(get: { platform.enabled }, set: { on in
                    Task { await model.setPlatform(platform.id, enabled: on) } }))
                    .toggleStyle(NotchSwitch())
            }
            if platform.enabled {
                NotchSettingsRow("Answer in the channel", help: "Off: only the person who asked sees the answer. "
                                 + "On: answers about your free time are posted where they asked, for everyone "
                                 + "there to see. Notes and meetings stay private.", detailLines: nil) {
                    Text(platform.inChannel ? "Everyone in the channel sees free or busy answers."
                         : "Only the person who asked sees the answer.")
                } control: {
                    Toggle("Answer in the channel on \(platform.label)", isOn: Binding(
                        get: { platform.inChannel },
                        set: { on in Task { await model.setPlatform(platform.id, inChannel: on) } }))
                        .toggleStyle(NotchSwitch(amber: true))
                }
            }
        }
    }

    // MARK: Waiting for you

    private var waitingCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            NotchSettingsChrome.groupTitle("Waiting for you")
            NotchSettingsChrome.card {
                ForEach(Array(state.asks.enumerated()), id: \.element.id) { index, ask in
                    if index > 0 { NotchSettingsChrome.hairline }
                    NotchSettingsRow(DelegateParse.who(ask.app, ask.askerID, ask.whereLabel, ask.name),
                                     help: "Someone new asked the bot. They were told only that it answers people "
                                        + "you allow. The quoted name is whatever \(ask.app) shows; Harbor goes by "
                                        + "their user id.", detailLines: nil) {
                        Text("Wants to ask: \(ask.kind) · \(ask.when)")
                    } control: {
                        HStack(spacing: 6) {
                            NotchSettingsChrome.pill("Once") { Task { await model.answerAsk(ask.id, "once") } }
                                .help("Answer this question, then ask you again next time.")
                            NotchSettingsChrome.pill("Always", primary: true) { Task { await model.answerAsk(ask.id, "always") } }
                                .help("Let them ask from now on. You can remove them below.")
                            NotchSettingsChrome.dangerPill("Never") { Task { await model.answerAsk(ask.id, "never") } }
                                .help("The bot ignores them from now on, without telling them.")
                        }
                    }
                }
                ForEach(Array(state.requests.enumerated()), id: \.element.id) { index, request in
                    if index > 0 || !state.asks.isEmpty { NotchSettingsChrome.hairline }
                    NotchSettingsRow(DelegateParse.who(request.app, request.askerID, request.whereLabel, request.name),
                                     help: "Approve adds it to your calendar and tells them. Decline tells them "
                                        + "you can't make it.", detailLines: nil) {
                        Text((request.move ? "Wants to move their meeting to " : "Asks for \(request.minutes) minutes, ")
                             + request.when)
                    } control: {
                        HStack(spacing: 6) {
                            NotchSettingsChrome.pill("Approve", primary: true) {
                                Task { await model.answerRequest(request.id, approve: true) }
                            }
                            NotchSettingsChrome.pill("Decline") { Task { await model.answerRequest(request.id, approve: false) } }
                        }
                    }
                }
            }
        }
    }

    // MARK: What people can ask

    private var questionsCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            NotchSettingsChrome.groupTitle("What people can ask")
            NotchSettingsChrome.card {
                ForEach(Array(state.kinds.enumerated()), id: \.element.id) { index, kind in
                    if index > 0 { NotchSettingsChrome.hairline }
                    HStack(spacing: 8) {
                        Text(kind.label).font(.harbor(.body)).foregroundStyle(Theme.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                            .accessibilityHidden(true)
                        Spacer(minLength: 8)
                        Toggle(kind.label, isOn: Binding(get: { kind.on }, set: { on in
                            Task { await model.setKind(kind.id, on: on) } }))
                            .toggleStyle(NotchSwitch(amber: kind.acts))
                    }
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 8)
                }
                NotchSettingsChrome.note("Meetings need a day and a time, and are only added to your calendar after "
                    + "you approve them here (or for someone you let book without asking).")
                NotchSettingsChrome.note("Busy means your calendar and Day blocks added to it. Day plans not on your "
                    + "calendar don't count, and the bot says it can't check when your calendar wasn't read recently.")
            }
        }
    }

    // MARK: People

    private var peopleCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            NotchSettingsChrome.groupTitle("People")
            NotchSettingsChrome.card {
                if state.people.isEmpty {
                    NotchSettingsRow("Nobody yet", help: "Someone new is told only that the bot answers people you "
                                     + "allow, then hears nothing until you allow them.", detailLines: nil) {
                        Text("When someone new asks, they show up here for you to allow.")
                    }
                }
                ForEach(Array(state.people.enumerated()), id: \.element.id) { index, person in
                    if index > 0 { NotchSettingsChrome.hairline }
                    personRow(person)
                }
                NotchSettingsChrome.hairline
                if adding { addForm } else {
                    NotchSettingsRow("Add someone", help: "Allow or block a person by their user id.") {
                        Text("By their \(addPlatform == "discord" ? "Discord" : "Slack") user id.")
                    } control: {
                        NotchSettingsChrome.pill("Add…") { adding = true }
                    }
                }
            }
        }
    }

    @ViewBuilder private func personRow(_ person: DelegatePerson) -> some View {
        if removing == person.id {
            NotchSettingsChrome.confirm("Remove \(DelegateParse.who(person.app, person.askerID, person.whereLabel, person.name))?",
                message: "Anything waiting for them is dropped. If they ask again, they show up here.", confirmTitle: "Remove", destructive: true,
                confirm: { removing = nil; Task { await model.removePerson(person.id) } },
                cancel: { removing = nil })
        } else {
            NotchSettingsRow(DelegateParse.who(person.app, person.askerID, person.whereLabel, person.name),
                             help: "Harbor knows them by their \(person.app) user id and where they ask; the quoted "
                             + "name is only what \(person.app) shows.", detailLines: nil) {
                Text((person.status == "blocked" ? "Ignored"
                     : person.status == "once" ? "Allowed once today"
                     : person.status == "once_expired" ? "Was allowed once"
                     : person.autoAccept ? "Allowed · books without asking" : "Allowed"))
            } control: {
                HStack(spacing: 6) {
                    if person.status == "approved" && state.meetingsOn {
                        Toggle("Book without asking", isOn: Binding(get: { person.autoAccept }, set: { on in
                            Task { await model.setAutoAccept(person.id, on: on) } }))
                            .toggleStyle(NotchSwitch(amber: true))
                            .help("Meetings they ask for go straight on your calendar, inside your free working hours.")
                    }
                    NotchSettingsChrome.dangerPill("Remove…") { removing = person.id }
                }
            }
        }
    }

    private var addForm: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                ForEach(state.platforms) { platform in
                    NotchSettingsChrome.choice(platform.label, chosen: addPlatform == platform.id) { addPlatform = platform.id }
                }
            }
            NotchSettingsChrome.field(addPlatform == "discord" ? "Server id, or dm" : "Workspace id", text: $addWorkspace,
                                      label: "Workspace or server id", width: nil, monospaced: true)
            if addPlatform == "discord" {
                NotchSettingsChrome.note("Direct messages to the bot have no server: allow them with “dm”. "
                    + "Allowing someone in a server doesn't allow their direct messages.")
            }
            NotchSettingsChrome.field("User id", text: $addUser, label: "Their user id", width: nil, monospaced: true)
            NotchSettingsChrome.field("Name (optional, for you)", text: $addLabel, label: "Their name", width: nil)
            HStack(spacing: 6) {
                NotchSettingsChrome.pill("Allow", primary: true) { submitPerson(block: false) }
                    .disabled(addWorkspace.isEmpty || addUser.isEmpty || model.busy)
                NotchSettingsChrome.dangerPill("Ignore") { submitPerson(block: true) }
                    .disabled(addWorkspace.isEmpty || addUser.isEmpty || model.busy)
                NotchSettingsChrome.pill("Cancel") { adding = false }
            }
        }
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
    }

    private func submitPerson(block: Bool) {
        let platform = addPlatform, workspace = addWorkspace.trimmingCharacters(in: .whitespaces)
        let user = addUser.trimmingCharacters(in: .whitespaces), label = addLabel
        Task {
            await model.addPerson(platform: platform, workspace: workspace, askerID: user, name: label, block: block)
            if model.note == nil {
                adding = false
                addWorkspace = ""; addUser = ""; addLabel = ""
            }
        }
    }

    // MARK: Notes

    private var notesCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            NotchSettingsChrome.groupTitle("Notes for you")
            NotchSettingsChrome.card {
                ForEach(Array(state.notes.enumerated()), id: \.element.id) { index, note in
                    if index > 0 { NotchSettingsChrome.hairline }
                    NotchSettingsRow("From " + DelegateParse.who(note.app, note.askerID, note.whereLabel, note.name),
                                     help: "Their own words, shown as they wrote them. Harbor never acts on a note.",
                                     detailLines: nil) {
                        Text(verbatim: "\(note.when)\n\(note.text)")
                    } control: {
                        NotchSettingsChrome.pill("Clear") { Task { await model.clearNote(note.id) } }
                    }
                }
                NotchSettingsChrome.hairline
                if clearingNotes {
                    NotchSettingsChrome.confirm("Clear every note?", message: "They can't be brought back.",
                        confirmTitle: "Clear all", destructive: true,
                        confirm: { clearingNotes = false; Task { await model.clearNote(nil) } },
                        cancel: { clearingNotes = false })
                } else {
                    NotchSettingsChrome.note("Notes are what people wrote. Harbor never acts on them.")
                    HStack { Spacer(); NotchSettingsChrome.dangerPill("Clear all…") { clearingNotes = true } }
                        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
                }
            }
        }
    }

    // MARK: Recent questions

    private var logCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            NotchSettingsChrome.groupTitle("Recent questions")
            NotchSettingsChrome.card {
                if state.log.isEmpty {
                    NotchSettingsRow("Nothing yet", help: "Every question and what Harbor said is listed here.") {
                        Text("Every question and what Harbor said shows here.")
                    }
                }
                ForEach(Array(state.log.prefix(Self.shownLog).enumerated()), id: \.element.id) { index, line in
                    if index > 0 { NotchSettingsChrome.hairline }
                    VStack(alignment: .leading, spacing: 3) {
                        Text(verbatim: [line.when, DelegateParse.who(line.app, line.askerID, "", line.name)]
                                .filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(.harbor(.footnote)).foregroundStyle(Theme.textMuted)
                        Text(verbatim: [line.kind, line.outcome].filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(.harbor(.body, weight: .medium)).foregroundStyle(Theme.textPrimary)
                        if !line.shared.isEmpty {
                            Text(verbatim: "Shared: \(line.shared)").font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        } else if !line.reason.isEmpty {
                            Text(verbatim: "Not shared: \(line.reason)").font(.harbor(.body))
                                .foregroundStyle(Theme.textSecondary)
                        }
                        if !line.note.isEmpty {
                            Text(verbatim: "Their note: \(line.note)").font(.harbor(.body))
                                .foregroundStyle(Theme.textSecondary).lineLimit(3)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 9)
                    .accessibilityElement(children: .combine)
                }
                if !state.log.isEmpty {
                    NotchSettingsChrome.hairline
                    if clearingLog {
                        NotchSettingsChrome.confirm("Clear Recent questions?", message: "The list is emptied. "
                            + "Notes and the people you allowed stay.", confirmTitle: "Clear all", destructive: true,
                            confirm: { clearingLog = false; Task { await model.clearLog() } },
                            cancel: { clearingLog = false })
                    } else {
                        HStack { Spacer(); NotchSettingsChrome.dangerPill("Clear all…") { clearingLog = true } }
                            .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 10)
                    }
                }
            }
        }
    }
}
