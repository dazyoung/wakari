// swift-tools-version: 6.0
import PackageDescription

// Layout (see README):
//   WakariCore          – pure Swift: capture model, Markdown rendering, inbox writer. Any Apple platform.
//   WakariTranscription – live speech-to-text behind a small protocol; WhisperKit implementation. macOS + iOS.
//   WakariCaptureUI     – SwiftUI capture panel + view model. Written to compile on iOS/iPadOS too.
//   WakariCaptureMac    – the macOS menu bar shell: status item, floating panel, global hotkey.
let package = Package(
    name: "Wakari",
    platforms: [.macOS(.v14), .iOS(.v17)],
    products: [
        .library(name: "WakariCore", targets: ["WakariCore"]),
        .library(name: "WakariTranscription", targets: ["WakariTranscription"]),
        .library(name: "WakariCaptureUI", targets: ["WakariCaptureUI"]),
        .executable(name: "WakariCapture", targets: ["WakariCaptureMac"]),
    ],
    dependencies: [
        .package(url: "https://github.com/argmaxinc/WhisperKit", from: "1.1.0"),
    ],
    targets: [
        .target(name: "WakariCore"),
        .target(name: "WakariTranscription", dependencies: [
            "WakariCore",
            .product(name: "WhisperKit", package: "WhisperKit"),
        ]),
        .target(name: "WakariCaptureUI", dependencies: ["WakariCore", "WakariTranscription"]),
        .executableTarget(
            name: "WakariCaptureMac",
            dependencies: ["WakariCore", "WakariTranscription", "WakariCaptureUI"],
            linkerSettings: [.linkedFramework("Carbon")]
        ),
        .testTarget(name: "WakariCoreTests", dependencies: ["WakariCore"]),
    ],
    swiftLanguageModes: [.v5]
)
