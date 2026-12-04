// Contract for Customize Harbor (app/Sources/HarborApp/WildcardTabs.swift): the
// persona to tabs mapping, the two-tab limit, the validator and the saved
// choice. Compiled with NotchTabChecks.swift, which calls wildcardTabsChecks.
// Pure logic on a throwaway defaults suite: never touches the person's settings.
import Foundation

func wildcardTabsChecks(_ check: (Bool, String) -> Void) {
    let suite = "harbor.checks.wildcard.\(UUID().uuidString)"
    let defaults = UserDefaults(suiteName: suite)!
    defer { defaults.removePersistentDomain(forName: suite) }
    // Ideate has a memory floor (24 GB). The checks pin the Mac's size so they give the same
    // answer on any machine, a small CI runner included.
    let gib: UInt64 = 1_073_741_824
    let roomy = 24 * gib

    // Seven top-level answers; every leaf belongs to one, none is lost.
    check(QuaysidePersonaGroup.allCases.count == 7, "seven top-level answers")
    check(QuaysidePersona.allCases.allSatisfy { $0.group.leaves.contains($0) }, "every answer sits in its group")
    check(Set(QuaysidePersona.allCases.map(\.rawValue)).count == QuaysidePersona.allCases.count, "persona ids are unique")
    check(QuaysidePersonaGroup.student.hasSubtypes && QuaysidePersonaGroup.builder.hasSubtypes
          && !QuaysidePersonaGroup.meetings.hasSubtypes && !QuaysidePersonaGroup.basics.hasSubtypes,
          "only Student and I build things ask a second question")
    check(QuaysidePersonaGroup.allCases.allSatisfy { !$0.title.isEmpty && !$0.subtitle.isEmpty }, "every group has words")
    check(QuaysidePersona.allCases.allSatisfy { !$0.title.isEmpty }, "every answer has a title")

    // Persona to tabs: at most two, only Meet, Study or Ideate, no repeats.
    let expected: [(QuaysidePersona, [NotchTab], IdeateKind?)] = [
        (.studentHighSchool, [.study], nil),
        (.studentCollege, [.study], nil),
        (.studentGrad, [.study, .meet], nil),
        (.builderUI, [.ideate], .ui),
        (.builderDebug, [.ideate], .debug),
        (.builderLearn, [.ideate, .study], .learn),
        (.builderGeneral, [.ideate], .general),
        (.builderElse, [.ideate], .script),
        (.meetings, [.meet], nil),
        (.manager, [.meet], nil),
        (.creator, [.ideate], .general),
        (.home, [], nil),
        (.basics, [], nil),
    ]
    check(expected.count == QuaysidePersona.allCases.count, "the mapping covers every persona")
    for (persona, tabs, kind) in expected {
        let suggested = persona.suggestedTabs(physicalMemory: roomy)
        check(suggested == tabs, "\(persona) suggests \(tabs)")
        check(persona.ideateKind(physicalMemory: roomy) == kind, "\(persona) starts Ideate as \(String(describing: kind))")
        check(suggested.count <= 2, "\(persona) suggests two tabs at most")
        check(suggested.allSatisfy(WildcardTabs.candidates.contains), "\(persona) suggests only wildcard tabs")
        check((persona.ideateKind(physicalMemory: roomy) != nil) == suggested.contains(.ideate),
              "\(persona): a variant exactly when Ideate is suggested")
        // 16 and 18 GB Macs: never Ideate, never its variant; the other tabs stay.
        for small in [16 * gib, 18 * gib] {
            check(persona.suggestedTabs(physicalMemory: small) == tabs.filter { $0 != .ideate },
                  "\(persona) on \(small / gib) GB suggests no Ideate")
            check(persona.ideateKind(physicalMemory: small) == nil, "\(persona) on \(small / gib) GB has no Ideate variant")
        }
        check(persona.suggestedTabs(physicalMemory: 0) == tabs, "\(persona): an unreadable size never hides Ideate")
        check(persona.suggestedTabs(physicalMemory: 64 * gib) == tabs, "\(persona) on 64 GB keeps Ideate")
    }

    // The validator: wildcard tabs only, once each, two at most, in order.
    check(WildcardTabs.validated([]) == [], "none is allowed")
    check(WildcardTabs.validated([.study, .study, .meet, .ideate]) == [.study, .meet], "dedupe, then two, in order")
    check(WildcardTabs.validated([.ask, .brief, .day, .research, .ideate]) == [.ideate], "Ask, Brief, Day and Research never join")
    check(WildcardTabs.validated([.ideate, .meet, .study]) == [.ideate, .meet], "the first two win")

    // Change: untick to free a slot; a third is refused.
    check(WildcardTabs.toggled(.ideate, in: [], physicalMemory: roomy) == [.ideate], "a free tab joins")
    check(WildcardTabs.toggled(.study, in: [.ideate]) == [.ideate, .study], "a second joins at the end")
    check(WildcardTabs.toggled(.meet, in: [.ideate, .study]) == [.ideate, .study], "a third is refused")
    check(!WildcardTabs.canAdd(.meet, to: [.ideate, .study]) && WildcardTabs.canAdd(.meet, to: [.ideate]), "canAdd follows the limit")
    check(WildcardTabs.toggled(.ideate, in: [.ideate, .study]) == [.study], "a chosen tab leaves")
    check(WildcardTabs.toggled(.ask, in: [.study]) == [.study], "a fixed tab can't be toggled")

    // The words: title, subtitle, state line and count for 0, 1 and 2 picked.
    check(WildcardTabs.rowTitle == "Extra tabs", "the row is called Extra tabs")
    check(WildcardTabs.rowSubtitle == "Add up to 2 tabs next to Ask, Brief and Day", "the subtitle says what it does and the limit")
    check(WildcardTabs.rowSubtitle.contains("\(WildcardTabs.maxCount)"), "the subtitle's number is the limit")
    check(WildcardTabs.stateLine([]) == "None added yet", "state line: none")
    check(WildcardTabs.stateLine([.ideate]) == "Ideate is on", "state line: one")
    check(WildcardTabs.stateLine([.study, .meet]) == "Study and Meet are on", "state line: two, in order")
    check(WildcardTabs.stateLine([.meet, .ideate]) == "Meet and Ideate are on", "state line follows the saved order")
    check(WildcardTabs.stateLine([.study, .meet, .ideate]) == "Study and Meet are on", "state line never names a third")
    check(WildcardTabs.countText([]) == "0 of 2" && WildcardTabs.countText([.meet]) == "1 of 2"
          && WildcardTabs.countText([.meet, .study]) == "2 of 2" && WildcardTabs.countText([.meet, .study, .ideate]) == "2 of 2",
          "count: 0 of 2, 1 of 2, 2 of 2")
    check(WildcardTabs.blockedNote(for: .ideate, physicalMemory: roomy) == "Remove one to add Ideate"
          && WildcardTabs.blockedNote(for: .study) == "Remove one to add Study", "blocked note names the tab")
    check(WildcardTabs.chipValue(.meet, in: [.meet]) == "on" && WildcardTabs.chipValue(.study, in: [.meet]) == "off", "chips say on or off")
    check(WildcardTabs.chipHint(.meet, in: [.meet]) == "Removes Meet from the tab strip"
          && WildcardTabs.chipHint(.study, in: [.meet]) == "Adds Study to the tab strip"
          && WildcardTabs.chipHint(.ideate, in: [.meet, .study], physicalMemory: roomy) == "Remove one to add Ideate",
          "chip hints say what a press does")

    // Pressing: the third is refused with the blocked note, never silently.
    check(WildcardTabs.press(.study, in: []) == WildcardTabs.Press(tabs: [.study], blockedNote: nil), "press adds when there is room")
    check(WildcardTabs.press(.meet, in: [.study]) == WildcardTabs.Press(tabs: [.study, .meet], blockedNote: nil), "the second joins at the end")
    check(WildcardTabs.press(.ideate, in: [.study, .meet], physicalMemory: roomy) == WildcardTabs.Press(tabs: [.study, .meet], blockedNote: "Remove one to add Ideate"),
          "a third is refused and reports the blocked note")
    let afterRemove = WildcardTabs.press(.study, in: [.study, .meet])
    check(afterRemove == WildcardTabs.Press(tabs: [.meet], blockedNote: nil), "pressing a picked tab removes it")
    let afterAdd = WildcardTabs.press(.ideate, in: afterRemove.tabs, physicalMemory: roomy)
    check(afterAdd == WildcardTabs.Press(tabs: [.meet, .ideate], blockedNote: nil), "after removing one, adding works and order is kept")
    check(WildcardTabs.press(.ask, in: [.study]) == WildcardTabs.Press(tabs: [.study], blockedNote: nil), "a fixed tab is ignored without a note")
    check(WildcardTabs.stateLine(afterAdd.tabs) == "Meet and Ideate are on", "the state line follows the press")

    // Below 24 GB Ideate never joins, says why, and one already chosen can still leave.
    check(WildcardTabs.ideateMinimumPhysicalBytes == 24 * gib, "Ideate's floor is 24 GB")
    for small in [16 * gib, 18 * gib] {
        let gb = small / gib
        check(!WildcardTabs.fits(.ideate, physicalMemory: small) && WildcardTabs.fits(.study, physicalMemory: small)
              && WildcardTabs.fits(.meet, physicalMemory: small), "\(gb) GB: only Ideate doesn't fit")
        check(!WildcardTabs.canAdd(.ideate, to: [], physicalMemory: small), "\(gb) GB: Ideate can't be added")
        check(WildcardTabs.toggled(.ideate, in: [.study], physicalMemory: small) == [.study], "\(gb) GB: a toggle doesn't add Ideate")
        check(WildcardTabs.press(.ideate, in: [], physicalMemory: small)
              == WildcardTabs.Press(tabs: [], blockedNote: "Ideate needs a Mac with 24 GB of memory or more"),
              "\(gb) GB: pressing Ideate says why, never silently")
        check(WildcardTabs.blockedNote(for: .ideate, physicalMemory: small) == WildcardTabs.ideateTooSmallNote
              && WildcardTabs.chipHint(.ideate, in: [], physicalMemory: small) == WildcardTabs.ideateTooSmallNote,
              "\(gb) GB: the tooltip and hint say why")
        check(WildcardTabs.press(.ideate, in: [.ideate, .meet], physicalMemory: small)
              == WildcardTabs.Press(tabs: [.meet], blockedNote: nil), "\(gb) GB: a chosen Ideate can be removed")
        check(WildcardTabs.press(.study, in: [], physicalMemory: small) == WildcardTabs.Press(tabs: [.study], blockedNote: nil),
              "\(gb) GB: Study still joins")
    }
    check(WildcardTabs.canAdd(.ideate, to: [], physicalMemory: roomy) && WildcardTabs.canAdd(.ideate, to: [], physicalMemory: 0),
          "24 GB, or an unreadable size: Ideate can be added")

    // The saved choice: unset keeps Meet and Study; an empty list is a real choice.
    check(WildcardTabs.chosen(defaults: defaults) == [.meet, .study] && !WildcardTabs.wasChosen(defaults: defaults),
          "never chosen: Meet and Study, so nothing changes for an existing install")
    check(WildcardTabs.set([.ideate, .study, .meet], defaults: defaults) == [.ideate, .study]
          && WildcardTabs.chosen(defaults: defaults) == [.ideate, .study] && WildcardTabs.wasChosen(defaults: defaults),
          "a choice is validated, saved and read back in order")
    check(defaults.stringArray(forKey: WildcardTabs.key) == ["ideate", "study"], "saved as ids, not numbers")
    WildcardTabs.set([], defaults: defaults)
    check(WildcardTabs.chosen(defaults: defaults) == [] && WildcardTabs.wasChosen(defaults: defaults), "none chosen stays none")
    defaults.set(["study", "nonsense", "study", "ask"], forKey: WildcardTabs.key)
    check(WildcardTabs.chosen(defaults: defaults) == [.study], "junk ids and repeats are dropped")
    defaults.set("study", forKey: WildcardTabs.key)
    check(WildcardTabs.chosen(defaults: defaults) == [.meet, .study], "a value of the wrong type counts as never chosen")
    check(WildcardTabs.ideateIsOn(defaults: defaults) == false, "Ideate is off when not chosen")
    check(WildcardTabs.key == "harbor.wildcardTabs" && QuaysidePersonaStore.ideateKindKey == "harbor.ideate.kind",
          "the saved keys are the ones the Ideate model and the plan name")

    // The persona store applies tabs and the Ideate variant together.
    defaults.removePersistentDomain(forName: suite)
    check(QuaysidePersonaStore.persona(defaults: defaults) == nil && QuaysidePersonaStore.ideateKind(defaults: defaults) == .general,
          "no persona and the general variant until chosen")
    QuaysidePersonaStore.choose(.builderDebug, defaults: defaults, physicalMemory: roomy)
    check(QuaysidePersonaStore.persona(defaults: defaults) == .builderDebug
          && QuaysidePersonaStore.ideateKind(defaults: defaults) == .debug
          && WildcardTabs.chosen(defaults: defaults) == [.ideate], "a builder gets Ideate and its variant")
    QuaysidePersonaStore.setIdeateKind(.script, defaults: defaults)
    check(QuaysidePersonaStore.ideateKind(defaults: defaults) == .script, "the variant can change later")
    QuaysidePersonaStore.choose(.studentGrad, defaults: defaults)
    check(WildcardTabs.chosen(defaults: defaults) == [.study, .meet]
          && QuaysidePersonaStore.ideateKind(defaults: defaults) == .script,
          "a persona without Ideate leaves the variant as it was")
    QuaysidePersonaStore.choose(.builderLearn, defaults: defaults, physicalMemory: 16 * gib)
    check(WildcardTabs.chosen(defaults: defaults) == [.study] && QuaysidePersonaStore.ideateKind(defaults: defaults) == .script,
          "a CS student on 16 GB gets Study only, and the Ideate variant is left alone")
    QuaysidePersonaStore.choose(.basics, defaults: defaults)
    check(WildcardTabs.chosen(defaults: defaults).isEmpty, "Just the basics: Ask, Brief and Day")
    defaults.set("bogus", forKey: QuaysidePersonaStore.personaKey)
    defaults.set("bogus", forKey: QuaysidePersonaStore.ideateKindKey)
    check(QuaysidePersonaStore.persona(defaults: defaults) == nil && QuaysidePersonaStore.ideateKind(defaults: defaults) == .general,
          "unknown saved ids fall back")

    // Words the step and the tour use.
    check(NotchTab.allCases.allSatisfy { !WildcardTabs.tourLine($0).isEmpty }, "every tab has a tour line")
    check(WildcardTabs.candidates.allSatisfy { !WildcardTabs.summary($0).isEmpty }, "every wildcard has a summary")
    check(WildcardTabs.studyDisclosure.contains("cloud") && WildcardTabs.studyDisclosure.contains("own")
          && WildcardTabs.studyDisclosure.contains("Study only"), "Study says its material is written in the cloud, with the person's key")
    check(WildcardTabs.meetNote.contains("asks for nothing"), "Meet asks for nothing in setup")

    // Live changes post a notification the strip listens for.
    var posted = 0
    let observer = NotificationCenter.default.addObserver(forName: .harborWildcardTabsChanged, object: nil, queue: nil) { _ in posted += 1 }
    WildcardTabs.set([.meet], defaults: defaults)
    QuaysidePersonaStore.setIdeateKind(.ui, defaults: defaults)
    NotificationCenter.default.removeObserver(observer)
    check(posted == 2, "changing the tabs or the variant tells the strip")
}
