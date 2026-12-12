import Foundation

// Pure checks for Google in Settings and the notch (GoogleAccountState.swift):
// when the notch shows its one Connect row, and how each account's merged
// status reads. No window, service or network.
@main
struct GoogleConnectChecks {
    static func check(_ condition: @autoclosure () -> Bool, _ message: String) {
        precondition(condition(), message)
    }

    static func status(_ json: String) -> GoogleStatus {
        GoogleStatus.parse(try! JSONSerialization.jsonObject(with: Data(json.utf8)) as! [String: Any])
    }

    static func row(_ email: String, _ state: String, _ message: String = "", detail: String = "") -> String {
        #"{"email":"\#(email)","state":"\#(state)","message":"\#(message)","detail":"\#(detail)","last_error":"","calendar_error":""}"#
    }

    static func main() {
        let builtinNoAccounts = status(#"{"accounts":[],"client_id":"","client_source":"builtin","consent_notice":"Google may warn that Harbor isn't verified yet."}"#)
        let builtinOneAccount = status(#"{"accounts":[\#(row("me@gmail.com", "connected", "Connected"))],"client_source":"builtin"}"#)
        let noClient = status(#"{"accounts":[],"client_id":"","client_source":"none"}"#)
        let userClient = status(#"{"accounts":[],"client_id":"mine.apps.googleusercontent.com","has_secret":true,"client_source":"user"}"#)
        let expiredOnly = status(#"{"accounts":[\#(row("me@gmail.com", "expired"))],"client_source":"builtin"}"#)

        // Notch: the Connect row is for a new user only.
        check(NotchGoogleVisibility.showsConnect(loaded: true, status: builtinNoAccounts, signInInProgress: false),
              "a new user with the built-in client sees Connect Google")
        check(NotchGoogleVisibility.showsConnect(loaded: true, status: userClient, signInInProgress: false),
              "a new user with their own client sees Connect Google")
        check(!NotchGoogleVisibility.showsConnect(loaded: true, status: builtinOneAccount, signInInProgress: false),
              "any connected account removes the notch Google row")
        check(!NotchGoogleVisibility.showsConnect(loaded: true, status: expiredOnly, signInInProgress: false),
              "an expired account is still an account: Reconnect lives in Settings")
        check(!NotchGoogleVisibility.showsConnect(loaded: true, status: noClient, signInInProgress: false),
              "no OAuth client: no row at all")
        check(!NotchGoogleVisibility.showsConnect(loaded: false, status: builtinNoAccounts, signInInProgress: false),
              "nothing shows before the first status read")
        check(NotchGoogleVisibility.showsConnect(loaded: true, status: builtinOneAccount, signInInProgress: true),
              "a sign-in started from the row keeps it until that sign-in ends")

        // Client source.
        check(builtinNoAccounts.canConnect && userClient.canConnect && !noClient.canConnect, "canConnect follows the source")
        check(builtinNoAccounts.userClientID.isEmpty, "the built-in client id is never the user's")
        check(userClient.userClientID == "mine.apps.googleusercontent.com" && userClient.hasSavedSecret, "user client parsed")
        check(status(#"{"accounts":[],"client_source":"surprise"}"#).clientSource == "none", "unknown source is none")
        check(status(#"{"accounts":[],"client_id":"legacy"}"#).clientSource == "user", "older backend: a saved id is the user's")

        // The unverified-app notice before the browser opens.
        check(GoogleConsentCopy.notice(builtinNoAccounts) == "Google may warn that Harbor isn't verified yet.",
              "built-in sign-in shows the unverified notice")
        check(GoogleConsentCopy.notice(status(#"{"accounts":[],"client_source":"builtin"}"#)) == GoogleConsentCopy.unverified,
              "the notice is shown even if the backend omits it")
        check(GoogleConsentCopy.notice(userClient).isEmpty, "the user's own client gets no Harbor notice")

        // The Disconnect confirmation says the other computers are signed out too, with Harbor's own app.
        let own = status(#"{"accounts":[{"email":"sam@example.com","state":"connected","client_source":"builtin"},{"email":"robin@example.org","state":"connected","client_source":"user"},{"email":"kim@example.net","state":"connected"}]}"#)
        check(own.accounts[0].disconnectNote == "Disconnecting also signs Harbor out of sam@example.com on your other "
              + "computers. You can connect it again there.", "built-in app: the other computers are named")
        check(own.accounts[1].disconnectNote.isEmpty && own.accounts[2].disconnectNote.isEmpty,
              "the person's own app, or a backend that doesn't say: nothing added")

        // One status line per account.
        let connected = builtinOneAccount.accounts[0]
        check(connected.statusLine == "Connected" && connected.reconnectTitle == nil, "connected")
        let expired = expiredOnly.accounts[0]
        check(expired.statusLine == "Sign-in expired" && expired.reconnectTitle == "Reconnect", "expired offers Reconnect")
        let setup = status(#"{"accounts":[\#(row("a@gmail.com", "needs_reconnect", "Reconnect to finish setup."))]}"#).accounts[0]
        check(setup.reconnectTitle == "Reconnect to finish setup" && setup.statusLine == "Reconnect to finish setup.",
              "older sign-ins get one Reconnect to finish setup")
        let attention = status(#"{"accounts":[\#(row("a@gmail.com", "attention", "Calendar isn't available for this account yet.", detail: "Turn on the Google Calendar API"))]}"#).accounts[0]
        check(attention.statusLine == "Needs attention: Calendar isn't available for this account yet.",
              "attention reads as one plain sentence")
        check(attention.reconnectTitle == nil && attention.detail == "Turn on the Google Calendar API",
              "attention keeps the raw detail for Advanced")

        // An older backend without the merged state still reads sensibly.
        let legacy = status(#"{"accounts":[{"email":"a@gmail.com","last_error":"","calendar_error":"Calendar refused"},{"email":"b@gmail.com","expired":true},{"email":"c@gmail.com"}]}"#)
        check(legacy.accounts.map(\.state) == [.attention, .expired, .connected], "legacy rows derive a state")

        // Workspace trouble is one section note; the account stays Connected.
        let workspaceDown = status(#"{"accounts":[\#(row("me@gmail.com", "connected", "Connected"))],"client_source":"builtin","workspace_note":{"message":"Google tools aren't running right now.","detail":"server exited"}}"#)
        check(workspaceDown.accounts[0].statusLine == "Connected", "Workspace trouble never changes a row")
        check(workspaceDown.workspaceNote == "Google tools aren't running right now." && workspaceDown.workspaceNoteDetail == "server exited",
              "Workspace trouble is parsed once for the section")
        check(builtinNoAccounts.workspaceNote.isEmpty, "no note without one")

        // A declined optional Workspace scope is a dismissible note, never a state.
        let declined = status(#"{"accounts":[{"email":"a@gmail.com","state":"connected","message":"Connected","note":"Some Google tools (Drive, Docs, Chat…) weren't shared. Reconnect to add them."}]}"#).accounts[0]
        check(declined.statusLine == "Connected" && declined.reconnectTitle == nil, "a declined scope keeps Connected")
        check(GoogleAccountNote.shows(declined, dismissed: nil) && GoogleAccountNote.shows(declined, dismissed: ""),
              "the note shows until dismissed")
        check(!GoogleAccountNote.shows(declined, dismissed: declined.note), "Not now hides that note")
        check(GoogleAccountNote.shows(declined, dismissed: "an older note"), "a different note shows again")
        check(!GoogleAccountNote.shows(connected, dismissed: nil), "no note, nothing to show")

        // Disconnect & erase note (Settings).
        let note = GoogleErase.note(account: "a@gmail.com", response: ["ok": true, "removed": ["a@gmail.com"],
            "erased": ["a@gmail.com": ["mail": "erased", "calendar": "erased 3", "mail_overviews": "erased", "proactive": "erased"]]])
        check(note.hasPrefix("Disconnected a@gmail.com and erased its mail"), "erase note names what was erased")
        let tasksNote = GoogleErase.note(account: "a@gmail.com", response: ["ok": true, "removed": ["a@gmail.com"],
            "erased": ["a@gmail.com": ["mail": "erased", "google_tasks": "erased 2"]]])
        check(tasksNote.contains("Google Tasks copy"), "erase note names the Google Tasks copy")
        // A part that failed to erase is named, never read as a complete erase.
        let tasksFailed = GoogleErase.note(account: "a@gmail.com", response: ["ok": false, "removed": ["a@gmail.com"],
            "erased": ["a@gmail.com": ["mail": "erased", "calendar": "erased 3", "mail_overviews": "erased",
                                       "proactive": "erased", "google_tasks": "failed: OSError"]]])
        check(tasksFailed.contains("Not confirmed erased: Google Tasks copy.") && !tasksFailed.contains("erased its mail, calendar events, to-dos and Google Tasks copy"),
              "a failed Google Tasks erase is called out")
        let otherFailed = GoogleErase.note(account: "a@gmail.com", response: ["ok": false, "removed": ["a@gmail.com"],
            "erased": ["a@gmail.com": ["mail": "erased", "calendar": "erased 3", "mail_overviews": "erased",
                                       "proactive": "erased", "daily_summary": "failed: OSError"]]])
        check(otherFailed.contains("Not confirmed erased: saved daily summary."), "any other failed part is called out too")
        let silentFailure = GoogleErase.note(account: "a@gmail.com", response: ["ok": false, "removed": ["a@gmail.com"], "erased": [String: Any]()])
        check(silentFailure.hasSuffix("Not confirmed erased: calendar events, mail, mail summary, to-dos."),
              "an erase that reports nothing names every part as not confirmed")
        let unnamedFailure = GoogleErase.note(account: "a@gmail.com", response: ["ok": false, "removed": ["a@gmail.com"],
            "erased": ["a@gmail.com": ["mail": "erased", "calendar": "erased 3", "mail_overviews": "erased", "proactive": "erased"]]])
        check(unnamedFailure.hasSuffix("Some local data may remain."), "an erase that is not ok never reads as complete")
        let oldService = GoogleErase.note(account: "a@gmail.com", response: ["ok": false, "removed": ["a@gmail.com"],
            "erased": ["a@gmail.com": ["mail": "erased", "calendar": "erased 3", "mail_overviews": "erased", "proactive": "failed: OSError"]]])
        check(oldService.hasSuffix("Not confirmed erased: to-dos."), "a part not reported by an older service is not named")

        // Google Tasks: its own line per account, never the account's state.
        check(connected.tasks == nil, "a service without Google Tasks shows no Tasks line")
        let tasksOn = status(#"{"accounts":[{"email":"a@gmail.com","state":"connected","tasks":"on","tasks_enabled":true,"tasks_message":"3 open tasks","tasks_lists":[{"id":"l1","title":"Errands","on":true},{"id":"l2","title":"Work","on":false}]}]}"#).accounts[0]
        check(tasksOn.statusLine == "Connected" && tasksOn.tasks?.state == .on, "Tasks parse beside a connected row")
        check(tasksOn.tasks?.lists.map(\.on) == [true, false] && tasksOn.tasks?.showsLists == true, "list choice parsed")
        check(tasksOn.tasks?.needsReconnect == false, "an account with Tasks on needs no reconnect")
        let tasksScope = status(#"{"accounts":[{"email":"a@gmail.com","state":"connected","tasks":"needs_reconnect","tasks_enabled":true,"tasks_message":"Reconnect to add Google Tasks."}]}"#).accounts[0]
        check(tasksScope.tasks?.needsReconnect == true && tasksScope.tasks?.message == "Reconnect to add Google Tasks.",
              "a missing Tasks scope asks for a reconnect, said plainly")
        check(tasksScope.reconnectTitle == nil, "the Tasks reconnect never changes the account's own state")
        let tasksOff = status(#"{"accounts":[{"email":"a@gmail.com","state":"connected","tasks":"off","tasks_enabled":false,"tasks_lists":[{"id":"l1","title":"A"},{"id":"l2","title":"B"}]}]}"#).accounts[0]
        check(tasksOff.tasks?.enabled == false && tasksOff.tasks?.showsLists == false, "lists hide while Tasks is off")

        print("Google connect checks passed")
    }
}
