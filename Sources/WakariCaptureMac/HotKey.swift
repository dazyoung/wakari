import Carbon.HIToolbox
import Foundation

/// A system-wide hotkey via Carbon's RegisterEventHotKey.
/// Unlike an NSEvent global monitor this needs no Accessibility permission, and it swallows the
/// keystroke so it doesn't reach the frontmost app.
final class HotKey {
    struct Combo: Codable, Equatable {
        var keyCode: UInt32
        var modifiers: UInt32 // Carbon flags: cmdKey, optionKey, controlKey, shiftKey
        /// What the key prints, e.g. "D" or "Space". Stored because it depends on the keyboard layout.
        var keyName: String

        /// ⌃⌥D: unlikely to clash with common shortcuts. Changeable in Settings.
        static let `default` = Combo(keyCode: UInt32(kVK_ANSI_D), modifiers: UInt32(controlKey | optionKey), keyName: "D")

        var label: String {
            var s = ""
            if modifiers & UInt32(controlKey) != 0 { s += "⌃" }
            if modifiers & UInt32(optionKey) != 0 { s += "⌥" }
            if modifiers & UInt32(shiftKey) != 0 { s += "⇧" }
            if modifiers & UInt32(cmdKey) != 0 { s += "⌘" }
            return s + keyName
        }

        private static let defaultsKey = "hotkey.combo"

        static func load(from defaults: UserDefaults = .standard) -> Combo {
            guard let data = defaults.data(forKey: defaultsKey),
                  let combo = try? JSONDecoder().decode(Combo.self, from: data) else { return .default }
            return combo
        }

        func save(to defaults: UserDefaults = .standard) {
            if let data = try? JSONEncoder().encode(self) { defaults.set(data, forKey: Self.defaultsKey) }
        }
    }

    private var ref: EventHotKeyRef?
    private var handler: EventHandlerRef?
    private let action: () -> Void
    private static var instances: [UInt32: HotKey] = [:]
    private static var nextID: UInt32 = 1
    private let id: UInt32

    init?(_ combo: Combo, action: @escaping () -> Void) {
        self.action = action
        self.id = HotKey.nextID
        HotKey.nextID += 1

        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let status = InstallEventHandler(GetApplicationEventTarget(), { _, event, _ -> OSStatus in
            var hkID = EventHotKeyID()
            GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                              nil, MemoryLayout<EventHotKeyID>.size, nil, &hkID)
            if let hk = HotKey.instances[hkID.id] {
                DispatchQueue.main.async { hk.action() }
            }
            return noErr
        }, 1, &spec, nil, &handler)
        guard status == noErr else { return nil }

        let hotKeyID = EventHotKeyID(signature: OSType(0x574B5249) /* 'WKRI' */, id: id)
        let reg = RegisterEventHotKey(combo.keyCode, combo.modifiers, hotKeyID, GetApplicationEventTarget(), 0, &ref)
        guard reg == noErr else {
            if let handler { RemoveEventHandler(handler) }
            return nil
        }
        HotKey.instances[id] = self
    }

    deinit {
        if let ref { UnregisterEventHotKey(ref) }
        if let handler { RemoveEventHandler(handler) }
        HotKey.instances[id] = nil
    }
}
