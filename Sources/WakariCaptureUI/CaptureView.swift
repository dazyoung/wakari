import SwiftUI
import WakariCore
import WakariTranscription

/// The capture panel: live transcript on the left, notes on the right.
/// Plain SwiftUI so it can be reused on iPhone/iPad (where it would stack vertically).
public struct CaptureView: View {
    @ObservedObject var model: CaptureModel
    var hotkeyLabel: String
    var reveal: (URL) -> Void
    var openSettings: () -> Void

    public init(model: CaptureModel, hotkeyLabel: String, reveal: @escaping (URL) -> Void, openSettings: @escaping () -> Void) {
        self.model = model
        self.hotkeyLabel = hotkeyLabel
        self.reveal = reveal
        self.openSettings = openSettings
    }

    public var body: some View {
        VStack(spacing: 10) {
            header
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 10) {
                    transcriptPane.frame(minWidth: 280)
                    notesPane.frame(minWidth: 220)
                }
                VStack(spacing: 10) {
                    transcriptPane
                    notesPane
                }
            }
            footer
        }
        .padding(12)
    }

    // MARK: Header

    private var header: some View {
        HStack(spacing: 10) {
            recordButton
            TextField("Topic (optional)", text: $model.topic)
                .textFieldStyle(.roundedBorder)
            timer
        }
    }

    private var recordButton: some View {
        Button(action: model.toggle) {
            HStack(spacing: 6) {
                Image(systemName: model.isRecording ? "stop.fill" : "mic.fill")
                Text(buttonTitle)
            }
            .frame(minWidth: 84)
        }
        .buttonStyle(.borderedProminent)
        .tint(model.isRecording ? .red : .accentColor)
        .disabled(model.phase == .starting || model.phase == .finishing)
        .help("Start or stop dictation (\(hotkeyLabel))")
    }

    private var buttonTitle: String {
        switch model.phase {
        case .idle: "Record"
        case .starting: "Starting…"
        case .recording: "Stop"
        case .finishing: "Saving…"
        }
    }

    @ViewBuilder private var timer: some View {
        if let start = model.startedAt, model.isRecording {
            TimelineView(.periodic(from: start, by: 1)) { ctx in
                Text(Self.elapsed(from: start, to: ctx.date))
                    .monospacedDigit()
                    .foregroundStyle(.red)
            }
            LevelMeter(level: model.snapshot.level).frame(width: 36, height: 10)
        }
    }

    static func elapsed(from: Date, to: Date) -> String {
        let s = max(0, Int(to.timeIntervalSince(from)))
        return String(format: "%d:%02d", s / 60, s % 60)
    }

    // MARK: Panes

    private var transcriptPane: some View {
        GroupBox {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading) {
                        transcriptText
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .textSelection(.enabled)
                        Color.clear.frame(height: 1).id("end")
                    }
                }
                .onChange(of: model.snapshot) {
                    proxy.scrollTo("end", anchor: .bottom)
                }
            }
            .frame(minHeight: 180)
        } label: {
            Label("Transcript", systemImage: "waveform")
        }
    }

    private var transcriptText: Text {
        let s = model.snapshot
        if s.confirmed.isEmpty && s.pending.isEmpty {
            return Text(placeholder).foregroundColor(.secondary)
        }
        var t = Text(s.confirmed)
        if !s.pending.isEmpty {
            t = t + Text((s.confirmed.isEmpty ? "" : " ") + s.pending).foregroundColor(.secondary)
        }
        return t
    }

    private var placeholder: String {
        switch model.phase {
        case .recording: return "Listening…"
        case .starting: return "Starting microphone…"
        case .finishing: return "Finishing transcript…"
        case .idle:
            switch model.transcriberStatus {
            case .downloading(let p): return "Downloading speech model… \(Int(p * 100))%"
            case .loading: return "Loading speech model…"
            case .failed(let msg): return "Speech model failed to load: \(msg)"
            case .ready, .notLoaded: return "Press \(hotkeyLabel) or Record and start talking."
            }
        }
    }

    private var notesPane: some View {
        GroupBox {
            TextEditor(text: $model.notes)
                .font(.body)
                .scrollContentBackground(.hidden)
                .frame(minHeight: 180)
        } label: {
            Label("Notes", systemImage: "square.and.pencil")
        }
    }

    // MARK: Footer

    private var footer: some View {
        HStack(spacing: 8) {
            if let error = model.errorMessage {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                Text(error).lineLimit(2).font(.caption)
            } else if let url = model.lastSaved {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                Text("Saved \(url.lastPathComponent)").lineLimit(1).truncationMode(.middle).font(.caption)
                Button("Show") { reveal(url) }.buttonStyle(.link).font(.caption)
            } else {
                Text(statusLine).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer()
            if model.isRecording {
                Button("Discard", role: .destructive, action: model.discard).font(.caption)
            }
            Button(action: openSettings) { Image(systemName: "gearshape") }
                .buttonStyle(.borderless)
                .help("Settings")
        }
    }

    private var statusLine: String {
        let short = model.modelName.replacingOccurrences(of: "openai_whisper-", with: "")
        switch model.transcriberStatus {
        case .ready: return "Whisper \(short) · on-device · saves to \(model.settings.inboxFolder.path)"
        case .notLoaded: return "Whisper \(short) · loads when needed"
        case .downloading(let p): return "Downloading Whisper \(short)… \(Int(p * 100))%"
        case .loading: return "Loading Whisper \(short)…"
        case .failed: return "Model failed to load. Check Settings."
        }
    }
}

struct LevelMeter: View {
    var level: Float
    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.secondary.opacity(0.2))
                Capsule().fill(Color.red.opacity(0.8))
                    .frame(width: geo.size.width * CGFloat(min(max(level, 0), 1)))
            }
        }
        .animation(.linear(duration: 0.1), value: level)
    }
}
