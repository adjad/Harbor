import AppKit
import CoreGraphics
import CoreImage
import Foundation

/// Pure in-process QR code renderer backed by CoreImage's `CIQRCodeGenerator`.
///
/// Matches `service/phone_gateway/qr.swift` (`inputCorrectionLevel = "M"`,
/// nearest-neighbor `.none` rendering, dark modules on a white field with a
/// 4-module quiet zone) without shelling out to `xcrun swift`, so consumer Macs
/// without Xcode Command Line Tools always render scannable pairing codes.
///
/// The input string contains a pairing secret and is never logged or persisted.
enum PhoneQRRenderer {
    static let quietZoneModules = 4
    private static let context = CIContext(options: [.useSoftwareRenderer: false])

    /// Render `payload` as a crisp dark-on-white `NSImage` suitable for scanning
    /// off Harbor's dark notch panel. Returns `nil` for empty or unencodable input.
    static func image(for payload: String, pixelSize: Int = 240) -> NSImage? {
        guard !payload.isEmpty, pixelSize > 0,
              let filter = CIFilter(name: "CIQRCodeGenerator") else { return nil }
        filter.setValue(Data(payload.utf8), forKey: "inputMessage")
        filter.setValue("M", forKey: "inputCorrectionLevel")
        guard let output = filter.outputImage else { return nil }

        let extent = output.extent.integral
        guard extent.width > 0, extent.height > 0,
              let baseCG = context.createCGImage(output, from: extent) else { return nil }

        let modules = max(baseCG.width, baseCG.height)
        let totalModules = modules + quietZoneModules * 2
        let scale = max(1, pixelSize / max(1, totalModules))
        let canvasSize = totalModules * scale

        guard let colorSpace = CGColorSpace(name: CGColorSpace.sRGB),
              let bitmap = CGContext(
                  data: nil,
                  width: canvasSize,
                  height: canvasSize,
                  bitsPerComponent: 8,
                  bytesPerRow: 0,
                  space: colorSpace,
                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
              ) else { return nil }

        // Solid white quiet zone around crisp black modules for reliable scanning.
        bitmap.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
        bitmap.fill(CGRect(x: 0, y: 0, width: canvasSize, height: canvasSize))
        bitmap.interpolationQuality = .none
        let inset = CGFloat(quietZoneModules * scale)
        let symbolRect = CGRect(
            x: inset,
            y: inset,
            width: CGFloat(modules * scale),
            height: CGFloat(modules * scale)
        )
        bitmap.draw(baseCG, in: symbolRect)

        guard let finalCG = bitmap.makeImage() else { return nil }
        return NSImage(cgImage: finalCG, size: NSSize(width: pixelSize, height: pixelSize))
    }
}
