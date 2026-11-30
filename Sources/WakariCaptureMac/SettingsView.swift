import AppKit
import SwiftUI
import WakariCaptureUI
import WakariSummary

struct SettingsView: View {
    @ObservedObject var settings: CaptureSettings
    @ObservedObject var shortcut: ShortcutSettings
    var onChange: () -> Void
    var onDone: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            form
            Divider()
            footer
        }
        // A grouped Form scrolls, so it has no natural height: give it one or the window collapses to its title bar.
        .frame(minWidth: 480, idealWidth: 520, minHeight: 420, idealHeight: 640)
    }

    /// There is no Save button: every change is stored immediately. Say so, and confirm each save.
    private var footer: some View {
        HStack {
            TimelineView(.periodic(from: .now, by: 0.5)) { ctx in
                if let saved = settings.lastSavedAt, ctx.date.timeIntervalSince(saved) < 2.5 {
                    Label("Saved", systemImage: "checkmark.circle.fill")
                        .foregroundStyle(.green)
                } else {
                    Text("Changes are saved automatically.")
                        .foregroundStyle(.secondary)
                }
            }
            .font(.callout)
            Spacer()
            Button("Done", action: onDone)
                .keyboardShortcut(.defaultAction)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
    }

    private var form: some View {
        Form {
            Section("Inbox") {
                LabeledContent("Folder") {
                    HStack {
                        Text(settings.inboxFolder.path)
                            .lineLimit(1).truncationMode(.middle)
                            .foregroundStyle(.secondary)
                        Button("Choose…", action: chooseFolder)
                        Button("Show") { NSWorkspace.shared.open(settings.inboxFolder) }
                    }
                }
            }
            Section("Transcription (on-device Whisper)") {
                Picker("Model", selection: $settings.modelName) {
                    ForEach(CaptureSettings.modelChoices, id: \.id) { choice in
                        Text(choice.label).tag(choice.id)
                    }
                }
                Picker("Language", selection: languageBinding) {
                    Text("English").tag("en")
                    Text("Auto-detect").tag("")
                }
                .disabled(settings.modelName.hasSuffix(".en"))
                Picker("Free memory after", selection: $settings.unloadAfterIdleMinutes) {
                    Text("5 minutes idle").tag(5)
                    Text("15 minutes idle").tag(15)
                    Text("1 hour idle").tag(60)
                    Text("Never").tag(0)
                }
                Text("Models download once to ~/Library/Application Support/Wakari/Models. Audio never leaves this Mac.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Summaries") {
                Picker("Generate with", selection: $settings.summaryProvider) {
                    ForEach(SummaryProvider.allCases) { Text($0.label).tag($0) }
                }
                switch settings.summaryProvider {
                case .claude:
                    SecureField("Anthropic API key", text: $settings.anthropicAPIKey, prompt: Text("sk-ant-…"))
                    TextField("Model", text: $settings.claudeModel, prompt: Text(ClaudeSummarizer.defaultModel))
                    Text("The transcript and typed notes are sent to Anthropic to write the summary. Audio and attachments are not. The key is stored in your Keychain.")
                        .font(.caption).foregroundStyle(.secondary)
                case .ollama:
                    TextField("Server", text: $settings.ollamaURL, prompt: Text(OllamaSummarizer.defaultURL.absoluteString))
                    TextField("Model", text: $settings.ollamaModel, prompt: Text(OllamaSummarizer.defaultModel))
                    Text("Runs on your own machine with Ollama, so nothing leaves it. Pull the model first, e.g. `ollama pull \(settings.ollamaModel)`.")
                        .font(.caption).foregroundStyle(.secondary)
                case .off:
                    Text("Captures are saved without a summary. You can still summarize one later from History.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            Section("Shortcut") {
                LabeledContent("Start / stop dictation") {
                    ShortcutRecorderView(shortcut: shortcut)
                }
            }
        }
        .formStyle(.grouped)
        .onChange(of: settings.modelName) { onChange() }
        .onChange(of: settings.language) { onChange() }
    }

    private var languageBinding: Binding<String> {
        Binding(get: { settings.language ?? "" }, set: { settings.language = $0.isEmpty ? nil : $0 })
    }

    private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.directoryURL = settings.inboxFolder
        panel.prompt = "Use Folder"
        if panel.runModal() == .OK, let url = panel.url {
            settings.inboxFolder = url
        }
    }
}
