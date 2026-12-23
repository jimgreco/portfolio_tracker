import Foundation

enum Format {
    static func money(_ value: Double?, cents: Bool = false) -> String {
        guard let value else { return "—" }
        let places = cents ? 2 : 0
        let text = abs(value).formatted(.number.precision(.fractionLength(places)).locale(us))
        // −0.40 rounds to "0": no minus sign then.
        let isZero = !text.contains { "123456789".contains($0) }
        return (value < 0 && !isZero ? "−$" : "$") + text
    }

    static func compact(_ value: Double) -> String {
        let size = abs(value), sign = value < 0 ? "−" : ""
        func number(_ x: Double, _ places: Int) -> String { x.formatted(.number.precision(.fractionLength(0...places)).locale(us)) }
        if size >= 999_500 { return "\(sign)$\(number(size / 1e6, size >= 1e7 ? 1 : 2))M" }
        if size >= 1e3 { return "\(sign)$\(number(size / 1e3, size >= 1e5 ? 0 : 1))K" }
        return "\(sign)$\(number(size, 0))"
    }

    static func percent(_ value: Double?, places: Int = 2, signed: Bool = true) -> String {
        guard let value else { return "—" }
        let sign = value < 0 ? "−" : (signed && value > 0 ? "+" : "")
        return sign + abs(value).formatted(.number.precision(.fractionLength(places)).locale(us)) + "%"
    }

    static func quantity(_ value: Double?) -> String {
        value.map { $0.formatted(.number.precision(.fractionLength(0...4)).locale(us)) } ?? "—"
    }

    /// What was typed in a money or number field: "$1,250.50" is 1250.5.
    static func number(_ text: String) -> Double? {
        let cleaned = text.filter { !"$, ".contains($0) }.replacingOccurrences(of: "−", with: "-")
        guard let value = Double(cleaned), value.isFinite else { return nil }
        return value
    }

    /// A number as the start of an editable field.
    static func editable(_ value: Double?) -> String {
        value.map { $0.formatted(.number.grouping(.never).precision(.fractionLength(0...6)).locale(us)) } ?? ""
    }

    private static let us = Locale(identifier: "en_US")
}

/// The API's days are calendar days ("2026-12-22"), not moments. They are held
/// as noon in the phone's time zone so that no conversion can shift the day.
enum Day {
    static func date(_ iso: String) -> Date? {
        let parts = iso.split(separator: "-").compactMap { Int($0) }
        guard let year = parts.first else { return nil }
        return calendar.date(from: DateComponents(year: year, month: parts.count > 1 ? parts[1] : 1,
                                                  day: parts.count > 2 ? parts[2] : 1, hour: 12))
    }

    static func iso(_ date: Date) -> String {
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    static func label(_ iso: String?) -> String {
        iso.flatMap(date)?.formatted(.dateTime.month(.abbreviated).day().year()) ?? "—"
    }

    /// "2026" for a year, "Dec 2026" for a month, a full date for a week or day.
    static func period(_ period: String) -> String {
        switch period.split(separator: "-").count {
        case 1: period
        case 2: date(period)?.formatted(.dateTime.month(.abbreviated).year()) ?? period
        default: label(period)
        }
    }

    /// A server timestamp, whose microseconds ISO8601DateFormatter won't read.
    static func timestamp(_ text: String?) -> Date? {
        guard let text else { return nil }
        return ISO8601DateFormatter().date(from: text.replacingOccurrences(of: #"\.\d+"#, with: "", options: .regularExpression))
    }

    static let calendar = Calendar(identifier: .gregorian)
}

enum HistoryRange: String, CaseIterable, Identifiable {
    case month = "1M", quarter = "3M", half = "6M", ytd = "YTD", year = "1Y", threeYears = "3Y", all = "ALL"

    var id: String { rawValue }
    var label: String { self == .all ? "All" : rawValue }
    /// Weekly points are plenty past a year and keep the chart quick.
    var granularity: String { self == .threeYears || self == .all ? "weekly" : "daily" }

    /// The first day shown, for a history that ends on `end`.
    func start(from end: Date) -> Date? {
        let months: Int
        switch self {
        case .all: return nil
        case .ytd: return Day.calendar.dateInterval(of: .year, for: end)?.start
        case .month: months = 1
        case .quarter: months = 3
        case .half: months = 6
        case .year: months = 12
        case .threeYears: months = 36
        }
        return Day.calendar.date(byAdding: .month, value: -months, to: end)
    }
}

struct ChartPoint: Identifiable, Equatable {
    let date: Date
    let value: Double
    var id: Date { date }

    static func series(_ days: [String], _ values: [Double], range: HistoryRange = .all, sign: Double = 1) -> [ChartPoint] {
        let points = zip(days, values).compactMap { day, value in Day.date(day).map { ChartPoint(date: $0, value: value * sign) } }
        guard let last = points.last, let start = range.start(from: last.date) else { return points }
        return points.filter { $0.date >= start }
    }

    /// At most `limit` or so points, always with the first and last.
    static func thinned(_ points: [ChartPoint], limit: Int = 260) -> [ChartPoint] {
        guard points.count > limit, let last = points.last else { return points }
        let step = Int((Double(points.count) / Double(limit)).rounded(.up))
        var kept = stride(from: 0, to: points.count, by: step).map { points[$0] }
        if kept.last != last { kept.append(last) }
        return kept
    }
}
