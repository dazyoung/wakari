// swift-tools-version: 6.0
import PackageDescription

// Layout (see README):
//   WakariCore          – pure Swift: capture model, Markdown rendering, inbox writer. Any Apple platform.
//   WakariTranscription – live speech-to-text behind a small protocol; WhisperKit implementation. macOS + iOS.
//   WakariSummary       – switchable summary providers (Claude API, Ollama). Any Apple platform.
//   WakariKnowledge     – read-only client for the knowledge core (topics, people). Any Apple platform.
//   WakariCaptureUI     – SwiftUI capture panel + view model. Written to compile on iOS/iPadOS too.
//   WakariCaptureMac    – the macOS menu bar shell: status item, floating panel, global hotkey.
let package = Package(
    name: "Wakari",
    platforms: [.macOS(.v14), .iOS(.v17)],
    products: [
        .library(name: "WakariCore", targets: ["WakariCore"]),
        .library(name: "WakariTranscription", targets: ["WakariTranscription"]),
        .library(name: "WakariSummary", targets: ["WakariSummary"]),
        .library(name: "WakariKnowledge", targets: ["WakariKnowledge"]),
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
        .target(name: "WakariSummary", dependencies: ["WakariCore"]),
        .target(name: "WakariKnowledge"),
        .target(name: "WakariCaptureUI", dependencies: ["WakariCore", "WakariTranscription", "WakariSummary", "WakariKnowledge"]),
        .executableTarget(
            name: "WakariCaptureMac",
            dependencies: ["WakariCore", "WakariTranscription", "WakariSummary", "WakariKnowledge", "WakariCaptureUI"],
            linkerSettings: [.linkedFramework("Carbon")]
        ),
        .testTarget(name: "WakariCoreTests", dependencies: ["WakariCore", "WakariSummary", "WakariKnowledge"]),
    ],
    swiftLanguageModes: [.v5]
)
