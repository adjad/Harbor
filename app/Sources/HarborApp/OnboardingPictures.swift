import SwiftUI

// Pictures for the setup window, drawn in SwiftUI shapes (no bitmaps): Harbor's
// Daybreak mark, a small System Settings window showing where Full Disk Access's
// switch is, and a short note with an icon. 2026-12-17, the owner: show things
// with pictures instead of paragraphs, for people who aren't confident with a Mac.

/// The Daybreak mark (linux/packaging/harbor-icon.svg, a 1024 grid): a gold sun
/// rising over two mint breakwater arms on a night-sea green tile.
struct DaybreakMark: View {
    var size: CGFloat = 64

    var body: some View {
        Canvas { context, canvas in
            let k = canvas.width / 1024
            func r(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect {
                CGRect(x: x * k, y: y * k, width: w * k, height: h * k)
            }
            let tile = Path(roundedRect: r(48, 48, 928, 928), cornerRadius: 220 * k)
            context.fill(tile, with: .linearGradient(
                Gradient(colors: [OnboardingPalette.hex(0x14332c), OnboardingPalette.hex(0x0f2a27),
                                  OnboardingPalette.hex(0x030807)]),
                startPoint: CGPoint(x: 0, y: 0), endPoint: CGPoint(x: 0, y: canvas.height)))
            context.stroke(tile, with: .color(OnboardingPalette.hex(0x2a4a42)), lineWidth: 4 * k)
            // The sun's arc, then the sun.
            var arc = Path()
            arc.addArc(center: CGPoint(x: 512 * k, y: 548 * k), radius: 240 * k,
                       startAngle: .degrees(-150), endAngle: .degrees(-30), clockwise: false)
            context.stroke(arc, with: .color(OnboardingPalette.hex(0xa39960)),
                           style: StrokeStyle(lineWidth: 34 * k, lineCap: .round))
            var sun = Path()
            sun.addArc(center: CGPoint(x: 512 * k, y: 548 * k), radius: 170 * k,
                       startAngle: .degrees(180), endAngle: .degrees(0), clockwise: false)
            sun.closeSubpath()
            context.fill(sun, with: .color(OnboardingPalette.gold))
            let water = GraphicsContext.Shading.linearGradient(
                Gradient(colors: [OnboardingPalette.mintLight, OnboardingPalette.mint]),
                startPoint: CGPoint(x: 0, y: 584 * k), endPoint: CGPoint(x: 0, y: 652 * k))
            context.fill(Path(roundedRect: r(226, 584, 250, 68), cornerRadius: 34 * k), with: water)
            context.fill(Path(roundedRect: r(548, 584, 250, 68), cornerRadius: 34 * k), with: water)
            context.fill(Path(roundedRect: r(352, 696, 320, 56), cornerRadius: 28 * k),
                         with: .color(OnboardingPalette.hex(0x57b3af)))
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// A short line with an icon in a soft tile: a tip, an expectation, a heads-up.
/// `tint` gold for "good to know", mint for a tip.
struct OnboardingNote: View {
    let icon: String
    let text: String
    var tint: Color = OnboardingPalette.gold

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: icon).font(.system(size: 13, weight: .semibold)).foregroundStyle(tint)
                .frame(width: 24, height: 24)
                .background(Circle().fill(tint.opacity(0.14)))
                .accessibilityHidden(true)
            Text(text).font(.system(size: 13)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 3)
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .combine)
    }
}

/// The permissions asked later, only when a task needs them, as small labelled
/// icons instead of a paragraph.
struct OnboardingAskedLater: View {
    struct Item: Hashable { let icon: String; let name: String; let when: String }
    let items: [Item]

    var body: some View {
        HStack(spacing: 8) {
            ForEach(items, id: \.self) { item in
                // The name on the chip; when it is asked, on hover and to VoiceOver.
                Label(item.name, systemImage: item.icon)
                    .font(.system(size: 12.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                    .lineLimit(1)
                    .padding(.horizontal, 11).padding(.vertical, 7)
                    .background(Capsule().fill(Color.white.opacity(0.05)))
                    .overlay(Capsule().stroke(Theme.hairline))
                    .help(item.when)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("\(item.name): \(item.when)")
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// Where Full Disk Access / Files & Folders is configured, drawn as a small System
/// Settings window: on macOS 27.4+, Files & Folders with Harbor (ⓘ) and `+` protected
/// folders; earlier versions show Full Disk Access with Harbor's switch on. Not a
/// screenshot: plain shapes and words, so it stays true as macOS's look shifts.
struct SystemSettingsHint: View {
    /// Shown beside the picture, in order; the picture carries the same numbers.
    static var steps: [String] {
        if PrivacyNames.usesFilesAndFolders {
            return [
                "Click Open System Settings.",
                "In Files & Folders, click Harbor (ⓘ), then click +.",
                "Drag Messages, Mail, or Notes from Harbor's folder helper into the picker.",
                "Come back here. Harbor checks by itself.",
            ]
        }
        return [
            "Click Open System Settings.",
            "Find Harbor in the list.",
            "Turn its switch on. Your Mac may ask for your password.",
            "Come back here. Harbor checks by itself.",
        ]
    }

    /// The two moves made in System Settings itself, under the picture, numbered as on it.
    static var captions: [String] {
        PrivacyNames.usesFilesAndFolders
            ? ["Click Harbor (ⓘ) › +", "Drag folders from helper"]
            : ["Find Harbor", "Turn its switch on"]
    }

    var body: some View {
        let usesFolders = PrivacyNames.usesFilesAndFolders
        VStack(alignment: .leading, spacing: 8) {
            Group {
                if usesFolders {
                    foldersPicture.frame(width: 356, height: 124)
                } else {
                    fdaPicture.frame(width: 320, height: 122)
                }
            }
            HStack(spacing: 14) {
                ForEach(Array(Self.captions.enumerated()), id: \.offset) { index, line in
                    HStack(spacing: 6) {
                        badge(index + 1)
                        Text(line).font(.system(size: 12.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                    }
                }
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("How to allow \(PrivacyNames.fullDiskAccess): " + Self.steps.joined(separator: " "))
    }

    private func badge(_ number: Int) -> some View {
        Text("\(number)").font(.system(size: 11, weight: .bold, design: .rounded))
            .foregroundStyle(OnboardingPalette.onMint)
            .frame(width: 18, height: 18)
            .background(Circle().fill(OnboardingPalette.gold))
            .accessibilityHidden(true)
    }

    /// macOS 27.4+: System Settings › Files & Folders (with Harbor (ⓘ) › +) on the left,
    /// beside Harbor's floating Folder Helper dragging Messages/Mail/Notes into the picker.
    private var foldersPicture: some View {
        let window = Color(white: 0.16)
        let sidebar = Color(white: 0.12)
        let line = Color.white.opacity(0.10)
        return HStack(spacing: 8) {
            VStack(spacing: 0) {
                HStack(spacing: 4) {
                    ForEach([Color(red: 1, green: 0.37, blue: 0.34), Color(red: 1, green: 0.74, blue: 0.18),
                             Color(red: 0.16, green: 0.79, blue: 0.25)], id: \.self) { Circle().fill($0).frame(width: 6, height: 6) }
                    Spacer()
                }
                .padding(.horizontal, 8).frame(height: 16)
                HStack(spacing: 0) {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(0..<2, id: \.self) { _ in
                            HStack(spacing: 4) {
                                RoundedRectangle(cornerRadius: 2).fill(Color.white.opacity(0.18)).frame(width: 8, height: 8)
                                Capsule().fill(Color.white.opacity(0.13)).frame(width: 40, height: 4)
                            }
                        }
                        HStack(spacing: 4) {
                            Image(systemName: "hand.raised.fill").font(.system(size: 6.5)).foregroundStyle(.white)
                                .frame(width: 10, height: 10).background(RoundedRectangle(cornerRadius: 2.5).fill(Color.blue))
                            Text("Privacy").font(.system(size: 8, weight: .semibold)).foregroundStyle(.white)
                                .lineLimit(1).fixedSize()
                        }
                        .padding(.horizontal, 4).padding(.vertical, 2.5)
                        .background(RoundedRectangle(cornerRadius: 4).fill(Color.white.opacity(0.16)))
                        ForEach(0..<2, id: \.self) { _ in
                            HStack(spacing: 4) {
                                RoundedRectangle(cornerRadius: 2).fill(Color.white.opacity(0.18)).frame(width: 8, height: 8)
                                Capsule().fill(Color.white.opacity(0.13)).frame(width: 34, height: 4)
                            }
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 6).padding(.top, 6)
                    .frame(width: 74, alignment: .leading)
                    .frame(maxHeight: .infinity, alignment: .top)
                    .background(sidebar)
                    VStack(alignment: .leading, spacing: 0) {
                        HStack(spacing: 3) {
                            Image(systemName: "chevron.left").font(.system(size: 6.5, weight: .bold))
                            Text("Files & Folders").font(.system(size: 9.5, weight: .bold))
                        }
                        .foregroundStyle(.white).padding(.bottom, 6)
                        VStack(spacing: 0) {
                            otherRow(width: 42, usesFolders: true)
                            Rectangle().fill(line).frame(height: 0.5)
                            HStack(spacing: 5) {
                                DaybreakMark(size: 13)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text("Harbor").font(.system(size: 9, weight: .semibold)).foregroundStyle(.white)
                                    Text("Click (ⓘ), then +").font(.system(size: 6.5)).foregroundStyle(OnboardingPalette.mint)
                                }
                                Spacer(minLength: 2)
                                Image(systemName: "info.circle.fill").font(.system(size: 11))
                                    .foregroundStyle(OnboardingPalette.mint)
                                    .overlay(alignment: .bottomTrailing) {
                                        Image(systemName: "cursorarrow").font(.system(size: 11)).foregroundStyle(.white)
                                            .shadow(color: .black.opacity(0.7), radius: 1)
                                            .offset(x: 4, y: 8)
                                    }
                            }
                            .padding(.horizontal, 6).padding(.vertical, 5)
                            .background(OnboardingPalette.gold.opacity(0.12))
                            .overlay(RoundedRectangle(cornerRadius: 3).stroke(OnboardingPalette.gold, lineWidth: 1))
                            Rectangle().fill(line).frame(height: 0.5)
                            HStack(spacing: 4) {
                                Image(systemName: "plus").font(.system(size: 7, weight: .bold))
                                    .foregroundStyle(OnboardingPalette.onMint)
                                    .frame(width: 12, height: 12)
                                    .background(Circle().fill(OnboardingPalette.mint))
                                Text("Add Messages, Mail, Notes").font(.system(size: 7, weight: .medium))
                                    .foregroundStyle(Color.white.opacity(0.8))
                                    .lineLimit(1)
                                Spacer(minLength: 0)
                            }
                            .padding(.horizontal, 6).padding(.vertical, 5)
                            .background(OnboardingPalette.mint.opacity(0.10))
                        }
                        .background(RoundedRectangle(cornerRadius: 5).fill(Color.white.opacity(0.05)))
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 8).padding(.top, 6)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                }
            }
            .frame(width: 238, height: 124)
            .background(window)
            .clipShape(RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.white.opacity(0.18)))
            // Badge (1) sits right above Harbor's (ⓘ) button.
            .overlay(alignment: .topTrailing) { badge(1).offset(x: -8, y: 42) }

            // Mini floating Folder Helper panel showing draggable folder chips.
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 4) {
                    Image(systemName: "folder.badge.plus").font(.system(size: 8.5, weight: .semibold))
                        .foregroundStyle(OnboardingPalette.mint)
                    Text("Folder Helper").font(.system(size: 8.5, weight: .semibold)).foregroundStyle(.white)
                }
                .padding(.bottom, 1)
                ForEach(["Messages", "Mail", "Notes"], id: \.self) { folder in
                    let dragging = folder == "Messages"
                    HStack(spacing: 4) {
                        Image(systemName: "folder.fill").font(.system(size: 8))
                            .foregroundStyle(dragging ? OnboardingPalette.mint : Color.white.opacity(0.65))
                        Text(folder).font(.system(size: 8, weight: dragging ? .semibold : .regular))
                            .foregroundStyle(dragging ? .white : Color.white.opacity(0.75))
                        Spacer(minLength: 0)
                        if dragging {
                            Image(systemName: "arrow.left").font(.system(size: 7.5, weight: .bold))
                                .foregroundStyle(OnboardingPalette.mint)
                        }
                    }
                    .padding(.horizontal, 6).padding(.vertical, 3.5)
                    .background(RoundedRectangle(cornerRadius: 4)
                        .fill(dragging ? OnboardingPalette.mint.opacity(0.18) : Color.white.opacity(0.06)))
                    .overlay(RoundedRectangle(cornerRadius: 4)
                        .stroke(dragging ? OnboardingPalette.mint.opacity(0.6) : Color.white.opacity(0.10)))
                }
                Spacer(minLength: 0)
            }
            .padding(8)
            .frame(width: 110, height: 114, alignment: .topLeading)
            .background(Color(white: 0.14))
            .clipShape(RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).stroke(OnboardingPalette.mint.opacity(0.35)))
            // Badge (2) sits on the helper's draggable folder chip.
            .overlay(alignment: .topTrailing) { badge(2).offset(x: 5, y: -6) }
        }
        .accessibilityHidden(true)
    }

    private var fdaPicture: some View {
        let window = Color(white: 0.16)
        let sidebar = Color(white: 0.12)
        let line = Color.white.opacity(0.10)
        return VStack(spacing: 0) {
            // Title bar with its three buttons.
            HStack(spacing: 5) {
                ForEach([Color(red: 1, green: 0.37, blue: 0.34), Color(red: 1, green: 0.74, blue: 0.18),
                         Color(red: 0.16, green: 0.79, blue: 0.25)], id: \.self) { Circle().fill($0).frame(width: 7, height: 7) }
                Spacer()
            }
            .padding(.horizontal, 9).frame(height: 18)
            HStack(spacing: 0) {
                // The sidebar: a few grey rows, then Privacy & Security, picked.
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(0..<3, id: \.self) { _ in
                        HStack(spacing: 5) {
                            RoundedRectangle(cornerRadius: 2).fill(Color.white.opacity(0.18)).frame(width: 9, height: 9)
                            Capsule().fill(Color.white.opacity(0.13)).frame(width: 52, height: 5)
                        }
                    }
                    HStack(spacing: 5) {
                        Image(systemName: "hand.raised.fill").font(.system(size: 7)).foregroundStyle(.white)
                            .frame(width: 11, height: 11).background(RoundedRectangle(cornerRadius: 3).fill(Color.blue))
                        Text("Privacy & Security").font(.system(size: 8.5, weight: .semibold)).foregroundStyle(.white)
                            .lineLimit(1).fixedSize()
                    }
                    .padding(.horizontal, 4).padding(.vertical, 3)
                    .background(RoundedRectangle(cornerRadius: 4).fill(Color.white.opacity(0.16)))
                    ForEach(0..<2, id: \.self) { _ in
                        HStack(spacing: 5) {
                            RoundedRectangle(cornerRadius: 2).fill(Color.white.opacity(0.18)).frame(width: 9, height: 9)
                            Capsule().fill(Color.white.opacity(0.13)).frame(width: 44, height: 5)
                        }
                    }
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 7).padding(.top, 6)
                .frame(width: 118, alignment: .leading)
                .frame(maxHeight: .infinity, alignment: .top)
                .background(sidebar)
                // The page: Full Disk Access with Harbor's switch on.
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 3) {
                        Image(systemName: "chevron.left").font(.system(size: 7, weight: .bold))
                        Text("Full Disk Access").font(.system(size: 10, weight: .bold))
                    }
                    .foregroundStyle(.white).padding(.bottom, 7)
                    VStack(spacing: 0) {
                        otherRow(width: 46, usesFolders: false)
                        Rectangle().fill(line).frame(height: 0.5)
                        HStack(spacing: 6) {
                            DaybreakMark(size: 14)
                            Text("Harbor").font(.system(size: 9.5, weight: .semibold)).foregroundStyle(.white)
                            Spacer()
                            Capsule().fill(OnboardingPalette.mint).frame(width: 24, height: 13)
                                .overlay(alignment: .trailing) { Circle().fill(.white).frame(width: 11, height: 11).padding(1) }
                                .overlay(alignment: .bottomTrailing) {
                                    Image(systemName: "cursorarrow").font(.system(size: 15)).foregroundStyle(.white)
                                        .shadow(color: .black.opacity(0.6), radius: 1)
                                        .offset(x: 8, y: 13)
                                }
                        }
                        .padding(.horizontal, 7).padding(.vertical, 6)
                        .background(OnboardingPalette.gold.opacity(0.12))
                        .overlay(RoundedRectangle(cornerRadius: 3).stroke(OnboardingPalette.gold, lineWidth: 1))
                        Rectangle().fill(line).frame(height: 0.5)
                        otherRow(width: 58, usesFolders: false)
                    }
                    .background(RoundedRectangle(cornerRadius: 5).fill(Color.white.opacity(0.05)))
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 10).padding(.top, 7)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .background(window)
        .clipShape(RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.white.opacity(0.18)))
        // The numbers, where each step happens.
        .overlay(alignment: .topLeading) { badge(1).offset(x: 110, y: 75) }
        .overlay(alignment: .topLeading) { badge(2).offset(x: 304, y: 75) }
        .accessibilityHidden(true)
    }

    private func otherRow(width: CGFloat, usesFolders: Bool) -> some View {
        HStack(spacing: 6) {
            RoundedRectangle(cornerRadius: 3).fill(Color.white.opacity(0.2)).frame(width: 14, height: 14)
            Capsule().fill(Color.white.opacity(0.18)).frame(width: width, height: 5)
            Spacer()
            if usesFolders {
                Image(systemName: "info.circle").font(.system(size: 9)).foregroundStyle(Color.white.opacity(0.28))
            } else {
                Capsule().fill(Color.white.opacity(0.16)).frame(width: 24, height: 13)
                    .overlay(alignment: .leading) { Circle().fill(Color(white: 0.75)).frame(width: 11, height: 11).padding(1) }
            }
        }
        .padding(.horizontal, 7).padding(.vertical, 6)
    }
}

/// One permission as a picture tile: a large icon in the app's own colour, what it
/// lets Harbor do in a line or two, and its button at the bottom. Tiles sit side by
/// side, one per app, all as tall as the tallest.
struct OnboardingTile<Control: View>: View {
    let icon: String
    var tint: Color = OnboardingPalette.mint
    let title: String
    let detail: String
    /// Tighter chrome for informational tiles with no trailing control.
    var compact = false
    @ViewBuilder var control: () -> Control

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: compact ? 10 : 11) {
                Image(systemName: icon).font(.system(size: compact ? 16 : 19, weight: .medium))
                    .foregroundStyle(tint)
                    .frame(width: compact ? 34 : 38, height: compact ? 34 : 38)
                    .background(RoundedRectangle(cornerRadius: compact ? 9 : 11).fill(tint.opacity(0.14)))
                    .accessibilityHidden(true)
                Text(title).font(.system(size: compact ? 14.5 : 15.5, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.bottom, compact ? 7 : 8)
            Text(detail).font(.system(size: 12.5)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            if !compact {
                Spacer(minLength: 10)
            }
            control()
        }
        .padding(compact ? 12 : 14)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: compact ? 13 : 15).fill(OnboardingPalette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: compact ? 13 : 15).stroke(Theme.hairline))
    }
}
