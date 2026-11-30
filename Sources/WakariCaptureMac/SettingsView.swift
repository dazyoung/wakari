import AppKit
import SwiftUI
import WakariCaptureUI

struct SettingsView: View {
    @ObservedObject var settings: CaptureSettings
    var hotkeyLabel: String
    var onChange: () -> Void

    var body: some View {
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
            Section("Shortcut") {
                LabeledContent("Start / stop dictation", value: hotkeyLabel)
            }
        }
        .formStyle(.grouped)
        .frame(width: 480)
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
