import Foundation
import WakariCore
import WhisperKit

/// Local, on-device Whisper via WhisperKit (Core ML / Apple Neural Engine). Works on macOS and iOS.
///
/// Live text comes from WhisperKit's `AudioStreamTranscriber`, which re-decodes the unconfirmed tail
/// of the buffer roughly once a second and "confirms" segments once they're stable. On stop we decode
/// the remaining tail once more so the last words aren't lost.
@MainActor
public final class WhisperKitTranscriber: LiveTranscriber {
    public let engineName = "whisperkit"
    public let modelName: String
    public let language: String?
    public private(set) var status: TranscriberStatus = .notLoaded {
        didSet { onStatusChange?(status) }
    }
    public var onStatusChange: ((TranscriberStatus) -> Void)?
    public var vocabulary: [String] = []

    private let modelsFolder: URL
    private var whisperKit: WhisperKit?
    private var streamer: AudioStreamTranscriber?
    private var streamTask: Task<Void, Never>?
    private var latestState: AudioStreamTranscriber.State?
    private var prepareTask: Task<Void, Error>?

    /// - Parameters:
    ///   - modelName: a WhisperKit variant from `argmaxinc/whisperkit-coreml`, e.g. `openai_whisper-base.en`,
    ///     `openai_whisper-small.en`, `openai_whisper-large-v3-v20240930_turbo_632MB`.
    ///   - language: ISO code, or nil to auto-detect. `.en` models ignore this.
    ///   - modelsFolder: where models are downloaded.
    public init(modelName: String, language: String? = "en", modelsFolder: URL) {
        self.modelName = modelName
        self.language = language
        self.modelsFolder = modelsFolder
    }

    public func prepare() async throws {
        if whisperKit != nil { return }
        if let prepareTask { return try await prepareTask.value }
        let task = Task { @MainActor in
            do {
                try await self.loadModel()
            } catch {
                self.status = .failed(error.localizedDescription)
                throw error
            }
        }
        prepareTask = task
        defer { prepareTask = nil }
        try await task.value
    }

    private func loadModel() async throws {
        try FileManager.default.createDirectory(at: modelsFolder, withIntermediateDirectories: true)

        // Reuse a previously downloaded model if present so we work offline.
        let folder: URL
        if let local = Self.localModelFolder(named: modelName, in: modelsFolder) {
            folder = local
        } else {
            status = .downloading(progress: 0)
            folder = try await WhisperKit.download(variant: modelName, downloadBase: modelsFolder) { [weak self] progress in
                let fraction = progress.fractionCompleted
                Task { @MainActor in self?.status = .downloading(progress: fraction) }
            }
        }

        status = .loading
        let config = WhisperKitConfig(
            model: modelName,
            modelFolder: folder.path,
            verbose: false,
            logLevel: .error,
            prewarm: false,
            load: true,
            download: false
        )
        whisperKit = try await WhisperKit(config)
        status = .ready
    }

    /// HubApi stores models at `<base>/models/argmaxinc/whisperkit-coreml/<variant>`.
    static func localModelFolder(named name: String, in base: URL) -> URL? {
        let candidate = base
            .appendingPathComponent("models/argmaxinc/whisperkit-coreml", isDirectory: true)
            .appendingPathComponent(name, isDirectory: true)
        let encoder = candidate.appendingPathComponent("AudioEncoder.mlmodelc")
        return FileManager.default.fileExists(atPath: encoder.path) ? candidate : nil
    }

    /// English-only checkpoints have no language token, so never force one.
    private var isEnglishOnly: Bool { modelName.hasSuffix(".en") }

    private var decodingOptions: DecodingOptions {
        var options = baseDecodingOptions
        options.promptTokens = promptTokens
        return options
    }

    /// Whisper is conditioned on "previous text": giving it the names as a short prompt makes it
    /// spell them that way. Kept short, since long prompts can leak into the transcript.
    private var promptTokens: [Int]? {
        guard let tokenizer = whisperKit?.tokenizer else { return nil }
        let names = vocabulary.map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        guard !names.isEmpty else { return nil }
        let prompt = Self.prompt(for: names)
        let tokens = tokenizer.encode(text: " " + prompt).filter { $0 < tokenizer.specialTokens.specialTokenBegin }
        return tokens.isEmpty ? nil : Array(tokens.prefix(120))
    }

    static func prompt(for names: [String]) -> String {
        names.prefix(30).joined(separator: ", ") + "."
    }

    private var baseDecodingOptions: DecodingOptions {
        DecodingOptions(
            verbose: false,
            task: .transcribe,
            language: isEnglishOnly ? nil : language,
            temperature: 0,
            temperatureFallbackCount: 3,
            usePrefillPrompt: true,
            detectLanguage: !isEnglishOnly && language == nil,
            skipSpecialTokens: true,
            withoutTimestamps: false,
            wordTimestamps: false,
            chunkingStrategy: ChunkingStrategy.none
        )
    }

    public func start(onUpdate: @escaping @MainActor (TranscriptSnapshot) -> Void) async throws {
        try await prepare()
        guard let wk = whisperKit, let tokenizer = wk.tokenizer else {
            throw TranscriberError.notReady
        }
        guard await AudioProcessor.requestRecordPermission() else {
            throw TranscriberError.microphoneDenied
        }

        latestState = nil
        let streamer = AudioStreamTranscriber(
            audioEncoder: wk.audioEncoder,
            featureExtractor: wk.featureExtractor,
            segmentSeeker: wk.segmentSeeker,
            textDecoder: wk.textDecoder,
            tokenizer: tokenizer,
            audioProcessor: wk.audioProcessor,
            decodingOptions: decodingOptions,
            requiredSegmentsForConfirmation: 2,
            silenceThreshold: 0.3,
            useVAD: true
        ) { [weak self] _, newState in
            Task { @MainActor in
                guard let self else { return }
                self.latestState = newState
                onUpdate(Self.snapshot(from: newState))
            }
        }
        self.streamer = streamer
        // `startStreamTranscription` runs its loop until stopped, so keep it in a task.
        streamTask = Task.detached(priority: .userInitiated) { [weak self] in
            do {
                try await streamer.startStreamTranscription()
            } catch {
                Task { @MainActor in self?.status = .failed(error.localizedDescription) }
            }
        }
    }

    public func stop() async throws -> String {
        guard let wk = whisperKit, let streamer else { return "" }
        await streamer.stopStreamTranscription()
        await streamTask?.value
        streamTask = nil
        self.streamer = nil

        // Let any state callbacks already queued on the main actor land.
        await Task.yield()
        let state = latestState
        let confirmed = state?.confirmedSegments ?? []
        let tailStart = state?.lastConfirmedSegmentEndSeconds ?? 0

        // Decode everything after the last confirmed segment once more, to catch the final words.
        let samples = Array(wk.audioProcessor.audioSamples)
        var tail: [TranscriptionSegment] = state?.unconfirmedSegments ?? []
        if !samples.isEmpty {
            var options = decodingOptions
            options.clipTimestamps = [tailStart]
            if let results = try? await wk.transcribe(audioArray: samples, decodeOptions: options) {
                tail = results.flatMap(\.segments)
            }
        }
        wk.audioProcessor.purgeAudioSamples(keepingLast: 0)
        latestState = nil

        return Self.paragraphs(confirmed + tail)
    }

    /// Transcribe an audio file in one go (voice memos, tests). Not part of the live protocol.
    public func transcribeFile(_ url: URL) async throws -> String {
        try await prepare()
        guard let wk = whisperKit else { throw TranscriberError.notReady }
        let results = try await wk.transcribe(audioPath: url.path, decodeOptions: decodingOptions)
        let segments = results.flatMap(\.segments)
        if ProcessInfo.processInfo.environment["WAKARI_DEBUG_SEGMENTS"] != nil {
            for seg in segments { FileHandle.standardError.write(Data("[\(seg.start)-\(seg.end)] \(seg.text)\n".utf8)) }
        }
        return Self.paragraphs(segments)
    }

    public func unload() async {
        if streamer != nil { _ = try? await stop() }
        await whisperKit?.unloadModels()
        whisperKit = nil
        status = .notLoaded
    }

    // MARK: - Text helpers

    static func snapshot(from state: AudioStreamTranscriber.State) -> TranscriptSnapshot {
        let confirmed = paragraphs(state.confirmedSegments)
        var pending = clean(state.unconfirmedSegments.map(\.text).joined(separator: " "))
        // Start the pending text on a new paragraph if it follows a pause.
        if let last = state.confirmedSegments.last, let next = state.unconfirmedSegments.first,
           !confirmed.isEmpty, !pending.isEmpty, next.start - last.end >= Paragraphing.pause {
            pending = "\n\n" + pending
        }
        return TranscriptSnapshot(confirmed: confirmed, pending: pending, level: state.bufferEnergy.last ?? 0,
                                  levels: Array(state.bufferEnergy.suffix(28)))
    }

    /// Joins segments into readable paragraphs: a new paragraph after a pause, or once a paragraph
    /// gets long and a sentence has ended.
    static func paragraphs(_ segments: [TranscriptionSegment]) -> String {
        Paragraphing.join(segments.map { Paragraphing.Piece(text: clean($0.text), start: $0.start, end: $0.end) })
    }

    /// Strip Whisper's special tokens / non-speech markers and collapse whitespace.
    static func clean(_ text: String) -> String {
        var t = text
        // <|startoftranscript|>, <|0.00|>, etc.
        t = t.replacingOccurrences(of: "<\\|[^|]*\\|>", with: "", options: .regularExpression)
        // [BLANK_AUDIO], [Music], (silence) …
        t = t.replacingOccurrences(of: "\\[[A-Z_ ]+\\]", with: "", options: [.regularExpression, .caseInsensitive])
        t = t.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
        return t.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

public enum TranscriberError: LocalizedError {
    case notReady
    case microphoneDenied

    public var errorDescription: String? {
        switch self {
        case .notReady: "The speech model isn't loaded yet."
        case .microphoneDenied: "Microphone access is off. Turn it on in System Settings › Privacy & Security › Microphone."
        }
    }
}

