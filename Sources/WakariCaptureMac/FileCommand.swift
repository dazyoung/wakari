import Foundation
import WakariCaptureUI
import WakariCore
import WakariKnowledge
import WakariTranscription

/// `WakariCapture --transcribe <audio-file> [--topic "…"]`
/// Transcribes a file with the same model and writes it to the inbox, without any UI.
/// Handy for importing voice memos and for testing the pipeline without a microphone.
/// Override folders with `-inbox.folder <path>` and `WAKARI_MODELS_DIR=<path>`.
@MainActor
enum FileCommand {
    static func runIfRequested() -> Bool {
        let args = CommandLine.arguments
        guard let i = args.firstIndex(of: "--transcribe"), i + 1 < args.count else { return false }
        let file = URL(fileURLWithPath: args[i + 1])
        let topic = args.firstIndex(of: "--topic").flatMap { $0 + 1 < args.count ? args[$0 + 1] : nil }

        Task { @MainActor in
            let settings = CaptureSettings()
            let transcriber = WhisperKitTranscriber(modelName: settings.modelName, language: settings.language, modelsFolder: settings.modelsFolder)
            transcriber.onStatusChange = { status in
                FileHandle.standardError.write(Data("status: \(status)\n".utf8))
            }
            // Same name priming and correction as live capture, from the cached knowledge lists.
            let knowledge = KnowledgeCache(file: settings.knowledgeCacheFile).load()
            transcriber.vocabulary = settings.knowledgeURL.isEmpty ? [] : knowledge.vocabulary()
            do {
                let started = Date()
                let text = knowledge.correctingNames(in: try await transcriber.transcribeFile(file))
                let capture = Capture(
                    source: .dictation, startedAt: started, endedAt: Date(), topic: topic, transcript: text,
                    notes: "Imported from \(file.lastPathComponent)",
                    transcriptionEngine: transcriber.engineName, transcriptionModel: transcriber.modelName,
                    language: settings.modelName.hasSuffix(".en") ? "en" : settings.language,
                    device: "mac", captureApp: "wakari-capture/\(appVersion)"
                )
                let url = try InboxWriter(folder: settings.inboxFolder).write(capture)
                print(url.path)
                exit(0)
            } catch {
                FileHandle.standardError.write(Data("error: \(error.localizedDescription)\n".utf8))
                exit(1)
            }
        }
        return true
    }
}
