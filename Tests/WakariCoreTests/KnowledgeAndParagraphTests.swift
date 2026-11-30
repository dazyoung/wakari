import Foundation
import Testing
@testable import WakariKnowledge
@testable import WakariCore

private let snapshot = KnowledgeSnapshot(
    topics: [
        KnownTopic(label: "Language Learning", count: 5),
        KnownTopic(label: "Pricing", count: 3),
        KnownTopic(label: "Japanese Language", count: 2),
    ],
    people: [
        KnownPerson(name: "Kristina", aliases: ["Christina", "Kristine"], mentions: 4),
        KnownPerson(name: "Christina", aliases: [], mentions: 1),
        KnownPerson(name: "Ana Lima", aliases: ["Anna"], mentions: 9),
    ]
)

@Test func topicSuggestionsPreferPrefixMatches() {
    #expect(snapshot.topicSuggestions(for: "").map(\.label) == ["Language Learning", "Pricing", "Japanese Language"])
    #expect(snapshot.topicSuggestions(for: "lang").map(\.label) == ["Language Learning", "Japanese Language"])
    #expect(snapshot.topicSuggestions(for: "pricing").isEmpty) // exact match is already chosen
}

@Test func vocabularyIsMostMentionedFirst() {
    #expect(snapshot.vocabulary() == ["Ana Lima", "Kristina", "Christina"])
}

@Test func aliasesAreCorrectedUnlessTheyAreSomeonesName() {
    let text = "Kristine and Anna met. Christina too. Annabel stays."
    #expect(snapshot.correctingNames(in: text) == "Kristina and Ana Lima met. Christina too. Annabel stays.")
}

@Test func parsesSparqlResults() throws {
    let json = #"{"head":{"vars":["person","name","alias","n"]},"results":{"bindings":[{"person":{"type":"uri","value":"urn:p:1"},"name":{"type":"literal","value":"Kristina"},"alias":{"type":"literal","value":"Christina"},"n":{"type":"literal","value":"4"}},{"person":{"type":"uri","value":"urn:p:1"},"name":{"type":"literal","value":"Kristina"},"alias":{"type":"literal","value":"Kristine"},"n":{"type":"literal","value":"4"}}]}}"#
    let people = KnowledgeClient.people(from: try KnowledgeClient.rows(from: Data(json.utf8)))
    #expect(people == [KnownPerson(name: "Kristina", aliases: ["Christina", "Kristine"], mentions: 4)])
    #expect(KnowledgeClient.formEncode(["query": "SELECT ?a WHERE { ?a ?b \"x+y&z\" }"]) ==
            "query=SELECT%20%3Fa%20WHERE%20%7B%20%3Fa%20%3Fb%20%22x%2By%26z%22%20%7D")
}

@Test func paragraphsBreakAtPausesAndLength() {
    let text = Paragraphing.join([
        Paragraphing.Piece(text: "First thought.", start: 0, end: 2),
        Paragraphing.Piece(text: "Still the same idea.", start: 2.2, end: 4),
        Paragraphing.Piece(text: "After a long pause.", start: 7, end: 9),       // 3s gap after a sentence end: new paragraph
        Paragraphing.Piece(text: "and a short", start: 9.1, end: 10),
        Paragraphing.Piece(text: "mid-sentence pause", start: 12, end: 13),      // gap, but paragraph is short and unfinished: same paragraph
    ])
    #expect(text == "First thought. Still the same idea.\n\nAfter a long pause. and a short mid-sentence pause")

    let long = (0..<40).map { Paragraphing.Piece(text: "Sentence number \($0) is here.", start: Float($0), end: Float($0) + 0.9) }
    let paragraphs = Paragraphing.join(long).components(separatedBy: "\n\n")
    #expect(paragraphs.count > 1)
    #expect(paragraphs.allSatisfy { $0.count < Paragraphing.hardLimit })
}

@Test func countsTopicsAndMentionsClientSide() {
    let topics = KnowledgeClient.topics(from: [
        ["label": "Pricing", "doc": "d1"], ["label": "Pricing", "doc": "d2"], ["label": "Family", "doc": "d1"], ["label": "Topics", "doc": "d3"],
    ])
    #expect(topics == [KnownTopic(label: "Pricing", count: 2), KnownTopic(label: "Family", count: 1)])
    let people = KnowledgeClient.people(
        from: [["person": "p1", "name": "Ana"], ["person": "p2", "name": "Ben"]],
        mentions: [["person": "p2", "doc": "d1"], ["person": "p2", "doc": "d2"], ["person": "p1", "doc": "d1"]]
    )
    #expect(people.map(\.name) == ["Ben", "Ana"])
    #expect(people.map(\.mentions) == [2, 1])
}

@Test func paragraphsBreakWhenTheSubjectChanges() {
    let text = Paragraphing.join([
        Paragraphing.Piece(text: "I spoke to Ana about the lessons today, she thinks we should book them weekly.", start: 0, end: 8),
        Paragraphing.Piece(text: "Separately, the pilot needs a decision by Friday.", start: 8, end: 13),
        Paragraphing.Piece(text: "Also short.", start: 13, end: 14),
    ])
    #expect(text == "I spoke to Ana about the lessons today, she thinks we should book them weekly.\n\nSeparately, the pilot needs a decision by Friday. Also short.")
}
