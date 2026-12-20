// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "HarborApp",
    platforms: [.macOS(.v14)],
    dependencies: [
        .package(url: "https://github.com/sparkle-project/Sparkle", from: "2.9.4"),
    ],
    targets: [
        .executableTarget(
            name: "HarborApp",
            dependencies: [
                .product(name: "Sparkle", package: "Sparkle"),
            ],
            path: "Sources/HarborApp",
            exclude: ["Resources"],
            // sqlite3: direct read of ~/Library/Messages/chat.db (Messages.app's
            // AppleScript API can't read message content, only chat names).
            linkerSettings: [.linkedLibrary("sqlite3")]
        ),
        .testTarget(
            name: "HarborAppTests",
            dependencies: ["HarborApp"],
            path: "Tests/HarborAppTests"
        ),
    ],
    swiftLanguageModes: [.v5]
)
