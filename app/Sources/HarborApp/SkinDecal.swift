import SwiftUI

/// The skin's decal: Harbor's water, drawn faintly across the whole panel under
/// everything on it, in the skin's inks. Rows of short swells (the bars of
/// Harbor's mark) drift slowly sideways, each row the other way from the one
/// above, while a slow brightening passes down through them, once every ten
/// seconds. A swell moves about two points a second. With Reduce Motion it is
/// still. Decoration
/// only: hidden from VoiceOver and never in the way of a click.
struct SkinDecal: View {
    var skin: HarborSkin
    var animated: Bool

    /// How strongly the swells show over the black: a decal, not a picture.
    static let swellStrength: Double = 0.085
    /// The swells: rows this far apart, each bar this tall.
    static let rowGap: CGFloat = 26
    static let swellHeight: CGFloat = 6
    /// One row's bars as (length, gap after), repeated along the row.
    static let rowPattern: [(length: CGFloat, gap: CGFloat)] = [(46, 58), (28, 74), (62, 50), (36, 66)]
    /// A swell's drift, in points a second.
    static let driftSpeed: Double = 2
    /// The clock wraps here to keep the sums small: a whole number of drift cycles (a
    /// 420-point row at 2 points a second, 210 s) and of the ten-second brightening, so
    /// nothing jumps when it wraps.
    static let wrapSeconds: Double = 2100

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 15, paused: !animated)) { timeline in
            let time: TimeInterval? = animated ? timeline.date.timeIntervalSinceReferenceDate : nil
            Canvas { context, size in
                Self.drawSwells(&context, size: size, skin: skin, time: time)
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    /// The swells over the whole of `size`. Fainter toward the top, where the
    /// header and the first lines of a page are.
    static func drawSwells(_ context: inout GraphicsContext, size: CGSize, skin: HarborSkin, time: TimeInterval?) {
        let inks = skin.decal
        let colors = [skin.color(inks.light), skin.color(inks.deep)]
        let span = rowPattern.reduce(CGFloat(0)) { $0 + $1.length + $1.gap }
        let seconds = time.map { $0.truncatingRemainder(dividingBy: wrapSeconds) } ?? 0
        var row = 0
        var y = rowGap
        while y < size.height - swellHeight {
            let direction: Double = row % 2 == 0 ? 1 : -1
            // Each row starts a different way along its pattern, so bars never line up in columns.
            let start = CGFloat(row * 37 % Int(span))
            let drift = CGFloat((direction * driftSpeed * seconds).truncatingRemainder(dividingBy: Double(span)))
            let depth = 0.5 + 0.5 * Double(y / max(size.height, 1))
            let passing = time == nil ? 0.85 : 0.75 + 0.25 * sin(2 * .pi * (seconds / 10 - Double(y) / 180))
            let ink = colors[row % 2].opacity(swellStrength * depth * passing)
            var x = -span + (start + drift).truncatingRemainder(dividingBy: span)
            var index = 0
            while x < size.width {
                let bar = rowPattern[index % rowPattern.count]
                if x + bar.length > 0 {
                    context.fill(Path(roundedRect: CGRect(x: x, y: y, width: bar.length, height: swellHeight),
                                      cornerRadius: swellHeight / 2), with: .color(ink))
                }
                x += bar.length + bar.gap
                index += 1
            }
            y += rowGap
            row += 1
        }
    }
}
