import Foundation

/// A topic from the knowledge graph, with how many notes are filed under it.
public struct KnownTopic: Codable, Sendable, Equatable, Hashable {
    public var label: String
    public var count: Int
    public init(label: String, count: Int) { self.label = label; self.count = count }
}

/// A person from the knowledge graph: the correct spelling, plus aliases (other spellings or
/// mis-hearings that were merged into this person).
public struct KnownPerson: Codable, Sendable, Equatable, Hashable {
    public var name: String
    public var aliases: [String]
    public var mentions: Int
    public init(name: String, aliases: [String] = [], mentions: Int = 0) {
        self.name = name
        self.aliases = aliases
        self.mentions = mentions
    }
}

/// What Capture knows from the graph. Cached on disk so it works when the core is offline.
public struct KnowledgeSnapshot: Codable, Sendable, Equatable {
    public var topics: [KnownTopic]
    public var people: [KnownPerson]
    public var fetchedAt: Date?

    public init(topics: [KnownTopic] = [], people: [KnownPerson] = [], fetchedAt: Date? = nil) {
        self.topics = topics
        self.people = people
        self.fetchedAt = fetchedAt
    }

    public static let empty = KnowledgeSnapshot()

    /// Topic suggestions for what's typed so far: prefix matches first, then other matches, then
    /// the most used topics when nothing is typed. Excludes an exact match (it's already chosen).
    public func topicSuggestions(for text: String, limit: Int = 8) -> [KnownTopic] {
        let q = text.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return Array(topics.prefix(limit)) }
        let matches = topics.filter { $0.label.localizedCaseInsensitiveContains(q) && $0.label.caseInsensitiveCompare(q) != .orderedSame }
        let prefix = matches.filter { $0.label.lowercased().hasPrefix(q.lowercased()) }
        let rest = matches.filter { !$0.label.lowercased().hasPrefix(q.lowercased()) }
        return Array((prefix + rest).prefix(limit))
    }

    /// Correctly spelled names to prime speech recognition with, most mentioned first.
    public func vocabulary(limit: Int = 40) -> [String] {
        var seen = Set<String>()
        return people
            .sorted { $0.mentions > $1.mentions }
            .map(\.name)
            .filter { seen.insert($0.lowercased()).inserted }
            .prefix(limit)
            .map { $0 }
    }

    /// Replaces known mis-spellings (aliases) of people with their correct name, as whole words.
    /// An alias that is itself someone's name is left alone, since it may be a different person.
    public func correctingNames(in text: String) -> String {
        let names = Set(people.map { $0.name.lowercased() })
        var out = text
        for person in people {
            for alias in person.aliases where alias.count >= 3 && !names.contains(alias.lowercased())
                && alias.caseInsensitiveCompare(person.name) != .orderedSame {
                let pattern = "\\b" + NSRegularExpression.escapedPattern(for: alias) + "\\b"
                guard let re = try? NSRegularExpression(pattern: pattern, options: [.caseInsensitive]) else { continue }
                out = re.stringByReplacingMatches(in: out, range: NSRange(out.startIndex..., in: out),
                                                  withTemplate: NSRegularExpression.escapedTemplate(for: person.name))
            }
        }
        return out
    }
}

/// Reads topics and people from the knowledge core's read-only SPARQL endpoint (`<base>/sparql`).
public struct KnowledgeClient: Sendable {
    public var baseURL: URL
    public var session: URLSession

    public init(baseURL: URL, session: URLSession = .shared) {
        self.baseURL = baseURL
        self.session = session
    }

    public func fetch() async throws -> KnowledgeSnapshot {
        // Plain SELECTs, counted here, so this works with any SPARQL engine (no aggregates needed).
        let topicRows = try await select(Self.topicsQuery)
        let peopleRows = try await select(Self.peopleQuery)
        let mentionRows = try await select(Self.mentionsQuery)
        return KnowledgeSnapshot(
            topics: Self.topics(from: topicRows),
            people: Self.people(from: peopleRows, mentions: mentionRows),
            fetchedAt: Date()
        )
    }

    static let topicsQuery = """
    SELECT DISTINCT ?label ?doc WHERE {
      ?t skos:prefLabel ?label .
      ?doc dcterms:subject ?t .
    }
    LIMIT 20000
    """

    static let peopleQuery = """
    SELECT ?person ?name ?alias WHERE {
      ?person a schema:Person ; schema:name ?name .
      OPTIONAL { ?person schema:alternateName ?alias }
    }
    LIMIT 5000
    """

    static let mentionsQuery = """
    SELECT DISTINCT ?person ?doc WHERE {
      ?person a schema:Person .
      ?doc schema:mentions ?person .
    }
    LIMIT 50000
    """

    typealias Row = [String: String]

    func select(_ query: String) async throws -> [Row] {
        var request = URLRequest(url: baseURL.appendingPathComponent("sparql"), timeoutInterval: 8)
        request.httpMethod = "POST"
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "content-type")
        request.setValue("application/sparql-results+json", forHTTPHeaderField: "accept")
        request.httpBody = Data(Self.formEncode(["query": query, "format": "json"]).utf8)
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return try Self.rows(from: data)
    }

    static func formEncode(_ fields: [String: String]) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._*")
        return fields.sorted { $0.key < $1.key }
            .map { "\($0.key)=\($0.value.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")" }
            .joined(separator: "&")
    }

    static func rows(from data: Data) throws -> [Row] {
        guard let json = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let results = json["results"] as? [String: Any],
              let bindings = results["bindings"] as? [[String: Any]] else {
            throw URLError(.cannotParseResponse)
        }
        return bindings.map { binding in
            binding.compactMapValues { ($0 as? [String: Any])?["value"] as? String }
        }
    }

    static func topics(from rows: [Row]) -> [KnownTopic] {
        var counts: [String: Set<String>] = [:]
        for row in rows {
            guard let label = row["label"]?.trimmingCharacters(in: .whitespaces), !label.isEmpty, label != "Topics" else { continue }
            counts[label, default: []].insert(row["doc"] ?? "")
        }
        return counts
            .map { KnownTopic(label: $0.key, count: $0.value.subtracting([""]).count) }
            .sorted { $0.count != $1.count ? $0.count > $1.count : $0.label < $1.label }
    }

    static func people(from rows: [Row], mentions: [Row] = []) -> [KnownPerson] {
        var docs: [String: Set<String>] = [:]
        for row in mentions {
            if let person = row["person"], let doc = row["doc"] { docs[person, default: []].insert(doc) }
        }
        var byID: [String: KnownPerson] = [:]
        var order: [String] = []
        for row in rows {
            guard let name = row["name"], !name.isEmpty else { continue }
            let id = row["person"] ?? name
            if byID[id] == nil {
                byID[id] = KnownPerson(name: name, mentions: docs[id]?.count ?? Int(row["n"] ?? "") ?? 0)
                order.append(id)
            }
            if let alias = row["alias"], !alias.isEmpty, !byID[id]!.aliases.contains(alias) {
                byID[id]!.aliases.append(alias)
            }
        }
        return order.compactMap { byID[$0] }.sorted { $0.mentions > $1.mentions }
    }
}

/// Stores the last snapshot so suggestions and names still work when the core is unreachable.
public struct KnowledgeCache: Sendable {
    public var file: URL
    public init(file: URL) { self.file = file }

    public func load() -> KnowledgeSnapshot {
        guard let data = try? Data(contentsOf: file),
              let snapshot = try? JSONDecoder().decode(KnowledgeSnapshot.self, from: data) else { return .empty }
        return snapshot
    }

    public func save(_ snapshot: KnowledgeSnapshot) {
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let data = try? JSONEncoder().encode(snapshot) { try? data.write(to: file, options: .atomic) }
    }
}
