import SwiftUI

struct AccountDetailView: View {
    let id: Int
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    @State private var detail = Query<AccountDetail>()
    @State private var range = HistoryRange.year
    @State private var sheet: Sheet?
    @State private var confirmDelete = false
    @State private var working = false
    @State private var error: String?

    enum Sheet: Identifiable {
        case edit(Account), value, addHolding, holding(AccountDetail.Holding)
        var id: String {
            switch self {
            case .edit: "edit"
            case .value: "value"
            case .addHolding: "add"
            case .holding(let holding): "holding \(holding.securityId)"
            }
        }
    }

    var body: some View {
        Loaded(query: detail, retry: load) { detail in
            List {
                Section {
                    VStack(spacing: 14) {
                        HistoryChart(title: detail.account.isLiability ? "Owed" : "Value",
                                     points: ChartPoint.series(detail.history.days, detail.history.values, range: range, sign: detail.account.sign))
                        RangePicker(range: $range)
                    }
                    .padding(.vertical, 6)
                }
                about(detail)
                if !detail.holdings.isEmpty { holdings(detail) }
                classes(detail.history)
                if !detail.transactions.isEmpty {
                    Section("Recent activity") {
                        ForEach(detail.transactions.prefix(15)) { TransactionRow(transaction: $0) }
                    }
                }
                values(detail)
            }
        }
        .navigationTitle(detail.value?.account.label ?? "Account")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar { if let detail = detail.value { ToolbarItem(placement: .topBarTrailing) { menu(detail) } } }
        .sheet(item: $sheet) { sheet in
            switch sheet {
            case .edit(let account): AccountForm(account: account)
            case .value: ValueForm(accountId: id)
            case .addHolding: HoldingForm(accountId: id)
            case .holding(let holding): HoldingForm(accountId: id, holding: holding)
            }
        }
        .confirmationDialog("Delete this account and all of its history?", isPresented: $confirmDelete, titleVisibility: .visible) {
            Button("Delete Account", role: .destructive) { Task { await delete() } }
        } message: {
            Text("This can't be undone.")
        }
        .errorAlert($error)
        .overlay { if working { ProgressView().controlSize(.large) } }
        .disabled(working)
        .task(id: session.dataVersion) { await load() }
        .refreshes(load)
    }

    private func load() async { await detail.load(session, "/api/accounts/\(id)") }

    private func menu(_ detail: AccountDetail) -> some View {
        Menu("Actions", systemImage: "ellipsis") {
            Button("Record a Value", systemImage: "square.and.pencil") { sheet = .value }
            if detail.account.isManual, !detail.cellartracker.linked {
                Button("Add a Holding", systemImage: "plus") { sheet = .addHolding }
            }
            if detail.cellartracker.linked {
                Button("Sync from CellarTracker", systemImage: "arrow.clockwise") {
                    Task { await run { try await session.change("POST", "/api/accounts/\(id)/cellartracker/sync") } }
                }
            }
            Button("Edit Account", systemImage: "pencil") { sheet = .edit(detail.account) }
            if detail.account.isManual || detail.account.closedOn != nil {
                Divider()
                Button("Delete Account", systemImage: "trash", role: .destructive) { confirmDelete = true }
            }
        }
    }

    private func about(_ detail: AccountDetail) -> some View {
        let account = detail.account
        let covered = detail.holdings.filter { $0.costBasis != nil }
        let cost = covered.reduce(0) { $0 + ($1.costBasis ?? 0) }
        let gain = covered.reduce(0) { $0 + $1.value } - cost
        return Section {
            LabeledContent("Institution", value: [account.institutionName, account.mask.map { "••\($0)" }].compactMap { $0 }.joined(separator: " "))
            LabeledContent("Type", value: account.category)
            if cost > 0 {
                LabeledContent("Unrealized gain") { Delta(value: gain, pct: gain / cost * 100) }
            }
            if let prices = detail.prices, account.closedOn == nil { LabeledContent("Prices as of", value: prices.label) }
            if !account.included { LabeledContent("Net worth", value: "Not included") }
            if let closed = account.closedOn { LabeledContent("Closed", value: Day.label(closed)) }
            if let status = detail.cellartracker.status, detail.cellartracker.linked {
                LabeledContent("CellarTracker", value: status.ok == false ? "Last try failed" : status.bottles.map { "\($0) bottles" } ?? "Monthly")
            }
            if !account.notes.isEmpty { Text(account.notes).font(.footnote).foregroundStyle(.secondary) }
        } footer: {
            if let tracking = detail.tracking, tracking.value != nil {
                Text("Estimated from \(tracking.ticker): \(Format.money(tracking.recordedValue, cents: true)) recorded as of \(Day.label(tracking.refDay)), \(Format.percent(tracking.changePct)) since then.")
            }
        }
    }

    private func holdings(_ detail: AccountDetail) -> some View {
        Section("Holdings") {
            ForEach(detail.holdings) { holding in
                NavigationLink(value: Route.asset(holding.securityId)) {
                    HoldingRow(title: holding.ticker ?? holding.name,
                               subtitle: "\(Format.quantity(holding.quantity)) × \(Format.money(holding.price, cents: true))",
                               color: Theme.assetClass(holding.assetClass), value: holding.value, change: holding.gain)
                }
                .swipeActions {
                    if detail.account.isManual {
                        Button("Edit", systemImage: "pencil") { sheet = .holding(holding) }.tint(Theme.accent)
                    }
                }
                .contextMenu {
                    if detail.account.isManual { Button("Edit Holding", systemImage: "pencil") { sheet = .holding(holding) } }
                }
            }
        }
    }

    @ViewBuilder private func classes(_ history: AccountDetail.History) -> some View {
        if history.byClass.count > 1 {
            Section("Allocation over time") {
                StackedChart(groups: history.byClass.keys.sorted().map { name in
                    StackedChart.Group(name: name, color: Theme.assetClass(name),
                                       points: ChartPoint.series(history.days, history.byClass[name] ?? [], range: range))
                })
                .padding(.vertical, 6)
            }
        }
    }

    private func values(_ detail: AccountDetail) -> some View {
        Section("Recorded values") {
            ForEach(detail.values.prefix(30)) { value in
                LabeledContent {
                    Text(Format.money(value.value, cents: true)).monospacedDigit()
                } label: {
                    Text(Day.label(value.day))
                    if value.source != "sync" {
                        // A linked account's own total between syncs, from market prices.
                        Text(value.source == "holdings" && detail.account.source == "plaid" ? "Live prices" : value.source.capitalized)
                    }
                }
                // Synced values belong to the institution.
                .swipeActions {
                    if value.source != "sync" {
                        Button("Remove", role: .destructive) {
                            Task { await run { try await session.change("DELETE", "/api/accounts/\(id)/values/\(value.day)") } }
                        }
                    }
                }
            }
            if detail.values.count > 30 {
                Text("\(detail.values.count - 30) older values aren't shown.").font(.footnote).foregroundStyle(.secondary)
            }
        }
    }

    private func run(_ action: () async throws -> Void) async {
        working = true
        defer { working = false }
        do { try await action() } catch { self.error = error.localizedDescription }
    }

    private func delete() async {
        await run {
            try await session.change("DELETE", "/api/accounts/\(id)")
            dismiss()
        }
    }
}
