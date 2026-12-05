import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

// Draws the iPhone app icon: the same "Daybreak" mark as scripts/make_icon.swift (a gold sun
// rising out of the harbour mouth between two mint breakwater arms), but full bleed and opaque,
// because iOS applies its own rounded mask and App Store Connect rejects icons with alpha.
//
//   swift ios/scripts/make_ios_icon.swift ios/App/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png
//
// Geometry is authored on a 1024 grid (y down) and mapped to Core Graphics' y-up space.
let s: CGFloat = 1024
let cs = CGColorSpace(name: CGColorSpace.sRGB)!
guard let ctx = CGContext(data: nil, width: Int(s), height: Int(s), bitsPerComponent: 8, bytesPerRow: 0,
                          space: cs, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
    fatalError("Couldn't make a drawing context")
}
func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: s - y) }
func box(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect {
    CGRect(x: x, y: s - (y + h), width: w, height: h)
}
func color(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1) -> CGColor {
    CGColor(colorSpace: cs, components: [r, g, b, a])!
}

// Dark emerald background, edge to edge.
let bg = CGGradient(colorsSpace: cs, colors: [color(0.05, 0.13, 0.10), color(0.01, 0.03, 0.02)] as CFArray,
                    locations: [0, 1])!
ctx.drawLinearGradient(bg, start: CGPoint(x: s / 2, y: s), end: CGPoint(x: s / 2, y: 0), options: [])

let gold = color(1.0, 0.84, 0.45)
let mintHi = color(0.80, 0.98, 0.90)
let sea = color(0.45, 0.85, 0.68)
let teal = color(0.353, 0.816, 0.776, 0.8)

// Soft teal aurora behind the mark, brightest just above centre.
let glow = CGGradient(colorsSpace: cs, colors: [color(0.353, 0.816, 0.776, 0.16), color(0.353, 0.816, 0.776, 0)] as CFArray,
                      locations: [0, 1])!
ctx.drawRadialGradient(glow, startCenter: pt(512, 430), startRadius: 0, endCenter: pt(512, 430), endRadius: 520, options: [])

// The sun: upper half of a disc resting on the waterline.
let sun = CGMutablePath()
sun.addArc(center: pt(512, 548), radius: 170, startAngle: 0, endAngle: .pi, clockwise: false)
sun.closeSubpath()
ctx.addPath(sun)
ctx.setFillColor(gold)
ctx.fillPath()

// Its glow: one arc over the top, from 150° to 30°.
ctx.addArc(center: pt(512, 548), radius: 240, startAngle: 150 * .pi / 180, endAngle: 30 * .pi / 180, clockwise: true)
ctx.setLineWidth(34)
ctx.setLineCap(.round)
ctx.setStrokeColor(gold.copy(alpha: 0.6)!)
ctx.strokePath()

// The breakwater: two arms with the harbour mouth between them, mint fading to sea.
let arms = CGGradient(colorsSpace: cs, colors: [mintHi, sea] as CFArray, locations: [0, 1])!
for x in [CGFloat(226), 548] {
    let r = box(x, 584, 250, 68)
    ctx.saveGState()
    ctx.addPath(CGPath(roundedRect: r, cornerWidth: 34, cornerHeight: 34, transform: nil))
    ctx.clip()
    ctx.drawLinearGradient(arms, start: CGPoint(x: r.midX, y: r.maxY), end: CGPoint(x: r.midX, y: r.minY), options: [])
    ctx.restoreGState()
}

// The sun's reflection on the water inside.
ctx.addPath(CGPath(roundedRect: box(352, 696, 320, 56), cornerWidth: 28, cornerHeight: 28, transform: nil))
ctx.setFillColor(teal)
ctx.fillPath()

let out = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "AppIcon-1024.png")
guard let image = ctx.makeImage(),
      let destination = CGImageDestinationCreateWithURL(out as CFURL, UTType.png.identifier as CFString, 1, nil) else {
    fatalError("Couldn't render the icon")
}
CGImageDestinationAddImage(destination, image, nil)
guard CGImageDestinationFinalize(destination) else { fatalError("Couldn't write \(out.path)") }
print("wrote \(out.path)")
