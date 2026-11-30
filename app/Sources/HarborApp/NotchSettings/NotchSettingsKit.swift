import SwiftUI

// The pieces every notch settings section is built from. Settings live in the
// notch panel only: there is no Settings window. The panel is non-activating, so
// nothing here opens a sheet, an alert or a popup menu. A choice is a row of
// chips, a number is a stepper, a question ("Forget what Harbor learned?") is
// asked in the row itself (NotchSettingsChrome.confirm), and text is typed into
// NotchSettingsChrome.field, which the panel can focus like the Ask field.

/// How a line of status reads: plain, done, needs a look, or failed.
enum NotchSettingsTone {
    case plain, good, warn, bad

    var color: Color {
        switch self {
        case .plain: return Theme.textSecondary
        case .good: return Theme.textPrimary
        case .warn: return Theme.warn
        case .bad: return Theme.bad
        }
    }
}

/// One setting: its name and a line of detail on the left, its control on the
/// right. Beside its control while the words keep room to read; under them on the
/// narrowest panel or at large text, where a row would otherwise break words and
/// push its control off the edge, out of the scroll's reach.
struct NotchSettingsRow<Detail: View, Control: View>: View {
    let title: String
    let help: String
    /// Lines the detail may take before it truncates. Nil never truncates.
    var detailLines: Int? = 2
    @ViewBuilder var detail: Detail
    @ViewBuilder var control: Control

    init(_ title: String, help: String, detailLines: Int? = 2,
         @ViewBuilder detail: () -> Detail, @ViewBuilder control: () -> Control) {
        self.title = title
        self.help = help
        self.detailLines = detailLines
        self.detail = detail()
        self.control = control()
    }

    var body: some View {
        let label = VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.harbor(.reading, weight: .medium)).foregroundStyle(Theme.textPrimary)
            detail.font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                .lineLimit(detailLines).truncationMode(.middle)
                .fixedSize(horizontal: false, vertical: detailLines == nil)
        }
        .help(help)
        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .center, spacing: 12) {
                label.frame(minWidth: 150, idealWidth: 150, alignment: .leading)
                Spacer(minLength: 12)
                control
            }
            VStack(alignment: .leading, spacing: 8) {
                label
                control
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        .accessibilityElement(children: .contain)
    }
}

extension NotchSettingsRow where Control == EmptyView {
    /// A row that only says something: no control.
    init(_ title: String, help: String, detailLines: Int? = 2, @ViewBuilder detail: () -> Detail) {
        self.init(title, help: help, detailLines: detailLines, detail: detail, control: { EmptyView() })
    }
}

/// The card, hairline, pills, fields and inline questions the settings sections
/// and the permission page share.
enum NotchSettingsChrome {
    /// A row's horizontal padding inside a card; loose lines under a row match it.
    static let inset: CGFloat = 14

    /// A card: rows separated by hairlines.
    static func card<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(spacing: 0) { content() }
            .background(RoundedRectangle(cornerRadius: 14).fill(Theme.raised))
            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.hairline, lineWidth: 1))
            .clipShape(RoundedRectangle(cornerRadius: 14))
    }

    static var hairline: some View { Rectangle().fill(Theme.hairline).frame(height: 1) }

    /// The name of a group of cards within a section ("On this Mac", "Cloud").
    static func groupTitle(_ title: String) -> some View {
        Text(title).font(.harbor(.footnote, weight: .semibold)).foregroundStyle(Theme.textMuted)
            .textCase(.uppercase).tracking(0.6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 4).padding(.top, 4)
            .accessibilityAddTraits(.isHeader)
    }

    /// A loose line inside a card, under the row it belongs to: an error, a
    /// caveat, what a change will send off the Mac. Never truncates.
    static func note(_ text: String, tone: NotchSettingsTone = .plain) -> some View {
        Text(text).font(.harbor(.footnote)).foregroundStyle(tone.color)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, inset).padding(.bottom, 10)
    }

    /// How the page closes, so it can be found at a glance. Esc does the same.
    static func doneButton(action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text("Done").font(.harbor(.callout, weight: .semibold)).foregroundStyle(Color.black)
                .padding(.horizontal, 14).padding(.vertical, 5)
                .background(Capsule().fill(Color.white))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
    }

    /// The way back from a page inside a section ("Models" from Cloud).
    static func backButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Image(systemName: "chevron.left").font(.harbor(size: 10, weight: .semibold))
                    .accessibilityHidden(true)
                Text(title).font(.harbor(.body, weight: .medium))
            }
            .foregroundStyle(Theme.textSecondary)
            .padding(.horizontal, 10).padding(.vertical, 5)
            .frame(minHeight: Theme.iconButtonSize)
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
        .accessibilityLabel("Back to \(title)")
    }

    /// A tab chip: filled with a checkmark when picked, an outline with a plus when not.
    static func tabChipLabel(_ title: String, on: Bool) -> some View {
        HStack(spacing: 5) {
            Image(systemName: on ? "checkmark" : "plus").font(.harbor(size: 10, weight: .bold))
                .accessibilityHidden(true)
            Text(title).font(.harbor(.body, weight: on ? .semibold : .regular))
        }
        .foregroundStyle(on ? Color.black : Theme.textSecondary)
        .padding(.horizontal, 12).padding(.vertical, 5)
        .frame(minHeight: Theme.iconButtonSize)
        .background(Capsule().fill(on ? Color(white: 0.95) : Color.clear))
        .overlay(Capsule().strokeBorder(on ? Color.clear : Theme.chipStroke, lineWidth: 1))
        .contentShape(Capsule())
    }

    /// A button. `primary` brightens the words; it is not a selected state (see `choice`).
    static func pill(_ title: String, primary: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.harbor(.body)).foregroundStyle(primary ? Theme.textPrimary : Theme.textSecondary)
                .padding(.horizontal, 12).padding(.vertical, 5)
                .frame(minHeight: Theme.iconButtonSize)
                .background(Capsule().fill(Theme.chipFill))
                .overlay(Capsule().strokeBorder(Theme.chipStroke, lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
    }

    /// A button that removes or erases something.
    static func dangerPill(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.harbor(.body)).foregroundStyle(Theme.bad)
                .padding(.horizontal, 12).padding(.vertical, 5)
                .frame(minHeight: Theme.iconButtonSize)
                .background(Capsule().fill(Theme.chipFill))
                .overlay(Capsule().strokeBorder(Theme.bad.opacity(0.45), lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
    }

    /// One of a set of choices, in place of a popup menu: filled when chosen.
    /// VoiceOver hears it as selected, not only sees it.
    static func choice(_ title: String, chosen: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).lineLimit(1).font(.harbor(.body, weight: chosen ? .semibold : .regular))
                .foregroundStyle(chosen ? Color.black : Theme.textSecondary)
                .padding(.horizontal, 12).padding(.vertical, 5)
                .frame(minHeight: Theme.iconButtonSize)
                .background(Capsule().fill(chosen ? Color(white: 0.95) : Theme.chipFill))
                .overlay(Capsule().strokeBorder(chosen ? Color.clear : Theme.chipStroke, lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
    }

    /// A text field the panel can type into. `secure` hides what is typed (an API
    /// key). `label` is what VoiceOver calls it; the placeholder is only a hint.
    static func field(_ placeholder: String, text: Binding<String>, label: String,
                      width: CGFloat? = 260, secure: Bool = false, monospaced: Bool = false) -> some View {
        Group {
            if secure {
                SecureField(placeholder, text: text)
            } else {
                TextField(placeholder, text: text)
            }
        }
        .textFieldStyle(.plain)
        .font(.harbor(.body, design: monospaced ? .monospaced : .default))
        .foregroundStyle(Theme.textPrimary)
        .autocorrectionDisabled()
        .padding(.horizontal, 9).padding(.vertical, 5)
        .frame(minHeight: Theme.iconButtonSize)
        .frame(width: width.map { $0 * Theme.textScale })
        .frame(maxWidth: width == nil ? .infinity : nil)
        .background(RoundedRectangle(cornerRadius: 8).fill(Theme.chipFill))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Theme.chipStroke, lineWidth: 1))
        .accessibilityLabel(label)
    }

    /// A number with a step down and a step up, in place of a system stepper.
    /// A nil action dims that side (the end of the range).
    static func stepper(_ value: String, label: String,
                        decrease: (() -> Void)?, increase: (() -> Void)?) -> some View {
        HStack(spacing: 0) {
            stepButton("minus", "Decrease \(label)", action: decrease)
            Text(value).font(.harbor(.body, weight: .medium)).monospacedDigit()
                .foregroundStyle(Theme.textPrimary)
                .frame(minWidth: 58 * Theme.textScale)
                .accessibilityLabel("\(label), \(value)")
            stepButton("plus", "Increase \(label)", action: increase)
        }
        .padding(1)
        .background(Capsule().fill(Theme.chipFill))
        .overlay(Capsule().strokeBorder(Theme.chipStroke, lineWidth: 1))
        .fixedSize()
    }

    private static func stepButton(_ symbol: String, _ label: String, action: (() -> Void)?) -> some View {
        Button { action?() } label: {
            Image(systemName: symbol).font(.harbor(size: Theme.iconGlyphSize, weight: .semibold))
                .foregroundStyle(Theme.textPrimary)
                .frame(width: Theme.iconButtonSize + 4, height: Theme.iconButtonSize)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(action == nil)
        .opacity(action == nil ? 0.35 : 1)
        .accessibilityLabel(label)
    }

    /// A question asked in place, where a window would raise an alert: what will
    /// happen, the button that does it, and Cancel. The message never truncates.
    static func confirm(_ title: String, message: String, confirmTitle: String, destructive: Bool = false,
                        confirm: @escaping () -> Void, cancel: @escaping () -> Void) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).font(.harbor(.reading, weight: .medium)).foregroundStyle(Theme.textPrimary)
            Text(message).font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                .lineLimit(nil).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 6) {
                if destructive {
                    dangerPill(confirmTitle, action: confirm)
                } else {
                    pill(confirmTitle, primary: true, action: confirm)
                }
                pill("Cancel", action: cancel).keyboardShortcut(.cancelAction)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, inset).padding(.vertical, 11)
        .accessibilityElement(children: .contain)
    }

    /// A status word with its symbol ("Connected", "Status unknown"). The symbol is
    /// decoration: the words carry the state.
    static func status(_ text: String, symbol: String, tone: NotchSettingsTone = .plain) -> some View {
        HStack(spacing: 5) {
            Image(systemName: symbol).font(.harbor(size: Theme.iconGlyphSize, weight: .medium))
                .accessibilityHidden(true)
            Text(text).font(.harbor(.body))
        }
        .foregroundStyle(tone.color)
        .fixedSize(horizontal: false, vertical: true)
    }

    /// A thin bar for a known fraction (a scan, memory in use).
    static func progress(_ fraction: Double, width: CGFloat = 110) -> some View {
        let clamped = min(max(fraction, 0), 1)
        return Capsule().fill(Theme.controlFill).frame(width: width, height: 5)
            .overlay(alignment: .leading) {
                Capsule().fill(Theme.textPrimary).frame(width: max(5, width * clamped), height: 5)
            }
            .accessibilityHidden(true)
    }

    /// Work in flight with no fraction to show.
    static var spinner: some View {
        ProgressView().controlSize(.small).tint(Theme.textSecondary)
            .accessibilityLabel("Working")
    }
}

/// Settings' switch: a bright track with a dark knob when on, grey when off.
/// The amber variant is for a switch that widens what Harbor does (Full access).
struct NotchSwitch: ToggleStyle {
    var amber = false
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        let on = configuration.isOn
        return Button { configuration.isOn.toggle() } label: {
            Capsule()
                .fill(on ? (amber ? Theme.warn : Color(white: 0.95)) : Theme.controlFill)
                .frame(width: 38, height: 22)
                .overlay(alignment: on ? .trailing : .leading) {
                    Circle().fill(on ? Color.black : Theme.textMuted)
                        .frame(width: 18, height: 18).padding(2)
                }
                .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: on)
                .opacity(isEnabled ? 1 : 0.45)
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityRepresentation { Toggle(isOn: configuration.$isOn) { configuration.label }.toggleStyle(.switch) }
    }
}

extension Notification.Name {
    /// Posted after the settings section to show was saved (QuickSettingsSection.save),
    /// so settings already on screen move to it: a deep link to "Models" or "Google".
    static let harborSettingsSectionChanged = Notification.Name("harborSettingsSectionChanged")
}
