import AppKit
import SwiftUI

/// The setup card's calendar picker: writable calendars, grouped by account, one
/// chosen. Settings › Brief chooses with chips of its own (NotchSettingsBrief).
struct DayCalendarPickerMenu: View {
    let choices: [DayCalendarChoice]
    @Binding var selection: String

    var body: some View {
        Picker(OnboardingCalendarSyncCard.pickerLabel, selection: $selection) {
            ForEach(DayCalendarChoices.groups(choices)) { group in
                Section(group.account) {
                    ForEach(group.choices) { choice in Text(choice.title).tag(choice.id) }
                }
            }
        }
        .labelsHidden()
        .fixedSize()
    }
}
