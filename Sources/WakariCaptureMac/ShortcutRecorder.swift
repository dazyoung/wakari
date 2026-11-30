import AppKit
import Carbon.HIToolbox
import SwiftUI

/// Owns the current dictation shortcut: loads and saves it, and records a new one from the keyboard.
@MainActor
final class ShortcutSettings: ObservableObject {
    @Published private(set) var combo: HotKey.Combo
    @Published private(set) var isRecording = false
    @Published var message: String?

    /// Tries to register a combo; returns false if macOS or another app refuses it.
    var apply: (HotKey.Combo) -> Bool = { _ in true }
    /// Called while recording so the old shortcut doesn't start a capture mid-recording.
    var suspend: (Bool) -> Void = { _ in }

    private var monitor: Any?

    init() {
        combo = HotKey.Combo.load()
    }

    func startRecording() {
        guard !isRecording else { return }
        message = nil
        isRecording = true
        suspend(true)
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self, self.isRecording else { return event }
            self.handle(event)
            return nil // swallow the keystroke
        }
    }

    func cancelRecording() {
        guard isRecording else { return }
        finishRecording()
    }

    func resetToDefault() {
        cancelRecording()
        set(.default)
    }

    private func handle(_ event: NSEvent) {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if event.keyCode == UInt16(kVK_Escape) && flags.isEmpty {
            finishRecording()
            return
        }
        guard let combo = Self.combo(from: event) else {
            message = "Use at least one of ⌘, ⌃ or ⌥ (or a function key), so typing doesn't trigger it."
            return
        }
        finishRecording()
        set(combo)
    }

    private func finishRecording() {
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
        isRecording = false
        suspend(false)
    }

    private func set(_ new: HotKey.Combo) {
        let old = combo
        if apply(new) {
            combo = new
            new.save()
            message = nil
        } else {
            _ = apply(old)
            message = "\(new.label) is already used by macOS or another app. Try another."
        }
    }

    static func combo(from event: NSEvent) -> HotKey.Combo? {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        var carbon: UInt32 = 0
        if flags.contains(.command) { carbon |= UInt32(cmdKey) }
        if flags.contains(.option) { carbon |= UInt32(optionKey) }
        if flags.contains(.control) { carbon |= UInt32(controlKey) }
        if flags.contains(.shift) { carbon |= UInt32(shiftKey) }

        let keyCode = Int(event.keyCode)
        let isFunctionKey = functionKeys[keyCode] != nil
        let hasRealModifier = carbon & UInt32(cmdKey | optionKey | controlKey) != 0
        guard hasRealModifier || isFunctionKey else { return nil }
        // Modifier keys on their own aren't shortcuts.
        guard ![kVK_Command, kVK_RightCommand, kVK_Option, kVK_RightOption, kVK_Control, kVK_RightControl,
                kVK_Shift, kVK_RightShift, kVK_CapsLock, kVK_Function].contains(keyCode) else { return nil }

        return HotKey.Combo(keyCode: UInt32(keyCode), modifiers: carbon, keyName: keyName(for: event))
    }

    private static let functionKeys: [Int: String] = [
        kVK_F1: "F1", kVK_F2: "F2", kVK_F3: "F3", kVK_F4: "F4", kVK_F5: "F5", kVK_F6: "F6",
        kVK_F7: "F7", kVK_F8: "F8", kVK_F9: "F9", kVK_F10: "F10", kVK_F11: "F11", kVK_F12: "F12",
        kVK_F13: "F13", kVK_F14: "F14", kVK_F15: "F15", kVK_F16: "F16", kVK_F17: "F17", kVK_F18: "F18",
        kVK_F19: "F19", kVK_F20: "F20",
    ]

    private static let namedKeys: [Int: String] = [
        kVK_Space: "Space", kVK_Return: "↩", kVK_Tab: "⇥", kVK_Delete: "⌫", kVK_ForwardDelete: "⌦",
        kVK_Escape: "⎋", kVK_LeftArrow: "←", kVK_RightArrow: "→", kVK_UpArrow: "↑", kVK_DownArrow: "↓",
        kVK_Home: "↖", kVK_End: "↘", kVK_PageUp: "⇞", kVK_PageDown: "⇟",
    ]

    private static func keyName(for event: NSEvent) -> String {
        let code = Int(event.keyCode)
        if let name = functionKeys[code] ?? namedKeys[code] { return name }
        let chars = event.charactersIgnoringModifiers?.uppercased() ?? ""
        return chars.isEmpty ? "Key \(code)" : chars
    }
}

/// A button showing the shortcut; click it, then press the new combination.
struct ShortcutRecorderView: View {
    @ObservedObject var shortcut: ShortcutSettings

    var body: some View {
        VStack(alignment: .trailing, spacing: 4) {
            HStack(spacing: 8) {
                Button {
                    shortcut.isRecording ? shortcut.cancelRecording() : shortcut.startRecording()
                } label: {
                    Text(shortcut.isRecording ? "Press keys… (Esc to cancel)" : shortcut.combo.label)
                        .font(shortcut.isRecording ? .callout : .body.monospaced())
                        .frame(minWidth: 120)
                }
                .help("Click, then press the shortcut you want")
                if shortcut.combo != .default {
                    Button("Reset", action: shortcut.resetToDefault)
                }
            }
            if let message = shortcut.message {
                Text(message).font(.caption).foregroundStyle(.orange)
                    .multilineTextAlignment(.trailing)
            }
        }
    }
}
