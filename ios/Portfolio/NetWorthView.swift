import Charts
import SwiftUI

struct NetWorthView: View {
    @Environment(Session.self) private var session
    @State private var history = Query<NetWorthHistory>()
    @State private var flows = Query<Flows>()
    @State private var periods = Query<NetWorthHistory>()
    @State private var range = HistoryRange.year
    @State private var group = Breakdown.total
    @State private var step = Step.monthly

    enum Breakdown: String, CaseIterable {
        case total, assetClass = "asset_class", category, institution, account
        var label: String {
            switch self {
            case .total: "Total"
            case .assetClass: "By asset class"
            case .category: "By account type"
            case .institution: "By institution"
            case .account: "By account"
            }
        }
    }

    enum Step: String, CaseIterable { case weekly, monthly, annual }

    private var historyPath: String {
        API.path("/api/networth", ["range": range.rawValue, "granularity": range.granularity, "group": group.rawValue])
    }
    private var periodRange: String { range == .month ? "3M" : range.rawValue }
    private var flowsPath: String { API.path("/api/flows", ["range": periodRange, "granularity": step.rawValue]) }
    private var periodsPath: String { API.path("/api/networth", ["range": periodRange, "granularity": step.rawValue]) }

    var body: some View {
        Loaded(query: history, retry: load) { history in
            if history.points.isEmpty {
                ContentUnavailableView("No history yet", systemImage: "chart.line.uptrend.xyaxis",
                                       description: Text("Add an account to start tracking your net worth."))
            } else {
                Page {
                    Card {
                        HistoryChart(title: "Net worth",
                                     points: ChartPoint.series(history.points.map(\.day), history.points.map(\.value)),
                                     change: history.change)
                        RangePicker(range: $range)
                    }
                    if group != .total, !history.series.isEmpty { breakdown(history) }
                    Picker("Per", selection: $step) {
                        Text("Weekly").tag(Step.weekly)
                        Text("Monthly").tag(Step.monthly)
                        Text("Yearly").tag(Step.annual)
                    }
                    .pickerStyle(.segmented)
                    if let flows = flows.value, !flows.periods.isEmpty { moved(flows.periods) }
                    if let periods = periods.value, !periods.points.isEmpty { table(periods.points) }
                }
            }
        }
        .navigationTitle("Net Worth")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu("Break down", systemImage: "square.stack.3d.down.right") {
                    Picker("Break down", selection: $group) {
                        ForEach(Breakdown.allCases, id: \.self) { Text($0.label).tag($0) }
                    }
                }
            }
        }
        .task(id: "\(historyPath) \(session.dataVersion)") { await history.load(session, historyPath) }
        .task(id: "\(flowsPath) \(session.dataVersion)") { await flows.load(session, flowsPath) }
        .task(id: "\(periodsPath) \(session.dataVersion)") { await periods.load(session, periodsPath) }
        .refreshes(load)
    }

    private func load() async {
        async let first: Void = history.load(session, historyPath)
        async let second: Void = flows.load(session, flowsPath)
        async let third: Void = periods.load(session, periodsPath)
        _ = await (first, second, third)
    }

    private func breakdown(_ history: NetWorthHistory) -> some View {
        // What is owed can't be stacked on what is owned, so it is only listed.
        let owned = history.series.filter { ($0.values.max() ?? 0) > 0 }
        let owed = history.series.filter { ($0.values.max() ?? 0) <= 0 }
        let byClass = group == .assetClass
        return Card(title: group.label) {
            StackedChart(groups: StackedChart.groups(days: history.points.compactMap { Day.date($0.day) }, series: owned) { index, name in
                byClass ? Theme.assetClass(name) : Theme.series[index % Theme.series.count]
            })
            if !owed.isEmpty {
                Divider()
                Text("Owed").font(.subheadline.weight(.semibold))
                Legend(items: owed.map { ($0.name, Theme.other, $0.values.last) })
            }
        }
    }

    private func moved(_ periods: [Flows.Period]) -> some View {
        struct Part: Identifiable { let id: String; let period: String; let kind: String; let value: Double }
        let parts = periods.flatMap { period in
            [("Deposits", period.deposits), ("Market", period.market), ("Accounts added or closed", period.accounts)]
                .filter { $0.1 != 0 }
                .map { Part(id: period.period + $0.0, period: period.period, kind: $0.0, value: $0.1) }
        }
        let colors: KeyValuePairs<String, Color> = [
            "Deposits": Theme.series[2], "Market": Theme.series[0], "Accounts added or closed": Theme.other
        ]
        // One label for every few bars, or they run into each other.
        // Not under the outermost bars either, where a label would be cut off.
        let every = max(1, Int((Double(periods.count) / 4).rounded(.up)))
        let labelled = periods.indices.filter { index in
            let place = (Double(index) + 0.5) / Double(periods.count)
            return index % every == every / 2 && (periods.count <= 4 || (0.08...0.92).contains(place))
        }.map { periods[$0].period }
        let income = periods.reduce(0) { $0 + $1.income }
        return Card(title: "What moved it") {
            Chart(parts) { part in
                BarMark(x: .value("Period", part.period), y: .value("Amount", part.value))
                    .foregroundStyle(by: .value("Cause", part.kind))
            }
            .chartForegroundStyleScale(colors)
            .chartXScale(domain: periods.map(\.period))
            .chartLegend(position: .bottom, alignment: .leading)
            .moneyAxis()
            .chartXAxis {
                AxisMarks(values: labelled) { mark in
                    AxisValueLabel {
                        if let period = mark.as(String.self) { Text(shortLabel(period)) }
                    }
                }
            }
            .frame(height: 220)
            if income != 0 {
                LabeledContent("Dividends and interest", value: Format.money(income)).font(.subheadline)
            }
            Text("Deposits are contributions and transfers reported by linked accounts; market is the rest.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private func shortLabel(_ period: String) -> String {
        guard step != .annual, let date = Day.date(period) else { return period }
        return step == .monthly ? date.formatted(.dateTime.month(.abbreviated).year(.twoDigits)) : date.formatted(.dateTime.month(.abbreviated).day())
    }

    private func table(_ points: [NetWorthHistory.Point]) -> some View {
        let rows = Array(points.reversed().prefix(60))
        return Card(title: "Periods") {
            LazyVStack(spacing: 0) {
                ForEach(rows) { point in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(step == .weekly ? Day.label(point.day) : Day.period(point.period))
                            Text(Format.money(point.value)).font(.footnote).monospacedDigit().foregroundStyle(.secondary)
                        }
                        Spacer()
                        Delta(value: point.change, pct: point.pct).font(.subheadline)
                    }
                    .padding(.vertical, 8)
                    .accessibilityElement(children: .combine)
                    if point.id != rows.last?.id { Divider() }
                }
            }
        }
    }
}
