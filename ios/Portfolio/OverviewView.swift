import SwiftUI

struct OverviewView: View {
    @Environment(Session.self) private var session
    @State private var summary = Query<Summary>()
    @State private var history = Query<NetWorthHistory>()
    @State private var range = HistoryRange.year
    @State private var split = Split.assetClass
    @State private var showSettings = false

    enum Split: String, CaseIterable { case assetClass = "Class", category = "Type", institution = "Institution" }

    private var historyPath: String {
        API.path("/api/networth", ["range": range.rawValue, "granularity": range.granularity])
    }

    var body: some View {
        Loaded(query: summary, retry: load) { summary in
            Page {
                if !summary.problems.isEmpty { problems(summary.problems) }
                Card {
                    HistoryChart(title: "Net worth", points: chartPoints(summary), change: history.value?.change)
                    RangePicker(range: $range)
                    if let prices = summary.prices {
                        Text("Prices as of \(prices.label)")
                            .font(.caption).foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                changes(summary)
                tiles(summary)
                allocation(summary.allocation)
                if !summary.topHoldings.isEmpty { holdings(summary) }
            }
        }
        .navigationTitle("Portfolio")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button("Settings", systemImage: "gearshape") { showSettings = true }
            }
        }
        .sheet(isPresented: $showSettings) { SettingsView() }
        .task(id: session.dataVersion) { await summary.load(session, "/api/summary") }
        .task(id: "\(historyPath) \(session.dataVersion)") { await history.load(session, historyPath) }
        .refreshes(load)
    }

    private func load() async {
        async let first: Void = summary.load(session, "/api/summary")
        async let second: Void = history.load(session, historyPath)
        _ = await (first, second)
    }

    private func chartPoints(_ summary: Summary) -> [ChartPoint] {
        guard let points = history.value?.points, !points.isEmpty else {
            return Day.date(summary.asOf).map { [ChartPoint(date: $0, value: summary.netWorth)] } ?? []
        }
        return ChartPoint.series(points.map(\.day), points.map(\.value))
    }

    private func problems(_ problems: [Summary.Problem]) -> some View {
        Button { showSettings = true } label: {
            Label("\(problems.map { $0.institutionName ?? "A connection" }.joined(separator: ", ")) needs attention",
                  systemImage: "exclamationmark.triangle.fill")
                .font(.subheadline)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(14)
                .background(.orange.opacity(0.18), in: .rect(cornerRadius: 16))
        }
        .buttonStyle(.plain)
    }

    private func changes(_ summary: Summary) -> some View {
        ScrollView(.horizontal) {
            HStack(spacing: 10) {
                ForEach(["1D", "1W", "1M", "YTD", "1Y"], id: \.self) { key in
                    if let change = summary.changes[key] ?? nil {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(key).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                            Delta(value: change.change).font(.subheadline.weight(.semibold))
                            Text(Format.percent(change.pct)).font(.caption).monospacedDigit().foregroundStyle(.secondary)
                        }
                        .padding(.horizontal, 14).padding(.vertical, 10)
                        .background(Theme.card, in: .rect(cornerRadius: 14))
                        .accessibilityElement(children: .combine)
                    }
                }
            }
        }
        .scrollIndicators(.hidden)
        .scrollClipDisabled()
    }

    private func tiles(_ summary: Summary) -> some View {
        Grid(horizontalSpacing: 12, verticalSpacing: 12) {
            GridRow {
                Tile(label: "Assets", value: Format.money(summary.assets))
                Tile(label: "Liabilities", value: Format.money(summary.liabilities))
            }
            GridRow {
                Tile(label: "Invested", value: Format.money(summary.invested), note: "In holdings")
                Tile(label: "Unrealized gain", value: Format.money(summary.unrealized.gain),
                     color: Theme.change(summary.unrealized.gain), note: "\(Format.percent(summary.unrealized.pct)) on cost")
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private func allocation(_ allocation: Summary.Allocation) -> some View {
        let rows = switch split {
        case .assetClass: allocation.assetClass
        case .category: allocation.category
        case .institution: allocation.institution
        }
        // Loans and cards can't be a share of what is owned.
        let owned = rows.filter { $0.value > 0 }
        var parts = owned.prefix(owned.count > 8 ? 7 : 8).enumerated().map { index, row in
            (name: row.name, value: row.value, color: split == .assetClass ? Theme.assetClass(row.name) : Theme.series[index])
        }
        if owned.count > 8 {
            parts.append((name: "Other (\(owned.count - 7))", value: owned.dropFirst(7).reduce(0) { $0 + $1.value }, color: Theme.other))
        }
        return Card(title: "Allocation") {
            Picker("Split by", selection: $split) {
                ForEach(Split.allCases, id: \.self) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            AllocationView(parts: parts)
        }
    }

    private func holdings(_ summary: Summary) -> some View {
        Card(title: "Top holdings") {
            VStack(spacing: 0) {
                ForEach(summary.topHoldings.prefix(8)) { holding in
                    NavigationLink(value: Route.asset(holding.id)) {
                        HoldingRow(title: holding.ticker ?? holding.name, subtitle: holding.ticker == nil ? holding.assetClass : holding.name,
                                   color: Theme.assetClass(holding.assetClass), value: holding.value, change: holding.gain,
                                   pct: holding.gain.flatMap { gain in holding.costBasis.flatMap { $0 > 0 ? gain / $0 * 100 : nil } })
                    }
                    .buttonStyle(.plain)
                    .padding(.vertical, 9)
                    if holding.id != summary.topHoldings.prefix(8).last?.id { Divider() }
                }
            }
        }
    }
}

/// A position: what it is, what it is worth and how it has done.
struct HoldingRow: View {
    let title: String
    let subtitle: String
    let color: Color
    let value: Double?
    let change: Double?
    var pct: Double?

    var body: some View {
        HStack(spacing: 12) {
            RoundedRectangle(cornerRadius: 2).fill(color).frame(width: 4, height: 34).accessibilityHidden(true)
            // Line by line, so a long change doesn't also shorten the title.
            VStack(spacing: 2) {
                HStack(spacing: 8) {
                    Text(title).font(.body.weight(.semibold)).lineLimit(1)
                    Spacer(minLength: 0)
                    Text(Format.money(value)).monospacedDigit().layoutPriority(1)
                }
                HStack(spacing: 8) {
                    Text(subtitle).font(.footnote).foregroundStyle(.secondary).lineLimit(1)
                    Spacer(minLength: 0)
                    Delta(value: change, pct: pct).font(.footnote).layoutPriority(1)
                }
            }
        }
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
    }
}
