import SwiftUI

struct AssetsView: View {
    @Environment(Session.self) private var session
    @State private var assets = Query<AssetList>()
    @State private var span = Span.day
    @State private var assetClass: String?
    @State private var search = ""

    enum Span: String, CaseIterable { case day = "1 day", month = "30 days", gain = "Unrealized gain" }

    var body: some View {
        Loaded(query: assets, retry: load) { list in
            let classes = byClass(list.assets)
            List {
                if search.isEmpty, !classes.isEmpty {
                    Section {
                        AllocationView(parts: classes.map { (name: $0.name, value: $0.value, color: Theme.assetClass($0.name)) })
                            .padding(.vertical, 6)
                    } header: {
                        HStack {
                            Text("\(list.assets.count) holdings")
                            Spacer()
                            Text(Format.money(list.total)).monospacedDigit()
                        }
                    }
                }
                Section {
                    ForEach(shown(list.assets)) { asset in
                        NavigationLink(value: Route.asset(asset.id)) {
                            HoldingRow(title: asset.title, subtitle: subtitle(asset), color: Theme.assetClass(asset.assetClass),
                                       value: asset.value, change: change(asset), pct: pct(asset))
                        }
                    }
                } header: {
                    if let assetClass { Text(assetClass) }
                }
            }
            .overlay {
                if list.assets.isEmpty {
                    ContentUnavailableView("No holdings", systemImage: "square.stack.3d.up",
                                           description: Text("Holdings from your accounts appear here."))
                } else if shown(list.assets).isEmpty {
                    ContentUnavailableView.search(text: search)
                }
            }
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Menu("Filter", systemImage: "line.3.horizontal.decrease") {
                        Picker("Asset class", selection: $assetClass) {
                            Text("All classes").tag(String?.none)
                            ForEach(classes) { Text($0.name).tag(String?.some($0.name)) }
                        }
                        Picker("Change shown", selection: $span) {
                            ForEach(Span.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                        }
                    }
                }
            }
        }
        .navigationTitle("Assets")
        .searchable(text: $search, prompt: "Ticker, name or account")
        .task(id: session.dataVersion) { await load() }
        .refreshes(load)
    }

    private func load() async { await assets.load(session, "/api/assets") }

    private func byClass(_ assets: [Asset]) -> [NamedValue] {
        Dictionary(grouping: assets, by: \.assetClass)
            .map { NamedValue(name: $0.key, value: $0.value.reduce(0) { $0 + ($1.value ?? 0) }) }
            .filter { $0.value > 0 }
            .sorted { $0.value > $1.value }
    }

    private func shown(_ assets: [Asset]) -> [Asset] {
        let term = search.trimmed
        return assets.filter { asset in
            (assetClass == nil || asset.assetClass == assetClass)
                && (term.isEmpty || ([asset.ticker ?? "", asset.name] + asset.positions.map(\.account))
                    .contains { $0.localizedCaseInsensitiveContains(term) })
        }
    }

    private func subtitle(_ asset: Asset) -> String {
        let weight = asset.weight.map { Format.percent($0, places: 1, signed: false) }
        return [weight, asset.ticker == nil ? asset.assetClass : asset.name].compactMap { $0 }.joined(separator: " · ")
    }

    private func change(_ asset: Asset) -> Double? {
        switch span {
        case .day: asset.change1D
        case .month: asset.change1M
        case .gain: asset.gain
        }
    }

    private func pct(_ asset: Asset) -> Double? {
        guard span == .gain, let gain = asset.gain, let cost = asset.costBasis, cost > 0 else { return nil }
        return gain / cost * 100
    }
}

struct AssetDetailView: View {
    let id: Int
    @Environment(Session.self) private var session
    @State private var detail = Query<AssetDetail>()
    @State private var me = Query<Me>()
    @State private var range = HistoryRange.year
    @State private var error: String?

    var body: some View {
        Loaded(query: detail, retry: load) { detail in
            let security = detail.security
            let covered = detail.positions.filter { $0.costBasis != nil }
            let cost = covered.reduce(0) { $0 + ($1.costBasis ?? 0) }
            let gain = covered.reduce(0) { $0 + $1.value } - cost
            List {
                Section {
                    VStack(spacing: 14) {
                        HistoryChart(title: "Value held", points: ChartPoint.series(detail.history.days, detail.history.values, range: range),
                                     color: Theme.assetClass(security.effectiveClass))
                        RangePicker(range: $range)
                    }
                    .padding(.vertical, 6)
                } header: {
                    Text(security.name).textCase(nil)
                } footer: {
                    Text("Buying and selling move this too.")
                }
                Section {
                    LabeledContent("Quantity", value: Format.quantity(detail.positions.reduce(0) { $0 + $1.quantity }))
                    LabeledContent("Last close") {
                        VStack(alignment: .trailing) {
                            Text(Format.money(security.closePrice, cents: true)).monospacedDigit()
                            if let day = security.closePriceAsOf { Text(Day.label(day)).font(.caption) }
                        }
                    }
                    if cost > 0 {
                        LabeledContent("Cost basis", value: Format.money(cost))
                        LabeledContent("Unrealized gain") { Delta(value: gain, pct: gain / cost * 100) }
                    }
                    if !detail.positions.isEmpty {
                        Picker("Asset class", selection: Binding(get: { security.effectiveClass }, set: { reclassify($0) })) {
                            ForEach(classes(security.effectiveClass), id: \.self) { Text($0) }
                        }
                    }
                }
                if !detail.positions.isEmpty {
                    Section("Held in") {
                        ForEach(detail.positions) { position in
                            NavigationLink(value: Route.account(position.accountId)) {
                                HoldingRow(title: position.account, subtitle: Format.quantity(position.quantity),
                                           color: Theme.assetClass(security.effectiveClass), value: position.value,
                                           change: position.costBasis.map { position.value - $0 })
                            }
                        }
                    }
                }
                if !detail.transactions.isEmpty {
                    Section("Activity") {
                        ForEach(detail.transactions.prefix(50)) { TransactionRow(transaction: $0) }
                    }
                }
            }
        }
        .navigationTitle(detail.value.map { $0.security.ticker ?? $0.security.name } ?? "Asset")
        .navigationBarTitleDisplayMode(.inline)
        .errorAlert($error)
        .task(id: session.dataVersion) { await load() }
        .task { await me.load(session, "/api/me") }
        .refreshes(load)
    }

    private func load() async { await detail.load(session, "/api/assets/\(id)") }

    private func classes(_ current: String) -> [String] {
        let known = me.value?.assetClasses ?? []
        return known.contains(current) ? known : [current] + known
    }

    private func reclassify(_ name: String) {
        Task {
            do { try await session.change("PATCH", "/api/securities/\(id)", ["asset_class": name]) } catch { self.error = error.localizedDescription }
        }
    }
}
