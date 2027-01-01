import XCTest
@testable import Portfolio

/// Answers requests in place of the server.
final class StubProtocol: URLProtocol {
    nonisolated(unsafe) static var requests: [URLRequest] = []
    nonisolated(unsafe) static var answer: (URLRequest) -> (Int, String) = { _ in (200, "{}") }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        Self.requests.append(request)
        let (status, body) = Self.answer(request)
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@MainActor
final class SessionTests: XCTestCase {
    private var cache = ResponseCache()

    override func setUp() async throws {
        cache = ResponseCache(directory: FileManager.default.temporaryDirectory.appending(path: UUID().uuidString))
        StubProtocol.requests = []
        StubProtocol.answer = { _ in (200, "{}") }
    }

    override func tearDown() async throws { cache.clear() }

    private func session(token: String?) -> Session {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubProtocol.self]
        return Session(baseURL: URL(string: "https://portfolio.test")!, urlSession: URLSession(configuration: configuration),
                       cache: cache, token: token)
    }

    func testChallengeIsTheVerifiersHash() {
        // RFC 7636, appendix B.
        let proof = SignInProof(verifier: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        XCTAssertEqual(proof.challenge, "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        XCTAssertEqual(SignInProof().verifier.count, 43)
        XCTAssertNotEqual(SignInProof().verifier, SignInProof().verifier)
    }

    func testSignInTradesTheCodeAndSendsTheToken() async throws {
        let session = session(token: nil)
        XCTAssertFalse(session.isSignedIn)
        XCTAssertEqual(session.signInURL(challenge: "abc").absoluteString, "https://portfolio.test/auth/login?app_challenge=abc")
        StubProtocol.answer = { $0.url!.path == "/auth/app/token" ? (200, #"{"token":"t1","email":"me@example.test"}"#) : (200, Fixture.text("me")) }
        await session.finishSignIn(callback: URL(string: "com.jimgreco.portfolio:/signed-in?code=c1")!, verifier: "v")
        XCTAssertTrue(session.isSignedIn)
        let _: Me = try await session.get("/api/me")
        XCTAssertNil(StubProtocol.requests[0].value(forHTTPHeaderField: "Authorization"))
        XCTAssertEqual(StubProtocol.requests[1].value(forHTTPHeaderField: "Authorization"), "Bearer t1")
        session.signOut()
    }

    func testRejectedSignInSaysWhy() async {
        let session = session(token: nil)
        StubProtocol.answer = { _ in (401, #"{"detail":"Sign-in expired; try again"}"#) }
        await session.finishSignIn(callback: URL(string: "com.jimgreco.portfolio:/signed-in?code=c1")!, verifier: "v")
        XCTAssertFalse(session.isSignedIn)
        XCTAssertEqual(session.signInError, "Sign-in expired; try again")
    }

    func testRepliesAreCachedAndClearedOnSignOut() async throws {
        let session = session(token: "t")
        StubProtocol.answer = { _ in (200, Fixture.text("me")) }
        let _: Me = try await session.get("/api/me")
        let kept: Me? = session.cached("/api/me")
        XCTAssertEqual(kept?.email, "local@localhost")
        session.signOut()
        let gone: Me? = session.cached("/api/me")
        XCTAssertNil(gone)
    }

    func testAnEndedSessionSignsOut() async {
        let session = session(token: "t")
        StubProtocol.answer = { _ in (401, #"{"detail":"Session expired"}"#) }
        do {
            let _: Me = try await session.get("/api/me")
            XCTFail("expected an error")
        } catch {
            XCTAssertEqual(error as? APIError, .signedOut)
        }
        XCTAssertFalse(session.isSignedIn)
    }

    func testAServerErrorKeepsTheSessionAndTheLastFigures() async {
        let session = session(token: "t")
        let query = Query<Me>()
        StubProtocol.answer = { _ in (200, Fixture.text("me")) }
        await query.load(session, "/api/me")
        StubProtocol.answer = { _ in (503, "") }
        await query.load(session, "/api/me")
        XCTAssertTrue(session.isSignedIn)
        XCTAssertEqual(query.value?.email, "local@localhost")
        XCTAssertNotNil(query.error)
        session.signOut()
    }

    func testChangesCarryTheHeaderAndReloadScreens() async throws {
        let session = session(token: "t")
        let before = session.dataVersion
        try await session.change("POST", "/api/accounts/1/values", ["day": "2026-12-22", "value": 5.0])
        XCTAssertEqual(StubProtocol.requests.last?.value(forHTTPHeaderField: "X-Portfolio"), "1")
        XCTAssertEqual(session.dataVersion, before + 1)
        session.signOut()
    }
}

/// Replies recorded from the server with demo data (webapp/seed_demo.py).
enum Fixture {
    static func text(_ name: String) -> String {
        let url = Bundle(for: StubProtocol.self).url(forResource: name, withExtension: "json")!
        return try! String(contentsOf: url, encoding: .utf8)
    }
    static func decode<T: Decodable>(_ name: String, as type: T.Type = T.self) throws -> T {
        try API.decoder.decode(T.self, from: Data(text(name).utf8))
    }
}

final class ModelTests: XCTestCase {
    func testEveryReplyDecodes() throws {
        let summary: Summary = try Fixture.decode("summary")
        XCTAssertGreaterThan(summary.netWorth, 0)
        XCTAssertNotNil(summary.changes["1D"] ?? nil)
        XCTAssertNotNil(Day.timestamp(summary.prices?.at))
        let history: NetWorthHistory = try Fixture.decode("networth")
        XCTAssertEqual(history.points.count, history.series.first?.values.count)
        let flows: Flows = try Fixture.decode("flows")
        XCTAssertFalse(flows.periods.isEmpty)
        let accounts: AccountList = try Fixture.decode("accounts")
        XCTAssertNotNil(accounts.accounts.first?.change1D)
        XCTAssertNotNil(accounts.accounts.first?.change1M)
        XCTAssertLessThan(try XCTUnwrap(accounts.accounts.first(where: \.isLiability)).signedValue, 0)
        let account: AccountDetail = try Fixture.decode("account")
        XCTAssertFalse(account.holdings.isEmpty)
        XCTAssertNil(account.prices)   // an older server, or a manual account
        let assets: AssetList = try Fixture.decode("assets")
        XCTAssertNotNil(assets.assets.first?.change1M)
        let asset: AssetDetail = try Fixture.decode("asset")
        XCTAssertEqual(asset.history.days.count, asset.history.values.count)
        let activity: ActivityPage = try Fixture.decode("activity")
        XCTAssertFalse(activity.rows.isEmpty)
        let connections: Connections = try Fixture.decode("connections")
        XCTAssertNotNil(Day.timestamp(connections.items.first?.lastSyncedAt))
    }

    func testAccountsAreNamedAndOrderedByTypeOwnerCustodianName() throws {
        // Older servers send neither field.
        let old: AccountList = try Fixture.decode("accounts")
        XCTAssertEqual(old.accounts.first?.label, old.accounts.first?.name)
        func account(_ id: Int, _ category: String, _ owner: String, _ custodian: String, _ name: String) -> String {
            #"{"id":\#(id),"source":"manual","name":"\#(name)","institution":"","kind":"asset","category":"\#(category)","#
                + #""owner":"\#(owner)","custodian":"\#(custodian)","included":true,"notes":""}"#
        }
        let rows = [account(1, "Taxable", "Jim", "Schwab", "Brokerage"), account(2, "Retirement", "Pat", "Fidelity", "IRA"),
                    account(3, "Retirement", "jim", "Vanguard", "401k"), account(4, "Retirement", "Jim", "Fidelity", "Roth"),
                    account(5, "Retirement", "", "", "Old plan"), account(6, "Retirement", "Jim", "Fidelity", "IRA")]
        let list = try API.decoder.decode(AccountList.self, from: Data("{\"accounts\":[\(rows.joined(separator: ","))]}".utf8))
        XCTAssertEqual(list.accounts.sorted(by: Account.inOrder).map(\.id), [5, 6, 4, 3, 2, 1])
        XCTAssertEqual(list.accounts[0].label, "Jim Schwab Brokerage")
        XCTAssertEqual(list.accounts[4].label, "Old plan")
    }

    func testEmptyHistoryDecodes() throws {
        let empty = try API.decoder.decode(NetWorthHistory.self, from: Data(#"{"points":[],"series":[],"flows":[]}"#.utf8))
        XCTAssertNil(empty.change)
        let changes = try API.decoder.decode([String: Change?].self, from: Data(#"{"1D":null}"#.utf8))
        XCTAssertNil(changes["1D"] ?? nil)
    }
}

final class FormatTests: XCTestCase {
    func testMoney() {
        XCTAssertEqual(Format.money(1234.56), "$1,235")
        XCTAssertEqual(Format.money(-1234.5, cents: true), "−$1,234.50")
        XCTAssertEqual(Format.money(-0.4), "$0")
        XCTAssertEqual(Format.money(nil), "—")
        XCTAssertEqual(Format.compact(1_242_548), "$1.24M")
        XCTAssertEqual(Format.compact(-83_592), "−$83.6K")
        XCTAssertEqual(Format.compact(999_900), "$1M")
        XCTAssertEqual(Format.compact(1_175_000, exact: true), "$1.175M")
        XCTAssertEqual(Format.compact(122_500, exact: true), "$122.5K")
        XCTAssertEqual(Format.percent(-1.5), "−1.50%")
    }

    func testTypedNumbers() {
        XCTAssertEqual(Format.number("$1,250.50"), 1250.5)
        XCTAssertNil(Format.number("abc"))
        XCTAssertNil(Format.number(""))
        XCTAssertEqual(Format.editable(1036.2732), "1036.2732")
    }

    func testDays() {
        XCTAssertEqual(Day.date("2026-12-22").map(Day.iso), "2026-12-22")
        XCTAssertEqual(Day.period("2026"), "2026")
    }

    func testRangesAndThinning() {
        let end = Day.date("2026-12-22")!
        let dates = (0..<800).reversed().map { Day.calendar.date(byAdding: .day, value: -$0, to: end)! }
        let days = dates.map(Day.iso), values = days.indices.map(Double.init)
        XCTAssertEqual(ChartPoint.series(days, values, range: .ytd).first.map { Day.iso($0.date) }, "2026-01-01")
        XCTAssertEqual(ChartPoint.series(days, values, range: .month).first.map { Day.iso($0.date) }, "2026-11-22")
        let all = ChartPoint.series(days, values)
        let thin = ChartPoint.thinned(all, limit: 100)
        XCTAssertLessThanOrEqual(thin.count, 102)
        XCTAssertEqual(thin.first, all.first)
        XCTAssertEqual(thin.last, all.last)
    }

    @MainActor func testSmallGroupsFoldAndNamesStayDistinct() {
        let series = (0..<10).map { NetWorthHistory.Series(name: $0 < 2 ? "IRA" : "A\($0)", values: [1, 2]) }
        let groups = StackedChart.groups(days: [.now, .now + 86_400], series: series) { _, _ in .blue }
        XCTAssertEqual(groups.count, 8)
        XCTAssertEqual(groups.last?.name, "Other (3)")
        XCTAssertEqual(groups.last?.points.last?.value, 6)
        XCTAssertEqual(Set(groups.map(\.name)).count, 8)
    }

    func testQueryPaths() {
        XCTAssertEqual(API.path("/api/activity", ["q": "a&b +c", "kind": nil, "limit": "5"]), "/api/activity?limit=5&q=a%26b%20%2Bc")
        XCTAssertEqual(API.path("/api/me", [:]), "/api/me")
    }

    func testDateTicks() {
        func ticks(_ start: String, _ end: String) -> [String] { DateTicks(from: Day.date(start), to: Day.date(end)).dates.map(Day.iso) }
        XCTAssertEqual(ticks("2025-12-22", "2026-12-22"), ["2026-01-01", "2026-04-01", "2026-07-01", "2026-10-01"])
        XCTAssertEqual(ticks("2024-12-22", "2026-12-22"), ["2025-01-01", "2025-07-01", "2026-01-01", "2026-07-01"])
        XCTAssertEqual(ticks("2026-11-22", "2026-12-22"), ["2026-11-22", "2026-11-30", "2026-12-08", "2026-12-16"])
        XCTAssertEqual(ticks("2026-12-22", "2026-12-22"), [])
    }

    func testServerMessages() {
        XCTAssertEqual(API.errorMessage(Data(#"{"detail":"Unknown category"}"#.utf8)), "Unknown category")
        XCTAssertEqual(API.errorMessage(Data(#"{"detail":[{"msg":"Input should be greater"}]}"#.utf8)), "Input should be greater")
    }
}
