import Foundation

/// Rules for breaking a transcript into paragraphs.
public enum Paragraphing {
    public struct Piece: Sendable {
        public var text: String
        public var start: Float
        public var end: Float
        public init(text: String, start: Float, end: Float) { self.text = text; self.start = start; self.end = end }
    }

    /// A gap this long (seconds) between segments starts a new paragraph.
    public static let pause: Float = 1.5
    /// After this many characters, break at the next sentence end.
    public static let softLimit = 280
    /// Never let a paragraph grow past this, even mid-sentence.
    public static let hardLimit = 700

    /// Phrases people use when changing subject.
    static let transitions = [
        "separately", "also", "another thing", "anyway", "next", "secondly", "second", "thirdly", "finally",
        "on another note", "moving on", "the other thing", "okay so", "ok so", "right so", "and then there's",
        "one more thing", "lastly", "besides that", "apart from that",
    ]

    static func startsNewThought(_ text: String) -> Bool {
        let lower = text.lowercased().trimmingCharacters(in: .whitespaces)
        return transitions.contains { lower.hasPrefix($0 + " ") || lower.hasPrefix($0 + ",") }
    }

    public static func join(_ pieces: [Piece]) -> String {
        var paragraphs: [String] = []
        var current = ""
        var lastEnd: Float?
        for piece in pieces where !piece.text.isEmpty {
            if !current.isEmpty {
                let paused = lastEnd.map { piece.start - $0 >= pause } ?? false
                let sentenceEnded = current.last.map { ".!?".contains($0) } ?? false
                let long = current.count >= softLimit && sentenceEnded
                // Whisper often folds silence into a segment, so also break where the speaker
                // clearly moves on to something new.
                let shift = sentenceEnded && current.count >= 60 && startsNewThought(piece.text)
                if paused && sentenceEnded || paused && current.count > 120 || long || shift || current.count >= hardLimit {
                    paragraphs.append(current)
                    current = ""
                }
            }
            current += current.isEmpty ? piece.text : " " + piece.text
            lastEnd = piece.end
        }
        if !current.isEmpty { paragraphs.append(current) }
        return paragraphs.joined(separator: "\n\n")
    }
}
