import AppKit
import SwiftUI
import WakariCaptureUI
import WakariSummary

struct SettingsView: View {
    @ObservedObject var settings: CaptureSettings
    @ObservedObject var model: CaptureModel
    @ObservedObject var shortcut: ShortcutSettings
    var onChange: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text("Settings").font(.system(size: 26, weight: .bold))
                Spacer()
                savedIndicator
            }
            .padding(.horizontal, 28)
            .padding(.top, 22)
            .padding(.bottom, 6)
            form
        }
    }

    /// There is no Save button: every change is stored immediately. Say so, and confirm each save.
    private var savedIndicator: some View {
        TimelineView(.periodic(from: .now, by: 0.5)) { ctx in
            if let saved = settings.lastSavedAt, ctx.date.timeIntervalSince(saved) < 2.5 {
                Label("Saved", systemImage: "checkmark.circle.fill")
                    .foregroundStyle(.green)
            } else {
                Text("Changes are saved automatically")
                    .foregroundStyle(.secondary)
            }
        }
        .font(.callout)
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
            Section("Knowledge core") {
                TextField("Address", text: $settings.knowledgeURL, prompt: Text("http://127.0.0.1:8476/knowledge"))
                LabeledContent("Status") {
                    HStack(spacing: 8) {
                        if settings.knowledgeURL.trimmingCharacters(in: .whitespaces).isEmpty {
                            Text("Off").foregroundStyle(.secondary)
                        } else if let error = model.knowledgeError {
                            Label(error, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                        } else {
                            Text(knowledgeStatus).foregroundStyle(.secondary)
                        }
                        Button("Refresh", action: model.refreshKnowledge)
                    }
                }
                Text("Topic suggestions and the names Whisper is primed with come from here. The last lists are kept, so they still work when the core is offline. Leave the address empty to turn this off.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Summaries") {
                Picker("Generate with", selection: $settings.summaryProvider) {
                    ForEach(SummaryProvider.allCases) { Text($0.label).tag($0) }
                }
                switch settings.summaryProvider {
                case .claude:
                    LabeledContent("Anthropic API key") {
                        if settings.hasAnthropicAPIKey && settings.anthropicKeyDraft.isEmpty {
                            HStack(spacing: 8) {
                                Label("Saved in your Keychain", systemImage: "checkmark.seal.fill")
                                    .foregroundStyle(.green)
                                Button("Remove") { settings.setAnthropicAPIKey(nil) }
                            }
                        } else {
                            HStack(spacing: 8) {
                                SecureField("", text: $settings.anthropicKeyDraft, prompt: Text("sk-ant-…"))
                                    .frame(minWidth: 220)
                                Button("Save") {
                                    settings.setAnthropicAPIKey(settings.anthropicKeyDraft)
                                    settings.anthropicKeyDraft = ""
                                }
                                .disabled(settings.anthropicKeyDraft.trimmingCharacters(in: .whitespaces).isEmpty)
                            }
                        }
                    }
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
        .onChange(of: settings.knowledgeURL) { model.refreshKnowledge() }
    }

    private var knowledgeStatus: String {
        let k = model.knowledge
        guard let fetched = k.fetchedAt else { return "Not loaded yet" }
        return "\(k.topics.count) topics, \(k.people.count) people · updated \(fetched.formatted(.relative(presentation: .named)))"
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
