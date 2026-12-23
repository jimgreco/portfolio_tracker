import CryptoKit
import Foundation
import Observation

enum APIError: LocalizedError, Equatable {
    case signedOut
    case offline
    case server(Int, String?)

    var errorDescription: String? {
        switch self {
        case .signedOut: "Your session ended. Sign in again."
        case .offline: "Can't reach the server. Check your connection."
        case .server(let status, let message): message ?? "The server returned \(status)."
        }
    }
}

/// Proves that the app finishing a sign-in is the one that started it: the
/// server only sees the hash until the code is traded for a token (as in PKCE).
struct SignInProof {
    let verifier: String
    var challenge: String { Self.base64URL(Data(SHA256.hash(data: Data(verifier.utf8)))) }

    init(verifier: String? = nil) {
        self.verifier = verifier ?? Self.base64URL(SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) })
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}

/// Signed-in state and the authenticated HTTP client.
@MainActor
@Observable
final class Session {
    static let callbackScheme = "com.jimgreco.portfolio"

    private struct TokenResponse: Decodable { let token: String; let email: String }

    private(set) var isSignedIn: Bool
    private(set) var email: String?
    var signInError: String?
    /// Goes up when the data may have changed; screens reload when it does.
    private(set) var dataVersion = 0

    let baseURL: URL
    private let urlSession: URLSession
    private let cache: ResponseCache
    /// Kept in memory too, so a failed Keychain write doesn't end the session.
    private var token: String?
    private var lastRefresh = Date()

    init(baseURL: URL = Session.configuredBaseURL, urlSession: URLSession = Session.makeURLSession(),
         cache: ResponseCache = ResponseCache(), token: String? = Keychain.read("token")) {
        self.baseURL = baseURL
        self.urlSession = urlSession
        self.cache = cache
        #if DEBUG
        // Simulator checks against a LOCAL_DEV server, which needs no sign-in.
        self.token = ProcessInfo.processInfo.arguments.contains("-PortfolioLocalDev") ? "local-dev-server-token" : token
        #else
        self.token = token
        #endif
        isSignedIn = self.token != nil
        email = Keychain.read("email")
    }

    nonisolated static var configuredBaseURL: URL {
        #if DEBUG
        if let override = UserDefaults.standard.string(forKey: "PortfolioServer"), let url = URL(string: override) { return url }
        #endif
        let value = Bundle.main.object(forInfoDictionaryKey: "API_BASE_URL") as? String ?? ""
        return URL(string: value) ?? URL(string: "https://portfolio.jim-greco.com")!
    }

    /// No cookies and no shared cache: the token is the only credential, and
    /// responses are stored only in ResponseCache.
    nonisolated static func makeURLSession() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        configuration.timeoutIntervalForRequest = 30
        return URLSession(configuration: configuration)
    }

    // MARK: Sign in

    func signInURL(challenge: String) -> URL {
        baseURL.appending(path: "auth/login").appending(queryItems: [URLQueryItem(name: "app_challenge", value: challenge)])
    }

    func finishSignIn(callback: URL, verifier: String) async {
        guard let code = URLComponents(url: callback, resolvingAgainstBaseURL: false)?
            .queryItems?.first(where: { $0.name == "code" })?.value else {
            signInError = "Sign-in didn't finish. Try again."
            return
        }
        do {
            let data = try await send("POST", "/auth/app/token", body: ["code": code, "verifier": verifier], authenticated: false)
            store(try API.decoder.decode(TokenResponse.self, from: data))
            signInError = nil
        } catch {
            signInError = error.localizedDescription
        }
    }

    private func store(_ response: TokenResponse) {
        token = response.token
        email = response.email
        Keychain.write(response.token, key: "token")
        Keychain.write(response.email, key: "email")
        Keychain.write(String(Date().timeIntervalSince1970), key: "tokenDate")
        isSignedIn = true
    }

    func signOut() {
        token = nil
        email = nil
        for key in ["token", "email", "tokenDate"] { Keychain.delete(key) }
        cache.clear()
        isSignedIn = false
    }

    /// Reloads what is on screen when it is over five minutes old, and renews
    /// the token once a day so that using the app keeps it signed in.
    func becameActive() async {
        if Date().timeIntervalSince(lastRefresh) > 300 { dataChanged() }
        let issued = Keychain.read("tokenDate").flatMap(Double.init) ?? 0
        guard token != nil, Date().timeIntervalSince1970 - issued > 86_400 else { return }
        if let data = try? await send("POST", "/auth/app/renew"), isSignedIn,
           let response = try? API.decoder.decode(TokenResponse.self, from: data) {
            store(response)
        }
    }

    // MARK: Requests

    func dataChanged() {
        lastRefresh = Date()
        dataVersion += 1
    }

    func cached<T: Decodable>(_ path: String) -> T? {
        cache.read(path).flatMap { try? API.decoder.decode(T.self, from: $0) }
    }

    func get<T: Decodable>(_ path: String) async throws -> T {
        let data = try await send("GET", path)
        let value = try API.decoder.decode(T.self, from: data)
        // A reply that lands after signing out must not be kept.
        if isSignedIn { cache.write(data, for: path) }
        return value
    }

    /// A change on the server. Every screen reloads afterwards.
    @discardableResult
    func change(_ method: String, _ path: String, _ body: [String: Any?] = [:]) async throws -> Data {
        let data = try await send(method, path, body: body)
        dataChanged()
        return data
    }

    private func send(_ method: String, _ path: String, body: [String: Any?]? = nil, authenticated: Bool = true) async throws -> Data {
        guard let url = URL(string: path, relativeTo: baseURL) else { throw APIError.server(0, "Bad address") }
        var request = URLRequest(url: url)
        request.httpMethod = method
        // A bank sync runs while the request waits.
        if method != "GET" {
            request.timeoutInterval = 120
            request.setValue("1", forHTTPHeaderField: "X-Portfolio")
        }
        let sentToken = authenticated ? token : nil
        if let sentToken { request.setValue("Bearer \(sentToken)", forHTTPHeaderField: "Authorization") }
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body.mapValues { $0 ?? NSNull() })
        }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await urlSession.data(for: request)
        } catch {
            if Task.isCancelled || (error as? URLError)?.code == .cancelled { throw CancellationError() }
            throw APIError.offline
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if (200..<300).contains(status) { return data }
        if status == 401, authenticated {
            // Only if this token is still the current one: it may have been renewed meanwhile.
            if token == sentToken { signOut() }
            throw APIError.signedOut
        }
        throw APIError.server(status, API.errorMessage(data))
    }
}

enum API {
    static let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }()

    /// FastAPI's `detail`: a sentence, or a list of validation problems.
    static func errorMessage(_ data: Data) -> String? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        if let text = object["detail"] as? String { return text }
        return (object["detail"] as? [[String: Any]])?.first?["msg"] as? String
    }

    static func path(_ path: String, _ query: [String: String?]) -> String {
        var components = URLComponents()
        components.path = path
        let items = query.sorted { $0.key < $1.key }.compactMap { key, value in
            value.flatMap { $0.isEmpty ? nil : URLQueryItem(name: key, value: $0) }
        }
        if !items.isEmpty { components.queryItems = items }
        // URLComponents leaves "+" alone, which the server would read as a space.
        components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        return components.string ?? path
    }
}

/// The last reply for each screen, so the app opens with figures already there
/// and still shows them offline. Encrypted by iOS while the phone is locked,
/// left out of backups, and removed on sign-out.
struct ResponseCache {
    var directory = URL.cachesDirectory.appending(path: "responses", directoryHint: .isDirectory)

    private func file(_ path: String) -> URL {
        let name = SHA256.hash(data: Data(path.utf8)).map { String(format: "%02x", $0) }.joined()
        return directory.appending(path: name)
    }

    func read(_ path: String) -> Data? { try? Data(contentsOf: file(path)) }

    func write(_ data: Data, for path: String) {
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try? data.write(to: file(path), options: [.atomic, .completeFileProtection])
    }

    func clear() { try? FileManager.default.removeItem(at: directory) }
}

/// One screen's data: the cached reply at once, then the live one.
@MainActor
@Observable
final class Query<T: Decodable> {
    private(set) var value: T?
    private(set) var error: String?
    private(set) var isLoading = false
    private var path: String?

    func load(_ session: Session, _ path: String) async {
        if self.path != path {
            self.path = path
            // The previous range stays up until the new one arrives.
            if let cached: T = session.cached(path) { value = cached }
        }
        isLoading = true
        defer { if self.path == path { isLoading = false } }
        do {
            let fresh: T = try await session.get(path)
            guard self.path == path else { return }
            value = fresh
            error = nil
        } catch is CancellationError {
            return
        } catch {
            if self.path == path { self.error = error.localizedDescription }
        }
    }
}
