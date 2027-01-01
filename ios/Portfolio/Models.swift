import Foundation

// Replies of the Portfolio API (webapp/app.py), with only the fields the app
// shows. Snake case is converted by API.decoder: "change_1d" arrives as change1D.

struct Me: Decodable {
    let email: String
    let assetClasses: [String]
    let categories: [String]
}

struct Change: Decodable {
    let change: Double
    let pct: Double?
}

struct NamedValue: Decodable, Identifiable {
    let name: String
    let value: Double
    var id: String { name }
}

/// When linked holdings were last priced: the day, and the time of the latest
/// market quote that day when the server's live quotes set the prices.
struct Priced: Decodable {
    let day: String
    let at: String?

    var label: String {
        if let moment = Day.timestamp(at) {
            return moment.formatted(.dateTime.month(.abbreviated).day().hour().minute())
        }
        return Day.short(day)
    }
}

struct Summary: Decodable {
    struct Unrealized: Decodable { let gain: Double; let pct: Double?; let coveredValue: Double }
    struct Allocation: Decodable { let assetClass, category, institution: [NamedValue] }
    struct Holding: Decodable, Identifiable {
        let id: Int
        let ticker: String?
        let name: String
        let assetClass: String
        let value: Double?
        let costBasis: Double?
        let missingBasis: Int
        var gain: Double? {
            guard let value, let costBasis, missingBasis == 0 else { return nil }
            return value - costBasis
        }
    }
    struct Problem: Decodable, Identifiable { let id: Int; let institutionName: String?; let status: String }

    let asOf: String
    let prices: Priced?
    let netWorth, assets, liabilities, invested: Double
    let changes: [String: Change?]
    let unrealized: Unrealized
    let allocation: Allocation
    let topHoldings: [Holding]
    let problems: [Problem]
}

struct NetWorthHistory: Decodable {
    struct Point: Decodable, Identifiable {
        let day, period: String
        let value: Double
        let change, pct: Double?
        var id: String { day }
    }
    struct Series: Decodable { let name: String; let values: [Double] }

    let points: [Point]
    let series: [Series]
    /// Missing when there is no history yet.
    let change: Change?
}

struct Flows: Decodable {
    struct Period: Decodable, Identifiable {
        let period: String
        let change, deposits, accounts, market, income: Double
        var id: String { period }
    }
    let periods: [Period]
}

struct Tracking: Decodable {
    let ticker, refDay: String
    let recordedValue: Double?
    let value, changePct, price: Double?
    let priceDay: String?
}

struct Account: Decodable, Identifiable {
    let id: Int
    let source, name, institution, kind, category: String
    /// Free text, blank when not set; missing from servers older than the fields.
    let owner, custodian: String?
    let mask, subtype: String?
    let included: Bool
    let closedOn: String?
    let notes: String
    let trackTicker, trackRefDate: String?
    // Only in the list of accounts:
    let itemStatus: String?
    let currentValue: Double?
    let valueDay: String?
    let tracking: Tracking?
    let spark: [Double]?
    let change1D, change1M, gain: Double?

    var isManual: Bool { source == "manual" }
    var isLiability: Bool { kind == "liability" }
    var sign: Double { isLiability ? -1 : 1 }
    /// What it adds to net worth: liabilities count negative.
    var signedValue: Double { sign * (currentValue ?? 0) }
    var institutionName: String { institution.isEmpty ? "Manual" : institution }
    /// "<owner> <custodian> <name>"; either of the first two may be blank.
    var label: String { [owner ?? "", custodian ?? "", name].filter { !$0.isEmpty }.joined(separator: " ") }

    /// By type, then owner, then custodian, then name, as on the web page.
    static func inOrder(_ a: Account, _ b: Account) -> Bool {
        for (x, y) in [(a.category, b.category), (a.owner ?? "", b.owner ?? ""), (a.custodian ?? "", b.custodian ?? ""), (a.name, b.name)] {
            let order = x.compare(y, options: [.caseInsensitive, .diacriticInsensitive, .numeric])
            if order != .orderedSame { return order == .orderedAscending }
        }
        return a.id < b.id
    }
}

struct AccountList: Decodable { let accounts: [Account] }

struct AccountDetail: Decodable {
    struct Holding: Decodable, Identifiable {
        let securityId: Int
        let ticker: String?
        let name, assetClass: String
        let brand, reference: String?
        let quantity, value: Double
        let price, costBasis: Double?
        var id: Int { securityId }
        var gain: Double? { costBasis.map { value - $0 } }
    }
    struct History: Decodable { let days: [String]; let values: [Double]; let byClass: [String: [Double]] }
    struct RecordedValue: Decodable, Identifiable { let day: String; let value: Double; let source: String; var id: String { day } }
    struct Cellar: Decodable {
        struct Status: Decodable { let ok: Bool?; let error: String?; let bottles: Int?; let at: String? }
        let linkable, linked: Bool
        let status: Status?
    }

    let account: Account
    let holdings: [Holding]
    let transactions: [Transaction]
    let cellartracker: Cellar
    let tracking: Tracking?
    let prices: Priced?
    let history: History
    let values: [RecordedValue]
}

struct Transaction: Decodable, Identifiable {
    let id: Int
    let securityId: Int?
    let day, name, type, source: String
    let subtype, ticker, account, bucket: String?
    let quantity, price: Double?
    /// Plaid's sign: positive is cash out of the account.
    let amount: Double
    var cash: Double { -amount }
}

struct Asset: Decodable, Identifiable {
    struct Position: Decodable { let accountId: Int; let account: String }
    let id: Int
    let ticker: String?
    let name, assetClass: String
    let quantity, value, costBasis, weight, change1D, change1M, gain: Double?
    let positions: [Position]
    var title: String { ticker ?? name }
}

struct AssetList: Decodable { let assets: [Asset]; let total: Double }

struct AssetDetail: Decodable {
    struct Security: Decodable {
        let ticker: String?
        let name, type, effectiveClass: String
        let closePrice: Double?
        let closePriceAsOf: String?
    }
    struct Position: Decodable, Identifiable {
        let accountId: Int
        let account, institution: String
        let quantity, value: Double
        let costBasis: Double?
        var id: Int { accountId }
    }
    struct History: Decodable { let days: [String]; let values, quantity: [Double] }

    let security: Security
    let positions: [Position]
    let transactions: [Transaction]
    let history: History
}

struct ActivityPage: Decodable {
    let total: Int
    let rows: [Transaction]
    let buckets: [String]
    let totals: [String: Double]
}

struct Connections: Decodable {
    struct Item: Decodable, Identifiable {
        let id: Int
        let institutionName: String?
        let status: String
        let lastSyncedAt: String?
        let accounts: Int
    }
    let enabled: Bool
    let items: [Item]
}
